"""Unit tests for 1.5.1 unified readiness and three-layer status tracking."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge_bus import BridgeBus
from bridge_mcp import BridgeMCPServer
from bridge_missions import collect_phase_messages, start_proposals
import mesh_readiness as readiness


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.bus = BridgeBus(db_path=str(self.root / "readiness.db"))

    def test_antigravity_sync_only_consistent_between_console_and_mcp(self):
        """STM32 case: Antigravity auto-sync ON, heartbeat fresh, autodispatch OFF -> sync_only."""
        self.bus.touch_presence("antigravity", status="listening", note="agy-sidecar-streaming")
        ok_checks = {"antigravity": {"status": "ok", "detail": "ok"}}
        fake_cfg = {"overrides": {"auto_sync_antigravity": True, "agy_autodispatch": False}}

        with patch.object(readiness, "plugin_preflight", return_value=ok_checks), \
             patch.object(readiness, "agy_dispatch_enabled", return_value=False), \
             patch.object(readiness, "agent_auto_sync_enabled", return_value=True):
            direct = readiness.evaluate_agent_readiness(self.bus, "antigravity", cfg=fake_cfg)
            self.assertEqual(direct["state"], "sync_only")
            self.assertEqual(direct["label"], "仅同步")
            self.assertFalse(direct["can_auto_accept"])
            self.assertTrue(direct["can_queue_async"])
            self.assertTrue(direct["manual_pickup_required"])
            self.assertIn("仅同步对话", direct["reason"])
            self.assertEqual(direct["telemetry"]["quota"], "unknown")
            self.assertEqual(direct["telemetry"]["tool_state"], "unknown")

            # After enabling autodispatch, readiness transitions to ready
            with patch.object(readiness, "agy_dispatch_enabled", return_value=True):
                after = readiness.evaluate_agent_readiness(self.bus, "antigravity", cfg=fake_cfg)
                self.assertEqual(after["state"], "ready")
                self.assertTrue(after["can_auto_accept"])

    def test_alive_sidecar_with_lost_host_requires_confirmation(self):
        self.bus.touch_presence("antigravity", status="offline", note="agy-host-unavailable")
        state = readiness.evaluate_agent_readiness(
            self.bus, "antigravity", cfg={"overrides": {"auto_sync_antigravity": True}},
            plugin_checks={"antigravity": {"status": "ok"}})
        self.assertEqual(state["state"], "needs_attention")
        self.assertFalse(state["can_auto_accept"])
        self.assertTrue(readiness.needs_queue_confirmation(state))
        self.assertIn("本机服务", state["reason"])

    def test_linked_cli_failure_cannot_be_reported_as_ready(self):
        self.bus.touch_presence("antigravity", status="listening")
        cfg = {"overrides":{"agy_follow_cli":True}}
        with patch.object(readiness, "agy_link_blocked", return_value=True), \
             patch.object(readiness, "agy_dispatch_enabled", return_value=True), \
             patch.object(readiness, "agent_auto_sync_enabled", return_value=True):
            for count in (0,1):
                row = readiness.evaluate_agent_readiness(self.bus,"antigravity",cfg=cfg,
                    plugin_checks={"antigravity":{"status":"ok"}}, claims_map={"antigravity":count})
                self.assertFalse(row["can_auto_accept"])
                self.assertTrue(readiness.needs_queue_confirmation(row))
                self.assertIn("CLI",row["reason"])

    def test_sync_only_dispatch_requires_opt_in_before_creating_any_jobs(self):
        self.bus.touch_presence("antigravity", status="listening", note="agy-sidecar-streaming")
        m = self.bus.create_mission(title="Manual pickup", brief={"goal":"Review"},
                                    participants=["codex","antigravity"])
        mid = m["mission_id"]
        api = BridgeMCPServer(agent_id="codex", db_path=str(self.bus.db_path))
        args = {"mission_id":mid, "phase":"proposal"}
        with patch.object(readiness, "plugin_preflight", return_value={"antigravity":{"status":"ok"}}), \
             patch.object(readiness, "agy_dispatch_enabled", return_value=False), \
             patch.object(readiness, "agent_auto_sync_enabled", return_value=True):
            refusal = api._dispatch_tool("bridge_dispatch_mission", args)
            self.assertTrue(refusal["queue_confirmation"])
            self.assertEqual(self.bus.get_mission(mid)["status"], "draft")
            self.assertEqual(self.bus.list_jobs(mid), [])
            outcome = api._dispatch_tool("bridge_dispatch_mission", dict(args, queue_if_sync_only=True))
            self.assertTrue(outcome["ok"])
            self.assertEqual(len(self.bus.list_jobs(mid)), 2)
            self.assertEqual(len(self.bus.fetch_inbox("antigravity", thread_id=m["thread_id"], direct_only=True)), 1)

    def test_busy_starting_needs_attention_and_manual_mcp_unknown(self):
        self.bus.register_agent(agent_id="cursor", display_name="Cursor", transport="mcp_stdio")
        ok_checks = {"dsh": {"status": "ok", "detail": "ok"}, "codex": {"status": "warning", "detail": "MCP 启动程序缺失"}}

        with patch.object(readiness, "plugin_preflight", return_value=ok_checks), \
             patch.object(readiness, "agent_auto_sync_enabled", return_value=True):
            # DSH without heartbeat -> starting
            dsh_start = readiness.evaluate_agent_readiness(self.bus, "dsh", cfg={"overrides": {}})
            self.assertEqual(dsh_start["state"], "starting")

            # DSH with heartbeat and active claim -> busy
            self.bus.touch_presence("dsh", status="listening", note="dsh-mesh-streaming")
            msg = self.bus.send_message(sender="user", recipient="dsh", body="check", authorization_source="test")
            claim = self.bus.claim_delivery("dsh", msg["message_id"])
            self.assertIsNotNone(claim)
            dsh_busy = readiness.evaluate_agent_readiness(self.bus, "dsh", cfg={"overrides": {}})
            self.assertEqual(dsh_busy["state"], "busy")
            self.assertTrue(dsh_busy["busy"])
            self.bus.release_delivery(msg["message_id"], claim)

            # Codex with plugin warning -> needs_attention
            codex_warn = readiness.evaluate_agent_readiness(self.bus, "codex", cfg={"overrides": {}})
            self.assertEqual(codex_warn["state"], "needs_attention")
            self.assertFalse(codex_warn["can_auto_accept"])

            # Generic MCP client without heartbeat -> unknown + manual_pickup_required
            cursor_unk = readiness.evaluate_agent_readiness(self.bus, "cursor", cfg={"overrides": {}})
            self.assertEqual(cursor_unk["state"], "unknown")
            self.assertTrue(cursor_unk["manual_pickup_required"])
            self.assertTrue(cursor_unk["can_queue_async"])

    def test_three_layer_tracking_by_job_and_message_id(self):
        m = self.bus.create_mission(title="STM32 review", brief={"goal": "verify clock"}, participants=["antigravity"])
        jobs = start_proposals(self.bus, m["mission_id"])["jobs"]
        job_id = jobs[0]["job_id"]
        req_id = jobs[0]["request_message_id"]

        # 1. Before pickup: message queued, job awaiting_reply, artifact none
        st_job = readiness.query_tracking_status(self.bus, job_id)
        st_msg = readiness.query_tracking_status(self.bus, req_id)
        self.assertEqual(st_job["message"]["state"], "queued")
        self.assertEqual(st_job["job"]["state"], "awaiting_reply")
        self.assertEqual(st_job["artifact"]["state"], "none")
        self.assertEqual(st_msg["job"]["job_id"], job_id)

        # 2. Claimed
        claim = self.bus.claim_delivery("antigravity", req_id)
        st_claimed = readiness.query_tracking_status(self.bus, job_id)
        self.assertEqual(st_claimed["message"]["state"], "claimed")
        self.bus.confirm_delivery("antigravity", req_id, claim)
        self.bus.release_delivery(req_id, claim)

        # 3. Reply received -> artifact MUST be pending_verification (NOT verified yet!)
        rep = self.bus.send_message(
            sender="antigravity", recipient="user", kind="reply",
            in_reply_to=req_id, thread_id=m["thread_id"], body="PLL check complete",
        )
        collect_phase_messages(self.bus, m)
        st_replied = readiness.query_tracking_status(self.bus, job_id)
        self.assertEqual(st_replied["message"]["state"], "replied")
        self.assertEqual(st_replied["job"]["state"], "completed")
        self.assertEqual(st_replied["artifact"]["state"], "pending_verification")
        self.assertEqual(st_replied["artifact"]["reply_message_id"], rep["message_id"])

        # 4. Human marks verified -> artifact becomes verified
        self.bus.update_review_status(rep["message_id"], "verified")
        st_verified = readiness.query_tracking_status(self.bus, job_id)
        self.assertEqual(st_verified["artifact"]["state"], "verified")

        # 5. Rejected artifact
        self.bus.update_review_status(rep["message_id"], "rejected")
        st_rejected = readiness.query_tracking_status(self.bus, job_id)
        self.assertEqual(st_rejected["artifact"]["state"], "rejected")

    def test_mcp_exposes_consistent_readiness_and_query_status(self):
        server = BridgeMCPServer(agent_id="codex", db_path=str(self.bus.db_path))
        self.bus.touch_presence("antigravity", status="listening", note="agy-sidecar-streaming")
        ok_checks = {"antigravity": {"status": "ok", "detail": "ok"}}
        with patch.object(readiness, "plugin_preflight", return_value=ok_checks), \
             patch.object(readiness, "agy_dispatch_enabled", return_value=False), \
             patch.object(readiness, "agent_auto_sync_enabled", return_value=True):
            # bridge_check_readiness returns sync_only
            chk = server._dispatch_tool("bridge_check_readiness", {"agent_id": "antigravity"})
            self.assertEqual(chk["readiness"]["state"], "sync_only")
            self.assertIn("仅同步对话", chk["readiness"]["reason"])

            # bridge_send_message still allows async queueing AND includes readiness advisory
            sent = server._dispatch_tool("bridge_send_message", {
                "recipient": "antigravity",
                "body": "Please review hardware config",
                "authorization_source": "test",
            })
            self.assertTrue(sent["ok"])
            self.assertEqual(sent["recipient_readiness"]["state"], "sync_only")
            self.assertTrue(sent["recipient_readiness"]["manual_pickup_required"])

            # bridge_query_status by message_id works
            tracked = server._dispatch_tool("bridge_query_status", {"id": sent["message"]["message_id"]})
            self.assertTrue(tracked["ok"])
            self.assertEqual(tracked["message"]["state"], "queued")
            self.assertEqual(tracked["artifact"]["state"], "none")


if __name__ == "__main__":
    unittest.main()
