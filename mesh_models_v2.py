"""Four-layer model catalog, effort normalization, scope labeling, and execution traceability (1.6.0).

Layers:
1. Catalog completeness & provenance (live host / CLI / optional `agy models` / history fallback).
2. Effort tier accuracy (readable display name + preserved raw host ID; lossless effort only).
3. Verifiable sync scope (default / bound_session / shared_session / per_dispatch + readback status).
4. Execution traceability (requested vs actual vs next_pending; surface mismatch only when inconsistent).
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import threading
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from bridge_config import STATE_DIR, agy_dispatch_enabled, agy_model_id, build_minimal_child_env, load_overrides, save_overrides
from mesh_agy_preferences import read_selection, update_selection
from mesh_agy_turns import model_effort

_AGY_CLI_LOCK = threading.Lock()
_AGY_REFRESH_LOCK = threading.Lock()
_AGY_REFRESHING = False
_REVISION_KEY = os.urandom(32)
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

OFFICIAL_AGY_ALIASES: Tuple[Dict[str, str], ...] = (
    {"raw_id": "pro", "name": "pro (高阶档位)"},
    {"raw_id": "flash", "name": "flash (默认档位)"},
    {"raw_id": "flash_lite", "name": "flash_lite (轻量档位)"},
)
_MAX_AGY_FAVORITES = 12
_SECRET_MODEL_RE = re.compile(
    r"^(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{20,})$"
)


def _checked_agy_model_id(raw: Any) -> str:
    mid = agy_model_id(raw)
    if mid and _SECRET_MODEL_RE.match(mid):
        raise ValueError("模型 ID 疑似密钥或令牌，已拒绝保存")
    return mid


def _clean_agy_favorites(raw: Any) -> List[str]:
    if not isinstance(raw, list):
        return []
    out: List[str] = []
    seen = set()
    for item in raw:
        try:
            mid = _checked_agy_model_id(item)
        except ValueError:
            continue
        if mid and mid not in seen:
            seen.add(mid)
            out.append(mid)
            if len(out) >= _MAX_AGY_FAVORITES:
                break
    return out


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
        "vision": raw.get("vision") if type(raw.get("vision")) is bool else None,
        "default": bool(raw.get("default")),
        "source": source,
    }


def parse_agy_models_output(raw_text: str) -> List[Dict[str, Any]]:
    """Parse JSON or plain-text output from optional `agy models` CLI safely."""
    text = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", raw_text or "").strip()
    if not text:
        return []
    items: List[Dict[str, Any]] = []
    seen = set()

    def _add(model_id: str, name: str = "", levels: Optional[List[str]] = None) -> None:
        try:
            clean_id = agy_model_id(model_id.strip())
        except ValueError:
            return
        if (not clean_id or clean_id in seen or "://" in clean_id or len(name) > 256
                or re.search(r"[\x00-\x1f\x7f]", name)):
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
        except (ValueError, TypeError, RecursionError):
            return []
        return items

    for line in text.splitlines():
        stripped = re.sub(r"^(?:[•*|│>-]|\d+[.)])\s+", "", line.strip()).strip()
        if not stripped or stripped.startswith(("#", "-", "Error:", "Usage:")):
            continue
        # A tabular ID with a separate display name can lack a version number.
        # Free-form output still needs a version or a provider-qualified ID.
        token = re.split(r"[\s|,\t]+", stripped)[0].strip("*•`")
        columns = [part.strip() for part in re.split(r"[│|\t]| {2,}", stripped)]
        label = columns[1] if len(columns) > 1 and columns[0] == token else ""
        if re.match(r"^(?:disabled|unavailable|deprecated|not available|requires login)\b", label, re.I):
            continue
        versioned = any(ch.isdigit() for ch in token) or "/" in token
        named_id = label and token.lower() not in ("read-only","model-id","model-name","auto-update")
        if not token.startswith("-") and ("-" in token or "/" in token) and (versioned or named_id) and len(token) >= 4:
            # A name is only authoritative when the CLI labels a separate
            # column. Do not turn an availability note into a persisted label.
            _add(token, label)
        elif "|" in stripped or "│" in stripped:
            cols = [col.strip() for col in re.split(r"[│|]", stripped) if col.strip()]
            if len(cols) >= 2 and re.fullmatch(r"[A-Za-z][\w./:-]*[-/][\w./:-]*\d[\w./:-]*", cols[1]):
                _add(cols[1], cols[0])
    return items


def _trusted_agy_cli_path(overrides: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Locate standalone `agy` CLI only from explicit config or trusted Antigravity install locations."""
    ov = load_overrides() if overrides is None else overrides
    explicit = str(ov.get("agy_cli_exe") or os.environ.get("ANTIGRAVITY_CLI_EXE") or "").strip()
    if explicit:
        if explicit.startswith("\\\\") or explicit.startswith("//") or any(ord(c) < 32 for c in explicit):
            return None
        cand = Path(explicit).expanduser()
        if not cand.is_absolute() or ".." in cand.parts or (os.name == "nt" and cand.suffix.lower() != ".exe"):
            return None
        return str(cand.resolve()) if cand.is_file() and not cand.is_symlink() else None

    home = Path.home()
    candidates: List[Path] = []
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            candidates.extend([
                Path(local_app) / "agy" / "bin" / "agy.exe",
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


def _catalog_fingerprint(executable: Optional[str]):
    """Invalidate on upgrades and profile changes. Never load or log credentials."""
    root = Path.home() / ".gemini"
    config = Path(os.environ.get("AGY_CONFIG_DIR") or root / "config")
    paths = [config / "config.json", root / "antigravity-cli" / "settings.json"]
    if executable:
        paths.append(Path(executable))
    parts = [str(root), str(config), executable]
    for path in paths:
        try:
            st = path.stat()
            parts.append((st.st_mtime_ns, st.st_size, st.st_ino))
        except OSError:
            parts.append(None)
    return tuple(parts)


def _opaque_revision(data):
    return hmac.new(_REVISION_KEY, repr(data).encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def _agy_identity(agy_bin):
    """Use only a process-local equality token. Never retain the CLI account or diagnostic."""
    if not agy_bin or not Path(agy_bin).is_file():
        return ""
    try:
        result = subprocess.run(
            [agy_bin, "login", "--status"], stdin=subprocess.DEVNULL, capture_output=True,
            timeout=6, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env=build_minimal_child_env(
                "client",
                agent_id="antigravity",
                extra={"NO_COLOR": "1", "ANTIGRAVITY_CLI_DISABLE_AUTO_UPDATE": "1"},
            ))
        if result.returncode == 0:
            address = re.search(rb"[^\s<>]+@[^\s<>]+", result.stdout + b"\n" + result.stderr)
            if address:
                return _opaque_revision(address[0].lower())
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _query_agy_catalog(agy_bin, runner):
    if not agy_bin:
        return [], "not_installed"
    cmd = [agy_bin, "models"]
    # The official Windows 1.6 client accepts only "models", not "--json".
    # Older clients may already return JSON for this same command.
    try:
        if runner is None:
            res = subprocess.run(
                cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                env=build_minimal_child_env(
                    "client",
                    agent_id="antigravity",
                    extra={"NO_COLOR": "1", "ANTIGRAVITY_CLI_DISABLE_AUTO_UPDATE": "1"},
                ),
            )
            rc, output = res.returncode, res.stdout or ""
            diagnostic = getattr(res, "stderr", "") or ""
        else:
            rc, output = runner(cmd)
            diagnostic = ""
    except subprocess.TimeoutExpired:
        return [], "timeout"
    except (OSError, subprocess.SubprocessError):
        return [], "unavailable"
    if re.search(r"\b(sign[ -]?in|log[ -]?in|unauthenticated|authentication required)\b|请登录",
                 (diagnostic[:4096] + "\n" + output[:4096]), re.I):
        return [], "sign_in"
    if rc:
        return [], "unavailable"
    if len(output) > 262144:
        return [], "too_large"
    rows = parse_agy_models_output(output)
    return rows, "ok" if rows else "empty"


def discover_agy_cli_models(
    *,
    force: bool = False,
    runner: Optional[Callable[[List[str]], Tuple[int, str]]] = None,
    overrides: Optional[Dict[str, Any]] = None,
    background: bool = False,
) -> Dict[str, Any]:
    """Poll without blocking the overview. Mutations and dispatch always recheck the profile."""
    global _AGY_REFRESHING
    agy_bin = _trusted_agy_cli_path(overrides) if runner is None else "agy"
    if runner is not None:
        rows, status = _query_agy_catalog(agy_bin, runner)
        return dict(available=bool(rows), models=rows, status=status, fetched_at=time.time() if rows else None)
    if not agy_bin:
        return dict(available=False, status="not_installed", models=[], fetched_at=None)
    profile = _catalog_fingerprint(agy_bin)
    cache = _AGY_CLI_CACHE
    def recent():
        return (cache.get("profile") == profile and cache.get("stamp")
                and time.monotonic() - cache["stamp"] < 60)
    def refresh():
        with _AGY_CLI_LOCK:
            if not force and recent():
                return copy.deepcopy(cache["public"])
            identity = _agy_identity(agy_bin)
            rows, status = _query_agy_catalog(agy_bin, None)
            same = bool(identity and cache.get("identity") == identity and cache.get("profile") == profile)
            if _catalog_fingerprint(agy_bin) != profile:
                rows, status, same = [], "profile_changed", False
            old = cache.get("public", {})
            stale = bool(not rows and same and status in ("timeout","unavailable") and old.get("models"))
            if stale:
                rows = [dict(r, source="agy_cli_cached") for r in old["models"]]
            now = time.time()
            public = dict(available=bool(rows) and not stale, status=status, models=rows, stale=stale,
                          checked_at=now, fetched_at=old["fetched_at"] if stale else (now if rows else None),
                          identity_checked=bool(identity), revision=_opaque_revision((profile, identity, status, rows)))
            cache.update(stamp=time.monotonic(), profile=profile, identity=identity, public=public)
            return copy.deepcopy(public)
    if background and not force:
        def poll():
            global _AGY_REFRESHING
            try:
                refresh()
            finally:
                with _AGY_REFRESH_LOCK:
                    _AGY_REFRESHING = False
        with _AGY_REFRESH_LOCK:
            if recent():
                return copy.deepcopy(cache["public"])
            if not _AGY_REFRESHING:
                _AGY_REFRESHING = True
                threading.Thread(target=poll, name="mesh-agy-catalog", daemon=True).start()
        return dict(available=False, status="refreshing", models=[], fetched_at=None)
    return refresh()


def _bind_agy_variants(rows):
    """Only link exact sibling IDs the live catalog actually reports."""
    groups = {}
    order = ("minimal", "low", "medium", "high", "xhigh", "max")
    for row in rows:
        prefix, _, suffix = row["raw_id"].rpartition("-")
        if prefix and suffix in order and row.get("source") == "agy_cli":
            groups.setdefault(prefix, {})[suffix] = row
    for siblings in groups.values():
        if len(siblings) < 2:
            continue
        choices = [{"effort": e, "raw_id": siblings[e]["raw_id"]} for e in order if e in siblings]
        for level, row in siblings.items():
            row.update(selected_effort=level, effort_variants=choices)


def build_model_trace(
    *,
    requested: str = "",
    actual: str = "",
    next_pending: Optional[str] = None,
    requested_effort: str = "",
    actual_effort: str = "",
    next_effort: str = "",
    compare_next: bool = True,
) -> Dict[str, Any]:
    """Layer 4 execution traceability: compare requested vs actual vs next_pending without silent fallback."""
    req = (requested or "").strip()
    act = (actual or "").strip()
    nxt = (next_pending or "").strip() if next_pending is not None else ""
    mismatch = bool(req and act and req != act)
    level_mismatch = bool(requested_effort and actual_effort and requested_effort != actual_effort)
    drift = bool(compare_next and not mismatch and req and nxt and req != nxt)
    level_drift = bool(compare_next and not level_mismatch and requested_effort and next_effort and requested_effort != next_effort)
    note = ""
    if mismatch:
        note = f"实际回读模型 ({act}) 与所选模型 ({req}) 不一致，请检查客户端账号、额度或默认设置。"
    elif drift:
        note = f"宿主当前生效模型 ({nxt}) 已偏离此前在 Mesh 选择的 ({req})，下轮将按宿主当前值执行。"
    if level_mismatch:
        note += f" 推理强度回读 ({actual_effort}) 与所选强度 ({requested_effort}) 不一致。"
    elif level_drift:
        note += f" 宿主当前强度 ({next_effort}) 与此前选择 ({requested_effort}) 不一致。"
    return {
        "requested": req,
        "actual": act,
        "next_pending": nxt,
        "requested_effort": requested_effort,
        "actual_effort": actual_effort,
        "next_pending_effort": next_effort,
        "effort_mismatch": level_mismatch,
        "mismatch": mismatch or drift or level_mismatch or level_drift,
        "execution_mismatch": mismatch or level_mismatch,
        "host_drift": drift or level_drift,
        "mismatch_note": note.strip(),
    }


def agy_model_status_v2(
    *,
    state_dir: Optional[Path] = None,
    overrides: Optional[Dict[str, Any]] = None,
    cli_models: Optional[Sequence[Dict[str, Any]]] = None,
    force_catalog: bool = False,
    background: bool = False,
) -> Dict[str, Any]:
    """Return backward-compatible Antigravity model state enriched with 4-layer metadata."""
    base_dir = Path(state_dir) if state_dir is not None else STATE_DIR
    ov = load_overrides() if overrides is None else overrides
    selected = str(ov.get("agy_dispatch_model") or "")
    history: List[str] = []
    last_requested = ""
    last_actual = ""
    last_origin = ""
    report_at = None

    try:
        state = json.loads((base_dir / "agy-turn-state.json").read_text(encoding="utf-8"))
        if isinstance(state, dict):
            ordered = sorted(
                (v for v in state.values() if isinstance(v, dict)),
                key=lambda x: x.get("last_reported_at", x.get("dispatched_at", 0)),
                reverse=True,
            )
            for row in ordered:
                raw_last = row.get("last_model")
                try:
                    model = agy_model_id(raw_last)
                except ValueError:
                    model = ""
                # A pending follow-up and the last completed reply belong to
                # different requests. Legacy pending records lack a safe pair.
                if report_at is None and ("last_reported_at" in row or (model and not row.get("pending_msg_id"))):
                    last_actual = model
                    last_origin = "desktop" if row.get("last_origin") == "desktop" else "mesh"
                    last_requested = str(row.get("last_requested_model", row.get("requested_model")) or "")
                    report_at = row.get("last_reported_at", row.get("dispatched_at")) or 0
                if model and model not in history:
                    history.append(model)
                for prior in (row.get("recent_actual") or [])[:24] if isinstance(row.get("recent_actual"), list) else ():
                    try:
                        previous = agy_model_id(prior)
                    except ValueError:
                        continue
                    if previous and previous not in history and len(history) < 24:
                        history.append(previous)
                if len(history) >= 24:
                    break
    except (ValueError, OSError, AttributeError, TypeError):
        pass

    if cli_models is None:
        cli_info = discover_agy_cli_models(overrides=ov, force=force_catalog, background=background)
        cli_list = cli_info["models"]
        fetched_at = cli_info.get("fetched_at")
    else:
        cli_list = [normalize_catalog_entry(m, source="agy_cli") for m in cli_models]
        fetched_at = time.time() if cli_list else None
        cli_info = {"status": "ok" if cli_list else "empty"}

    stale = bool(cli_info.get("stale"))
    merged: List[Dict[str, Any]] = []
    seen = set()
    for row in cli_list:
        if stale and row["raw_id"] == selected:
            # Show the independent selection as an override, never as a live model.
            continue
        if row["raw_id"] and row["raw_id"] not in seen:
            seen.add(row["raw_id"])
            merged.append(row)
    _bind_agy_variants(merged)
    cli_pref = read_selection([] if stale else cli_list)
    linked = ov.get("agy_follow_cli") is True
    if linked:
        selected = cli_pref["model"]
    for hid in history:
        if hid not in seen:
            seen.add(hid)
            merged.append(normalize_catalog_entry({"model": hid, "name": hid}, source="history_readback"))
    if selected and selected not in seen:
        seen.add(selected)
        merged.append(normalize_catalog_entry({"model": selected, "name": selected}, source="user_override"))

    if stale:
        catalog_source = "cached_offline"
        catalog_note = "CLI 目录暂时离线，缓存仅供查阅"
    elif cli_list:
        catalog_source = "agy_cli"
        catalog_note = "来源：agy CLI 目录 + 历史回读（实际模型以回执为准）"
    elif history:
        catalog_source = "history_only"
        catalog_note = "来源：近期会话回读（仅含已用模型；可手动输入其他模型 ID）"
    else:
        catalog_source = "host_default_only"
        catalog_note = "来源：宿主默认（尚未检测到 agy CLI 或历史回读，可手动输入模型 ID）"

    active_ids = {m["raw_id"] for m in merged if m["source"] == "agy_cli"} if not stale else set()
    for item in merged:
        item["seen_on_desktop"] = item["raw_id"] in history
    efforts = {m["raw_id"]: m.get("selected_effort") or model_effort(m["raw_id"]) for m in merged}
    trace = build_model_trace(
        requested=last_requested,
        actual=last_actual,
        next_pending=selected,
        requested_effort=efforts.get(last_requested) or model_effort(last_requested),
        actual_effort=efforts.get(last_actual, ""),
        next_effort=efforts.get(selected, ""),
        compare_next=False,  # manual selection is for the next dispatch
    )

    favorites = _clean_agy_favorites(ov.get("agy_favorite_models"))
    return {
        "model": selected,
        "history": history,
        "favorites": favorites,
        "official_aliases": [dict(a) for a in OFFICIAL_AGY_ALIASES],
        "last_origin": last_origin,
        "desktop_observations": [
            {"raw_id": mid, "effort": model_effort(mid),
             "in_cli": (mid in active_ids) if active_ids else None}
            for mid in history
        ],
        "dispatch": agy_dispatch_enabled(),
        "catalog": merged,
        "catalog_source": catalog_source,
        "catalog_status": cli_info.get("status"),
        "catalog_revision": cli_info.get("revision", ""),
        "catalog_stale": stale,
        "catalog_checked_at": cli_info.get("checked_at"),
        "identity_checked": bool(cli_info.get("identity_checked")),
        "desktop_catalog_verified": False,
        "desktop_default_sync": False,
        "cli_linked": linked,
        "cli_preference": cli_pref,
        "cli_readback": "settings_file" if cli_pref["status"] == "ready" else "unconfirmed",
        "last_execution": ("mismatch" if trace["execution_mismatch"] else "matched" if last_requested
                           and last_actual else "reported" if last_actual else "unconfirmed"),
        "dispatch_blocked": linked and cli_pref["status"] != "ready",
        "catalog_note": catalog_note,
        "catalog_fetched_at": fetched_at,
        "last_reported_at": report_at or None,
        "scope": "per_dispatch",
        "scope_label": SCOPE_LABELS["per_dispatch"],
        "verification": "dispatch_only",
        "verification_label": VERIFICATION_LABELS["dispatch_only"],
        "trace": trace,
    }


def agy_link_blocked(overrides):
    """Only verified, live CLI selections may drive an explicitly linked dispatch."""
    if overrides.get("agy_follow_cli") is not True:
        return False
    info = discover_agy_cli_models(overrides=overrides, background=True)
    return not info["available"] or read_selection(info["models"])["status"] != "ready"


def agy_next_model(*, strict=False):
    """Resolve at handoff time. Do not silently substitute another model."""
    ov = load_overrides()
    if ov.get("agy_follow_cli") is not True:
        return agy_model_id(ov.get("agy_dispatch_model"))
    info = discover_agy_cli_models(overrides=ov, force=strict)
    current = read_selection(info["models"] if info.get("available") else [])
    if current["status"] != "ready":
        if strict:
            raise ValueError("CLI 默认模型暂不可核对，请刷新目录或关闭联动")
        return ""
    return current["model"]


_AGY_WRITE_LOCK = threading.Lock()


def save_agy_selection(payload):
    """Changing dispatch never edits the host unless CLI linking was explicitly enabled."""
    with _AGY_WRITE_LOCK:
        if "pin_favorite" in payload or "unpin_favorite" in payload:
            ov = load_overrides()
            favs = _clean_agy_favorites(ov.get("agy_favorite_models"))
            if "pin_favorite" in payload:
                mid = _checked_agy_model_id(payload.get("pin_favorite"))
                if not mid:
                    raise ValueError("请输入要收藏的有效模型 ID")
                if mid not in favs:
                    if len(favs) >= _MAX_AGY_FAVORITES:
                        raise ValueError(f"最多收藏 {_MAX_AGY_FAVORITES} 个常用模型 ID")
                    favs.append(mid)
            if "unpin_favorite" in payload:
                rem = agy_model_id(payload.get("unpin_favorite"))
                favs = [x for x in favs if x != rem]
            save_overrides({"agy_favorite_models": favs or None})
            result = agy_model_status_v2()
            result["cli_setting_written"] = False
            return result
        changes_host = payload.get("linked") is True and "follow_cli" not in payload
        current = agy_model_status_v2(force_catalog=changes_host or payload.get("follow_cli") is True)
        linked = current["cli_linked"]
        if payload.get("previous") != current["model"] or payload.get("linked", False) is not linked:
            raise ValueError("派发模型已变化，请刷新")
        if ((changes_host or payload.get("follow_cli") is True) and current["catalog_revision"]
                and payload.get("catalog_revision") != current["catalog_revision"]):
            raise ValueError("CLI 账号、配置或模型目录已变化，请刷新后重新选择")
        if "follow_cli" in payload:
            enable = payload["follow_cli"]
            if not isinstance(enable, bool):
                raise ValueError("请选择联动状态")
            if enable:
                if current["cli_preference"]["status"] != "ready":
                    raise ValueError("CLI 默认模型暂不可核对，请刷新目录或关闭联动")
                save_overrides({"agy_follow_cli": True})
            else:
                # Restore the independent dispatch choice from before linking.
                save_overrides({"agy_follow_cli": None})
        else:
            model = _checked_agy_model_id(payload.get("model"))
            if linked:
                if current["dispatch_blocked"]:
                    raise ValueError("CLI 默认模型暂不可核对，请刷新目录或关闭联动")
                active = [row for row in current["catalog"] if row["source"] == "agy_cli"]
                update_selection(active, current["model"], model)
            else:
                save_overrides({"agy_dispatch_model": model})
        result = agy_model_status_v2()
        if changes_host and (result["dispatch_blocked"] or result["model"] != model):
            raise ValueError("CLI 设置回读不一致")
        result["cli_setting_written"] = changes_host
        return result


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
        requested_effort=str((stored_trace or {}).get("requested_effort") or ""),
        actual_effort=str((stored_trace or {}).get("actual_effort") or ""),
        next_effort=str(current.get("effort") or ""),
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
