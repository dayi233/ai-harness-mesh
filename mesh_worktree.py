"""Controlled parallel development via isolated Git worktrees, conflict detection, selective adoption, rollback, and unified testing (1.8.0)."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from bridge_bus import BridgeBus, _FORBIDDEN_FILE_NAMES, _SECRET_PATTERNS
from bridge_config import STATE_DIR, local_process_lock
from mesh_recovery import redact_diagnostic_text
from mesh_workspace import validate_write_paths

WORKTREE_ROOT = STATE_DIR / "worktrees"
_MISSION_ID_RE = re.compile(r"^msn_[a-f0-9]{6,32}$")
_AGENT_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_SHELL_METACHARS = re.compile(r"[;&|`$<>\r\n]")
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
    env = None
    if env_extra:
        env = dict(os.environ)
        env.update(env_extra)
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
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
    for mount in brief.get("mounts") or []:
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
    if not cand:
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
        st = _git(repo_root, ["status", "--porcelain", "-z", "-uall"])
        for e in _parse_porcelain(_decode(st.stdout)):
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
    if not target.is_relative_to(base) or target == base:
        raise ValueError("工作树路径越界")
    return target


def _has_symlink_component(root_dir: Path, rel_path: str) -> bool:
    """Return True if rel_path or any parent directory beneath root_dir is a symlink/reparse point."""
    cur = root_dir
    for part in Path(rel_path).parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
            if stat.S_ISLNK(st.st_mode):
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
        if existing and existing["status"] == "active" and Path(existing["worktree_path"]).is_dir():
            return _format_wt_row(existing)

        if wt_path.exists():
            _git(repo_root, ["worktree", "remove", "--force", str(wt_path)])
            if wt_path.exists():
                shutil.rmtree(wt_path, ignore_errors=True)
        _git(repo_root, ["worktree", "prune"])
        _git(repo_root, ["branch", "-D", branch_name])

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


def _export_worktree_patch(wt: Dict[str, Any]) -> Dict[str, Any]:
    """Read-only inspection of tracked & untracked edits inside a member worktree using a temporary GIT_INDEX_FILE.

    Never mutates the worktree's real Git index or working directory.
    """
    wt_path = Path(wt["worktree_path"])
    repo_root = Path(wt["repo_root"]).resolve()
    allowed = wt["allowed_paths"]
    if not wt_path.is_dir():
        return {
            "exists": False,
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

    st = _git(wt_path, ["status", "--porcelain", "-z", "-uall"])
    entries = _parse_porcelain(_decode(st.stdout))
    changed_files: List[Dict[str, str]] = []
    all_touched: List[str] = []
    out_of_scope: List[str] = []
    forbidden: List[str] = []
    symlink_files: List[str] = []

    for e in entries:
        paths = _entry_paths(e)
        if any(Path(p).name.lower() in _FORBIDDEN_FILE_NAMES for p in paths):
            forbidden.extend(p for p in paths if p not in forbidden)
            continue
        changed_files.append(e)
        for p in paths:
            if p not in all_touched:
                all_touched.append(p)
            if _has_symlink_component(wt_path, p) and p not in symlink_files:
                symlink_files.append(p)
            if not _path_in_allowed(p, repo_root, allowed) and p not in out_of_scope:
                out_of_scope.append(p)

    patch_bytes = b""
    diff_stat = ""
    diff_text = ""
    diff_truncated = False

    if changed_files:
        with tempfile.TemporaryDirectory(prefix="mesh_wt_idx_") as idx_dir:
            tmp_idx = str(Path(idx_dir) / "index")
            env_idx = {"GIT_INDEX_FILE": tmp_idx}
            _git(wt_path, ["read-tree", wt["base_commit"]], env_extra=env_idx)
            _git(wt_path, ["add", "-A", "--", *all_touched], env_extra=env_idx)
            diff_bin = _git(
                wt_path,
                ["diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv", wt["base_commit"], "--", *all_touched],
                env_extra=env_idx,
            )
            patch_bytes = diff_bin.stdout or b""
            stat_res = _git(
                wt_path,
                ["diff", "--cached", "--stat", "--no-ext-diff", "--no-textconv", wt["base_commit"], "--", *all_touched],
                env_extra=env_idx,
            )
            diff_stat = _decode(stat_res.stdout).strip()
            txt_res = _git(
                wt_path,
                ["diff", "--cached", "--no-ext-diff", "--no-textconv", wt["base_commit"], "--", *all_touched],
                env_extra=env_idx,
            )
            diff_text, diff_truncated = _scrub(_decode(txt_res.stdout), max_len=40000)

        # Belt-and-suspenders: also catch any Git symlink mode (120000) inside generated patch
        if b"mode 120000" in patch_bytes and not symlink_files:
            symlink_files.append("(patch contains git symlink mode 120000)")

    return {
        "exists": True,
        "changed_files": changed_files,
        "all_touched_paths": all_touched,
        "out_of_scope_files": out_of_scope,
        "forbidden_files": forbidden,
        "symlink_files": symlink_files,
        "diff_stat": diff_stat,
        "diff_text": diff_text,
        "diff_truncated": diff_truncated,
        "patch_bytes": patch_bytes,
    }


def list_mission_worktrees(
    bus: BridgeBus,
    mission_id: str,
    *,
    include_diff: bool = False,
    for_mcp_agent: bool = False,
) -> Dict[str, Any]:
    """List all worktrees for a mission with strictly read-only diff summary, scope checks, and conflict matrix."""
    iso = inspect_mission_git_isolation(bus, mission_id, include_dirty_files=not for_mcp_agent)
    with bus._connect() as conn:
        rows = conn.execute(
            "SELECT * FROM mission_worktrees WHERE mission_id = ? ORDER BY created_at ASC",
            (mission_id,),
        ).fetchall()

    items: List[Dict[str, Any]] = []
    patches_by_agent: Dict[str, bytes] = {}
    files_by_agent: Dict[str, set] = {}
    active_wt_by_agent: Dict[str, Dict[str, Any]] = {}

    for r in rows:
        wt = _format_wt_row(r)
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
        item = {
            **wt,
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
                and bool(snap["changed_files"])
                and not snap["out_of_scope_files"]
                and not snap["forbidden_files"]
                and not snap["symlink_files"]
            ),
            "can_rollback": wt["status"] == "adopted" and bool(wt["applied_patch_path"]) and Path(wt["applied_patch_path"]).is_file(),
        }
        if include_diff:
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
                "detail": detail,
            })

    return {
        "ok": True,
        "mission_id": mission_id,
        "isolation": iso,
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

        snap = _export_worktree_patch(wt)
        if snap["forbidden_files"]:
            raise ValueError(f"检测到敏感凭据文件变更，已阻止采纳：{', '.join(snap['forbidden_files'])}")
        if snap["symlink_files"]:
            raise ValueError(f"检测到符号链接变更，已阻止采纳：{', '.join(snap['symlink_files'])}")
        if snap["out_of_scope_files"]:
            raise ValueError(f"检测到超出章程授权范围的文件修改，已阻止采纳：{', '.join(snap['out_of_scope_files'])}")
        if not snap["changed_files"] or not snap["patch_bytes"]:
            raise ValueError("该成员工作树中暂无可采纳的文件修改")

        repo_root = Path(wt["repo_root"]).resolve()
        # Distinguish user's own uncommitted edits from files already modified by earlier adopted members of this mission.
        mission_adopted_files: set = set()
        base_wt_dir = WORKTREE_ROOT.resolve()
        with bus._connect() as conn:
            for row in conn.execute(
                "SELECT applied_patch_path FROM mission_worktrees WHERE mission_id = ? AND status = 'adopted' AND applied_patch_path != ''",
                (mission_id,),
            ).fetchall():
                pp = Path(row[0]).resolve()
                if pp.is_file() and pp.is_relative_to(base_wt_dir):
                    ns = _git(repo_root, ["apply", "--numstat", str(pp)])
                    if ns.returncode == 0:
                        for line in _decode(ns.stdout).splitlines():
                            parts = line.split("\t", 2)
                            if len(parts) == 3 and parts[2].strip():
                                mission_adopted_files.add(parts[2].strip().replace("\\", "/"))

        # Guard user's original uncommitted work in repo_root (includes rename/delete source & dest paths!)
        main_st = _git(repo_root, ["status", "--porcelain", "-z", "-uall"])
        dirty_main = {p for e in _parse_porcelain(_decode(main_st.stdout)) for p in _entry_paths(e)}
        user_dirty = dirty_main - mission_adopted_files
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

        applied = _git(repo_root, ["apply", str(patch_file)])
        if applied.returncode != 0:
            patch_file.unlink(missing_ok=True)
            raise RuntimeError(f"应用补丁失败：{redact_diagnostic_text(_decode(applied.stderr))}")

        now = time.time()
        with bus.transaction() as conn:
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
        chk = _git(repo_root, ["apply", "-R", "--check", str(patch_path)])
        if chk.returncode != 0:
            err = redact_diagnostic_text(_decode(chk.stderr).strip(), max_len=300)
            raise ValueError(f"无法无损回退（主工作区相关行可能已被后续修改）：{err}")

        rev = _git(repo_root, ["apply", "-R", str(patch_path)])
        if rev.returncode != 0:
            raise RuntimeError(f"执行回退失败：{redact_diagnostic_text(_decode(rev.stderr))}")

        now = time.time()
        with bus.transaction() as conn:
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
    base_dir = WORKTREE_ROOT.resolve()
    if wt_path.is_relative_to(base_dir) and wt_path != base_dir:
        _git(repo_root, ["worktree", "remove", "--force", str(wt_path)])
        if wt_path.exists():
            shutil.rmtree(wt_path, ignore_errors=True)
    _git(repo_root, ["worktree", "prune"])
    if str(wt.get("branch_name") or "").startswith("mesh/"):
        _git(repo_root, ["branch", "-D", wt["branch_name"]])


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
        if wt["status"] == "adopted":
            raise ValueError("该成员修改已采纳，如需撤销请先执行回退 (rollback)")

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


def _validate_test_argv(argv: List[str]) -> None:
    """Strictly allow only recognized test runner invocations; reject arbitrary executables or inline code eval."""
    if not argv:
        raise ValueError("无法解析测试命令")
    exe_name = Path(argv[0]).name.lower()
    for suffix in (".exe", ".cmd", ".bat"):
        if exe_name.endswith(suffix):
            exe_name = exe_name[: -len(suffix)]
    if exe_name not in _ALLOWED_TEST_RUNNERS:
        raise ValueError(
            f"出于安全限制，测试命令仅允许受支持的测试运行器（{', '.join(sorted(_ALLOWED_TEST_RUNNERS))}），已拒绝 '{argv[0]}'"
        )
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

    t0 = time.monotonic()
    bounded_timeout = max(5, min(int(timeout_sec or 120), 180))
    try:
        proc = subprocess.run(
            argv,
            cwd=str(run_dir),
            capture_output=True,
            creationflags=_NO_WIN,
            timeout=bounded_timeout,
        )
        rc = proc.returncode
        combined = (_decode(proc.stdout) + ("\n" + _decode(proc.stderr) if proc.stderr else "")).strip()
    except subprocess.TimeoutExpired:
        rc = -1
        combined = f"测试执行超过 {bounded_timeout} 秒已终止"
    except OSError as exc:
        raise ValueError(f"无法启动测试可执行文件 '{argv[0]}'：{exc}") from exc

    elapsed = round(time.monotonic() - t0, 2)
    summary_text, _ = _scrub(combined, max_len=4000)
    passed = rc == 0
    status_str = "passed" if passed else "failed"

    if tgt != "main":
        with bus.transaction() as conn:
            conn.execute(
                "UPDATE mission_worktrees SET test_status = ?, test_summary = ?, updated_at = ? WHERE mission_id = ? AND agent_id = ?",
                (status_str, summary_text[:1000], time.time(), mission_id, tgt),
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
        "elapsed_seconds": elapsed,
        "output": summary_text,
    }
