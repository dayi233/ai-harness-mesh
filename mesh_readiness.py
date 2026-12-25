"""Unified agent readiness evaluation and three-layer tracking (1.5.1).

Single source of truth shared by the Console UI, MCP server, and mission
dispatchers so every entry point reports the exact same readiness state,
plain-language reason, and three-layer progress (message / job / artifact).
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from bridge_config import (
    agent_auto_sync_enabled,
    agy_dispatch_enabled,
    get_config,
)
from mesh_preflight import plugin_preflight
from mesh_models_v2 import agy_link_blocked
from mesh_capabilities import resolve_agent_capabilities

READINESS_LABELS: Dict[str, str] = {
    "ready": "可接单",
    "busy": "正在执行",
    "sync_only": "仅同步",
    "starting": "启动中",
    "needs_attention": "需要处理",
    "unknown": "暂时无法确认",
}

MESSAGE_STATE_LABELS: Dict[str, str] = {
    "none": "未投递",
    "queued": "已入箱",
    "claimed": "已领取",
    "read": "已读处理中",
    "replied": "已回复",
    "withdrawn": "已撤回",
}

JOB_STATE_LABELS: Dict[str, str] = {
    "none": "无关联作业",
    "queued": "排队中",
    "running": "执行中",
    "awaiting_reply": "等待回复",
    "completed": "已完成",
    "failed": "已失败",
    "retried": "已重派",
    "skipped": "已跳过",
    "cancelled": "已取消",
}

ARTIFACT_STATE_LABELS: Dict[str, str] = {
    "none": "暂无成果",
    "pending_verification": "待核验",
    "verified": "已通过",
    "rejected": "已退回",
}

AUTO_STREAM_DEFAULTS = {
    "antigravity", "codex", "dsh", "ds-bot",
    "claude-code", "opencode", "minimax-code",
    "qwen-code", "kimi-code", "gemini-cli", "codebuddy", "cursor",
}


def _active_claims_by_agent(bus: Any) -> Dict[str, int]:
    now = time.time()
    out: Dict[str, int] = {}
    with bus._connect() as conn:
        rows = conn.execute(
            "SELECT agent_id, COUNT(*) AS c FROM delivery_claims WHERE expires_at > ? GROUP BY agent_id",
            (now,),
        ).fetchall()
        for r in rows:
            out[str(r["agent_id"]).lower()] = int(r["c"])
    return out


def _active_streams_by_agent(bus: Any) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for row in bus.list_live_streams():
        aid = str(row.get("agent_id") or "").lower()
        if aid and aid not in out:
            out[aid] = row
    return out


def _running_headless_by_agent(bus: Any) -> Dict[str, int]:
    out: Dict[str, int] = {}
    with bus._connect() as conn:
        rows = conn.execute(
            "SELECT agent, COUNT(*) AS c FROM mission_jobs WHERE status = 'running' GROUP BY agent"
        ).fetchall()
        for r in rows:
            out[str(r["agent"]).lower()] = int(r["c"])
    return out


def _write_capability(agent_id: str) -> Dict[str, Any]:
    aid = agent_id.lower().strip()
    if aid == "codex":
        if os.name == "nt":
            return {
                "supported": False,
                "status": "experimental_readonly",
                "note": "Windows Codex 真实写入尚未通过稳定验收，当前建议按只读协作使用并在写入后核对磁盘文件。",
            }
        return {
            "supported": True,
            "status": "charter_scoped",
            "note": "需在章程中授权目录并在完成后核对磁盘文件。",
        }
    if aid == "dsh":
        return {
            "supported": True,
            "status": "worktree_scoped",
            "note": "DSH 支持通过隔离 Git 工作树在单一获准目录内写入，完成后自动恢复只读。",
        }
    if aid == "minimax-code":
        return {
            "supported": False,
            "status": "host_controlled",
            "note": "MiniMax Code 自动接单仅以只读模式调用 `--permission smart`，实际工具边界由宿主策略控制，Mesh 不会授予写目录权限。",
        }
    return {
        "supported": False,
        "status": "host_controlled",
        "note": "该客户端写入边界由宿主自身控制，Mesh 仅传递只读或章程约定。",
    }


def evaluate_agent_readiness(
    bus: Any,
    agent_id: str,
    *,
    cfg: Optional[Dict[str, Any]] = None,
    discovered_map: Optional[Dict[str, Dict[str, Any]]] = None,
    plugin_checks: Optional[Dict[str, Dict[str, Any]]] = None,
    presence_map: Optional[Dict[str, Dict[str, Any]]] = None,
    sync_states: Optional[Dict[str, Dict[str, Any]]] = None,
    claims_map: Optional[Dict[str, int]] = None,
    streams_map: Optional[Dict[str, Dict[str, Any]]] = None,
    running_map: Optional[Dict[str, int]] = None,
    dispatch_mode: str = "interactive",
    requires_write: bool = False,
) -> Dict[str, Any]:
    """Evaluate a single agent's dispatch readiness using unified rules."""
    aid = (agent_id or "").lower().strip()
    cfg = cfg or get_config()
    presence_map = presence_map if presence_map is not None else bus.list_presence()
    claims_map = claims_map if claims_map is not None else _active_claims_by_agent(bus)
    streams_map = streams_map if streams_map is not None else _active_streams_by_agent(bus)
    running_map = running_map if running_map is not None else _running_headless_by_agent(bus)
    plugin_checks = plugin_checks if plugin_checks is not None else plugin_preflight(cfg)

    registered_rows = {
        str(r.get("agent_id") or "").lower(): r
        for r in (bus.list_agents() if hasattr(bus, "list_agents") else [])
    }
    registered = set(bus.registered_agent_ids())
    reg_transport = str((registered_rows.get(aid) or {}).get("transport") or "").lower()
    disc = (discovered_map or {}).get(aid) or {}
    pres = presence_map.get(aid) or {"status": "offline", "seconds_ago": None, "note": ""}
    check = plugin_checks.get(aid)
    sync_info = (sync_states or {}).get(aid)

    in_flight_claims = claims_map.get(aid, 0)
    active_stream = streams_map.get(aid)
    running_jobs = running_map.get(aid, 0)
    is_busy = bool(in_flight_claims > 0 or active_stream is not None or running_jobs > 0)

    seconds_ago = pres.get("seconds_ago")
    pres_status = str(pres.get("status") or "offline")
    fresh_heartbeat = pres_status in ("online", "listening") and (seconds_ago is None or float(seconds_ago) <= 180.0)

    auto_sync = agent_auto_sync_enabled(aid, cfg.get("overrides"))
    if disc:
        is_auto_stream = bool(disc.get("auto_stream"))
    elif reg_transport == "mcp_stdio":
        is_auto_stream = False
    else:
        is_auto_stream = aid in AUTO_STREAM_DEFAULTS
    mode = (dispatch_mode or "interactive").lower().strip()

    telemetry = {
        "mcp": pres.get("mcp", {}),
        "quota": "unknown",
        "tool_state": "unknown",
        "reasoning_progress": (
            str(active_stream.get("phase") or "streaming")
            if active_stream
            else ("running" if running_jobs else "unknown")
        ),
    }
    if aid=="codex" and hasattr(bus,"last_quota_rejection"):
        telemetry["last_quota_rejection"] = bus.last_quota_rejection(aid)
    write_cap = _write_capability(aid)
    write_warning = write_cap["note"] if (requires_write and not write_cap["supported"]) else ""
    handshakes = bus.list_adapter_handshakes() if hasattr(bus, "list_adapter_handshakes") else {}
    cap_info = resolve_agent_capabilities(aid, handshake=handshakes.get(aid))

    def _pack(
        state: str,
        *,
        can_auto_accept: bool,
        reason: str,
        action: str,
        manual_pickup_required: bool = False,
        can_queue_async: bool = True,
    ) -> Dict[str, Any]:
        return {
            "agent_id": aid,
            "state": state,
            "label": READINESS_LABELS[state],
            "can_auto_accept": can_auto_accept,
            "can_queue_async": can_queue_async,
            "manual_pickup_required": manual_pickup_required,
            "busy": is_busy,
            "dispatch_mode": mode,
            "reason": reason,
            "action": action,
            "heartbeat_status": pres_status,
            "heartbeat_seconds_ago": seconds_ago,
            "plugin_status": check["status"] if check else "unknown",
            "auto_sync": auto_sync,
            "write_capability": write_cap,
            "write_warning": write_warning,
            "capabilities": cap_info,
            "telemetry": telemetry,
        }

    if aid not in registered:
        return _pack(
            "needs_attention",
            can_auto_accept=False,
            can_queue_async=False,
            reason="该智能体尚未启用或未注册入网",
            action="请先在「本机智能体接入中心」开启接入后再派发",
        )

    # Headless mode for Codex / DSH relies on local binaries rather than live UI heartbeat.
    if mode == "headless" and aid in ("codex", "dsh"):
        if aid == "codex":
            has_bin = bool(cfg.get("codex_exe") and Path(cfg["codex_exe"]).is_file())
            if not has_bin:
                return _pack(
                    "needs_attention",
                    can_auto_accept=False,
                    reason="未找到 Codex 可执行文件，无法后台无头派发",
                    action="请在设置 → 路径与环境配置中核对 Codex 路径",
                )
        else:
            has_bin = bool(
                cfg.get("node_exe")
                and Path(cfg["node_exe"]).is_file()
                and cfg.get("dsh_entry")
                and Path(cfg["dsh_entry"]).is_file()
            )
            if not has_bin:
                return _pack(
                    "needs_attention",
                    can_auto_accept=False,
                    reason="未找到 Node.js 或 DSH 入口脚本，无法后台无头派发",
                    action="请在设置 → 路径与环境配置中核对 Node.js 与 DSH 路径",
                )
        if is_busy:
            return _pack(
                "busy",
                can_auto_accept=True,
                reason="后台正在执行其他请求，新任务将排队处理",
                action="可继续发送并在任务进度中查看排队状态",
            )
        return _pack(
            "ready",
            can_auto_accept=True,
            reason="后台无头运行环境就绪，可直接接单",
            action="可直接发起任务",
        )

    # Plugin preflight check for built-in interactive adapters.
    if check and check.get("status") in ("missing", "warning"):
        return _pack(
            "needs_attention",
            can_auto_accept=False,
            manual_pickup_required=True,
            reason=check.get("detail") or "插件配置异常或未挂载",
            action="请在设置中更新或重新挂载插件后重启对应客户端",
        )

    if cap_info.get("version_drift") and not is_busy:
        return _pack(
            "needs_attention",
            can_auto_accept=False,
            manual_pickup_required=True,
            reason=cap_info.get("drift_message") or "运行中插件版本与当前 Mesh 不一致，请重启宿主",
            action="请重启对应客户端以加载最新版本的 Mesh 插件",
        )

    if disc and not disc.get("connected") and aid in AUTO_STREAM_DEFAULTS:
        return _pack(
            "needs_attention",
            can_auto_accept=False,
            manual_pickup_required=True,
            reason="客户端尚未完成 Mesh 挂载",
            action="请先在接入中心开启该客户端并重启宿主",
        )

    # Antigravity special-case: active execution always takes precedence; otherwise auto-sync on + dispatch off -> sync_only.
    if aid == "antigravity":
        if pres.get("note") == "agy-host-unavailable" and not fresh_heartbeat:
            return dict(_pack(
                "busy" if is_busy else "needs_attention",
                can_auto_accept=False, manual_pickup_required=True,
                reason="反重力本机服务暂时无法连接，已暂停领取新任务",
                action="检查反重力是否运行，等待监听恢复或重启客户端。请先核对原会话再重试",
            ), queue_confirmation=True)
        if auto_sync and agy_dispatch_enabled() and agy_link_blocked(cfg.get("overrides") or {}):
            return dict(_pack(
                "busy" if is_busy else "needs_attention",
                can_auto_accept=False, manual_pickup_required=True,
                reason="CLI 默认模型暂不可核对，请刷新目录或关闭联动",
                action="核实反重力 CLI 目录后再派发，或仅保留排队消息",
            ), queue_confirmation=True)
        if is_busy:
            return _pack(
                "busy",
                can_auto_accept=agy_dispatch_enabled() and auto_sync,
                reason="反重力正在处理上一轮请求，新消息将在本轮结束后顺序接单" if (auto_sync and agy_dispatch_enabled()) else "反重力正在处理进行中的请求（当前未开启新任务主动派发）",
                action="等待当前轮次完成，或查看实时状态",
            )
        if not auto_sync:
            return _pack(
                "needs_attention",
                can_auto_accept=False,
                manual_pickup_required=True,
                reason="反重力自动同步已暂停，无法自动接单或回传",
                action="开启自动同步与主动派发，或仅留消息由人工在反重力窗口领取",
            )
        if not agy_dispatch_enabled():
            return _pack(
                "sync_only",
                can_auto_accept=False,
                manual_pickup_required=True,
                reason="仅同步对话，无法主动接单",
                action="在设置中开启反重力「主动派发」，或选择换成员 / 仅留消息待人工领取",
            )
        if fresh_heartbeat:
            return _pack(
                "ready",
                can_auto_accept=True,
                reason="反重力监听在线且已开启主动派发，可直接接单",
                action="可直接发起任务",
            )
        return _pack(
            "starting",
            can_auto_accept=False,
            manual_pickup_required=True,
            reason="尚未检测到反重力近期监听心跳",
            action="确认反重力已打开；如刚挂载插件请重启反重力，或稍后重试",
        )

    # Auto-sync paused on other auto-stream clients
    if is_auto_stream and not auto_sync:
        return _pack(
            "needs_attention",
            can_auto_accept=False,
            manual_pickup_required=True,
            reason="自动同步已暂停，新消息将保留在收件箱等待人工领取",
            action="在设置中开启自动同步，或选择换成员 / 仅留消息",
        )

    # Codex interactive worker check
    if aid == "codex":
        worker_listening = sync_info.get("listening") if sync_info is not None else None
        if worker_listening is False:
            return _pack(
                "needs_attention",
                can_auto_accept=False,
                manual_pickup_required=True,
                reason="Codex 网状监听未开启，无法自动接单",
                action="在设置中开启 Codex 自动同步/网状监听",
            )
        if is_busy:
            return _pack(
                "busy",
                can_auto_accept=True,
                reason="Codex 正在执行当前任务，新消息将排队顺序处理",
                action="等待当前轮次完成",
            )
        if worker_listening is True or fresh_heartbeat:
            return _pack(
                "ready",
                can_auto_accept=True,
                reason="Codex 监听在线，可直接接单",
                action="可直接发起任务",
            )
        has_codex = bool(cfg.get("codex_exe") and Path(cfg["codex_exe"]).is_file())
        if has_codex:
            return _pack(
                "starting",
                can_auto_accept=False,
                manual_pickup_required=True,
                reason="Codex 尚未上报近期监听心跳，可能正在启动或控制台未运行",
                action="确认控制台已启动并开启 Codex 监听，或改用后台无头模式",
            )
        return _pack(
            "needs_attention",
            can_auto_accept=False,
            manual_pickup_required=True,
            reason="未检测到可用的 Codex 可执行文件",
            action="请在设置中配置 Codex 路径",
        )

    if aid=="opencode" and is_auto_stream and auto_sync and not is_busy:
        import mesh_opencode
        try:
            mesh_opencode.checked_view()
        except (OSError, ValueError):
            return _pack("needs_attention",can_auto_accept=False,manual_pickup_required=True,
                         reason="请检查 OpenCode 模型与派发强度",action="请打开设置核对当前模型")
    # DSH / DS Bot / Claude Code interactive auto-stream clients
    if is_auto_stream:
        if sync_info is not None and not sync_info.get("listening"):
            return _pack(
                "needs_attention",
                can_auto_accept=False,
                manual_pickup_required=True,
                reason="客户端自动监听未启用",
                action="在设置中开启自动同步并确认插件已启用",
            )
        if is_busy:
            return _pack(
                "busy",
                can_auto_accept=True,
                reason="客户端正在处理请求，后续消息将进入收件箱排队",
                action="等待当前轮次完成",
            )
        if fresh_heartbeat:
            return _pack(
                "ready",
                can_auto_accept=True,
                reason="客户端监听在线，可直接接单",
                action="可直接发起任务",
            )
        return _pack(
            "starting",
            can_auto_accept=False,
            manual_pickup_required=True,
            reason="等待客户端监听心跳（冷启动可能需要 30–60 秒）",
            action="确认客户端已打开且插件已生效，等待心跳后再派发或先留消息",
        )

    # Generic / manual MCP clients
    if is_busy:
        return _pack(
            "busy",
            can_auto_accept=False,
            manual_pickup_required=True,
            reason="正在处理其他请求（人工收件模式）",
            action="等待回复或由人工在客户端领取",
        )
    if fresh_heartbeat:
        return _pack(
            "ready",
            can_auto_accept=False,
            manual_pickup_required=True,
            reason="客户端在线（人工收件模式，需在端内主动领取或值守）",
            action="投递后可在客户端调用 bridge_inbox / bridge_wait_for_message 领取",
        )
    return _pack(
        "unknown",
        can_auto_accept=False,
        manual_pickup_required=True,
        reason="通用 MCP 接入且无近期心跳，需人工在客户端领取消息",
        action="留言仍可入箱，请在对应客户端中手动领取并回复",
    )


def needs_queue_confirmation(readiness: Optional[Dict[str, Any]]) -> bool:
    """Keep asynchronous notes available, but require a choice before queuing work that cannot start."""
    r = readiness or {}
    return r.get("queue_confirmation") is True or r.get("state") == "sync_only" or (
        r.get("agent_id") == "antigravity" and r.get("state") == "busy" and not r.get("can_auto_accept")
    )


def evaluate_all_readiness(
    bus: Any,
    agent_ids: Optional[Iterable[str]] = None,
    *,
    cfg: Optional[Dict[str, Any]] = None,
    discovered: Optional[List[Dict[str, Any]]] = None,
    plugin_checks: Optional[Dict[str, Dict[str, Any]]] = None,
    sync_states: Optional[Dict[str, Dict[str, Any]]] = None,
    dispatch_mode: str = "interactive",
    requires_write: bool = False,
) -> Dict[str, Dict[str, Any]]:
    """Evaluate readiness for all requested (or registered) agents in one pass."""
    cfg = cfg or get_config()
    ids = list(agent_ids) if agent_ids is not None else bus.registered_agent_ids()
    discovered_map = {str(d["agent_id"]).lower(): d for d in (discovered or []) if d.get("agent_id")}
    presence_map = bus.list_presence()
    claims_map = _active_claims_by_agent(bus)
    streams_map = _active_streams_by_agent(bus)
    running_map = _running_headless_by_agent(bus)
    checks = plugin_checks if plugin_checks is not None else plugin_preflight(cfg)
    return {
        aid: evaluate_agent_readiness(
            bus,
            aid,
            cfg=cfg,
            discovered_map=discovered_map,
            plugin_checks=checks,
            presence_map=presence_map,
            sync_states=sync_states,
            claims_map=claims_map,
            streams_map=streams_map,
            running_map=running_map,
            dispatch_mode=dispatch_mode,
            requires_write=requires_write,
        )
        for aid in ids
    }


def _message_layer(bus: Any, msg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not msg:
        return {"message_id": None, "state": "none", "label": MESSAGE_STATE_LABELS["none"],
                "created_at": None, "read_at": None, "replied_at": None}
    mid = msg.get("message_id")
    raw = str(msg.get("delivery_status") or "unread")
    state = raw
    if raw == "unread" and mid:
        with bus._connect() as conn:
            claimed = conn.execute(
                "SELECT 1 FROM delivery_claims WHERE message_id = ? AND expires_at > ?",
                (mid, time.time()),
            ).fetchone()
        state = "claimed" if claimed else "queued"
    elif raw not in MESSAGE_STATE_LABELS:
        state = "unknown"
    return {
        "message_id": mid,
        "state": state,
        "label": MESSAGE_STATE_LABELS.get(state, "状态未知"),
        "created_at": msg.get("created_at"),
        "read_at": msg.get("read_at"),
        "replied_at": msg.get("replied_at"),
    }


def _artifact_layer(
    reply_msg: Optional[Dict[str, Any]],
    mission: Optional[Dict[str, Any]] = None,
    *,
    is_accepted_receipt: bool = False,
) -> Dict[str, Any]:
    if not reply_msg:
        return {
            "reply_message_id": None,
            "state": "none",
            "label": ARTIFACT_STATE_LABELS["none"],
            "review_status": None,
        }
    rev = str(reply_msg.get("review_status") or "draft")
    if rev in ("verified", "integrated") or (is_accepted_receipt and mission and mission.get("status") == "resolved"):
        state = "verified"
    elif rev == "rejected":
        state = "rejected"
    else:
        # Receiving a reply alone MUST stay pending_verification until human verification.
        state = "pending_verification"
    return {
        "reply_message_id": reply_msg.get("message_id"),
        "state": state,
        "label": ARTIFACT_STATE_LABELS[state],
        "review_status": rev,
    }


def build_three_layer_status(
    bus: Any,
    *,
    job: Optional[Dict[str, Any]] = None,
    message: Optional[Dict[str, Any]] = None,
    mission: Optional[Dict[str, Any]] = None,
    readiness: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build separated Message / Job / Artifact status record with correlation IDs."""
    req_msg = message
    if not req_msg and job and job.get("request_message_id"):
        req_msg = bus.get_message(job["request_message_id"])

    agent = (job or {}).get("agent") or (req_msg or {}).get("recipient") or ""
    thread_id = (mission or {}).get("thread_id") or (req_msg or {}).get("thread_id")
    mission_id = (job or {}).get("mission_id") or (mission or {}).get("mission_id")

    reply_msg = None
    if job and job.get("reply_message_id"):
        reply_msg = bus.get_message(job["reply_message_id"])
    elif req_msg:
        reply_msg = bus.find_reply(req_msg["message_id"])

    failure_msg = None
    if req_msg and agent:
        failure_msg = bus.find_delivery_failure(req_msg["message_id"], agent)

    msg_layer = _message_layer(bus, req_msg)
    failure_body = str((failure_msg or {}).get("body") or "")
    if job:
        j_state = str(job.get("status") or "queued")
        job_layer = {
            "job_id": job["job_id"],
            "state": j_state,
            "label": JOB_STATE_LABELS.get(j_state, j_state),
            "phase": job.get("phase"),
            "mode": job.get("mode"),
            "error": job.get("error"),
        }
    else:
        job_layer = {
            "job_id": None,
            "state": "none",
            "label": JOB_STATE_LABELS["none"],
            "phase": None,
            "mode": None,
            "error": failure_body[:200] if failure_body else None,
        }
    is_accepted_receipt = bool(
        mission
        and mission.get("status") == "resolved"
        and req_msg
        and req_msg.get("kind") == "handoff"
        and reply_msg
        and reply_msg.get("sender") == mission.get("lead")
    )
    art_layer = _artifact_layer(reply_msg, mission, is_accepted_receipt=is_accepted_receipt)

    live_stream = None
    if thread_id and agent:
        for ls in bus.list_live_streams(thread_id):
            if ls.get("agent_id") == agent:
                live_stream = ls
                break

    agent_ready = readiness
    if agent_ready is None and agent and agent not in ("user", "broadcast"):
        agent_ready = evaluate_agent_readiness(bus, agent, dispatch_mode=(job or {}).get("mode") or "interactive")

    # Determine last_progress and recommended_action
    if art_layer["state"] == "verified":
        last_progress = "已收到回复并通过核验"
        rec_action = "无需进一步操作"
    elif art_layer["state"] == "rejected":
        last_progress = "已收到回复但被标记退回"
        rec_action = "可补充要求或重新派发"
    elif art_layer["state"] == "pending_verification":
        last_progress = "已收到回复，等待人工核验"
        rec_action = "核对回复内容与实际产物后再标记通过或结项"
    elif job_layer["state"] == "failed" or failure_msg:
        last_progress = job_layer["error"] or (failure_body[:160] if failure_body else "执行失败")
        rec_action = "先核对原客户端状态与错误原因，再决定重试、跳过或替换成员"
    elif job_layer["state"] in ("retried", "skipped", "cancelled"):
        last_progress = f"作业状态：{job_layer['label']}"
        rec_action = "保留历史记录，不参与本轮验收"
    elif live_stream:
        last_progress = str(live_stream.get("status_note") or "正在流式处理…")
        rec_action = "客户端仍在执行，请勿重复派发"
    elif msg_layer["state"] == "withdrawn":
        last_progress = "指令已撤回"
        rec_action = "如需继续请重新发送"
    elif msg_layer["state"] == "claimed":
        last_progress = "客户端已领取消息，准备执行"
        rec_action = "等待执行进展，请勿重复派发"
    elif msg_layer["state"] == "read":
        last_progress = "客户端已读，正在等待回复"
        rec_action = "如长时间无回复，请先核对原窗口状态"
    elif msg_layer["state"] == "queued":
        if agent_ready and not agent_ready.get("can_auto_accept"):
            last_progress = f"消息已入箱，但接收方当前为「{agent_ready['label']}」：{agent_ready['reason']}"
            rec_action = agent_ready["action"]
        else:
            last_progress = "消息已入箱，等待客户端领取"
            rec_action = "等待监听轮询接单"
    else:
        last_progress = f"作业状态：{job_layer['label']}"
        rec_action = "稍后刷新进度"

    attempt_id = (job or {}).get("job_id") or (req_msg or {}).get("message_id")
    return {
        "correlation_id": attempt_id,
        "attempt_id": attempt_id,
        "mission_id": mission_id,
        "thread_id": thread_id,
        "agent": agent,
        "phase": (job or {}).get("phase"),
        "message": msg_layer,
        "job": job_layer,
        "artifact": art_layer,
        "last_progress": last_progress,
        "recommended_action": rec_action,
        "readiness": agent_ready,
    }


def query_tracking_status(bus: Any, identifier: str, *, actor: str = 'user') -> Dict[str, Any]:
    """Query unified three-layer status by `job_id` or `message_id`."""
    from mesh_evidence import require_mission_actor
    ident = (identifier or "").strip()
    if not ident:
        raise ValueError("请提供 job_id 或 message_id")

    job = None
    with bus._connect() as conn:
        row = conn.execute(
            "SELECT j.*, d.mode, d.timeout_sec FROM mission_jobs j "
            "LEFT JOIN job_dispatch d USING(job_id) WHERE j.job_id = ?",
            (ident,),
        ).fetchone()
        if row:
            job = dict(row)

    if job:
        mission = bus.get_mission(job["mission_id"])
        if mission:
            require_mission_actor(mission, actor, "read_mission")
        req_msg = bus.get_message(job["request_message_id"]) if job.get("request_message_id") else None
        result = build_three_layer_status(bus, job=job, message=req_msg, mission=mission)
        return {"ok": True, "query_id": ident, "kind": "job", **result}

    msg = bus.get_message(ident)
    if not msg:
        raise ValueError(f"未找到编号为 '{ident}' 的消息或作业")

    mission = bus.get_mission_by_thread(msg["thread_id"])
    linked_job = None
    if mission:
        require_mission_actor(mission, actor, "read_mission")
        for candidate in bus.list_jobs(mission["mission_id"]):
            if candidate.get("request_message_id") == ident or candidate.get("reply_message_id") == ident:
                linked_job = candidate
                break
    elif actor != "user" and not bus.can_actor_access_thread(msg["thread_id"], actor):
        raise ValueError("无权查询非参与线程的消息状态")
    result = build_three_layer_status(bus, job=linked_job, message=msg, mission=mission)
    return {"ok": True, "query_id": ident, "kind": "message", **result}
