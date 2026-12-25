"""v2.0 Adapter Capability Contract, Protocol v2 handshake, DSH/ModelAdapter cancel, ACP v2, and OpenCode parity tests."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import warnings
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bridge_bus import BridgeBus
from bridge_config import APP_VERSION, mesh_agent_token
import bridge_gui
import bridge_missions
import cli_stream_bridge as cli
from mesh_acp import AcpSession, negotiate_version
from mesh_capabilities import ADAPTER_PROTOCOL_VERSION, detect_plugin_drift, negotiate_protocol_version, resolve_agent_capabilities
from mesh_host_adapter import ModelAdapter
import mesh_readiness


class V2CapabilitiesAndCancelTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="mesh-v2-cap-")
        self.root = Path(self._tmp.name)
        self.bus = BridgeBus(str(self.root / "cap.db"))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_protocol_negotiation_and_plugin_drift_surfaces_in_readiness(self) -> None:
        self.assertEqual(negotiate_protocol_version("2.0")["protocol_version"], ADAPTER_PROTOCOL_VERSION)
        self.assertTrue(negotiate_protocol_version("1.0")["legacy"])
        self.assertFalse(negotiate_protocol_version("9.0")["compatible"])

        hs = self.bus.record_adapter_handshake(
            "dsh",
            protocol_version="2.0",
            adapter_version="1.8.3",
            runtime_plugin_version="1.8.3",
            capabilities={"mid_turn_cancel": True, "streaming": True},
        )
        drift = detect_plugin_drift("dsh", hs)
        self.assertIsNotNone(drift)
        self.assertTrue(drift["drifted"])
        caps = resolve_agent_capabilities("dsh", handshake=hs)
        self.assertTrue(caps["version_drift"])
        self.assertTrue(caps["capabilities"]["mid_turn_cancel"])

        self.bus.touch_presence("dsh", status="listening", note="dsh-mesh-streaming")
        with patch.object(mesh_readiness, "plugin_preflight", return_value={"dsh": {"status": "ok", "detail": "ok"}}), \
                patch.object(mesh_readiness, "agent_auto_sync_enabled", return_value=True):
            r = mesh_readiness.evaluate_agent_readiness(self.bus, "dsh")
        self.assertEqual(r["state"], "needs_attention")
        self.assertIn("1.8.3", r["reason"])

        # After updating handshake to current APP_VERSION, drift clears
        self.bus.record_adapter_handshake(
            "dsh",
            protocol_version="2.0",
            adapter_version=APP_VERSION,
            runtime_plugin_version=APP_VERSION,
            capabilities={"mid_turn_cancel": True},
        )
        with patch.object(mesh_readiness, "plugin_preflight", return_value={"dsh": {"status": "ok", "detail": "ok"}}), \
                patch.object(mesh_readiness, "agent_auto_sync_enabled", return_value=True):
            r2 = mesh_readiness.evaluate_agent_readiness(self.bus, "dsh")
        self.assertEqual(r2["state"], "ready")
        self.assertFalse(r2["capabilities"]["version_drift"])

    def test_opencode_in_auto_stream_defaults_and_mission_helper(self) -> None:
        self.assertIn("opencode", mesh_readiness.AUTO_STREAM_DEFAULTS)
        with patch.object(bridge_missions, "agent_auto_sync_enabled", return_value=True), \
                patch.object(bridge_missions, "find_agent_cli", return_value="/usr/bin/opencode"):
            self.assertTrue(bridge_missions._is_auto_stream_agent("opencode"))

    def test_acp_version_negotiation_and_cancel(self) -> None:
        self.assertEqual(negotiate_version([1]), 1)
        with self.assertRaises(ValueError):
            negotiate_version([99])
        calls = []
        def fake_rpc(method, params):
            calls.append((method, params))
            return {"ok": True}
        opts = [
            {"id": "m", "type": "select", "category": "model", "currentValue": "m1", "options": [{"value": "m1", "name": "M1"}]},
            {"id": "e", "type": "select", "category": "thought_level", "currentValue": "low", "options": [{"value": "low", "name": "Low"}]},
        ]
        sess = AcpSession(fake_rpc, "acp-s1", opts)
        sess.cancel()
        self.assertEqual(calls[-1], ("session/cancel", {"sessionId": "acp-s1"}))

    def test_http_dsh_handshake_and_mid_turn_cancel_roundtrip(self) -> None:
        m = self.bus.create_mission(title="DSH Cancel", brief={"goal": "Cancel live DSH"}, participants=["dsh"])
        tid = m["thread_id"]
        req_msg = self.bus.send_message(sender="user", recipient="dsh", kind="question", thread_id=tid, body="Start turn")
        claim_id = self.bus.claim_delivery("dsh", req_msg["message_id"])
        self.assertIsNotNone(claim_id)
        self.bus.upsert_live_stream(tid, "dsh", body="thinking...", phase="streaming", in_reply_to=req_msg["message_id"])

        old_bus = getattr(bridge_gui.BridgeGUIHandler, "bus", None)
        old_cx = getattr(bridge_gui.BridgeGUIHandler, "codex_worker", None)
        old_cli = getattr(bridge_gui.BridgeGUIHandler, "cli_worker", None)
        bridge_gui.BridgeGUIHandler.bus = self.bus
        bridge_gui.BridgeGUIHandler.codex_worker = SimpleNamespace(enabled=False)
        bridge_gui.BridgeGUIHandler.cli_worker = SimpleNamespace(enabled=False)
        server = bridge_gui.MeshHTTPServer(("127.0.0.1", 0), bridge_gui.BridgeGUIHandler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        dsh_tok = mesh_agent_token("dsh")
        browser_tok = bridge_gui.BridgeGUIHandler.browser_token

        try:
            # Incompatible protocol handshake must return 400 and NOT persist
            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/mesh/dsh/handshake",
                data=json.dumps({"protocol_version": "9.0", "adapter_version": "9.0.0"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {dsh_tok}"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as bad_ctx:
                urllib.request.urlopen(bad_req, timeout=5)
            self.assertEqual(bad_ctx.exception.code, 400)
            self.assertNotIn("dsh", self.bus.list_adapter_handshakes())

            adapter = ModelAdapter(
                "dsh",
                port,
                dsh_tok,
                snapshot=lambda: {"current": {"model": "m", "effort": ""}, "models": [], "sessions": {}},
                apply=lambda *_a: None,
                outbox_path=self.root / "outbox.json",
                adapter_version=APP_VERSION,
            )
            hs = adapter.handshake()
            self.assertTrue(hs["ok"])
            self.assertEqual(hs["protocol_version"], "2.0")

            cancelled_threads = []
            def poll_cancel_worker():
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and not cancelled_threads:
                    adapter.deliver(
                        open_session=lambda _m: "s1",
                        respond=lambda *_a: "ok",
                        on_cancel=lambda t: (cancelled_threads.append(t) or True),
                    )
                    time.sleep(0.05)

            worker = threading.Thread(target=poll_cancel_worker, daemon=True)
            worker.start()

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/thread/{tid}/cancel-turn",
                data=json.dumps({"agent_id": "dsh"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Mesh-Session": browser_tok},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            worker.join(timeout=3)

            self.assertTrue(data["ok"])
            self.assertTrue(data["cancelled"])
            self.assertTrue(data["host_confirmed"])
            self.assertEqual(cancelled_threads, [tid])
            self.assertEqual(self.bus.list_live_streams(tid), [])
            # Delivery claim must be released immediately on confirmed cancel (no 7-min lockout)
            self.assertFalse(self.bus.has_delivery_claim("dsh", req_msg["message_id"], claim_id))
            # Stale cancel requests expire automatically when a new message is claimed, and a delayed
            # /cancel-ack replay must NOT overwrite terminal status or wipe Turn 2's stream/claim!
            stale_req = self.bus.queue_cancel_request(tid, "dsh", in_reply_to=req_msg["message_id"])
            next_msg = self.bus.send_message(sender="user", recipient="dsh", kind="question", thread_id=tid, body="Next turn")
            next_claim = self.bus.claim_delivery("dsh", next_msg["message_id"])
            self.assertIsNotNone(next_claim)
            self.assertEqual(self.bus.poll_cancel_requests("dsh"), [])
            self.bus.upsert_live_stream(tid, "dsh", body="turn 2 streaming", phase="streaming", in_reply_to=next_msg["message_id"])
            replayed = self.bus.ack_cancel_request("dsh", stale_req["cancel_id"], status="confirmed", detail="late replay")
            self.assertEqual(replayed["status"], "failed")
            self.assertTrue(self.bus.has_delivery_claim("dsh", next_msg["message_id"], next_claim))
            self.assertEqual(len(self.bus.list_live_streams(tid)), 1)
        finally:
            server.shutdown()
            server.server_close()
            bridge_gui.BridgeGUIHandler.bus = old_bus
            bridge_gui.BridgeGUIHandler.codex_worker = old_cx
            bridge_gui.BridgeGUIHandler.cli_worker = old_cli

    def test_cli_cancel_closes_pipes_without_resource_warning(self) -> None:
        cancel_ev = threading.Event()
        sleeper = [sys.executable, "-c", "import time; print('{\"type\":\"system\",\"session_id\":\"s1\"}', flush=True); time.sleep(20)"]
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            with patch.object(cli, "build_cli_stream_command", return_value=(sleeper, "s1")):
                t = threading.Thread(target=lambda: (time.sleep(0.3), cancel_ev.set()), daemon=True)
                t.start()
                res = cli.execute_cli_streaming_turn(
                    agent_id="claude-code",
                    cli_exe=sys.executable,
                    prompt_text="cancel pipe hygiene",
                    cwd=self.root,
                    existing_session_id="s1",
                    timeout_sec=15,
                    cancel_event=cancel_ev,
                )
                t.join(timeout=3)
        self.assertTrue(res["cancelled"])
        res_warns = [w for w in caught if issubclass(w.category, ResourceWarning)]
        self.assertEqual(res_warns, [], f"Unexpected ResourceWarnings: {res_warns}")

    def test_minimax_code_and_devin_capabilities_streaming_usage_and_cancel(self) -> None:
        from bridge_config import agent_auto_sync_enabled
        import mesh_directives
        from mesh_usage import store_usage

        # Capabilities & opt-in auto-sync defaults
        mm_caps = resolve_agent_capabilities("minimax-code")
        self.assertEqual(mm_caps["transport"], "cli_stream")
        self.assertTrue(mm_caps["capabilities"]["auto_pickup"])
        self.assertTrue(mm_caps["capabilities"]["session_resume"])
        self.assertTrue(mm_caps["capabilities"]["streaming"])
        self.assertTrue(mm_caps["capabilities"]["mid_turn_cancel"])
        self.assertTrue(mm_caps["capabilities"]["usage_reporting"])
        self.assertFalse(mm_caps["capabilities"]["worktree_write"])

        devin_caps = resolve_agent_capabilities("devin")
        self.assertEqual(devin_caps["transport"], "mcp_stdio")
        self.assertTrue(devin_caps["capabilities"]["guidance_sync"])
        self.assertFalse(devin_caps["capabilities"]["auto_pickup"])

        self.assertIn("minimax-code", mesh_readiness.AUTO_STREAM_DEFAULTS)
        self.assertFalse(agent_auto_sync_enabled("minimax-code", {}))
        self.assertTrue(agent_auto_sync_enabled("minimax-code", {"auto_sync_minimax-code": True}))
        with patch.object(bridge_missions, "agent_auto_sync_enabled", return_value=True), \
                patch.object(bridge_missions, "find_agent_cli", return_value="/usr/bin/mcode"):
            self.assertTrue(bridge_missions._is_auto_stream_agent("minimax-code"))

        # Command builder & takeover argv
        argv, pre_sid = cli.build_cli_stream_command(
            "minimax-code", "/usr/bin/mcode", existing_session_id="mm-ses-1", permission_mode="read-only", writable_roots=[]
        )
        self.assertEqual(pre_sid, "mm-ses-1")
        self.assertIn("exec", argv)
        self.assertIn("--input", argv)
        self.assertIn("stream-json", argv)
        self.assertIn("--session", argv)
        self.assertEqual(cli.build_takeover_argv("minimax-code", "/usr/bin/mcode", "mm-ses-1"), ["/usr/bin/mcode", "--session", "mm-ses-1"])

        # StreamAccumulator + HostUsage for real mcode exec stream-json schema
        acc = cli.StreamAccumulator(agent_id="minimax-code")
        acc.feed_line(json.dumps({"schemaVersion": 1, "type": "session.started", "sessionId": "mm-live-42"}))
        acc.feed_line(json.dumps({"schemaVersion": 1, "type": "item.started", "item": {"id": "r1", "type": "reasoning", "contentDelta": "think"}}))
        self.assertEqual(acc.phase, "thinking")
        acc.feed_line(json.dumps({"schemaVersion": 1, "type": "item.started", "item": {"id": "t1", "type": "tool_call", "toolCall": {"name": "read_file"}}}))
        self.assertEqual(acc.phase, "tool_use")
        acc.feed_line(json.dumps({"schemaVersion": 1, "type": "item.started", "item": {"id": "m1", "type": "agent_message", "contentDelta": "MiniMax "}}))
        acc.feed_line(json.dumps({"schemaVersion": 1, "type": "item.updated", "item": {"id": "m1", "type": "agent_message", "contentDelta": "OK"}}))
        acc.feed_line(json.dumps({
            "schemaVersion": 1, "type": "turn.completed", "sessionId": "mm-live-42",
            "usage": {"input": 100, "output": 20, "totalTokens": 120, "cost": {"total": 0.0012}},
        }))
        acc.feed_line(json.dumps({
            "schemaVersion": 1, "type": "exec.completed", "sessionId": "mm-live-42",
            "result": {"status": "succeeded", "sessionId": "mm-live-42", "output": "MiniMax OK"},
        }))
        self.assertEqual(acc.session_id, "mm-live-42")
        self.assertEqual(acc.best_answer(), "MiniMax OK")
        usage = acc.usage.result()
        self.assertEqual(usage, {"tokens": 120, "usd": "0.0012", "scope": "turn"})

        self.bus.register_agent(agent_id="minimax-code", display_name="MiniMax Code", transport="cli_stream")
        req = self.bus.send_message(sender="user", recipient="minimax-code", kind="question", body="Ping")
        self.assertTrue(store_usage(self.bus, req["message_id"], "minimax-code", usage))

        # Read-only enforcement & cancel_active_turn routing
        with self.assertRaises(ValueError):
            cli.execute_cli_streaming_turn(
                agent_id="minimax-code", cli_exe=sys.executable, prompt_text="x",
                cwd=self.root, permission_mode="workspace-write", writable_roots=[str(self.root)],
            )
        fake_cli_worker = SimpleNamespace(
            cancel_active_turn=lambda aid, tid: {"ok": True, "cancelled": True, "agent_id": aid, "host_confirmed": True}
        )
        res_cancel, code = mesh_directives.cancel_active_turn(
            self.bus, req["thread_id"], "minimax-code", SimpleNamespace(), fake_cli_worker
        )
        self.assertEqual(code, 200)
        self.assertTrue(res_cancel["ok"] and res_cancel["agent_id"] == "minimax-code")


if __name__ == "__main__":
    unittest.main()
