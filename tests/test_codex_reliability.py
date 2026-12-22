"""Exercise dispatch decisions without launching Codex or opening the desktop."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from bridge_bus import BridgeBus
from bridge_missions import start_proposals, start_peer_reviews
import codex_appserver_bridge as bridge


class CodexReliabilityTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bus = BridgeBus(str(self.root / "codex.db"))
        with patch.object(bridge.CodexAppServerBridge, "_load_enabled_default", return_value=False):
            self.worker = bridge.CodexAppServerBridge(str(self.bus.db_path))
        self.worker._enabled = True
        self.worker._sync_human_guidance_once = Mock()

    def test_transport_replays_only_safe_reads(self):
        for method in ("thread/read", "config/read", "thread/loaded/list", "model/list",
                       "config/batchWrite", "thread/settings/update", "turn/start", "unknown/operation"):
            with self.subTest(method=method):
                peer = bridge.CodexAppServerClient()
                peer._ensure_started = Mock()
                peer.close = Mock()
                peer._rpc_raw = Mock(side_effect=[bridge.AppServerConnectionError("broken"), {"ok":True}])
                if method in ("thread/read", "config/read", "thread/loaded/list", "model/list"):
                    self.assertEqual(peer.rpc(method, {}), {"ok": True})
                    self.assertEqual(peer._rpc_raw.call_count, 2)
                else:
                    with self.assertRaisesRegex(bridge.CodexWriteUnconfirmed, "未自动重试"):
                        peer.rpc(method, {})
                    self.assertEqual(peer._rpc_raw.call_count, 1)
                peer.close.assert_called_once()

    def test_invalid_thread_read_does_not_expose_native_error(self):
        peer = bridge.CodexAppServerClient()
        peer._write_line = Mock()
        peer._read_line = Mock(return_value='{"id":11,"error":{"code":-32600,"message":"private thread path"}}')
        with self.assertRaises(bridge.CodexThreadUnavailable) as exc:
            peer._rpc_raw(Mock(), "thread/read", {"threadId":"invalid"})
        self.assertNotIn("private", str(exc.exception))
        peer._write_line.assert_called_once()

    def test_usage_is_distinct_from_429_timeout_and_auth(self):
        from mesh_recovery import classify_error
        for value in ("你已达到使用上限。升级套餐或充值额度以继续，或稍后再试。",
                      "You've hit your usage limit. Try again later.", "usage_limit_reached",
                      '{"codexErrorInfo":"usageLimitExceeded"}', "Individual quota reached"):
            self.assertEqual(classify_error(value)["code"], "quota_exhausted", value)
        for value, code in [("HTTP 429 rate limit exceeded","rate_limited"),
                            ("rateLimitExceeded","rate_limited"),
                            ("等待超时，请检查客户端额度提示","timeout_no_progress"),
                            ("网络连接中断，请核对账号额度","network_interrupted"),
                            ("401 Unauthorized. Check billing and quota","awaiting_auth"),
                            ("You have not reached your usage limit","unknown"),
                            ("尚未达到使用上限","unknown")]:
            self.assertEqual(classify_error(value)["code"],code,value)

    def test_limit_detail_requires_evidence(self):
        from mesh_limits import exhausted_window, codex_notice
        window = {"usedPercent":100,"windowDurationMins":300,"resetsAt":1100}
        snap = {"limitId":"codex", "primary":window}
        self.assertEqual(exhausted_window(snap,now=1000),{"minutes":300,"reset":1100})
        for other in (dict(snap,limitId="review"),dict(snap,secondary=window),
                      dict(snap,primary=dict(window,usedPercent=25)),dict(snap,normalModelSlug="other")):
            self.assertEqual(exhausted_window(other,"model",1000),{})
        self.assertEqual(exhausted_window(snap,now=1200),{})
        self.assertNotIn("已送达",codex_notice("usageLimitExceeded",False))
        self.assertNotIn("5 小时",codex_notice("usageLimitExceeded",True))

    def test_terminal_usage_after_turn_started(self):
        import json
        import time
        from mesh_recovery import classify_error
        client = bridge.CodexAppServerClient()
        proc = client._proc = Mock()
        client._ensure_started = Mock(return_value=proc)
        def reply(_, method, params):
            if method == "thread/start":
                return {"thread":{"id":"native"}}
            if method == "turn/start":
                return {"turn":{"id":"turn"}}
            if method == "thread/read":
                return {"thread":{"turns":[]}}
            return {}
        client._rpc_raw = Mock(side_effect=reply)
        window = {"usedPercent":100,"windowDurationMins":300,"resetsAt":int(time.time()+1000)}
        header = {"threadId":"native","turnId":"turn"}
        events = [
            ("account/rateLimits/updated", {"rateLimits":{"primary":window,"limitId":"codex"}}),
            ("error", dict(header,error={"codexErrorInfo":"usageLimitExceeded","message":"private value"},
                           willRetry=False)),
            ("turn/completed",dict(header,turn={"id":"turn","status":"failed"}))]
        client._read_line = Mock(side_effect=[json.dumps({"method":m,"params":p}) for m,p in events])
        msg = self.bus.send_message(sender="user",recipient="codex",body="local test")
        mid = msg["message_id"]
        with patch.object(bridge,"get_shared_codex_runtime",return_value=(client,Mock())), \
             patch.object(bridge,"default_codex_desktop_workdir",return_value=self.root):
            self.worker.poll_once(self.bus)
            self.worker.poll_once(self.bus)
        self.assertEqual(sum(c.args[1]=="turn/start" for c in client._rpc_raw.call_args_list),1)
        failure = self.bus.find_delivery_failure(mid,"codex")
        self.assertIn("已送达",failure["subject"])
        self.assertNotIn("private value",failure["body"])
        self.assertIn("重置时间",failure["body"])
        info = classify_error(failure["body"])
        self.assertEqual(info["code"],"quota_exhausted")
        self.assertTrue(info["accepted"])
        self.assertTrue(self.bus.last_quota_rejection("codex"))
        self.assertFalse(self.bus.last_quota_rejection("dsh"))
        self.assertFalse(info["retryable"])
        self.assertEqual(info["window_minutes"],300)
        self.assertFalse(self.bus.find_reply(mid))
        self.assertEqual(self.bus.get_peer_session(msg["thread_id"],"codex")["native_session_id"],"native")
        self.assertFalse(self.bus.list_live_streams())
        another=self.bus.send_message(sender="user",recipient="codex",body="another")
        self.bus.send_message(sender="codex",recipient="user",thread_id=another["thread_id"],kind="reply",
                              body="OK",in_reply_to=another["message_id"])
        self.assertFalse(self.bus.last_quota_rejection("codex"))

    def test_terminal_limit_survives_disconnect_and_generic_completion(self):
        import json
        for ending in ("disconnect","failed","success","transient","another"):
            with self.subTest(ending=ending):
                client = bridge.CodexAppServerClient()
                client._proc = Mock()
                client._ensure_started = Mock(return_value=client._proc)
                def reply(_,method,params):
                    if method == "turn/start":
                        return {"turn":{"id":"abc"}}
                    if method == "thread/resume":
                        return {"thread":{"id":"native"}}
                    return {}
                client._rpc_raw = Mock(side_effect=reply)
                error = {"method":"error","params":{"turnId":"abc","threadId":"native",
                         "willRetry":ending=="transient","error":{"message":"你已达到使用上限。"}}}
                if ending == "another":
                    error["params"]["turnId"]="not-ours"
                events = [json.dumps(error)]
                if ending == "disconnect":
                    events.append(bridge.AppServerConnectionError("terminated"))
                else:
                    done = {"id":"abc","status":"completed"}
                    if ending == "failed":
                        done.update(status="failed",error={"message":"Unknown error"})
                    else:
                        events.append(json.dumps({"method":"item/completed","params":{"threadId":"native",
                            "turnId":"abc","item":{"type":"agentMessage","text":"OK","phase":"final_answer"}}}))
                    events.append(json.dumps({"method":"turn/completed","params":{"turn":done,"threadId":"native"}}))
                client._read_line = Mock(side_effect=events)
                result = client.execute_turn(prompt_text="test",title="",cwd=self.root,existing_codex_thread_id="native")
                if ending in ("failed","disconnect"):
                    self.assertIn("已送达，额度受限",result["error"])
                    self.assertNotIn("小时",result["error"])
                else:
                    self.assertFalse(result["error"])
                    self.assertEqual(result["answer_text"],"OK")
                self.assertEqual(sum(c.args[1]=="turn/start" for c in client._rpc_raw.call_args_list),1)

    def test_busy_budget_fails_without_starting_a_new_session(self):
        msg = self.bus.send_message(sender="user", recipient="codex", body="Test")
        tid, mid = msg["thread_id"], msg["message_id"]
        self.bus.set_peer_session(tid, "codex", "unchanged", str(self.root))
        self.worker._dispatch_message = Mock(side_effect=bridge.CodexSessionBusyError())
        with patch.object(bridge, "BUSY_RETRY_LIMIT", 2):
            for _ in range(2):
                self.worker.poll_once(self.bus)
                self.assertEqual(self.bus.list_live_streams(tid)[0]["phase"], "waiting")
                with self.bus._connect() as conn:
                    conn.execute("UPDATE delivery_claims SET expires_at=0 WHERE message_id=?", (mid,))
            self.worker.poll_once(self.bus)
            self.worker.poll_once(self.bus)
        self.assertEqual(self.worker._dispatch_message.call_count, 3)
        self.assertIn("占用", self.bus.find_delivery_failure(mid, "codex")["body"])
        self.assertEqual(self.bus.get_peer_session(tid, "codex")["native_session_id"], "unchanged")
        self.assertFalse(self.bus.list_live_streams(tid))
        self.assertFalse(self.worker._busy_retries)

    def test_mission_stays_in_place_standalone_opens(self):
        mission = self.bus.create_mission(title="Read only", brief={"goal": "Test"}, participants=["codex"])
        client = Mock()

        def execute(**kw):
            kw["on_thread_ready"]("native")
            kw["on_turn_started"]("native", "turn")
            return dict(status="completed", answer_text="OK", codex_thread_id="native", desktop_ready=True)

        client.execute_turn.side_effect = execute
        with patch.object(bridge, "get_shared_codex_runtime", return_value=(client, Mock())), \
                patch.object(bridge, "get_config", return_value={"codex_open_completed": True, "max_hops": 4}), \
                patch.object(bridge, "default_codex_desktop_workdir", return_value=self.root), \
                patch.object(bridge, "open_thread_in_codex_desktop") as desktop:
            for stage in (start_proposals, start_peer_reviews):
                stage(self.bus, mission["mission_id"])
                self.worker.poll_once(self.bus)
                self.assertFalse(client.execute_turn.call_args.kwargs["release_for_desktop"])
                desktop.assert_not_called()
            self.assertEqual(client.execute_turn.call_args.kwargs["existing_codex_thread_id"], "native")
            self.assertEqual(self.bus.get_mission(mission["mission_id"])["status"], "ready_to_approve")
            from bridge_missions import approve_charter
            approve_charter(self.bus,mission["mission_id"],lead="codex",members=[dict(agent="codex")])
            self.worker.poll_once(self.bus)
            self.assertFalse(client.execute_turn.call_args.kwargs["release_for_desktop"])
            desktop.assert_not_called()
            self.bus.send_message(sender="user", recipient="codex", body="Standalone")
            self.worker.poll_once(self.bus)
            self.assertTrue(client.execute_turn.call_args.kwargs["release_for_desktop"])
            desktop.assert_called_once_with("native")
