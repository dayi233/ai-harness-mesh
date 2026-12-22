"""End-to-end HTTP integration tests for 1.5.1, 1.5.2, and 1.6.0 console endpoints."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import Mock, patch

import bridge_gui
import mesh_readiness
from bridge_bus import BridgeBus
from bridge_mcp import BridgeMCPServer
from bridge_missions import approve_charter, collect_phase_messages, start_proposals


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

    def test_native_wait_is_read_only_and_does_not_claim_a_model(self):
        path = "/api/native-models"
        for agent in ("codex", "dsh"):
            body = {"agent": agent, "thread": "unbound-draft"}
            status, view = self._req(path, "POST", body)
            self.assertEqual(status, 200)
            self.assertTrue(view["ok"])
            self.assertFalse(view["available"])
            self.assertIn("尚未绑定", view["reason"])
            self.assertIsNone(view["current"])
            self.assertEqual(view["models"], [])
            for change in ({"field": "model", "value": "not-available"}, {}, "bad"):
                with self.assertRaises(urllib.error.HTTPError) as error:
                    self._req(path, "POST", dict(body, change=change))
                self.assertEqual(error.exception.code, 400)
            self.assertFalse(self.bus.get_model_trace(agent, body["thread"]))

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

    def test_track_recovery_and_mount_scoped_verify_delivery(self):
        ro = self.root / "ro"
        rw = self.root / "rw"
        outside = self.root / "outside"
        ro.mkdir()
        rw.mkdir()
        outside.mkdir()
        (rw / "out.txt").write_text("delivered ok", encoding="utf-8")

        m = self.bus.create_mission(
            title="http track",
            brief={
                "goal": "verify",
                "mounts": [
                    {"path": str(ro.resolve()), "mode": "RO"},
                    {"path": str(rw.resolve()), "mode": "RW"},
                ],
            },
            participants=["dsh"],
        )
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

        # Before charter grants RW, verify-delivery MUST reject with 400
        with self.assertRaises(urllib.error.HTTPError) as ctx_ungranted:
            self._req(
                f"/api/missions/{m['mission_id']}/verify-delivery",
                method="POST",
                payload={"expected_files": [{"path": str(rw / "out.txt"), "contains": "delivered"}]},
            )
        self.assertEqual(ctx_ungranted.exception.code, 400)

        # Complete proposal and approve charter granting RW to dsh
        self.bus.send_message(
            sender="dsh", recipient="user", kind="reply",
            in_reply_to=job["request_message_id"], thread_id=m["thread_id"], body="proposal",
        )
        collect_phase_messages(self.bus, m)
        approve_charter(
            self.bus, m["mission_id"],
            lead="dsh",
            members=[{"agent": "dsh", "role": "lead", "allowed_write_paths": [str(rw.resolve())]}],
        )

        # Arbitrary outside directory MUST be rejected with 400 (no arbitrary path oracle!)
        with self.assertRaises(urllib.error.HTTPError) as ctx_outside:
            self._req(
                f"/api/missions/{m['mission_id']}/verify-delivery",
                method="POST",
                payload={
                    "ro_roots": [str(outside.resolve())],
                    "rw_roots": [str(rw.resolve())],
                    "expected_files": [{"path": str(rw / "out.txt"), "contains": "delivered"}],
                },
            )
        self.assertEqual(ctx_outside.exception.code, 400)

        # Authorized mission mounts pass cleanly using server-recorded pre-execution RO baseline
        st4, ver = self._req(
            f"/api/missions/{m['mission_id']}/verify-delivery",
            method="POST",
            payload={
                "expected_files": [{"path": str(rw / "out.txt"), "contains": "delivered"}],
            },
        )
        self.assertEqual(st4, 200)
        self.assertTrue(ver["ok"])
        self.assertEqual(ver["ro_baseline_source"], "server_charter_snapshot")
        self.assertEqual(ver["recommended_capability"], "verified_write")

        # Tampering an RO file after charter approval MUST be caught automatically by server baseline!
        (ro / "sneaky.txt").write_text("tampered", encoding="utf-8")
        st5, ver_tampered = self._req(
            f"/api/missions/{m['mission_id']}/verify-delivery",
            method="POST",
            payload={
                "expected_files": [{"path": str(rw / "out.txt"), "contains": "delivered"}],
            },
        )
        self.assertEqual(st5, 200)
        self.assertFalse(ver_tampered["ok"])
        self.assertEqual(ver_tampered["ro_violations"], 1)

    def test_rendered_html_js_passes_node_syntax_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        import re
        scripts = re.findall(r"<script>(.*?)</script>", bridge_gui.HTML_PAGE, flags=re.DOTALL)
        self.assertTrue(scripts)
        js_file = self.root / "console_bundle.js"
        js_file.write_text("\n;\n".join(scripts), encoding="utf-8")
        res = subprocess.run(
            [node, "--check", str(js_file)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr)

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
