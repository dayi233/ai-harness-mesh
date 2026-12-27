"""Controlled parallel development via isolated Git worktrees, conflict detection, selective adoption, rollback, and unified testing (1.8.0)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from bridge_bus import BridgeBus, _FORBIDDEN_FILE_NAMES, _SECRET_PATTERNS
from bridge_config import (
    STATE_DIR,
    build_minimal_child_env,
    is_frozen_binary,
    is_symlink_or_junction,
    local_process_lock,
    safe_which,
    system_exe,
)
from mesh_recovery import redact_diagnostic_text, write_failure_kind
from mesh_workspace import validate_write_paths

WORKTREE_ROOT = STATE_DIR / "worktrees"
_MISSION_ID_RE = re.compile(r"^msn_[a-f0-9]{6,32}$")
_AGENT_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_SHELL_METACHARS = re.compile(r"[;&|`$<>\r\n%^!()]")
_NO_WIN = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_WORKTREE_LOCK = threading.Lock()

# Strict allowlist for human-triggered test commands (prevents arbitrary program execution).
_ALLOWED_TEST_RUNNERS = {
    "pytest": None,
    "ctest": None,
    "python": ("-m",),
    "python3": ("-m",),
    "py": ("-m",),
    "node": ("--test",),
    "npm": ("test", "run"),
    "pnpm": ("test", "run"),
    "yarn": ("test",),
    "cargo": ("test",),
    "go": ("test",),
    "dotnet": ("test",),
    "mvn": ("test",),
    "gradle": ("test",),
}
_ALLOWED_PYTHON_TEST_MODULES = {"unittest", "pytest", "doctest"}


def _git(
    cwd: str | Path,
    args: List[str],
    *,
    input_bytes: Optional[bytes] = None,
    timeout: int = 30,
    env_extra: Optional[Dict[str, str]] = None,
) -> subprocess.CompletedProcess:
    git_exe = safe_which("git")
    if not git_exe:
        raise FileNotFoundError("git executable not found in trusted PATH")
    env = build_minimal_child_env(
        "git",
        extra={
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_LFS_SKIP_SMUDGE": "1",
            "GIT_ALLOW_PROTOCOL": "file",
            **(env_extra or {}),
        },
    )
    return subprocess.run(
        [
            git_exe,
            "-c", "core.fsmonitor=false",
            "-c", "core.hooksPath=.git/mesh-no-hooks",
            "-c", "protocol.ext.allow=never",
            "-C", str(cwd),
            *args,
        ],
        input=input_bytes,
        capture_output=True,
        creationflags=_NO_WIN,
        timeout=timeout,
        env=env,
    )


def _decode(data: Optional[bytes]) -> str:
    return (data or b"").decode("utf-8", errors="replace")


def _scrub(text: str, max_len: int = 40000) -> Tuple[str, bool]:
    cleaned = text or ""
    for pat, _ in _SECRET_PATTERNS:
        cleaned = pat.sub("[REDACTED]", cleaned)
    truncated = len(cleaned) > max_len
    if truncated:
        cleaned = cleaned[:max_len] + f"\n\n... [输出已截断至 {max_len} 字符]"
    return cleaned, truncated


def _parse_porcelain(raw: str) -> List[Dict[str, str]]:
    """Parse `git status --porcelain -z -uall` output safely, preserving BOTH destination and rename/copy source paths."""
    entries: List[Dict[str, str]] = []
    parts = raw.split("\0")
    i = 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        code = entry[:2]
        rel = entry[3:].replace("\\", "/").lstrip("/")
        old_rel = ""
        if code[0] in ("R", "C") or code[1] in ("R", "C"):
            if i < len(parts):
                old_rel = parts[i].replace("\\", "/").lstrip("/")
                i += 1
        if rel:
            item = {"code": code, "file": rel}
            if old_rel:
                item["old_file"] = old_rel
            entries.append(item)
    return entries


def _entry_paths(entry: Dict[str, str]) -> List[str]:
    out = [entry["file"]]
    if entry.get("old_file"):
        out.append(entry["old_file"])
    return out


def _mission_repo_candidate(mission: Dict[str, Any]) -> Optional[Path]:
    """Resolve candidate repo path strictly from human-mounted folders or human-created mission workdir.

    Never trusts an MCP-agent-supplied `workdir` without explicit human mounts.
    """
    brief = mission.get("brief") or {}
    mounts = [m for m in brief.get("mounts") or [] if isinstance(m, dict)]
    for mount in sorted(mounts, key=lambda m: m.get("mode") != "RW"):
        if isinstance(mount, dict) and mount.get("path"):
            p = Path(mount["path"])
            if p.is_absolute() and p.exists():
                return p.resolve()
    if brief.get("created_via_mcp_agent"):
        return None
    raw = str(brief.get("workdir") or "").strip()
    if raw:
        p = Path(raw)
        if p.is_absolute() and p.exists():
            return p.resolve()
    return None


def inspect_mission_git_isolation(
    bus: BridgeBus,
    mission_id: str,
    *,
    include_dirty_files: bool = True,
) -> Dict[str, Any]:
    """Determine whether a mission's workspace supports isolated Git worktrees or must fall back to single-writer."""
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")
    cand = _mission_repo_candidate(mission)
    if not cand or not safe_which("git"):
        return {
            "ok": True,
            "mission_id": mission_id,
            "git_available": False,
            "isolation_mode": "single_writer_fallback",
            "reason": "任务未配置人类挂载的 Git 工作区或目录，仅可采用单一写入者模式",
            "repo_root": "",
            "base_commit": "",
            "dirty_files": [],
            "ownership_overlaps": [],
        }

    top = _git(cand, ["rev-parse", "--show-toplevel"])
    if top.returncode != 0:
        return {
            "ok": True,
            "mission_id": mission_id,
            "git_available": False,
            "isolation_mode": "single_writer_fallback",
            "reason": "当前目录不是 Git 仓库，无隔离工作树条件，自动回退为单一写入者 + 其余成员审查",
            "repo_root": str(cand),
            "base_commit": "",
            "dirty_files": [],
            "ownership_overlaps": [],
        }

    repo_root = Path(_decode(top.stdout).strip()).resolve()
    head = _git(repo_root, ["rev-parse", "--verify", "HEAD"])
    if head.returncode != 0:
        return {
            "ok": True,
            "mission_id": mission_id,
            "git_available": False,
            "isolation_mode": "single_writer_fallback",
            "reason": "Git 仓库尚无初始提交 (HEAD)，无法切分隔离工作树，回退为单一写入者模式",
            "repo_root": str(repo_root),
            "base_commit": "",
            "dirty_files": [],
            "ownership_overlaps": [],
        }

    base_commit = _decode(head.stdout).strip()
    dirty_files: List[str] = []
    if include_dirty_files:
        raw_status = _git_bytes(repo_root, ["status", "--porcelain", "-z", "-uall"])
        for e in _parse_porcelain(_decode(raw_status)):
            for fp in _entry_paths(e):
                if Path(fp).name.lower() not in _FORBIDDEN_FILE_NAMES and fp not in dirty_files:
                    dirty_files.append(fp)
    overlaps = detect_scope_overlaps(mission, repo_root)
    return {
        "ok": True,
        "mission_id": mission_id,
        "git_available": True,
        "isolation_mode": "git_worktree",
        "reason": "已就绪：可为获授权成员创建独立 Git 工作树，保留主工作区原有未提交改动",
        "repo_root": str(repo_root),
        "base_commit": base_commit,
        "dirty_files": dirty_files,
        "ownership_overlaps": overlaps,
    }


def _member_effective_write_paths(mission: Dict[str, Any], agent_id: str, repo_root: Path) -> List[Path]:
    """Compute strict intersection of user-approved charter grants, RW mounts, and repo_root."""
    charter = mission.get("charter") or {}
    members = charter.get("members") or []
    aid = agent_id.lower().strip()
    mem = next((m for m in members if str(m.get("agent") or "").lower().strip() == aid), None)
    if not mem:
        return []
    raw_grants = list(mem.get("allowed_write_paths") or [])
    if not raw_grants:
        return []
    mounts = (mission.get("brief") or {}).get("mounts") or []
    if mounts:
        validated = validate_write_paths(mounts, raw_grants, grants=raw_grants)
    else:
        validated = [str(Path(p).resolve()) for p in raw_grants if Path(p).is_absolute() and Path(p).exists()]
    out: List[Path] = []
    for p_str in validated:
        p = Path(p_str).resolve()
        if p == repo_root or p.is_relative_to(repo_root):
            out.append(p)
    return out


def detect_scope_overlaps(mission: Dict[str, Any], repo_root: Path) -> List[Dict[str, Any]]:
    """Detect when multiple chartered members hold overlapping write path grants."""
    charter = mission.get("charter") or {}
    members = charter.get("members") or []
    grants_by_agent: Dict[str, List[Path]] = {}
    for mem in members:
        ag = str(mem.get("agent") or "").lower().strip()
        if not ag:
            continue
        paths = _member_effective_write_paths(mission, ag, repo_root)
        if paths:
            grants_by_agent[ag] = paths

    overlaps: List[Dict[str, Any]] = []
    agents = sorted(grants_by_agent.keys())
    for i in range(len(agents)):
        for j in range(i + 1, len(agents)):
            a, b = agents[i], agents[j]
            shared = []
            for pa in grants_by_agent[a]:
                for pb in grants_by_agent[b]:
                    if pa == pb or pa.is_relative_to(pb) or pb.is_relative_to(pa):
                        shared.append(
                            f"{pa.relative_to(repo_root).as_posix() or '.'} <-> {pb.relative_to(repo_root).as_posix() or '.'}"
                        )
            if shared:
                overlaps.append({"agents": [a, b], "paths": shared})
    return overlaps


def _require_human_actor(actor: str, op_name: str) -> None:
    if (actor or "").strip().lower() != "user":
        raise ValueError(f"操作 '{op_name}' 涉及代码工作树写入或合并，仅允许人类操作者通过总控制台执行")


def _safe_worktree_dir(mission_id: str, agent_id: str) -> Path:
    if not _MISSION_ID_RE.match(mission_id or "") or not _AGENT_ID_RE.match(agent_id or ""):
        raise ValueError("任务 ID 或成员 ID 格式无效")
    base = WORKTREE_ROOT.resolve()
    target = (base / mission_id / agent_id).resolve()
    if target != base / mission_id / agent_id or _has_symlink_component(base, f"{mission_id}/{agent_id}"):
        raise ValueError("工作树路径越界")
    return target


def _has_symlink_component(root_dir: Path, rel_path: str) -> bool:
    """Return True if rel_path or any parent directory beneath root_dir is a symlink/reparse point."""
    cur = root_dir
    for part in Path(rel_path).parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
            if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
                return True
        except OSError:
            return False
    return False


def _mission_lock_path(mission_id: str) -> Path:
    if not _MISSION_ID_RE.match(mission_id or ""):
        raise ValueError("任务 ID 格式无效")
    base = WORKTREE_ROOT.resolve()
    base.mkdir(parents=True, exist_ok=True)
    return base / f"{mission_id}.lock"


def provision_member_worktree(
    bus: BridgeBus,
    mission_id: str,
    agent_id: str,
    *,
    actor: str = "user",
) -> Dict[str, Any]:
    """Create an isolated Git worktree branched from HEAD for a chartered writable member."""
    _require_human_actor(actor, "provision_worktree")
    aid = (agent_id or "").strip().lower()
    with _WORKTREE_LOCK, local_process_lock(_mission_lock_path(mission_id)) as acquired:
        if not acquired:
            raise ValueError("当前任务有其他工作树操作正在进行，请稍后重试")
        mission = bus.get_mission(mission_id)
        if not mission:
            raise ValueError(f"Mission '{mission_id}' not found.")
        if mission["status"] in ("cancelled", "resolved"):
            raise ValueError("任务已结束，不可创建工作树")
        if not mission.get("charter"):
            raise ValueError("请先由人类签发任务章程并明确各成员写入范围，再创建隔离工作树")

        iso = inspect_mission_git_isolation(bus, mission_id)
        if iso["isolation_mode"] != "git_worktree":
            raise ValueError(iso["reason"])

        repo_root = Path(iso["repo_root"]).resolve()
        base_commit = iso["base_commit"]
        effective = _member_effective_write_paths(mission, aid, repo_root)
        if not effective:
            raise ValueError(f"成员 '{aid}' 在当前章程中未获授仓库内的可写路径（只读成员不可创建可写工作树）")

        wt_path = _safe_worktree_dir(mission_id, aid)
        branch_name = f"mesh/{mission_id}/{aid}"

        with bus._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM mission_worktrees WHERE mission_id = ? AND agent_id = ?",
                (mission_id, aid),
            ).fetchone()
        if existing and existing["status"] == "adopted":
            raise ValueError("请保留已采纳记录以便回退。如需继续开发，请另建任务。")
        if existing and existing["status"] == "active" and Path(existing["worktree_path"]).is_dir():
            return _working_scope(_format_wt_row(existing), mission)
        if existing and existing["status"] == "active":
            raise ValueError("已登记的工作树不在原位置，请先核对，避免覆盖未完成的派单")
        with bus._connect() as conn:
            other = conn.execute("""
                SELECT 1 FROM mission_worktrees WHERE mission_id=? AND status IN ('active','adopted')
                AND (base_commit<>? OR repo_root<>?) LIMIT 1
            """, (mission_id, base_commit, str(repo_root))).fetchone()
        if other:
            raise ValueError("仓库或基线已变化，请核对已建工作树，或从当前提交另建任务")
        if wt_path.exists() or not _git(repo_root, ["show-ref", "--verify", "--quiet", "refs/heads/" + branch_name]).returncode:
            raise ValueError("工作树路径或分支已存在。请先核对并明确清理旧工作树。")

        wt_path.parent.mkdir(parents=True, exist_ok=True)
        res = _git(repo_root, ["worktree", "add", "-b", branch_name, str(wt_path), base_commit])
        if res.returncode != 0:
            raise RuntimeError(f"创建 Git 隔离工作树失败：{redact_diagnostic_text(_decode(res.stderr) or _decode(res.stdout))}")

        wt_id = f"wt_{uuid.uuid4().hex[:10]}"
        now = time.time()
        allowed_strs = [str(p) for p in effective]
        with bus.transaction() as conn:
            conn.execute(
                """
                INSERT INTO mission_worktrees (
                    worktree_id, mission_id, agent_id, repo_root, worktree_path,
                    branch_name, base_commit, allowed_paths_json, status,
                    applied_patch_path, test_status, test_summary, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', '', 'not_run', '', ?, ?)
                ON CONFLICT(mission_id, agent_id) DO UPDATE SET
                    worktree_id = excluded.worktree_id,
                    repo_root = excluded.repo_root,
                    worktree_path = excluded.worktree_path,
                    branch_name = excluded.branch_name,
                    base_commit = excluded.base_commit,
                    allowed_paths_json = excluded.allowed_paths_json,
                    status = 'active',
                    applied_patch_path = '',
                    test_status = 'not_run',
                    test_summary = '',
                    updated_at = excluded.updated_at
                """,
                (wt_id, mission_id, aid, str(repo_root), str(wt_path), branch_name, base_commit, json.dumps(allowed_strs), now, now),
            )
            row = conn.execute(
                "SELECT * FROM mission_worktrees WHERE mission_id = ? AND agent_id = ?",
                (mission_id, aid),
            ).fetchone()

        bus.send_message(
            sender="user",
            recipient=aid,
            kind="status",
            thread_id=mission["thread_id"],
            subject=f"[隔离工作树已创建 -> {aid}]",
            body=f"已为 `{aid}` 创建独立 Git 工作树 `{wt_path}`（分支 `{branch_name}`，基线 `{base_commit[:10]}`），主工作区原有未提交改动保持不变。",
            authorization_source="User provisioned isolated Git worktree",
            allow_duplicate=True,
        )
        return _format_wt_row(row)


def _format_wt_row(row: Any) -> Dict[str, Any]:
    d = dict(row)
    d["allowed_paths"] = json.loads(d.pop("allowed_paths_json", "[]") or "[]")
    return d


def _get_worktree_row(bus: BridgeBus, mission_id: str, agent_id: str) -> Dict[str, Any]:
    aid = (agent_id or "").strip().lower()
    with bus._connect() as conn:
        row = conn.execute(
            "SELECT * FROM mission_worktrees WHERE mission_id = ? AND agent_id = ?",
            (mission_id, aid),
        ).fetchone()
    if not row:
        raise ValueError(f"任务 '{mission_id}' 中未找到成员 '{aid}' 的工作树记录")
    return _format_wt_row(row)


def _path_in_allowed(rel_file: str, repo_root: Path, allowed_paths: List[str]) -> bool:
    if not rel_file or ".." in Path(rel_file).parts:
        return False
    target = (repo_root / rel_file).resolve()
    if not (target == repo_root or target.is_relative_to(repo_root)):
        return False
    for raw in allowed_paths:
        ap = Path(raw).resolve()
        if target == ap or target.is_relative_to(ap):
            return True
    return False


def _git_bytes(cwd: Path, args: List[str], *, env: Optional[Dict[str, str]] = None,
               data: Optional[bytes] = None) -> bytes:
    result = _git(cwd, args, env_extra=env, input_bytes=data)
    if result.returncode:
        detail = redact_diagnostic_text(_decode(result.stderr or result.stdout), max_len=280)
        raise ValueError(f"Git 无法核对当前工作区：{detail}")
    return result.stdout or b""


def _name_status(data: bytes) -> List[Dict[str, str]]:
    """Read --name-status -z, including both paths of a committed rename."""
    parts = iter(_decode(data).rstrip("\0").split("\0"))
    entries = []
    for code in parts:
        if not code:
            continue
        path = next(parts)
        if code[0] in ("R", "C"):
            entries.append({"code": code[0], "old_file": path, "file": next(parts)})
        else:
            entries.append({"code": code, "file": path})
    return entries


def _working_scope(wt: Dict[str, Any], mission: Dict[str, Any]) -> Dict[str, Any]:
    """Intersect the signed scopes at creation and now. A later signature cannot expand an old checkout."""
    repo = Path(wt["repo_root"]).resolve()
    current = []
    if mission.get("status") == "executing":
        current = _member_effective_write_paths(mission, wt["agent_id"], repo)
    narrowed = set()
    for old in map(Path, wt["allowed_paths"]):
        for new in current:
            if old.is_relative_to(new):
                narrowed.add(str(old))
            elif new.is_relative_to(old):
                narrowed.add(str(new))
    return {**wt, "allowed_paths": sorted(narrowed)}


def _mapped_roots(wt: Dict[str, Any]) -> List[str]:
    repo = Path(wt["repo_root"]).resolve()
    tree = Path(wt["worktree_path"]).resolve()
    if tree != _safe_worktree_dir(wt["mission_id"], wt["agent_id"]) or not tree.is_dir():
        raise ValueError("工作树位置已变化，请重新核对")
    result = []
    for original in wt["allowed_paths"]:
        rel = Path(original).relative_to(repo)
        folder = (tree / rel).resolve()
        if _has_symlink_component(tree, str(rel)) or not folder.is_relative_to(tree) or not folder.is_dir():
            raise ValueError("授权目录在工作树基线中不存在或指向其他位置，请核对目录")
        result.append(str(folder))
    if not result:
        raise ValueError("工作树已不在当前签发范围内")
    return result


def _dispatch_state(bus, mid, worktree_id):
    with bus._connect() as conn:
        row = conn.execute("SELECT dispatch_message_id FROM worktree_checks WHERE worktree_id=?",
                           (worktree_id,)).fetchone()
        message_id = row[0] if row else ""
        msg = bus.get_message(message_id) if message_id else None
        if not msg or msg["delivery_status"] == "withdrawn":
            return "not_sent", ""
        if bus.find_reply(message_id):
            return "replied", message_id
        if bus.find_delivery_failure(message_id, msg["recipient"]):
            return "failed", message_id
        if conn.execute("SELECT 1 FROM delivery_claims WHERE message_id=? AND expires_at>?",
                        (message_id,time.time())).fetchone():
            return "running", message_id
        return ("queued" if msg["delivery_status"] == "unread" else "pending_confirmation"), message_id


def check_worktree_resolution(bus: BridgeBus, mission: Dict[str, Any]) -> None:
    """A lead reply is not acceptance of another member's pending work."""
    mid = mission["mission_id"]
    with bus._connect() as conn:
        active = conn.execute(
            "SELECT * FROM mission_worktrees WHERE mission_id=? AND status='active'", (mid,)
        ).fetchall()
    for row in active:
        state, _ = _dispatch_state(bus, mid, row["worktree_id"])
        if state in ("queued", "running", "pending_confirmation"):
            raise ValueError("仍有成员等待接单或执行中，请先核对工作树再结项")
        snap = _export_worktree_patch(_working_scope(_format_wt_row(row), mission))
        if not snap["exists"] or snap["changed_files"]:
            raise ValueError("仍有未核对的工作树，请先采纳或明确拒绝改动再结项")


def retire_worktree_dispatches(bus, mid, agent=None, *, allow_pending=False):
    """Invalidate queued writes on a re-sign, discard or cancellation. Never claim to stop a running host."""
    with bus.transaction() as conn:
        for row in conn.execute("SELECT agent_id, worktree_id FROM mission_worktrees WHERE mission_id=? AND status='active'", (mid,)).fetchall():
            if agent and row["agent_id"] != agent:
                continue
            state, ref = _dispatch_state(bus, mid, row["worktree_id"])
            if state in ("running", "pending_confirmation") and not allow_pending:
                raise ValueError("成员仍在执行或状态待确认，请先核对宿主，避免覆盖在途任务")
            if state == "queued":
                conn.execute("UPDATE messages SET delivery_status='withdrawn' WHERE message_id=? AND delivery_status='unread'", (ref,))
            if state not in ("running", "pending_confirmation"):
                conn.execute("UPDATE worktree_checks SET dispatch_message_id='' WHERE worktree_id=?", (row["worktree_id"],))


def resolve_worktree_assignment(bus: BridgeBus, mission, agent, msg):
    """Only an explicit, current human dispatch can move a native session into a writable checkout."""
    if not mission or (mission.get("charter") or {}).get("isolation_mode") != "git_worktree":
        return None
    if not msg.get("allowed_write_paths"):
        return None
    if (mission["status"] != "executing" or msg.get("sender") != "user" or msg.get("recipient") != agent
            or msg.get("thread_id") != mission["thread_id"] or agent not in ("codex", "dsh")):
        raise ValueError("隔离写入仅支持当前章程下的人类派单")
    wt = _working_scope(_get_worktree_row(bus, mission["mission_id"], agent), mission)
    with bus._connect() as conn:
        row = conn.execute("SELECT dispatch_message_id FROM worktree_checks WHERE worktree_id=?",
                           (wt["worktree_id"],)).fetchone()
    if wt["status"] != "active" or not row or not row[0] or row[0] != msg.get("message_id"):
        raise ValueError("隔离派单已失效，请重新核对章程")
    roots = _mapped_roots(wt)
    if roots != msg["allowed_write_paths"] or (agent == "dsh" and len(roots) != 1):
        raise ValueError("工作树授权范围已变化，请重新派发")
    return {"worktree_id": wt["worktree_id"], "cwd": roots[0], "roots": roots}


def dispatch_member_worktree(bus: BridgeBus, mission_id: str, agent_id: str, *, worktree_id: str,
                             actor: str = "user", previous_message_id: str = "") -> Dict[str, Any]:
    """The control panel must explicitly dispatch after creating the worktree."""
    _require_human_actor(actor, "dispatch_worktree")
    aid = str(agent_id).lower().strip()
    if aid not in ("codex", "dsh"):
        raise ValueError("该客户端尚未验证工作树目录约束，仅支持人工编辑及审阅")
    with _WORKTREE_LOCK, local_process_lock(_mission_lock_path(mission_id)) as acquired:
        if not acquired:
            raise ValueError("当前任务有其他工作树操作正在进行，请稍后重试")
        with bus.transaction() as conn:
            mission = bus.get_mission(mission_id)
            if not mission or (mission.get("charter") or {}).get("isolation_mode") != "git_worktree":
                raise ValueError("请重新签发隔离开发章程")
            wt = _working_scope(_get_worktree_row(bus, mission_id, aid), mission)
            if wt["status"] != "active" or wt["worktree_id"] != worktree_id:
                raise ValueError("工作树已变化，请刷新")
            roots = _mapped_roots(wt)
            if aid == "dsh" and len(roots) != 1:
                raise ValueError("DSH 每个会话仅支持一个工作目录，请将授权缩小到一个目录")
            state, previous = _dispatch_state(bus, mission_id, worktree_id)
            if previous != previous_message_id or state not in ("not_sent", "failed"):
                raise ValueError("该工作树已有派单，请刷新并核对成员进展")
            for others in conn.execute("SELECT * FROM mission_worktrees WHERE mission_id=? AND status='active' AND agent_id<>?",
                                       (mission_id,aid)).fetchall():
                other = _working_scope(_format_wt_row(others), mission)
                if any(Path(a).is_relative_to(b) or Path(b).is_relative_to(a)
                       for a in wt["allowed_paths"] for b in other["allowed_paths"]):
                    if _dispatch_state(bus, mission_id, other["worktree_id"])[0] in ("running", "queued", "pending_confirmation"):
                        raise ValueError("其他在途成员的写入范围重叠，请先协调目录归属")
            charter = mission["charter"]
            mem = next(m for m in charter["members"] if m["agent"] == aid)
            lead = aid == mission["lead"]
            brief = mission["brief"]
            from mesh_evidence import build_replacement_context
            context = build_replacement_context(bus, mission_id)
            prompt = "\n".join([
                f"任务：{mission['title']}", f"目标：{brief.get('goal','')}", f"范围：{brief.get('scope','')}",
                f"职责：{mem['role']}", f"验收：{brief.get('acceptance','')}", f"补充：{charter.get('notes','')}",
                f"成员独立工作树：{wt['worktree_path']}", "本轮仅允许修改以下工作树目录：", *roots,
                "禁止修改主项目。仅完成你的分工，返回变更文件、验证方法与未完成项。宿主拒绝写入时如实报告。",
                context,
            ])
            subject = f"[正式章程 -> Lead:{aid}]" if lead else f"[隔离开发 -> {aid}]"
            msg = bus.send_message(sender="user", recipient=aid, thread_id=mission["thread_id"],
                    kind="handoff" if lead else "task_request", subject=subject + " " + mission["title"],
                    body=prompt, evidence=brief.get("attachments", []), allowed_write_paths=roots,
                    authorization_source=f"Human worktree dispatch {worktree_id}", allow_duplicate=True)
            conn.execute("""INSERT INTO worktree_checks(worktree_id,dispatch_message_id) VALUES (?,?)
                         ON CONFLICT(worktree_id) DO UPDATE SET dispatch_message_id=excluded.dispatch_message_id""",
                         (worktree_id,msg["message_id"]))
            from mesh_workflows_v2 import build_dispatch_packet
            from mesh_readiness import evaluate_agent_readiness
            ps = bus.get_peer_session(mission["thread_id"], aid)
            wt_packet = build_dispatch_packet(
                mission_id=mission_id,
                thread_id=mission["thread_id"],
                stage=f"worktree:{worktree_id}",
                attempt_id=msg["message_id"],
                agent_id=aid,
                session_id=(ps or {}).get("native_session_id", ""),
                attachments=brief.get("attachments", []),
                write_scope=roots,
                readiness=evaluate_agent_readiness(bus, aid, requires_write=True),
            )
            return {"ok": True, "message_id": msg["message_id"], "worktree_id": worktree_id,
                    "agent_id": aid, "cwd": roots[0], "roots": roots, "state": "queued",
                    "dispatch_packet": wt_packet}


def _file_digest(path: Path) -> str:
    try:
        if not path.exists():
            return "absent"
        if path.is_symlink() or not path.is_file():
            return ""
        with path.open("rb") as f:
            h = hashlib.sha256()
            for block in iter(lambda: f.read(128 * 1024), b""):
                h.update(block)
            return h.hexdigest()
    except OSError:
        return ""


def _user_edits(bus: BridgeBus, mid: str, repo: Path, paths) -> set:
    """Only exempt the exact bytes we last applied. Names alone cannot prove ownership."""
    dirty = set(paths)
    if not dirty:
        return dirty
    with bus._connect() as conn:
        previous = conn.execute(
            "SELECT relative_path, digest FROM mission_applied_files WHERE mission_id=? AND repo_root=?",
            (mid, str(repo)),
        ).fetchall()
    for name, digest in previous:
        if (name in dirty and digest and not _has_symlink_component(repo, name)
                and _file_digest(repo / name) == digest):
            dirty.discard(name)
    return dirty


def _remember_applied(conn, mid, repo, paths):
    conn.executemany(
        "INSERT OR REPLACE INTO mission_applied_files(mission_id,repo_root,relative_path,digest) VALUES (?,?,?,?)",
        [(mid, str(repo), name, _file_digest(repo / name)) for name in paths],
    )


def _export_worktree_patch(wt: Dict[str, Any]) -> Dict[str, Any]:
    """Compare the entire current checkout to the signed base, independent of how often a member committed."""
    tree = Path(wt["worktree_path"])
    repo = Path(wt["repo_root"]).resolve()
    result = {
        "exists": tree.is_dir(), "changed_files": [], "all_touched_paths": [],
        "out_of_scope_files": [], "forbidden_files": [], "symlink_files": [],
        "diff_stat": "", "diff_text": "", "diff_truncated": False, "patch_bytes": b"",
        "preview_id": "",
    }
    if not result["exists"]:
        return result
    objects = Path(_decode(_git_bytes(tree, ["rev-parse", "--git-path", "objects"])).strip())
    if not objects.is_absolute():
        objects = tree / objects
    # All temporary blobs, even untracked files, disappear with the scratch index.
    # The real checkout index, staged state and object store are left untouched.
    with tempfile.TemporaryDirectory(prefix="mesh_wt_") as folder:
        obj = Path(folder) / "objects"
        obj.mkdir()
        env = {"GIT_INDEX_FILE": str(Path(folder) / "index"),
               "GIT_OBJECT_DIRECTORY": str(obj),
               "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(objects.resolve())}
        # Reconstruct tracked entries without reusing a possibly stale stat
        # cache. Include files explicitly staged with "git add -f".
        staged = _git_bytes(tree, ["ls-files", "--stage", "-z"])
        if any(entry.partition(b"\t")[0].endswith((b" 1", b" 2", b" 3"))
               for entry in staged.split(b"\0") if entry):
            raise ValueError("工作树存在尚未解决的 Git 冲突，请在工作树中先完成处理")
        _git_bytes(tree, ["update-index", "-z", "--index-info"], env=env, data=staged)
        _git_bytes(tree, ["add", "-A", "--", "."], env=env)
        prefix = ["diff", "--cached", "--no-ext-diff", "--no-textconv", "--no-color", "--find-renames"]
        base = wt["base_commit"]
        entries = _name_status(_git_bytes(tree, [*prefix, "--name-status", "-z", base, "--"], env=env))
        paths = sorted({p for e in entries for p in _entry_paths(e)})
        bad = [p for p in paths if Path(p).name.lower() in _FORBIDDEN_FILE_NAMES]
        links = [p for p in paths if _has_symlink_component(tree, p) or _has_symlink_component(repo, p)]
        outside = [p for p in paths if not _path_in_allowed(p, repo, wt["allowed_paths"])]
        result.update(changed_files=entries, all_touched_paths=paths, forbidden_files=bad,
                      symlink_files=links, out_of_scope_files=outside)
        if bad or links or outside:
            return result
        if paths:
            patch = _git_bytes(tree, [*prefix, "--binary", "--full-index", base, "--"], env=env)
            if re.search(rb"(?m)^(?:old|new|deleted file|new file) mode 120000$", patch):
                result["symlink_files"] = ["(Git symlink)"]
                return result
            stat_data = _git_bytes(tree, [*prefix, "--stat", base, "--"], env=env)
            visible = _git_bytes(tree, [*prefix, base, "--"], env=env)
            text, truncated = _scrub(_decode(visible), max_len=40000)
            result.update(patch_bytes=patch, diff_stat=_decode(stat_data).strip(),
                          diff_text=text, diff_truncated=truncated)
        params = [wt["worktree_id"], base, sorted(wt["allowed_paths"])]
        h = hashlib.sha256(json.dumps(params, ensure_ascii=True).encode())
        h.update(result["patch_bytes"])
        result["preview_id"] = h.hexdigest()
    return result


def delivery_preview(bus, thread_id, agent, msg):
    """Revalidate a specific dispatch and capture its reviewable content, even when clean."""
    mission = bus.get_mission_by_thread(thread_id)
    assignment = resolve_worktree_assignment(bus, mission, agent, msg)
    if not assignment:
        raise ValueError("隔离派单已失效，请重新核对章程")
    row = _working_scope(_get_worktree_row(bus, mission["mission_id"], agent), mission)
    if row["worktree_id"] != assignment["worktree_id"]:
        raise ValueError("工作树已更换，请重新核对派单")
    preview = _export_worktree_patch(row)["preview_id"]
    if not preview:
        raise ValueError("工作树范围或文件类型不符合章程，请先核对差异")
    return preview


def _main_preview(iso: Dict[str, Any]) -> str:
    """Identify the visible main checkout for a point-in-time test result."""
    if not iso.get("base_commit"):
        return ""
    repo = Path(iso["repo_root"])
    parts = [iso["base_commit"]]
    for name in sorted(iso["dirty_files"]):
        if _has_symlink_component(repo, name):
            return ""
        digest = _file_digest(repo / name)
        if not digest:
            return ""
        parts.extend((name, digest))
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True).encode()).hexdigest()


def list_mission_worktrees(
    bus: BridgeBus,
    mission_id: str,
    *,
    include_diff: bool = False,
    for_mcp_agent: bool = False,
    requesting_agent: str = "",
    check_main: bool = False,
) -> Dict[str, Any]:
    """List all worktrees for a mission with strictly read-only diff summary, scope checks, and conflict matrix."""
    iso = inspect_mission_git_isolation(bus, mission_id, include_dirty_files=not for_mcp_agent)
    with bus._connect() as conn:
        rows = conn.execute(
            "SELECT * FROM mission_worktrees WHERE mission_id = ? ORDER BY created_at ASC",
            (mission_id,),
        ).fetchall()

        checks = {c["worktree_id"]: dict(c) for c in conn.execute(
            "SELECT c.* FROM worktree_checks c JOIN mission_worktrees w USING(worktree_id) WHERE w.mission_id=?",
            (mission_id,),
        )}
    mission = bus.get_mission(mission_id) or {}
    dirty = (_user_edits(bus, mission_id, Path(iso["repo_root"]), iso["dirty_files"])
             if iso["repo_root"] else set())
    items: List[Dict[str, Any]] = []
    patches_by_agent: Dict[str, bytes] = {}
    files_by_agent: Dict[str, set] = {}
    active_wt_by_agent: Dict[str, Dict[str, Any]] = {}

    for r in rows:
        wt = _working_scope(_format_wt_row(r), mission)
        check = checks.get(wt["worktree_id"], {})
        snap = _export_worktree_patch(wt) if wt["status"] == "active" else {
            "exists": Path(wt["worktree_path"]).is_dir(),
            "changed_files": [],
            "all_touched_paths": [],
            "out_of_scope_files": [],
            "forbidden_files": [],
            "symlink_files": [],
            "diff_stat": "",
            "diff_text": "",
            "diff_truncated": False,
            "patch_bytes": b"",
        }
        if wt["status"] == "active":
            patches_by_agent[wt["agent_id"]] = snap["patch_bytes"]
            files_by_agent[wt["agent_id"]] = set(snap["all_touched_paths"])
            active_wt_by_agent[wt["agent_id"]] = wt
        preview = snap.get("preview_id", "") if wt["status"] == "active" else check.get("applied_preview", "")
        overlap = sorted(set(snap["all_touched_paths"]) & dirty)
        if wt["test_status"] in ("passed", "failed") and (not preview or check.get("tested_preview") != preview):
            wt["test_status"] = "stale"
            wt["test_summary"] = ""
        state, ref = _dispatch_state(bus, mission_id, wt["worktree_id"])
        failure_kind = ""
        if state == "failed" and ref:
            failure = bus.find_delivery_failure(ref, wt["agent_id"])
            failure_kind = write_failure_kind((failure or {}).get("body") or "")
        dispatch_roots, dispatch_error = [], ""
        if wt["status"] == "active" and wt["allowed_paths"] and wt["agent_id"] in ("dsh", "codex"):
            try:
                dispatch_roots = _mapped_roots(wt)
                if wt["agent_id"] == "dsh" and len(dispatch_roots) != 1:
                    raise ValueError("DSH 每个会话仅支持一个工作目录，请将授权缩小到一个目录")
            except ValueError as exc:
                dispatch_error = str(exc)
        item = {
            **wt,
            "dispatch_state": state,
            "dispatch_message_id": ref,
            "dispatch_roots": dispatch_roots,
            "dispatch_error": dispatch_error,
            "write_failure_kind": failure_kind,
            "experimental_write": wt["agent_id"] == "codex" and os.name == "nt",
            "can_dispatch": bool(dispatch_roots and not dispatch_error and state in ("not_sent","failed")
                                 and (mission.get("charter") or {}).get("isolation_mode") == "git_worktree"),
            "user_overlap": overlap,
            "preview_id": preview,
            "applied_files": json.loads(check.get("applied_files", "[]")) if wt["status"] == "adopted" else [],
            "exists_on_disk": snap["exists"],
            "changed_files": snap["changed_files"],
            "out_of_scope_files": snap["out_of_scope_files"],
            "forbidden_files": snap["forbidden_files"],
            "symlink_files": snap["symlink_files"],
            "diff_stat": snap["diff_stat"],
            "diff_truncated": snap["diff_truncated"],
            "has_changes": bool(snap["changed_files"]),
            "can_adopt": (
                wt["status"] == "active"
                and state not in ("queued","running","pending_confirmation","failed")
                and bool(snap["patch_bytes"])
                and bool(wt["allowed_paths"])
                and not overlap
                and not snap["out_of_scope_files"]
                and not snap["forbidden_files"]
                and not snap["symlink_files"]
            ),
            "can_rollback": wt["status"] == "adopted" and bool(wt["applied_patch_path"]) and Path(wt["applied_patch_path"]).is_file(),
        }
        if for_mcp_agent:
            # The peer only needs progress and conflicts. Keep test output,
            # patch locations and human-only controls in the console.
            keys = ("agent_id", "status", "dispatch_state", "test_status", "has_changes",
                    "exists_on_disk", "changed_files", "applied_files")
            if wt["agent_id"] == requesting_agent:
                keys += ("worktree_path", "allowed_paths", "branch_name", "base_commit",
                         "out_of_scope_files", "forbidden_files", "symlink_files")
            item = {key: item[key] for key in keys}
        elif include_diff:
            item["diff_text"] = snap["diff_text"]
        items.append(item)

    # Real conflict detection between active member worktrees (includes rename/delete source & dest paths!)
    overlapping_files: Dict[str, List[str]] = {}
    for ag, fset in files_by_agent.items():
        for fname in fset:
            overlapping_files.setdefault(fname, []).append(ag)
    overlapping_files = {k: sorted(v) for k, v in overlapping_files.items() if len(v) > 1}

    conflicting_pairs: List[Dict[str, Any]] = []
    active_agents = sorted(active_wt_by_agent.keys())
    for i in range(len(active_agents)):
        for j in range(i + 1, len(active_agents)):
            a, b = active_agents[i], active_agents[j]
            shared = sorted(files_by_agent[a] & files_by_agent[b])
            if not shared:
                continue
            patch_b = patches_by_agent.get(b, b"")
            line_conflict = False
            detail = ""
            if patch_b:
                chk = _git(active_wt_by_agent[a]["worktree_path"], ["apply", "--check", "-"], input_bytes=patch_b)
                if chk.returncode != 0:
                    line_conflict = True
                    detail = redact_diagnostic_text(_decode(chk.stderr).strip(), max_len=240)
            conflicting_pairs.append({
                "agents": [a, b],
                "shared_files": shared,
                "line_conflict": line_conflict,
                "detail": "" if for_mcp_agent else detail,
            })

    if for_mcp_agent:
        iso = {**iso, "repo_root": "", "dirty_files": [],
               "ownership_overlaps": [{"agents": o["agents"]} for o in iso["ownership_overlaps"]]}
    return {
        "ok": True,
        "mission_id": mission_id,
        "isolation": iso,
        "main_preview_id": _main_preview(iso) if check_main and not for_mcp_agent else "",
        "worktrees": items,
        "conflicts": {
            "overlapping_files": overlapping_files,
            "conflicting_pairs": conflicting_pairs,
            "has_line_conflict": any(p["line_conflict"] for p in conflicting_pairs),
            "clean_parallel": not overlapping_files,
        },
    }


def adopt_worktree(
    bus: BridgeBus,
    mission_id: str,
    agent_id: str,
    *,
    actor: str = "user",
    preview_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Selectively apply one member's verified patch to the main repo without overwriting user's dirty files."""
    _require_human_actor(actor, "adopt_worktree")
    with _WORKTREE_LOCK, local_process_lock(_mission_lock_path(mission_id)) as acquired:
        if not acquired:
            raise ValueError("当前任务有其他工作树操作正在进行，请稍后重试")
        wt = _get_worktree_row(bus, mission_id, agent_id)
        if wt["status"] != "active":
            raise ValueError(f"工作树当前状态为 '{wt['status']}'，仅 active 状态可采纳合并")
        mission = bus.get_mission(mission_id)
        if not mission:
            raise ValueError(f"Mission '{mission_id}' not found.")

        wt = _working_scope(wt, mission)
        if not wt["allowed_paths"]:
            raise ValueError("任务已结束或当前章程未授权该工作树，请重新核对")
        dstate = _dispatch_state(bus, mission_id, wt["worktree_id"])[0]
        if dstate in ("queued", "running", "pending_confirmation"):
            raise ValueError("请等待成员交付后再采纳")
        if dstate == "failed":
            raise ValueError("上次工作树派单失败或未完成，禁止直接采纳半成品，请先重新派发或放弃清理")
        snap = _export_worktree_patch(wt)
        if preview_id is not None and (not preview_id or snap["preview_id"] != preview_id):
            raise ValueError("成员修改或授权范围已变化，请刷新差异并重新确认")
        if snap["forbidden_files"]:
            raise ValueError(f"检测到敏感凭据文件变更，已阻止采纳：{', '.join(snap['forbidden_files'])}")
        if snap["symlink_files"]:
            raise ValueError(f"检测到符号链接变更，已阻止采纳：{', '.join(snap['symlink_files'])}")
        if snap["out_of_scope_files"]:
            raise ValueError(f"检测到超出章程授权范围的文件修改，已阻止采纳：{', '.join(snap['out_of_scope_files'])}")
        if not snap["changed_files"] or not snap["patch_bytes"]:
            raise ValueError("该成员工作树中暂无可采纳的文件修改")

        repo_root = Path(wt["repo_root"]).resolve()
        main_status = _git_bytes(repo_root, ["status", "--porcelain", "-z", "-uall"])
        dirty_main = {p for e in _parse_porcelain(_decode(main_status)) for p in _entry_paths(e)}
        user_dirty = _user_edits(bus, mission_id, repo_root, dirty_main)
        touched = set(snap["all_touched_paths"])
        user_overlap = sorted(user_dirty & touched)
        if user_overlap:
            raise ValueError(
                f"主工作区存在未提交改动与该成员修改文件重叠（{', '.join(user_overlap)}），已阻止采纳以防覆盖原有工作"
            )

        # Dry-run apply check inside lock right before apply (zero partial mutation on conflict!)
        chk = _git(repo_root, ["apply", "--check", "-"], input_bytes=snap["patch_bytes"])
        if chk.returncode != 0:
            err = redact_diagnostic_text(_decode(chk.stderr).strip(), max_len=300)
            return {
                "ok": False,
                "conflict": True,
                "agent_id": wt["agent_id"],
                "changed_files": list(snap["all_touched_paths"]),
                "error": f"合并冲突检测未通过，主工作区未被修改：{err}",
            }

        patch_file = _safe_worktree_dir(mission_id, wt["agent_id"]).parent / f"{wt['agent_id']}.adopted.patch"
        patch_file.parent.mkdir(parents=True, exist_ok=True)
        patch_file.write_bytes(snap["patch_bytes"])

        applied = _git(repo_root, ["apply", "-"], input_bytes=snap["patch_bytes"])
        if applied.returncode != 0:
            patch_file.unlink(missing_ok=True)
            raise RuntimeError(f"应用补丁失败：{redact_diagnostic_text(_decode(applied.stderr))}")

        now = time.time()
        with bus.transaction() as conn:
            _remember_applied(conn, mission_id, repo_root, touched)
            conn.execute("""INSERT INTO worktree_checks(worktree_id,applied_preview,patch_sha256,applied_files)
                VALUES(?,?,?,?) ON CONFLICT(worktree_id) DO UPDATE SET applied_preview=excluded.applied_preview,
                patch_sha256=excluded.patch_sha256,applied_files=excluded.applied_files""",
                (wt["worktree_id"],snap["preview_id"],hashlib.sha256(snap["patch_bytes"]).hexdigest(),
                 json.dumps(sorted(touched))))
            conn.execute(
                "UPDATE mission_worktrees SET status = 'adopted', applied_patch_path = ?, updated_at = ? WHERE mission_id = ? AND agent_id = ?",
                (str(patch_file), now, mission_id, wt["agent_id"]),
            )
        bus.send_message(
            sender="user",
            recipient="broadcast",
            kind="status",
            thread_id=mission["thread_id"],
            subject=f"[已采纳成员修改 -> {wt['agent_id']}]",
            body=f"已将 `{wt['agent_id']}` 隔离工作树中的 {len(snap['changed_files'])} 项授权修改采纳至主工作区（未覆盖无关改动），建议立即运行统一测试。",
            authorization_source="User adopted isolated worktree patch",
            allow_duplicate=True,
        )
        return {
            "ok": True,
            "conflict": False,
            "mission_id": mission_id,
            "agent_id": wt["agent_id"],
            "adopted_files": list(snap["all_touched_paths"]),
            "patch_path": str(patch_file),
        }


def rollback_worktree(
    bus: BridgeBus,
    mission_id: str,
    agent_id: str,
    *,
    actor: str = "user",
) -> Dict[str, Any]:
    """Safely reverse a previously adopted member patch without disturbing unrelated user or peer files."""
    _require_human_actor(actor, "rollback_worktree")
    with _WORKTREE_LOCK, local_process_lock(_mission_lock_path(mission_id)) as acquired:
        if not acquired:
            raise ValueError("当前任务有其他工作树操作正在进行，请稍后重试")
        wt = _get_worktree_row(bus, mission_id, agent_id)
        if wt["status"] != "adopted":
            raise ValueError(f"工作树当前状态为 '{wt['status']}'，仅已采纳 (adopted) 状态可回退")
        patch_path = Path(wt["applied_patch_path"]).resolve() if wt.get("applied_patch_path") else None
        base_dir = WORKTREE_ROOT.resolve()
        if not patch_path or not patch_path.is_file() or not patch_path.is_relative_to(base_dir):
            raise ValueError("缺少可回退的补丁快照文件")

        repo_root = Path(wt["repo_root"]).resolve()
        data = patch_path.read_bytes()
        with bus._connect() as conn:
            check = conn.execute("SELECT * FROM worktree_checks WHERE worktree_id=?", (wt["worktree_id"],)).fetchone()
        if check and check["patch_sha256"] and hashlib.sha256(data).hexdigest() != check["patch_sha256"]:
            raise ValueError("回退补丁与采纳记录不符，已中止")
        tracked = json.loads(check["applied_files"]) if check else []
        unchanged = set(tracked) - _user_edits(bus, mission_id, repo_root, tracked)
        chk = _git(repo_root, ["apply", "-R", "--check", "-"], input_bytes=data)
        if chk.returncode != 0:
            err = redact_diagnostic_text(_decode(chk.stderr).strip(), max_len=300)
            raise ValueError(f"无法无损回退（主工作区相关行可能已被后续修改）：{err}")

        rev = _git(repo_root, ["apply", "-R", "-"], input_bytes=data)
        if rev.returncode != 0:
            raise RuntimeError(f"执行回退失败：{redact_diagnostic_text(_decode(rev.stderr))}")

        now = time.time()
        with bus.transaction() as conn:
            _remember_applied(conn, mission_id, repo_root, unchanged)
            conn.execute(
                "UPDATE mission_worktrees SET status = 'rolled_back', updated_at = ? WHERE mission_id = ? AND agent_id = ?",
                (now, mission_id, wt["agent_id"]),
            )
        mission = bus.get_mission(mission_id)
        if mission:
            bus.send_message(
                sender="user",
                recipient="broadcast",
                kind="status",
                thread_id=mission["thread_id"],
                subject=f"[已回退成员修改 -> {wt['agent_id']}]",
                body=f"已精准回退 `{wt['agent_id']}` 先前采纳的补丁，其他成员修改与用户未提交文件均已保留。",
                authorization_source="User rolled back adopted worktree patch",
                allow_duplicate=True,
            )
        return {"ok": True, "mission_id": mission_id, "agent_id": wt["agent_id"], "status": "rolled_back"}


def _cleanup_worktree_checkout(wt: Dict[str, Any]) -> None:
    repo_root = Path(wt["repo_root"]).resolve()
    wt_path = Path(wt["worktree_path"]).resolve()
    expected = _safe_worktree_dir(wt["mission_id"], wt["agent_id"])
    branch = f"mesh/{wt['mission_id']}/{wt['agent_id']}"
    if wt_path != expected or wt["branch_name"] != branch:
        raise ValueError("工作树位置或分支与创建记录不符，已停止清理")
    # Only Git may remove this checkout. Never fall back to a directory
    # deletion or prune unrelated worktrees when a branch is busy/locked.
    if wt_path.exists():
        if (not (wt_path / ".git").is_file()
                or _decode(_git_bytes(wt_path, ["symbolic-ref", "--short", "HEAD"])).strip() != branch):
            raise ValueError("工作树分支已变化，请核对后再清理")
        _git_bytes(repo_root, ["worktree", "remove", "--force", str(wt_path)])
    if _git(repo_root, ["show-ref", "--verify", "--quiet", "refs/heads/" + branch]).returncode == 0:
        _git_bytes(repo_root, ["branch", "-D", branch])


def discard_worktree(
    bus: BridgeBus,
    mission_id: str,
    agent_id: str,
    *,
    final_status: str = "rejected",
    actor: str = "user",
) -> Dict[str, Any]:
    """Reject or abandon a member's isolated worktree so zero un-adopted edits ever enter the main repo."""
    _require_human_actor(actor, f"{final_status}_worktree")
    if final_status not in ("rejected", "abandoned"):
        raise ValueError("final_status 必须为 rejected 或 abandoned")
    with _WORKTREE_LOCK, local_process_lock(_mission_lock_path(mission_id)) as acquired:
        if not acquired:
            raise ValueError("当前任务有其他工作树操作正在进行，请稍后重试")
        wt = _get_worktree_row(bus, mission_id, agent_id)
        if wt["status"] not in ("active", "rolled_back", "adopted"):
            raise ValueError("该工作树已清理，请刷新状态")
        if wt["status"] == "adopted":
            raise ValueError("该成员修改已采纳，如需撤销请先执行回退 (rollback)")

        retire_worktree_dispatches(bus, mission_id, wt["agent_id"])
        _cleanup_worktree_checkout(wt)
        now = time.time()
        with bus.transaction() as conn:
            conn.execute(
                "UPDATE mission_worktrees SET status = ?, updated_at = ? WHERE mission_id = ? AND agent_id = ?",
                (final_status, now, mission_id, wt["agent_id"]),
            )
        mission = bus.get_mission(mission_id)
        if mission:
            label = "已拒绝并清理" if final_status == "rejected" else "成员中途退出，已丢弃并清理"
            bus.send_message(
                sender="user",
                recipient="broadcast",
                kind="status",
                thread_id=mission["thread_id"],
                subject=f"[{label}工作树 -> {wt['agent_id']}]",
                body=f"`{wt['agent_id']}` 的隔离工作树与临时分支已清理，未采纳改动未进入主工作区。",
                authorization_source=f"User {final_status} worktree",
                allow_duplicate=True,
            )
        return {"ok": True, "mission_id": mission_id, "agent_id": wt["agent_id"], "status": final_status}


_VERIFIED_PYTHON_CACHE: Dict[Tuple[str, int], bool] = {}
_MAX_TEST_STREAM_BYTES = 512 * 1024


def _verify_independent_python(candidate: Path, *, repo_root: Optional[Path] = None) -> bool:
    """Confirm candidate is a standalone Python 3 interpreter, never frozen Mesh itself or inside repo_root.

    System/Homebrew/pyenv/venv symlinks outside `repo_root` are permitted so Linux/macOS/pyenv
    interpreters continue to work, while any path or symlink target inside `repo_root` is rejected.
    """
    try:
        if not candidate.is_file():
            return False
        raw_abs = Path(os.path.abspath(str(candidate)))
        resolved = candidate.resolve()
    except OSError:
        return False
    if "WindowsApps" in str(raw_abs) or "WindowsApps" in str(resolved):
        return False
    if is_frozen_binary():
        try:
            if resolved == Path(sys.executable).resolve():
                return False
        except OSError:
            return False
    if repo_root is not None:
        try:
            rr = Path(repo_root).resolve()
            if raw_abs.is_relative_to(rr) or resolved.is_relative_to(rr):
                return False
        except OSError:
            return False
    stem = resolved.stem.lower()
    if stem not in ("python", "python3", "py") and not re.fullmatch(r"python\d+(?:\.\d+)?", stem):
        return False
    try:
        mtime_ns = resolved.stat().st_mtime_ns
    except OSError:
        return False
    cache_key = (str(resolved), mtime_ns)
    if cache_key in _VERIFIED_PYTHON_CACHE:
        return _VERIFIED_PYTHON_CACHE[cache_key]
    ok = False
    try:
        probe = subprocess.run(
            [str(resolved), "-I", "-c", "import sys; print(sys.version_info[0])"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_NO_WIN,
            env=build_minimal_child_env("test"),
            timeout=5,
        )
        ok = probe.returncode == 0 and probe.stdout.strip() == "3"
    except (OSError, subprocess.SubprocessError):
        ok = False
    _VERIFIED_PYTHON_CACHE[cache_key] = ok
    return ok


def resolve_trusted_test_python(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    repo_root: Optional[Path] = None,
) -> str:
    """Resolve a verified standalone Python 3 interpreter for worktree tests (Q1)."""
    from bridge_config import get_config

    eff_cfg = cfg or get_config()
    candidates: List[str] = []
    if not is_frozen_binary() and sys.executable:
        exe_p = Path(sys.executable).resolve()
        if exe_p.name.lower() == "pythonw.exe" and exe_p.with_name("python.exe").is_file():
            candidates.append(str(exe_p.with_name("python.exe")))
        candidates.append(str(exe_p))
    if eff_cfg.get("python_exe"):
        candidates.append(str(eff_cfg["python_exe"]))
    for cmd_name in ("python3", "python"):
        found = safe_which(cmd_name)
        if found and "WindowsApps" not in str(found):
            candidates.append(found)
    seen: set[str] = set()
    for raw in candidates:
        if not raw or raw in seen:
            continue
        seen.add(raw)
        p = Path(raw)
        if _verify_independent_python(p, repo_root=repo_root):
            return str(p.resolve())
    raise ValueError(
        "未找到受信任的独立 Python 3 解释器。请安装 Python 3.10+ 或在设置中指定 python_exe 绝对路径（不可使用打包程序自身）。"
    )


def _terminate_test_process_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        tk = system_exe("taskkill.exe")
        if tk:
            try:
                subprocess.run(
                    [tk, "/T", "/F", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=_NO_WIN,
                    timeout=5,
                )
                return
            except Exception:
                pass
    else:
        try:
            import signal
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            return
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass


def _read_bounded_stream(stream: Any, limit: int = _MAX_TEST_STREAM_BYTES) -> Tuple[bytes, bool]:
    chunks: List[bytes] = []
    total = 0
    truncated = False
    try:
        while True:
            chunk = stream.read(8192)
            if not chunk:
                break
            if total < limit:
                keep = chunk[: limit - total]
                chunks.append(keep)
                total += len(keep)
                if len(keep) < len(chunk):
                    truncated = True
            else:
                truncated = True
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass
    return b"".join(chunks), truncated


def _validate_test_argv(argv: List[str]) -> None:
    """Strictly allow only recognized test runner invocations; reject arbitrary path-prefixed binaries, batch metachars, or inline eval flags."""
    if not argv:
        raise ValueError("无法解析测试命令")
    raw_exe = str(argv[0])
    exe_lower = raw_exe.lower()
    if exe_lower.endswith((".cmd", ".bat")):
        raise ValueError("出于安全限制，测试命令不支持直接调用 .cmd / .bat 批处理包装脚本")
    if "/" in raw_exe or "\\" in raw_exe or ":" in raw_exe or ".." in raw_exe:
        # Only allow exact absolute paths to the trusted local Python / Node runtime (never frozen Mesh EXE!)
        from bridge_config import get_config
        cfg = get_config()
        trusted_paths = set()
        if not is_frozen_binary() and sys.executable:
            try:
                trusted_paths.add(Path(sys.executable).resolve())
            except OSError:
                pass
        for cand in (cfg.get("python_exe"), cfg.get("node_exe")):
            if cand:
                try:
                    cp = Path(str(cand)).resolve()
                    if cp.is_file() and (not is_frozen_binary() or cp != Path(sys.executable).resolve()):
                        trusted_paths.add(cp)
                except OSError:
                    pass
        try:
            resolved_exe = Path(raw_exe).resolve()
        except OSError:
            resolved_exe = None
        if not resolved_exe or resolved_exe not in trusted_paths:
            raise ValueError("出于安全限制，测试命令首个参数不可包含非受信任的路径分隔符或驱动器号，请直接使用运行器名称（如 pytest / python / node）")
        exe_name = resolved_exe.name.lower()
        if re.fullmatch(r"python\d+(?:\.\d+)?(?:\.exe)?", exe_name):
            exe_name = "python3"
    else:
        exe_name = exe_lower
    exe_name = exe_name[:-4] if exe_name.endswith(".exe") else exe_name
    if exe_name not in _ALLOWED_TEST_RUNNERS:
        raise ValueError(
            f"出于安全限制，测试命令仅允许受支持的测试运行器（{', '.join(sorted(_ALLOWED_TEST_RUNNERS))}），已拒绝 '{argv[0]}'"
        )
    for arg in argv[1:]:
        if _SHELL_METACHARS.search(str(arg)):
            raise ValueError("测试命令参数包含受限元字符")
    req_sub = _ALLOWED_TEST_RUNNERS[exe_name]
    if req_sub is not None:
        if len(argv) < 2 or argv[1].lower() not in req_sub:
            raise ValueError(f"测试运行器 '{exe_name}' 仅允许参数前缀 {req_sub}（例如 `python -m unittest` / `npm test`）")
        if exe_name in ("python", "python3", "py"):
            if len(argv) < 3 or argv[2].lower() not in _ALLOWED_PYTHON_TEST_MODULES:
                raise ValueError(f"Python 测试运行仅允许模块 {sorted(_ALLOWED_PYTHON_TEST_MODULES)}")
        elif exe_name in ("npm", "pnpm") and argv[1].lower() == "run":
            if len(argv) < 3 or "test" not in argv[2].lower():
                raise ValueError("npm/pnpm run 仅允许执行名称包含 test 的测试脚本")
        elif exe_name == "node":
            forbidden_node = {
                "-e", "--eval", "-p", "--print", "-r", "--require", "--import",
                "--loader", "--experimental-loader", "--test-reporter",
                "--test-global-setup", "--env-file",
            }
            for a in argv[2:]:
                flag = a.lower().split("=", 1)[0]
                if flag in forbidden_node or flag.startswith("--inspect"):
                    raise ValueError(f"出于安全限制，node --test 禁止参数 '{a}'")
        elif exe_name == "go":
            for a in argv[2:]:
                flag = a.lower().split("=", 1)[0]
                if flag in ("-exec", "--exec", "-toolexec", "--toolexec"):
                    raise ValueError(f"出于安全限制，go test 禁止参数 '{a}'")
    # Block arbitrary command/config override flags across remaining test runners
    extra_args = argv[1:] if req_sub is None else argv[2:]
    if exe_name == "ctest":
        for a in extra_args:
            flag = a.lower().split("=", 1)[0]
            if flag in ("--launch", "--build-and-test", "--test-command", "-s", "--script", "-sp", "-d"):
                raise ValueError(f"出于安全限制，ctest 禁止参数 '{a}'")
    elif exe_name == "cargo":
        for a in extra_args:
            flag = a.lower().split("=", 1)[0]
            if flag in ("--config", "--manifest-path"):
                raise ValueError(f"出于安全限制，cargo test 禁止参数 '{a}'")
    elif exe_name in ("npm", "pnpm", "yarn"):
        for a in extra_args:
            flag = a.lower().split("=", 1)[0]
            if flag in ("--script-shell", "--userconfig", "--globalconfig", "--prefix", "-c", "--cwd"):
                raise ValueError(f"出于安全限制，{exe_name} 禁止参数 '{a}'")
    elif exe_name == "dotnet":
        for a in extra_args:
            al = a.lower()
            if al.startswith(("/p:", "-p:", "--property", "/property")):
                raise ValueError(f"出于安全限制，dotnet test 禁止属性覆盖参数 '{a}'")
    elif exe_name == "gradle":
        for a in extra_args:
            flag = a.lower().split("=", 1)[0]
            if flag in ("--init-script", "-i", "-b", "--build-file"):
                raise ValueError(f"出于安全限制，gradle test 禁止参数 '{a}'")
    elif exe_name == "mvn":
        for a in extra_args:
            flag = a.lower().split("=", 1)[0]
            if flag in ("-f", "--file", "-s", "--settings", "-gs", "--global-settings"):
                raise ValueError(f"出于安全限制，mvn test 禁止参数 '{a}'")


def _unittest_issue(stderr: str) -> str:
    """Read the final standard unittest report, ignoring user output on stdout."""
    report = re.sub(r"\x1b\[[0-9;]*m", "", stderr).replace("\r", "")
    runs = list(re.finditer(r"(?m)^Ran (\d+) tests? in [^\n]+$", report))
    if not runs:
        return "未找到 unittest 运行摘要，请检查命令是否执行了测试"
    last = runs[-1]
    count = int(last.group(1))
    if count == 0:
        return "unittest 未发现测试用例"
    outcome = re.search(r"(?m)^OK(?: \(([^)\n]*)\))?[ \t]*$", report[last.end():])
    if not outcome:
        return "未找到 unittest 成功结果"
    skipped = re.search(r"\bskipped=(\d+)", outcome.group(1) or "")
    if skipped and int(skipped.group(1)) >= count:
        return "跳过次数达到或超过用例数，无法确认有用例完整执行"
    return ""


def _pytest_issue(args: List[str], stdout: str) -> str:
    """Only a terminal summary with a nonzero passed count verifies ordinary pytest runs."""
    inspection = {"--co", "--collect-only", "--collectonly", "--help", "-h", "--version", "-V",
                  "--fixtures", "--fixtures-per-test", "--funcargs", "--markers", "--setup-only",
                  "--setuponly", "--setup-plan", "--setupplan"}
    options = args[:args.index("--")] if "--" in args else args
    if any(opt.partition("=")[0] in inspection for opt in options):
        return "pytest 只显示信息、收集用例或检查配置，未运行测试正文"
    report = re.sub(r"\x1b\[[0-9;]*m", "", stdout).replace("\r", "").strip()
    last = report.splitlines()[-1].strip("= \t") if report else ""
    summary = re.fullmatch(
        r"(\d+ [a-zA-Z -]+(?:, \d+ [a-zA-Z -]+)*) in \d+(?:\.\d+)?s(?: \([\d:]+\))?", last)
    if not summary:
        return "未找到 pytest 最终摘要，请保留标准输出并使用 -q 或常规模式"
    if not re.search(r"(?:^|, )[1-9]\d* passed(?:, |$)", summary[1]):
        return "pytest 没有实际通过的测试用例，请检查跳过或筛选条件"
    return ""


def run_worktree_tests(
    bus: BridgeBus,
    mission_id: str,
    *,
    command: str,
    target: str = "main",
    actor: str = "user",
    timeout_sec: int = 120,
) -> Dict[str, Any]:
    """Run an allowlisted test runner command (no shell=True) inside a member worktree or main repo after merge."""
    _require_human_actor(actor, "run_worktree_tests")
    cmd_str = (command or "").strip()
    if not cmd_str:
        raise ValueError("请输入要执行的测试命令")
    if _SHELL_METACHARS.search(cmd_str):
        raise ValueError("为防命令注入，测试命令禁止包含 shell 连接符或重定向符号（如 ; | & > < $ `）")
    argv = shlex.split(cmd_str, posix=(os.name != "nt"))
    argv = [a.strip('"') if (len(a) >= 2 and a[0] == '"' and a[-1] == '"') else a for a in argv]
    _validate_test_argv(argv)

    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")

    tgt = (target or "main").strip().lower()
    if tgt == "main":
        iso = inspect_mission_git_isolation(bus, mission_id)
        if not iso.get("repo_root"):
            raise ValueError("任务未配置可运行测试的仓库根目录")
        run_dir = Path(iso["repo_root"]).resolve()
    else:
        wt = _get_worktree_row(bus, mission_id, tgt)
        run_dir = Path(wt["worktree_path"]).resolve()
        if not run_dir.is_dir():
            raise ValueError(f"成员 '{tgt}' 的工作树目录已不存在")

    tested_preview = _main_preview(iso) if tgt == "main" else ""
    if tgt != "main":
        if _dispatch_state(bus, mission_id, wt["worktree_id"])[0] in ("queued", "running", "pending_confirmation"):
            raise ValueError("请等待成员交付后再运行测试")
        wt = _working_scope(wt, mission)
        if wt["status"] != "active" or not wt["allowed_paths"]:
            raise ValueError("仅可测试当前章程下正在开发的工作树")
        tested_preview = _export_worktree_patch(wt)["preview_id"]
        if not tested_preview:
            raise ValueError("工作树范围或文件类型不符合章程，请先核对差异")
    t0 = time.monotonic()
    bounded_timeout = max(5, min(int(timeout_sec or 120), 180))
    # Resolve runner binary strictly from verified independent Python / trusted PATH (Q1).
    exe_stem = Path(argv[0]).stem.lower()
    if exe_stem in ("python", "python3", "py") or re.fullmatch(r"python\d+(?:\.\d+)?", exe_stem):
        from bridge_config import get_config
        cfg = get_config()
        if ("/" in argv[0] or "\\" in argv[0]) and Path(argv[0]).is_file():
            if not _verify_independent_python(Path(argv[0]), repo_root=run_dir):
                raise ValueError("指定的 Python 解释器无效或位于待测仓库内")
            resolved_exe = str(Path(argv[0]).resolve())
        else:
            resolved_exe = resolve_trusted_test_python(cfg, repo_root=run_dir)
    elif ("/" in argv[0] or "\\" in argv[0]) and Path(argv[0]).is_file():
        # Already allowlisted as trusted node_exe in _validate_test_argv
        resolved_exe = str(Path(argv[0]).resolve())
    else:
        resolved_exe = safe_which(argv[0])
        if not resolved_exe:
            raise ValueError(f"无法在系统 PATH 中定位测试可执行文件 '{argv[0]}'")
    if os.name == "nt" and resolved_exe.lower().endswith((".cmd", ".bat")):
        for a in argv[1:]:
            if any(ch in str(a) for ch in ('"', "'", "%", "!", "^", "\r", "\n")):
                raise ValueError("Windows 批处理测试运行器参数包含受限字符")
    run_argv = [resolved_exe, *argv[1:]]
    test_env = build_minimal_child_env("test", extra={"PYTHONDONTWRITEBYTECODE": "1"})
    popen_kw: Dict[str, Any] = {
        "cwd": str(run_dir),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "env": test_env,
    }
    if os.name == "nt":
        popen_kw["creationflags"] = _NO_WIN | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kw["start_new_session"] = True
    stdout_bytes = b""
    stderr_bytes = b""
    try:
        proc = subprocess.Popen(run_argv, **popen_kw)
        out_res: List[Tuple[bytes, bool]] = []
        err_res: List[Tuple[bytes, bool]] = []
        t_out = threading.Thread(target=lambda: out_res.append(_read_bounded_stream(proc.stdout)), daemon=True)
        t_err = threading.Thread(target=lambda: err_res.append(_read_bounded_stream(proc.stderr)), daemon=True)
        t_out.start()
        t_err.start()
        try:
            rc = proc.wait(timeout=bounded_timeout)
        except subprocess.TimeoutExpired:
            _terminate_test_process_tree(proc)
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
            rc = -1
        t_out.join(timeout=2)
        t_err.join(timeout=2)
        stdout_bytes, out_trunc = out_res[0] if out_res else (b"", False)
        stderr_bytes, err_trunc = err_res[0] if err_res else (b"", False)
        if rc == -1:
            combined = f"测试执行超过 {bounded_timeout} 秒已终止"
        else:
            combined = (_decode(stdout_bytes) + ("\n" + _decode(stderr_bytes) if stderr_bytes else "")).strip()
            if out_trunc or err_trunc:
                combined = (combined + "\n... [测试输出流超过 512 KiB 已按上限截断]").strip()
    except OSError as exc:
        raise ValueError(f"无法启动测试可执行文件 '{argv[0]}'：{exc}") from exc

    elapsed = round(time.monotonic() - t0, 2)
    summary_text, _ = _scrub(combined, max_len=4000)
    issue = ""
    if argv[1:3] == ["-m", "unittest"] and rc in (0, 5):
        issue = _unittest_issue(_decode(stderr_bytes))
    elif rc in (0, 5) and (Path(argv[0]).stem.lower() == "pytest" or argv[1:3] == ["-m", "pytest"]):
        options = argv[1:] if Path(argv[0]).stem.lower() == "pytest" else argv[3:]
        issue = _pytest_issue(options, _decode(stdout_bytes))
    if issue:
        summary_text = f"未通过：{issue}。\n{summary_text}"
    passed = rc == 0 and not issue
    status_str = "passed" if passed else "failed"
    if tgt == "main" and tested_preview:
        if _main_preview(inspect_mission_git_isolation(bus, mission_id)) != tested_preview:
            status_str, passed = "stale", False
            summary_text = "测试期间主工作区发生变化，请重新测试。\n" + summary_text
    if tgt != "main":
        if _export_worktree_patch(wt)["preview_id"] != tested_preview:
            status_str, passed = "stale", False
            summary_text = "测试期间工作树发生变化，请重新测试。\n" + summary_text
        with bus.transaction() as conn:
            conn.execute("""INSERT INTO worktree_checks(worktree_id,tested_preview) VALUES(?,?)
                         ON CONFLICT(worktree_id) DO UPDATE SET tested_preview=excluded.tested_preview""",
                         (wt["worktree_id"],tested_preview))
            conn.execute(
                "UPDATE mission_worktrees SET test_status = ?, test_summary = ?, updated_at = ? WHERE worktree_id = ? AND status='active'",
                (status_str, summary_text[:1000], time.time(), wt["worktree_id"]),
            )

    scope_lbl = "主工作区统一测试" if tgt == "main" else f"成员 `{tgt}` 隔离工作树测试"
    bus.send_message(
        sender="user",
        recipient="broadcast",
        kind="status",
        thread_id=mission["thread_id"],
        subject=f"[{scope_lbl}：{'通过' if passed else '失败'}]",
        body=f"命令：`{cmd_str}`\n退出码：{rc} | 耗时：{elapsed}s\n\n```\n{summary_text[-1200:]}\n```",
        authorization_source="User worktree test run",
        allow_duplicate=True,
    )
    return {
        "ok": True,
        "mission_id": mission_id,
        "target": tgt,
        "passed": passed,
        "exit_code": rc,
        "preview_id": tested_preview,
        "test_status": status_str,
        "elapsed_seconds": elapsed,
        "output": summary_text,
    }
