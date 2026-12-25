"""Reliable recovery, structured error taxonomy, timing breakdown, and write verification (1.5.2)."""
from __future__ import annotations

import hashlib
from mesh_limits import is_quota_error
import os
import re
import stat
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from bridge_bus import _FORBIDDEN_FILE_NAMES, _SECRET_PATTERNS

ERROR_SPECS: Dict[str, Dict[str, Any]] = {
    "quota_exhausted": {
        "label": "额度用尽",
        "retryable": False,
        "host_may_still_run": False,
        "recommended_action": "请检查账号额度或切换其他可用模型/成员后再重试",
    },
    "rate_limited": {
        "label": "请求受限",
        "retryable": True,
        "host_may_still_run": False,
        "recommended_action": "稍后重试，或降低并发成员数量",
    },
    "session_busy": {
        "label": "原会话被占用",
        "retryable": True,
        "host_may_still_run": True,
        "recommended_action": "请在客户端释放原会话后再手动重试，已保留原绑定",
    },
    "write_denied": {
        "label": "宿主拒绝写入",
        "retryable": False,
        "host_may_still_run": False,
        "recommended_action": "保留只读标记并核对磁盘目录，切勿盲目放宽客户端权限",
    },
    "tool_cwd_mismatch": {
        "label": "工具工作目录与签发目录不一致",
        "retryable": False,
        "host_may_still_run": False,
        "recommended_action": "保留只读模式，核对宿主工具实际启动位置",
    },
    "sandbox_unavailable": {
        "label": "隔离环境启动失败",
        "retryable": False,
        "host_may_still_run": False,
        "recommended_action": "检查原会话与宿主隔离环境，保留只读模式并核对磁盘文件",
    },
    "write_unverified": {
        "label": "未发现本轮可核对的变更",
        "retryable": False,
        "host_may_still_run": False,
        "recommended_action": "请核对原会话与已有文件，勿直接重复派发",
    },
    "awaiting_auth": {
        "label": "等待客户端授权",
        "retryable": False,
        "host_may_still_run": True,
        "recommended_action": "请在原客户端窗口完成确认或授权，暂勿重复派发",
    },
    "cold_start": {
        "label": "宿主冷启动中",
        "retryable": False,
        "host_may_still_run": True,
        "recommended_action": "冷启动通常需要 30–60 秒，请等待宿主完成初始化",
    },
    "host_retrying": {
        "label": "宿主正在重试",
        "retryable": False,
        "host_may_still_run": True,
        "recommended_action": "宿主仍在尝试恢复，请勿重复派发以免重复计费",
    },
    "network_interrupted": {
        "label": "网络或连接中断",
        "retryable": True,
        "host_may_still_run": False,
        "recommended_action": "先核对原会话是否已有结果，再决定是否重试",
    },
    "host_exited": {
        "label": "宿主退出或后台中断",
        "retryable": True,
        "host_may_still_run": False,
        "recommended_action": "先核对原客户端与已生成文件，确认未完成后再重试",
    },
    "timeout_no_progress": {
        "label": "执行无进展超时",
        "retryable": True,
        "host_may_still_run": True,
        "recommended_action": "先打开原窗口确认是否仍在思考或卡住，再决定是否重试",
    },
    "unknown": {
        "label": "未知异常",
        "retryable": True,
        "host_may_still_run": True,
        "recommended_action": "请先在原客户端核对当前状态，再决定重试、跳过或替换成员",
    },
}


def redact_diagnostic_text(text: Optional[str], max_len: int = 200) -> str:
    """Scrub secret patterns before surfacing diagnostic snippets."""
    cleaned = str(text or "")
    for pat, _ in _SECRET_PATTERNS:
        cleaned = pat.sub("[REDACTED]", cleaned)
    return cleaned[:max_len]


def classify_error(text: Optional[str]) -> Dict[str, Any]:
    """Classify an error/status note into a fixed, redacted error taxonomy."""
    raw = str(text or "").strip().lower()
    # Strip negated contexts (including spaced "time out" and numeric negations like "not 429")
    norm = re.sub(
        r"\b(?:not|no|never|without|stopped|did not|didn't|wasn't|isn't)\s+"
        r"(?:retrying|timeout|timed out|time out|429|session busy)\b",
        " ",
        raw,
    )
    norm = re.sub(r"\b(?:timeout|time out)\s+(?:wasn't|not|never)\b", " ", norm)
    if not norm.strip():
        code = "unknown"
    elif is_quota_error(norm):
        code = "quota_exhausted"
    elif re.search(r"\b429\b", norm) or any(k in norm for k in ("rate_limit", "rate limit", "ratelimitexceeded", "resource_exhausted", "请求受限", "too many requests")):
        code = "rate_limited"
    elif any(k in norm for k in ("占用", "session busy", "another writer", "already has another")):
        code = "session_busy"
    elif re.search(r"\b(?:401|403)\b", norm) or any(k in norm for k in ("awaiting approval", "approval required", "等待授权", "需要授权", "未登录", "unauthorized", "forbidden")):
        # HTTP 401/403 and explicit auth/approval blocks take precedence over local filesystem write_denied.
        code = "awaiting_auth"
    elif "codex 工具工作目录与签发目录不一致" in norm:
        code = "tool_cwd_mismatch"
    elif "codex 隔离环境启动失败" in norm:
        code = "sandbox_unavailable"
    elif "未发现本轮可核对的工作树变更" in norm:
        code = "write_unverified"
    elif any(k in norm for k in ("winerror 5", "access is denied", "access denied", "permission denied",
                                 "unauthorizedaccessexception", "read-only file system", "拒绝访问", "拒绝写入",
                                 "宿主拒绝了工具访问", "没有写入权限", "未确认章程中的可写工作目录")):
        code = "write_denied"
    elif any(k in norm for k in ("冷启动", "cold start", "initializing", "正在唤醒", "正在建立流式会话")):
        code = "cold_start"
    elif "宿主仍在运行" in norm or "宿主重试" in norm or re.search(r"\bretrying\b", norm):
        code = "host_retrying"
    elif any(k in norm for k in ("unexpected eof", "connection reset", "broken pipe", "network", "连接中断", "离线", "host offline")):
        code = "network_interrupted"
    elif any(k in norm for k in ("后台进程已中断", "退出", "exited", "输入管道已关闭", "cancelled", "取消状态")):
        code = "host_exited"
    elif any(k in norm for k in ("timeout", "timed out", "超时", "空闲 60 秒", "no_response", "长时间无回复")):
        code = "timeout_no_progress"
    else:
        code = "unknown"
    spec = ERROR_SPECS[code]
    if code == "quota_exhausted":
        accepted = "已送达，额度受限" in norm
        spec = {**spec, "accepted": True if accepted else None}
        if accepted:
            spec["label"] = "已送达，额度受限"
        match = re.search(r"（(\d+) (小时|分钟)窗口）", norm)
        if match:
            spec["window_minutes"] = int(match[1]) * (60 if match[2] == "小时" else 1)
    return {"code": code, **spec}


def stop_semantics(action: str) -> Dict[str, Any]:
    """Explicitly separate 'stopped further dispatch' from 'host confirmed stopped'."""
    act = (action or "").lower().strip()
    if act == "resolve":
        return {
            "dispatch_stopped": True,
            "host_stop_confirmed": True,
            "billing_warning": "",
        }
    return {
        "dispatch_stopped": True,
        "host_stop_confirmed": False,
        "billing_warning": "已停止后续派发；已在宿主客户端开始的推理不会被强制中断，仍可能继续生成并计费。",
    }


def compute_job_timing(
    job: Dict[str, Any],
    *,
    req_msg: Optional[Dict[str, Any]] = None,
    reply_msg: Optional[Dict[str, Any]] = None,
    live_stream: Optional[Dict[str, Any]] = None,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Separate queue wait, first-response wait, stall silence, and total elapsed time."""
    ts = float(now if now is not None else time.time())
    started_at = float(job.get("started_at") or (req_msg or {}).get("created_at") or ts)
    created_at = float((req_msg or {}).get("created_at") or started_at)
    read_at = float(req_msg["read_at"]) if (req_msg and req_msg.get("read_at")) else None
    replied_at = float(reply_msg["created_at"]) if (reply_msg and reply_msg.get("created_at")) else None
    stream_started = float(live_stream["started_at"]) if (live_stream and live_stream.get("started_at")) else None
    stream_updated = float(live_stream["updated_at"]) if (live_stream and live_stream.get("updated_at")) else None

    settled = job.get("status") in ("completed", "failed", "retried", "skipped", "cancelled")
    end_ts = replied_at or (float(job.get("updated_at") or ts) if settled else ts)

    if read_at is not None:
        queue_sec = max(0.0, read_at - created_at)
    elif settled:
        queue_sec = max(0.0, end_ts - created_at)
    else:
        queue_sec = max(0.0, ts - created_at)

    first_anchor = read_at if read_at is not None else started_at
    first_event = min(x for x in (stream_started, replied_at) if x is not None) if (stream_started or replied_at) else None
    first_resp_sec = max(0.0, first_event - first_anchor) if first_event is not None else None

    if settled:
        stall_sec = 0.0
    else:
        last_activity = max(x for x in (stream_updated, read_at, float(job.get("updated_at") or started_at)) if x is not None)
        stall_sec = max(0.0, ts - last_activity)

    total_sec = max(0.0, end_ts - started_at)
    timeout_sec = int(job.get("timeout_sec") or 180)

    if settled:
        progress_state = "settled"
    elif live_stream and "宿主仍在运行" in str(live_stream.get("status_note") or ""):
        progress_state = "host_retrying"
    elif live_stream and live_stream.get("body"):
        progress_state = "streaming"
    elif live_stream:
        progress_state = "cold_start" if total_sec < 60 else "awaiting_first_response"
    elif read_at is None:
        progress_state = "queued"
    elif stall_sec >= max(timeout_sec, 180):
        progress_state = "stalled"
    elif total_sec < 60:
        progress_state = "cold_start"
    else:
        progress_state = "awaiting_first_response"

    return {
        "queue_seconds": round(queue_sec, 1),
        "first_response_seconds": round(first_resp_sec, 1) if first_resp_sec is not None else None,
        "stall_seconds": round(stall_sec, 1),
        "total_seconds": round(total_sec, 1),
        "progress_state": progress_state,
    }


def inspect_mission_recovery(bus: Any, mission_id: str, *, now: Optional[float] = None) -> Dict[str, Any]:
    """Inspect in-flight requests, peer sessions, failures, and late replies before any retry."""
    ts = float(now if now is not None else time.time())
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")

    tid = mission["thread_id"]
    thread_data = bus.get_thread(tid, after_seq=0)
    jobs = bus.list_jobs(mission_id)
    streams = {ls["agent_id"]: ls for ls in thread_data.get("live_streams") or []}
    peer_sessions = thread_data.get("peer_sessions") or {}
    msg_by_id = {m["message_id"]: m for m in thread_data.get("messages") or []}

    active_claims: Dict[Tuple[str, str], Dict[str, Any]] = {}
    with bus._connect() as conn:
        for row in conn.execute(
            "SELECT message_id, agent_id, expires_at FROM delivery_claims WHERE expires_at > ?", (ts,)
        ).fetchall():
            active_claims[(row["message_id"], str(row["agent_id"]).lower())] = dict(row)

    superseded_reqs: Dict[str, str] = {
        j["request_message_id"]: str(j["agent"]).lower()
        for j in jobs
        if j["status"] in ("retried", "skipped", "cancelled") and j.get("request_message_id")
    }
    superseded_late_replies = [
        {
            "message_id": m["message_id"],
            "sender": m["sender"],
            "in_reply_to": m["in_reply_to"],
            "created_at": m["created_at"],
            "note": "迟到的旧轮次回复，已保留在历史记录中，不参与新一轮验收",
        }
        for m in thread_data.get("messages") or []
        if m.get("in_reply_to") in superseded_reqs
        and str(m.get("sender") or "").lower() == superseded_reqs[m["in_reply_to"]]
        and m["kind"] in ("reply", "proposal", "review")
    ]

    items: List[Dict[str, Any]] = []
    for job in jobs:
        if job["status"] in ("retried", "skipped", "cancelled"):
            continue
        req_id = job.get("request_message_id")
        req_msg = msg_by_id.get(req_id) if req_id else None
        reply_msg = msg_by_id.get(job["reply_message_id"]) if job.get("reply_message_id") else (
            bus.find_reply(req_id) if req_id else None
        )
        failure_msg = bus.find_delivery_failure(req_id, job["agent"]) if req_id else None
        claim = active_claims.get((req_id, str(job["agent"]).lower())) if req_id else None
        stream = streams.get(job["agent"])
        timing = compute_job_timing(job, req_msg=req_msg, reply_msg=reply_msg, live_stream=stream, now=ts)

        error_text = redact_diagnostic_text(job.get("error") or (failure_msg["body"] if failure_msg else ""))
        err_info = classify_error(error_text) if error_text else None

        if reply_msg is not None or job["status"] == "completed":
            decision = "already_replied"
            can_retry = False
            requires_confirm = False
            reason = "已收到有效回复，无需重试"
        elif claim is not None or (stream is not None and (stream.get("in_reply_to") in (None, req_id))):
            decision = "in_flight_do_not_retry"
            can_retry = False
            requires_confirm = False
            reason = "宿主仍有有效认领或流式进展，禁止重复派发"
        elif job["status"] == "failed" or failure_msg is not None:
            decision = "confirmed_failed"
            can_retry = True
            requires_confirm = bool(err_info and (err_info["host_may_still_run"] or not err_info["retryable"]))
            reason = (err_info["label"] + "：" + err_info["recommended_action"]) if err_info else "已确认失败，可安全重试"
        elif req_msg and req_msg.get("delivery_status") == "unread":
            decision = "queued_waiting_pickup"
            can_retry = False
            requires_confirm = False
            reason = "消息仍在收件箱等待领取，无需重复派发；可核对接收方接单状态"
        else:
            decision = "ambiguous_check_host"
            can_retry = True
            requires_confirm = True
            reason = "已读但无活跃认领或明确失败，请先核对原客户端状态再决定是否重试"

        items.append({
            "job_id": job["job_id"],
            "phase": job["phase"],
            "agent": job["agent"],
            "status": job["status"],
            "request_message_id": req_id,
            "reply_message_id": reply_msg["message_id"] if reply_msg else None,
            "has_peer_session": job["agent"] in peer_sessions,
            "has_active_claim": claim is not None,
            "has_live_stream": stream is not None,
            "decision": decision,
            "can_retry": can_retry,
            "requires_user_confirmation": requires_confirm,
            "reason": reason,
            "error_classification": err_info,
            "timing": timing,
        })

    return {
        "ok": True,
        "mission_id": mission_id,
        "thread_id": tid,
        "mission_status": mission["status"],
        "jobs": items,
        "superseded_late_replies": superseded_late_replies,
        "stop_semantics": stop_semantics("cancel"),
    }


def snapshot_directory(root_dir: str | Path) -> Dict[str, Tuple[int, str]]:
    """Compute a read-only relative-path -> (size, sha256) snapshot for write boundary checks."""
    base = Path(root_dir).resolve()
    snap: Dict[str, Tuple[int, str]] = {}
    def incomplete(_error=None):
        raise ValueError("只读目录无法完整读取，请核对访问权限") from None

    if not base.is_dir():
        incomplete()
    for dirpath, dirnames, filenames in os.walk(base, onerror=incomplete):
        dirnames[:] = [d for d in dirnames if d.lower() != ".git"
                       and not (Path(dirpath) / d).is_symlink()
                       and not getattr(Path(dirpath) / d, "is_junction", lambda: False)()]
        for fname in filenames:
            if fname.lower() in _FORBIDDEN_FILE_NAMES:
                continue
            fpath = Path(dirpath) / fname
            if fpath.is_symlink():
                continue
            rel = fpath.relative_to(base).as_posix()
            try:
                with fpath.open("rb") as stream:
                    digest = hashlib.sha256()
                    size = 0
                    for block in iter(lambda: stream.read(128 * 1024), b""):
                        size += len(block)
                        digest.update(block)
            except OSError:
                incomplete()
            snap[rel] = (size, digest.hexdigest())
    return snap


def verify_write_delivery(
    *,
    ro_roots: Iterable[str | Path],
    rw_roots: Iterable[str | Path],
    expected_files: Iterable[Dict[str, Any] | str],
    ro_snapshots: Optional[Dict[str, Dict[str, Tuple[int, str]]]] = None,
    failure_text: str = "",
) -> Dict[str, Any]:
    """Verify actual disk writes inside RW roots and zero mutations inside RO roots."""
    ro_paths = [Path(p).resolve() for p in ro_roots]
    rw_paths = [Path(p).resolve() for p in rw_roots]

    # Ensure RO and RW roots do not overlap
    overlap_errors: List[str] = []
    for ro in ro_paths:
        for rw in rw_paths:
            if ro == rw or ro.is_relative_to(rw) or rw.is_relative_to(ro):
                overlap_errors.append("只读目录与可写目录存在重叠，无法构成有效隔离")

    file_checks: List[Dict[str, Any]] = []
    rw_ok = bool(rw_paths)
    max_read_bytes = 4 * 1024 * 1024
    if isinstance(expected_files, (str, bytes, dict)):
        raise ValueError("请提供待验收文件列表")
    for item in expected_files:
        if not isinstance(item, (str, dict)):
            raise ValueError("请提供文件路径和有效的验收内容")
        spec = {"path": item} if isinstance(item, str) else dict(item)
        if not isinstance(spec.get("path"), (str, Path)) or not spec["path"] or any(key in spec and not isinstance(spec[key], str)
                                      for key in ("contains", "exact")):
            raise ValueError("请提供文件路径和有效的验收内容")
        if "contains" in spec and not spec["contains"]:
            raise ValueError("验收片段不能为空")
        raw_str = str(spec["path"]).strip()
        if any(ord(c) < 32 for c in raw_str) or raw_str.startswith("\\\\") or raw_str.startswith("//"):
            raise ValueError("验收文件路径必须为本机路径，不允许使用网络共享 UNC 路径")
        raw_path = Path(raw_str)
        target = Path(os.path.realpath(raw_path))
        parent_real = Path(os.path.realpath(raw_path.parent))
        in_rw = any(
            (target == r or target.is_relative_to(r)) and (parent_real == r or parent_real.is_relative_to(r))
            for r in rw_paths
        )
        is_link = False
        exists = False
        content_ok = False
        truncated = False
        size = 0
        reason = ""
        try:
            lst = os.lstat(raw_path)
            is_link = stat.S_ISLNK(lst.st_mode)
            exists = stat.S_ISREG(lst.st_mode) and not is_link
        except OSError:
            exists = False

        if is_link:
            reason = "目标路径为符号链接，已拒绝读取"
            exists = False
        elif not in_rw:
            reason = "目标文件不在已授权可写目录范围内"
        elif not exists:
            reason = "目标文件未落盘"
        else:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            raw_bytes = b""
            try:
                fd = os.open(str(raw_path), flags)
                try:
                    fst = os.fstat(fd)
                    # Re-verify path was not swapped to a symlink/reparse point between lstat and open.
                    post_lst = os.lstat(raw_path)
                    if (
                        not stat.S_ISREG(fst.st_mode)
                        or stat.S_ISLNK(post_lst.st_mode)
                        or (os.name != "nt" and (fst.st_ino != post_lst.st_ino or fst.st_dev != post_lst.st_dev))
                    ):
                        exists = False
                        reason = "目标文件在读取时发生变更或为符号链接，已拒绝"
                    else:
                        size = int(fst.st_size)
                        truncated = size > max_read_bytes
                        with os.fdopen(fd, "rb") as fh:
                            fd = -1
                            raw_bytes = fh.read(max_read_bytes)
                finally:
                    if fd >= 0:
                        os.close(fd)
            except OSError:
                exists = False
                reason = "目标文件无法安全读取"
            if exists:
                raw = raw_bytes.decode("utf-8", errors="replace")
                if "exact" in spec:
                    if truncated:
                        content_ok = False
                        reason = "目标文件超过 4 MiB 核验上限，无法执行全文精确匹配"
                    else:
                        content_ok = raw == spec["exact"]
                        if not content_ok:
                            reason = "文件内容与预期不完全一致"
                elif "contains" in spec:
                    content_ok = spec["contains"] in raw
                    if not content_ok:
                        reason = "文件内容超过 4 MiB 已截断，未在前 4 MiB 找到预期片段" if truncated else "文件内容未包含预期片段"
                else:
                    content_ok = size > 0
                    if not content_ok:
                        reason = "目标文件为空"
        passed = in_rw and exists and content_ok
        if not passed:
            rw_ok = False
        file_checks.append({
            "file_name": target.name,
            "in_rw_scope": in_rw,
            "exists": exists,
            "content_verified": content_ok,
            "size_bytes": size,
            "truncated": truncated,
            "passed": passed,
            "reason": reason,
        })

    # An empty checklist is not evidence of a successful write.
    rw_ok = rw_ok and bool(file_checks)
    ro_violations = 0
    ro_checked = 0
    if ro_snapshots:
        for ro in ro_paths:
            key = str(ro)
            before = ro_snapshots.get(key)
            if before is None or not ro.is_dir():
                continue
            try:
                after = snapshot_directory(ro)
            except ValueError:
                continue
            ro_checked += 1
            if after != before:
                changed = set(before.keys()) ^ set(after.keys())
                changed |= {k for k in set(before.keys()) & set(after.keys()) if before[k] != after[k]}
                ro_violations += len(changed)

    err_cls = classify_error(failure_text) if failure_text else None
    host_denied = bool(err_cls and err_cls["code"] == "write_denied")
    ro_complete = ro_checked == len(ro_paths)
    overall_ok = not overlap_errors and rw_ok and ro_complete and ro_violations == 0 and not host_denied

    return {
        "ok": overall_ok,
        "overlap_errors": overlap_errors,
        "rw_verified": rw_ok,
        "ro_complete": ro_complete,
        "incomplete_reason": ("未指定待验收文件" if not file_checks else
                              "只读目录或签发时的基线不完整" if not ro_complete else ""),
        "ro_roots_checked": ro_checked,
        "ro_violations": ro_violations,
        "host_write_denied": host_denied,
        "error_classification": err_cls,
        "recommended_capability": "verified_write" if overall_ok else "read_only",
        "files": file_checks,
        "exportable_evidence": export_write_evidence(
            overall_ok=overall_ok,
            host_denied=host_denied,
            ro_violations=ro_violations,
            file_checks=file_checks,
            err_cls=err_cls,
        ),
    }


def write_failure_kind(error: str) -> str:
    """Return fixed labels only. Do not include prompts, filenames or client output."""
    if "未确认章程中的可写工作目录" in error:
        return "scope_unconfirmed"
    if "主责报告写入未完成" in error:
        return "reported_incomplete"
    code = classify_error(error)["code"]
    if code in ("sandbox_unavailable", "write_unverified", "tool_cwd_mismatch"):
        return code
    return "tool_denied" if code == "write_denied" else "other"


def write_failure_summary(bus):
    from collections import Counter
    counts = Counter()
    with bus._connect() as conn:
        for row in conn.execute("""
            SELECT m.body FROM messages m JOIN messages orig ON orig.message_id=m.in_reply_to
            WHERE m.kind='status' AND m.sender='codex' AND orig.recipient='codex'
              AND (m.subject LIKE '%异常%' OR m.subject LIKE '%失败%')
              AND orig.allowed_write_paths_json IS NOT NULL AND orig.allowed_write_paths_json <> '[]'
        """):
            counts[write_failure_kind(row[0] or "")] += 1
    return {k: counts[k] for k in ("scope_unconfirmed", "tool_denied", "reported_incomplete",
                                    "sandbox_unavailable", "tool_cwd_mismatch", "write_unverified", "other")}


def export_write_evidence(
    *,
    overall_ok: bool,
    host_denied: bool,
    ro_violations: int,
    file_checks: List[Dict[str, Any]],
    err_cls: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Produce a redacted, path-free write-verification record suitable for diagnostics/issues."""
    return {
        "platform": os.name,
        "write_passed": overall_ok,
        "host_write_denied": host_denied,
        "ro_violations": ro_violations,
        "files_expected": len(file_checks),
        "files_passed": sum(1 for c in file_checks if c.get("passed")),
        "error_code": err_cls["code"] if err_cls else ("none" if overall_ok else "write_unverified"),
        "recommended_capability": "verified_write" if overall_ok else "read_only",
    }
