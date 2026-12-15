"""Four-layer model catalog, effort normalization, scope labeling, and execution traceability (1.6.0).

Layers:
1. Catalog completeness & provenance (live host / CLI / optional `agy models` / history fallback).
2. Effort tier accuracy (readable display name + preserved raw host ID; lossless effort only).
3. Verifiable sync scope (default / bound_session / shared_session / per_dispatch + readback status).
4. Execution traceability (requested vs actual vs next_pending; surface mismatch only when inconsistent).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from bridge_config import STATE_DIR, agy_dispatch_enabled, agy_model_id, load_overrides

_AGY_CLI_CACHE: Dict[str, Any] = {"stamp": 0.0, "models": [], "available": False}
_CATALOG_CACHE: Dict[str, Dict[str, Any]] = {}

SCOPE_LABELS: Dict[str, str] = {
    "default": "新会话默认",
    "session": "当前绑定会话",
    "shared_session": "共享会话",
    "per_dispatch": "仅本次及后续派发指定",
}

VERIFICATION_LABELS: Dict[str, str] = {
    "readback_confirmed": "已回读确认",
    "host_reported": "宿主当前上报",
    "dispatch_only": "仅派发指定（以回执为准）",
    "unconfirmed": "未确认",
}


def normalize_catalog_entry(raw: Dict[str, Any], *, source: str = "host_live") -> Dict[str, Any]:
    """Preserve raw host model ID and only expose effort levels when host provides lossless tiers."""
    raw_id = str(raw.get("model") or raw.get("id") or "").strip()
    display = str(raw.get("name") or raw_id).strip() or raw_id
    levels = [str(x).strip() for x in (raw.get("levels") or []) if str(x).strip()]
    return {
        "model": raw_id,
        "raw_id": raw_id,
        "name": display,
        "levels": levels,
        "defaultEffort": str(raw.get("defaultEffort") or "").strip(),
        "lossless_effort": bool(levels),
        "default": bool(raw.get("default")),
        "source": source,
    }


def parse_agy_models_output(raw_text: str) -> List[Dict[str, Any]]:
    """Parse JSON or plain-text output from optional `agy models` CLI safely."""
    text = (raw_text or "").strip()
    if not text:
        return []
    items: List[Dict[str, Any]] = []
    seen = set()

    def _add(model_id: str, name: str = "", levels: Optional[List[str]] = None) -> None:
        try:
            clean_id = agy_model_id(model_id.strip())
        except ValueError:
            return
        if not clean_id or clean_id in seen:
            return
        seen.add(clean_id)
        items.append(
            normalize_catalog_entry(
                {"model": clean_id, "name": name or clean_id, "levels": levels or []},
                source="agy_cli",
            )
        )

    if text.startswith("{") or text.startswith("["):
        try:
            parsed = json.loads(text)
            rows = parsed if isinstance(parsed, list) else (parsed.get("models") or parsed.get("data") or [])
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, str):
                        _add(row)
                    elif isinstance(row, dict):
                        mid = str(row.get("id") or row.get("model") or row.get("name") or "")
                        dname = str(row.get("displayName") or row.get("display_name") or row.get("name") or mid)
                        lvls = row.get("supportedEffortLevels") or row.get("levels") or []
                        _add(mid, dname, lvls if isinstance(lvls, list) else [])
                if items:
                    return items
        except (ValueError, TypeError):
            pass

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("-"):
            continue
        # Only accept structured model ID tokens containing a digit or `/` (avoids matching CLI help words like `read-only`)
        token = re.split(r"[\s|,\t]+", stripped)[0].strip("*•`")
        if (not token.startswith("-")) and ("-" in token or "/" in token) and (any(ch.isdigit() for ch in token) or "/" in token) and len(token) >= 4:
            _add(token)
    return items


def _trusted_agy_cli_path(overrides: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Locate standalone `agy` CLI only from explicit config or trusted Antigravity install locations."""
    ov = load_overrides() if overrides is None else overrides
    explicit = str(ov.get("agy_cli_exe") or os.environ.get("ANTIGRAVITY_CLI_EXE") or "").strip()
    if explicit:
        cand = Path(explicit).expanduser().resolve()
        return str(cand) if cand.is_file() and not cand.is_symlink() else None

    home = Path.home()
    candidates: List[Path] = []
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            candidates.extend([
                Path(local_app) / "Programs" / "antigravity" / "bin" / "agy.exe",
                Path(local_app) / "Programs" / "antigravity" / "resources" / "bin" / "agy.exe",
                Path(local_app) / "Programs" / "antigravity-ide" / "bin" / "agy.exe",
            ])
        candidates.extend([
            home / ".gemini" / "antigravity" / "bin" / "agy.exe",
            home / ".gemini" / "antigravity-cli" / "bin" / "agy.exe",
        ])
    else:
        candidates.extend([
            Path("/Applications/Antigravity.app/Contents/Resources/bin/agy"),
            Path("/usr/local/bin/agy"),
            Path("/opt/homebrew/bin/agy"),
            home / ".gemini" / "antigravity" / "bin" / "agy",
            home / ".local" / "bin" / "agy",
        ])
    for cand in candidates:
        try:
            if cand.is_file() and not cand.is_symlink():
                return str(cand.resolve())
        except OSError:
            continue
    return None


def discover_agy_cli_models(
    *,
    force: bool = False,
    runner: Optional[Callable[[List[str]], Tuple[int, str]]] = None,
    overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Optionally query trusted `agy models` CLI if installed. Never executes untrusted PATH binaries."""
    now = time.monotonic()
    if not force and runner is None and (now - _AGY_CLI_CACHE["stamp"] < 60.0):
        return {
            "available": _AGY_CLI_CACHE["available"],
            "models": list(_AGY_CLI_CACHE["models"]),
        }

    agy_bin = _trusted_agy_cli_path(overrides) if runner is None else "agy"
    if not agy_bin:
        if runner is None:
            _AGY_CLI_CACHE.update(stamp=now, models=[], available=False)
        return {"available": False, "models": []}

    parsed_models: List[Dict[str, Any]] = []
    no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    for cmd in ([agy_bin, "models", "--json"], [agy_bin, "models"]):
        try:
            if runner is not None:
                rc, stdout = runner(cmd)
            else:
                res = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                    creationflags=no_win,
                )
                rc, stdout = res.returncode, (res.stdout or "")[:262144]
            if rc == 0 and stdout:
                parsed_models = parse_agy_models_output(stdout[:262144])
                if parsed_models:
                    break
        except (OSError, subprocess.SubprocessError):
            continue

    if runner is None:
        _AGY_CLI_CACHE.update(stamp=now, models=parsed_models, available=bool(parsed_models))
    return {"available": bool(parsed_models), "models": parsed_models}


def build_model_trace(
    *,
    requested: str = "",
    actual: str = "",
    next_pending: Optional[str] = None,
) -> Dict[str, Any]:
    """Layer 4 execution traceability: compare requested vs actual vs next_pending without silent fallback."""
    req = (requested or "").strip()
    act = (actual or "").strip()
    nxt = (next_pending or "").strip() if next_pending is not None else ""
    mismatch = bool(req and act and req != act)
    drift = bool(not mismatch and req and nxt and req != nxt)
    note = ""
    if mismatch:
        note = f"实际回读模型 ({act}) 与所选模型 ({req}) 不一致，请检查客户端账号、额度或默认设置。"
    elif drift:
        note = f"宿主当前生效模型 ({nxt}) 已偏离此前在 Mesh 选择的 ({req})，下轮将按宿主当前值执行。"
    return {
        "requested": req,
        "actual": act,
        "next_pending": nxt,
        "mismatch": mismatch or drift,
        "execution_mismatch": mismatch,
        "host_drift": drift,
        "mismatch_note": note,
    }


def agy_model_status_v2(
    *,
    state_dir: Optional[Path] = None,
    overrides: Optional[Dict[str, Any]] = None,
    cli_models: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Return backward-compatible Antigravity model state enriched with 4-layer metadata."""
    base_dir = Path(state_dir) if state_dir is not None else STATE_DIR
    ov = load_overrides() if overrides is None else overrides
    selected = str(ov.get("agy_dispatch_model") or "")
    history: List[str] = []
    last_requested = ""
    last_actual = ""

    try:
        state = json.loads((base_dir / "agy-turn-state.json").read_text(encoding="utf-8"))
        if isinstance(state, dict):
            ordered = sorted(
                (v for v in state.values() if isinstance(v, dict)),
                key=lambda x: x.get("dispatched_at", 0),
                reverse=True,
            )
            for row in ordered:
                raw_last = row.get("last_model")
                try:
                    model = agy_model_id(raw_last)
                except ValueError:
                    model = ""
                if model and not last_actual:
                    last_actual = model
                    last_requested = str(row.get("requested_model") or "")
                if model and model not in history:
                    history.append(model)
                if len(history) >= 24:
                    break
    except (ValueError, OSError, AttributeError, TypeError):
        pass

    if cli_models is None:
        cli_info = discover_agy_cli_models()
        cli_list = cli_info["models"]
    else:
        cli_list = [normalize_catalog_entry(m, source="agy_cli") for m in cli_models]

    merged: List[Dict[str, Any]] = []
    seen = set()
    for row in cli_list:
        if row["raw_id"] and row["raw_id"] not in seen:
            seen.add(row["raw_id"])
            merged.append(row)
    for hid in history:
        if hid not in seen:
            seen.add(hid)
            merged.append(normalize_catalog_entry({"model": hid, "name": hid}, source="history_readback"))
    if selected and selected not in seen:
        seen.add(selected)
        merged.append(normalize_catalog_entry({"model": selected, "name": selected}, source="user_override"))

    if cli_list:
        catalog_source = "agy_cli"
        catalog_note = "来源：agy CLI 目录 + 历史回读（实际模型以回执为准）"
    elif history:
        catalog_source = "history_only"
        catalog_note = "来源：近期会话回读（仅含已用模型；可手动输入其他模型 ID）"
    else:
        catalog_source = "host_default_only"
        catalog_note = "来源：宿主默认（尚未检测到 agy CLI 或历史回读，可手动输入模型 ID）"

    trace = build_model_trace(
        requested=last_requested or selected,
        actual=last_actual,
        next_pending=selected,
    )

    return {
        "model": selected,
        "history": history,
        "dispatch": agy_dispatch_enabled(),
        "catalog": merged,
        "catalog_source": catalog_source,
        "catalog_note": catalog_note,
        "catalog_fetched_at": time.time(),
        "scope": "per_dispatch",
        "scope_label": SCOPE_LABELS["per_dispatch"],
        "verification": "dispatch_only",
        "verification_label": VERIFICATION_LABELS["dispatch_only"],
        "trace": trace,
    }


def enrich_native_model_result(
    agent: str,
    thread: Optional[str],
    result: Dict[str, Any],
    *,
    written: bool = False,
    stored_trace: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Attach genuine 4-layer catalog provenance, lossless effort flags, scope labels, and real trace comparison."""
    aid = (agent or "").lower().strip()
    is_shared = isinstance(thread, str) and thread.startswith("shared:")
    scope = "shared_session" if is_shared else str(result.get("scope") or ("session" if thread else "default"))

    if result.get("host"):
        source = "host_live"
    elif aid == "codex":
        source = "codex_shared_server" if is_shared else "codex_app_server"
    elif aid == "claude-code":
        source = "cli_query"
    elif aid == "opencode":
        source = "user_config"
    else:
        source = "host_live"

    fetched_at = time.time()
    normalized = [normalize_catalog_entry(m, source=source) for m in (result.get("models") or [])]
    current = result.get("current") or {}
    live_model = str(current.get("model") or "")

    # Cache last known good catalog per (agent, scope) for honest offline fallback inspection.
    if normalized:
        _CATALOG_CACHE[f"{aid}:{scope}"] = {
            "models": normalized,
            "catalog_source": source,
            "catalog_fetched_at": fetched_at,
        }

    # Layer 3 honesty: ONLY mark `readback_confirmed` on an actual write+readback roundtrip;
    # read-only queries always report `host_reported` so past writes are never conflated with fresh readback.
    verification = "readback_confirmed" if written else "host_reported"

    # Layer 4 honesty: compare persisted user-requested model against observed actual & live host value.
    req_model = str((stored_trace or {}).get("requested_model") or (live_model if written else ""))
    act_model = str((stored_trace or {}).get("actual_model") or "")
    trace = build_model_trace(
        requested=req_model,
        actual=act_model,
        next_pending=live_model,
    )

    return {
        **result,
        "models": normalized,
        "catalog_source": source,
        "catalog_fetched_at": fetched_at,
        "stale": False,
        "scope": scope,
        "scope_label": SCOPE_LABELS.get(scope, scope),
        "verification": verification,
        "verification_label": VERIFICATION_LABELS.get(verification, verification),
        "readback_written": written,
        "trace": trace,
    }


def cached_native_catalog(agent: str, scope: str = "default") -> Optional[Dict[str, Any]]:
    """Return last known catalog marked explicitly as stale/cached when host is unreachable."""
    entry = _CATALOG_CACHE.get(f"{(agent or '').lower().strip()}:{scope}")
    if not entry:
        return None
    return {
        **entry,
        "stale": True,
        "catalog_source": "cached_offline",
    }
