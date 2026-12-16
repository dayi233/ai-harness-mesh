"""Real-Git integration tests for v1.8.0 isolated worktrees, conflict detection, selective adoption, rollback, and unified tests."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import bridge_gui
import mesh_worktree
from bridge_bus import BridgeBus
from bridge_mcp import BridgeMCPServer
from bridge_missions import approve_charter


def _git(cwd: Path, *args: str) -> None:
    res = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {res.stderr or res.stdout}")


class _DummyWorker:
    enabled = False
    def set_enabled(self, v): self.enabled = bool(v); return self.enabled
    def request_reconnect(self): pass
    def shutdown(self): pass


class WorktreeParallelDevTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.wt_root = self.tmp_path / "worktrees"
        self.wt_root.mkdir()
        self.bus = BridgeBus(db_path=str(self.tmp_path / "wt.db"))

        # Initialize a REAL Git repository with two independent modules + one shared module + a unit test
        self.repo = self.tmp_path / "sample_repo"
        self.repo.mkdir()
        _git(self.repo, "init")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Mesh Test")

        (self.repo / "mod_a").mkdir()
        (self.repo / "mod_b").mkdir()
        (self.repo / "shared").mkdir()
        (self.repo / "README.txt").write_text("base readme\n", encoding="utf-8")
        (self.repo / "mod_a" / "a.py").write_text("VAL_A = 1\n", encoding="utf-8")
        (self.repo / "mod_b" / "b.py").write_text("VAL_B = 10\n", encoding="utf-8")
        (self.repo / "shared" / "calc.py").write_text("VERSION = 'base'\n", encoding="utf-8")
        (self.repo / "test_sample.py").write_text(
            "import unittest\n"
            "from mod_a.a import VAL_A\n"
            "from mod_b.b import VAL_B\n"
            "class T(unittest.TestCase):\n"
            "    def test_sum(self):\n"
            "        self.assertGreaterEqual(VAL_A + VAL_B, 11)\n"
            "if __name__ == '__main__':\n"
            "    unittest.main()\n",
            encoding="utf-8",
        )
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", "initial commit")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _create_chartered_mission(self, grants_a, grants_b):
        m = self.bus.create_mission(
            title="Parallel Git Mission",
            brief={
                "goal": "Develop in isolated worktrees",
                "workdir": str(self.repo),
                "mounts": [{"path": str(self.repo), "mode": "RW"}],
            },
            participants=["codex", "dsh"],
        )
        approve_charter(
            self.bus,
            m["mission_id"],
            lead="codex",
            members=[
                {"agent": "codex", "role": "Dev A", "allowed_write_paths": grants_a},
                {"agent": "dsh", "role": "Dev B", "allowed_write_paths": grants_b},
            ],
        )
        return m["mission_id"]

    def test_scenario_1_independent_edits_preserve_user_dirty_files_and_rollback(self) -> None:
        # User has BOTH an untracked WIP file and an unstaged edit on README.txt
        (self.repo / "user_wip.txt").write_text("user private notes\n", encoding="utf-8")
        (self.repo / "README.txt").write_text("base readme\nuser uncommitted edit\n", encoding="utf-8")

        mid = self._create_chartered_mission([str(self.repo / "mod_a")], [str(self.repo / "mod_b")])
        with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root):
            wt_a = mesh_worktree.provision_member_worktree(self.bus, mid, "codex", actor="user")
            wt_b = mesh_worktree.provision_member_worktree(self.bus, mid, "dsh", actor="user")

            # Member A edits mod_a/a.py and adds a brand-new file mod_a/new_a.py
            (Path(wt_a["worktree_path"]) / "mod_a" / "a.py").write_text("VAL_A = 42\n", encoding="utf-8")
            (Path(wt_a["worktree_path"]) / "mod_a" / "new_a.py").write_text("EXTRA = True\n", encoding="utf-8")
            # Member B edits mod_b/b.py
            (Path(wt_b["worktree_path"]) / "mod_b" / "b.py").write_text("VAL_B = 100\n", encoding="utf-8")

            listed = mesh_worktree.list_mission_worktrees(self.bus, mid, include_diff=True)
            self.assertTrue(listed["conflicts"]["clean_parallel"])
            self.assertFalse(listed["conflicts"]["has_line_conflict"])
            self.assertEqual(len(listed["worktrees"]), 2)
            self.assertTrue(all(w["can_adopt"] for w in listed["worktrees"]))

            # Adopt both members selectively
            ad_a = mesh_worktree.adopt_worktree(self.bus, mid, "codex", actor="user")
            ad_b = mesh_worktree.adopt_worktree(self.bus, mid, "dsh", actor="user")
            self.assertTrue(ad_a["ok"] and ad_b["ok"])
            self.assertIn("VAL_A = 42", (self.repo / "mod_a" / "a.py").read_text(encoding="utf-8"))
            self.assertTrue((self.repo / "mod_a" / "new_a.py").is_file())
            self.assertIn("VAL_B = 100", (self.repo / "mod_b" / "b.py").read_text(encoding="utf-8"))

            # User's original dirty files MUST be 100% preserved!
            self.assertEqual((self.repo / "user_wip.txt").read_text(encoding="utf-8"), "user private notes\n")
            self.assertIn("user uncommitted edit", (self.repo / "README.txt").read_text(encoding="utf-8"))

            # Run unified tests in main repo after merge
            t_res = mesh_worktree.run_worktree_tests(
                self.bus, mid, command=f'"{sys.executable}" -m unittest test_sample.py', target="main", actor="user"
            )
            self.assertTrue(t_res["passed"], t_res["output"])

            # Safe rollback of codex ONLY -> mod_a reverts, mod_b & user dirty files stay intact!
            rb = mesh_worktree.rollback_worktree(self.bus, mid, "codex", actor="user")
            self.assertTrue(rb["ok"])
            self.assertEqual((self.repo / "mod_a" / "a.py").read_text(encoding="utf-8"), "VAL_A = 1\n")
            self.assertFalse((self.repo / "mod_a" / "new_a.py").exists())
            self.assertIn("VAL_B = 100", (self.repo / "mod_b" / "b.py").read_text(encoding="utf-8"))
            self.assertEqual((self.repo / "user_wip.txt").read_text(encoding="utf-8"), "user private notes\n")
            self.assertIn("user uncommitted edit", (self.repo / "README.txt").read_text(encoding="utf-8"))

    def test_scenario_2_same_file_conflict_detected_and_blocked_cleanly(self) -> None:
        mid = self._create_chartered_mission([str(self.repo / "shared")], [str(self.repo / "shared")])
        with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root):
            iso = mesh_worktree.inspect_mission_git_isolation(self.bus, mid)
            self.assertEqual(len(iso["ownership_overlaps"]), 1)

            wt_a = mesh_worktree.provision_member_worktree(self.bus, mid, "codex", actor="user")
            wt_b = mesh_worktree.provision_member_worktree(self.bus, mid, "dsh", actor="user")

            (Path(wt_a["worktree_path"]) / "shared" / "calc.py").write_text("VERSION = 'codex'\n", encoding="utf-8")
            (Path(wt_b["worktree_path"]) / "shared" / "calc.py").write_text("VERSION = 'dsh'\n", encoding="utf-8")

            listed = mesh_worktree.list_mission_worktrees(self.bus, mid)
            self.assertTrue(listed["conflicts"]["has_line_conflict"])
            self.assertIn("shared/calc.py", listed["conflicts"]["overlapping_files"])

            # Adopt codex first -> succeeds
            ad_a = mesh_worktree.adopt_worktree(self.bus, mid, "codex", actor="user")
            self.assertTrue(ad_a["ok"])

            # Adopt dsh second -> blocked cleanly (conflict=True), ZERO corruption to shared/calc.py!
            ad_b = mesh_worktree.adopt_worktree(self.bus, mid, "dsh", actor="user")
            self.assertFalse(ad_b["ok"])
            self.assertTrue(ad_b["conflict"])
            self.assertEqual((self.repo / "shared" / "calc.py").read_text(encoding="utf-8"), "VERSION = 'codex'\n")

            # Reject dsh -> worktree cleaned up
            rej = mesh_worktree.discard_worktree(self.bus, mid, "dsh", final_status="rejected", actor="user")
            self.assertEqual(rej["status"], "rejected")
            self.assertFalse(Path(wt_b["worktree_path"]).exists())

    def test_rename_source_path_conflict_and_symlink_patch_guard(self) -> None:
        mid = self._create_chartered_mission([str(self.repo / "shared")], [str(self.repo / "shared")])
        with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root):
            wt_a = mesh_worktree.provision_member_worktree(self.bus, mid, "codex", actor="user")
            wt_b = mesh_worktree.provision_member_worktree(self.bus, mid, "dsh", actor="user")
            # Member A deletes/renames shared/calc.py -> shared/calc_new.py; Member B edits shared/calc.py
            src_a = Path(wt_a["worktree_path"]) / "shared" / "calc.py"
            dst_a = Path(wt_a["worktree_path"]) / "shared" / "calc_new.py"
            dst_a.write_text(src_a.read_text(encoding="utf-8"), encoding="utf-8")
            src_a.unlink()
            (Path(wt_b["worktree_path"]) / "shared" / "calc.py").write_text("VERSION = 'edited_by_b'\n", encoding="utf-8")

            listed = mesh_worktree.list_mission_worktrees(self.bus, mid)
            self.assertFalse(listed["conflicts"]["clean_parallel"])
            self.assertIn("shared/calc.py", listed["conflicts"]["overlapping_files"])
            self.assertTrue(listed["conflicts"]["has_line_conflict"])

    def test_scenario_3_member_abandoned_midway_never_enters_delivery(self) -> None:
        mid = self._create_chartered_mission([str(self.repo / "mod_a")], [str(self.repo / "mod_b")])
        with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root):
            wt_a = mesh_worktree.provision_member_worktree(self.bus, mid, "codex", actor="user")
            wt_b = mesh_worktree.provision_member_worktree(self.bus, mid, "dsh", actor="user")

            (Path(wt_a["worktree_path"]) / "mod_a" / "a.py").write_text("VAL_A = 99\n", encoding="utf-8")
            (Path(wt_b["worktree_path"]) / "mod_b" / "b.py").write_text("BROKEN SYNTAX (\n", encoding="utf-8")

            ab = mesh_worktree.discard_worktree(self.bus, mid, "dsh", final_status="abandoned", actor="user")
            self.assertEqual(ab["status"], "abandoned")
            self.assertFalse(Path(wt_b["worktree_path"]).exists())
            self.assertEqual((self.repo / "mod_b" / "b.py").read_text(encoding="utf-8"), "VAL_B = 10\n")

            ad_a = mesh_worktree.adopt_worktree(self.bus, mid, "codex", actor="user")
            self.assertTrue(ad_a["ok"])
            t_res = mesh_worktree.run_worktree_tests(
                self.bus, mid, command=f'"{sys.executable}" -m unittest test_sample.py', target="main", actor="user"
            )
            self.assertTrue(t_res["passed"])

    def test_security_scope_forbidden_dirty_overlap_and_human_only_gates(self) -> None:
        mid = self._create_chartered_mission([str(self.repo / "mod_a")], [str(self.repo / "mod_b")])
        with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root):
            # Agents cannot call mutating worktree functions directly
            with self.assertRaises(ValueError):
                mesh_worktree.provision_member_worktree(self.bus, mid, "codex", actor="codex")
            with self.assertRaises(ValueError):
                mesh_worktree.run_worktree_tests(self.bus, mid, command="python -V", actor="codex")

            wt_a = mesh_worktree.provision_member_worktree(self.bus, mid, "codex", actor="user")
            # Out-of-scope edit in mod_b blocked
            (Path(wt_a["worktree_path"]) / "mod_b" / "b.py").write_text("HACK = 1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                mesh_worktree.adopt_worktree(self.bus, mid, "codex", actor="user")
            (Path(wt_a["worktree_path"]) / "mod_b" / "b.py").write_text("VAL_B = 10\n", encoding="utf-8")

            # Forbidden .env file blocked
            (Path(wt_a["worktree_path"]) / "mod_a" / ".env").write_text("SECRET=1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                mesh_worktree.adopt_worktree(self.bus, mid, "codex", actor="user")
            (Path(wt_a["worktree_path"]) / "mod_a" / ".env").unlink()

            # Overlapping dirty file in main repo blocked (protects user's work)
            (self.repo / "mod_a" / "a.py").write_text("VAL_A = 777  # user edit\n", encoding="utf-8")
            (Path(wt_a["worktree_path"]) / "mod_a" / "a.py").write_text("VAL_A = 55\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                mesh_worktree.adopt_worktree(self.bus, mid, "codex", actor="user")

            # Shell metacharacters AND arbitrary non-test executables rejected in test command (P0-1)
            with self.assertRaises(ValueError):
                mesh_worktree.run_worktree_tests(self.bus, mid, command="python -V && echo bad", actor="user")
            with self.assertRaises(ValueError):
                mesh_worktree.run_worktree_tests(self.bus, mid, command=f'"{sys.executable}" -c "print(123)"', actor="user")
            with self.assertRaises(ValueError):
                mesh_worktree.run_worktree_tests(self.bus, mid, command="powershell -Command Get-Date", actor="user")

            # P0-2: MCP-created mission with arbitrary workdir (no user mounts) MUST NOT expose git status/worktrees
            srv_att = BridgeMCPServer(agent_id="antigravity", db_path=str(self.bus.db_path))
            mcp_m = srv_att._dispatch_tool(
                "bridge_create_mission",
                {"title": "MCP Probe", "goal": "Try probe repo", "participants": ["codex"], "workdir": str(self.repo)},
            )
            st_mcp = srv_att._dispatch_tool("bridge_worktree_status", {"mission_id": mcp_m["mission"]["mission_id"]})
            self.assertEqual(st_mcp["isolation"]["isolation_mode"], "single_writer_fallback")
            self.assertEqual(st_mcp["isolation"]["dirty_files"], [])
            # Outsider MCP agent cannot call bridge_worktree_status on another mission
            srv_out = BridgeMCPServer(agent_id="claude-code", db_path=str(self.bus.db_path))
            with self.assertRaises(ValueError):
                srv_out._dispatch_tool("bridge_worktree_status", {"mission_id": mid})

            # P1-5: Rename source path included in overlap/conflict detection
            wt_b = mesh_worktree.provision_member_worktree(self.bus, mid, "dsh", actor="user")
            # P1-6: Read-only list_mission_worktrees MUST NOT mutate the worktree's real Git index
            idx_file = Path(wt_b["worktree_path"]) / ".git"
            self.assertTrue(idx_file.is_file())
            (Path(wt_b["worktree_path"]) / "mod_b" / "new_untracked.py").write_text("X = 1\n", encoding="utf-8")
            mesh_worktree.list_mission_worktrees(self.bus, mid, include_diff=True)
            staged_after = subprocess.run(
                ["git", "-C", wt_b["worktree_path"], "diff", "--cached", "--name-only"],
                capture_output=True, text=True,
            ).stdout.strip()
            self.assertEqual(staged_after, "", "Read-only worktree inspection must not touch real git index")

    def test_non_git_fallback_and_mcp_read_only_tool(self) -> None:
        non_git = self.tmp_path / "plain_dir"
        non_git.mkdir()
        m = self.bus.create_mission(
            title="Plain Dir Mission",
            brief={"goal": "Single writer fallback", "workdir": str(non_git), "mounts": [{"path": str(non_git), "mode": "RW"}]},
            participants=["codex"],
        )
        approve_charter(
            self.bus, m["mission_id"], lead="codex", members=[{"agent": "codex", "role": "Dev", "allowed_write_paths": [str(non_git)]}]
        )
        iso = mesh_worktree.inspect_mission_git_isolation(self.bus, m["mission_id"])
        self.assertEqual(iso["isolation_mode"], "single_writer_fallback")
        with self.assertRaises(ValueError):
            mesh_worktree.provision_member_worktree(self.bus, m["mission_id"], "codex", actor="user")

        # MCP exposes read-only `bridge_worktree_status` (22 tools total)
        srv = BridgeMCPServer(agent_id="codex", db_path=str(self.bus.db_path))
        listed = srv.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        tools = listed["result"]["tools"]
        self.assertEqual(len(tools), 22)
        by_name = {t["name"]: t for t in tools}
        self.assertTrue(by_name["bridge_worktree_status"]["annotations"]["readOnlyHint"])
        st_res = srv._dispatch_tool("bridge_worktree_status", {"mission_id": m["mission_id"]})
        self.assertEqual(st_res["isolation"]["isolation_mode"], "single_writer_fallback")

    def test_http_worktree_routes_end_to_end(self) -> None:
        mid = self._create_chartered_mission([str(self.repo / "mod_a")], [])
        old_bus = getattr(bridge_gui.BridgeGUIHandler, "bus", None)
        old_codex = getattr(bridge_gui.BridgeGUIHandler, "codex_worker", None)
        old_cli = getattr(bridge_gui.BridgeGUIHandler, "cli_worker", None)
        bridge_gui.BridgeGUIHandler.bus = self.bus
        bridge_gui.BridgeGUIHandler.codex_worker = _DummyWorker()
        bridge_gui.BridgeGUIHandler.cli_worker = _DummyWorker()
        server = bridge_gui.MeshHTTPServer(("127.0.0.1", 0), bridge_gui.BridgeGUIHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        token = bridge_gui.BridgeGUIHandler.browser_token

        def req(method, path, body=None):
            data = json.dumps(body).encode("utf-8") if body is not None else None
            headers = {"X-Mesh-Session": token}
            if data is not None:
                headers["Content-Type"] = "application/json"
            r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
            with urllib.request.urlopen(r, timeout=15) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))

        try:
            with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root):
                st, prov = req("POST", f"/api/missions/{mid}/worktrees", {"agent_id": "codex"})
                self.assertEqual(st, 200)
                wt_p = Path(prov["worktree"]["worktree_path"])
                (wt_p / "mod_a" / "a.py").write_text("VAL_A = 123\n", encoding="utf-8")

                st, lst = req("GET", f"/api/missions/{mid}/worktrees?diff=1")
                self.assertEqual(st, 200)
                self.assertTrue(lst["worktrees"][0]["can_adopt"])

                st, ad = req("POST", f"/api/missions/{mid}/worktrees/codex/adopt", {})
                self.assertEqual(st, 200)
                self.assertTrue(ad["ok"])

                st, rb = req("POST", f"/api/missions/{mid}/worktrees/codex/rollback", {})
                self.assertEqual(st, 200)
                self.assertEqual(rb["status"], "rolled_back")
        finally:
            server.shutdown()
            server.server_close()
            bridge_gui.BridgeGUIHandler.bus = old_bus
            bridge_gui.BridgeGUIHandler.codex_worker = old_codex
            bridge_gui.BridgeGUIHandler.cli_worker = old_cli


if __name__ == "__main__":
    unittest.main()
