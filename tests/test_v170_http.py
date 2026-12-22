"""End-to-end HTTP, MCP (21 tools), and GUI modularization tests for v1.7.0."""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import bridge_gui
import mesh_inputs
from bridge_bus import BridgeBus
from bridge_mcp import BridgeMCPServer
from mesh_orchestrator import MissionOrchestratorWorker


class _DummyWorker:
    enabled = False

    def set_enabled(self, v):
        self.enabled = bool(v)
        return self.enabled

    def request_reconnect(self):
        pass

    def shutdown(self):
        pass


class V170HttpAndMcpTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.bus = BridgeBus(db_path=str(self.tmp_path / "v170.db"))
        self.old_bus = getattr(bridge_gui.BridgeGUIHandler, "bus", None)
        self.old_codex = getattr(bridge_gui.BridgeGUIHandler, "codex_worker", None)
        self.old_cli = getattr(bridge_gui.BridgeGUIHandler, "cli_worker", None)
        self.old_orch = getattr(bridge_gui.BridgeGUIHandler, "orchestrator_worker", None)

        bridge_gui.BridgeGUIHandler.bus = self.bus
        bridge_gui.BridgeGUIHandler.codex_worker = _DummyWorker()
        bridge_gui.BridgeGUIHandler.cli_worker = _DummyWorker()
        self.orch = MissionOrchestratorWorker(str(self.bus.db_path), poll_interval=0.5)
        self.orch.start()
        bridge_gui.BridgeGUIHandler.orchestrator_worker = self.orch

        self.server = bridge_gui.MeshHTTPServer(("127.0.0.1", 0), bridge_gui.BridgeGUIHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.token = bridge_gui.BridgeGUIHandler.browser_token

    def tearDown(self) -> None:
        self.orch.shutdown()
        self.server.shutdown()
        self.server.server_close()
        bridge_gui.BridgeGUIHandler.bus = self.old_bus
        bridge_gui.BridgeGUIHandler.codex_worker = self.old_codex
        bridge_gui.BridgeGUIHandler.cli_worker = self.old_cli
        bridge_gui.BridgeGUIHandler.orchestrator_worker = self.old_orch
        self._tmp.cleanup()

    def _req(self, method: str, path: str, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"X-Mesh-Session": self.token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_invalid_policy_cannot_leave_mission_or_attachment_behind(self):
        import urllib.error
        root=self.tmp_path/"uncommitted"
        with mock.patch.object(mesh_inputs,"ROOT",root):
            for policy in ({"workflow_mode":"single"},{"auto_advance":"false"},{"preferred_lead":"missing"}):
                with self.assertRaises(urllib.error.HTTPError) as raised:
                    self._req("POST","/api/missions",{"title":"invalid","participants":["codex","dsh"],
                              "files":[{"name":"demo.txt","data":"eA=="}],"policy":policy})
                self.assertEqual(raised.exception.code,400)
                self.assertFalse(list(root.iterdir()))
                self.assertFalse(self.bus.list_missions())

    def test_http_endpoints_policy_claims_ledger_metrics_cleanup_acceptance(self) -> None:
        att_root = self.tmp_path / "attachments"
        att_root.mkdir()
        # Overview refreshes the roster from the installed clients. Keep this
        # fixture independent from the developer's actual MCP registrations.
        roster = [{"agent_id": a, "connected": True, "detected": True} for a in ("codex", "dsh")]
        with mock.patch.object(mesh_inputs, "ROOT", att_root), mock.patch.object(
            bridge_gui, "discover_all_agents", return_value=roster
        ):
            st, created = self._req(
                "POST",
                "/api/missions",
                {
                    "title": "v1.7.0 HTTP Mission",
                    "participants": ["codex", "dsh"],
                    "brief": {"goal": "Verify HTTP endpoints"},
                    "files": [{"name": "spec.txt", "data": base64.b64encode(b"spec body").decode()}],
                    "policy": {
                        "workflow_mode": "full_team",
                        "preset": "deep_review",
                        "auto_advance": False,
                        "include_review": True,
                        "anonymous_review": True,
                        "preferred_lead": "codex",
                    },
                },
            )
            self.assertEqual(st, 200)
            mid = created["mission"]["mission_id"]
            self.assertTrue(created["policy"]["anonymous_review"])
            self.assertEqual(created["policy"]["preset"], "deep_review")

            st, ov = self._req("GET", "/api/overview")
            self.assertEqual(st, 200)
            self.assertTrue(ov["orchestrator_running"])

            # Update policy
            st, pol_res = self._req("POST", f"/api/missions/{mid}/policy", {"auto_advance": True, "workflow_mode": "quick_review"})
            self.assertEqual(st, 200)
            self.assertTrue(pol_res["policy"]["auto_advance"])
            self.assertEqual(pol_res["policy"]["workflow_mode"], "quick_review")

            # Seed a message in mission thread
            tid = created["mission"]["thread_id"]
            msg = self.bus.send_message(
                sender="codex", recipient="user", kind="reply", thread_id=tid, body="建议拆分结论", authorization_source="test", allow_duplicate=True
            )

            # Claims CRUD
            st, cl = self._req(
                "POST",
                f"/api/missions/{mid}/claims",
                {"source_message_id": msg["message_id"], "claim_text": "接口兼容", "verification_method": "unit test"},
            )
            self.assertEqual(st, 200)
            cid = cl["claim"]["claim_id"]
            st, cl_upd = self._req("POST", f"/api/missions/{mid}/claims/{cid}", {"status": "verified", "rationale": "实测通过"})
            self.assertEqual(st, 200)
            self.assertEqual(cl_upd["claim"]["status"], "verified")

            st, cl_list = self._req("GET", f"/api/missions/{mid}/claims")
            self.assertEqual(st, 200)
            self.assertEqual(len(cl_list["claims"]), 1)
            self.assertTrue(cl_list["summary"]["majority_rule_disabled"])

            # Shared Ledger
            st, lg = self._req("POST", f"/api/missions/{mid}/ledger", {"category": "decision", "summary": "确认只读验证", "source_message_id": msg["message_id"]})
            self.assertEqual(st, 200)
            st, lg_list = self._req("GET", f"/api/missions/{mid}/ledger")
            self.assertEqual(len(lg_list["entries"]), 1)

            # Progress & Metrics
            st, prog = self._req("GET", f"/api/missions/{mid}/progress")
            self.assertEqual(st, 200)
            self.assertEqual(prog["mission_id"], mid)
            st, met = self._req("GET", f"/api/missions/{mid}/metrics")
            self.assertEqual(st, 200)
            self.assertEqual(met["verified_findings_count"], 1)
            self.assertEqual(met["token_usage"], "unknown")

            # Request acceptance must NOT resolve the mission
            st, acc = self._req("POST", f"/api/missions/{mid}/request-acceptance", {"summary": "待人工确认"})
            self.assertEqual(st, 200)
            self.assertTrue(acc["human_action_required"])
            self.assertNotEqual(self.bus.get_mission(mid)["status"], "resolved")

            # Per-mission attachment cleanup
            st, cln = self._req("POST", f"/api/missions/{mid}/cleanup-attachments", {})
            self.assertEqual(st, 200)
            self.assertEqual(cln["removed_bundles"], 1)

    def test_mcp_mission_tools_and_human_only_gates(self) -> None:
        srv = BridgeMCPServer(agent_id="antigravity", db_path=str(self.bus.db_path))
        listed = srv.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        tools = listed["result"]["tools"]
        self.assertEqual(len(tools), 23)
        by_name = {t["name"]: t for t in tools}
        self.assertTrue(by_name["bridge_mission_progress"]["annotations"]["readOnlyHint"])
        self.assertTrue(by_name["bridge_suggest_team"]["annotations"]["readOnlyHint"])
        from unittest.mock import patch
        with patch("bridge_mcp.evaluate_all_readiness", return_value={
                "codex":{"state":"ready","can_auto_accept":True},
                "dsh":{"state":"sync_only","can_auto_accept":False}}):
            plan = srv._dispatch_tool("bridge_suggest_team", {
                "participants":["dsh","codex"],"description":"review","write":True})
        self.assertEqual(plan["participants"], ["codex"])
        self.assertEqual(plan["excluded"], ["dsh"])
        self.assertNotIn("allowed_write_paths", plan)
        self.assertFalse(by_name["bridge_create_mission"]["annotations"]["readOnlyHint"])

        # Create read-only mission via MCP
        c_res = srv._dispatch_tool(
            "bridge_create_mission",
            {"title": "MCP Mission", "goal": "Audit safely", "participants": ["codex", "dsh"], "preset": "deep_review",
             "lead":"dsh", "roles":{"codex":"inspect"}, "stage_advice":{"codex":{"proposal":"low"}}},
        )
        self.assertTrue(c_res["ok"])
        self.assertTrue(c_res["read_only_enforced"])
        self.assertEqual(c_res["mission"]["brief"]["mounts"], [])
        self.assertEqual(c_res["mission"]["brief"]["candidate_write_paths"], "")
        self.assertTrue(c_res["policy"]["anonymous_review"])
        self.assertEqual(c_res["policy"]["preferred_lead"],"dsh")
        self.assertEqual(c_res["mission"]["brief"]["roles"]["codex"],"inspect")
        self.assertEqual(c_res["mission"]["brief"]["stage_advice"]["codex"]["proposal"],"low")
        mid = c_res["mission"]["mission_id"]

        # Dispatch proposal phase via MCP
        d_res = srv._dispatch_tool("bridge_dispatch_mission", {"mission_id": mid, "phase": "proposal", "dispatch_mode": "interactive"})
        self.assertTrue(d_res["ok"])
        self.assertEqual(len(d_res["jobs"]), 2)

        # Query progress via MCP
        p_res = srv._dispatch_tool("bridge_mission_progress", {"mission_id": mid})
        self.assertTrue(p_res["ok"])
        self.assertEqual(p_res["status"], "proposing")

        # Manage ledger & claims via MCP
        tid = c_res["mission"]["thread_id"]
        msgs = self.bus.get_thread(tid)["messages"]
        first_msg_id = msgs[0]["message_id"]
        cl_res = srv._dispatch_tool(
            "bridge_manage_claims",
            {"mission_id": mid, "action": "create", "source_message_id": first_msg_id, "claim_text": "MCP拆分结论"},
        )
        self.assertTrue(cl_res["ok"])
        ldg_res = srv._dispatch_tool(
            "bridge_manage_claims",
            {"mission_id": mid, "action": "add_ledger", "category": "disagreement", "summary": "存在实现分歧"},
        )
        self.assertTrue(ldg_res["ok"])

        # Request acceptance via MCP MUST NOT mark mission resolved
        acc_res = srv._dispatch_tool("bridge_request_acceptance", {"mission_id": mid, "summary": "已完成初审，请人工验收"})
        self.assertTrue(acc_res["ok"])
        self.assertTrue(acc_res["human_action_required"])
        self.assertNotEqual(self.bus.get_mission(mid)["status"], "resolved")

        # Adversarial P0-1 & P0-2: unrelated/non-lead MCP agent cannot cancel, dispatch, or mark claim verified/adopted
        srv_dsh = BridgeMCPServer(agent_id="dsh", db_path=str(self.bus.db_path))
        with self.assertRaises(ValueError):
            srv_dsh._dispatch_tool("bridge_cancel_mission", {"mission_id": mid})
        with self.assertRaises(ValueError):
            srv_dsh._dispatch_tool(
                "bridge_manage_claims",
                {"mission_id": mid, "action": "update", "claim_id": cl_res["claim"]["claim_id"], "status": "verified"},
            )
        srv_outsider = BridgeMCPServer(agent_id="claude-code", db_path=str(self.bus.db_path))
        with self.assertRaises(ValueError):
            srv_outsider._dispatch_tool("bridge_cancel_mission", {"mission_id": mid})
        with self.assertRaises(ValueError):
            srv_outsider._dispatch_tool("bridge_dispatch_mission", {"mission_id": mid, "phase": "proposal"})
        with self.assertRaises(ValueError):
            srv_outsider._dispatch_tool("bridge_request_acceptance", {"mission_id": mid, "summary": "越权提请"})

        # Creator (`antigravity`) CAN cancel its own MCP-created mission
        can_res = srv._dispatch_tool("bridge_cancel_mission", {"mission_id": mid, "reason": "测试结束取消"})
        self.assertTrue(can_res["ok"])
        self.assertEqual(can_res["mission"]["status"], "cancelled")
        self.assertFalse(can_res["stop_semantics"]["host_stop_confirmed"])

    def test_mission_queries_and_broadcasts_use_the_current_roster(self):
        from bridge_missions import mission_control
        creator, member, other = [BridgeMCPServer(agent_id=a, db_path=str(self.bus.db_path))
                                  for a in ("antigravity", "dsh", "claude-code")]
        created = creator._dispatch_tool("bridge_create_mission", {
            "title": "Scoped task", "goal": "Check recipient selection", "participants": ["codex", "dsh"]})
        mid, tid = (created["mission"][key] for key in ("mission_id", "thread_id"))
        creator._dispatch_tool("bridge_dispatch_mission", {"mission_id": mid, "phase": "proposal"})
        job = next(j for j in self.bus.list_jobs(mid) if j["agent"] == "dsh")
        private = self.bus.send_message(sender="user", recipient="broadcast", thread_id=tid,
                                        kind="status", body="Scoped progress")
        public = self.bus.send_message(sender="user", recipient="broadcast", kind="status", body="Group news")
        for server in (creator, member):
            self.assertTrue(server._dispatch_tool("bridge_get_mission", {"thread_id": tid})["mission"])
            self.assertTrue(server._dispatch_tool("bridge_mission_progress", {"mission_id": mid})["ok"])
            self.assertIn(private["message_id"], {m["message_id"] for m in self.bus.fetch_inbox(server.agent_id)})
        self.assertNotIn(mid, {m["mission_id"] for m in other._dispatch_tool("bridge_get_mission", {})["missions"]})
        self.assertNotIn(tid, {t["thread_id"] for t in other._dispatch_tool("bridge_list_threads", {})["threads"]})
        incoming = other._dispatch_tool("bridge_inbox", {"mark_read": True})["messages"]
        self.assertIn(public["message_id"], {m["message_id"] for m in incoming})
        self.assertNotIn(private["message_id"], {m["message_id"] for m in incoming})
        for name, args in (
            ("bridge_get_mission", {"mission_id": mid}), ("bridge_get_thread", {"thread_id": tid}),
            ("bridge_mission_progress", {"mission_id": mid}), ("bridge_query_status", {"id": job["job_id"]}),
            ("bridge_query_status", {"id": private["message_id"]}),
            ("bridge_manage_claims", {"action": "list_ledger", "mission_id": mid}),
            ("bridge_manage_claims", {"action": "list", "mission_id": mid}),
            ("bridge_manage_claims", {"action": "disagreements", "mission_id": mid}),
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                other._dispatch_tool(name, args)
        mission_control(self.bus, mid, "replace", job_id=job["job_id"], replacement=other.agent_id)
        self.assertTrue(other._dispatch_tool("bridge_get_mission", {"mission_id": mid})["mission"])
        self.assertIn(private["message_id"], {m["message_id"] for m in self.bus.fetch_inbox(other.agent_id)})
        with self.assertRaises(ValueError):
            member._dispatch_tool("bridge_get_thread", {"thread_id": tid})

    def test_gui_modularization_and_js_syntax(self) -> None:
        gui_lines = len(Path(bridge_gui.__file__).read_text(encoding="utf-8").splitlines())
        self.assertLess(gui_lines, 4400, f"bridge_gui.py should shrink after CSS/collab extraction (got {gui_lines})")
        self.assertIn(".metrics-grid", bridge_gui.HTML_PAGE)
        self.assertIn("renderEvidenceView", bridge_gui.HTML_PAGE)
        self.assertNotIn("__MESH_UI_STYLES__", bridge_gui.HTML_PAGE)

        node = shutil.which("node")
        if not node:
            self.skipTest("node not on PATH")
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", bridge_gui.HTML_PAGE, flags=re.S)
        self.assertTrue(scripts)
        for idx, code in enumerate(scripts):
            f = self.tmp_path / f"v170_script_{idx}.js"
            f.write_text(code, encoding="utf-8")
            proc = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, f"JS syntax error in script {idx}: {proc.stderr}")


if __name__ == "__main__":
    unittest.main()
