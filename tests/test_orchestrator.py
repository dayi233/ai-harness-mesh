"""Tests for v1.7.0 backend mission orchestrator, collaboration depth modes, presets, and honest metrics."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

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

    def test_effort_suggestions_expire_and_respect_scope(self):
        from mesh_advice import remember_default, recent_defaults
        from mesh_orchestrator import suggest_team
        from unittest.mock import patch
        model = {"current":{"model":"local"},"models":[
            {"model":"local","levels":["low","medium","high","xhigh"]},
            {"model":"alternate","levels":["minimal","max"]}]}
        states = {a:{"state":"ready","can_auto_accept":True} for a in ["codex","dsh"]}
        params = dict(participants=list(states),preset="deep_review")
        with patch("mesh_advice.time.monotonic", return_value=20):
            remember_default(self.bus,"codex",model)
            plan = suggest_team(params,states,defaults=recent_defaults(self.bus))
            row=plan["effort_advice"]["codex"]
            self.assertEqual(row["stages"],dict(proposal="medium",review="high",handoff="high"))
            self.assertNotIn("max",row["options"])
            self.assertEqual(plan["effort_advice"]["dsh"]["stages"],dict(proposal="",review=""))
            states["codex"]["telemetry"]={"last_quota_rejection":True}
            blocked=suggest_team(params,states,defaults=recent_defaults(self.bus))
            self.assertFalse(blocked["effort_advice"]["codex"]["options"])
            self.assertEqual(blocked["lead"],"dsh")
            remember_default(self.bus,"antigravity",{"catalog_source":"cached_offline","model":"m-low"})
            self.assertNotIn("antigravity",recent_defaults(self.bus))
        with patch("mesh_advice.time.monotonic",return_value=90):
            self.assertEqual(recent_defaults(self.bus),{})
        for invalid in ({"codex":{"review":"invented"}},{"dsh":{"review":"low"}},{"codex":{"write":"high"}}):
            with self.assertRaises(ValueError):
                self.bus.create_mission(title="invalid",brief={"goal":"test","stage_advice":invalid},participants=["codex"])

    def test_suggestions_no_auto_add_and_no_false_estimates(self):
        from mesh_orchestrator import suggest_team
        ready = {"state":"ready","can_auto_accept":True}
        states = {"codex":dict(ready,telemetry={"last_quota_rejection":True}),"dsh":ready,
                  "antigravity":{"state":"sync_only","can_auto_accept":False},
                  "claude-code":ready,"opencode":dict(ready,state="busy")}
        base = dict(participants=["antigravity","codex","dsh"], lead="codex")
        plan = suggest_team(dict(base,description="Summarize this change"),states)
        self.assertEqual(plan["participants"],["dsh"])
        self.assertEqual(plan["workflow_mode"],"single")
        self.assertIn("antigravity",plan["excluded"])
        self.assertEqual(plan["phase_requests"],1)
        self.assertTrue(any("额度" in w for w in plan["warnings"]))
        review = suggest_team(dict(base,description="复核串口日志"),states)
        self.assertEqual(review["participants"],["dsh","codex"])
        self.assertEqual(review["workflow_mode"],"quick_review")
        self.assertEqual(review["phase_requests"],2)
        deep = suggest_team(dict(base,participants=list(states),write=True),states)
        self.assertEqual(deep["workflow_mode"],"full_team")
        self.assertEqual(deep["phase_requests"],6)
        self.assertEqual(deep["handoffs"],1)
        self.assertNotIn("opencode",deep["participants"])
        self.assertEqual(set(deep["roles"]),set(deep["participants"]))
        self.assertNotIn("allowed_write_paths",deep)
        self.assertTrue(any("写入" in w for w in deep["warnings"]))
        inactive = suggest_team(dict(base,participants=["antigravity"]),states)
        self.assertEqual(inactive["participants"],[])
        self.assertFalse(inactive["handoffs"])
        with self.assertRaises(ValueError):
            suggest_team(dict(base,participants=["missing"]),states)

    def test_edited_roles_reach_prompt_and_readonly_charter(self):
        for invalid in (["role"],{"extra":"no"},{"codex":"x"*121},{"codex":"line\nbreak"}):
            with self.assertRaises(ValueError):
                self.bus.create_mission(title="Roles",participants=["codex"],brief={"roles":invalid})
        task=self.bus.create_mission(title="STM32",brief={"goal":"read only","roles":{"codex":"核对串口时钟"}},
                                     participants=["codex","dsh"])
        mid=task["mission_id"]
        self.bus.save_mission_policy(mid,workflow_mode="quick_review",auto_advance=True,preferred_lead="dsh")
        start_proposals(self.bus,mid)
        req=self.bus.fetch_inbox("codex",direct_only=True)[0]
        self.assertIn("核对串口时钟",req["body"])
        self._reply_all_pending(mid,"proposal")
        self.assertEqual(tick_orchestrator(self.bus,mission_id=mid)[0]["action"],"approved_charter")
        approved=self.bus.get_mission(mid)["charter"]["members"]
        member=next(m for m in approved if m["agent"]=="codex")
        self.assertEqual(member["role"],"核对串口时钟")
        self.assertFalse(member["allowed_write_paths"])
        metrics=compute_mission_metrics(self.bus,mid)
        self.assertEqual((metrics["phase_requests"],metrics["handoffs"]),(2,1))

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

    def test_paused_policy_cannot_be_advanced_by_a_stale_worker(self):
        from bridge_missions import approve_charter, start_peer_reviews
        m = self.bus.create_mission(title="Pause", brief={"goal": "Verify pause"}, participants=["codex","dsh"])
        mid = m["mission_id"]
        self.bus.save_mission_policy(mid, auto_advance=True, include_review=True)
        before = self.bus.get_mission_policy(mid)
        start_proposals(self.bus, mid)
        self._reply_all_pending(mid, "proposal")
        self.bus.save_mission_policy(mid, auto_advance=False, paused_reason="operator pause")
        with self.assertRaisesRegex(ValueError, "设置已变化"):
            start_peer_reviews(self.bus, mid, expected_policy=before)
        with self.assertRaisesRegex(ValueError, "设置已变化"):
            approve_charter(self.bus, mid, lead="codex", members=[dict(agent="codex")],
                            expected_policy=before)
        self.assertEqual(len(self.bus.list_jobs(mid)), 2)
        self.assertEqual(self.bus.get_mission(mid)["status"], "proposals_ready")
        self.assertEqual(self.bus.get_mission_policy(mid)["paused_reason"], "operator pause")

    def test_lead_that_became_sync_only_pauses_before_handoff(self):
        m = self.bus.create_mission(title="Lead readiness", brief={"goal": "Verify readiness"},
                                    participants=["antigravity","codex"])
        mid = m["mission_id"]
        self.bus.save_mission_policy(mid, auto_advance=True, include_review=False, preferred_lead="antigravity")
        start_proposals(self.bus, mid, queue_if_sync_only=True)
        self._reply_all_pending(mid, "proposal")
        with patch("bridge_missions.evaluate_agent_readiness", return_value={
                "agent_id":"antigravity","state":"sync_only","reason":"manual pickup required"}):
            events = tick_orchestrator(self.bus, mission_id=mid)
        self.assertEqual([e["action"] for e in events], ["paused_error"])
        self.assertFalse(self.bus.get_mission_policy(mid)["auto_advance"])
        self.assertEqual(self.bus.get_mission(mid)["status"], "proposals_ready")
        self.assertFalse(any(r["kind"]=="handoff" for r in self.bus.get_thread(m["thread_id"])["messages"]))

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
        self.assertIsNone(metrics["human_followup_batches"])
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

    def test_mcp_suggest_team_refreshes_antigravity_effort_advice(self) -> None:
        from bridge_mcp import BridgeMCPServer
        fake_agy = {
            "catalog_source": "agy_cli",
            "catalog_stale": False,
            "dispatch_blocked": False,
            "model": "gemini-4-neon-medium",
            "catalog": [{
                "raw_id": "gemini-4-neon-medium",
                "source": "agy_cli",
                "effort_variants": [{"effort": "low"}, {"effort": "medium"}, {"effort": "high"}],
            }],
        }
        fake_ready = {
            "antigravity": {"agent_id": "antigravity", "state": "ready", "can_auto_accept": True, "telemetry": {}},
            "codex": {"agent_id": "codex", "state": "ready", "can_auto_accept": True, "telemetry": {}},
        }
        mcp = BridgeMCPServer("codex", db_path=str(self.bus.db_path))
        with patch("mesh_models_v2.agy_model_status_v2", return_value=fake_agy), \
             patch("bridge_mcp.evaluate_all_readiness", return_value=fake_ready):
            plan = mcp._dispatch_tool("bridge_suggest_team", {
                "participants": ["antigravity", "codex"],
                "preset": "quick_review",
            })
        agy_plan = plan["effort_advice"]["antigravity"]
        self.assertEqual(agy_plan["model"], "gemini-4-neon-medium")
        self.assertEqual(agy_plan["options"], ["low", "medium", "high"])
        self.assertEqual(agy_plan["stages"]["proposal"], "low")


if __name__ == "__main__":
    unittest.main()
