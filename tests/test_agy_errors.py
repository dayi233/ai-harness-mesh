"""Offline Antigravity provider status and idle-grace checks."""
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import agy_sidebar_bridge as agy
from mesh_agy_turns import native_input, model_effort
from mesh_models_v2 import agy_model_status_v2
from bridge_bus import BridgeBus
from bridge_missions import start_proposals


class SidebarConnectivity(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.calls = []
        calls = self.calls
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                calls.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
                              self.headers["x-antigravity-csrf-token"], self.headers["Connect-Protocol-Version"]))
                self.send_response(self.server.code)
                if self.server.code == 307:
                    self.send_header("Location", "/should-never-follow")
                self.end_headers()
                self.wfile.write(self.server.body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.srv.code = 200
        self.srv.body = b'{"conversations":[{}]}'
        self.addCleanup(self.srv.server_close)
        threading.Thread(target=self.srv.serve_forever, args=(0.025,), daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        env = patch.dict(os.environ, ANTIGRAVITY_LS_ADDRESS=f"127.0.0.1:{self.srv.server_port}",
                         ANTIGRAVITY_CSRF_TOKEN="test-local-only", ANTIGRAVITY_SIDECAR_WEB_PORT="",
                         HTTP_PROXY="http://127.0.0.1:1", NO_PROXY="", SSL_CERT_FILE=str(self.home/"absent.pem"))
        env.start()
        self.addCleanup(env.stop)

    def test_http_does_not_load_certificates_or_use_system_proxy(self):
        with patch("ssl.create_default_context", side_effect=FileNotFoundError) as tls, \
                patch.object(agy.sys, "argv", ["mesh", "--test-list"]), \
                patch.object(agy.sys, "stdout", new_callable=io.StringIO) as output, \
                patch.object(agy, "BridgeBus") as bus:
            self.assertEqual(agy.main(), 0)
            self.assertEqual(json.loads(output.getvalue()), {"ok": True, "count": 1})
            tls.assert_not_called()
            bus.assert_not_called()
        self.assertEqual(self.calls, [("/product.v1.ConversationService/ListConversations",
                                      {"pageSize": 3}, "test-local-only", "1")])

    def test_prompt_is_not_included_in_failure_receipts(self):
        for exc in (agy.subprocess.TimeoutExpired(["agentapi", "private prompt"], 1),
                    ConnectionError("private endpoint"), RuntimeError("private response")):
            note = agy._dispatch_failure_message(exc)
            self.assertIn("原会话", note)
            self.assertNotIn("private", note)

    def test_host_address_must_be_local(self):
        for value in ("example.invalid:80", "127.0.0.1:0", "localhost:65536", "user@localhost:1",
                      "localhost:123/extra", "127.0.0.1:81?y"):
            with self.subTest(value=value), patch.dict(os.environ, ANTIGRAVITY_LS_ADDRESS=value), \
                    patch.object(agy.http.client, "HTTPConnection") as conn:
                with self.assertRaises(ValueError):
                    agy._call_conversation_service("ListConversations", {})
                conn.assert_not_called()

    def test_no_redirects_or_unhandled_host_errors(self):
        for code, body in ((307, b"secret body"), (503, b"secret body"), (200, b"[]"), (200, b"invalid")):
            self.srv.code, self.srv.body = code, body
            with self.subTest(code=code), patch.object(agy.sys, "argv", ["mesh", "--test-list"]), \
                    patch.object(agy.sys, "stderr", new_callable=io.StringIO) as err:
                self.assertEqual(agy.main(), 1)
                self.assertIn("listener failed", err.getvalue())
                self.assertNotIn("secret body", err.getvalue())
                self.assertNotIn("test-local-only", err.getvalue())
        self.assertEqual(len(self.calls), 4)

    def test_host_disappears_without_claiming_work(self):
        self.srv.code = 503
        bus = MagicMock()
        with patch.object(agy, "STATE_DIR", self.home), patch.object(agy.time, "sleep"), \
                patch.object(agy.sys, "stderr", new_callable=io.StringIO):
            self.assertEqual(agy._poll_sidecar(bus, SimpleNamespace(poll_interval=1)), 1)
        bus.fetch_inbox.assert_not_called()
        bus.claim_delivery.assert_not_called()
        self.assertEqual(len(self.calls), 3)
        bus.touch_presence.assert_called_with("antigravity", status="offline", note="agy-host-unavailable")

    def test_disconnection_then_recovery_only_fetches_when_healthy(self):
        bus = MagicMock()
        rpc_events = [ConnectionError(), {}, ConnectionError(), ConnectionError(), ConnectionError()]
        with patch.object(agy, "STATE_DIR", self.home), \
                patch.object(agy, "time", SimpleNamespace(sleep=lambda _: None, monotonic=iter((10, 31)).__next__)), \
                patch.object(agy, "agent_auto_sync_enabled", return_value=True), \
                patch.object(agy, "agy_dispatch_enabled", return_value=True), \
                patch.object(agy, "_sync_conversations_once"), \
                patch.object(agy, "_call_conversation_service", side_effect=rpc_events), \
                patch.object(agy.sys, "stderr", new_callable=io.StringIO):
            self.assertEqual(agy._poll_sidecar(bus, SimpleNamespace(poll_interval=1)), 1)
        bus.fetch_inbox.assert_called_once()
        self.assertEqual([c.kwargs["status"] for c in bus.touch_presence.call_args_list],
                         ["offline", "listening", "offline", "offline", "offline"])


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

    def test_native_envelope_no_context_and_no_inferred_alias(self):
        self.assertEqual(native_input("plain"), ("plain", ""))
        self.assertEqual(native_input("<USER_REQUEST>unfinished"), ("", ""))
        self.assertEqual(native_input("<ADDITIONAL_METADATA>private"), ("", ""))
        self.assertEqual(native_input("<USER_REQUEST>a</USER_REQUEST>b</USER_REQUEST>"), ("a</USER_REQUEST>b", ""))
        self.assertEqual(model_effort("gemini-4-hydrogen-tiered-high"), "")
        self.assertEqual(model_effort("claude-sonnet-5-5-xhigh"), "")
        self.assertEqual(model_effort("gemini-helium-xhigh"), "xhigh")

    @staticmethod
    def native_pair(index, label, model, reply):
        return [
            {"step_index":index, "source":"USER_EXPLICIT", "type":"USER_INPUT", "content":
              f"<USER_REQUEST>\nquestion {index}\n</USER_REQUEST>\n"
              "<ADDITIONAL_METADATA>private</ADDITIONAL_METADATA>\n"
              "<USER_SETTINGS_CHANGE>\nThe user changed setting \x60Model Selection\x60 "
              f"from None to {label}. Private note.\n</USER_SETTINGS_CHANGE>"},
            {"step_index":index+1,"type":"PLANNER_RESPONSE","status":"DONE","model":model,"content":reply},
        ]

    def test_desktop_switch_catchup_and_lost_sidecar_save(self):
        self.entry["pending_msg_id"] = None
        first = self.native_pair(2,"Claude Sonnet 5.5 (Low)","claude-sonnet-5-5-low","156")
        second = self.native_pair(4,"Gemini Neon (High)","gemini-4-neon-high","374")
        for _ in range(2):
            self.store.data["test"] = dict(thread_id=self.tid,pending_msg_id=None,baseline_step=1)
            self.sync(first + second)
        rows = self.bus.get_thread(self.tid)["messages"]
        self.assertEqual([m["body"] for m in rows if m["kind"]=="guidance"], ["question 2","question 4"])
        self.assertEqual([m["body"] for m in rows if m["kind"]=="status"], ["156","374"])
        self.assertFalse(self.bus.fetch_inbox("antigravity",direct_only=True))
        t = self.bus.latest_model_turn("antigravity", self.tid)
        self.assertEqual((t["actual_model"], t["actual_effort"], t["source"]),
                         ("gemini-4-neon-high","high","native_guidance"))
        with self.bus._connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM model_turns WHERE source='native_guidance'").fetchone()[0],2)
        path = self.store.path.with_name("agy-turn-state.json")
        path.write_bytes(self.store.path.read_bytes())
        result = agy_model_status_v2(state_dir=path.parent,overrides={},cli_models=[{"id":"gemini-4-neon-high"}])
        self.assertEqual(result["last_origin"],"desktop")
        self.assertEqual(result["last_execution"],"matched")
        self.assertEqual([r["in_cli"] for r in result["desktop_observations"]],[True,False])
        self.assertEqual(result["model"],"")
        self.assertFalse(result["desktop_default_sync"])

    def test_native_turn_not_compared_with_next_mesh_default(self):
        self.entry["pending_msg_id"] = None
        self.bus.record_model_trace("antigravity",requested_model="unrelated")
        first = self.native_pair(2,"Unknown (Low)","opaque-id","reply one")
        self.sync(first[:1], "RUN_STATE_RUNNING")
        self.assertIsNone(self.bus.latest_model_turn("antigravity",self.tid))
        self.sync(first)
        trace=self.bus.get_model_trace("antigravity",self.tid)
        self.assertEqual((trace["requested_model"],trace["actual_effort"]),("",""))
        self.assertEqual(trace["actual_model"], "opaque-id")
        second=self.native_pair(4,"Gemini Neon (High)","gemini-4-neon-medium","reply two")
        self.sync(first+second)
        trace=self.bus.get_model_trace("antigravity",self.tid)
        self.assertEqual((trace["requested_effort"],trace["actual_effort"]),("high","medium"))
        req=self.bus.send_message(sender="user",recipient="antigravity",body="new",thread_id=self.tid)
        claim=self.bus.claim_delivery("antigravity",req["message_id"])
        self.assertTrue(claim)
        with self.bus._connect() as db:
            row=db.execute("SELECT requested_model FROM model_turns WHERE message_id=?",(req["message_id"],)).fetchone()
        self.assertEqual(row[0],"unrelated")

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
