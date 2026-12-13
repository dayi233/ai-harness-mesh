"""Offline Antigravity provider status and idle-grace checks."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import agy_sidebar_bridge as agy
from bridge_bus import BridgeBus
from bridge_missions import start_proposals


class SidebarErrors(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.bus = BridgeBus(db_path=str(root / "test.db"))
        mission = self.bus.create_mission(title="test", brief={}, participants=["antigravity"])
        self.mid = mission["mission_id"]
        start_proposals(self.bus, self.mid)
        self.req = self.bus.list_jobs(self.mid)[0]["request_message_id"]
        self.tid = mission["thread_id"]
        self.store = agy.AgyTurnStateStore(root / "store.json")
        self.entry = {"thread_id": self.tid, "pending_msg_id": self.req, "baseline_step": 1}
        self.store.data["test"] = self.entry
        self.bus.ack_messages("antigravity", [self.req])

    def sync(self, steps, state="RUN_STATE_IDLE"):
        with patch.object(agy, "_get_conversation_run_state", return_value=state), \
                patch.object(agy, "_read_transcript_steps", return_value=steps):
            agy._sync_conversations_once(self.bus, self.store)

    def test_quota(self):
        steps = [{"step_index": 2, "type": "ERROR", "content": "Individual quota reached. private"}]
        self.sync(steps)
        self.sync(steps)
        self.assertEqual(self.bus.list_jobs(self.mid)[0]["status"], "failed")
        body = self.bus.find_delivery_failure(self.req, "antigravity")["body"]
        self.assertIn("额度限制", body)
        self.assertNotIn("private", body)
        self.assertIsNone(self.entry["pending_msg_id"])
        self.assertIsNone(self.bus.find_reply(self.req))

    def test_stale_error_and_normal_quota_text(self):
        self.sync([{"step_index": 1, "type": "ERROR"}, {"step_index": 2, "type": "USER_INPUT"},
                   {"step_index": 3, "type": "PLANNER_RESPONSE", "content": "quota report"}])
        self.assertEqual(self.bus.find_reply(self.req)["body"], "quota report")

    def test_idle_reset_and_timeout(self):
        self.sync([])
        self.entry["idle_since"] -= 65
        self.sync([], "RUN_STATE_RUNNING")
        self.sync([])
        self.assertEqual(self.entry["pending_msg_id"], self.req)
        self.entry["idle_since"] -= 65
        self.sync([{"step_index": 2, "type": "USER_INPUT", "content": "quota"}])
        body = self.bus.find_delivery_failure(self.req, "antigravity")["body"]
        self.assertIn("空闲", body)
        self.assertNotIn("额度限制", body)

    def test_explicit_model_and_followup(self):
        model = "example-medium"
        message = self.bus.get_message(self.req)
        with patch.object(agy, "_call_conversation_service", return_value={"conversation":{"id":"thread"}}) as rpc:
            agy._dispatch_to_sidebar(self.bus,self.store,message,model=model)
            self.assertEqual(rpc.call_args.args[1]["model"],model)
        with patch.object(agy,"_get_conversation_run_state",return_value="RUN_STATE_IDLE"), \
                patch.object(agy,"_resolve_agentapi_invocation",return_value=["agentapi"]), \
                patch.object(agy.subprocess,"run") as invoke:
            invoke.return_value.returncode=0
            agy._dispatch_to_sidebar(self.bus,self.store,message,model=model)
            self.assertIn("--model="+model,invoke.call_args.args[0])

    def test_actual_model_and_no_guidance_echo(self):
        self.entry["requested_model"]="expected"
        self.sync([{"step_index":2,"type":"USER_INPUT","content":"<USER_REQUEST>\n"+agy.BRIDGE_PROMPT_PREFIX+" user"},
                   {"step_index":3,"type":"PLANNER_RESPONSE","model":"other-model","content":"26"}])
        self.assertIn("other-model",self.bus.find_reply(self.req)["subject"])
        self.assertIn("expected",self.bus.find_reply(self.req)["subject"])
        self.assertFalse(any(m["kind"]=="guidance" for m in self.bus.get_thread(self.tid)["messages"]))

    def test_transient_retry_does_not_use_failed_preview(self):
        steps = [
            {"step_index": 2, "type": "USER_INPUT"},
            {"step_index": 3, "type": "PLANNER_RESPONSE", "content": "partial", "status":"ERROR"},
            {"step_index": 4, "type": "ERROR_MESSAGE", "error": "unexpected EOF private"},
        ]
        self.sync(steps, "RUN_STATE_RUNNING")
        stream = self.bus.list_live_streams(self.tid)[0]
        self.assertNotIn("private", str(stream))
        self.assertNotIn("partial", str(stream))
        self.assertIn("宿主仍在运行", stream["status_note"])
        self.assertIsNone(self.bus.find_reply(self.req))
        steps.append({"step_index": 5, "type": "PLANNER_RESPONSE", "status":"DONE", "content":"complete"})
        self.sync(steps)
        self.assertEqual(self.bus.find_reply(self.req)["body"],"complete")
        self.assertFalse(self.bus.list_live_streams(self.tid))

    def test_terminal_host_message(self):
        self.sync([{"step_index": 2, "type": "ERROR_MESSAGE", "error":"unexpected EOF private"}])
        text = self.bus.find_delivery_failure(self.req,"antigravity")["body"]
        self.assertIn("中断",text)
        self.assertNotIn("private",text)

    def test_idle_partial_is_not_a_reply(self):
        self.sync([{"step_index":2, "type":"PLANNER_RESPONSE", "status":"IN_PROGRESS","content":"partial"}])
        self.assertIsNone(self.bus.find_reply(self.req))

    def test_prompt_omits_withdrawn_or_unrelated_directives(self):
        from mesh_directives import send, withdraw
        msg = send(self.bus, dict(thread_id=self.tid,recipient="antigravity",body="do-not-repeat"))["message"]
        withdraw(self.bus,msg)
        self.bus.send_message(sender="user",recipient="dsh",thread_id=self.tid,body="other-private")
        later = send(self.bus, dict(thread_id=self.tid,recipient="antigravity",body="new"))["message"]
        prompt = agy._build_prompt_text(self.bus,later,False)[1]
        self.assertNotIn("other-private",prompt)
        self.assertNotIn("do-not-repeat",prompt)

    def test_skip_unchanged_idle_transcripts_but_keep_active(self):
        file = self.store.path.parent / "transcript.jsonl"
        file.write_text('{"type":"USER_INPUT","step_index":1}\n')
        self.store.data["old"] = {"thread_id": self.tid}
        order = []
        with patch.object(agy, "_get_conversation_run_state",
                          side_effect=lambda sid:order.append(sid) or "RUN_STATE_IDLE"), \
             patch.object(agy, "_find_transcript_file", return_value=file):
            agy._sync_conversations_once(self.bus,self.store)
            agy._sync_conversations_once(self.bus,self.store)
            self.assertEqual(order,["test","old","test"])
            file.write_text('{"type":"USER_INPUT","step_index":1,"content":"new"}\n')
            agy._sync_conversations_once(self.bus,self.store)
            self.assertEqual(order[-2:],["test","old"])

    def test_invalid_id(self):
        for invalid in ("--model=other","not an id","a\nb"):
            with self.assertRaises(ValueError):
                agy.agy_model_id(invalid)
