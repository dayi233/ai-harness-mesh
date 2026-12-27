"""Redacted v2.0 Diagnostics & Support Bundle Exporter (CLI + HTTP Console).

Exports strictly scrubbed system health, 18-agent preflight & Protocol v2
capabilities, SQLite schema/integrity/WAL telemetry, and redacted log tails.
Never exports raw messages, prompts, session IDs, credentials, or user paths.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import platform
import re
import sqlite3
import ssl
import sys
import time
import xml.parsers.expat
from pathlib import Path
from typing import Any, Dict, List, Optional
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from bridge_bus import BridgeBus, _SECRET_PATTERNS
from bridge_config import APP_VERSION, STATE_DIR, get_config, read_ui_session_token
from mesh_backup import schema_revision
from mesh_capabilities import ADAPTER_PROTOCOL_VERSION, build_capability_matrix
from mesh_documents import docx_xml_preview_supported
from mesh_preflight import catalog_preflight, plugin_preflight
from mesh_recovery import classify_error, write_failure_summary

_HOME_PATH_PATTERNS = (
    re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\"'\r\n]+", re.IGNORECASE),
    re.compile(r"/(?:Users|home)/[^/\"'\s]+"),
)
_EXTRA_DIAG_SECRET_PATTERNS = (
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"(?i)\bBasic\s+[A-Za-z0-9+/=]{12,}"),
    re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|secret)\s*[=:]\s*[^\s\"',;]{8,}"),
)
_BEARER_HEX_RE = re.compile(r"\b[0-9a-f]{64}\b", re.IGNORECASE)


def scrub_diagnostic_string(text: str, *, max_len: int = 4000) -> str:
    """Scrub secret tokens, bearer keys, and local user home paths from diagnostic text."""
    out = str(text or "")
    for pat, _ in _SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    for pat in _EXTRA_DIAG_SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    home = str(Path.home())
    if home and len(home) > 3:
        for variant in (home, home.replace("\\", "/")):
            if os.name == "nt":
                out = re.sub(re.escape(variant), "~", out, flags=re.IGNORECASE)
            else:
                out = out.replace(variant, "~")
    for pat in _HOME_PATH_PATTERNS:
        out = pat.sub("~", out)
    out = _BEARER_HEX_RE.sub("[REDACTED_HEX64]", out)
    out = re.sub(r"(?i)(X-Mesh-Session\s*[:=]\s*)[A-Za-z0-9_-]{20,}", r"\1[REDACTED]", out)
    out = re.sub(r"(?i)([?&]bootstrap=)[A-Za-z0-9_-]{12,}", r"\1[REDACTED]", out)
    out = re.sub(r"(?i)(mesh_ui_session=)[A-Za-z0-9_-]{12,}", r"\1[REDACTED]", out)
    out = re.sub(r"\bboot_[A-Za-z0-9_-]{16,}\b", "[REDACTED_BOOT]", out)
    gui_mod = sys.modules.get("bridge_gui")
    if gui_mod is not None:
        btok = getattr(getattr(gui_mod, "BridgeGUIHandler", None), "browser_token", "")
        if btok and len(btok) >= 16:
            out = out.replace(btok, "[REDACTED_SESSION]")
    try:
        disk_tok = read_ui_session_token()
        if disk_tok and len(disk_tok) >= 16:
            out = out.replace(disk_tok, "[REDACTED_SESSION]")
    except Exception:
        pass
    return out[:max_len]


def _redacted_log_tail(state_dir: Path, max_lines: int = 40, max_bytes: int = 65536) -> List[str]:
    log_path = state_dir / "desktop_app.log"
    if not log_path.is_file():
        return []
    try:
        size = log_path.stat().st_size
        with log_path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            raw = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    lines = raw.splitlines()[-max_lines:]
    return [scrub_diagnostic_string(line, max_len=240) for line in lines if line.strip()]


def build_redacted_diagnostics(
    bus: BridgeBus,
    *,
    cfg: Optional[Dict[str, Any]] = None,
    orchestrator_health: Optional[Dict[str, Any]] = None,
    include_logs: bool = False,
) -> Dict[str, Any]:
    """Build full redacted v2.0 diagnostic snapshot (superset of v1.8.3 /api/diagnostics)."""
    eff_cfg = cfg or get_config()
    now = time.time()
    db_file = Path(bus.db_path)
    wal_file = Path(str(db_file) + "-wal")
    wal_bytes = wal_file.stat().st_size if wal_file.is_file() else 0

    with bus._connect() as conn:
        rev = schema_revision(conn)
        qc = conn.execute("PRAGMA quick_check(1)").fetchone()
        integrity = "ok" if qc and qc[0] == "ok" else "failed"
        counts = dict(conn.execute("SELECT status, COUNT(*) FROM mission_jobs GROUP BY status"))
        expired = conn.execute("SELECT COUNT(*) FROM delivery_claims WHERE expires_at <= ?", (now,)).fetchone()[0]
        denied = conn.execute("SELECT COUNT(*) FROM mission_jobs WHERE error LIKE '%WinError 5%'").fetchone()[0]
        denied_events = conn.execute("SELECT COUNT(*) FROM messages WHERE kind='status' AND body LIKE '%WinError 5%'").fetchone()[0]
        err_rows = [r[0] for r in conn.execute("SELECT error FROM mission_jobs WHERE error IS NOT NULL AND error != ''").fetchall()]
        table_counts = {
            name: conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            for name in ("threads", "missions", "messages", "mission_jobs", "mission_stages", "subtasks")
        }
        active_missions = conn.execute(
            "SELECT COUNT(*) FROM missions WHERE status NOT IN ('resolved','cancelled')"
        ).fetchone()[0]
        unread_messages = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE delivery_status='unread'"
        ).fetchone()[0]
        pending_cancels = conn.execute(
            "SELECT COUNT(*) FROM cancel_requests WHERE status IN ('pending','delivered')"
        ).fetchone()[0]

    error_categories: Dict[str, int] = {}
    for err_txt in err_rows:
        code = classify_error(err_txt)["code"]
        error_categories[code] = error_categories.get(code, 0) + 1

    from agent_discovery import discover_all_agents
    discovered = discover_all_agents(eff_cfg)
    handshakes = bus.list_adapter_handshakes() if hasattr(bus, "list_adapter_handshakes") else {}
    core_plugins = plugin_preflight(eff_cfg)
    all_preflight = catalog_preflight(eff_cfg, discovered=discovered, handshakes=handshakes)
    all_ids = sorted({str(d.get("agent_id") or "").lower() for d in discovered if d.get("agent_id")}
                     | set(bus.registered_agent_ids()))
    capabilities = build_capability_matrix(all_ids, handshakes)
    scrubbed_caps: Dict[str, Any] = {}
    for aid, row in capabilities.items():
        clean_row = dict(row)
        for field in ("transport", "runtime_plugin_version", "drift_message", "adapter_version", "protocol_version"):
            if isinstance(clean_row.get(field), str):
                clean_row[field] = scrub_diagnostic_string(clean_row[field], max_len=160)
        scrubbed_caps[aid] = clean_row

    orch = dict(orchestrator_health or {"running": False})
    if "last_error" in orch:
        orch["last_error"] = scrub_diagnostic_string(str(orch.get("last_error") or ""), max_len=200)

    def _pkg_ver(mod_name: str) -> str:
        try:
            mod = __import__(mod_name)
            return str(getattr(mod, "__version__", "") or "")
        except ImportError:
            return ""

    return {
        "ok": True,
        "mesh": APP_VERSION,
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "platform": sys.platform,
        "os_release": platform.release(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "openssl": ssl.OPENSSL_VERSION,
        "expat": xml.parsers.expat.EXPAT_VERSION,
        "docx_xml_preview": docx_xml_preview_supported(),
        "dependencies": {
            "pypdf": _pkg_ver("pypdf"),
            "cryptography": _pkg_ver("cryptography"),
            "websocket": _pkg_ver("websocket"),
        },
        "packaged": bool(getattr(sys, "frozen", False)),
        "plugins": {k: v["status"] for k, v in core_plugins.items()},
        "catalog_preflight": {
            aid: {"status": row.get("status", "unknown"), "detail": scrub_diagnostic_string(row.get("detail", ""), max_len=160)}
            for aid, row in sorted(all_preflight.items())
        },
        "capabilities": scrubbed_caps,
        "db": {
            "schema_revision": rev,
            "integrity": integrity,
            "wal_size_bytes": int(wal_bytes),
            "counts": {
                **table_counts,
                "active_missions": int(active_missions),
                "unread_messages": int(unread_messages),
                "pending_cancels": int(pending_cancels),
                "active_live_streams": len(bus.list_live_streams()),
            },
        },
        "jobs": {k: counts.get(k, 0) for k in ("queued", "running", "awaiting_reply", "completed", "failed", "retried")},
        "expired_claims": int(expired),
        "winerror5_jobs": int(denied),
        "winerror5_status_events": int(denied_events),
        "error_categories": error_categories,
        "codex_write_failures": write_failure_summary(bus),
        "orchestrator_health": orch,
        "logs_included": bool(include_logs),
        "log_tail": _redacted_log_tail(Path(eff_cfg.get("state_dir") or STATE_DIR)) if include_logs else [],
    }


def build_diagnostic_bundle_bytes(
    bus: BridgeBus,
    *,
    cfg: Optional[Dict[str, Any]] = None,
    orchestrator_health: Optional[Dict[str, Any]] = None,
    include_logs: bool = False,
) -> tuple[bytes, Dict[str, Any]]:
    """Package redacted diagnostics into a portable ZIP archive in memory."""
    snap = build_redacted_diagnostics(
        bus, cfg=cfg, orchestrator_health=orchestrator_health, include_logs=include_logs
    )
    files = {
        "diagnostics.json": json.dumps(snap, ensure_ascii=False, indent=2).encode("utf-8"),
        "capabilities.json": json.dumps(snap["capabilities"], ensure_ascii=False, indent=2).encode("utf-8"),
        "preflight.json": json.dumps(snap["catalog_preflight"], ensure_ascii=False, indent=2).encode("utf-8"),
    }
    if include_logs:
        files["redacted_log_tail.txt"] = (
            "\n".join(snap["log_tail"]) + ("\n" if snap["log_tail"] else "")
        ).encode("utf-8")
    buf = io.BytesIO()
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as zf:
        for name, data in files.items():
            info = ZipInfo(f"mesh-diagnostics-v{APP_VERSION}/{name}", (2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o100644 << 16
            zf.writestr(info, data)
    raw = buf.getvalue()
    meta = {
        "ok": True,
        "mesh": APP_VERSION,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size_bytes": len(raw),
        "entries": sorted(files.keys()),
        "logs_included": bool(include_logs),
        "redacted": True,
    }
    return raw, meta


def export_diagnostic_bundle(
    bus: BridgeBus,
    destination: str | Path,
    *,
    cfg: Optional[Dict[str, Any]] = None,
    orchestrator_health: Optional[Dict[str, Any]] = None,
    include_logs: bool = False,
) -> Dict[str, Any]:
    """Write a redacted diagnostic bundle ZIP atomically to `destination`."""
    import tempfile as _tempfile

    raw_dest = str(destination or "").strip()
    if not raw_dest or any(ord(c) < 32 for c in raw_dest) or raw_dest.startswith("\\\\") or raw_dest.startswith("//"):
        raise ValueError("诊断包输出路径必须为本机路径，不能为网络路径")
    target = Path(raw_dest).expanduser().absolute()
    if target.suffix.lower() != ".zip":
        raise ValueError("诊断包输出路径必须以 .zip 结尾")
    from bridge_config import reject_reparse_ancestors
    reject_reparse_ancestors(target, depth=4, message="不向符号链接或联接目录导出诊断包")
    target.parent.mkdir(parents=True, exist_ok=True)
    raw, meta = build_diagnostic_bundle_bytes(
        bus, cfg=cfg, orchestrator_health=orchestrator_health, include_logs=include_logs
    )
    fd, tmp_name = _tempfile.mkstemp(dir=target.parent, prefix=".mesh-diag-", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        if os.name != "nt":
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return {**meta, "path": str(target)}
