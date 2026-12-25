"""v2.0 Orchestration Workflows: Pipeline stages, Master-Slave subtasks, Dispute Arbitration, and Unified Dispatch Packet."""
from __future__ import annotations

import json
import time
import uuid
from typing import Any, Dict, List, Optional

from bridge_bus import BridgeBus, check_compliance_and_secrets
from mesh_evidence import add_ledger_entry, list_claims, list_ledger_entries, require_mission_actor
from mesh_readiness import evaluate_agent_readiness, evaluate_all_readiness, needs_queue_confirmation
from mesh_recovery import classify_error

VALID_STAGE_TYPES = ("proposal", "review", "verify", "synthesis", "arbitration", "custom")
VALID_SUBTASK_STATUSES = ("pending", "dispatched", "completed", "failed", "cancelled")


def build_dispatch_packet(
    *,
    mission_id: str,
    thread_id: str,
    stage: str,
    attempt_id: str,
    agent_id: str,
    session_id: str = "",
    expected_model: str = "",
    attachments: Optional[List[Dict[str, Any]]] = None,
    write_scope: Optional[List[str]] = None,
    readiness: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Canonical dispatch descriptor shared across Console UI, MCP tools, and workflow stages."""
    return {
        "protocol_version": "2.0",
        "mission_id": mission_id,
        "thread_id": thread_id,
        "stage": stage,
        "attempt_id": attempt_id,
        "agent_id": agent_id,
        "session_id": session_id,
        "expected_model": expected_model,
        "attachments": list(attachments or []),
        "write_scope": list(write_scope or []),
        "read_only": not bool(write_scope),
        "readiness_state": (readiness or {}).get("state", "unknown"),
        "can_auto_accept": bool((readiness or {}).get("can_auto_accept")),
        "created_at": time.time(),
    }


def resolve_preset_policy(
    *,
    preset: str = "",
    workflow_mode: Optional[str] = None,
    include_review: Optional[bool] = None,
    anonymous_review: Optional[bool] = None,
    max_reply_chars: Optional[int] = None,
) -> Dict[str, Any]:
    """Single server-side resolver for presets and workflow modes (shared by GUI & MCP)."""
    from mesh_orchestrator import MISSION_PRESETS

    pr = str(preset or "").strip().lower()
    wf = "full_team"
    inc = True
    anon = False
    limit = None

    if pr:
        if pr not in MISSION_PRESETS:
            raise ValueError(f"未知的任务预设模板: {pr}")
        pdef = MISSION_PRESETS[pr]
        wf = pdef["workflow_mode"]
        inc = bool(pdef["include_review"])
        anon = bool(pdef["anonymous_review"])
        if pdef.get("recommended_max_chars"):
            limit = int(pdef["recommended_max_chars"])

    if workflow_mode is not None and str(workflow_mode).strip():
        wf = str(workflow_mode).strip().lower()
        if wf not in ("single", "quick_review", "full_team", "pipeline", "master_slave", "dispute_arbitration"):
            raise ValueError(f"未知的工作流模式: {wf}")
        if include_review is None:
            inc = wf in ("full_team", "dispute_arbitration")
    if include_review is not None:
        if not isinstance(include_review, bool):
            raise ValueError("任务策略开关必须是布尔值")
        inc = include_review
        if inc and wf in ("single", "quick_review"):
            wf = "full_team"
    if anonymous_review is not None:
        if not isinstance(anonymous_review, bool):
            raise ValueError("任务策略开关必须是布尔值")
        anon = anonymous_review and inc
    if max_reply_chars is not None:
        if type(max_reply_chars) is not int or not 1 <= max_reply_chars <= 50000:
            raise ValueError("回复字数上限须为 1 至 50000 的整数")
        limit = max_reply_chars

    return {
        "preset": pr,
        "workflow_mode": wf,
        "include_review": inc,
        "anonymous_review": anon,
        "max_reply_chars": limit,
    }


def structured_error(exc: BaseException | str, *, tool: str = "", status_code: int = 400) -> Dict[str, Any]:
    """Uniform structured error payload backed by `mesh_recovery.classify_error`."""
    msg = str(exc)
    cls = classify_error(msg)
    out: Dict[str, Any] = {
        "ok": False,
        "error": msg,
        "error_code": cls["code"],
        "error_label": cls["label"],
        "retryable": bool(cls["retryable"]),
        "recommended_action": cls["recommended_action"],
        "status_code": status_code,
    }
    if tool:
        out["tool"] = tool
    return out


# ------------------------------------------------------------------ Pipeline Stages
def create_pipeline_stages(
    bus: BridgeBus,
    mission_id: str,
    stages: List[Dict[str, Any]],
    *,
    actor: str = "user",
) -> List[Dict[str, Any]]:
    """Define ordered pipeline stages for a mission (strictly read-only)."""
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")
    require_mission_actor(mission, actor, "manage_workflow")
    if mission["status"] in ("resolved", "cancelled"):
        raise ValueError("任务已结束，无法修改流水线阶段")
    if bus.get_mission_policy(mission_id).get("workflow_mode") != "pipeline":
        raise ValueError("仅流水线模式（pipeline）任务支持配置自定义阶段")
    if not isinstance(stages, list) or not stages or len(stages) > 12:
        raise ValueError("流水线阶段必须为 1 至 12 个阶段对象的列表")

    valid_members = set(mission["participants"])
    normalized: List[Dict[str, Any]] = []
    for idx, item in enumerate(stages, start=1):
        if not isinstance(item, dict):
            raise ValueError("每个阶段必须是 JSON 对象")
        name = str(item.get("name") or f"阶段 {idx}").strip()[:120]
        stype = str(item.get("stage_type") or "custom").strip().lower()
        if stype not in VALID_STAGE_TYPES:
            raise ValueError(f"无效的阶段类型 '{stype}'，可选: {VALID_STAGE_TYPES}")
        parts = item.get("participants") or mission["participants"]
        if not isinstance(parts, list) or not parts:
            raise ValueError(f"阶段 '{name}' 必须至少包含一名参与成员")
        clean_parts = [str(p).strip().lower() for p in parts]
        if len(clean_parts) != len(set(clean_parts)) or not set(clean_parts) <= valid_members:
            raise ValueError(f"阶段 '{name}' 的成员必须是本任务参与成员的不重复子集")
        prompt_tpl = str(item.get("prompt_template") or "").strip()[:8000]
        check_compliance_and_secrets(payload_text=name + "\n" + prompt_tpl)
        normalized.append({
            "stage_id": f"stg_{uuid.uuid4().hex[:10]}",
            "stage_order": idx,
            "name": name,
            "stage_type": stype,
            "participants": clean_parts,
            "prompt_template": prompt_tpl,
        })

    reconcile_running_stages(bus, mission_id)
    now = time.time()
    with bus.transaction() as conn:
        existing_running = conn.execute(
            "SELECT 1 FROM mission_stages WHERE mission_id = ? AND status = 'running'",
            (mission_id,),
        ).fetchone()
        if existing_running:
            raise ValueError("当前存在运行中的流水线阶段，请等待该阶段完成后再重置")
        conn.execute("DELETE FROM mission_stages WHERE mission_id = ? AND status IN ('pending', 'failed')", (mission_id,))
        max_order = conn.execute(
            "SELECT COALESCE(MAX(stage_order), 0) FROM mission_stages WHERE mission_id = ?",
            (mission_id,),
        ).fetchone()[0]
        for stg in normalized:
            conn.execute(
                """
                INSERT INTO mission_stages (
                    stage_id, mission_id, stage_order, name, stage_type,
                    participants_json, prompt_template, status, output_summary, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', '', ?, ?)
                """,
                (
                    stg["stage_id"], mission_id, max_order + stg["stage_order"], stg["name"],
                    stg["stage_type"], json.dumps(stg["participants"]), stg["prompt_template"], now, now,
                ),
            )
    return list_pipeline_stages(bus, mission_id)


def _read_pipeline_stages_raw(bus: BridgeBus, mission_id: str) -> List[Dict[str, Any]]:
    with bus._connect() as conn:
        rows = conn.execute(
            "SELECT * FROM mission_stages WHERE mission_id = ? ORDER BY stage_order ASC",
            (mission_id,),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["participants"] = json.loads(d.pop("participants_json") or "[]")
        out.append(d)
    return out


def reconcile_running_stages(bus: BridgeBus, mission_id: str) -> List[Dict[str, Any]]:
    """Read-first reconciliation for all running mission_stages (pipeline & arbitration).

    Only acquires a write transaction when a running stage actually has settled replies
    or delivery failures to persist.
    """
    stages = _read_pipeline_stages_raw(bus, mission_id)
    running_stages = [s for s in stages if s["status"] == "running"]
    if not running_stages:
        return stages

    all_jobs = bus.list_jobs(mission_id)
    job_updates: List[tuple] = []
    stage_updates: List[tuple] = []
    now = time.time()

    for stg in running_stages:
        phase_key = f"stage:{stg['stage_id']}"
        jobs = [j for j in all_jobs if j["phase"] == phase_key and j["status"] not in ("retried", "skipped", "cancelled")]
        summaries: List[str] = []
        any_failed = False
        pending_count = 0
        for job in jobs:
            cur_st = job["status"]
            rep_id = job.get("reply_message_id")
            req_id = job.get("request_message_id")
            if cur_st == "awaiting_reply" and req_id:
                rep = bus.find_reply(req_id)
                if rep and rep["sender"] == job["agent"]:
                    cur_st = "completed"
                    rep_id = rep["message_id"]
                    job_updates.append((job["job_id"], "completed", rep_id, ""))
                else:
                    fail = bus.find_delivery_failure(req_id, job["agent"])
                    if fail:
                        cur_st = "failed"
                        job_updates.append((job["job_id"], "failed", None, (fail.get("body") or "失败")[:200]))
            if cur_st == "completed":
                rep = bus.get_message(rep_id) if rep_id else None
                if rep:
                    summaries.append(f"[{job['agent']} · {rep['message_id']}] {rep['body'][:600]}")
            elif cur_st == "failed":
                any_failed = True
            else:
                pending_count += 1
        if pending_count == 0 and jobs:
            final_st = "failed" if any_failed else "completed"
            stage_updates.append((final_st, "\n".join(summaries)[:4000], now, stg["stage_id"]))

    if job_updates or stage_updates:
        with bus.transaction() as conn:
            for jid, jst, rmid, err in job_updates:
                bus.update_job(jid, expected_statuses=("awaiting_reply",), status=jst, reply_message_id=rmid, error=err)
            # Re-evaluate stage completion inside the transaction after guarded job updates
            fresh_jobs = bus.list_jobs(mission_id)
            for stg in running_stages:
                phase_key = f"stage:{stg['stage_id']}"
                sjobs = [j for j in fresh_jobs if j["phase"] == phase_key and j["status"] not in ("retried", "skipped", "cancelled")]
                if not sjobs or any(j["status"] not in ("completed", "failed") for j in sjobs):
                    continue
                s_any_failed = any(j["status"] == "failed" for j in sjobs)
                s_summaries: List[str] = []
                for j in sjobs:
                    if j["status"] == "completed" and j.get("reply_message_id"):
                        rep = bus.get_message(j["reply_message_id"])
                        if rep:
                            s_summaries.append(f"[{j['agent']} · {rep['message_id']}] {rep['body'][:600]}")
                conn.execute(
                    "UPDATE mission_stages SET status = ?, output_summary = ?, updated_at = ? WHERE stage_id = ? AND status = 'running'",
                    ("failed" if s_any_failed else "completed", "\n".join(s_summaries)[:4000], now, stg["stage_id"]),
                )
        return _read_pipeline_stages_raw(bus, mission_id)
    return stages


def list_pipeline_stages(bus: BridgeBus, mission_id: str) -> List[Dict[str, Any]]:
    if not bus.get_mission(mission_id):
        raise ValueError(f"Mission '{mission_id}' not found.")
    return reconcile_running_stages(bus, mission_id)


def reconcile_and_advance_pipeline(
    bus: BridgeBus,
    mission_id: str,
    *,
    actor: str = "user",
    queue_if_sync_only: bool = False,
) -> Dict[str, Any]:
    """Reconcile any active pipeline stage replies and start the next pending stage (read-only)."""
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")
    who = (actor or "user").strip().lower()
    require_mission_actor(mission, who, "manage_workflow")
    if mission["status"] in ("resolved", "cancelled"):
        return {"ok": True, "mission_id": mission_id, "action": "mission_ended", "stages": list_pipeline_stages(bus, mission_id)}

    stages = reconcile_running_stages(bus, mission_id)
    policy = bus.get_mission_policy(mission_id)
    non_arb = [s for s in stages if s["stage_type"] != "arbitration"]
    if policy.get("workflow_mode") != "pipeline" and not non_arb:
        raise ValueError("当前任务非流水线模式（pipeline）且未配置自定义阶段，无法推进流水线")
    if not non_arb:
        pref_lead = policy.get("preferred_lead") or mission.get("lead") or ""
        synth_lead = pref_lead if pref_lead in mission["participants"] else mission["participants"][0]
        stages = create_pipeline_stages(
            bus,
            mission_id,
            [
                {"name": "独立分析", "stage_type": "proposal", "participants": mission["participants"]},
                {"name": "交叉核验", "stage_type": "verify", "participants": mission["participants"]},
                {"name": "主责汇总", "stage_type": "synthesis", "participants": [synth_lead]},
            ],
            actor=who,
        )

    now = time.time()
    # 1. Halt if any pipeline stage is still running or has failed (even if settled earlier via GET /stages)
    still_running = next((s for s in stages if s["status"] == "running" and s["stage_type"] != "arbitration"), None)
    if still_running:
        return {"ok": True, "mission_id": mission_id, "action": "waiting_stage", "stage": still_running, "stages": stages}
    failed_stage = next((s for s in stages if s["status"] == "failed" and s["stage_type"] != "arbitration"), None)
    if failed_stage:
        bus.transition_mission(mission_id, ("proposing",), "proposal_failed")
        return {"ok": False, "mission_id": mission_id, "action": "stage_failed", "stage": failed_stage, "stages": stages}

    # 2. Dispatch next pending pipeline stage
    next_stage = next((s for s in stages if s["status"] == "pending" and s["stage_type"] != "arbitration"), None)
    if not next_stage:
        with bus.transaction():
            cur_m = bus.get_mission(mission_id)
            if cur_m and cur_m["status"] in ("draft", "proposing"):
                bus.update_mission(mission_id, status="ready_to_approve")
        return {"ok": True, "mission_id": mission_id, "action": "pipeline_completed", "stages": stages}

    if who != "user" and who in next_stage["participants"]:
        raise ValueError("智能体不可通过流水线向自身派发阶段任务")

    readiness_map = evaluate_all_readiness(bus, next_stage["participants"], dispatch_mode="interactive")
    blocked = [r for r in readiness_map.values() if not r.get("can_auto_accept") and needs_queue_confirmation(r)]
    if blocked and not queue_if_sync_only:
        return {
            "ok": False,
            "mission_id": mission_id,
            "queue_confirmation": True,
            "error": "；".join(r["reason"] for r in blocked),
            "readiness": readiness_map,
        }

    prev_outputs = [
        f"### 前序阶段 {s['stage_order']}：{s['name']} ({s['stage_type']})\n{s['output_summary']}"
        for s in stages
        if s["status"] == "completed" and s.get("output_summary")
    ]
    prev_block = ("\n\n--- 前序阶段汇总（仅供参考与核验）---\n" + "\n\n".join(prev_outputs)) if prev_outputs else ""
    phase_key = f"stage:{next_stage['stage_id']}"
    packets: List[Dict[str, Any]] = []

    from bridge_missions import _format_brief_text

    with bus.transaction() as conn:
        if conn.execute(
            "SELECT 1 FROM mission_stages WHERE mission_id = ? AND status = 'running' AND stage_type != 'arbitration'",
            (mission_id,),
        ).fetchone():
            return {"ok": True, "mission_id": mission_id, "action": "waiting_stage", "stages": list_pipeline_stages(bus, mission_id)}
        cur = conn.execute(
            "UPDATE mission_stages SET status = 'running', updated_at = ? WHERE stage_id = ? AND status = 'pending'",
            (now, next_stage["stage_id"]),
        )
        if cur.rowcount != 1:
            return {"ok": True, "mission_id": mission_id, "action": "waiting_stage", "stages": list_pipeline_stages(bus, mission_id)}
        cur_m = bus.get_mission(mission_id)
        if cur_m and cur_m["status"] == "draft":
            bus.update_mission(mission_id, status="proposing")
            bus.send_message(
                sender="user",
                recipient="broadcast",
                kind="proposal",
                subject=f"[任务书] {mission['title']}",
                body=_format_brief_text(mission),
                thread_id=mission["thread_id"],
                authorization_source=f"Pipeline brief {mission_id}",
                allow_duplicate=True,
            )
        brief_text = _format_brief_text(mission)
        for agent in next_stage["participants"]:
            job_id = bus.create_job(mission_id, phase_key, agent, "interactive", 180)
            body = (
                f"你是参与流水线阶段【{next_stage['stage_order']}. {next_stage['name']} ({next_stage['stage_type']})】的成员 `{agent}`。\n"
                "请严格保持只读，不要修改任何文件。\n"
                + (f"\n阶段要求：\n{next_stage['prompt_template']}\n" if next_stage.get("prompt_template") else "")
                + f"\n--- 任务书 ---\n{brief_text}"
                + prev_block
            )
            req = bus.send_message(
                sender=who,
                recipient=agent,
                kind="task_request",
                subject=f"[流水线阶段 {next_stage['stage_order']} · {next_stage['name']}] {mission['title']}",
                body=body,
                evidence=(mission.get("brief") or {}).get("attachments", []),
                thread_id=mission["thread_id"],
                authorization_source=f"Pipeline Stage {next_stage['stage_id']} by {who}",
                allow_duplicate=True,
            )
            bus.update_job(job_id, status="awaiting_reply", request_message_id=req["message_id"])
            ps = bus.get_peer_session(mission["thread_id"], agent)
            packets.append(build_dispatch_packet(
                mission_id=mission_id,
                thread_id=mission["thread_id"],
                stage=phase_key,
                attempt_id=job_id,
                agent_id=agent,
                session_id=(ps or {}).get("native_session_id", ""),
                attachments=(mission.get("brief") or {}).get("attachments", []),
                readiness=readiness_map.get(agent),
            ))

    return {
        "ok": True,
        "mission_id": mission_id,
        "action": "started_stage",
        "stage": next((s for s in list_pipeline_stages(bus, mission_id) if s["stage_id"] == next_stage["stage_id"]), next_stage),
        "dispatch_packets": packets,
        "stages": list_pipeline_stages(bus, mission_id),
    }


# ------------------------------------------------------------------ Master-Slave Subtasks
def create_subtask(
    bus: BridgeBus,
    mission_id: str,
    *,
    title: str,
    assignee: str,
    description: str = "",
    parent_subtask_id: Optional[str] = None,
    created_by: str = "user",
    dispatch: bool = False,
    queue_if_sync_only: bool = False,
) -> Dict[str, Any]:
    """Create (and optionally dispatch read-only) a tracked subtask under a mission."""
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")
    actor = (created_by or "user").strip().lower()
    require_mission_actor(mission, actor, "manage_workflow")
    if mission["status"] in ("resolved", "cancelled"):
        raise ValueError("任务已结束，无法创建子任务")

    clean_title = (title or "").strip()[:160]
    clean_desc = (description or "").strip()[:8000]
    target = (assignee or "").strip().lower()
    if not clean_title:
        raise ValueError("子任务标题不能为空")
    if target not in set(mission["participants"]):
        raise ValueError(f"子任务执行方 '{target}' 必须是本任务参与成员")
    if dispatch and actor != "user" and actor == target:
        raise ValueError("智能体不可向自身派发子任务")
    check_compliance_and_secrets(payload_text=clean_title + "\n" + clean_desc)

    if dispatch:
        readiness = evaluate_agent_readiness(bus, target, dispatch_mode="interactive")
        if needs_queue_confirmation(readiness) and not queue_if_sync_only:
            return {
                "ok": False,
                "mission_id": mission_id,
                "queue_confirmation": True,
                "error": readiness["reason"],
                "readiness": {target: readiness},
            }

    sub_id = f"sub_{uuid.uuid4().hex[:10]}"
    now = time.time()
    req_msg_id = None
    status = "pending"
    dispatch_packet: Optional[Dict[str, Any]] = None
    readiness_obj = evaluate_agent_readiness(bus, target, dispatch_mode="interactive") if dispatch else None

    with bus.transaction() as conn:
        if parent_subtask_id:
            parent_row = conn.execute(
                "SELECT 1 FROM subtasks WHERE subtask_id = ? AND mission_id = ?",
                (parent_subtask_id, mission_id),
            ).fetchone()
            if not parent_row:
                raise ValueError("指定的父子任务不存在或不属于本任务")
        if dispatch:
            body = (
                f"【主从子任务派发 · 只读】{clean_title} ({sub_id})\n"
                f"发起方：{actor} → 执行方：{target}\n"
                "请严格保持只读，不要修改任何文件；请返回可核验的结论、证据来源与最小验证步骤。\n\n"
                + (clean_desc or clean_title)
            )
            req = bus.send_message(
                sender=actor,
                recipient=target,
                kind="task_request",
                subject=f"[子任务 · {clean_title[:50]}]",
                body=body,
                thread_id=mission["thread_id"],
                authorization_source=f"Master-slave subtask {sub_id} by {actor}",
                allow_duplicate=True,
            )
            req_msg_id = req["message_id"]
            status = "dispatched"
            ps = bus.get_peer_session(mission["thread_id"], target)
            dispatch_packet = build_dispatch_packet(
                mission_id=mission_id,
                thread_id=mission["thread_id"],
                stage=f"subtask:{sub_id}",
                attempt_id=req_msg_id,
                agent_id=target,
                session_id=(ps or {}).get("native_session_id", ""),
                attachments=(mission.get("brief") or {}).get("attachments", []),
                readiness=readiness_obj,
            )
        conn.execute(
            """
            INSERT INTO subtasks (
                subtask_id, mission_id, parent_subtask_id, title, description,
                assignee, created_by, status, request_message_id, reply_message_id,
                result_summary, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, '', ?, ?)
            """,
            (sub_id, mission_id, parent_subtask_id or None, clean_title, clean_desc,
             target, actor, status, req_msg_id, now, now),
        )
        row = conn.execute("SELECT * FROM subtasks WHERE subtask_id = ?", (sub_id,)).fetchone()
    out: Dict[str, Any] = {"ok": True, "subtask": dict(row)}
    if dispatch_packet is not None:
        out["dispatch_packet"] = dispatch_packet
    return out


def list_subtasks(bus: BridgeBus, mission_id: str) -> Dict[str, Any]:
    """List subtasks for a mission, reconciling any newly arrived replies without write locks when idle."""
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")
    with bus._connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM subtasks WHERE mission_id = ? ORDER BY created_at ASC",
            (mission_id,),
        ).fetchall()]
    updates: List[tuple] = []
    now = time.time()
    for row in rows:
        if row["status"] == "dispatched" and row.get("request_message_id"):
            rep = bus.find_reply(row["request_message_id"])
            if rep and rep["sender"] == row["assignee"]:
                summary = (rep.get("body") or "")[:1200]
                updates.append(("completed", rep["message_id"], summary, now, row["subtask_id"]))
                row["status"] = "completed"
                row["reply_message_id"] = rep["message_id"]
                row["result_summary"] = summary
                row["updated_at"] = now
            else:
                fail = bus.find_delivery_failure(row["request_message_id"], row["assignee"])
                if fail:
                    err = (fail.get("body") or "子任务执行失败")[:400]
                    updates.append(("failed", None, err, now, row["subtask_id"]))
                    row["status"] = "failed"
                    row["result_summary"] = err
                    row["updated_at"] = now
    if updates:
        with bus.transaction() as conn:
            for st, rep_id, summary, ts, sid in updates:
                if rep_id is not None:
                    conn.execute(
                        "UPDATE subtasks SET status = ?, reply_message_id = ?, result_summary = ?, updated_at = ? WHERE subtask_id = ? AND status = 'dispatched'",
                        (st, rep_id, summary, ts, sid),
                    )
                else:
                    conn.execute(
                        "UPDATE subtasks SET status = ?, result_summary = ?, updated_at = ? WHERE subtask_id = ? AND status = 'dispatched'",
                        (st, summary, ts, sid),
                    )

    counts = {st: 0 for st in VALID_SUBTASK_STATUSES}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return {"ok": True, "mission_id": mission_id, "subtasks": rows, "counts": counts}


def update_subtask(
    bus: BridgeBus,
    mission_id: str,
    subtask_id: str,
    *,
    status: Optional[str] = None,
    result_summary: Optional[str] = None,
    actor: str = "user",
) -> Dict[str, Any]:
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")
    who = (actor or "user").strip().lower()
    require_mission_actor(mission, who, "dispatch")
    if mission["status"] in ("resolved", "cancelled"):
        raise ValueError("任务已结束，无法修改子任务")
    if status is not None and status not in VALID_SUBTASK_STATUSES:
        raise ValueError(f"无效的子任务状态 '{status}'")
    if result_summary is not None:
        check_compliance_and_secrets(payload_text=str(result_summary))
    now = time.time()
    lead = str(mission.get("lead") or "").strip().lower()
    creator = str((mission.get("brief") or {}).get("created_via_mcp_agent") or "").strip().lower()
    with bus.transaction() as conn:
        existing = conn.execute(
            "SELECT * FROM subtasks WHERE subtask_id = ? AND mission_id = ?",
            (subtask_id, mission_id),
        ).fetchone()
        if not existing:
            raise ValueError(f"子任务 '{subtask_id}' 不存在或不属于任务 '{mission_id}'")
        if who != "user" and who not in (lead, creator, str(existing["created_by"]).lower(), str(existing["assignee"]).lower()):
            raise ValueError("无权修改其他成员负责的子任务")
        next_status = status if status is not None else existing["status"]
        next_summary = existing["result_summary"] if result_summary is None else str(result_summary).strip()[:2000]
        conn.execute(
            "UPDATE subtasks SET status = ?, result_summary = ?, updated_at = ? WHERE subtask_id = ?",
            (next_status, next_summary, now, subtask_id),
        )
        row = conn.execute("SELECT * FROM subtasks WHERE subtask_id = ?", (subtask_id,)).fetchone()
    return {"ok": True, "subtask": dict(row)}


# ------------------------------------------------------------------ Dispute Arbitration
def dispatch_dispute_arbitration(
    bus: BridgeBus,
    mission_id: str,
    entry_id: str,
    *,
    arbitrator: str,
    actor: str = "user",
    queue_if_sync_only: bool = False,
) -> Dict[str, Any]:
    """Dispatch an independent arbitrator to evaluate a linked `mission_disputes` pair (strictly read-only)."""
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")
    who = (actor or "user").strip().lower()
    require_mission_actor(mission, who, "dispatch")
    if mission["status"] in ("resolved", "cancelled"):
        raise ValueError("任务已结束，无法发起争议仲裁")

    arb = (arbitrator or "").strip().lower()
    if arb not in set(mission["participants"]):
        raise ValueError(f"仲裁成员 '{arb}' 必须是本任务参与成员")

    entries = list_ledger_entries(bus, mission_id)
    dispute = next((e for e in entries if e["entry_id"] == entry_id and e.get("claim_pair")), None)
    if not dispute:
        raise ValueError(f"争议记录 '{entry_id}' 不存在或未关联对立结论")

    claims_by_id = {c["claim_id"]: c for c in list_claims(bus, mission_id)}
    claim_a = claims_by_id.get(dispute["claim_pair"][0])
    claim_b = claims_by_id.get(dispute["claim_pair"][1])
    if not claim_a or not claim_b:
        raise ValueError("争议关联的结论记录不完整")

    disputed_authors = {
        str(claim_a.get("author_agent") or "").strip().lower(),
        str(claim_b.get("author_agent") or "").strip().lower(),
    }
    if who != "user" and arb in disputed_authors:
        raise ValueError("智能体发起争议仲裁时，不可指定争议双方作者本人担任仲裁者")
    if who != "user" and who == arb:
        raise ValueError("智能体不可指定自己担任争议仲裁者")

    readiness = evaluate_agent_readiness(bus, arb, dispatch_mode="interactive")
    if needs_queue_confirmation(readiness) and not queue_if_sync_only:
        return {
            "ok": False,
            "mission_id": mission_id,
            "queue_confirmation": True,
            "error": readiness["reason"],
            "readiness": {arb: readiness},
        }

    prompt = (
        f"【争议仲裁任务 · 严格只读】你被指定对任务 `{mission['title']}` 中的分歧 `{entry_id}` 进行独立核验仲裁。\n"
        "请严守以下规则：\n"
        "1. 严格只读，不修改任何文件；\n"
        "2. 禁止凭多数票或主观偏好裁决，必须逐条核对双方依据与反例；\n"
        "3. 按照最小验证步骤给出可复现的验证方法、预期区分结果、以及「支持 A / 支持 B / 双方均需补充实测」的建议。\n"
        "（最终结论采纳仍由人类操作者在控制台确认。）\n\n"
        f"- 争议摘要：{dispute['summary']}\n"
        f"- 结论 A ({claim_a['claim_id']} · 作者 {claim_a['author_agent']} · 原文 {claim_a['source_message_id']}): {claim_a['claim_text']}\n"
        f"- 结论 B ({claim_b['claim_id']} · 作者 {claim_b['author_agent']} · 原文 {claim_b['source_message_id']}): {claim_b['claim_text']}\n"
        f"- 最小验证步骤：{dispute.get('verification_method') or '请补充最小可行验证步骤'}"
    )

    reconcile_running_stages(bus, mission_id)
    now = time.time()
    stage_id = f"stg_{uuid.uuid4().hex[:10]}"
    stage_name = f"争议仲裁 · {entry_id}"
    with bus.transaction() as conn:
        if conn.execute(
            "SELECT 1 FROM mission_stages WHERE mission_id = ? AND stage_type = 'arbitration' AND name = ? AND status = 'running'",
            (mission_id, stage_name),
        ).fetchone():
            raise ValueError(f"争议 '{entry_id}' 已有正在进行中的仲裁任务，请先等待结果")
        req = bus.send_message(
            sender=who,
            recipient=arb,
            kind="task_request",
            subject=f"[争议仲裁 · {entry_id}] {mission['title']}",
            body=prompt,
            thread_id=mission["thread_id"],
            authorization_source=f"Dispute arbitration {entry_id} by {who}",
            allow_duplicate=True,
        )
        max_order = conn.execute(
            "SELECT COALESCE(MAX(stage_order), 0) FROM mission_stages WHERE mission_id = ?",
            (mission_id,),
        ).fetchone()[0]
        conn.execute(
            """
            INSERT INTO mission_stages (
                stage_id, mission_id, stage_order, name, stage_type,
                participants_json, prompt_template, status, output_summary, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'arbitration', ?, ?, 'running', '', ?, ?)
            """,
            (stage_id, mission_id, max_order + 1, stage_name, json.dumps([arb]), prompt[:4000], now, now),
        )
        job_id = bus.create_job(mission_id, f"stage:{stage_id}", arb, "interactive", 180)
        bus.update_job(job_id, status="awaiting_reply", request_message_id=req["message_id"])

    add_ledger_entry(
        bus,
        mission_id,
        category="next_step",
        summary=f"已指派 {arb} 对争议 {entry_id} ({claim_a['claim_id']} vs {claim_b['claim_id']}) 执行独立只读仲裁",
        author=who,
        source_message_id=req["message_id"],
    )
    ps = bus.get_peer_session(mission["thread_id"], arb)
    arb_packet = build_dispatch_packet(
        mission_id=mission_id,
        thread_id=mission["thread_id"],
        stage=f"arbitration:{stage_id}",
        attempt_id=job_id,
        agent_id=arb,
        session_id=(ps or {}).get("native_session_id", ""),
        attachments=(mission.get("brief") or {}).get("attachments", []),
        readiness=readiness,
    )
    return {
        "ok": True,
        "mission_id": mission_id,
        "entry_id": entry_id,
        "stage_id": stage_id,
        "job_id": job_id,
        "arbitrator": arb,
        "independent_arbitrator": arb not in disputed_authors,
        "request_message": req,
        "dispatch_packet": arb_packet,
        "human_confirmation_required": True,
    }


def reconcile_and_advance_master_slave(
    bus: BridgeBus,
    mission_id: str,
    *,
    actor: str = "user",
    queue_if_sync_only: bool = False,
) -> Dict[str, Any]:
    """True end-to-end Master-Slave state machine (strictly read-only):

    1. `draft` -> `proposing`: Dispatch master decomposition prompt to the designated `lead` ONLY.
    2. Track subtasks created/dispatched under `subtasks` table and reconcile replies automatically.
    3. Once all active subtasks complete (none `pending`/`dispatched`, no `failed`), dispatch a
       `master_synthesis` job to the `lead` with all subtask summaries.
    4. Once `master_synthesis` completes (or if the lead finished decomposition with 0 subtasks),
       transition the mission to `ready_to_approve` for human review/acceptance.
    """
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")
    who = (actor or "user").strip().lower()
    require_mission_actor(mission, who, "manage_workflow")
    if mission["status"] in ("resolved", "cancelled"):
        return {"ok": True, "mission_id": mission_id, "action": "mission_ended", "subtasks": list_subtasks(bus, mission_id)}

    policy = bus.get_mission_policy(mission_id)
    if policy.get("workflow_mode") != "master_slave":
        raise ValueError("当前任务非主从分工模式（master_slave），无法推进主从流程")
    if mission["status"] not in ("draft", "proposing"):
        return {"ok": True, "mission_id": mission_id, "action": "mission_already_advanced", "subtasks": list_subtasks(bus, mission_id)}
    participants = list(mission["participants"])
    pref_lead = (policy.get("preferred_lead") or mission.get("lead") or "").strip().lower()
    lead = pref_lead if pref_lead in participants else participants[0]
    workers = [p for p in participants if p != lead]

    from bridge_missions import _format_brief_text

    # Reconcile any existing master_decompose / master_synthesis jobs first
    all_jobs = bus.list_jobs(mission_id)
    for job in all_jobs:
        if job["phase"] in ("master_decompose", "master_synthesis") and job["status"] == "awaiting_reply" and job.get("request_message_id"):
            rep = bus.find_reply(job["request_message_id"])
            if rep and rep["sender"] == job["agent"]:
                bus.update_job(job["job_id"], expected_statuses=("awaiting_reply",), status="completed", reply_message_id=rep["message_id"])
            else:
                fail = bus.find_delivery_failure(job["request_message_id"], job["agent"])
                if fail:
                    bus.update_job(
                        job["job_id"],
                        expected_statuses=("awaiting_reply",),
                        status="failed",
                        error=(fail.get("body") or "主责阶段失败")[:200],
                    )

    all_jobs = bus.list_jobs(mission_id)
    decomp_jobs = [j for j in all_jobs if j["phase"] == "master_decompose" and j["status"] not in ("retried", "skipped", "cancelled")]
    synth_jobs = [j for j in all_jobs if j["phase"] == "master_synthesis" and j["status"] not in ("retried", "skipped", "cancelled")]
    sub_pack = list_subtasks(bus, mission_id)
    subtasks = sub_pack["subtasks"]
    active_subs = [s for s in subtasks if s["status"] != "cancelled"]

    # Step 1: Initial dispatch to the designated Master (`lead`) when mission is still in `draft`
    if mission["status"] == "draft" and not decomp_jobs:
        if who != "user" and who == lead:
            raise ValueError("智能体不可通过主从流程向自身派发拆解或汇总任务")
        readiness_map = evaluate_all_readiness(bus, [lead], dispatch_mode="interactive")
        lead_r = readiness_map[lead]
        if not lead_r.get("can_auto_accept") and needs_queue_confirmation(lead_r) and not queue_if_sync_only:
            return {
                "ok": False,
                "mission_id": mission_id,
                "queue_confirmation": True,
                "error": lead_r["reason"],
                "readiness": readiness_map,
            }
        brief_text = _format_brief_text(mission)
        workers_str = "、".join(workers) if workers else "（当前无其他从属成员，请直接给出独立分析与验证步骤）"
        body = (
            f"【主从分工 · 主责拆解阶段 · 严格只读】你是本任务的主责智能体 `{lead}`。\n"
            f"可分派从属成员：{workers_str}\n"
            "请严守以下规则：\n"
            "1. 严格只读，不要修改任何文件；\n"
            "2. 如有多名从属成员，请调用 MCP 工具 `bridge_manage_subtasks(action='create', dispatch=True)` "
            "将只读核验子任务派发给对应成员，随后回复你的拆解计划；\n"
            "3. 待全部从属子任务回执收齐后，系统将自动把结果交回给你做最终汇总并提请人工验收。\n\n"
            f"--- 任务书 ---\n{brief_text}"
        )
        with bus.transaction():
            if not bus.transition_mission(mission_id, ("draft",), "proposing"):
                return {"ok": True, "mission_id": mission_id, "action": "waiting_master_decompose", "subtasks": sub_pack}
            bus.update_mission(mission_id, lead=lead)
            bus.send_message(
                sender="user",
                recipient="broadcast",
                kind="proposal",
                subject=f"[任务书 · 主从分工] {mission['title']}",
                body=brief_text,
                thread_id=mission["thread_id"],
                authorization_source=f"Master-slave brief {mission_id}",
                allow_duplicate=True,
            )
            job_id = bus.create_job(mission_id, "master_decompose", lead, "interactive", 180)
            req = bus.send_message(
                sender=who,
                recipient=lead,
                kind="task_request",
                subject=f"[主从拆解 -> Lead:{lead}] {mission['title']}",
                body=body,
                evidence=(mission.get("brief") or {}).get("attachments", []),
                thread_id=mission["thread_id"],
                authorization_source=f"Master-slave decompose {mission_id} by {who}",
                allow_duplicate=True,
            )
            bus.update_job(job_id, status="awaiting_reply", request_message_id=req["message_id"])
        ps = bus.get_peer_session(mission["thread_id"], lead)
        pkt = build_dispatch_packet(
            mission_id=mission_id,
            thread_id=mission["thread_id"],
            stage="master_decompose",
            attempt_id=job_id,
            agent_id=lead,
            session_id=(ps or {}).get("native_session_id", ""),
            attachments=(mission.get("brief") or {}).get("attachments", []),
            readiness=lead_r,
        )
        return {
            "ok": True,
            "mission_id": mission_id,
            "phase": "master_decompose",
            "action": "started_master_decompose",
            "lead": lead,
            "jobs": [{"job_id": job_id, "agent": lead, "mode": "interactive_window", "request_message_id": req["message_id"]}],
            "dispatch_packets": [pkt],
            "readiness": readiness_map,
            "subtasks": sub_pack,
        }

    # Step 2: Check for failed master jobs or failed subtasks
    if any(j["status"] == "failed" for j in decomp_jobs + synth_jobs):
        bus.transition_mission(mission_id, ("proposing",), "proposal_failed")
        return {"ok": False, "mission_id": mission_id, "action": "master_failed", "subtasks": sub_pack}
    if any(s["status"] == "failed" for s in active_subs):
        bus.transition_mission(mission_id, ("proposing",), "proposal_failed")
        return {"ok": False, "mission_id": mission_id, "action": "subtask_failed", "subtasks": sub_pack}

    # Step 3: If subtasks exist, wait until every non-cancelled subtask is completed
    if active_subs:
        if any(s["status"] in ("pending", "dispatched") for s in active_subs):
            return {"ok": True, "mission_id": mission_id, "action": "waiting_subtasks", "subtasks": sub_pack}
        # All active subtasks are completed! Check synthesis step
        if any(j["status"] == "completed" for j in synth_jobs):
            with bus.transaction():
                cur_m = bus.get_mission(mission_id)
                if cur_m and cur_m["status"] in ("draft", "proposing"):
                    bus.update_mission(mission_id, status="ready_to_approve")
            return {"ok": True, "mission_id": mission_id, "action": "master_slave_completed", "subtasks": sub_pack}
        if any(j["status"] in ("queued", "running", "awaiting_reply") for j in synth_jobs):
            return {"ok": True, "mission_id": mission_id, "action": "waiting_master_synthesis", "subtasks": sub_pack}
        if who != "user" and who == lead:
            raise ValueError("智能体不可通过主从流程向自身派发拆解或汇总任务")
        # Dispatch master synthesis to lead with all completed subtask summaries
        readiness_map = evaluate_all_readiness(bus, [lead], dispatch_mode="interactive")
        lead_r = readiness_map[lead]
        if not lead_r.get("can_auto_accept") and needs_queue_confirmation(lead_r) and not queue_if_sync_only:
            return {
                "ok": False,
                "mission_id": mission_id,
                "queue_confirmation": True,
                "error": lead_r["reason"],
                "readiness": readiness_map,
            }
        sub_lines = [
            f"- [{s['subtask_id']}] {s['title']} (执行方: {s['assignee']} · 回执: {s.get('reply_message_id') or '手动确认'})\n"
            f"  结果摘要: {(s.get('result_summary') or '（无摘要）')[:800]}"
            for s in active_subs
        ]
        synth_body = (
            f"【主从分工 · 主责汇总阶段 · 严格只读】全部 {len(active_subs)} 项从属子任务已完成。\n"
            "请主责核对每项子任务的证据与分歧，给出统一的可逐条核验清单、未解决风险与最小验证步骤，以便提请人类审批与验收。\n\n"
            "--- 子任务回执汇总 ---\n" + "\n".join(sub_lines)
        )
        with bus.transaction():
            fresh_synth = [
                j for j in bus.list_jobs(mission_id)
                if j["phase"] == "master_synthesis" and j["status"] not in ("retried", "skipped", "cancelled")
            ]
            if fresh_synth:
                return {"ok": True, "mission_id": mission_id, "action": "waiting_master_synthesis", "subtasks": sub_pack}
            job_id = bus.create_job(mission_id, "master_synthesis", lead, "interactive", 180)
            req = bus.send_message(
                sender=who,
                recipient=lead,
                kind="task_request",
                subject=f"[主从汇总 -> Lead:{lead}] {mission['title']}",
                body=synth_body,
                thread_id=mission["thread_id"],
                authorization_source=f"Master-slave synthesis {mission_id} by {who}",
                allow_duplicate=True,
            )
            bus.update_job(job_id, status="awaiting_reply", request_message_id=req["message_id"])
        ps = bus.get_peer_session(mission["thread_id"], lead)
        pkt = build_dispatch_packet(
            mission_id=mission_id,
            thread_id=mission["thread_id"],
            stage="master_synthesis",
            attempt_id=job_id,
            agent_id=lead,
            session_id=(ps or {}).get("native_session_id", ""),
            attachments=(mission.get("brief") or {}).get("attachments", []),
            readiness=lead_r,
        )
        return {
            "ok": True,
            "mission_id": mission_id,
            "phase": "master_synthesis",
            "action": "started_master_synthesis",
            "lead": lead,
            "job_id": job_id,
            "dispatch_packets": [pkt],
            "subtasks": sub_pack,
        }

    # Step 4: No subtasks created yet — wait for master_decompose to reply, or move to ready_to_approve once replied
    if any(j["status"] in ("queued", "running", "awaiting_reply") for j in decomp_jobs):
        return {"ok": True, "mission_id": mission_id, "action": "waiting_master_decompose", "subtasks": sub_pack}
    if any(j["status"] == "completed" for j in decomp_jobs):
        with bus.transaction():
            cur_m = bus.get_mission(mission_id)
            if cur_m and cur_m["status"] in ("draft", "proposing"):
                bus.update_mission(mission_id, status="ready_to_approve")
        return {"ok": True, "mission_id": mission_id, "action": "master_slave_completed", "subtasks": sub_pack}
    return {"ok": True, "mission_id": mission_id, "action": "idle", "subtasks": sub_pack}
