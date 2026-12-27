"""Offline contract matrix for 20 catalog IDs. No native client is started."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge_bus import BridgeBus
from bridge_missions import (collect_phase_messages, mission_control,
                             retry_job, start_proposals)


AGENTS = (
    "antigravity", "codex", "dsh", "claude-code", "cursor", "opencode",
    "ds-bot", "vscode", "codebuddy", "codebuddy-pro", "gemini-cli", "windsurf",
    "cline", "roo-code", "trae", "zed", "kimi-code", "qwen-code",
    "minimax-code", "devin",
)


class AgentContract(unittest.TestCase):
    """Use the catalog's registry and the interactive delivery path with simulated hosts."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="mesh-contract-")
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "matrix.db")
        self.bus = BridgeBus(self.path)
        self.bus.register_agent(agent_id=self.agent, display_name=self.agent, default_role="QA")
        # Avoid probing for installed CLI tools or consulting the operator's overrides.
        adapter = patch("bridge_missions._is_auto_stream_agent", return_value=True)
        adapter.start()
        self.addCleanup(adapter.stop)

    def start(self, title):
        m = self.bus.create_mission(title=title, brief={"goal":title}, participants=[self.agent])
        job = start_proposals(self.bus, m["mission_id"])["jobs"][0]
        return m, job

    def reconnect(self):
        record = {"agent_id": self.agent, "display_name": self.agent + " reconnected"}
        self.bus.sync_catalog_roster([{**record, "connected": False}])
        self.assertNotIn(self.agent, self.bus.registered_agent_ids())
        with self.assertRaises(ValueError):
            self.bus.create_mission(title="disabled", brief={}, participants=[self.agent])
        self.bus.sync_catalog_roster([{**record, "connected": True}], enable_connected=True)
        active = [row for row in BridgeBus(self.path).list_agents() if row["agent_id"] == self.agent]
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["display_name"], record["display_name"])
        self.assertEqual(active[0]["default_role"], "QA")

    def parallel_delivery(self):
        m, job = self.start("first")
        other, second = self.start("second")
        first_id, second_id = job["request_message_id"], second["request_message_id"]
        claim = self.bus.claim_delivery(self.agent, first_id)
        self.assertTrue(claim)
        self.assertIsNone(self.bus.claim_delivery(self.agent, first_id))
        available = self.bus.fetch_inbox(self.agent, direct_only=True, available_only=True)
        self.assertEqual([(row["thread_id"],row["message_id"]) for row in available],
                         [(other["thread_id"], second_id)])
        second_claim = self.bus.claim_delivery(self.agent, second_id)
        self.assertTrue(second_claim)
        self.assertTrue(self.bus.confirm_delivery(self.agent, second_id, second_claim))
        self.assertEqual(self.bus.get_message(first_id)["delivery_status"], "unread")
        self.assertTrue(self.bus.confirm_delivery(self.agent, first_id, claim))
        self.assertFalse(self.bus.fetch_inbox(self.agent, thread_id=m["thread_id"], direct_only=True))

    def retry_after_restart(self):
        mission, job = self.start("recovery")
        req = job["request_message_id"]
        claim = self.bus.claim_delivery(self.agent, req)
        self.assertTrue(self.bus.fail_delivery(self.agent, req, claim, "simulated outage"))
        bus = BridgeBus(self.path)
        state = collect_phase_messages(bus, mission)
        self.assertEqual(state["mission"]["status"], "proposal_failed")
        retry_job(bus, mission["mission_id"], job["job_id"])
        queued = bus.fetch_inbox(self.agent, direct_only=True)
        self.assertEqual(len(queued), 1)
        new = queued[0]["message_id"]
        self.assertNotEqual(new, req)
        self.assertEqual(queued[0]["body"], bus.get_message(req)["body"])
        self.assertTrue(bus.confirm_delivery(self.agent, new, bus.claim_delivery(self.agent, new)))
        reply = bus.send_message(sender=self.agent,recipient="user",kind="reply",body="available",in_reply_to=new)
        state = collect_phase_messages(bus, mission)
        self.assertEqual(state["mission"]["status"],"proposals_ready")
        self.assertEqual([p["message_id"] for p in state["proposals"]], [reply["message_id"]])
        self.assertIsNotNone(bus.find_delivery_failure(req, self.agent))

    def replacement_and_late_reply(self):
        mission, job = self.start("replace")
        backup = "codex" if self.agent != "codex" else "dsh"
        mid, tid = mission["mission_id"], mission["thread_id"]
        bus = self.bus
        bus.set_peer_session(tid, self.agent, "original-"+self.agent)
        req = job["request_message_id"]
        self.assertTrue(bus.confirm_delivery(self.agent, req, bus.claim_delivery(self.agent, req)))
        bus.finish_http_delivery(self.agent, req)
        result = mission_control(bus, mid, "replace", job["job_id"], backup)
        self.assertEqual(result["mission"]["participants"], [backup])
        self.assertIsNone(bus.get_peer_session(tid, backup))
        late = bus.send_message(sender=self.agent, recipient="user", kind="proposal",
                                in_reply_to=req, body="late delivery")
        current = collect_phase_messages(bus, mission)
        self.assertFalse(current["proposals"])
        self.assertEqual(current["mission"]["status"], "proposing")
        self.assertIn(late["message_id"], [msg["message_id"] for msg in current["messages"]])
        self.assertEqual(len(bus.fetch_inbox(backup, direct_only=True, thread_id=tid)), 1)


def load_tests(loader, tests, pattern):
    """Expose each scenario and agent as a named test, including hyphenated IDs."""
    suite = unittest.TestSuite()
    for agent in AGENTS:
        case = type("Contract_" + agent.replace("-", "_"), (AgentContract,), {
            "agent": agent, "__module__": __name__,
            "test_reconnect": AgentContract.reconnect,
            "test_parallel_delivery": AgentContract.parallel_delivery,
            "test_retry_after_restart": AgentContract.retry_after_restart,
            "test_replacement_and_late_reply": AgentContract.replacement_and_late_reply,
        })
        suite.addTests(loader.loadTestsFromTestCase(case))
    return suite
