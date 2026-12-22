"""Desktop listener lifetime with a temporary SQLite bus and simulated clock."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import app_launcher as launcher
from bridge_bus import BridgeBus


class LifecycleTests(unittest.TestCase):
    def test_probe_is_direct_bounded_and_never_follows_redirects(self):
        import json
        import os
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        hits = []
        identity = {"service": "ai-harness-mesh", "version": "test", "install_root": "有空格 a"}

        class LocalHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                hits.append(self.path)
                body = json.dumps(identity, ensure_ascii=False).encode("utf-8")
                self.send_response(302 if len(hits) == 2 else 200)
                if len(hits) == 2:
                    self.send_header("Location", "/elsewhere")
                if len(hits) == 3:
                    body += b" " * 17000
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        with ThreadingHTTPServer(("127.0.0.1", 0), LocalHandler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
                    url = f"http://localhost:{server.server_port}"
                    self.assertEqual(launcher._read_server_identity(url), identity)
                    self.assertIsNone(launcher._read_server_identity(url))
                    self.assertIsNone(launcher._read_server_identity(url))
                    self.assertIsNone(launcher._read_server_identity("http://example.invalid:80"))
                    self.assertEqual(hits, ["/api/health"] * 3)
            finally:
                server.shutdown()
                thread.join(timeout=3)

    def test_early_response_finishes_with_a_bounded_read(self):
        from bridge_gui import BridgeGUIHandler
        from unittest.mock import Mock
        for size, expected in (("48", 48), ("123456", 65536), ("0", None), ("invalid", None)):
            request = object.__new__(BridgeGUIHandler)
            request.connection = Mock()
            request.rfile = Mock()
            request.rfile.read1.side_effect = TimeoutError
            request.headers = {"Content-Length": size}
            request._finish_early_response()
            self.assertTrue(request.close_connection)
            if expected:
                request.connection.settimeout.assert_called_once_with(0.1)
                request.rfile.read1.assert_called_once_with(expected)
            else:
                request.rfile.read1.assert_not_called()

    def test_unused_connection_closed_by_client(self):
        from bridge_gui import BridgeGUIHandler
        from unittest.mock import Mock
        request = object.__new__(BridgeGUIHandler)
        for error in (ConnectionResetError, ConnectionAbortedError):
            request.close_connection = False
            request.rfile = Mock()
            request.rfile.readline.side_effect = error
            request.handle_one_request()
            self.assertTrue(request.close_connection)

    def test_disconnect_during_response_headers(self):
        from bridge_gui import BridgeGUIHandler
        from unittest.mock import Mock
        for error in (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            request = object.__new__(BridgeGUIHandler)
            request.send_response = Mock()
            request.send_header = Mock()
            request.end_headers = Mock(side_effect=error)
            request.wfile = Mock()
            request._send_json({"ok": True})
            self.assertTrue(request.close_connection)
            request.wfile.write.assert_not_called()

    def test_handler_error_after_start_is_not_swallowed(self):
        from bridge_gui import BridgeGUIHandler
        from unittest.mock import Mock
        request = object.__new__(BridgeGUIHandler)
        request.rfile = Mock()
        request.rfile.readline.return_value = b"GET /api/health HTTP/1.0\r\n"
        request.parse_request = Mock(side_effect=ConnectionResetError)
        with self.assertRaises(ConnectionResetError):
            request.handle_one_request()

    def test_active_claim_and_headless(self):
        with tempfile.TemporaryDirectory() as directory:
            bus = BridgeBus(db_path=str(Path(directory) / "test.db"))
            msg = bus.send_message(sender="user", recipient="codex", kind="task_request",
                                   body="check a sum", authorization_source="test")
            self.assertFalse(launcher._has_inflight_work(bus))
            mid = msg["message_id"]
            claim = bus.claim_delivery("codex", mid)
            self.assertTrue(launcher._has_inflight_work(bus))
            bus.confirm_delivery("codex", mid, claim)
            self.assertTrue(launcher._has_inflight_work(bus))
            bus.release_delivery(mid, claim)
            self.assertFalse(launcher._has_inflight_work(bus))
            bus.upsert_live_stream(msg["thread_id"], "codex", body="working", phase="thinking",
                                   in_reply_to=mid)
            self.assertTrue(launcher._has_inflight_work(bus))
            bus.clear_live_stream(msg["thread_id"], "codex")
            mission = bus.create_mission(title="check", participants=["codex"], brief={"goal": "test"})
            job = bus.create_job(mission["mission_id"], "proposal", "codex", mode="headless")
            bus.update_job(job, status="running")
            self.assertTrue(launcher._has_inflight_work(bus))
            bus.update_job(job, status="completed")
            self.assertFalse(launcher._has_inflight_work(bus))

    def test_drain(self):
        for active_until, reopened, expected in [(0, False, 3), (6, False, 9), (60, False, 25),
                                                (0, True, 17)]:
            with self.subTest(active_until=active_until, reopened=reopened):
                now = 0
                handler = SimpleNamespace(last_ui_heartbeat=0)
                thread = SimpleNamespace(is_alive=lambda: True)

                def sleep(seconds):
                    nonlocal now
                    now += seconds
                    if reopened and now == 2:
                        handler.last_ui_heartbeat = 123
                    self.assertLess(now, 30)

                with patch.object(launcher, "time") as clock, patch.object(
                        launcher, "_has_inflight_work", side_effect=lambda bus: now < active_until):
                    clock.monotonic.side_effect = lambda: now
                    clock.sleep.side_effect = sleep
                    launcher._drain_after_close(None, handler, thread, grace=25)
                self.assertEqual(now, expected)
