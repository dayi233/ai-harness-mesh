"""End-to-end HTTP integration tests for 1.5.1, 1.5.2, and 1.6.0 console endpoints."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import Mock, patch

import bridge_gui
import mesh_readiness
from bridge_bus import BridgeBus
from bridge_mcp import BridgeMCPServer
from bridge_missions import start_proposals


class V160HttpTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.bus = BridgeBus(db_path=str(self.root / "http.db"))

        class TestHandler(bridge_gui.BridgeGUIHandler):
            bus = self.bus
            codex_worker = Mock(enabled=False)
            cli_worker = Mock(enabled=False)
            browser_token = "test-browser-token"

        self.server = bridge_gui.MeshHTTPServer(("127.0.0.1", 0), TestHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()

    def _req(self, path: str, method: str = "GET", payload=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        headers = {"X-Mesh-Session": "test-browser-token"}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_readiness_matches_between_http_and_mcp(self):
        self.bus.touch_presence("antigravity", status="listening", note="agy-sidecar-streaming")
        ok_checks = {"antigravity": {"status": "ok", "detail": "ok"}}
        mcp = BridgeMCPServer(agent_id="codex", db_path=str(self.bus.db_path))

        with patch.object(mesh_readiness, "plugin_preflight", return_value=ok_checks), \
             patch.object(mesh_readiness, "agy_dispatch_enabled", return_value=False), \
             patch.object(mesh_readiness, "agent_auto_sync_enabled", return_value=True), \
             patch.object(bridge_gui, "discover_all_agents", return_value=[]):
            status, http_res = self._req("/api/readiness?agent_id=antigravity")
            mcp_res = mcp._dispatch_tool("bridge_check_readiness", {"agent_id": "antigravity"})

        self.assertEqual(status, 200)
        self.assertEqual(http_res["readiness"]["state"], "sync_only")
        self.assertEqual(http_res["readiness"]["state"], mcp_res["readiness"]["state"])
        self.assertEqual(http_res["readiness"]["reason"], mcp_res["readiness"]["reason"])

    def test_track_recovery_and_verify_delivery_endpoints(self):
        m = self.bus.create_mission(title="http track", brief={"goal": "verify"}, participants=["dsh"])
        job = start_proposals(self.bus, m["mission_id"])["jobs"][0]

        st1, tracked_job = self._req(f"/api/track?id={job['job_id']}")
        self.assertEqual(st1, 200)
        self.assertEqual(tracked_job["message"]["state"], "queued")
        self.assertEqual(tracked_job["job"]["state"], "awaiting_reply")
        self.assertEqual(tracked_job["artifact"]["state"], "none")

        st2, tracked_msg = self._req(f"/api/track?id={job['request_message_id']}")
        self.assertEqual(st2, 200)
        self.assertEqual(tracked_msg["job"]["job_id"], job["job_id"])

        st3, rec = self._req(f"/api/missions/{m['mission_id']}/recovery")
        self.assertEqual(st3, 200)
        self.assertEqual(rec["jobs"][0]["decision"], "queued_waiting_pickup")
        self.assertFalse(rec["stop_semantics"]["host_stop_confirmed"])

        ro = self.root / "ro"
        rw = self.root / "rw"
        ro.mkdir()
        rw.mkdir()
        (rw / "out.txt").write_text("delivered ok", encoding="utf-8")
        st4, ver = self._req(
            f"/api/missions/{m['mission_id']}/verify-delivery",
            method="POST",
            payload={
                "ro_roots": [str(ro)],
                "rw_roots": [str(rw)],
                "expected_files": [{"path": str(rw / "out.txt"), "contains": "delivered"}],
            },
        )
        self.assertEqual(st4, 200)
        self.assertTrue(ver["ok"])
        self.assertEqual(ver["recommended_capability"], "verified_write")

    def test_overview_includes_readiness_and_simplified_settings_markup(self):
        with patch.object(bridge_gui, "discover_all_agents", return_value=[]):
            st, data = self._req("/api/overview?preflight=1")
        self.assertEqual(st, 200)
        self.assertIn("readiness", data)
        self.assertIn("catalog_source", data["agy_model"])
        self.assertIn("trace", data["agy_model"])
        self.assertIn('class="adv-fold"', bridge_gui.HTML_PAGE)
        self.assertIn('check.status!=="ok"', bridge_gui.HTML_PAGE)


if __name__ == "__main__":
    unittest.main()
