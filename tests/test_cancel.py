"""Unit tests for native mid-turn cancellation across Codex, CLI stream workers, and HTTP API."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bridge_bus import BridgeBus
import bridge_gui
import cli_stream_bridge as cli
import codex_appserver_bridge as cb


class NativeTurnCancelTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="mesh-cancel-test-")
        self.tmp_path = Path(self._tmp.name)
        self.bus = BridgeBus(str(self.tmp_path / "test.db"))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_codex_cancel_turn_idle_and_active_interrupt(self) -> None:
        client = cb.CodexAppServerClient()
        idle = client.cancel_turn("thr_missing")
        self.assertFalse(idle["ok"])
        self.assertFalse(idle["cancelled"])
        self.assertFalse(idle["host_confirmed"])

        sent_payloads = []
        done_ev = threading.Event()
        fake_proc = SimpleNamespace(poll=lambda: None, stdin=SimpleNamespace())
        active = {
            "mesh_thread_id": "thr_live",
            "codex_thread_id": "codex_t1",
            "turn_id": "turn_1",
            "proc": fake_proc,
            "cancelled": False,
            "host_confirmed": False,
            "done_event": done_ev,
        }
        client._active_turn = active

        def fake_write(_proc, payload):
            sent_payloads.append(payload)
            active["host_confirmed"] = True
            done_ev.set()

        with patch.object(client, "_write_line", side_effect=fake_write):
            res = client.cancel_turn("thr_live")

        self.assertTrue(res["ok"])
        self.assertTrue(res["cancelled"])
        self.assertTrue(res["host_confirmed"])
        self.assertEqual(len(sent_payloads), 1)
        self.assertEqual(sent_payloads[0]["method"], "turn/interrupt")
        self.assertEqual(sent_payloads[0]["params"], {"threadId": "codex_t1", "turnId": "turn_1"})

        # Wrong thread_id must not cancel another thread's active turn
        active["cancelled"] = False
        other = client.cancel_turn("thr_other")
        self.assertFalse(other["ok"])
        self.assertFalse(active["cancelled"])

    def test_cli_execute_streaming_turn_honors_cancel_event(self) -> None:
        cancel_ev = threading.Event()
        sleeper = [sys.executable, "-c", "import time; print('{\"type\":\"system\",\"session_id\":\"s1\"}', flush=True); time.sleep(30)"]
        with patch.object(cli, "build_cli_stream_command", return_value=(sleeper, "s1")):
            def trigger():
                time.sleep(0.5)
                cancel_ev.set()

            t = threading.Thread(target=trigger, daemon=True)
            t.start()
            res = cli.execute_cli_streaming_turn(
                agent_id="claude-code",
                cli_exe=sys.executable,
                prompt_text="long prompt",
                cwd=self.tmp_path,
                existing_session_id="s1",
                timeout_sec=30,
                cancel_event=cancel_ev,
            )
            t.join(timeout=3)

        self.assertTrue(res["cancelled"])
        self.assertTrue(res["host_confirmed"])
        self.assertEqual(res["session_id"], "s1")
        self.assertEqual(res["answer_text"], "")
        self.assertIn("中止", res["error"])

    def test_http_cancel_turn_route_dispatches_and_rejects_unsupported(self) -> None:
        self.bus.register_agent(agent_id="claude-code", display_name="Claude Code", transport="cli_stream")
        m = self.bus.create_mission(title="Cancel HTTP", brief={"goal": "Check cancel"}, participants=["codex", "claude-code", "antigravity"])
        tid = m["thread_id"]
        calls = []

        class _FakeCodex:
            enabled = True
            def cancel_active_turn(self, thread_id):
                calls.append(("codex", thread_id))
                return {"ok": True, "cancelled": True, "agent_id": "codex", "host_confirmed": True, "billing_warning": "ok"}

        class _FakeCli:
            enabled = True
            def cancel_active_turn(self, agent_id, thread_id):
                calls.append((agent_id, thread_id))
                return {"ok": True, "cancelled": True, "agent_id": agent_id, "host_confirmed": True, "billing_warning": "ok"}

        old_bus = getattr(bridge_gui.BridgeGUIHandler, "bus", None)
        old_cx = getattr(bridge_gui.BridgeGUIHandler, "codex_worker", None)
        old_cli = getattr(bridge_gui.BridgeGUIHandler, "cli_worker", None)
        bridge_gui.BridgeGUIHandler.bus = self.bus
        bridge_gui.BridgeGUIHandler.codex_worker = _FakeCodex()
        bridge_gui.BridgeGUIHandler.cli_worker = _FakeCli()
        server = bridge_gui.MeshHTTPServer(("127.0.0.1", 0), bridge_gui.BridgeGUIHandler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        token = bridge_gui.BridgeGUIHandler.browser_token

        def post(agent_id):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/thread/{tid}/cancel-turn",
                data=json.dumps({"agent_id": agent_id}).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Mesh-Session": token},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read().decode("utf-8"))

        try:
            st1, d1 = post("codex")
            self.assertEqual(st1, 200)
            self.assertTrue(d1["ok"] and d1["host_confirmed"])
            st2, d2 = post("claude-code")
            self.assertEqual(st2, 200)
            self.assertTrue(d2["ok"])
            st3, d3 = post("opencode")
            self.assertEqual(st3, 200)
            self.assertTrue(d3["ok"])
            st4, d4 = post("antigravity")
            self.assertEqual(st4, 400)
            self.assertFalse(d4["ok"])
            self.assertFalse(d4["supported"])
            self.assertEqual(calls, [("codex", tid), ("claude-code", tid), ("opencode", tid)])
        finally:
            server.shutdown()
            server.server_close()
            bridge_gui.BridgeGUIHandler.bus = old_bus
            bridge_gui.BridgeGUIHandler.codex_worker = old_cx
            bridge_gui.BridgeGUIHandler.cli_worker = old_cli


if __name__ == "__main__":
    unittest.main()
