"""Tests for v1.7.0 backend mission orchestrator, collaboration depth modes, presets, and honest metrics."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from bridge_bus import BridgeBus
from bridge_missions import start_proposals
from mesh_evidence import create_claim, update_claim_status
from mesh_orchestrator import (
    MISSION_PRESETS,
    MissionOrchestratorWorker,
    WORKFLOW_MODES,
    build_mission_progress_report,
    compute_mission_metrics,
    tick_orchestrator,
)


class OrchestratorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.bus = BridgeBus(db_path=str(self.tmp_path / "orch.db"))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _reply_all_pending(self, mission_id: str, phase: str, body: str = "完整回复") -> None:
        jobs = [j for j in self.bus.list_jobs(mission_id) if j["phase"] == phase and j["status"] == "awaiting_reply"]
        for j in jobs:
            req = self.bus.get_message(j["request_message_id"])
            self.bus.send_message(
                sender=j["agent"],
                recipient="user",
                kind="reply",
                thread_id=req["thread_id"],
                in_reply_to=req["message_id"],
                body=f"{j['agent']}: {body}",
                authorization_source="test",
                allow_duplicate=True,
            )

    def test_backend_advances_full_team_without_browser_and_never_auto_resolves(self) -> None:
        m = self.bus.create_mission(
            title="Full Team Backend Auto",
            brief={"goal": "Verify backend orchestration", "candidate_write_paths": ""},
            participants=["codex", "dsh"],
        )
        mid = m["mission_id"]
        self.bus.save_mission_policy(
            mid,
            workflow_mode="full_team",
            preset="deep_review",
            auto_advance=True,
            include_review=True,
            anonymous_review=True,
            preferred_lead="codex",
            dispatch_mode="interactive",
        )
        start_proposals(self.bus, mid, dispatch_mode="interactive")
        self._reply_all_pending(mid, "proposal", "我的只读提案内容")

        ev1 = tick_orchestrator(self.bus, mission_id=mid)
        self.assertEqual([e["action"] for e in ev1], ["started_review"])
        self.assertEqual(self.bus.get_mission(mid)["status"], "reviewing")

        # Calling tick while reviewing is still waiting must be a no-op (no duplicate dispatch)
        ev_wait = tick_orchestrator(self.bus, mission_id=mid)
        self.assertEqual(ev_wait, [])

        self._reply_all_pending(mid, "review", "我的交叉互评内容")
        ev2 = tick_orchestrator(self.bus, mission_id=mid)
        self.assertEqual([e["action"] for e in ev2], ["approved_charter"])
        m_exec = self.bus.get_mission(mid)
        self.assertEqual(m_exec["status"], "executing")
        self.assertEqual(m_exec["lead"], "codex")

        # Even after lead replies to the official charter handoff, backend MUST NEVER auto-resolve
        msgs = self.bus.get_thread(m_exec["thread_id"])["messages"]
        handoff = [x for x in msgs if x["kind"] == "handoff"][-1]
        self.bus.send_message(
            sender="codex",
            recipient="user",
            kind="reply",
            thread_id=m_exec["thread_id"],
            in_reply_to=handoff["message_id"],
            body="主责已完成所有核查，提请人工验收。",
            authorization_source="test",
            allow_duplicate=True,
        )
        ev3 = tick_orchestrator(self.bus, mission_id=mid)
        self.assertEqual(ev3, [])
        self.assertEqual(self.bus.get_mission(mid)["status"], "executing")

    def test_quick_review_and_single_skip_peer_review(self) -> None:
        m = self.bus.create_mission(
            title="Quick Review Skip",
            brief={"goal": "Verify formula only"},
            participants=["codex", "dsh"],
        )
        mid = m["mission_id"]
        self.bus.save_mission_policy(
            mid,
            workflow_mode="quick_review",
            preset="quick_review",
            auto_advance=True,
            include_review=False,
            preferred_lead="dsh",
        )
        start_proposals(self.bus, mid, dispatch_mode="interactive")
        # Proposal prompt should reflect quick_review wording
        jobs = self.bus.list_jobs(mid)
        req0 = self.bus.get_message(jobs[0]["request_message_id"])
        self.assertIn("快速复核", req0["body"])

        self._reply_all_pending(mid, "proposal", "核查无误")
        ev = tick_orchestrator(self.bus, mission_id=mid)
        self.assertEqual([e["action"] for e in ev], ["approved_charter"])
        m_after = self.bus.get_mission(mid)
        self.assertEqual(m_after["status"], "executing")
        self.assertEqual(m_after["lead"], "dsh")
        self.assertEqual([j for j in self.bus.list_jobs(mid) if j["phase"] == "review"], [])

    def test_write_candidate_and_rw_mount_pause_auto_advance(self) -> None:
        rw_dir = self.tmp_path / "rw_mod"
        rw_dir.mkdir()
        m1 = self.bus.create_mission(
            title="Candidate Write Gate",
            brief={"goal": "Edit file", "candidate_write_paths": str(rw_dir)},
            participants=["codex"],
        )
        self.bus.save_mission_policy(m1["mission_id"], workflow_mode="single", auto_advance=True, include_review=False)
        start_proposals(self.bus, m1["mission_id"], dispatch_mode="interactive")
        self._reply_all_pending(m1["mission_id"], "proposal", "建议修改")
        ev1 = tick_orchestrator(self.bus, mission_id=m1["mission_id"])
        self.assertEqual([e["action"] for e in ev1], ["paused_write_gate"])
        self.assertEqual(self.bus.get_mission(m1["mission_id"])["status"], "proposals_ready")
        self.assertFalse(self.bus.get_mission_policy(m1["mission_id"])["auto_advance"])

        m2 = self.bus.create_mission(
            title="RW Mount Gate",
            brief={"goal": "Edit RW mount", "mounts": [{"path": str(rw_dir), "mode": "RW"}]},
            participants=["codex"],
        )
        self.bus.save_mission_policy(m2["mission_id"], workflow_mode="single", auto_advance=True, include_review=False)
        start_proposals(self.bus, m2["mission_id"], dispatch_mode="interactive")
        self._reply_all_pending(m2["mission_id"], "proposal", "建议修改")
        ev2 = tick_orchestrator(self.bus, mission_id=m2["mission_id"])
        self.assertEqual([e["action"] for e in ev2], ["paused_write_gate"])
        self.assertEqual(self.bus.get_mission(m2["mission_id"])["status"], "proposals_ready")

    def test_reply_overflow_pauses_auto_advance(self) -> None:
        m = self.bus.create_mission(
            title="Overflow Gate",
            brief={"goal": "Short answer", "max_reply_chars": 15},
            participants=["codex"],
        )
        mid = m["mission_id"]
        self.bus.save_mission_policy(mid, workflow_mode="single", auto_advance=True, include_review=False)
        start_proposals(self.bus, mid, dispatch_mode="interactive")
        self._reply_all_pending(mid, "proposal", "这是一段远远超过十五个字符限制的超长回复内容")
        ev = tick_orchestrator(self.bus, mission_id=mid)
        self.assertEqual([e["action"] for e in ev], ["paused_overflow"])
        self.assertEqual(self.bus.get_mission(mid)["status"], "proposals_ready")
        pol = self.bus.get_mission_policy(mid)
        self.assertFalse(pol["auto_advance"])
        self.assertIn("字数", pol["paused_reason"])

    def test_worker_thread_lifecycle_and_metrics_honesty(self) -> None:
        m = self.bus.create_mission(
            title="Worker & Metrics",
            brief={"goal": "Observe metrics"},
            participants=["codex"],
        )
        mid = m["mission_id"]
        self.bus.save_mission_policy(mid, workflow_mode="single", auto_advance=True, include_review=False)
        start_proposals(self.bus, mid, dispatch_mode="interactive")
        self._reply_all_pending(mid, "proposal", "提案完成")

        worker = MissionOrchestratorWorker(str(self.bus.db_path), poll_interval=0.5)
        worker.start()
        try:
            deadline = time.time() + 4.0
            while time.time() < deadline and self.bus.get_mission(mid)["status"] != "executing":
                time.sleep(0.1)
            self.assertEqual(self.bus.get_mission(mid)["status"], "executing")
        finally:
            worker.shutdown()
            self.assertFalse(worker._thread.is_alive())

        # Add a verified claim and a followup to verify honest metric counters
        msgs = self.bus.get_thread(m["thread_id"])["messages"]
        rep = [x for x in msgs if x["kind"] == "reply"][0]
        c = create_claim(self.bus, mid, source_message_id=rep["message_id"], claim_text="核查点 1")
        update_claim_status(self.bus, mid, c["claim_id"], status="verified")
        self.bus.send_message(
            sender="user",
            recipient="codex",
            kind="guidance",
            thread_id=m["thread_id"],
            body="补充一条指导",
            authorization_source="User Mesh follow-up",
            allow_duplicate=True,
        )

        metrics = compute_mission_metrics(self.bus, mid)
        self.assertEqual(metrics["verified_findings_count"], 1)
        self.assertEqual(metrics["human_verified_findings_count"], 1)
        self.assertEqual(metrics["human_followup_count"], 1)
        self.assertEqual(metrics["token_usage"], "unknown")
        self.assertEqual(metrics["estimated_cost"], "unknown")

        # Worker health drops to unhealthy after >=3 consecutive errors (no fake-alive)
        worker.consecutive_errors = 3
        self.assertFalse(worker.is_healthy())

        prog = build_mission_progress_report(self.bus, mid)
        self.assertTrue(prog["ok"])
        self.assertEqual(prog["status"], "executing")
        self.assertEqual(len(prog["members"]), 1)
        self.assertIn("quick_review", MISSION_PRESETS)
        self.assertIn("full_team", WORKFLOW_MODES)


if __name__ == "__main__":
    unittest.main()
