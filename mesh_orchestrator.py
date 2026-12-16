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
        mission = bus.get_mission(mid)
        if not mission:
            continue
        policy = bus.get_mission_policy(mid)
        if not policy.get("auto_advance"):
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
            and policy.get("workflow_mode") == "full_team"
            and policy.get("include_review")
            and len(participants) > 1
        )
        if should_review:
            try:
                start_peer_reviews(
                    bus,
                    mid,
                    dispatch_mode=policy.get("dispatch_mode") or "interactive",
                )
                events.append({"mission_id": mid, "action": "started_review"})
            except ValueError as exc:
                latest_m = bus.get_mission(mid)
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
                "role": "主导编排与验收" if ag == lead else "协作子智能体",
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
            else "后台自动签发（提案与互评完成，只读）"
        )
        try:
            approve_charter(bus, mid, lead=lead, members=members, notes=note)
            events.append({"mission_id": mid, "action": "approved_charter", "lead": lead})
        except ValueError as exc:
            latest_m = bus.get_mission(mid)
            if latest_m and latest_m["status"] == "executing":
                continue
            bus.save_mission_policy(mid, auto_advance=False, paused_reason=str(exc)[:200])
            events.append({"mission_id": mid, "action": "paused_error", "reason": str(exc)})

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
        while not self._stop.is_set():
            try:
                tick_orchestrator(bus)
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

    human_followups = sum(
        1
        for m in messages
        if m.get("sender") == "user"
        and (m.get("kind") == "guidance" or m.get("authorization_source") == "User Mesh follow-up")
    )

    with bus._connect() as conn:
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
        "workflow_mode": policy["workflow_mode"],
        "preset": policy["preset"],
        "total_jobs": len(jobs),
        "retry_count": retry_count,
        "human_followup_count": human_followups,
        "queue_seconds_total": round(total_queue, 1),
        "execution_seconds_total": round(total_exec, 1),
        "verified_findings_count": verified_findings,
        "human_verified_findings_count": int(human_ver),
        "claims_by_status": {
            k: claims_by_status.get(k, 0)
            for k in ("pending", "verified", "adopted", "rejected", "unreproducible")
        },
        "per_agent": list(per_agent.values()),
        # Honest boundary: current local adapters do not expose token/cost telemetry.
        "token_usage": "unknown",
        "estimated_cost": "unknown",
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
