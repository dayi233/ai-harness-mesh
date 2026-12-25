"""Mission orchestration engine: Brief -> Parallel Proposals -> Peer Review Round -> User Charter -> Execution.

Runs Codex and DSH read-only proposal/review jobs in background threads via `delegate_headless_task`,
while routing Antigravity's turns through the shared inbox (`bridge_send_message` / `bridge_reply`)
so an active Antigravity session (or listener) can participate cleanly within platform terms.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Dict, List, Optional

from bridge_bus import BridgeBus
from bridge_config import agent_auto_sync_enabled, agy_dispatch_enabled
from bridge_runners import delegate_headless_task
from cli_stream_bridge import find_agent_cli
from mesh_workspace import mount_context, validate_write_paths
from mesh_directives import withdraw_pending, recipients
from mesh_readiness import build_three_layer_status, evaluate_agent_readiness, evaluate_all_readiness, needs_queue_confirmation
from mesh_recovery import classify_error, compute_job_timing, redact_diagnostic_text, snapshot_directory, stop_semantics
from mesh_evidence import build_disagreement_summary, build_replacement_context, list_ledger_entries


def _is_auto_stream_agent(agent_id: str) -> bool:
    aid = (agent_id or "").lower().strip()
    if not agent_auto_sync_enabled(aid):
        return False
    if aid in ("codex", "dsh", "ds-bot"):
        return True
    if aid == "antigravity":
        return agy_dispatch_enabled()
    from cli_stream_bridge import ALL_CLI_STREAM_AGENTS
    return aid in ALL_CLI_STREAM_AGENTS and bool(find_agent_cli(aid))


def _format_brief_text(mission: Dict[str, Any], *, show_roles: bool = True) -> str:
    b = mission["brief"]
    parts = [
        f"任务标题: {mission['title']}",
        f"任务 ID: {mission['mission_id']} (thread_id={mission['thread_id']})",
        f"参与智能体: {', '.join(mission['participants'])}",
    ]
    if show_roles and b.get("roles"):
        roles = [f"{a} · {b['roles'][a]}" for a in mission["participants"] if a in b["roles"]]
        if roles:
            parts.append("建议分工（不授予文件权限）\n" + "\n".join(roles))
    if b.get("max_reply_chars"):
        parts.append(f"提案和互评均不得超过 {b['max_reply_chars']} 个字符（含空格和标点），请压缩格式。")
    if b.get("goal"):
        parts.append(f"核心目标:\n{b['goal']}")
    if b.get("scope"):
        parts.append(f"范围与上下文:\n{b['scope']}")
    if b.get("mounts"):
        parts.append(mount_context(b["mounts"]))
    if b.get("acceptance"):
        parts.append(f"验收标准:\n{b['acceptance']}")
    if b.get("candidate_write_paths"):
        parts.append(f"候选可修改路径:\n{b['candidate_write_paths']}")
    return "\n\n".join(parts)


def _proposal_prompt(mission: Dict[str, Any], agent: str, *, workflow_mode: str = "full_team") -> str:
    wf = (workflow_mode or "full_team").strip().lower()
    if wf == "quick_review":
        return (
            f"你是参与本次任务的智能体 `{agent}`。用户已通过总控制台下达【快速复核】任务书（只读，跳过完整互评）。\n"
            "请严格保持只读，不要修改任何文件，也不要无故扫描无关目录。\n"
            "请用简洁清晰的中文独立核查并输出：\n"
            "1. 关键发现与可核查证据（标明文件/数据来源，勿臆测）；\n"
            "2. 风险、反例或尚未证实的假设；\n"
            "3. 最小可行验证步骤与建议结论。\n\n"
            "--- 任务书 ---\n"
            + _format_brief_text(mission)
        )
    if wf == "single":
        return (
            f"你是本次任务的唯一执行智能体 `{agent}`。当前处于【单智能体分析与准备（只读）】阶段。\n"
            "请严格保持只读，不要修改任何文件。\n"
            "请用简洁清晰的中文输出你的执行方案、关键风险点、验证门槛和具体步骤（3-6 步）。\n\n"
            "--- 任务书 ---\n"
            + _format_brief_text(mission)
        )
    return (
        f"你是参与本次任务的智能体 `{agent}`。用户已通过总控制台下达任务书，当前处于【第 1 阶段：只读方案征集】。\n"
        "请严格保持只读，不要修改任何文件，也不要无故扫描无关目录。\n"
        "请用简洁清晰的中文输出你的配队与执行提案，包含以下 4 个部分：\n"
        "1. 推荐主导方（Lead）及理由；\n"
        "2. 各参与方的具体分工建议与读写边界（哪些路径需写、哪些只读）；\n"
        "3. 关键风险点与验证门槛；\n"
        "4. 预估执行步骤（3-6 步）。\n\n"
        "--- 任务书 ---\n"
        + _format_brief_text(mission)
    )


def _review_prompt(
    mission: Dict[str, Any],
    agent: str,
    proposals: List[Dict[str, Any]],
    *,
    anonymous: bool = False,
) -> str:
    prop_blocks = []
    if anonymous:
        import hashlib
        ordered = sorted(
            proposals,
            key=lambda x: hashlib.sha256(f"{mission['mission_id']}:{x.get('message_id') or ''}".encode("utf-8")).hexdigest(),
        )
        for idx, p in enumerate(ordered):
            label = chr(ord("A") + (idx % 26)) if idx < 26 else str(idx + 1)
            prop_blocks.append(f"### 方案 {label}\n{p['body']}")
        intro = (
            f"你是参与本次任务的智能体 `{agent}`。当前处于【第 2 阶段：匿名交叉互评（只读）】。\n"
            "本次已启用匿名互评：以下各方案已隐去作者身份与消息编号（仅标记为方案 A/B/C…）以降低群体偏见；系统总线仍保留真实来源供人类操作者核查。\n"
            "请完全基于证据与可证伪性审阅各方案，并在点评中用「方案 A / 方案 B…」指代：\n"
        )
    else:
        for p in proposals:
            prop_blocks.append(f"### 来自 `{p['sender']}` 的原方案 (msg_id={p['message_id']})\n{p['body']}")
        intro = (
            f"你是参与本次任务的智能体 `{agent}`。当前处于【第 2 阶段：交叉互评（只读）】。\n"
            "以下是所有已提交的原方案。请你客观审阅其他成员的方案，并用简洁清晰的中文给出点评：\n"
        )
    ref_hint = "（以方案 A/B… 指代具体结论）" if anonymous else "（按 msg_id 引用具体结论）"
    return (
        intro
        + f"1. 值得采纳的亮点{ref_hint}；\n"
        + "2. 潜在遗漏、冲突、不可复现点或写入边界风险；\n"
        + "3. 你建议用户最终拍板时如何整合（主导方、分工微调、最小验证步骤）。\n"
        + "每项分歧单独列出双方结论、各自依据、最小验证步骤和可区分两者的预期结果。"
        + "缺少资料时列出待补项，重复结论可合并并保留引用。不得凭多数票判定已验证。\n\n"
        + "--- 任务书 ---\n"
        + _format_brief_text(mission,show_roles=not anonymous)
        + "\n\n--- 已收集方案 ---\n"
        + "\n\n".join(prop_blocks)
    )


def collect_phase_messages(bus: BridgeBus, mission: Dict[str, Any]) -> Dict[str, Any]:
    return _collect_phase_messages(bus, bus.get_mission(mission["mission_id"]))


def recover_background_jobs(bus: BridgeBus) -> Dict[str, Any]:
    """Reconcile interrupted headless jobs and in-flight interactive jobs after restart.

    Only call after acquiring exclusive ownership of the console database.
    Never automatically re-dispatches ambiguous interactive jobs.
    """
    summary = {
        "failed_headless": 0,
        "reconciled_replies": 0,
        "reconciled_failures": 0,
        "ambiguous_left": 0,
        "reconciled_receipts": 0,
        "expired_claims_purged": 0,
        "stale_streams_pruned": 0,
    }
    now = time.time()
    with bus.transaction() as conn:
        rows = conn.execute("""
            SELECT j.job_id, j.mission_id, j.phase FROM mission_jobs j
            JOIN missions m ON m.mission_id=j.mission_id
            WHERE j.status IN ('queued','running') AND j.request_message_id IS NULL
              AND NOT (j.status='queued' AND EXISTS (SELECT 1 FROM member_holds h
                       WHERE h.thread_id=m.thread_id AND h.agent_id=j.agent))
              AND ((m.status='proposing' AND j.phase='proposal')
                OR (m.status='reviewing' AND j.phase='review'))
        """).fetchall()
        for row in rows:
            conn.execute("INSERT OR IGNORE INTO job_dispatch VALUES (?, 'headless', 180)", (row["job_id"],))
            bus.update_job(row["job_id"], status="failed", error="后台进程已中断，请核对原客户端后重试")
            _advance_locked(bus, row["mission_id"], row["phase"])
            summary["failed_headless"] += 1

        # Reconcile orphaned headless delegation receipts left in 'running' after a crash,
        # and retire their unread task_request messages so interactive adapters do not double-pick them up.
        orphan_receipts = conn.execute(
            "SELECT request_id, message_id, target_harness FROM delegation_receipts WHERE status = 'running'"
        ).fetchall()
        for rec in orphan_receipts:
            conn.execute(
                "UPDATE delegation_receipts SET status = 'failed', updated_at = ? WHERE request_id = ?",
                (now, rec["request_id"]),
            )
            if rec["message_id"]:
                conn.execute(
                    """UPDATE messages SET delivery_status = 'read', read_at = COALESCE(read_at, ?)
                       WHERE message_id = ? AND recipient = ? AND delivery_status = 'unread'""",
                    (now, rec["message_id"], rec["target_harness"]),
                )
            summary["reconciled_receipts"] += 1

        summary["expired_claims_purged"] = conn.execute(
            "DELETE FROM delivery_claims WHERE expires_at <= ?", (now,)
        ).rowcount
        summary["stale_streams_pruned"] = conn.execute(
            "DELETE FROM live_streams WHERE updated_at < ?", (now - 120.0,)
        ).rowcount

        interactive = conn.execute("""
            SELECT j.job_id, j.mission_id, j.phase, j.agent, j.request_message_id, m.thread_id
            FROM mission_jobs j
            JOIN missions m ON m.mission_id=j.mission_id
            WHERE j.status='awaiting_reply' AND j.request_message_id IS NOT NULL
              AND m.status IN ('proposing','reviewing')
        """).fetchall()
        for row in interactive:
            req_id = row["request_message_id"]
            rep = bus.find_reply(req_id)
            if rep and rep["sender"] == row["agent"] and rep["thread_id"] == row["thread_id"]:
                bus.update_job(row["job_id"], status="completed", reply_message_id=rep["message_id"])
                _advance_locked(bus, row["mission_id"], row["phase"])
                summary["reconciled_replies"] += 1
            else:
                fail = bus.find_delivery_failure(req_id, row["agent"])
                if fail:
                    err = redact_diagnostic_text(fail.get("body") or "投递或执行失败，详见任务时间线", max_len=200)
                    bus.update_job(row["job_id"], status="failed", error=err)
                    _advance_locked(bus, row["mission_id"], row["phase"])
                    summary["reconciled_failures"] += 1
                else:
                    summary["ambiguous_left"] += 1
    return summary


def _stalled(bus, job):
    if job["status"] != "awaiting_reply" or not job["request_message_id"]:
        return False
    with bus._connect() as conn:
        return bool(conn.execute("""
            SELECT 1 FROM messages m WHERE m.message_id=? AND m.delivery_status='read'
            AND m.read_at <= ? AND NOT EXISTS (
                SELECT 1 FROM delivery_claims c WHERE c.message_id=m.message_id AND c.expires_at>?
            )""", (job["request_message_id"], time.time() - 900, time.time())).fetchone())


def _manual_queue_warning(bus: BridgeBus, mid: str, agent: str, confirmed: bool):
    if agent != "antigravity":
        return None
    readiness = evaluate_agent_readiness(bus, agent)
    if needs_queue_confirmation(readiness) and not confirmed:
        return {"ok": False, "mission_id": mid, "queue_confirmation": True,
                "readiness": {agent: readiness}, "error": readiness["reason"]}
    return None


def _check_auto_policy(bus: BridgeBus, mid: str, expected: Optional[Dict[str, Any]]) -> None:
    # Recheck under the phase-change transaction. An operator may have paused
    # or changed policy while the worker was evaluating clients.
    if expected is not None:
        live = bus.get_mission_policy(mid)
        if not live.get("auto_advance") or live != expected:
            raise ValueError("后台编排设置已变化，请按当前设置继续")


def retry_job(bus: BridgeBus, mission_id: str, job_id: str, *, confirm_ambiguous: bool = True,
              queue_if_sync_only: bool = False) -> Dict[str, Any]:
    with bus.transaction():
        mission = bus.get_mission(mission_id)
        job = next((j for j in bus.list_jobs(mission_id) if j["job_id"] == job_id), None)
        if mission and job and job["status"] in ("awaiting_reply", "failed") and job.get("request_message_id"):
            # A status notification can arrive before the successful final response.
            # Make the decision under the same transaction that would enqueue a retry.
            reply = bus.find_reply(job["request_message_id"])
            if reply and reply["sender"] == job["agent"] and reply["thread_id"] == mission["thread_id"]:
                raise ValueError("原任务已有回复，请刷新")
            with bus._connect() as conn:
                has_claim = conn.execute(
                    "SELECT 1 FROM delivery_claims WHERE message_id=? AND expires_at>?",
                    (job["request_message_id"], time.time()),
                ).fetchone()
            if has_claim:
                raise ValueError("该成员仍有活跃认领，禁止重复派发")
            streams = [
                ls for ls in bus.list_live_streams(mission["thread_id"])
                if ls.get("agent_id") == job["agent"]
                and ls.get("in_reply_to") in (None, job["request_message_id"])
            ]
            if streams:
                raise ValueError("该成员仍在流式处理中，请勿重复派发")
        if job and job["status"] in ("awaiting_reply", "failed"):
            warning = _manual_queue_warning(bus, mission_id, job["agent"], queue_if_sync_only)
            if warning:
                return warning
        if job and _stalled(bus, job):
            if not confirm_ambiguous:
                raise ValueError("该作业执行状态不明，请先核对原客户端后再确认重试")
            bus.update_job(job_id, status="failed", error="用户确认已中断")
            job["status"] = "failed"
        if not mission or not job or job["status"] != "failed":
            raise ValueError("该任务不可重试或已重新派发")
        phase, agent = job["phase"], job["agent"]
        if phase.startswith("stage:"):
            stage_id = phase.split("stage:", 1)[1]
            with bus.transaction() as conn:
                stg = conn.execute(
                    "SELECT status, stage_type FROM mission_stages WHERE stage_id = ? AND mission_id = ?",
                    (stage_id, mission_id),
                ).fetchone()
                if not stg or stg["status"] not in ("failed", "running"):
                    raise ValueError("当前流水线阶段不可重试或已完成")
                if stg["stage_type"] == "arbitration":
                    if mission["status"] in ("cancelled", "resolved"):
                        raise ValueError("任务已结束，无法重试仲裁")
                else:
                    if not bus.transition_mission(mission_id, ("proposal_failed", "proposing"), "proposing"):
                        raise ValueError("当前阶段已经结束")
                conn.execute(
                    "UPDATE mission_stages SET status = 'running', updated_at = ? WHERE stage_id = ?",
                    (time.time(), stage_id),
                )
            bus.update_job(job_id, status="retried")
            original = bus.get_message(job["request_message_id"]) if job["request_message_id"] else None
            if not original or original["recipient"] != agent or original["thread_id"] != mission["thread_id"]:
                raise ValueError("原始阶段派单不可用，请重新创建流水线阶段")
            timeout = job["timeout_sec"] or 180
            new_id = bus.create_job(mission_id, phase, agent, "interactive", timeout)
            req = bus.send_message(
                sender="user",
                recipient=agent,
                kind="task_request",
                subject=original["subject"],
                body=original["body"],
                evidence=original["evidence"],
                thread_id=mission["thread_id"],
                authorization_source=f"User Mission Console retry ({mission_id}:{phase})",
                allow_duplicate=True,
            )
            bus.update_job(new_id, status="awaiting_reply", request_message_id=req["message_id"])
            return {"ok": True, "job_id": new_id}
        if phase not in ("proposal", "review"):
            raise ValueError("流水线或仲裁阶段作业请通过阶段控制推进")
        active = {"proposal": "proposing", "review": "reviewing"}[phase]
        if not bus.transition_mission(mission_id, (phase + "_failed", active), active):
            raise ValueError("当前阶段已经结束")
        bus.update_job(job_id, status="retried")
        original = bus.get_message(job["request_message_id"]) if job["request_message_id"] else None
        mode = job["mode"]
        if not mode:  # Avoid guessing how to dispatch legacy background jobs.
            if original and "端内显化" in (original.get("subject") or ""):
                mode = "interactive"
            else:
                raise ValueError("旧任务缺少派发方式，请新建任务")
        timeout = job["timeout_sec"] or 180
        new_id = bus.create_job(mission_id, phase, agent, mode, timeout)
        if mode == "interactive":
            if (not original or original["sender"] != "user" or original["recipient"] != agent
                    or original["thread_id"] != mission["thread_id"] or original["kind"] != "task_request"):
                raise ValueError("原始派单不可用，请新建任务")
            req = bus.send_message(sender="user", recipient=agent, kind="task_request",
                subject=original["subject"], body=original["body"], evidence=original["evidence"], thread_id=mission["thread_id"],
                authorization_source=f"User Mission Console ({mission_id}:{phase})", allow_duplicate=True)
            bus.update_job(new_id, status="awaiting_reply", request_message_id=req["message_id"])
            return {"ok": True, "job_id": new_id}
        if agent not in ("codex", "dsh"):
            raise ValueError("该成员不支持后台运行")
        policy = bus.get_mission_policy(mission_id)
        prompt = (_proposal_prompt(mission, agent, workflow_mode=policy["workflow_mode"]) if phase == "proposal" else
                  _review_prompt(mission, agent, collect_phase_messages(bus, mission)["proposals"], anonymous=bool(policy.get("anonymous_review"))))
        args = (str(bus.db_path), mission_id, mission["thread_id"], new_id, phase, agent,
                prompt, mission["brief"].get("workdir") or None, timeout)
    threading.Thread(target=_run_headless_job, args=args, daemon=True).start()
    return {"ok": True, "job_id": new_id}


def mission_control(bus, mid, action, job_id=None, replacement=None, receipt=None, *, queue_if_sync_only=False):
    """User decisions are serialised with job collection. Never terminate another process."""
    with bus.transaction() as conn:
        m = bus.get_mission(mid)
        if not m or m["status"] in ("cancelled", "resolved"):
            raise ValueError("任务不存在或已经结束")
        detail = collect_phase_messages(bus, m)
        m = detail["mission"]
        jobs = detail["jobs"]
        tid = m["thread_id"]

        def retire(j, status):
            if j.get("request_message_id"):
                bus.ack_messages(j["agent"], [j["request_message_id"]])
            bus.update_job(j["job_id"], status=status)

        if action == "retry-handoff":
            info = detail.get("handoff") or {}
            if (m["status"] != "executing" or not info.get("failed") or
                    info.get("message_id") != job_id or detail.get("receipt_id")):
                raise ValueError("主责派单未失败或回执已更新，请刷新任务")
            if conn.execute("SELECT 1 FROM delivery_claims WHERE message_id=? AND expires_at>?",
                            (job_id, time.time())).fetchone():
                raise ValueError("主责仍在处理上一轮派单，请先核对原会话")
            warning = _manual_queue_warning(bus, mid, m["lead"], queue_if_sync_only)
            if warning:
                return warning
            original = bus.get_message(job_id)
            role = next(x for x in m["charter"]["members"] if x["agent"] == m["lead"])
            if m["charter"].get("isolation_mode") == "git_worktree" and (
                    role.get("dispatch_mode") == "isolated" or original["allowed_write_paths"]):
                raise ValueError("请在代码变更审阅页核对目录后重新派发隔离任务")
            roots = validate_write_paths(m["brief"].get("mounts"), original["allowed_write_paths"],
                                         grants=role["allowed_write_paths"])
            bus.send_message(sender="user", recipient=m["lead"], kind="handoff", thread_id=tid,
                             subject=original["subject"], body=original["body"], evidence=original["evidence"],
                             allowed_write_paths=roots, authorization_source="User confirmed lead retry",
                             allow_duplicate=True)
            note = "用户已核对失败记录，重新投递同一份章程"
        elif action == "resolve":
            if not receipt or detail["receipt_id"] != receipt or m["status"] != "executing":
                raise ValueError("尚无本次章程的主责回执，或回执已变化")
            from mesh_worktree import check_worktree_resolution, retire_worktree_dispatches
            check_worktree_resolution(bus, m)
            withdraw_pending(conn, tid)
            retire_worktree_dispatches(bus, mid)
            conn.execute("DELETE FROM member_holds WHERE thread_id=?", (tid,))
            bus.update_mission(mid, status="resolved")
            note = "用户已验收主责回执并结项"
        elif action == "cancel":
            from mesh_worktree import retire_worktree_dispatches
            retire_worktree_dispatches(bus, mid, allow_pending=True)
            for j in jobs:
                if j["status"] in ("awaiting_reply", "queued", "running"):
                    retire(j, "cancelled")
            conn.execute("""UPDATE messages SET delivery_status='read', read_at=?
                WHERE thread_id=? AND sender='user' AND kind='handoff'
                AND delivery_status='unread' AND recipient=?""", (time.time(),tid,m.get("lead")))
            withdraw_pending(conn, tid)
            conn.execute("DELETE FROM member_holds WHERE thread_id=?", (tid,))
            bus.update_mission(mid, status="cancelled")
            note = "用户已取消后续编排，已接单的宿主仍可能回传"
        elif action in ("skip","replace"):
            j = next((x for x in jobs if x["job_id"] == job_id), None)
            if not j or j["status"] not in ("awaiting_reply","failed"):
                raise ValueError("派单状态已变化，请刷新")
            phase, old = j["phase"], j["agent"]
            if phase not in ("proposal", "review"):
                raise ValueError("流水线或仲裁阶段作业不支持按阶段跳过或替换")
            active = {"proposal":"proposing","review":"reviewing"}[phase]
            if m["status"] not in (active,phase+"_failed") or old not in m["participants"]:
                raise ValueError("该阶段已结束")
            parts = list(m["participants"])
            if action == "replace":
                if replacement not in bus.registered_agent_ids() or replacement in parts:
                    raise ValueError("请选择未参与的已注册成员")
                warning = _manual_queue_warning(bus, mid, replacement, queue_if_sync_only)
                if warning:
                    return warning
                parts[parts.index(old)] = replacement
            else:
                parts.remove(old)
                if not parts:
                    raise ValueError("至少保留一名成员，请改用替换或取消")
            withdraw_pending(conn, tid, agent=old)
            conn.execute("DELETE FROM member_holds WHERE thread_id=? AND agent_id=?", (tid,old))
            retire(j, "skipped")
            conn.execute("UPDATE missions SET participants_json=?,status=?,updated_at=? WHERE mission_id=?",
                         (json.dumps(parts),active,time.time(),mid))
            m = bus.get_mission(mid)
            if m.get("lead") == old:
                bus.update_mission(mid,lead=None)
            note = f"用户从后续流程移除 {old}"
            if action == "replace":
                policy = bus.get_mission_policy(mid)
                prompt = (_proposal_prompt(m,replacement,workflow_mode=policy["workflow_mode"]) if phase=="proposal" else
                          _review_prompt(m,replacement,detail["proposals"],anonymous=bool(policy.get("anonymous_review"))))
                handoff_ctx = build_replacement_context(bus, mid)
                if handoff_ctx:
                    prompt = prompt + "\n\n" + handoff_ctx
                req = bus.send_message(sender="user",recipient=replacement,kind="task_request",
                    subject=f"[替补 · 端内显化] {m['title']}",body=prompt,
                    evidence=m["brief"].get("attachments",[]),thread_id=tid,
                    authorization_source="User Mission Console replacement",allow_duplicate=True)
                new = bus.create_job(mid,phase,replacement,"interactive",j["timeout_sec"] or 180)
                bus.update_job(new,status="awaiting_reply",request_message_id=req["message_id"])
                note += f"，已派给 {replacement}"
            _advance_locked(bus,mid,phase)
        else:
            raise ValueError("无效操作")
        bus.send_message(sender="user",recipient="broadcast",kind="status",thread_id=tid,
                         body=note,authorization_source="User Mission Console",allow_duplicate=True)
        return {"ok":True,"mission":bus.get_mission(mid),"stop_semantics":stop_semantics(action)}


def _current_handoff(messages, mission):
    if mission["status"] not in ("executing","resolved"):
        return None
    return next((x for x in reversed(messages) if x["kind"] == "handoff" and
                 x["sender"] == "user" and x["recipient"] == mission["lead"] and
                 x.get("created_at", 0) >= (mission.get("charter") or {}).get("approved_at", 0) and
                 x["subject"].startswith("[正式章程") and x["delivery_status"] != "withdrawn"), None)


def _receipt(messages, mission):
    handoff = _current_handoff(messages, mission)
    if handoff:
        return next((x["message_id"] for x in reversed(messages) if x.get("in_reply_to")==handoff["message_id"]
                     and x["sender"]==mission["lead"] and x["kind"]=="reply"),None)


def _collect_phase_messages(bus: BridgeBus, mission: Dict[str, Any]) -> Dict[str, Any]:
    """Extract structured proposals, reviews, charter, and execution messages for a mission.

    Read-first: only opens a SQLite write transaction when job states or mission phase
    actually need updating, and NEVER holds a write lock during disk preflight checks.
    """
    from bridge_config import get_config
    import mesh_readiness as _mr

    thread_data = bus.get_thread(mission["thread_id"], after_seq=0)
    jobs = bus.list_jobs(mission["mission_id"])
    receipts = bus.list_receipts(mission["thread_id"])

    # Read-first probe: check whether any job reply/failure or phase transition needs DB writes
    pending_updates: List[tuple] = []
    advanced_phases = set()
    for job in jobs:
        late = (job["status"] == "failed" and
                mission["status"] in ("proposing", "reviewing", job["phase"] + "_failed"))
        if (job["status"] == "awaiting_reply" or late) and job.get("request_message_id"):
            rep = bus.find_reply(job["request_message_id"])
            if rep and rep["sender"] == job["agent"] and rep["thread_id"] == mission["thread_id"]:
                pending_updates.append((job["job_id"], "completed", rep["message_id"], ""))
                advanced_phases.add(job["phase"])
            elif not late:
                failure = bus.find_delivery_failure(job["request_message_id"], job["agent"])
                if failure:
                    error = (failure.get("body") or "投递或执行失败，详见任务时间线")[:200]
                    pending_updates.append((job["job_id"], "failed", None, error))
                    advanced_phases.add(job["phase"])

    active = {"proposing": "proposal", "reviewing": "review"}.get(mission["status"])
    needs_advance = False
    if active:
        phase_jobs = [j for j in jobs if j["phase"] == active and j["status"] not in ("retried", "skipped", "cancelled")]
        if phase_jobs and all(j["status"] in ("completed", "failed") for j in phase_jobs):
            needs_advance = True
            advanced_phases.add(active)

    if pending_updates or needs_advance:
        with bus.transaction():
            for jid, jst, rmid, err in pending_updates:
                expected = ("awaiting_reply", "failed") if jst == "completed" else ("awaiting_reply",)
                bus.update_job(jid, expected_statuses=expected, status=jst, reply_message_id=rmid, error=err)
            for ph in advanced_phases:
                _maybe_advance_status(bus, mission["mission_id"], ph)
        current_mission = bus.get_mission(mission["mission_id"])
        jobs = bus.list_jobs(mission["mission_id"])
    else:
        current_mission = mission

    active_after = {"proposing": "proposal", "reviewing": "review"}.get(current_mission["status"])
    if active_after:
        for job in jobs:
            job["stalled"] = _stalled(bus, job)
            if job["status"] == "awaiting_reply" and job.get("request_message_id"):
                req = bus.get_message(job["request_message_id"])
                if req:
                    age = int(time.time()-req["created_at"])
                    job["slow"] = age >= (job["timeout_sec"] or 180)
                    job["delivery"] = req["delivery_status"]

    msg_by_id = {m["message_id"]: m for m in thread_data["messages"]}
    proposals: List[Dict[str, Any]] = []
    reviews: List[Dict[str, Any]] = []

    limit = mission["brief"].get("max_reply_chars")
    if type(limit) is not int or not 1 <= limit <= 50000:
        limit = None
    seen_prop_ids = set()
    seen_rev_ids = set()
    for job in jobs:
        rid = job.get("reply_message_id")
        if job["status"] == "retried" or not rid or rid not in msg_by_id:
            continue
        m = msg_by_id[rid]
        if limit and len(m["body"]) > limit:
            job["overflow"] = f"{len(m['body'])}/{limit}"
        if job["phase"] == "proposal" and rid not in seen_prop_ids:
            seen_prop_ids.add(rid)
            proposals.append(m)
        elif job["phase"] == "review" and rid not in seen_rev_ids:
            seen_rev_ids.add(rid)
            reviews.append(m)

    superseded = {j["request_message_id"] for j in jobs if j["status"] in ("retried","skipped","cancelled") and j["request_message_id"]}
    superseded_late_replies = []
    # Also include manually submitted proposal/review messages on the thread
    for m in thread_data["messages"]:
        if m.get("in_reply_to") in superseded:
            if m["kind"] in ("reply", "proposal", "review"):
                superseded_late_replies.append({
                    "message_id": m["message_id"],
                    "sender": m["sender"],
                    "in_reply_to": m["in_reply_to"],
                    "created_at": m["created_at"],
                })
            continue
        if m["kind"] == "proposal" and m["sender"] != "user" and m["message_id"] not in seen_prop_ids:
            seen_prop_ids.add(m["message_id"])
            proposals.append(m)
        elif m["kind"] == "review" and m["sender"] != "user" and m["message_id"] not in seen_rev_ids:
            seen_rev_ids.add(m["message_id"])
            reviews.append(m)

    streams_by_agent = {ls["agent_id"]: ls for ls in (thread_data.get("live_streams") or [])}
    readiness_cache: Dict[tuple, Dict[str, Any]] = {}
    if jobs:
        eff_cfg = get_config()
        preflight_once = _mr.plugin_preflight(eff_cfg)
        presence_once = bus.list_presence()
    else:
        eff_cfg, preflight_once, presence_once = None, None, None
    for job in jobs:
        req_m = msg_by_id.get(job["request_message_id"]) if job.get("request_message_id") else None
        rep_m = msg_by_id.get(job["reply_message_id"]) if job.get("reply_message_id") else None
        ls = streams_by_agent.get(job["agent"])
        if ls and job.get("request_message_id") and ls.get("in_reply_to") not in (None, job["request_message_id"]):
            ls = None
        job["timing"] = compute_job_timing(job, req_msg=req_m, reply_msg=rep_m, live_stream=ls)
        if job.get("error"):
            job["error_classification"] = classify_error(job["error"])
        jmode = (job.get("mode") or "interactive").lower().strip()
        rkey = (job["agent"], jmode)
        if rkey not in readiness_cache:
            readiness_cache[rkey] = evaluate_agent_readiness(
                bus,
                job["agent"],
                cfg=eff_cfg,
                plugin_checks=preflight_once,
                presence_map=presence_once,
                dispatch_mode=jmode,
            )
        job["layers"] = {
            k: v
            for k, v in build_three_layer_status(
                bus, job=job, message=req_m, mission=current_mission, readiness=readiness_cache[rkey]
            ).items()
            if k in ("message", "job", "artifact", "last_progress", "recommended_action", "readiness")
        }

    handoff = _current_handoff(thread_data["messages"], current_mission)
    info = None
    if handoff:
        failure = bus.find_delivery_failure(handoff["message_id"], current_mission["lead"])
        info = {"message_id": handoff["message_id"], "delivery": handoff["delivery_status"],
                "failed": bool(failure), "error": (failure["body"][:200] if failure else ""),
                "error_classification": classify_error(failure["body"]) if failure else None}
    return {
        "mission": current_mission,
        "policy": bus.get_mission_policy(current_mission["mission_id"]),
        "claims_summary": build_disagreement_summary(bus, current_mission["mission_id"]),
        "ledger_count": len(list_ledger_entries(bus, current_mission["mission_id"])),
        "handoff": info,
        "receipt_id": _receipt(thread_data["messages"], current_mission),
        "thread": thread_data["thread"],
        "messages": thread_data["messages"],
        "live_streams": thread_data.get("live_streams", []),
        "peer_sessions": thread_data["peer_sessions"],
        "jobs": jobs,
        "proposals": proposals,
        "reviews": reviews,
        "receipts": receipts,
        "superseded_late_replies": superseded_late_replies,
    }


def _run_headless_job(
    db_path: str,
    mission_id: str,
    thread_id: str,
    job_id: str,
    phase: str,
    agent: str,
    prompt: str,
    workdir: Optional[str],
    timeout_sec: int,
) -> None:
    bus = BridgeBus(db_path=db_path)
    def update_active(**fields):
        with bus.transaction():
            if bus.get_mission(mission_id)["status"] in ("cancelled","resolved"):
                return False
            bus.update_job(job_id, **fields)
            return True

    # The initial worker and a racing Resume may both arrive. Only the winner
    # of this transaction owns the queued job. In-flight jobs are never killed.
    with bus.transaction() as conn:
        if agent in bus.held_members(thread_id):
            return
        if bus.get_mission(mission_id)["status"] not in ("proposing","reviewing"):
            return
        if not conn.execute("UPDATE mission_jobs SET status='running',updated_at=? WHERE job_id=? AND status='queued'",
                            (time.time(), job_id)).rowcount:
            return
    try:
        from mesh_inputs import image_paths
        files = bus.get_mission(mission_id)["brief"].get("attachments", [])
        receipt = delegate_headless_task(
            bus,
            mesh_images=image_paths(files) if agent == "codex" else [],
            sender="user",
            target_harness=agent,
            question=prompt,
            authorization_source=f"User Mission Console ({mission_id}:{phase})",
            thread_id=thread_id,
            resume_session=(phase != "proposal"),
            workdir=workdir,
            permission_mode="read-only",
            execute=True,
            timeout_sec=timeout_sec,
            allow_duplicate=True,
        )
        ok = receipt.get("status") == "draft" and receipt.get("reply_message_id")
        update_active(
            status="completed" if ok else "failed",
            request_message_id=receipt.get("message_id"),
            reply_message_id=receipt.get("reply_message_id"),
            error=None if ok else (receipt.get("error_detail") or receipt.get("outcome") or receipt.get("diagnostic_excerpt") or "Failed"),
        )
    except Exception as exc:
        update_active(status="failed", error=str(exc))

    # Auto-advance mission status when all jobs in this phase settle
    _maybe_advance_status(bus, mission_id, phase)


def _maybe_advance_status(bus: BridgeBus, mission_id: str, phase: str) -> None:
    with bus.transaction():
        _advance_locked(bus, mission_id, phase)


def _advance_locked(bus: BridgeBus, mission_id: str, phase: str) -> None:
    jobs = [j for j in bus.list_jobs(mission_id) if j["phase"] == phase and j["status"] not in ("retried","skipped","cancelled")]
    if not jobs:
        return
    if all(j["status"] in ("completed", "failed") for j in jobs):
        m = bus.get_mission(mission_id)
        if not m:
            return
        any_failed = any(j["status"] == "failed" for j in jobs)
        if phase == "proposal" and (m["status"] == "proposing" or (m["status"] == "proposal_failed" and not any_failed)):
            bus.update_mission(mission_id, status="proposal_failed" if any_failed else "proposals_ready")
        elif phase == "review" and (m["status"] == "reviewing" or (m["status"] == "review_failed" and not any_failed)):
            bus.update_mission(mission_id, status="review_failed" if any_failed else "ready_to_approve")


def start_proposals(
    bus: BridgeBus,
    mission_id: str,
    timeout_sec: int = 180,
    dispatch_mode: str = "interactive",
    *, queue_if_sync_only: bool = False, actor: str = "user",
) -> Dict[str, Any]:
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")
    policy_check = bus.get_mission_policy(mission_id)
    if policy_check.get("workflow_mode") == "pipeline":
        from mesh_workflows_v2 import reconcile_and_advance_pipeline
        return reconcile_and_advance_pipeline(bus, mission_id, actor=actor, queue_if_sync_only=queue_if_sync_only)
    if policy_check.get("workflow_mode") == "master_slave":
        from mesh_workflows_v2 import reconcile_and_advance_master_slave
        return reconcile_and_advance_master_slave(bus, mission_id, actor=actor, queue_if_sync_only=queue_if_sync_only)
    mode = (dispatch_mode or "interactive").lower().strip()
    if mode not in ("interactive", "headless"):
        raise ValueError("dispatch_mode must be 'interactive' or 'headless'")

    readiness_map = evaluate_all_readiness(bus, mission["participants"], dispatch_mode=mode)
    warnings = [r for r in readiness_map.values() if not r.get("can_auto_accept")]
    blocked = [r for r in warnings if needs_queue_confirmation(r)]
    if blocked and not queue_if_sync_only:
        return {"ok": False, "mission_id": mission_id, "jobs": [], "queue_confirmation": True,
                "error": "；".join(r["reason"] for r in blocked),
                "readiness": readiness_map, "readiness_warnings": warnings}
    pending_workers = []
    with bus.transaction():
        if not bus.transition_mission(mission_id, ("draft",), "proposing"):
            raise ValueError("任务方案阶段已启动或已结束")
        # Post the official brief to the thread once
        bus.send_message(
            sender="user",
            recipient="broadcast",
            kind="proposal",
            subject=f"[任务书] {mission['title']}",
            body=_format_brief_text(mission),
            thread_id=mission["thread_id"],
            authorization_source=f"User created mission {mission_id}",
            allow_duplicate=True,
        )
        workdir = (mission["brief"].get("workdir") or "").strip() or None
        launched: List[Dict[str, Any]] = []
        dispatch_packets: List[Dict[str, Any]] = []
        from mesh_workflows_v2 import build_dispatch_packet

        policy = bus.get_mission_policy(mission_id)
        for agent in mission["participants"]:
            job_id = bus.create_job(mission_id, "proposal", agent,
                "headless" if mode == "headless" and agent in ("codex", "dsh") else "interactive", timeout_sec)
            prompt = _proposal_prompt(mission, agent, workflow_mode=policy["workflow_mode"])
            if mode == "headless" and agent in ("codex", "dsh"):
                t = threading.Thread(
                    target=_run_headless_job,
                    args=(str(bus.db_path), mission_id, mission["thread_id"], job_id, "proposal", agent, prompt, workdir, timeout_sec),
                    daemon=True,
                )
                pending_workers.append(t)
                launched.append({"job_id": job_id, "agent": agent, "mode": "headless_async"})
            else:
                auto_stream = _is_auto_stream_agent(agent)
                footer = (
                    "\n\n（请直接输出完整分析方案，流式桥接器正在将你的回复实时同步至总控制台。）"
                    if auto_stream
                    else "\n\n（请在本端窗口分析过程中按需调用 `bridge_stream_progress` 同步进展，完成后调用 `bridge_reply` 回复本消息 ID。）"
                )
                req = bus.send_message(
                    sender="user",
                    recipient=agent,
                    kind="task_request",
                    subject=f"[征集方案 · 端内显化] {mission['title']}",
                    body=prompt + footer,
                    evidence=mission["brief"].get("attachments", []),
                    thread_id=mission["thread_id"],
                    authorization_source=f"User Mission Console ({mission_id}:proposal)",
                    allow_duplicate=True,
                )
                bus.update_job(job_id, status="awaiting_reply", request_message_id=req["message_id"])
                launched.append({"job_id": job_id, "agent": agent, "mode": "interactive_window", "request_message_id": req["message_id"]})
            ps = bus.get_peer_session(mission["thread_id"], agent)
            dispatch_packets.append(build_dispatch_packet(
                mission_id=mission_id,
                thread_id=mission["thread_id"],
                stage="proposal",
                attempt_id=job_id,
                agent_id=agent,
                session_id=(ps or {}).get("native_session_id", ""),
                attachments=mission["brief"].get("attachments", []),
                readiness=readiness_map.get(agent),
            ))
    for worker in pending_workers:
        worker.start()

    return {
        "ok": True,
        "mission_id": mission_id,
        "phase": "proposal",
        "dispatch_mode": mode,
        "jobs": launched,
        "dispatch_packets": dispatch_packets,
        "readiness": readiness_map,
        "readiness_warnings": warnings,
    }


def start_peer_reviews(
    bus: BridgeBus,
    mission_id: str,
    timeout_sec: int = 180,
    dispatch_mode: str = "interactive",
    *, queue_if_sync_only: bool = False, expected_policy: Optional[Dict[str, Any]] = None, actor: str = "user",
) -> Dict[str, Any]:
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")
    policy_check = bus.get_mission_policy(mission_id)
    if policy_check.get("workflow_mode") == "pipeline":
        from mesh_workflows_v2 import reconcile_and_advance_pipeline
        return reconcile_and_advance_pipeline(bus, mission_id, actor=actor, queue_if_sync_only=queue_if_sync_only)
    if policy_check.get("workflow_mode") == "master_slave":
        from mesh_workflows_v2 import reconcile_and_advance_master_slave
        return reconcile_and_advance_master_slave(bus, mission_id, actor=actor, queue_if_sync_only=queue_if_sync_only)
    mode = (dispatch_mode or "interactive").lower().strip()
    if mode not in ("interactive", "headless"):
        raise ValueError("dispatch_mode must be 'interactive' or 'headless'")
    state = collect_phase_messages(bus, mission)
    proposals = state["proposals"]
    if not proposals:
        raise ValueError("尚未收到任何方案，无法启动互评阶段。")

    readiness_map = evaluate_all_readiness(bus, mission["participants"], dispatch_mode=mode)
    warnings = [r for r in readiness_map.values() if not r.get("can_auto_accept")]
    blocked = [r for r in warnings if needs_queue_confirmation(r)]
    if blocked and not queue_if_sync_only:
        return {"ok": False, "mission_id": mission_id, "jobs": [], "queue_confirmation": True,
                "error": "；".join(r["reason"] for r in blocked),
                "readiness": readiness_map, "readiness_warnings": warnings}
    pending_workers = []
    with bus.transaction():
        _check_auto_policy(bus, mission_id, expected_policy)
        if not bus.transition_mission(mission_id, ("proposals_ready",), "reviewing"):
            raise ValueError("任务当前无法启动互评，或互评已经启动")
        workdir = (mission["brief"].get("workdir") or "").strip() or None
        launched: List[Dict[str, Any]] = []

        if bus.get_mission(mission_id)["participants"] != mission["participants"]:
            raise ValueError("成员已变更，请刷新")
        policy = bus.get_mission_policy(mission_id)
        anon = bool(policy.get("anonymous_review"))
        dispatch_packets: List[Dict[str, Any]] = []
        from mesh_workflows_v2 import build_dispatch_packet
        for agent in mission["participants"]:
            job_id = bus.create_job(mission_id, "review", agent,
                "headless" if mode == "headless" and agent in ("codex", "dsh") else "interactive", timeout_sec)
            prompt = _review_prompt(mission, agent, proposals, anonymous=anon)
            if mode == "headless" and agent in ("codex", "dsh"):
                t = threading.Thread(
                    target=_run_headless_job,
                    args=(str(bus.db_path), mission_id, mission["thread_id"], job_id, "review", agent, prompt, workdir, timeout_sec),
                    daemon=True,
                )
                pending_workers.append(t)
                launched.append({"job_id": job_id, "agent": agent, "mode": "headless_async"})
            else:
                auto_stream = _is_auto_stream_agent(agent)
                footer = (
                    "\n\n（请直接输出完整点评，流式桥接器正在将你的回复实时同步至总控制台。）"
                    if auto_stream
                    else "\n\n（请在本端窗口点评过程中按需调用 `bridge_stream_progress` 同步进展，完成后调用 `bridge_reply` 回复本消息 ID。）"
                )
                req = bus.send_message(
                    sender="user",
                    recipient=agent,
                    kind="task_request",
                    subject=f"[互评方案 · 端内显化] {mission['title']}",
                    body=prompt + footer,
                    evidence=mission["brief"].get("attachments", []),
                    thread_id=mission["thread_id"],
                    authorization_source=f"User Mission Console ({mission_id}:review)",
                    allow_duplicate=True,
                )
                bus.update_job(job_id, status="awaiting_reply", request_message_id=req["message_id"])
                launched.append({"job_id": job_id, "agent": agent, "mode": "interactive_window", "request_message_id": req["message_id"]})
            ps = bus.get_peer_session(mission["thread_id"], agent)
            dispatch_packets.append(build_dispatch_packet(
                mission_id=mission_id,
                thread_id=mission["thread_id"],
                stage="review",
                attempt_id=job_id,
                agent_id=agent,
                session_id=(ps or {}).get("native_session_id", ""),
                attachments=mission["brief"].get("attachments", []),
                readiness=readiness_map.get(agent),
            ))
    for worker in pending_workers:
        worker.start()

    return {
        "ok": True,
        "mission_id": mission_id,
        "phase": "review",
        "dispatch_mode": mode,
        "jobs": launched,
        "dispatch_packets": dispatch_packets,
        "readiness": readiness_map,
        "readiness_warnings": warnings,
    }


def approve_charter(
    bus: BridgeBus,
    mission_id: str,
    *,
    lead: str,
    members: List[Dict[str, Any]],
    notes: str = "",
    queue_if_sync_only: bool = False,
    expected_policy: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")
    policy_check = bus.get_mission_policy(mission_id)
    if policy_check.get("workflow_mode") == "pipeline":
        from mesh_workflows_v2 import list_pipeline_stages
        pipe_stages = [s for s in list_pipeline_stages(bus, mission_id) if s["stage_type"] != "arbitration"]
        if not pipe_stages or any(s["status"] != "completed" for s in pipe_stages):
            raise ValueError("流水线阶段尚未全部完成，无法签发章程")
    lead = lead.lower().strip()
    known = set(bus.registered_agent_ids())
    known.intersection_update(mission['participants'])
    if lead not in known:
        raise ValueError(f"Invalid lead '{lead}'. Must be a registered agent: {sorted(known)}.")
    if not members:
        raise ValueError("At least one team member is required in the charter.")

    normalized_members = []
    for m in members:
        ag = str(m.get("agent", "")).lower().strip()
        if any(existing["agent"] == ag for existing in normalized_members):
            raise ValueError("章程成员不可重复")
        if ag not in known:
            raise ValueError(f"Invalid member agent '{ag}'. Must be one of {sorted(known)}.")
        raw_paths = m.get("allowed_write_paths") or []
        if isinstance(raw_paths, str):
            raw_paths = [x.strip() for x in raw_paths.splitlines() if x.strip()]
        raw_paths = validate_write_paths(mission["brief"].get("mounts"), raw_paths)
        normalized_members.append(
            {
                "agent": ag,
                "role": str(m.get("role", "")).strip() or ("主导编排与验收" if ag == lead else "协作子智能体"),
                "allowed_write_paths": raw_paths,
                "permission_mode": "workspace-write" if raw_paths else "read-only",
            }
        )

    if not any(m["agent"] == lead for m in normalized_members):
        normalized_members.insert(
            0, {"agent": lead, "role": "主导编排与验收", "allowed_write_paths": [], "permission_mode": "read-only"}
        )

    writers = [m for m in normalized_members if m["allowed_write_paths"]]
    isolation = "read_only"
    fallback_writer = ""
    if writers:
        from mesh_worktree import inspect_mission_git_isolation
        info = inspect_mission_git_isolation(bus, mission_id, include_dirty_files=False)
        isolation = info["isolation_mode"]
        if isolation == "git_worktree":
            root = Path(info["repo_root"]).resolve()
            mounts = mission["brief"].get("mounts") or []
            if not mounts:
                raise ValueError("请先挂载可写的 Git 目录，再签发隔离开发章程")
            for mem in writers:
                if any(not Path(p).resolve().is_relative_to(root) for p in mem["allowed_write_paths"]):
                    raise ValueError("同一隔离任务的可写目录必须位于同一个 Git 仓库内")
                mem["dispatch_mode"] = ("isolated" if mem["agent"] in ("codex", "dsh") else "manual")
        else:
            # Never grant an extra writer merely because more than one was requested.
            writer = next((m for m in writers if m["agent"] == lead), writers[0])
            fallback_writer = writer["agent"]
            for mem in writers:
                if mem is not writer:
                    mem.update(permission_mode="read-only", allowed_write_paths=[])

    ro_baseline = {}
    for mount in (mission["brief"].get("mounts") or []):
        if mount.get("mode") == "RO" and mount.get("path"):
            ro_p = str(Path(mount["path"]).resolve())
            ro_baseline[ro_p] = snapshot_directory(ro_p)
    charter = {
        "mission_id": mission_id,
        "thread_id": mission["thread_id"],
        "title": mission["title"],
        "lead": lead,
        "members": normalized_members,
        "notes": notes.strip(),
        "approved_at": time.time(),
        "brief": mission["brief"],
        "ro_baseline": ro_baseline,
        "isolation_mode": isolation,
        "fallback_writer": fallback_writer,
    }

    isolated = isolation == "git_worktree"
    scope_instruction = (
        "本指令只读。主项目禁止写入，章程中的 allowed_write_paths 仅标明审阅范围。"
        "只有用户另行派发到独立工作树后，才可按该次派单给出的工作树目录写入。"
        if isolated else "严格遵守章程中每个成员的 `allowed_write_paths` 边界。"
    )
    kickoff_prompt = (
        f"请读取任务章程 `{mission_id}`（线程 `{mission['thread_id']}`，调用 `bridge_get_mission`）。"
        f"你已被指定为本次任务的主导智能体（Lead={lead}）。\n"
        f"1) 优先使用 `bridge_consult_peer` / `bridge_send_message` 与其他已在线的端内智能体窗口交互，保证交流在各端窗口显化；\n"
        f"2) {scope_instruction}\n"
        f"3) 每当我在你的窗口内给出指导或纠偏时，请先调用 `bridge_log_guidance` 将我的指导与你的调整同步回总控制台。"
    )
    charter["kickoff_prompt"] = kickoff_prompt

    # Deliver the official charter to the designated lead.
    charter_lines = [
        f"【已批准任务章程】{mission['title']} ({mission_id})",
        f"- 主导智能体 (Lead): {lead}",
        "- 成员分工与写入边界:",
    ]
    # A new native session (or a replacement lead) may not have seen a proposal.
    # Repeat the goal, constraints and evidence. Candidate paths are never grants.
    charter_lines.insert(2, _format_brief_text(mission,show_roles=False))
    for m in normalized_members:
        w = ", ".join(m["allowed_write_paths"]) if m["allowed_write_paths"] else "只读 (read-only)"
        scope_label = "主目录仅供只读参考，工作树审阅范围" if isolated else "写入权限"
        charter_lines.append(f"  * {m['agent']}: {m['role']} | {scope_label}: {w}")
    if notes.strip():
        charter_lines.append(f"- 指挥官补充说明: {notes.strip()}")
    lead_member = next(m for m in normalized_members if m["agent"] == lead)
    write_roots = (lead_member["allowed_write_paths"]
                   if lead == "codex" and mission["brief"].get("mounts") else [])
    charter_lines.append(f"\n请主责 {lead} 按任务书和章程执行，回复可核对的验收结果。"
                         "遵守宿主实际权限。候选目录需另行授权，禁止扩大读写范围。"
                         "仅在用户允许且确有需要时向已签发的成员分派子任务。")

    hold_lead = isolated and lead_member.get("dispatch_mode") == "isolated"
    if isolated:
        charter_lines.append(scope_instruction)
    elif fallback_writer:
        charter_lines.append(f"无隔离工作树，本次仅授权 {fallback_writer} 写入，其余成员只读。")
    with bus.transaction() as conn:
        _check_auto_policy(bus, mission_id, expected_policy)
        current = bus.get_mission(mission_id)
        if expected_policy is not None and current["status"] not in ("proposals_ready", "ready_to_approve"):
            raise ValueError("任务阶段已变化，已停止自动签发")
        if current["participants"] != mission["participants"]:
            raise ValueError("成员已变更，请刷新")
        if current["status"] not in ("draft", "proposals_ready", "ready_to_approve", "executing"):
            raise ValueError("任务当前无法批准章程")
        if current["status"] == "executing":
            prior = current.get("charter") or {}
            if all(prior.get(key) == charter.get(key) for key in ("lead", "members", "notes", "isolation_mode")):
                return {"ok": True, "mission": current, "kickoff_prompt": prior.get("kickoff_prompt", "")}
        warning = _manual_queue_warning(bus, mission_id, lead, queue_if_sync_only)
        if warning:
            return warning
        if current["status"] == "executing":
            from mesh_worktree import retire_worktree_dispatches
            retire_worktree_dispatches(bus, mission_id)
            conn.execute("""UPDATE messages SET delivery_status='withdrawn'
                         WHERE thread_id=? AND sender='user' AND kind='handoff'
                         AND delivery_status='unread' AND subject LIKE '[正式章程%'
                         AND NOT EXISTS (SELECT 1 FROM delivery_claims c
                                    WHERE c.message_id=messages.message_id AND c.expires_at>?)""",
                         (mission["thread_id"], time.time()))
        for removed in set(recipients(current)) - {member["agent"] for member in normalized_members}:
            withdraw_pending(conn, mission["thread_id"], agent=removed)
            conn.execute("DELETE FROM member_holds WHERE thread_id=? AND agent_id=?", (mission["thread_id"],removed))
        bus.update_mission(mission_id, lead=lead, charter=charter, status="executing")
        # A writable lead must never receive main-checkout permissions while
        # the human is still preparing member worktrees.
        if hold_lead:
            return {"ok": True, "mission": bus.get_mission(mission_id), "charter_message": None,
                    "kickoff_prompt": kickoff_prompt, "awaiting_worktree_dispatch": True}
        charter_msg = bus.send_message(
            sender="user",
            recipient=lead,
            kind="handoff",
            subject=f"[正式章程 -> Lead:{lead}] {mission['title']}",
            body="\n".join(charter_lines),
            evidence=mission["brief"].get("attachments", []),
            allowed_write_paths=write_roots,
            thread_id=mission["thread_id"],
            authorization_source=f"User approved charter for {mission_id}",
            allow_duplicate=True,
        )
    from mesh_workflows_v2 import build_dispatch_packet
    ps = bus.get_peer_session(mission["thread_id"], lead)
    charter_packet = build_dispatch_packet(
        mission_id=mission_id,
        thread_id=mission["thread_id"],
        stage="charter_handoff",
        attempt_id=charter_msg["message_id"],
        agent_id=lead,
        session_id=(ps or {}).get("native_session_id", ""),
        attachments=mission["brief"].get("attachments", []),
        write_scope=write_roots,
        readiness=evaluate_agent_readiness(bus, lead, requires_write=bool(write_roots)),
    )
    return {
        "ok": True,
        "mission": bus.get_mission(mission_id),
        "charter_message": charter_msg,
        "dispatch_packet": charter_packet,
        "kickoff_prompt": kickoff_prompt,
    }
