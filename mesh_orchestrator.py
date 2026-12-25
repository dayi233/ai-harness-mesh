"""Backend mission orchestrator, collaboration depth presets, and honest cost/timing metrics (1.6.x)."""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from bridge_bus import BridgeBus
from bridge_missions import (
    approve_charter,
    collect_phase_messages,
    recover_background_jobs,
    start_peer_reviews,
    start_proposals,
)
from mesh_readiness import evaluate_all_readiness
from mesh_recovery import redact_diagnostic_text

_TICK_LOCK = threading.Lock()

WORKFLOW_MODES: Dict[str, Dict[str, Any]] = {
    "single": {
        "label": "单智能体执行",
        "include_review": False,
        "description": "单名成员独立分析或执行，跳过互评直接进入对话与验收",
    },
    "quick_review": {
        "label": "快速复核",
        "include_review": False,
        "description": "多名成员并行独立复核指定问题，跳过完整互评直达汇总与核验",
    },
    "full_team": {
        "label": "完整编队",
        "include_review": True,
        "description": "独立提案 → 交叉互评 → 确认章程 → 主责执行 → 人工验收",
    },
    "pipeline": {
        "label": "流水线编排",
        "include_review": False,
        "description": "按有序阶段依次接力（分析 → 核验 → 汇总），前序阶段结果自动传入下一阶段",
    },
    "master_slave": {
        "label": "主从分工",
        "include_review": False,
        "description": "由主责拆解只读子任务并指派给各协作方，汇总回执后提交人工验收",
    },
    "dispute_arbitration": {
        "label": "争议仲裁",
        "include_review": True,
        "description": "针对已关联的对立分结论指派独立仲裁方复核证据与最小验证步骤",
    },
}

MISSION_PRESETS: Dict[str, Dict[str, Any]] = {
    "quick_review": {
        "label": "快速复核预设",
        "workflow_mode": "quick_review",
        "include_review": False,
        "anonymous_review": False,
        "recommended_max_chars": 2000,
        "reason": "减少来回轮次，适合定向复核硬件、公式或单个改动",
    },
    "deep_review": {
        "label": "深度审查预设",
        "workflow_mode": "full_team",
        "include_review": True,
        "anonymous_review": True,
        "recommended_max_chars": None,
        "reason": "启用独立提案与匿名交叉互评，尽量降低群体偏见与遗漏",
    },
    "cost_saving": {
        "label": "节省额度预设",
        "workflow_mode": "quick_review",
        "include_review": False,
        "anonymous_review": False,
        "recommended_max_chars": 1200,
        "reason": "跳过互评并限制回复长度，控制模型调用次数与上下文开销",
    },
}


def suggest_team(payload, readiness, *, defaults=None):
    """Return an editable, non-authorizing plan. Never add unselected agents or infer model quality."""
    import re
    selected = payload.get("participants")
    if (not isinstance(selected,list) or not selected or not all(isinstance(a,str) for a in selected)
            or len(selected) != len(set(selected)) or not set(selected).issubset(readiness)):
        raise ValueError("请先核对当前选择的成员")
    hint = str(payload.get("description") or "")[:10000]
    image = payload.get("image") is True
    write = payload.get("write") is True
    preset = payload.get("preset")
    deep = write or preset=="deep_review" or bool(re.search(
        r"跨模块|多文件|互评|多角度|完整编队|深度审查|迁移|multi[- ]file|cross[- ]review|migra(?:te|tion)|in.depth", hint, re.I))
    review = bool(re.search(r"复核|审查|核验|验证|测试|评估|对比|review|verif|test|audit|compare", hint, re.I))
    if preset in ("cost_saving","quick_review"):
        deep,review = False,True
    desired = 3 if deep else 2 if review else 1
    lead = payload.get("lead")
    def rank(aid):
        r = readiness[aid]
        return (r.get("state")=="busy", bool(r.get("telemetry",{}).get("last_quota_rejection")),
                write and not r.get("write_capability",{}).get("supported"),
                image and aid not in ("codex","claude-code","opencode","minimax-code"), aid!=lead)
    choices = [a for a in selected if readiness[a].get("can_auto_accept") is True
               and readiness[a].get("state") in ("ready","busy")]
    members = sorted(choices,key=rank)[:desired]
    mode = "single" if len(members)<=1 else "full_team" if deep else "quick_review"
    roles = ["统筹方案、整合证据与验收" if len(members)>1 else "独立分析并列出验证步骤",
             "独立复核假设、风险与反例", "核对接口边界和回归测试"]
    warnings = []
    if len(members)<desired:
        warnings.append("可接单成员不足，当前建议已缩小范围")
    if write:
        warnings.append("写入须另行签发章程并核验文件")
    if image:
        warnings.append("传图还需要当前模型支持，路径模式需人工核对")
    if any(readiness[a].get("state")=="busy" for a in members):
        warnings.append("部分成员正忙，新增任务可能排队")
    if any(readiness[a].get("telemetry",{}).get("last_quota_rejection") for a in selected):
        warnings.append("有成员上次接单遇到额度限制，当前额度未知")
    from mesh_advice import recommend
    return {"participants":members,"lead":members[0] if members else "", "workflow_mode":mode,
            "effort_advice":recommend(members, mode, preset, readiness, defaults or {}),
            "roles":dict(zip(members,roles)), "warnings":warnings,
            "excluded":[a for a in selected if a not in choices],
            "phase_requests":len(members)*(2 if mode=="full_team" else 1),
            "handoffs":int(bool(members))}


def has_write_candidates(mission: Dict[str, Any]) -> bool:
    """Return True if mission requests any write path or RW mount (requires manual charter)."""
    brief = mission.get("brief") or {}
    if str(brief.get("candidate_write_paths") or "").strip():
        return True
    for mount in brief.get("mounts") or []:
        if isinstance(mount, dict) and str(mount.get("mode") or "").upper() == "RW":
            return True
    return False


def tick_orchestrator(bus: BridgeBus, *, mission_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Advance eligible auto_advance missions in the backend service without needing an open UI page.

    Safety invariants:
    - Never auto-approves missions with candidate_write_paths or RW mounts.
    - Never auto-advances phases with reply-length overflow.
    - Never auto-resolves missions (final acceptance is strictly human).
    """
    with _TICK_LOCK:
        return _tick_orchestrator_locked(bus, mission_id=mission_id)


def _tick_orchestrator_locked(bus: BridgeBus, *, mission_id: Optional[str] = None) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    with bus._connect() as conn:
        if mission_id:
            rows = conn.execute(
                """
                SELECT m.mission_id FROM missions m
                JOIN mission_policies p ON p.mission_id = m.mission_id
                WHERE m.mission_id = ? AND p.auto_advance = 1
                  AND m.status IN ('proposing', 'proposals_ready', 'reviewing', 'ready_to_approve')
                """,
                (mission_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT m.mission_id FROM missions m
                JOIN mission_policies p ON p.mission_id = m.mission_id
                WHERE p.auto_advance = 1
                  AND m.status IN ('proposing', 'proposals_ready', 'reviewing', 'ready_to_approve')
                ORDER BY m.updated_at ASC
                """
            ).fetchall()

    for row in rows:
        mid = row["mission_id"]
        try:
            mission = bus.get_mission(mid)
            if not mission:
                continue
            policy = bus.get_mission_policy(mid)
            if not policy.get("auto_advance"):
                continue

            # 0. Pipeline missions advance through ordered mission_stages
            if policy.get("workflow_mode") == "pipeline":
                from mesh_workflows_v2 import reconcile_and_advance_pipeline
                try:
                    res = reconcile_and_advance_pipeline(bus, mid, actor="user", queue_if_sync_only=False)
                    if res.get("queue_confirmation"):
                        raise ValueError(res["error"])
                    if res.get("action") == "started_stage":
                        events.append({"mission_id": mid, "action": "pipeline_started_stage", "stage": res.get("stage", {}).get("stage_id")})
                        continue
                    if res.get("action") == "stage_failed":
                        bus.save_mission_policy(mid, auto_advance=False, paused_reason="流水线阶段执行失败，已暂停自动流转")
                        events.append({"mission_id": mid, "action": "paused_pipeline_error"})
                        continue
                    if res.get("action") != "pipeline_completed":
                        continue
                except ValueError as exc:
                    bus.save_mission_policy(mid, auto_advance=False, paused_reason=str(exc)[:200])
                    events.append({"mission_id": mid, "action": "paused_error", "reason": str(exc)})
                    continue

            # 0b. Master-Slave missions reconcile subtasks and dispatch lead synthesis before charter
            if policy.get("workflow_mode") == "master_slave":
                from mesh_workflows_v2 import reconcile_and_advance_master_slave
                try:
                    res = reconcile_and_advance_master_slave(bus, mid, actor="user", queue_if_sync_only=False)
                    if res.get("queue_confirmation"):
                        raise ValueError(res["error"])
                    act_ms = res.get("action")
                    if act_ms in ("started_master_decompose", "started_master_synthesis"):
                        events.append({"mission_id": mid, "action": act_ms, "lead": res.get("lead")})
                        continue
                    if act_ms in ("master_failed", "subtask_failed"):
                        bus.save_mission_policy(mid, auto_advance=False, paused_reason="主从分工阶段或子任务执行失败，已暂停自动流转")
                        events.append({"mission_id": mid, "action": f"paused_{act_ms}"})
                        continue
                    if act_ms != "master_slave_completed":
                        continue
                except ValueError as exc:
                    bus.save_mission_policy(mid, auto_advance=False, paused_reason=str(exc)[:200])
                    events.append({"mission_id": mid, "action": "paused_error", "reason": str(exc)})
                    continue

            # 1. Reconcile any newly arrived replies / failures first
            detail = collect_phase_messages(bus, mission)
            mission = detail["mission"]
            st = mission["status"]

            if st not in ("proposals_ready", "ready_to_approve"):
                continue

            phase_key = "proposal" if st == "proposals_ready" else "review"
            overflow_jobs = [j for j in (detail.get("jobs") or []) if j.get("overflow") and j.get("phase") == phase_key]
            if overflow_jobs:
                reason = "有回复超出字数上限，后台已暂停自动流转，请人工核对"
                bus.save_mission_policy(mid, auto_advance=False, paused_reason=reason)
                bus.send_message(
                    sender="user",
                    recipient="broadcast",
                    kind="status",
                    thread_id=mission["thread_id"],
                    body=reason,
                    authorization_source="Backend Mission Orchestrator",
                    allow_duplicate=True,
                )
                events.append({"mission_id": mid, "action": "paused_overflow", "reason": reason})
                continue

            participants = list(mission.get("participants") or [])
            should_review = (
                st == "proposals_ready"
                and policy.get("workflow_mode") in ("full_team", "dispute_arbitration")
                and policy.get("include_review")
                and len(participants) > 1
            )
            if should_review:
                try:
                    result = start_peer_reviews(
                        bus,
                        mid,
                        dispatch_mode=policy.get("dispatch_mode") or "interactive",
                        expected_policy=policy,
                    )
                    if result.get("queue_confirmation"):
                        raise ValueError(result["error"])
                    events.append({"mission_id": mid, "action": "started_review"})
                except ValueError as exc:
                    latest_m = bus.get_mission(mid)
                    if bus.get_mission_policy(mid) != policy:
                        continue
                    if latest_m and latest_m["status"] in ("reviewing", "executing"):
                        continue
                    bus.save_mission_policy(mid, auto_advance=False, paused_reason=str(exc)[:200])
                    events.append({"mission_id": mid, "action": "paused_error", "reason": str(exc)})
                continue

            # Ready to issue charter (either review skipped/quick_review/single, or review completed)
            if has_write_candidates(mission):
                reason = "存在候选写入范围或 RW 目录，后台已暂停自动签发，请人工确认章程"
                bus.save_mission_policy(mid, auto_advance=False, paused_reason=reason)
                bus.send_message(
                    sender="user",
                    recipient="broadcast",
                    kind="status",
                    thread_id=mission["thread_id"],
                    body=reason,
                    authorization_source="Backend Mission Orchestrator",
                    allow_duplicate=True,
                )
                events.append({"mission_id": mid, "action": "paused_write_gate", "reason": reason})
                continue

            pref_lead = policy.get("preferred_lead") or ""
            lead = pref_lead if pref_lead in participants else (
                "antigravity" if "antigravity" in participants else participants[0]
            )
            members = [
                {
                    "agent": ag,
                    "role": (mission["brief"].get("roles") or {}).get(ag) or ("主导编排与验收" if ag == lead else "协作子智能体"),
                    "allowed_write_paths": [],
                }
                for ag in participants
            ]
            wf = policy.get("workflow_mode") or "full_team"
            note = (
                "后台自动签发（快速复核模式，只读）"
                if wf == "quick_review"
                else "后台自动签发（单智能体模式，只读）"
                if wf == "single"
                else "后台自动签发（流水线阶段完成，只读）"
                if wf == "pipeline"
                else "后台自动签发（主从分工汇总完成，只读）"
                if wf == "master_slave"
                else "后台自动签发（提案与互评完成，只读）"
            )
            try:
                result = approve_charter(bus, mid, lead=lead, members=members, notes=note, expected_policy=policy)
                if result.get("queue_confirmation"):
                    raise ValueError(result["error"])
                events.append({"mission_id": mid, "action": "approved_charter", "lead": lead})
            except ValueError as exc:
                latest_m = bus.get_mission(mid)
                if bus.get_mission_policy(mid) != policy:
                    continue
                if latest_m and latest_m["status"] == "executing":
                    continue
                bus.save_mission_policy(mid, auto_advance=False, paused_reason=str(exc)[:200])
                events.append({"mission_id": mid, "action": "paused_error", "reason": str(exc)})
        except Exception as exc:
            # Isolate unexpected per-mission errors so one unhealthy mission never starves other missions!
            try:
                bus.save_mission_policy(mid, auto_advance=False, paused_reason=f"后台编排异常已暂停：{str(exc)[:160]}")
            except Exception:
                pass
            events.append({"mission_id": mid, "action": "paused_error", "reason": str(exc)[:200]})

    return events


class MissionOrchestratorWorker:
    """Background daemon keeping authorized mission phases progressing even when UI tabs close."""

    def __init__(self, db_path: str, *, poll_interval: float = 1.5) -> None:
        self.db_path = db_path
        self.poll_interval = max(0.5, float(poll_interval))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.last_tick_at: float = 0.0
        self.consecutive_errors: int = 0
        self.last_error: str = ""

    def is_healthy(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive() and self.consecutive_errors < 3)

    def health_snapshot(self) -> Dict[str, Any]:
        return {
            "running": self.is_healthy(),
            "thread_alive": bool(self._thread is not None and self._thread.is_alive()),
            "last_tick_at": self.last_tick_at,
            "consecutive_errors": self.consecutive_errors,
            "last_error": self.last_error,
        }

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="mesh-orchestrator", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)

    def _run(self) -> None:
        bus = BridgeBus(db_path=self.db_path)
        ticks = 0
        while not self._stop.is_set():
            try:
                tick_orchestrator(bus)
                ticks += 1
                if ticks % 20 == 0:
                    bus.prune_stale_live_streams()
                self.last_tick_at = time.time()
                self.consecutive_errors = 0
                self.last_error = ""
            except Exception as exc:
                self.consecutive_errors += 1
                self.last_error = redact_diagnostic_text(str(exc), max_len=200)
            self._stop.wait(self.poll_interval)


def compute_mission_metrics(bus: BridgeBus, mission_id: str) -> Dict[str, Any]:
    """Compute honest per-mission and per-agent timing, retries, followups, and claim counts."""
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")

    detail = collect_phase_messages(bus, mission)
    jobs = detail.get("jobs") or []
    messages = detail.get("messages") or []
    policy = bus.get_mission_policy(mission_id)

    per_agent: Dict[str, Dict[str, Any]] = {}
    retry_count = 0
    total_queue = 0.0
    total_exec = 0.0

    for j in jobs:
        ag = j["agent"]
        row = per_agent.setdefault(
            ag,
            {
                "agent": ag,
                "jobs": 0,
                "completed": 0,
                "failed": 0,
                "retried": 0,
                "queue_seconds": 0.0,
                "execution_seconds": 0.0,
            },
        )
        row["jobs"] += 1
        if j["status"] == "completed":
            row["completed"] += 1
        elif j["status"] == "failed":
            row["failed"] += 1
        elif j["status"] == "retried":
            row["retried"] += 1
            retry_count += 1
        t = j.get("timing") or {}
        q = float(t.get("queue_seconds") or 0.0)
        tot = float(t.get("total_seconds") or 0.0)
        ex = max(0.0, tot - q)
        row["queue_seconds"] = round(row["queue_seconds"] + q, 1)
        row["execution_seconds"] = round(row["execution_seconds"] + ex, 1)
        total_queue += q
        total_exec += ex

    followups = {
        m["message_id"]
        for m in messages
        if m.get("sender") == "user"
        and (m.get("kind") == "guidance" or m.get("authorization_source") == "User Mesh follow-up")
    }
    current = detail["mission"]
    finished = current["status"] in ("resolved", "cancelled")
    end = current["updated_at"] if finished else time.time()
    elapsed = max(0.0, end - current["created_at"])

    from mesh_usage import usage_for_mission
    with bus._connect() as conn:
        usage = usage_for_mission(conn, current["thread_id"], jobs)
        batches = dict(conn.execute(
            """SELECT b.message_id, b.batch_id FROM directive_batches b
               JOIN messages m ON m.message_id=b.message_id WHERE m.thread_id=?""",
            (current["thread_id"],),
        ))
        # Earlier versions only recorded deliveries. Do not guess groups from similar bodies.
        submissions = len({batches[i] for i in followups}) if followups <= batches.keys() else None
        claim_rows = conn.execute(
            "SELECT status, COUNT(*) AS c FROM mission_claims WHERE mission_id = ? GROUP BY status",
            (mission_id,),
        ).fetchall()
        human_ver = conn.execute(
            "SELECT COUNT(*) FROM mission_claims WHERE mission_id = ? AND status IN ('verified','adopted') AND reviewed_by = 'user'",
            (mission_id,),
        ).fetchone()[0]
    claims_by_status = {r["status"]: int(r["c"]) for r in claim_rows}
    verified_findings = claims_by_status.get("verified", 0) + claims_by_status.get("adopted", 0)

    return {
        "mission_id": mission_id,
        "status": current["status"],
        "workflow_mode": policy["workflow_mode"],
        "preset": policy["preset"],
        "total_jobs": len(jobs),
        "phase_requests": sum(j["phase"] in ("proposal","review") for j in jobs),
        "handoffs": sum(m["kind"]=="handoff" and m["sender"]=="user" for m in messages),
        "retry_count": retry_count,
        "human_followup_count": len(followups),
        "human_followup_batches": submissions,
        "elapsed_seconds": round(elapsed, 1),
        "elapsed_final": finished,
        "queue_seconds_total": round(total_queue, 1),
        "execution_seconds_total": round(total_exec, 1),
        "verified_findings_count": verified_findings,
        "human_verified_findings_count": int(human_ver),
        "claims_by_status": {
            k: claims_by_status.get(k, 0)
            for k in ("pending", "verified", "adopted", "rejected", "unreproducible")
        },
        "per_agent": list(per_agent.values()),
        "usage": usage,
        "token_usage": (usage["tokens_reported"] if usage["requests"] and
                        usage["requests"] == usage["token_reports"] else "unknown"),
        "estimated_cost": (usage["usd_reported"] if usage["requests"] and
                           usage["requests"] == usage["cost_reports"] else "unknown"),
    }


def build_mission_progress_report(bus: BridgeBus, mission_id: str) -> Dict[str, Any]:
    """Single-query progress snapshot shared by Console UI and MCP `bridge_mission_progress`."""
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")
    detail = collect_phase_messages(bus, mission)
    m = detail["mission"]
    policy = bus.get_mission_policy(mission_id)
    readiness = evaluate_all_readiness(bus, m["participants"], dispatch_mode=policy["dispatch_mode"])
    metrics = compute_mission_metrics(bus, mission_id)

    members_progress = []
    for ag in m["participants"]:
        ag_jobs = [j for j in detail["jobs"] if j["agent"] == ag and j["status"] not in ("retried", "skipped")]
        latest = ag_jobs[-1] if ag_jobs else None
        r = readiness.get(ag) or {}
        members_progress.append({
            "agent": ag,
            "readiness_state": r.get("state", "unknown"),
            "readiness_label": r.get("label", "暂时无法确认"),
            "blocking_reason": "" if r.get("can_auto_accept") else r.get("reason", ""),
            "latest_job_id": latest["job_id"] if latest else None,
            "latest_phase": latest["phase"] if latest else None,
            "latest_status": latest["status"] if latest else "idle",
            "layers": latest.get("layers") if latest else None,
            "timing": latest.get("timing") if latest else None,
            "error_classification": latest.get("error_classification") if latest else None,
        })

    return {
        "ok": True,
        "mission_id": mission_id,
        "thread_id": m["thread_id"],
        "title": m["title"],
        "status": m["status"],
        "lead": m.get("lead"),
        "policy": policy,
        "members": members_progress,
        "proposals_count": len(detail["proposals"]),
        "reviews_count": len(detail["reviews"]),
        "receipt_id": detail.get("receipt_id"),
        "handoff": detail.get("handoff"),
        "superseded_late_replies_count": len(detail.get("superseded_late_replies") or []),
        "metrics": metrics,
    }
