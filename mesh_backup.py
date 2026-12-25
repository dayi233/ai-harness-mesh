"""Offline inspection and SQLite online backups. Never activate a restored database."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing
from typing import Any

SCHEMA_REVISION = 2
_REQUIRED = {
    "messages": {"message_id", "thread_id", "sender", "recipient", "body", "delivery_status"},
    "threads": {"thread_id", "title", "status"},
    "missions": {"mission_id", "thread_id", "status", "participants_json", "brief_json"},
    "mission_jobs": {"job_id", "mission_id", "phase", "status"},
    "agents": {"agent_id", "enabled"},
}
_SIDECARS = ("-wal", "-shm", "-journal")


def schema_revision(conn: sqlite3.Connection) -> int:
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mesh_schema_history'"
    ).fetchone():
        return 0
    row = conn.execute("SELECT MAX(revision) FROM mesh_schema_history").fetchone()
    revision = row[0] if row[0] is not None else 0
    if type(revision) is not int or not 0 <= revision <= SCHEMA_REVISION:
        raise ValueError("Unsupported Mesh schema revision. Use a compatible Mesh build.")
    return revision


def _check_mesh(conn: sqlite3.Connection) -> int:
    revision = schema_revision(conn)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    # Older revision 1 snapshots legitimately lack the optional metrics table.
    if "usage_reports" in tables:
        fields = {r[1] for r in conn.execute("PRAGMA table_info(usage_reports)")}
        if not {"message_id", "scope", "token_count", "cost_usd", "observed_at"} <= fields:
            raise ValueError("Invalid Mesh usage_reports structure.")
    if "mission_disputes" in tables:
        fields = {r[1] for r in conn.execute("PRAGMA table_info(mission_disputes)")}
        if not {"entry_id", "claim_a", "claim_b", "verification_method"} <= fields:
            raise ValueError("Invalid Mesh mission_disputes structure.")
    if "adapter_capabilities" in tables:
        fields = {r[1] for r in conn.execute("PRAGMA table_info(adapter_capabilities)")}
        if not {"agent_id", "protocol_version", "adapter_version", "capabilities_json"} <= fields:
            raise ValueError("Invalid Mesh adapter_capabilities structure.")
    if "mission_stages" in tables:
        fields = {r[1] for r in conn.execute("PRAGMA table_info(mission_stages)")}
        if not {"stage_id", "mission_id", "stage_order", "stage_type", "status"} <= fields:
            raise ValueError("Invalid Mesh mission_stages structure.")
    if "subtasks" in tables:
        fields = {r[1] for r in conn.execute("PRAGMA table_info(subtasks)")}
        if not {"subtask_id", "mission_id", "assignee", "status"} <= fields:
            raise ValueError("Invalid Mesh subtasks structure.")
    if "cancel_requests" in tables:
        fields = {r[1] for r in conn.execute("PRAGMA table_info(cancel_requests)")}
        if not {"cancel_id", "thread_id", "agent_id", "status"} <= fields:
            raise ValueError("Invalid Mesh cancel_requests structure.")
    for table, required in _REQUIRED.items():
        if table not in tables or not required <= {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            raise ValueError(f"Not a supported Mesh database (missing {table} structure).")
    return revision


def _reader(source: Path) -> sqlite3.Connection:
    if not source.is_file():
        raise FileNotFoundError(f"Mesh database does not exist: {source}")
    conn = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    conn.execute("PRAGMA trusted_schema=OFF")
    conn.execute("PRAGMA query_only=ON")
    return conn


def inspect_database(path: Path | str) -> dict[str, Any]:
    """Report schema and totals without exposing messages or starting workers."""
    with closing(_reader(Path(path).expanduser())) as conn:
        conn.execute("BEGIN")
        revision = _check_mesh(conn)
        if conn.execute("PRAGMA integrity_check(1)").fetchone() != ("ok",):
            raise ValueError("Database integrity check failed.")
        if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("Database foreign key check failed.")
        history = []
        if revision:
            history = [dict(revision=r[0], app_version=r[1], applied_at=r[2], origin=r[3])
                       for r in conn.execute("SELECT revision,app_version,applied_at,origin "
                                             "FROM mesh_schema_history ORDER BY revision")]
        counts = {name: conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                  for name in ("threads", "missions", "messages", "mission_jobs")}
        counts["active_missions"] = conn.execute(
            "SELECT count(*) FROM missions WHERE status NOT IN ('resolved','cancelled')").fetchone()[0]
        counts["unread_messages"] = conn.execute(
            "SELECT count(*) FROM messages WHERE delivery_status='unread'").fetchone()[0]
        return dict(ok=True, revision=revision, history=history, integrity="ok", counts=counts)


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _check_destination(target: Path, raw_dest: str = "") -> None:
    if raw_dest and (any(ord(c) < 32 for c in raw_dest) or raw_dest.startswith("\\\\") or raw_dest.startswith("//")):
        raise ValueError("Choose a local database path, not a network UNC path.")
    if str(target).startswith("\\\\") or str(target).startswith("//"):
        raise ValueError("Choose a local database path, not a network UNC path.")
    from bridge_config import is_symlink_or_junction
    for anc in (target, target.parent):
        if is_symlink_or_junction(anc):
            raise ValueError("Destination must not be a symlink or junction.")
    if (not target.name or target.name.lower().endswith(_SIDECARS)
            or (os.name == "nt" and (":" in target.name or target.name.endswith((" ", "."))))):
        raise ValueError("Choose a new database filename, not a SQLite sidecar.")
    if any(os.path.lexists(str(target) + suffix) for suffix in ("", *_SIDECARS)):
        raise FileExistsError("Destination or SQLite sidecar already exists. Choose a new database path.")


def copy_database(source: Path | str, destination: Path | str, *, restore: bool = False,
                  expected_sha256: str | None = None) -> dict[str, Any]:
    """Copy committed rows, including WAL, using a private staged file and no-clobber publication."""
    raw_dest = str(destination or "").strip()
    source = Path(source).expanduser().resolve(strict=True)
    target = Path(raw_dest).expanduser().absolute()
    _check_destination(target, raw_dest)
    if expected_sha256 is not None:
        if not restore or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256):
            raise ValueError("Supply a 64-character SHA-256 from db-backup when restoring.")
    if restore and any(os.path.lexists(str(source) + s) for s in _SIDECARS):
        raise ValueError("Active SQLite sidecar. Use db-backup to create a standalone snapshot first.")

    with closing(_reader(source)) as origin:
        _check_mesh(origin)
        with tempfile.TemporaryDirectory(prefix=".mesh-snapshot-", dir=target.parent) as folder:
            staged = Path(folder) / "copy.db"
            staged.touch(mode=0o600, exist_ok=False)
            deadline = time.monotonic() + 300

            def progress(_status: int, _left: int, _total: int) -> None:
                if time.monotonic() > deadline:
                    raise TimeoutError("Backup timed out. Stop active writers and try again.")

            if restore:
                # Hold a read transaction while copying the standalone backup.
                # A second SQLite backup would rewrite the database header.
                origin.execute("BEGIN")
                _check_mesh(origin)
                if origin.execute("PRAGMA journal_mode").fetchone()[0].lower() != "delete":
                    raise ValueError("Use a standalone snapshot produced by db-backup.")
                shutil.copyfile(source, staged)
                if any(os.path.lexists(str(source) + s) for s in _SIDECARS):
                    raise ValueError("Snapshot changed during restore.")
            else:
                with closing(sqlite3.connect(staged, isolation_level=None)) as copy:
                    origin.backup(copy, pages=256, progress=progress, sleep=0.05)
                    # Return a single portable database with no dependency on the WAL.
                    mode = copy.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
                    if mode.lower() != "delete":
                        raise ValueError("Failed to produce a standalone SQLite file.")
            sha = _digest(staged)
            if expected_sha256 is not None and sha != expected_sha256.lower():
                raise ValueError("Snapshot checksum mismatch. Restore an untouched backup.")
            info = inspect_database(staged)
            with staged.open("r+b") as handle:
                os.fsync(handle.fileno())
            _check_destination(target)
            if os.name == "nt":
                os.rename(staged, target)  # Windows never replaces an existing destination.
            else:
                os.link(staged, target)  # Atomic, fails if a racing writer created the destination.
            return dict(info, operation="restore" if restore else "backup", database=str(target),
                        sha256=sha, activated=False,
                        notice="Private database only. External files, settings and native sessions are not copied.")
