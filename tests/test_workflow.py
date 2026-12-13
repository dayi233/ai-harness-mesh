"""Exercise the SQLite workflow using two simulated, offline interactive clients."""
import tempfile
import unittest
from pathlib import Path

from bridge_bus import BridgeBus
from bridge_missions import approve_charter, collect_phase_messages, start_peer_reviews, start_proposals


class WorkflowTests(unittest.TestCase):
    def test_two_agent_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "simulation.db")
            bus = BridgeBus(db_path=path)
            agents = ["codex", "dsh"]
            mission = bus.create_mission(title="Offline acceptance", participants=agents,
                                         brief={"goal": "Verify the sum of 2 and 3", "workdir": directory})
            mid, tid = mission["mission_id"], mission["thread_id"]
            for agent in agents:
                bus.set_peer_session(tid, agent, "test-" + agent, directory)

            def receive(agent, message_id):
                claim = bus.claim_delivery(agent, message_id)
                self.assertTrue(claim)
                self.assertIsNone(bus.claim_delivery(agent, message_id))
                self.assertTrue(bus.confirm_delivery(agent, message_id, claim))
                self.assertFalse(bus.confirm_delivery(agent, message_id, claim))
                bus.finish_http_delivery(agent, message_id)

            for start, phase, active, ready in (
                (start_proposals, "proposal", "proposing", "proposals_ready"),
                (start_peer_reviews, "review", "reviewing", "ready_to_approve"),
            ):
                start(bus, mid)
                with self.assertRaises(ValueError):
                    start(bus, mid)
                jobs = [job for job in bus.list_jobs(mid) if job["phase"] == phase]
                self.assertCountEqual([job["agent"] for job in jobs], agents)
                for job in jobs:
                    request, agent = job["request_message_id"], job["agent"]
                    self.assertEqual(bus.get_mission(mid)["status"], active)
                    receive(agent, request)
                    body = "Add the two values" if phase == "proposal" else "Check by subtraction"
                    bus.send_message(sender=agent, recipient="user", body=body + " (" + agent + ")",
                                     kind="reply", in_reply_to=request)
                    collect_phase_messages(bus, bus.get_mission(mid))
                self.assertEqual(bus.get_mission(mid)["status"], ready)
                bus = BridgeBus(db_path=path)
            self.assertEqual([j["status"] for j in bus.list_jobs(mid)], ["completed"] * 4)
            members = [{"agent": "codex", "role": "compute"}, {"agent": "dsh", "role": "verify"}]
            result = approve_charter(bus, mid, lead="codex", members=members)
            self.assertEqual(result["mission"]["status"], "executing")
            charter = result["charter_message"]["message_id"]
            approve_charter(bus, mid, lead="codex", members=members)
            receive("codex", charter)
            bus.send_message(sender="user", recipient="broadcast", thread_id=tid,
                             kind="guidance", body="Include the inverse operation.")
            answer = 2 + 3
            check = bus.send_message(sender="codex", recipient="dsh", thread_id=tid,
                                     kind="task_request", body=f"Verify 2 + 3 = {answer}")
            receive("dsh", check["message_id"])
            self.assertEqual(answer - 3, 2)
            verified = bus.send_message(sender="dsh", recipient="codex", in_reply_to=check["message_id"],
                                        kind="reply", body=f"Verified: {answer} - 3 = 2")
            receive("codex", verified["message_id"])
            bus.send_message(sender="codex", recipient="user", in_reply_to=charter, kind="reply",
                             body=f"2 + 3 = {answer}. " + verified["body"])
            restored = BridgeBus(db_path=path)
            self.assertEqual(restored.find_reply(charter)["body"], "2 + 3 = 5. Verified: 5 - 3 = 2")
            messages = restored.get_thread(tid)["messages"]
            self.assertEqual(sum(m["kind"] == "handoff" for m in messages), 1)
            self.assertEqual(sum(m["kind"] == "guidance" for m in messages), 1)
            for agent in agents:
                self.assertEqual(restored.get_peer_session(tid, agent)["native_session_id"], "test-" + agent)
