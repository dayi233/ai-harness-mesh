"""ACID SQLite WAL bidirectional message bus, session registry, and compliance guards.

Implements the safety & audit principles from Reconstruction-Workflow-Kit-2.0.0:
- Bounded structured payloads (<= 200,000 chars, explicit excerpts, no full-repo dumps).
- Secret & credential leak prevention (rejects API keys, CSRF/Bearer tokens, auth file paths).
- SHA-256 input_fingerprint deduplication to prevent accidental duplicate calls.
- Hop-depth anti-loop guard (`max_hops`) to prevent autonomous agent ping-pong loops.
- Monotonic sequence cursors (`seq`) per thread for low-overhead incremental polling.
- Explicit `review_status` (`draft` -> `verified` -> `integrated`) and single `production_writer`.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional, Tuple

from bridge_config import APP_VERSION, VALID_AGENTS, get_config
from mesh_backup import SCHEMA_REVISION, schema_revision

VALID_RECIPIENTS = ("antigravity", "codex", "dsh", "user", "broadcast")
VALID_KINDS = ("question", "proposal", "review", "evidence", "handoff", "task_request", "reply", "status", "guidance")
VALID_REVIEW_STATUSES = ("draft", "verified", "integrated", "rejected", "not_applicable")

# Patterns that must never cross the bridge (credentials, session tokens, auth files)
_SECRET_PATTERNS = [
    (re.compile(r"\bdsb_live_[A-Za-z0-9_-]{20,}"), "DS Bot API credential"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b"), "OpenAI/DeepSeek-style secret key (sk-...)"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b"), "Google API key (AIza...)"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "GitHub personal access token"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "GitHub fine-grained token"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS access key ID"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "JWT credential"),
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"), "PEM private key"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]{24,}=*\b", re.IGNORECASE), "Bearer token"),
    (re.compile(r"ANTIGRAVITY_CSRF_TOKEN\s*[:=]\s*\S+", re.IGNORECASE), "Antigravity internal CSRF token"),
    (re.compile(r"x-(?:antigravity|codeium)-csrf-token\s*[:=]\s*\S+", re.IGNORECASE), "Internal CSRF header"),
]

_FORBIDDEN_FILE_NAMES = {
    "auth.json",
    "credentials.json",
    ".credentials.yaml",
    ".credentials.yml",
    ".env",
    ".env.local",
    ".npmrc",
    ".netrc",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "agent-auth.key",
    "ui-session.token",
}
_FORBIDDEN_FILE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".token")
_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")


def is_forbidden_credential_path(raw_path: str) -> bool:
    name = Path(str(raw_path or "")).name.lower()
    if not name:
        return False
    if name in _FORBIDDEN_FILE_NAMES or name.startswith(".env."):
        return True
    return any(name.endswith(sfx) for sfx in _FORBIDDEN_FILE_SUFFIXES)


def check_compliance_and_secrets(
    payload_text: str,
    evidence: Optional[List[Dict[str, Any]]] = None,
    allowed_read_paths: Optional[List[str]] = None,
    allowed_write_paths: Optional[List[str]] = None,
    max_chars: Optional[int] = None,
) -> None:
    """Validate payload bounds, forbidden credential files, and secret token patterns."""
    cfg = get_config()
    limit = max_chars or cfg["max_payload_chars"]
    combined_parts = [payload_text or ""]
    if evidence:
        if not isinstance(evidence, list):
            raise ValueError("evidence must be a list of {'source': ..., 'excerpt': ...} objects")
        combined_parts.append(json.dumps(evidence, ensure_ascii=False))
    combined = "\n".join(combined_parts)

    if len(combined) > limit:
        raise ValueError(f"Payload length ({len(combined)} chars) exceeds limit ({limit} chars); pass focused excerpts.")

    for regex, label in _SECRET_PATTERNS:
        if regex.search(combined):
            raise ValueError(f"Compliance guard blocked payload: detected {label}. Never transmit credentials or tokens.")

    for path_list_name, path_list in (
        ("allowed_read_paths", allowed_read_paths or []),
        ("allowed_write_paths", allowed_write_paths or []),
    ):
        for p in path_list:
            if is_forbidden_credential_path(p):
                raise ValueError(f"Compliance guard blocked {path_list_name}: '{p}' is a protected credential/secret file.")


def compute_fingerprint(
    sender: str,
    recipient: str,
    subject: str,
    body: str,
    evidence: Optional[List[Dict[str, Any]]] = None,
    thread_id: Optional[str] = None,
    in_reply_to: Optional[str] = None,
) -> str:
    canonical = json.dumps(
        {
            "sender": sender,
            "recipient": recipient,
            "thread_id": thread_id or "",
            "in_reply_to": in_reply_to or "",
            "subject": (subject or "").strip(),
            "body": (body or "").strip(),
            "evidence": evidence or [],
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


CONNECTION_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
"""

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS mesh_schema_history (
    revision INTEGER PRIMARY KEY,
    app_version TEXT NOT NULL,
    applied_at REAL NOT NULL,
    origin TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS threads (
    thread_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_by TEXT NOT NULL,
    authorization_source TEXT NOT NULL,
    production_writer TEXT NOT NULL DEFAULT 'coordinator',
    status TEXT NOT NULL DEFAULT 'open',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS messages (
    message_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES threads(thread_id),
    seq INTEGER NOT NULL,
    sender TEXT NOT NULL,
    recipient TEXT NOT NULL,
    in_reply_to TEXT,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    evidence_json TEXT NOT NULL DEFAULT '[]',
    allowed_read_paths_json TEXT NOT NULL DEFAULT '[]',
    allowed_write_paths_json TEXT NOT NULL DEFAULT '[]',
    authorization_source TEXT NOT NULL DEFAULT '',
    input_fingerprint TEXT NOT NULL,
    hop_depth INTEGER NOT NULL DEFAULT 0,
    delivery_status TEXT NOT NULL DEFAULT 'unread',
    review_status TEXT NOT NULL DEFAULT 'draft',
    created_at REAL NOT NULL,
    read_at REAL,
    replied_at REAL
);

CREATE INDEX IF NOT EXISTS idx_messages_sender_recent ON messages(sender, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_thread_seq ON messages(thread_id, seq);
CREATE INDEX IF NOT EXISTS idx_messages_recipient_status ON messages(recipient, delivery_status, created_at);
CREATE INDEX IF NOT EXISTS idx_messages_in_reply_to ON messages(in_reply_to);
CREATE INDEX IF NOT EXISTS idx_messages_fingerprint ON messages(input_fingerprint);

CREATE TABLE IF NOT EXISTS usage_reports (
    message_id TEXT PRIMARY KEY REFERENCES messages(message_id) ON DELETE CASCADE,
    scope TEXT NOT NULL CHECK(scope IN ('turn','last_request')),
    token_count INTEGER CHECK(token_count BETWEEN 0 AND 1000000000000),
    cost_usd TEXT,
    observed_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS broadcast_reads (
    message_id TEXT NOT NULL REFERENCES messages(message_id),
    agent_id TEXT NOT NULL,
    read_at REAL NOT NULL,
    PRIMARY KEY (message_id, agent_id)
);

CREATE TABLE IF NOT EXISTS peer_sessions (
    thread_id TEXT NOT NULL REFERENCES threads(thread_id),
    harness TEXT NOT NULL,
    native_session_id TEXT NOT NULL,
    workdir TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (thread_id, harness)
);

CREATE TABLE IF NOT EXISTS delegation_receipts (
    request_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    message_id TEXT,
    reply_message_id TEXT,
    sender TEXT NOT NULL,
    target_harness TEXT NOT NULL,
    native_session_id TEXT,
    permission_mode TEXT NOT NULL,
    authorization_source TEXT NOT NULL,
    input_fingerprint TEXT NOT NULL,
    hop_depth INTEGER NOT NULL,
    status TEXT NOT NULL,
    exit_code INTEGER,
    output_sha256 TEXT,
    output_file TEXT,
    diagnostic_file TEXT,
    elapsed_seconds REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
"""


MISSION_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS missions (
    mission_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES threads(thread_id),
    title TEXT NOT NULL,
    brief_json TEXT NOT NULL,
    participants_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    lead TEXT,
    charter_json TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_missions_thread ON missions(thread_id);

CREATE TABLE IF NOT EXISTS mission_jobs (
    job_id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id),
    phase TEXT NOT NULL,
    agent TEXT NOT NULL,
    status TEXT NOT NULL,
    request_message_id TEXT,
    reply_message_id TEXT,
    error TEXT,
    started_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mission_jobs_mission ON mission_jobs(mission_id, phase);

CREATE TABLE IF NOT EXISTS job_dispatch (
    job_id TEXT PRIMARY KEY REFERENCES mission_jobs(job_id) ON DELETE CASCADE,
    mode TEXT NOT NULL,
    timeout_sec INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS mcp_activity (
    agent_id TEXT PRIMARY KEY,
    initialized_at REAL,
    tools_listed_at REAL
);

CREATE TABLE IF NOT EXISTS member_holds (
    thread_id TEXT NOT NULL REFERENCES threads(thread_id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    paused_at REAL NOT NULL,
    PRIMARY KEY(thread_id, agent_id)
);

CREATE TABLE IF NOT EXISTS directive_batches (
    message_id TEXT PRIMARY KEY REFERENCES messages(message_id) ON DELETE CASCADE,
    batch_id TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS directive_effects (
    message_id TEXT PRIMARY KEY REFERENCES messages(message_id) ON DELETE CASCADE,
    reply_id TEXT NOT NULL UNIQUE REFERENCES messages(message_id) ON DELETE CASCADE,
    effect TEXT NOT NULL CHECK(effect IN ('applied_current','deferred','not_applied'))
);

CREATE TABLE IF NOT EXISTS agent_presence (
    agent_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'online',
    active_thread_id TEXT,
    note TEXT NOT NULL DEFAULT '',
    last_seen_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS delivery_claims (
    message_id TEXT PRIMARY KEY REFERENCES messages(message_id),
    agent_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS agents (
    agent_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '#38bdf8',
    transport TEXT NOT NULL DEFAULT 'mcp_stdio',
    default_role TEXT NOT NULL DEFAULT '协作智能体',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS live_streams (
    thread_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    in_reply_to TEXT,
    phase TEXT NOT NULL DEFAULT 'streaming',
    status_note TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (thread_id, agent_id)
);

CREATE TABLE IF NOT EXISTS model_traces (
    scope_key TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    thread_id TEXT NOT NULL DEFAULT '',
    requested_model TEXT NOT NULL DEFAULT '',
    requested_effort TEXT NOT NULL DEFAULT '',
    actual_model TEXT NOT NULL DEFAULT '',
    actual_effort TEXT NOT NULL DEFAULT '',
    next_pending_model TEXT NOT NULL DEFAULT '',
    next_pending_effort TEXT NOT NULL DEFAULT '',
    verification TEXT NOT NULL DEFAULT 'unconfirmed',
    updated_at REAL NOT NULL
);

-- Keep delivery-time choices separate from a later preference change.
CREATE TABLE IF NOT EXISTS model_turns (
    message_id TEXT PRIMARY KEY REFERENCES messages(message_id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    requested_model TEXT NOT NULL DEFAULT '',
    requested_effort TEXT NOT NULL DEFAULT '',
    actual_model TEXT NOT NULL DEFAULT '',
    actual_effort TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL,
    completed_at REAL
);
CREATE INDEX IF NOT EXISTS idx_model_turns_thread ON model_turns(agent_id, thread_id, started_at DESC);

CREATE TABLE IF NOT EXISTS mission_policies (
    mission_id TEXT PRIMARY KEY REFERENCES missions(mission_id) ON DELETE CASCADE,
    workflow_mode TEXT NOT NULL DEFAULT 'full_team',
    preset TEXT NOT NULL DEFAULT '',
    auto_advance INTEGER NOT NULL DEFAULT 0,
    include_review INTEGER NOT NULL DEFAULT 1,
    anonymous_review INTEGER NOT NULL DEFAULT 0,
    preferred_lead TEXT NOT NULL DEFAULT '',
    dispatch_mode TEXT NOT NULL DEFAULT 'interactive',
    paused_reason TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS mission_ledger (
    entry_id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    category TEXT NOT NULL,
    summary TEXT NOT NULL,
    source_message_id TEXT,
    author TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mission_ledger_mission ON mission_ledger(mission_id, created_at);

CREATE TABLE IF NOT EXISTS mission_claims (
    claim_id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    source_message_id TEXT NOT NULL,
    author_agent TEXT NOT NULL,
    claim_text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    rationale TEXT NOT NULL DEFAULT '',
    verification_method TEXT NOT NULL DEFAULT '',
    reviewed_by TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mission_claims_mission ON mission_claims(mission_id, created_at);

CREATE TABLE IF NOT EXISTS mission_disputes (
    entry_id TEXT PRIMARY KEY REFERENCES mission_ledger(entry_id) ON DELETE CASCADE,
    claim_a TEXT NOT NULL REFERENCES mission_claims(claim_id) ON DELETE CASCADE,
    claim_b TEXT NOT NULL REFERENCES mission_claims(claim_id) ON DELETE CASCADE,
    verification_method TEXT NOT NULL,
    CHECK(claim_a != claim_b)
);

CREATE TABLE IF NOT EXISTS mission_worktrees (
    worktree_id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    repo_root TEXT NOT NULL,
    worktree_path TEXT NOT NULL,
    branch_name TEXT NOT NULL,
    base_commit TEXT NOT NULL,
    allowed_paths_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'active',
    applied_patch_path TEXT NOT NULL DEFAULT '',
    test_status TEXT NOT NULL DEFAULT 'not_run',
    test_summary TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(mission_id, agent_id)
);
CREATE INDEX IF NOT EXISTS idx_mission_worktrees_mission ON mission_worktrees(mission_id, status);

CREATE TABLE IF NOT EXISTS mission_applied_files (
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    repo_root TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    digest TEXT NOT NULL,
    PRIMARY KEY (mission_id, repo_root, relative_path)
);
CREATE TABLE IF NOT EXISTS worktree_checks (
    worktree_id TEXT PRIMARY KEY,
    tested_preview TEXT NOT NULL DEFAULT '',
    applied_preview TEXT NOT NULL DEFAULT '',
    applied_files TEXT NOT NULL DEFAULT '[]',
    patch_sha256 TEXT NOT NULL DEFAULT '',
    dispatch_message_id TEXT NOT NULL DEFAULT ''
);
"""

V2_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS adapter_capabilities (
    agent_id TEXT PRIMARY KEY,
    protocol_version TEXT NOT NULL DEFAULT '2.0',
    adapter_version TEXT NOT NULL DEFAULT '',
    runtime_plugin_version TEXT NOT NULL DEFAULT '',
    transport TEXT NOT NULL DEFAULT '',
    capabilities_json TEXT NOT NULL DEFAULT '{}',
    handshake_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS cancel_requests (
    cancel_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES threads(thread_id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    in_reply_to TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','delivered','confirmed','unsupported','failed')),
    detail TEXT NOT NULL DEFAULT '',
    requested_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cancel_requests_agent ON cancel_requests(agent_id, status, requested_at);

CREATE TABLE IF NOT EXISTS mission_stages (
    stage_id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    stage_order INTEGER NOT NULL,
    name TEXT NOT NULL,
    stage_type TEXT NOT NULL CHECK(stage_type IN ('proposal','review','verify','synthesis','arbitration','custom')),
    participants_json TEXT NOT NULL DEFAULT '[]',
    prompt_template TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','running','completed','failed','skipped')),
    output_summary TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(mission_id, stage_order)
);
CREATE INDEX IF NOT EXISTS idx_mission_stages_mission ON mission_stages(mission_id, stage_order);

CREATE TABLE IF NOT EXISTS subtasks (
    subtask_id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    parent_subtask_id TEXT REFERENCES subtasks(subtask_id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    assignee TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT 'user',
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','dispatched','completed','failed','cancelled')),
    request_message_id TEXT,
    reply_message_id TEXT,
    result_summary TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_subtasks_mission ON subtasks(mission_id, created_at);
"""

_V2_REQUIRED_TABLES = frozenset({
    "mesh_schema_history", "threads", "messages", "usage_reports", "broadcast_reads",
    "peer_sessions", "delegation_receipts", "missions", "mission_jobs", "job_dispatch",
    "mcp_activity", "member_holds", "directive_batches", "directive_effects",
    "agent_presence", "delivery_claims", "agents", "live_streams", "model_traces",
    "model_turns", "mission_policies", "mission_ledger", "mission_claims",
    "mission_disputes", "mission_worktrees", "mission_applied_files", "worktree_checks",
    "adapter_capabilities", "cancel_requests", "mission_stages", "subtasks",
})

BUILTIN_AGENTS = [
    ("antigravity", "Antigravity", "#4f8cff", "mcp_watch", "全局规划、跨端编排与可视化验收"),
    ("codex", "OpenAI Codex", "#10b981", "codex_mesh", "深度代码审计、沙箱补丁验证与测试收敛"),
    ("dsh", "DeepSeek DSH", "#a855f7", "dsh_plugin", "长上下文推演、复杂分支推理与独立复核"),
]

_AGENT_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")


def may_read_mission(mission: Dict[str, Any], actor: str) -> bool:
    """Keep console access and the task's own participants, lead, and creator."""
    who = (actor or "").strip().lower()
    if not who:
        return False
    if who == "user":
        return True
    actors = [*(mission.get("participants") or []), mission.get("lead"),
              (mission.get("brief") or {}).get("created_via_mcp_agent")]
    return any(who == str(agent or "").strip().lower() for agent in actors)


def _mission_visible_to(participants_json, lead, brief_json, actor):
    """Filter mission rows before inbox acknowledgements, ordering and limits."""
    if actor == "user":
        return True
    participants = json.loads(participants_json or "[]")
    if actor in participants or actor == lead:
        return True
    brief = json.loads(brief_json or "{}")
    return may_read_mission({"participants": participants, "lead": lead, "brief": brief}, actor)


class BridgeBus:
    def __init__(self, db_path: Optional[str] = None) -> None:
        self._transaction_state = threading.local()
        self.db_path = Path(db_path or get_config()["db_path"]).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    # ------------------------------------------------------------------ missions
    def _format_mission(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["brief"] = json.loads(d.pop("brief_json") or "{}")
        d["participants"] = json.loads(d.pop("participants_json") or "[]")
        raw_charter = d.pop("charter_json", None)
        d["charter"] = json.loads(raw_charter) if raw_charter else None
        return d

    def create_mission(
        self,
        *,
        title: str,
        brief: Dict[str, Any],
        participants: List[str],
        authorization_source: str = "User mission console",
    ) -> Dict[str, Any]:
        title = (title or "").strip()
        if not title:
            raise ValueError("Mission title is required.")
        parts = [p.lower().strip() for p in participants if p]
        known = set(self.registered_agent_ids())
        bad = [p for p in parts if p not in known]
        if bad or not parts:
            raise ValueError(f"Participants must be a non-empty subset of registered agents {sorted(known)} (got {participants}).")
        roles = brief.get("roles", {})
        from mesh_advice import validate_brief
        validate_brief(brief.get("stage_advice", {}), parts)
        if not isinstance(roles,dict) or any(
            agent not in parts or not isinstance(role,str) or not 1 <= len(role.strip()) <= 120
            or any(ord(char) < 32 for char in role) for agent,role in roles.items()
        ):
            raise ValueError("每名参与成员的建议分工须为 1 至 120 字的单行文字")
        check_compliance_and_secrets(payload_text=title + "\n" + json.dumps(brief, ensure_ascii=False))
        mid = f"msn_{uuid.uuid4().hex[:10]}"
        now = time.time()
        with self.transaction() as conn:
            thread = self.ensure_thread(
                thread_id=f"thr_{mid}",
                title=f"[任务] {title}",
                created_by="user",
                authorization_source=authorization_source,
                production_writer="user",
                metadata={"mission_id": mid},
            )
            conn.execute(
                """
                INSERT INTO missions (mission_id, thread_id, title, brief_json, participants_json,
                                      status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'draft', ?, ?)
                """,
                (mid, thread["thread_id"], title, json.dumps(brief, ensure_ascii=False),
                 json.dumps(parts), now, now),
            )
        return self.get_mission(mid)  # type: ignore[return-value]

    def get_mission(self, mission_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            return self._format_mission(row) if row else None

    def get_mission_policy(self, mission_id: str) -> Dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM mission_policies WHERE mission_id = ?", (mission_id,)).fetchone()
        if row:
            d = dict(row)
            d["auto_advance"] = bool(d["auto_advance"])
            d["include_review"] = bool(d["include_review"])
            d["anonymous_review"] = bool(d["anonymous_review"])
            return d
        m = self.get_mission(mission_id)
        brief = (m or {}).get("brief") or {}
        parts = (m or {}).get("participants") or []
        return {
            "mission_id": mission_id,
            "workflow_mode": str(brief.get("workflow_mode") or "full_team"),
            "preset": str(brief.get("preset") or ""),
            "auto_advance": False,
            "include_review": brief.get("include_review") is not False,
            "anonymous_review": bool(brief.get("anonymous_review")),
            "preferred_lead": str((m or {}).get("lead") or (parts[0] if parts else "")),
            "dispatch_mode": str(brief.get("dispatch_mode") or "interactive"),
            "paused_reason": "",
            "updated_at": float((m or {}).get("updated_at") or 0.0),
        }

    def save_mission_policy(
        self,
        mission_id: str,
        *,
        workflow_mode: Optional[str] = None,
        preset: Optional[str] = None,
        auto_advance: Optional[bool] = None,
        include_review: Optional[bool] = None,
        anonymous_review: Optional[bool] = None,
        preferred_lead: Optional[str] = None,
        dispatch_mode: Optional[str] = None,
        paused_reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self.transaction() as conn:
            m_row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if not m_row:
                raise ValueError(f"Mission '{mission_id}' not found.")
            m = self._format_mission(m_row)
            p_row = conn.execute("SELECT * FROM mission_policies WHERE mission_id = ?", (mission_id,)).fetchone()
            if p_row:
                cur = {
                    "mission_id": p_row["mission_id"],
                    "workflow_mode": p_row["workflow_mode"],
                    "preset": p_row["preset"],
                    "auto_advance": bool(p_row["auto_advance"]),
                    "include_review": bool(p_row["include_review"]),
                    "anonymous_review": bool(p_row["anonymous_review"]),
                    "preferred_lead": p_row["preferred_lead"],
                    "dispatch_mode": p_row["dispatch_mode"],
                    "paused_reason": p_row["paused_reason"],
                }
            else:
                brief = m.get("brief") or {}
                parts = m.get("participants") or []
                cur = {
                    "mission_id": mission_id,
                    "workflow_mode": str(brief.get("workflow_mode") or "full_team"),
                    "preset": str(brief.get("preset") or ""),
                    "auto_advance": False,
                    "include_review": brief.get("include_review") is not False,
                    "anonymous_review": bool(brief.get("anonymous_review")),
                    "preferred_lead": str(m.get("lead") or (parts[0] if parts else "")),
                    "dispatch_mode": str(brief.get("dispatch_mode") or "interactive"),
                    "paused_reason": "",
                }
            if any(flag is not None and not isinstance(flag,bool) for flag in (auto_advance,include_review,anonymous_review)):
                raise ValueError("任务策略开关必须是布尔值")
            if workflow_mode is not None:
                wm = str(workflow_mode).strip().lower()
                if wm not in ("single", "quick_review", "full_team", "pipeline", "master_slave", "dispute_arbitration"):
                    raise ValueError("workflow_mode 必须为 single、quick_review、full_team、pipeline、master_slave 或 dispute_arbitration")
                if wm == "single" and len(m["participants"]) != 1:
                    raise ValueError("单智能体模式只能选择一名成员")
                cur["workflow_mode"] = wm
            if preset is not None:
                pr = str(preset).strip().lower()
                if pr not in ("", "quick_review", "deep_review", "cost_saving"):
                    raise ValueError("未知的任务预设模板")
                cur["preset"] = pr
            if auto_advance is not None:
                cur["auto_advance"] = bool(auto_advance)
            if include_review is not None:
                cur["include_review"] = bool(include_review)
            if anonymous_review is not None:
                cur["anonymous_review"] = bool(anonymous_review)
            if preferred_lead is not None:
                pl = str(preferred_lead).strip().lower()
                if pl and pl not in set(m["participants"]):
                    raise ValueError("首选主责必须在任务参与成员内")
                cur["preferred_lead"] = pl
            if dispatch_mode is not None:
                dm = str(dispatch_mode).strip().lower()
                if dm not in ("interactive", "headless"):
                    raise ValueError("dispatch_mode 必须为 interactive 或 headless")
                cur["dispatch_mode"] = dm
            if paused_reason is not None:
                cur["paused_reason"] = str(paused_reason).strip()[:200]
            now = time.time()
            conn.execute(
                """
                INSERT INTO mission_policies (
                    mission_id, workflow_mode, preset, auto_advance, include_review,
                    anonymous_review, preferred_lead, dispatch_mode, paused_reason, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mission_id) DO UPDATE SET
                    workflow_mode = excluded.workflow_mode,
                    preset = excluded.preset,
                    auto_advance = excluded.auto_advance,
                    include_review = excluded.include_review,
                    anonymous_review = excluded.anonymous_review,
                    preferred_lead = excluded.preferred_lead,
                    dispatch_mode = excluded.dispatch_mode,
                    paused_reason = excluded.paused_reason,
                    updated_at = excluded.updated_at
                """,
                (
                    mission_id,
                    cur["workflow_mode"],
                    cur["preset"],
                    1 if cur["auto_advance"] else 0,
                    1 if cur["include_review"] else 0,
                    1 if cur["anonymous_review"] else 0,
                    cur["preferred_lead"],
                    cur["dispatch_mode"],
                    cur["paused_reason"],
                    now,
                ),
            )
            cur["updated_at"] = now
            return cur

    def get_mission_by_thread(self, thread_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM missions WHERE thread_id = ?", (thread_id,)).fetchone()
            return self._format_mission(row) if row else None

    def list_missions(self, limit: int = 50, *, actor: str = "user") -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM missions WHERE mesh_can_read(participants_json, lead, brief_json, ?) "
                "ORDER BY updated_at DESC LIMIT ?", (actor, limit)
            ).fetchall()
            return [self._format_mission(r) for r in rows]

    def update_mission(self, mission_id: str, **fields: Any) -> Dict[str, Any]:
        allowed = {"status", "lead", "charter"}
        sets, params = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(f"Cannot update mission field '{k}'")
            if k == "charter":
                sets.append("charter_json = ?")
                params.append(json.dumps(v, ensure_ascii=False) if v is not None else None)
            else:
                sets.append(f"{k} = ?")
                params.append(v)
        sets.append("updated_at = ?")
        params.append(time.time())
        params.append(mission_id)
        with self._connect() as conn:
            cur = conn.execute(f"UPDATE missions SET {', '.join(sets)} WHERE mission_id = ?", params)
            if cur.rowcount == 0:
                raise ValueError(f"Mission '{mission_id}' not found.")
        return self.get_mission(mission_id)  # type: ignore[return-value]

    def transition_mission(self, mission_id: str, source: Tuple[str, ...], destination: str) -> bool:
        placeholders = ",".join("?" for _ in source)
        with self._connect() as conn:
            result = conn.execute(
                f"UPDATE missions SET status=?, updated_at=? WHERE mission_id=? AND status IN ({placeholders})",
                (destination, time.time(), mission_id, *source),
            )
            return result.rowcount == 1

    def create_job(self, mission_id: str, phase: str, agent: str, mode: str = "interactive", timeout_sec: int = 180) -> str:
        job_id = f"job_{uuid.uuid4().hex[:10]}"
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO mission_jobs (job_id, mission_id, phase, agent, status, started_at, updated_at)
                VALUES (?, ?, ?, ?, 'queued', ?, ?)
                """,
                (job_id, mission_id, phase, agent, now, now),
            )
            conn.execute("INSERT INTO job_dispatch VALUES (?, ?, ?)", (job_id, mode, timeout_sec))
        return job_id

    def update_job(self, job_id: str, *, expected_statuses: Optional[Tuple[str, ...]] = None, **fields: Any) -> bool:
        allowed = {"status", "request_message_id", "reply_message_id", "error"}
        sets, params = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(f"Cannot update job field '{k}'")
            sets.append(f"{k} = ?")
            params.append(v)
        sets.append("updated_at = ?")
        params.append(time.time())
        params.append(job_id)
        where = "WHERE job_id = ?"
        if expected_statuses:
            placeholders = ",".join("?" for _ in expected_statuses)
            where += f" AND status IN ({placeholders})"
            params.extend(expected_statuses)
        with self._connect() as conn:
            cur = conn.execute(f"UPDATE mission_jobs SET {', '.join(sets)} {where}", params)
            return cur.rowcount == 1

    def list_jobs(self, mission_id: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT j.*, d.mode, d.timeout_sec FROM mission_jobs j LEFT JOIN job_dispatch d USING(job_id) WHERE mission_id = ? ORDER BY started_at ASC", (mission_id,)
            ).fetchall()
            return [dict(r) for r in rows]

    def find_reply(self, message_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM messages WHERE in_reply_to = ? AND kind IN ('reply','proposal','review') ORDER BY created_at ASC LIMIT 1",
                (message_id,),
            ).fetchone()
            return self._format_message(row) if row else None

    def find_delivery_failure(self, message_id: str, agent_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM messages WHERE in_reply_to = ? AND sender = ? AND kind = 'status' "
                "AND (subject LIKE '%异常%' OR subject LIKE '%失败%') ORDER BY created_at DESC LIMIT 1",
                (message_id, agent_id),
            ).fetchone()
            return self._format_message(row) if row else None

    def list_receipts(self, thread_id: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM delegation_receipts WHERE thread_id = ? ORDER BY created_at ASC",
                (thread_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def note_mcp_request(self, agent_id: str, method: str) -> None:
        # A protocol handshake proves contact, never inbox polling or availability.
        column = {"initialize": "initialized_at", "tools/list": "tools_listed_at"}[method]
        with self._connect() as conn:
            conn.execute(f"INSERT INTO mcp_activity (agent_id, {column}) VALUES (?, ?) "
                         f"ON CONFLICT(agent_id) DO UPDATE SET {column} = excluded.{column}",
                         (agent_id, time.time()))

    def touch_presence(
        self,
        agent_id: str,
        *,
        status: str = "online",
        active_thread_id: Optional[str] = None,
        note: str = "",
    ) -> None:
        ag = agent_id.lower().strip()
        if ag in ("user", "broadcast") or not _AGENT_ID_RE.match(ag):
            return
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO agent_presence (agent_id, status, active_thread_id, note, last_seen_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(agent_id) DO UPDATE SET
                    status = excluded.status,
                    active_thread_id = COALESCE(excluded.active_thread_id, agent_presence.active_thread_id),
                    note = CASE WHEN excluded.note != '' THEN excluded.note ELSE agent_presence.note END,
                    last_seen_at = excluded.last_seen_at
                """,
                (ag, status, active_thread_id, note, time.time()),
            )

    def list_presence(self) -> Dict[str, Dict[str, Any]]:
        now = time.time()
        out: Dict[str, Dict[str, Any]] = {}
        with self._connect() as conn:
            activity = {r["agent_id"]:dict(r) for r in conn.execute("SELECT * FROM mcp_activity")}
            rows = conn.execute("SELECT * FROM agent_presence").fetchall()
            by_id = {r["agent_id"]: dict(r) for r in rows}
        for ag in self.registered_agent_ids():
            rec = by_id.get(ag)
            if not rec:
                out[ag] = {"agent_id": ag, "status": "offline", "seconds_ago": None, "active_thread_id": None, "note": ""}
            else:
                age = max(0.0, now - float(rec["last_seen_at"]))
                effective = rec["status"] if age <= 180 else "idle"
                out[ag] = {
                    "agent_id": ag,
                    "status": effective,
                    "seconds_ago": round(age, 1),
                    "active_thread_id": rec.get("active_thread_id"),
                    "note": rec.get("note", ""),
                    "last_seen_at": rec["last_seen_at"],
                }
            if ag in activity:
                out[ag]["mcp"] = {k[:-3]+"_seconds_ago":round(max(0, now-activity[ag][k]), 1) for k in
                                  ("initialized_at", "tools_listed_at") if activity[ag][k] is not None}
        return out

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection, None, None]:
        active = getattr(self._transaction_state, "connection", None)
        if active is not None:
            yield active
            return
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.create_function("mesh_can_read", 4, _mission_visible_to)
        conn.execute("PRAGMA busy_timeout = 15000;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection, None, None]:
        with self._connect() as conn:
            if conn.in_transaction:
                depth = getattr(self._transaction_state, "savepoint_depth", 0) + 1
                self._transaction_state.savepoint_depth = depth
                sp = f"mesh_sp_{depth}"
                conn.execute(f"SAVEPOINT {sp}")
                try:
                    yield conn
                    conn.execute(f"RELEASE SAVEPOINT {sp}")
                except BaseException:
                    try:
                        conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                        conn.execute(f"RELEASE SAVEPOINT {sp}")
                    except sqlite3.Error:
                        pass
                    raise
                finally:
                    self._transaction_state.savepoint_depth = depth - 1
                return
            conn.execute("BEGIN IMMEDIATE")
            self._transaction_state.connection = conn
            self._transaction_state.savepoint_depth = 0
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                del self._transaction_state.connection
                if hasattr(self._transaction_state, "savepoint_depth"):
                    del self._transaction_state.savepoint_depth

    def _init_db(self) -> None:
        with self._connect() as conn:
            # Reject future formats before changing journal mode or adding tables.
            current_rev = schema_revision(conn)
            existing_tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            # Fast read-only path: avoid write-lock churn when DB is already at current revision.
            # Ensure restored standalone snapshots (journal_mode=DELETE) are restored to WAL mode.
            if current_rev == SCHEMA_REVISION and _V2_REQUIRED_TABLES <= existing_tables:
                cr_cols = {r[1] for r in conn.execute("PRAGMA table_info(cancel_requests)").fetchall()}
                if "in_reply_to" not in cr_cols:
                    conn.execute("ALTER TABLE cancel_requests ADD COLUMN in_reply_to TEXT NOT NULL DEFAULT ''")
                jmode = conn.execute("PRAGMA journal_mode").fetchone()
                if not jmode or str(jmode[0]).lower() != "wal":
                    conn.execute("PRAGMA journal_mode = WAL;")
                return
            had_messages = "messages" in existing_tables
            origin = "upgrade" if current_rev > 0 else ("legacy" if had_messages else "new")
            # executescript commits any transaction opened by the caller on older
            # Python versions. Put BEGIN inside the same script as all the DDL.
            conn.executescript(CONNECTION_SQL + "BEGIN IMMEDIATE;\n" + SCHEMA_SQL + MISSION_SCHEMA_SQL + V2_SCHEMA_SQL)
            schema_revision(conn)
            now = time.time()
            for aid, dname, color, transport, role in BUILTIN_AGENTS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO agents (agent_id, display_name, color, transport, default_role, enabled, created_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?)
                    """,
                    (aid, dname, color, transport, role, now),
                )
            conn.execute(
                "INSERT OR IGNORE INTO mesh_schema_history(revision,app_version,applied_at,origin) "
                "VALUES(?,?,?,?)", (SCHEMA_REVISION, APP_VERSION, now, origin)
            )
            conn.commit()

    # ------------------------------------------------------------------ dynamic agent registry
    def list_agents(self, include_disabled: bool = False) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            sql = "SELECT * FROM agents" if include_disabled else "SELECT * FROM agents WHERE enabled = 1"
            sql += " ORDER BY created_at ASC, agent_id ASC"
            return [dict(r) for r in conn.execute(sql).fetchall()]

    def register_agent(
        self,
        *,
        agent_id: str,
        display_name: str,
        color: str = "#38bdf8",
        transport: str = "mcp_stdio",
        default_role: str = "协作智能体",
    ) -> Dict[str, Any]:
        aid = (agent_id or "").lower().strip()
        if aid in ("user", "broadcast", "all", "system") or not _AGENT_ID_RE.match(aid):
            raise ValueError("agent_id must be 2-32 chars [a-z0-9_-], starting with a letter, and not reserved.")
        dname = (display_name or "").strip() or aid
        if not re.match(r"^#[0-9a-fA-F]{6}$", color or ""):
            color = "#38bdf8"
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO agents (agent_id, display_name, color, transport, default_role, enabled, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(agent_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    color = excluded.color,
                    transport = excluded.transport,
                    default_role = excluded.default_role,
                    enabled = 1
                """,
                (aid, dname, color, transport.strip() or "mcp_stdio", default_role.strip() or "协作智能体", now),
            )
            return dict(conn.execute("SELECT * FROM agents WHERE agent_id = ?", (aid,)).fetchone())

    def registered_agent_ids(self) -> List[str]:
        return [a["agent_id"] for a in self.list_agents(include_disabled=False)]

    def get_agent(self, agent_id: str) -> Optional[Dict[str, Any]]:
        aid = (agent_id or "").lower().strip()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM agents WHERE agent_id = ?", (aid,)).fetchone()
            return dict(row) if row else None

    def is_agent_enabled(self, agent_id: str) -> bool:
        aid = (agent_id or "").lower().strip()
        if aid == "user":
            return True
        row = self.get_agent(aid)
        return bool(row and row.get("enabled") == 1)

    def set_agent_enabled(self, agent_id: str, enabled: bool, *, manual: bool = True) -> None:
        aid = (agent_id or "").lower().strip()
        val = 1 if enabled else (-1 if manual else 0)
        with self._connect() as conn:
            conn.execute("UPDATE agents SET enabled = ? WHERE agent_id = ?", (val, aid))

    def sync_catalog_roster(
        self,
        catalog_entries: List[Dict[str, Any]],
        *,
        enable_connected: bool = False,
        enable_agents: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Synchronize active Mesh `agents` (`enabled=1/0/-1`) with Switchboard `connected` toggles.

        Performs a read-only dirty check first so frequent `/api/overview` polls do not acquire write locks.
        Manually disabled/revoked agents (`enabled == -1`) are never silently re-enabled by passive polls
        or by enabling unrelated catalog entries.
        """
        allowed_enable = None if enable_agents is None else {str(a).lower().strip() for a in enable_agents}
        with self._connect() as conn:
            existing_rows = {
                r["agent_id"]: dict(r)
                for r in conn.execute(
                    "SELECT agent_id, display_name, color, transport, default_role, enabled FROM agents"
                ).fetchall()
            }
        to_upsert: List[tuple] = []
        to_disable: List[str] = []
        now = time.time()
        for item in catalog_entries:
            aid = str(item.get("agent_id") or "").lower().strip()
            if not aid:
                continue
            is_conn = bool(item.get("connected"))
            cur = existing_rows.get(aid)
            if is_conn:
                allow_reenable = enable_connected and (allowed_enable is None or aid in allowed_enable)
                # Preserve any non-enabled row (2.0.1 manual -1 OR legacy 2.0.0 0) across passive polls
                # or unrelated member connects until this specific member is explicitly enabled/reconnected.
                if cur and cur.get("enabled") != 1 and not allow_reenable:
                    continue
                dname = item.get("display_name") or aid
                color = item.get("color") or "#38bdf8"
                transport = item.get("transport") or "mcp_stdio"
                drole = item.get("default_role") or "协作智能体"
                cur_role = (cur.get("default_role") or "") if cur else ""
                eff_role = drole if (not cur or cur_role in ("", "协作智能体")) else cur_role
                if (not cur or not cur.get("enabled") or cur.get("display_name") != dname
                        or cur.get("color") != color or cur.get("transport") != transport
                        or cur.get("default_role") != eff_role):
                    to_upsert.append((aid, dname, color, transport, drole, now))
            elif cur and cur.get("enabled") == 1:
                to_disable.append(aid)

        if to_upsert or to_disable:
            with self.transaction() as conn:
                for row in to_upsert:
                    conn.execute(
                        """
                        INSERT INTO agents (agent_id, display_name, color, transport, default_role, enabled, created_at)
                        VALUES (?, ?, ?, ?, ?, 1, ?)
                        ON CONFLICT(agent_id) DO UPDATE SET
                            display_name = excluded.display_name,
                            color = excluded.color,
                            transport = excluded.transport,
                            default_role = CASE
                                WHEN agents.default_role = '' OR agents.default_role = '协作智能体'
                                THEN excluded.default_role
                                ELSE agents.default_role
                            END,
                            enabled = 1
                        """,
                        row,
                    )
                for aid in to_disable:
                    conn.execute("UPDATE agents SET enabled = 0 WHERE agent_id = ?", (aid,))
        return self.list_agents(include_disabled=False)

    def unregister_agent(self, agent_id: str) -> Dict[str, Any]:
        aid = (agent_id or "").lower().strip()
        builtin_ids = {b[0] for b in BUILTIN_AGENTS}
        if aid in builtin_ids:
            self.set_agent_enabled(aid, False)
            return {"agent_id": aid, "removed": True}
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM agents WHERE agent_id = ?", (aid,))
            conn.execute("DELETE FROM agent_presence WHERE agent_id = ?", (aid,))
            conn.execute("DELETE FROM mcp_activity WHERE agent_id = ?", (aid,))
            return {"agent_id": aid, "removed": cur.rowcount > 0}

    def ensure_thread(
        self,
        thread_id: Optional[str] = None,
        title: str = "Cross-Harness Collaboration",
        created_by: str = "antigravity",
        authorization_source: str = "User interactive session",
        production_writer: str = "antigravity",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        tid = thread_id or f"thr_{uuid.uuid4().hex[:12]}"
        if not isinstance(tid, str) or not _THREAD_ID_RE.fullmatch(tid):
            raise ValueError("Invalid thread_id: must be 1-80 alphanumeric, underscore, or hyphen characters.")
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO threads (
                    thread_id, title, created_by, authorization_source,
                    production_writer, status, created_at, updated_at, metadata_json
                ) VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?)
                """,
                (
                    tid,
                    title.strip() or "Cross-Harness Collaboration",
                    created_by,
                    authorization_source.strip() or "User interactive session",
                    production_writer,
                    now,
                    now,
                    json.dumps(metadata or {}, ensure_ascii=False),
                ),
            )
            return dict(conn.execute("SELECT * FROM threads WHERE thread_id = ?", (tid,)).fetchone())

    def send_message(
        self,
        *,
        sender: str,
        recipient: str,
        body: str,
        subject: str = "",
        kind: str = "question",
        thread_id: Optional[str] = None,
        thread_title: Optional[str] = None,
        in_reply_to: Optional[str] = None,
        evidence: Optional[List[Dict[str, Any]]] = None,
        allowed_read_paths: Optional[List[str]] = None,
        allowed_write_paths: Optional[List[str]] = None,
        authorization_source: str = "User interactive collaboration",
        production_writer: Optional[str] = None,
        hop_depth: Optional[int] = None,
        allow_duplicate: bool = False,
    ) -> Dict[str, Any]:
        sender = sender.lower().strip()
        recipient = recipient.lower().strip()
        kind = kind.lower().strip()

        # Resolve parent thread_id BEFORE checking bot-chat / mission boundaries so omitting thread_id cannot bypass guards
        parent_msg = None
        if in_reply_to:
            parent_msg = self.get_message(in_reply_to)
            if not parent_msg:
                raise ValueError(f"in_reply_to message '{in_reply_to}' does not exist.")
            if thread_id and thread_id != parent_msg["thread_id"]:
                raise ValueError("A reply must stay in the original message thread.")
            thread_id = thread_id or parent_msg["thread_id"]

        known_agents = set(self.registered_agent_ids())
        if thread_id and self.is_bot_chat(thread_id):
            if (sender,recipient) not in (("user","ds-bot"),("ds-bot","user")):
                raise ValueError("DS Bot 专用对话不可转投其他成员")
            known_agents.add("ds-bot")
        if thread_id and sender != "user":
            mission = self.get_mission_by_thread(thread_id)
            if mission:
                # Allow a previously-skipped/replaced member to deliver a late reply to its OWN
                # previously-addressed request (so Mesh can quarantine it in superseded_late_replies),
                # while strictly blocking excluded agents from injecting into other members' messages (SEC-3).
                is_own_late_reply = bool(parent_msg is not None and parent_msg.get("recipient") == sender)
                if not is_own_late_reply:
                    from mesh_evidence import require_mission_actor
                    require_mission_actor(mission, sender, "read_mission")
            else:
                with self._connect() as conn:
                    exists = conn.execute("SELECT 1 FROM threads WHERE thread_id = ?", (thread_id,)).fetchone()
                if exists and not self.can_actor_access_thread(thread_id, sender):
                    raise ValueError(f"无权向非参与线程 '{thread_id}' 发送消息")
        valid_senders = known_agents | {"user"}
        valid_recipients = known_agents | {"user", "broadcast"}
        if sender not in valid_senders:
            raise ValueError(f"Invalid sender '{sender}'. Expected one of {sorted(valid_senders)}")
        if recipient not in valid_recipients:
            raise ValueError(f"Invalid recipient '{recipient}'. Expected one of {sorted(valid_recipients)}")
        if sender == recipient:
            raise ValueError(f"Sender and recipient cannot both be '{sender}'.")
        if kind not in VALID_KINDS:
            raise ValueError(f"Invalid message kind '{kind}'. Expected one of {VALID_KINDS}")
        if not body or not body.strip():
            raise ValueError("Message body cannot be empty.")
        if not authorization_source or not authorization_source.strip():
            raise ValueError("authorization_source is required to maintain auditable collaboration.")

        check_compliance_and_secrets(
            payload_text=f"{subject}\n{body}",
            evidence=evidence,
            allowed_read_paths=allowed_read_paths,
            allowed_write_paths=allowed_write_paths,
        )

        env_hop = int(os.environ.get("AI_BRIDGE_HOP_DEPTH", "0"))
        effective_hop = hop_depth if hop_depth is not None else (
            (parent_msg["hop_depth"] + 1) if parent_msg else env_hop
        )
        if sender != "user" and kind not in ("reply", "status", "guidance"):
            depth = parent_msg["hop_depth"] + 1 if parent_msg else 0
            if thread_id and not parent_msg:
                with self._connect() as conn:
                    upstream = conn.execute(
                        "SELECT MAX(hop_depth) FROM messages WHERE thread_id=? AND recipient=? "
                        "AND kind NOT IN ('reply','status','guidance')", (thread_id, sender),
                    ).fetchone()[0]
                if upstream is not None:
                    depth = int(upstream) + 1
            effective_hop = max(effective_hop, env_hop, depth)
            if effective_hop >= get_config()["max_hops"]:
                raise ValueError("Automatic delegation hop limit reached.")

        thread = self.ensure_thread(
            thread_id=thread_id,
            title=thread_title or subject or body.strip().splitlines()[0][:80],
            created_by=sender,
            authorization_source=authorization_source,
            production_writer=production_writer or sender,
        )
        tid = thread["thread_id"]

        fingerprint = compute_fingerprint(
            sender=sender,
            recipient=recipient,
            subject=subject,
            body=body,
            evidence=evidence,
            thread_id=tid,
            in_reply_to=in_reply_to,
        )

        now = time.time()
        msg_id = f"msg_{uuid.uuid4().hex[:12]}"

        with self.transaction() as conn:
            if not allow_duplicate:
                dup = conn.execute(
                    """
                    SELECT message_id, created_at, delivery_status
                    FROM messages
                    WHERE input_fingerprint = ? AND thread_id = ?
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    (fingerprint, tid),
                ).fetchone()
                if dup:
                    raise ValueError(
                        f"Duplicate message fingerprint ({fingerprint[:12]}...) already exists as "
                        f"{dup['message_id']} in thread {tid} (status={dup['delivery_status']}). "
                        f"Inspect existing thread/receipt before resending, or pass allow_duplicate=True."
                    )

            next_seq = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM messages WHERE thread_id = ?",
                (tid,),
            ).fetchone()["next_seq"]

            review_status = "verified" if sender == "user" else "draft"
            conn.execute(
                """
                INSERT INTO messages (
                    message_id, thread_id, seq, sender, recipient, in_reply_to, kind,
                    subject, body, evidence_json, allowed_read_paths_json, allowed_write_paths_json,
                    authorization_source, input_fingerprint, hop_depth,
                    delivery_status, review_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'unread', ?, ?)
                """,
                (
                    msg_id,
                    tid,
                    next_seq,
                    sender,
                    recipient,
                    in_reply_to,
                    kind,
                    subject.strip(),
                    body,
                    json.dumps(evidence or [], ensure_ascii=False),
                    json.dumps(allowed_read_paths or [], ensure_ascii=False),
                    json.dumps(allowed_write_paths or [], ensure_ascii=False),
                    authorization_source.strip(),
                    fingerprint,
                    effective_hop,
                    review_status,
                    now,
                ),
            )

            if in_reply_to and kind in ("reply", "proposal", "review"):
                conn.execute(
                    """
                    UPDATE messages
                    SET delivery_status = 'replied',
                        read_at = COALESCE(read_at, ?),
                        replied_at = ?
                    WHERE message_id = ? AND (recipient = ? OR recipient = 'broadcast')
                      AND delivery_status != 'withdrawn'
                    """,
                    (now, now, in_reply_to, sender),
                )

            if sender != "user" and kind in ("reply", "status", "proposal", "review"):
                conn.execute(
                    "DELETE FROM live_streams WHERE thread_id = ? AND agent_id = ?",
                    (tid, sender),
                )

            conn.execute("UPDATE threads SET updated_at = ? WHERE thread_id = ?", (now, tid))

        return self.get_message(msg_id)  # type: ignore[return-value]

    def _format_message(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["evidence"] = json.loads(d.pop("evidence_json", "[]"))
        d["allowed_read_paths"] = json.loads(d.pop("allowed_read_paths_json", "[]"))
        d["allowed_write_paths"] = json.loads(d.pop("allowed_write_paths_json", "[]"))
        return d

    def get_message(self, message_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM messages WHERE message_id = ?", (message_id,)).fetchone()
            return self._format_message(row) if row else None

    def last_quota_rejection(self, agent_id):
        """Only signal a confirmed historical rejection. Never infer a live balance or a reset."""
        with self._connect() as conn:
            row = conn.execute("""SELECT kind,subject FROM messages WHERE sender=?
                AND in_reply_to IS NOT NULL AND (kind='reply' OR (kind='status' AND subject LIKE '%失败%'))
                ORDER BY created_at DESC, rowid DESC LIMIT 1""", (agent_id,)).fetchone()
            return bool(row and row[0]=="status" and "受额度限制" in row[1])

    def held_members(self, thread_id: str) -> List[str]:
        with self._connect() as conn:
            return [r[0] for r in conn.execute(
                "SELECT agent_id FROM member_holds WHERE thread_id=? ORDER BY agent_id", (thread_id,))]

    def is_bot_chat(self, thread_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT metadata_json FROM threads WHERE thread_id=?", (thread_id,)).fetchone()
            return bool(row and json.loads(row[0]).get("ds_bot_chat"))

    def fetch_inbox(
        self,
        agent_id: str,
        *,
        unread_only: bool = True,
        thread_id: Optional[str] = None,
        mark_read: bool = False,
        limit: int = 25,
        direct_only: bool = False,
        available_only: bool = False,
        bot_chat: bool = False,
    ) -> List[Dict[str, Any]]:
        agent_id = agent_id.lower().strip()
        params: List[Any] = [agent_id, agent_id]
        where = ["(m.recipient = ? OR (m.recipient = 'broadcast' AND m.sender != ?))"]
        # Apply before LIMIT. One held member must never starve another mission.
        where.append("""NOT EXISTS (SELECT 1 FROM member_holds h WHERE h.thread_id=m.thread_id
                       AND h.agent_id=m.recipient AND m.delivery_status='unread'
                       AND m.kind NOT IN ('reply','status','guidance'))""")
        if agent_id == "ds-bot":
            dedicated = "EXISTS (SELECT 1 FROM threads t WHERE t.thread_id=m.thread_id AND json_extract(t.metadata_json, '$.ds_bot_chat') IS NOT NULL)"
            where.append(dedicated if bot_chat else "NOT "+dedicated)
        if unread_only:
            where.append(
                "((m.recipient != 'broadcast' AND m.delivery_status = 'unread') OR "
                "(m.recipient = 'broadcast' AND NOT EXISTS ("
                "SELECT 1 FROM broadcast_reads br WHERE br.message_id = m.message_id AND br.agent_id = ?"
                ")))"
            )
            params.append(agent_id)
        if thread_id:
            where.append("m.thread_id = ?")
            params.append(thread_id)
        if direct_only:
            where.append("m.recipient != 'broadcast' AND m.kind NOT IN ('guidance','reply','status')")
        elif agent_id != "user":
            # Broadcasts in a mission follow its audience, including when the
            # caller fetches every thread and requests mark_read in one call.
            where.append("(m.recipient != 'broadcast' OR NOT EXISTS (SELECT 1 FROM missions ms "
                         "WHERE ms.thread_id=m.thread_id AND NOT mesh_can_read("
                         "ms.participants_json, ms.lead, ms.brief_json, ?)))")
            params.append(agent_id)
        if available_only:
            where.append("NOT EXISTS (SELECT 1 FROM delivery_claims c JOIN messages pending ON pending.message_id=c.message_id "
                         "WHERE c.agent_id=m.recipient AND pending.thread_id=m.thread_id AND c.expires_at>?)")
            params.append(time.time())
        params.append(max(1, min(limit, 100)))

        sql = f"""
            SELECT m.* FROM messages m
            WHERE {' AND '.join(where)}
            ORDER BY m.created_at ASC, m.seq ASC
            LIMIT ?
        """
        with (self.transaction() if mark_read else self._connect()) as conn:
            rows = conn.execute(sql, params).fetchall()
            messages = [self._format_message(r) for r in rows]
            if mark_read and messages:
                self.ack_messages(agent_id, [m["message_id"] for m in messages])
                for m in messages:
                    if m["recipient"] != "broadcast" and m["delivery_status"] == "unread":
                        m["delivery_status"] = "read"
            return messages

    def claim_delivery(self, agent_id: str, message_id: str, timeout_sec: int = 420) -> Optional[str]:
        now = time.time()
        claim_id = uuid.uuid4().hex
        with self.transaction() as conn:
            result = conn.execute(
                """INSERT INTO delivery_claims (message_id, agent_id, claim_id, expires_at)
                   SELECT m.message_id, m.recipient, ?, ? FROM messages m
                   WHERE m.message_id=? AND m.recipient=? AND m.delivery_status='unread'
                   AND NOT EXISTS (SELECT 1 FROM member_holds h WHERE h.thread_id=m.thread_id AND h.agent_id=m.recipient)
                   AND NOT EXISTS (SELECT 1 FROM delivery_claims d JOIN messages other ON other.message_id=d.message_id
                                   WHERE d.agent_id=m.recipient AND other.thread_id=m.thread_id AND d.expires_at>?)
                   ON CONFLICT(message_id) DO UPDATE SET claim_id=excluded.claim_id, expires_at=excluded.expires_at
                   WHERE delivery_claims.expires_at <= ?""",
                (claim_id, now + timeout_sec, message_id, agent_id, now, now),
            )
            if result.rowcount != 1:
                return None
            # Expire any stale cancel_requests for this (thread, agent) before starting a new turn.
            conn.execute(
                """UPDATE cancel_requests SET status = 'failed', detail = 'Expired by new turn', updated_at = ?
                   WHERE agent_id = ? AND status IN ('pending','delivered')
                     AND thread_id = (SELECT thread_id FROM messages WHERE message_id = ?)""",
                (now, agent_id, message_id),
            )
            if agent_id in ("codex", "dsh", "antigravity"):
                # Freeze the requested settings now, not when a delayed reply arrives.
                conn.execute("""
                    INSERT INTO model_turns (message_id,agent_id,thread_id,requested_model,requested_effort,started_at)
                    SELECT m.message_id,m.recipient,m.thread_id,
                           COALESCE(NULLIF(t.requested_model,''),d.requested_model,''),
                           COALESCE(CASE WHEN t.requested_model != '' THEN t.requested_effort END,d.requested_effort,''),?
                    FROM messages m
                    LEFT JOIN model_traces t ON t.scope_key=m.recipient || ':' || m.thread_id
                        AND NOT (m.recipient='antigravity' AND t.verification='host_reported')
                    LEFT JOIN model_traces d ON d.scope_key=m.recipient || ':default'
                    WHERE m.message_id=?
                    ON CONFLICT(message_id) DO UPDATE SET requested_model=excluded.requested_model,
                        requested_effort=excluded.requested_effort,started_at=excluded.started_at
                    WHERE model_turns.completed_at IS NULL
                """, (now,message_id))
            return claim_id

    def has_delivery_claim(self, agent_id: str, message_id: str, claim_id: str, *, allow_expired: bool = False) -> bool:
        with self._connect() as conn:
            if allow_expired:
                return conn.execute(
                    "SELECT 1 FROM delivery_claims WHERE agent_id=? AND message_id=? AND claim_id=?",
                    (agent_id, message_id, claim_id),
                ).fetchone() is not None
            return conn.execute(
                "SELECT 1 FROM delivery_claims WHERE agent_id=? AND message_id=? AND claim_id=? AND expires_at>?",
                (agent_id, message_id, claim_id, time.time()),
            ).fetchone() is not None

    def defer_delivery(self, agent_id: str, message_id: str, claim_id: str, retry_after: float) -> bool:
        with self._connect() as conn:
            result = conn.execute(
                "UPDATE delivery_claims SET expires_at=? WHERE message_id=? AND agent_id=? AND claim_id=? "
                "AND EXISTS (SELECT 1 FROM messages WHERE message_id=? AND delivery_status='unread')",
                (time.time() + retry_after, message_id, agent_id, claim_id, message_id),
            )
            return result.rowcount == 1

    def fail_delivery(self, agent_id: str, message_id: str, claim_id: str, error: str) -> bool:
        with self.transaction():
            return self._record_delivery_failure(agent_id, message_id, claim_id, error)

    def _record_delivery_failure(self, agent_id: str, message_id: str, claim_id: str, error: str) -> bool:
        original = self.get_message(message_id)
        if not original or original["recipient"] != agent_id:
            return False
        if self.find_delivery_failure(message_id, agent_id):
            return True
        if self.find_reply(message_id):
            return False
        if not self.has_delivery_claim(agent_id, message_id, claim_id, allow_expired=True):
            return False
        safe_error = str(error)[:1000]
        for secret_pattern, _ in _SECRET_PATTERNS:
            safe_error = secret_pattern.sub("[REDACTED]", safe_error)
        subject = f"[{agent_id} 投递或执行失败]"
        if agent_id == "codex" and safe_error.startswith("Codex 已送达，额度受限"):
            subject = "[Codex 已送达 · 受额度限制执行失败]"
        elif agent_id=="codex" and safe_error.startswith("Codex 额度受限，未确认接单"):
            subject = "[Codex 未确认接单 · 受额度限制执行失败]"
        self.send_message(sender=agent_id, recipient=original["sender"], kind="status", thread_id=original["thread_id"],
                          in_reply_to=message_id, subject=subject, body=safe_error or "投递失败")
        self.confirm_delivery(agent_id, message_id, claim_id, allow_expired=True)
        self.release_delivery(message_id, claim_id)
        return True

    def confirm_delivery(self, agent_id: str, message_id: str, claim_id: str, *, allow_expired: bool = False) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """UPDATE messages SET delivery_status='read', read_at=?
                   WHERE message_id=? AND recipient=? AND delivery_status='unread'
                   AND EXISTS (SELECT 1 FROM delivery_claims c WHERE c.message_id=messages.message_id
                               AND c.agent_id=? AND c.claim_id=? AND (c.expires_at>? OR ?))""",
                (time.time(), message_id, agent_id, agent_id, claim_id, time.time(), allow_expired),
            )
            return row.rowcount == 1

    def release_delivery(self, message_id: str, claim_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM delivery_claims WHERE message_id=? AND claim_id=?", (message_id, claim_id))

    def finish_http_delivery(self, agent_id: str, message_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM delivery_claims WHERE message_id=? AND agent_id=?", (message_id, agent_id))

    def ack_messages(self, agent_id: str, message_ids: List[str]) -> int:
        if not message_ids:
            return 0
        now = time.time()
        count = 0
        with self.transaction() as conn:
            for mid in message_ids:
                row = conn.execute(
                    "SELECT recipient, delivery_status FROM messages WHERE message_id = ?",
                    (mid,),
                ).fetchone()
                if not row:
                    continue
                if row["recipient"] == "broadcast":
                    conn.execute(
                        "INSERT OR IGNORE INTO broadcast_reads (message_id, agent_id, read_at) VALUES (?, ?, ?)",
                        (mid, agent_id.lower().strip(), now),
                    )
                    count += 1
                elif row["recipient"] == agent_id.lower().strip() and row["delivery_status"] == "unread":
                    conn.execute(
                        "UPDATE messages SET delivery_status = 'read', read_at = ? WHERE message_id = ?",
                        (now, mid),
                    )
                    count += 1
        return count

    def get_thread(self, thread_id: str, after_seq: int = 0) -> Dict[str, Any]:
        live = self.list_live_streams(thread_id)
        with self._connect() as conn:
            t_row = conn.execute("SELECT * FROM threads WHERE thread_id = ?", (thread_id,)).fetchone()
            if not t_row:
                raise ValueError(f"Thread '{thread_id}' not found.")
            m_rows = conn.execute(
                "SELECT * FROM messages WHERE thread_id = ? AND seq > ? ORDER BY seq ASC",
                (thread_id, after_seq),
            ).fetchall()
            s_rows = conn.execute(
                "SELECT harness, native_session_id, workdir, updated_at FROM peer_sessions WHERE thread_id = ?",
                (thread_id,),
            ).fetchall()
            thread_dict = dict(t_row)
            thread_dict["metadata"] = json.loads(thread_dict.pop("metadata_json", "{}"))
            return {
                "thread": thread_dict,
                "peer_sessions": {r["harness"]: dict(r) for r in s_rows},
                "messages": [self._format_message(r) for r in m_rows],
                "live_streams": live,
            }

    # ------------------------------------------------------------------ live streaming buffers
    def upsert_live_stream(
        self,
        thread_id: str,
        agent_id: str,
        *,
        body: str = "",
        mode: str = "replace",
        phase: str = "streaming",
        status_note: str = "",
        in_reply_to: Optional[str] = None,
    ) -> Dict[str, Any]:
        tid = (thread_id or "").strip()
        aid = (agent_id or "").lower().strip()
        if not tid or not aid:
            raise ValueError("thread_id and agent_id are required for live stream updates.")
        if body:
            check_compliance_and_secrets(payload_text=body)
        now = time.time()
        norm_mode = (mode or "replace").lower().strip()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM live_streams WHERE thread_id = ? AND agent_id = ?",
                (tid, aid),
            ).fetchone()
            started_at = float(existing["started_at"]) if existing else now
            prev_body = str(existing["body"] or "") if existing else ""
            prev_reply = existing["in_reply_to"] if existing else None
            prev_note = str(existing["status_note"] or "") if existing else ""

            if norm_mode == "append":
                next_body = (prev_body + body)[-60000:]
            elif norm_mode == "status":
                next_body = prev_body
            else:
                next_body = body[-60000:] if body else prev_body

            eff_reply = in_reply_to if in_reply_to is not None else prev_reply
            eff_note = status_note if status_note else prev_note

            conn.execute(
                """
                INSERT INTO live_streams (
                    thread_id, agent_id, in_reply_to, phase, status_note, body, started_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(thread_id, agent_id) DO UPDATE SET
                    in_reply_to = excluded.in_reply_to,
                    phase = excluded.phase,
                    status_note = excluded.status_note,
                    body = excluded.body,
                    updated_at = excluded.updated_at
                """,
                (tid, aid, eff_reply, phase or "streaming", eff_note, next_body, started_at, now),
            )
            row = conn.execute(
                "SELECT * FROM live_streams WHERE thread_id = ? AND agent_id = ?",
                (tid, aid),
            ).fetchone()
            return dict(row)

    def clear_live_stream(self, thread_id: str, agent_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM live_streams WHERE thread_id = ? AND agent_id = ?",
                ((thread_id or "").strip(), (agent_id or "").lower().strip()),
            )

    def prune_stale_live_streams(self, max_stale_sec: float = 120.0) -> int:
        cutoff = time.time() - max(15.0, float(max_stale_sec))
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM live_streams WHERE updated_at < ?", (cutoff,))
            return cur.rowcount

    def list_live_streams(self, thread_id: Optional[str] = None, max_stale_sec: float = 120.0) -> List[Dict[str, Any]]:
        cutoff = time.time() - max(15.0, float(max_stale_sec))
        with self._connect() as conn:
            if thread_id:
                rows = conn.execute(
                    "SELECT * FROM live_streams WHERE thread_id = ? AND updated_at >= ? ORDER BY started_at ASC",
                    (thread_id, cutoff),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM live_streams WHERE updated_at >= ? ORDER BY updated_at DESC",
                    (cutoff,),
                ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------ v2 adapter capabilities & cancel queue
    def record_adapter_handshake(
        self,
        agent_id: str,
        *,
        protocol_version: str = "2.0",
        adapter_version: str = "",
        runtime_plugin_version: str = "",
        transport: str = "",
        capabilities: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        aid = (agent_id or "").lower().strip()
        if not aid or not _AGENT_ID_RE.match(aid):
            raise ValueError("Invalid agent_id for adapter handshake.")
        def _clean_meta(raw: Any, *, max_len: int = 48) -> str:
            s = "".join(ch for ch in str(raw or "").strip() if 32 <= ord(ch) < 127)
            return s[:max_len]
        clean_proto = _clean_meta(protocol_version or "2.0", max_len=16) or "2.0"
        clean_ver = _clean_meta(adapter_version, max_len=48)
        clean_rt = _clean_meta(runtime_plugin_version, max_len=48)
        clean_tr = re.sub(r"[^A-Za-z0-9_.-]", "", _clean_meta(transport, max_len=48))
        now = time.time()
        caps_json = json.dumps(capabilities or {}, ensure_ascii=False)
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO adapter_capabilities (
                    agent_id, protocol_version, adapter_version, runtime_plugin_version,
                    transport, capabilities_json, handshake_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(agent_id) DO UPDATE SET
                    protocol_version = excluded.protocol_version,
                    adapter_version = excluded.adapter_version,
                    runtime_plugin_version = excluded.runtime_plugin_version,
                    transport = CASE WHEN excluded.transport != '' THEN excluded.transport ELSE adapter_capabilities.transport END,
                    capabilities_json = excluded.capabilities_json,
                    handshake_at = excluded.handshake_at
                """,
                (aid, clean_proto, clean_ver, clean_rt, clean_tr, caps_json, now),
            )
            row = conn.execute("SELECT * FROM adapter_capabilities WHERE agent_id = ?", (aid,)).fetchone()
        d = dict(row)
        d["capabilities"] = json.loads(d.pop("capabilities_json") or "{}")
        return d

    def list_adapter_handshakes(self) -> Dict[str, Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM adapter_capabilities").fetchall()
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            d["capabilities"] = json.loads(d.pop("capabilities_json") or "{}")
            out[d["agent_id"]] = d
        return out

    def queue_cancel_request(self, thread_id: str, agent_id: str, *, in_reply_to: str = "") -> Dict[str, Any]:
        tid = (thread_id or "").strip()
        aid = (agent_id or "").lower().strip()
        if not tid or not aid:
            raise ValueError("thread_id and agent_id are required.")
        now = time.time()
        with self.transaction() as conn:
            # Deduplicate any fresh active cancel request on the same (thread, agent)
            existing = conn.execute(
                """SELECT * FROM cancel_requests
                   WHERE thread_id = ? AND agent_id = ? AND status IN ('pending','delivered')
                     AND requested_at >= ? ORDER BY requested_at DESC LIMIT 1""",
                (tid, aid, now - 30.0),
            ).fetchone()
            if existing:
                return dict(existing)
            cid = f"cnl_{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO cancel_requests (cancel_id, thread_id, agent_id, in_reply_to, status, detail, requested_at, updated_at)
                VALUES (?, ?, ?, ?, 'pending', '', ?, ?)
                """,
                (cid, tid, aid, str(in_reply_to or ""), now, now),
            )
            row = conn.execute("SELECT * FROM cancel_requests WHERE cancel_id = ?", (cid,)).fetchone()
        return dict(row)

    def poll_cancel_requests(self, agent_id: str) -> List[Dict[str, Any]]:
        aid = (agent_id or "").lower().strip()
        now = time.time()
        cutoff = now - 30.0
        # Read-first: avoid taking BEGIN IMMEDIATE write lock on every idle 1.5s poll
        with self._connect() as conn:
            probe = conn.execute(
                "SELECT 1 FROM cancel_requests WHERE agent_id = ? AND status = 'pending' AND requested_at >= ? LIMIT 1",
                (aid, cutoff),
            ).fetchone()
        if not probe:
            return []
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM cancel_requests
                WHERE agent_id = ? AND status = 'pending' AND requested_at >= ?
                ORDER BY requested_at ASC
                """,
                (aid, cutoff),
            ).fetchall()
            if rows:
                conn.executemany(
                    "UPDATE cancel_requests SET status = 'delivered', updated_at = ? WHERE cancel_id = ?",
                    [(now, r["cancel_id"]) for r in rows],
                )
        return [dict(r) for r in rows]

    def expire_cancel_requests(self, thread_id: str, agent_id: str) -> int:
        now = time.time()
        with self.transaction() as conn:
            cur = conn.execute(
                """UPDATE cancel_requests SET status = 'failed', detail = 'Turn already finished', updated_at = ?
                   WHERE thread_id = ? AND agent_id = ? AND status IN ('pending','delivered')""",
                (now, (thread_id or "").strip(), (agent_id or "").lower().strip()),
            )
            return cur.rowcount

    def ack_cancel_request(
        self, agent_id: str, cancel_id: str, *, status: str = "confirmed", detail: str = ""
    ) -> Optional[Dict[str, Any]]:
        aid = (agent_id or "").lower().strip()
        st = status if status in ("confirmed", "unsupported", "failed") else "failed"
        now = time.time()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM cancel_requests WHERE cancel_id = ? AND agent_id = ?",
                (cancel_id, aid),
            ).fetchone()
            if not existing:
                return None
            # Idempotent guard: never overwrite a terminal cancel request or wipe a newer turn!
            if existing["status"] not in ("pending", "delivered"):
                return dict(existing)
            cur = conn.execute(
                """
                UPDATE cancel_requests SET status = ?, detail = ?, updated_at = ?
                WHERE cancel_id = ? AND agent_id = ? AND status IN ('pending', 'delivered')
                """,
                (st, str(detail or "")[:400], now, cancel_id, aid),
            )
            if cur.rowcount == 0:
                latest = conn.execute("SELECT * FROM cancel_requests WHERE cancel_id = ?", (cancel_id,)).fetchone()
                return dict(latest) if latest else None
            row = conn.execute("SELECT * FROM cancel_requests WHERE cancel_id = ?", (cancel_id,)).fetchone()
            if row and st == "confirmed":
                tid = row["thread_id"]
                req_mid = row["in_reply_to"] or ""
                if req_mid:
                    conn.execute(
                        "DELETE FROM live_streams WHERE thread_id = ? AND agent_id = ? AND COALESCE(in_reply_to, '') IN ('', ?)",
                        (tid, aid, req_mid),
                    )
                    conn.execute(
                        "DELETE FROM delivery_claims WHERE agent_id = ? AND message_id = ?",
                        (aid, req_mid),
                    )
                else:
                    conn.execute(
                        "DELETE FROM live_streams WHERE thread_id = ? AND agent_id = ?",
                        (tid, aid),
                    )
                    conn.execute(
                        """DELETE FROM delivery_claims
                           WHERE agent_id = ? AND message_id IN (SELECT message_id FROM messages WHERE thread_id = ?)""",
                        (aid, tid),
                    )
                if req_mid:
                    parent = self.get_message(req_mid)
                    if parent and parent["recipient"] == aid:
                        conn.execute(
                            "UPDATE messages SET delivery_status = 'read', read_at = COALESCE(read_at, ?) WHERE message_id = ? AND delivery_status = 'unread'",
                            (now, req_mid),
                        )
                        if not self.find_reply(req_mid) and not self.find_delivery_failure(req_mid, aid):
                            self.send_message(
                                sender=aid,
                                recipient=parent["sender"],
                                kind="status",
                                thread_id=tid,
                                in_reply_to=req_mid,
                                subject=f"[{aid} 本轮推理已中止失败]",
                                body=str(detail or "用户已中止本轮推理"),
                                authorization_source="User mid-turn cancel confirmation",
                                allow_duplicate=True,
                            )
        return dict(row) if row else None

    def get_cancel_request(self, cancel_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM cancel_requests WHERE cancel_id = ?", (cancel_id,)).fetchone()
        return dict(row) if row else None

    def can_actor_access_thread(self, thread_id: str, actor: str) -> bool:
        who = (actor or "").strip().lower()
        if who == "user":
            return True
        if not who or not thread_id:
            return False
        mission = self.get_mission_by_thread(thread_id)
        if mission:
            from mesh_evidence import require_mission_actor
            try:
                require_mission_actor(mission, who, "read_mission")
                return True
            except ValueError:
                return False
        if self.is_bot_chat(thread_id):
            return who == "ds-bot"
        with self._connect() as conn:
            trow = conn.execute("SELECT created_by FROM threads WHERE thread_id = ?", (thread_id,)).fetchone()
            if not trow:
                return False
            if (trow["created_by"] or "").strip().lower() == who:
                return True
            if conn.execute(
                "SELECT 1 FROM peer_sessions WHERE thread_id = ? AND harness = ? LIMIT 1",
                (thread_id, who),
            ).fetchone():
                return True
            if conn.execute(
                "SELECT 1 FROM messages WHERE thread_id = ? AND (sender = ? OR recipient IN (?, 'broadcast')) LIMIT 1",
                (thread_id, who, who),
            ).fetchone():
                return True
        return False

    def list_threads(self, status: Optional[str] = None, limit: int = 20, *, actor: str = "user") -> List[Dict[str, Any]]:
        who = (actor or "user").strip().lower()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT t.*, COUNT(m.message_id) AS message_count, COALESCE(MAX(m.seq), 0) AS latest_seq
                FROM threads t LEFT JOIN messages m ON t.thread_id = m.thread_id
                WHERE (? IS NULL OR t.status = ?) AND NOT EXISTS (
                    SELECT 1 FROM missions ms WHERE ms.thread_id=t.thread_id AND NOT
                    mesh_can_read(ms.participants_json, ms.lead, ms.brief_json, ?)
                )
                GROUP BY t.thread_id
                ORDER BY t.updated_at DESC
                """,
                (status or None, status, who),
            ).fetchall()
            result = []
            for r in rows:
                d = dict(r)
                d["metadata"] = json.loads(d.pop("metadata_json", "{}"))
                if who != "user" and not self.can_actor_access_thread(d["thread_id"], who):
                    continue
                result.append(d)
                if len(result) >= limit:
                    break
            return result

    def set_thread_status(self, thread_id: str, status: str) -> Dict[str, Any]:
        if status not in ("open", "archived"):
            raise ValueError(f"Invalid thread status '{status}'.")
        now = time.time()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE threads SET status = ?, updated_at = ? WHERE thread_id = ?",
                (status, now, thread_id),
            )
            if cur.rowcount == 0:
                raise ValueError(f"Thread '{thread_id}' not found.")
            row = conn.execute("SELECT * FROM threads WHERE thread_id = ?", (thread_id,)).fetchone()
        return dict(row)

    def archive_non_mission_threads(self) -> int:
        now = time.time()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE threads SET status = 'archived', updated_at = ?
                WHERE status = 'open'
                  AND thread_id NOT IN (SELECT thread_id FROM missions)
                """,
                (now,),
            )
            return int(cur.rowcount or 0)

    def wait_for_reply(
        self,
        message_id: str,
        timeout_sec: float = 120.0,
        poll_interval: float = 0.4,
        cancel_event: Optional[threading.Event] = None,
    ) -> Optional[Dict[str, Any]]:
        deadline = time.monotonic() + max(0.5, timeout_sec)
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return None
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM messages WHERE in_reply_to = ? ORDER BY created_at ASC LIMIT 1",
                    (message_id,),
                ).fetchone()
                if row:
                    return self._format_message(row)
            if time.monotonic() >= deadline:
                return None
            if cancel_event is not None:
                if cancel_event.wait(poll_interval):
                    return None
            else:
                time.sleep(poll_interval)

    def wait_for_inbox(
        self,
        agent_id: str,
        *,
        thread_id: Optional[str] = None,
        timeout_sec: float = 300.0,
        poll_interval: float = 0.5,
        mark_read: bool = False,
        direct_only: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[Dict[str, Any]]:
        ag = agent_id.lower().strip()
        deadline = time.monotonic() + max(0.5, timeout_sec)
        last_beat = -10.0
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return []
            now_mono = time.monotonic()
            if now_mono - last_beat >= 5.0:
                self.touch_presence(ag, status="listening", active_thread_id=thread_id, note="waiting on inbox")
                if thread_id:
                    with self._connect() as conn:
                        conn.execute(
                            "UPDATE peer_sessions SET updated_at = ? WHERE thread_id = ? AND harness = ?",
                            (time.time(), thread_id, ag),
                        )
                last_beat = now_mono
            raw = self.fetch_inbox(ag, unread_only=True, thread_id=thread_id, mark_read=False)
            if direct_only:
                bcasts = [m["message_id"] for m in raw if m["recipient"] == "broadcast"]
                if bcasts:
                    self.ack_messages(ag, bcasts)
                msgs = [m for m in raw if m["recipient"] == ag and m.get("kind") != "guidance"]
            else:
                msgs = raw
            if msgs:
                if mark_read:
                    with self.transaction():
                        # The pause or withdrawal may have committed during a long poll.
                        wanted = {m["message_id"] for m in msgs}
                        msgs = [m for m in self.fetch_inbox(ag,unread_only=True,thread_id=thread_id)
                                if m["message_id"] in wanted]
                        if not msgs:
                            continue
                        self.ack_messages(ag, [m["message_id"] for m in msgs])
                self.touch_presence(ag, status="online", active_thread_id=msgs[0]["thread_id"], note="processing message")
                return msgs
            if now_mono >= deadline:
                self.touch_presence(ag, status="online", active_thread_id=thread_id, note="poll window ended")
                return []
            if cancel_event is not None:
                if cancel_event.wait(poll_interval):
                    return []
            else:
                time.sleep(poll_interval)

    def update_review_status(self, message_id: str, review_status: str) -> Dict[str, Any]:
        if review_status not in VALID_REVIEW_STATUSES:
            raise ValueError(f"Invalid review_status '{review_status}'. Expected one of {VALID_REVIEW_STATUSES}")
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE messages SET review_status = ? WHERE message_id = ?",
                (review_status, message_id),
            )
            if cur.rowcount == 0:
                raise ValueError(f"Message '{message_id}' not found.")
        return self.get_message(message_id)  # type: ignore[return-value]

    def set_peer_session(self, thread_id: str, harness: str, native_session_id: str, workdir: str = "") -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO peer_sessions (thread_id, harness, native_session_id, workdir, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(thread_id, harness) DO UPDATE SET
                    native_session_id = excluded.native_session_id,
                    workdir = excluded.workdir,
                    updated_at = excluded.updated_at
                """,
                (thread_id, harness.lower(), native_session_id, workdir, time.time()),
            )

    def get_peer_session(self, thread_id: str, harness: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM peer_sessions WHERE thread_id = ? AND harness = ?",
                (thread_id, harness.lower()),
            ).fetchone()
            return dict(row) if row else None

    def record_model_trace(
        self,
        agent_id: str,
        *,
        thread_id: str = "",
        requested_model: Optional[str] = None,
        requested_effort: Optional[str] = None,
        actual_model: Optional[str] = None,
        actual_effort: Optional[str] = None,
        next_pending_model: Optional[str] = None,
        next_pending_effort: Optional[str] = None,
        verification: Optional[str] = None,
        message_id: str = "",
        source: str = "",
    ) -> Dict[str, Any]:
        """Persist genuine requested vs actual vs next-pending model execution trace."""
        aid = (agent_id or "").lower().strip()
        tid = (thread_id or "").strip()
        scope_key = f"{aid}:{tid}" if tid else f"{aid}:default"
        now = time.time()
        with self.transaction() as conn:
            existing = conn.execute("SELECT * FROM model_traces WHERE scope_key = ?", (scope_key,)).fetchone()
            cur = dict(existing) if existing else {
                "scope_key": scope_key,
                "agent_id": aid,
                "thread_id": tid,
                "requested_model": "",
                "requested_effort": "",
                "actual_model": "",
                "actual_effort": "",
                "next_pending_model": "",
                "next_pending_effort": "",
                "verification": "unconfirmed",
            }
            if message_id:
                if source == "native_guidance" and aid == "antigravity":
                    # A desktop-initiated turn never claimed an outbound request.
                    # Bind the observation only to its own mirrored status message.
                    conn.execute("""
                        INSERT OR IGNORE INTO model_turns
                            (message_id,agent_id,thread_id,requested_model,requested_effort,started_at)
                        SELECT message_id,sender,thread_id,?,?,? FROM messages
                        WHERE message_id=? AND sender=? AND thread_id=? AND recipient='user'
                          AND kind='status' AND authorization_source LIKE 'Antigravity native reply %'
                    """, (requested_model or "", requested_effort or "", now, message_id, aid, tid))
                turn = conn.execute(
                    "SELECT * FROM model_turns WHERE message_id=? AND agent_id=? AND thread_id=?",
                    (message_id,aid,tid),
                ).fetchone()
                if turn:
                    if turn["completed_at"] is not None:
                        return cur
                    # An explicit dispatch override is more precise than a stored default.
                    wanted = requested_model if requested_model is not None else turn["requested_model"]
                    effort = requested_effort if requested_effort is not None else turn["requested_effort"]
                    conn.execute("""UPDATE model_turns SET requested_model=?, requested_effort=?,
                        actual_model=?, actual_effort=?, source=?, completed_at=? WHERE message_id=?""",
                        (wanted,effort,actual_model or "",actual_effort or "",source,now,message_id))
                    # A preference change or a newer delivery must not be overwritten by an old response.
                    newer = conn.execute(
                        "SELECT 1 FROM model_turns WHERE agent_id=? AND thread_id=? AND started_at>? AND completed_at IS NOT NULL",
                        (aid,tid,turn["started_at"]),
                    ).fetchone()
                    if newer or (existing and existing["updated_at"] > turn["started_at"] and
                                 (existing["requested_model"],existing["requested_effort"]) != (wanted,effort)):
                        return cur
                    requested_model, requested_effort = wanted, effort
                    actual_model, actual_effort = actual_model or "", actual_effort or ""
            if requested_model is not None or requested_effort is not None:
                # An edit is a choice for a subsequent request. Retain the completed
                # turn in model_turns, but don't compare it to the new choice.
                if ((requested_model is not None and cur["requested_model"] != str(requested_model).strip()) or
                        (requested_effort is not None and cur["requested_effort"] != str(requested_effort).strip())):
                    cur.update(actual_model="", actual_effort="")
            if requested_model is not None:
                cur["requested_model"] = str(requested_model).strip()
            if requested_effort is not None:
                cur["requested_effort"] = str(requested_effort).strip()
            if actual_model is not None:
                cur["actual_model"] = str(actual_model).strip()
            if actual_effort is not None:
                cur["actual_effort"] = str(actual_effort).strip()
            if next_pending_model is not None:
                cur["next_pending_model"] = str(next_pending_model).strip()
            if next_pending_effort is not None:
                cur["next_pending_effort"] = str(next_pending_effort).strip()
            if verification is not None:
                cur["verification"] = str(verification).strip()
            conn.execute(
                """
                INSERT INTO model_traces (
                    scope_key, agent_id, thread_id,
                    requested_model, requested_effort,
                    actual_model, actual_effort,
                    next_pending_model, next_pending_effort,
                    verification, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope_key) DO UPDATE SET
                    requested_model = excluded.requested_model,
                    requested_effort = excluded.requested_effort,
                    actual_model = excluded.actual_model,
                    actual_effort = excluded.actual_effort,
                    next_pending_model = excluded.next_pending_model,
                    next_pending_effort = excluded.next_pending_effort,
                    verification = excluded.verification,
                    updated_at = excluded.updated_at
                """,
                (
                    scope_key, aid, tid,
                    cur["requested_model"], cur["requested_effort"],
                    cur["actual_model"], cur["actual_effort"],
                    cur["next_pending_model"], cur["next_pending_effort"],
                    cur["verification"], now,
                ),
            )
            row = conn.execute("SELECT * FROM model_traces WHERE scope_key = ?", (scope_key,)).fetchone()
            return dict(row)

    def latest_model_turn(self, agent_id: str, thread_id: str) -> Optional[Dict[str, Any]]:
        if not thread_id:
            return None
        with self._connect() as conn:
            row = conn.execute("""SELECT * FROM model_turns
                WHERE agent_id=? AND thread_id=? AND completed_at IS NOT NULL
                ORDER BY started_at DESC, rowid DESC LIMIT 1""", (agent_id.lower(),thread_id)).fetchone()
            return dict(row) if row else None

    def get_model_trace(self, agent_id: str, thread_id: str = "") -> Optional[Dict[str, Any]]:
        aid = (agent_id or "").lower().strip()
        tid = (thread_id or "").strip()
        scope_key = f"{aid}:{tid}" if tid else f"{aid}:default"
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM model_traces WHERE scope_key = ?", (scope_key,)).fetchone()
            if not row and tid:
                default_row = conn.execute(
                    "SELECT * FROM model_traces WHERE scope_key = ?", (f"{aid}:default",)
                ).fetchone()
                return dict(default_row) if default_row else None
            if (row and tid and not row["requested_model"]
                    and not (aid == "antigravity" and row["verification"] == "host_reported")):
                default_row = conn.execute(
                    "SELECT requested_model, requested_effort FROM model_traces WHERE scope_key = ?",
                    (f"{aid}:default",),
                ).fetchone()
                merged = dict(row)
                if default_row and default_row["requested_model"]:
                    merged["requested_model"] = default_row["requested_model"]
                    merged["requested_effort"] = default_row["requested_effort"]
                return merged
            return dict(row) if row else None

    def save_delegation_receipt(self, receipt: Dict[str, Any]) -> None:
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO delegation_receipts (
                    request_id, thread_id, message_id, reply_message_id, sender, target_harness,
                    native_session_id, permission_mode, authorization_source, input_fingerprint,
                    hop_depth, status, exit_code, output_sha256, output_file, diagnostic_file,
                    elapsed_seconds, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(request_id) DO UPDATE SET
                    reply_message_id = excluded.reply_message_id,
                    native_session_id = excluded.native_session_id,
                    status = excluded.status,
                    exit_code = excluded.exit_code,
                    output_sha256 = excluded.output_sha256,
                    output_file = excluded.output_file,
                    diagnostic_file = excluded.diagnostic_file,
                    elapsed_seconds = excluded.elapsed_seconds,
                    updated_at = excluded.updated_at
                """,
                (
                    receipt["request_id"],
                    receipt["thread_id"],
                    receipt.get("message_id"),
                    receipt.get("reply_message_id"),
                    receipt["sender"],
                    receipt["target_harness"],
                    receipt.get("native_session_id"),
                    receipt["permission_mode"],
                    receipt["authorization_source"],
                    receipt["input_fingerprint"],
                    receipt.get("hop_depth", 0),
                    receipt["status"],
                    receipt.get("exit_code"),
                    receipt.get("output_sha256"),
                    receipt.get("output_file"),
                    receipt.get("diagnostic_file"),
                    receipt.get("elapsed_seconds"),
                    receipt.get("created_at", now),
                    now,
                ),
            )

    def bus_summary(self) -> Dict[str, Any]:
        with self._connect() as conn:
            total_threads = conn.execute("SELECT COUNT(*) AS c FROM threads").fetchone()["c"]
            total_messages = conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()["c"]
            total_receipts = conn.execute("SELECT COUNT(*) AS c FROM delegation_receipts").fetchone()["c"]
            unread_by_agent = {}
            for agent in self.registered_agent_ids():
                unread_by_agent[agent] = len(self.fetch_inbox(agent, unread_only=True, mark_read=False, limit=100))
            return {
                "db_path": str(self.db_path),
                "total_threads": total_threads,
                "total_messages": total_messages,
                "total_delegation_receipts": total_receipts,
                "unread_inbox_counts": unread_by_agent,
            }
