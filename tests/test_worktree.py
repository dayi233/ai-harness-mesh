"""Real-Git integration tests for v1.8.0 isolated worktrees, conflict detection, selective adoption, rollback, and unified tests."""
from __future__ import annotations

import json
import importlib.util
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
from bridge_missions import approve_charter, collect_phase_messages, mission_control
from codex_appserver_bridge import CodexAppServerBridge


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
        self._tmp = tempfile.TemporaryDirectory(dir=getattr(self, "project_parent", None))
        self.tmp_path = Path(self._tmp.name).resolve()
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

        # MCP exposes read-only `bridge_worktree_status`.
        srv = BridgeMCPServer(agent_id="codex", db_path=str(self.bus.db_path))
        listed = srv.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        tools = listed["result"]["tools"]
        self.assertEqual(len(tools), 25)
        by_name = {t["name"]: t for t in tools}
        self.assertTrue(by_name["bridge_worktree_status"]["annotations"]["readOnlyHint"])
        st_res = srv._dispatch_tool("bridge_worktree_status", {"mission_id": m["mission_id"]})
        self.assertEqual(st_res["isolation"]["isolation_mode"], "single_writer_fallback")

    def test_isolated_dispatch_requires_human_and_protects_pending_work(self):
        mid = self._create_chartered_mission([str(self.repo / "mod_a")], [str(self.repo / "mod_b")])
        mission = self.bus.get_mission(mid)
        tid = mission["thread_id"]
        def inbox(agent):
            return self.bus.fetch_inbox(agent, thread_id=tid, direct_only=True, available_only=True)
        def reply(agent):
            key = keys[agent]
            claim = self.bus.claim_delivery(agent, key)
            self.assertTrue(self.bus.confirm_delivery(agent, key, claim))
            try:
                return self.bus.send_message(sender=agent, recipient="user", kind="reply", thread_id=tid,
                                             in_reply_to=key, body=f"{agent} complete")["message_id"]
            finally:
                self.bus.release_delivery(key, claim)

        with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root):
            keys = {}
            for agent, directory in (("codex","mod_a"), ("dsh","mod_b")):
                self.assertEqual(inbox(agent), [])
                tree = mesh_worktree.provision_member_worktree(self.bus, mid, agent)
                self.assertEqual(inbox(agent), [])
                workdir = Path(tree["worktree_path"]) / directory
                opts = dict(worktree_id=tree["worktree_id"])
                msg = mesh_worktree.dispatch_member_worktree(self.bus, mid, agent, **opts)
                keys[agent] = msg["message_id"]
                with self.assertRaises(ValueError):
                    mesh_worktree.dispatch_member_worktree(self.bus, mid, agent, **opts)
                self.assertEqual(len(inbox(agent)), 1)
                request = inbox(agent)[0]
                assignment = mesh_worktree.resolve_worktree_assignment(self.bus, mission, agent, request)
                self.assertEqual(assignment["roots"], [str(workdir)])
                with self.assertRaises(ValueError):
                    mesh_worktree.resolve_worktree_assignment(self.bus, mission, agent,
                                                              dict(request, message_id="outdated"))
                if agent == "codex":
                    self.assertEqual(CodexAppServerBridge._resolve_thread_permissions(None, self.bus, tid, request),
                                     ("workspace-write", [str(workdir)], workdir))
            api = BridgeMCPServer(agent_id="codex", db_path=str(self.bus.db_path))
            view = api._dispatch_tool("bridge_worktree_status", {"mission_id":mid})
            peers = {row["agent_id"]:row for row in view["worktrees"]}
            self.assertIn("worktree_path", peers["codex"])
            self.assertNotIn("worktree_path", peers["dsh"])
            for field in ("test_summary", "applied_patch_path", "can_adopt", "preview_id"):
                self.assertNotIn(field, peers["codex"])
            self.assertFalse(view["isolation"]["repo_root"])
            receipt = reply("codex")
            with self.assertRaisesRegex(ValueError, "等待接单"):
                mission_control(self.bus, mid, "resolve", receipt=receipt)
            self.assertEqual(len(inbox("dsh")), 1)
            (self.wt_root / mid / "dsh/mod_b/result.txt").write_text("done", encoding="utf-8")
            reply("dsh")
            with self.assertRaisesRegex(ValueError, "未核对"):
                mission_control(self.bus, mid, "resolve", receipt=receipt)
            self.assertTrue(mesh_worktree.adopt_worktree(self.bus, mid, "dsh")["ok"])
            mission_control(self.bus, mid, "resolve", receipt=receipt)
            self.assertEqual(self.bus.get_mission(mid)["status"], "resolved")

    def test_failed_codex_write_reports_only_fixed_diagnostic_categories(self):
        mid = self._create_chartered_mission([str(self.repo / "mod_a")], [])
        with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root):
            wt = mesh_worktree.provision_member_worktree(self.bus, mid, "codex")
            previous = ""
            for error, label in (("未确认章程中的可写工作目录","scope_unconfirmed"),
                                 ("宿主拒绝了工具访问","tool_denied"),("主责报告写入未完成","reported_incomplete")):
                msg = mesh_worktree.dispatch_member_worktree(self.bus,mid,"codex",
                    worktree_id=wt["worktree_id"],previous_message_id=previous)
                previous = msg["message_id"]
                claim = self.bus.claim_delivery("codex",previous)
                self.assertTrue(self.bus.fail_delivery("codex",previous,claim,error+" private-example.txt"))
                row = mesh_worktree.list_mission_worktrees(self.bus,mid)["worktrees"][0]
                self.assertEqual(row["write_failure_kind"],label)
                self.assertTrue(row["can_dispatch"])
                self.assertFalse(self.bus.find_reply(previous))
            summary = bridge_gui.diagnostic_snapshot(self.bus)["codex_write_failures"]
            self.assertEqual(summary, {"scope_unconfirmed":1,"tool_denied":1,"reported_incomplete":1,
                                       "sandbox_unavailable":0,"tool_cwd_mismatch":0,"write_unverified":0,"other":0})

    def test_codex_isolated_write_requires_new_reviewable_content(self):
        mid = self._create_chartered_mission([str(self.repo / "mod_a")], [str(self.repo / "mod_b")])
        client = mock.Mock()
        with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root), \
                mock.patch.object(CodexAppServerBridge, "_load_enabled_default", return_value=False), \
                mock.patch("codex_appserver_bridge.get_shared_codex_runtime", return_value=(client, mock.Mock())):
            wt = mesh_worktree.provision_member_worktree(self.bus, mid, "codex")
            member = Path(wt["worktree_path"]) / "mod_a"
            (member / "old.txt").write_text("previous attempt")
            worker = CodexAppServerBridge(str(self.bus.db_path))
            worker._enabled = True
            worker._sync_human_guidance_once = mock.Mock()
            previous = ""
            for kind in ("sandbox_unavailable", "tool_cwd_mismatch", "write_unverified", "success"):
                msg = mesh_worktree.dispatch_member_worktree(self.bus, mid, "codex",
                    worktree_id=wt["worktree_id"], previous_message_id=previous)
                previous = msg["message_id"]
                def execute(**kw):
                    kw["on_turn_started"]("thread", "turn")
                    if kind == "success":
                        (member / "new.txt").write_text("verified")
                    return dict(status="completed", answer_text="done",
                                wrong_tool_cwd=kind == "tool_cwd_mismatch",
                                sandbox_failure="MXC 0x800706D9" if kind == "sandbox_unavailable" else "")
                client.execute_turn.side_effect = execute
                with mock.patch("codex_appserver_bridge.LOGGER.exception"):
                    worker.poll_once(self.bus)
                self.assertEqual(bool(self.bus.find_reply(previous)), kind == "success")
                if kind != "success":
                    row = mesh_worktree.list_mission_worktrees(self.bus, mid)["worktrees"][0]
                    self.assertEqual(row["write_failure_kind"], kind)
                self.assertFalse((self.repo / "mod_a/new.txt").exists())

    def test_old_or_stale_dsh_delivery_does_not_block_another_thread(self):
        with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root), \
             mock.patch.object(bridge_gui, "agent_auto_sync_enabled", return_value=True):
            mid = self._create_chartered_mission([], [str(self.repo / "mod_b")])
            tree = mesh_worktree.provision_member_worktree(self.bus, mid, "dsh")
            first = mesh_worktree.dispatch_member_worktree(self.bus, mid, "dsh", worktree_id=tree["worktree_id"])
            second = self.bus.send_message(sender="user", recipient="dsh", body="separate question")
            handler = mock.Mock(bus=self.bus, headers={"X-Mesh-Models":"separate"})
            bridge_gui.BridgeGUIHandler._handle_mesh_poll(handler, "dsh")
            delivered = handler._send_json.call_args.args[0]["messages"]
            self.assertEqual([m["message_id"] for m in delivered], [second["message_id"]])
            self.assertIn("更新 DSH", self.bus.find_delivery_failure(first["message_id"], "dsh")["body"])
            retry = mesh_worktree.dispatch_member_worktree(self.bus, mid, "dsh", worktree_id=tree["worktree_id"],
                                                          previous_message_id=first["message_id"])
            (Path(tree["worktree_path"]) / "mod_b").rename(Path(tree["worktree_path"]) / "renamed")
            handler.headers["X-Mesh-Worktree"] = "1"
            bridge_gui.BridgeGUIHandler._handle_mesh_poll(handler, "dsh")
            delivered = handler._send_json.call_args.args[0]["messages"]
            self.assertEqual([m["message_id"] for m in delivered], [second["message_id"]])
            self.assertTrue(self.bus.find_delivery_failure(retry["message_id"], "dsh"))

    def test_commit_staging_unicode_and_reviewed_preview(self):
        mid = self._create_chartered_mission([str(self.repo / "mod_a")], [])
        with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root):
            tree = mesh_worktree.provision_member_worktree(self.bus, mid, "codex")
            checkout = Path(tree["worktree_path"])
            def preview():
                return mesh_worktree.list_mission_worktrees(self.bus, mid, include_diff=True)["worktrees"][0]
            (checkout / "mod_a/a.py").write_text("VAL_A = 22\n", encoding="utf-8")
            _git(checkout, "commit", "-am", "member work")
            self.assertTrue(preview()["can_adopt"])
            (checkout / "mod_a/.gitignore").write_text("*.log\n", encoding="utf-8")
            staged = checkout / "mod_a/kept.log"
            staged.write_text("staged\n", encoding="utf-8")
            _git(checkout, "add", "-f", "mod_a/kept.log")
            original_index = subprocess.check_output(["git","-C",str(checkout),"ls-files","-s","-z"])
            new_name = "mod_a/新 文件.txt"
            (checkout / new_name).write_text("初稿\n", encoding="utf-8")
            before = preview()
            self.assertIn(new_name, [x["file"] for x in before["changed_files"]])
            self.assertIn("mod_a/kept.log", [x["file"] for x in before["changed_files"]])
            command = f'"{sys.executable}" -m unittest test_sample'
            run = mesh_worktree.run_worktree_tests(self.bus, mid, command=command, target="codex")
            self.assertTrue(run["passed"])
            (checkout / new_name).write_text("终稿\n", encoding="utf-8")
            after = preview()
            self.assertEqual(after["test_status"], "stale")
            self.assertNotEqual(before["preview_id"], after["preview_id"])
            with self.assertRaisesRegex(ValueError, "变化"):
                mesh_worktree.adopt_worktree(self.bus, mid, "codex", preview_id=before["preview_id"])
            self.assertFalse((self.repo / new_name).exists())
            self.assertEqual(original_index, subprocess.check_output(["git","-C",str(checkout),"ls-files","-s","-z"]))
            adopted = mesh_worktree.adopt_worktree(self.bus, mid, "codex", preview_id=after["preview_id"])
            self.assertTrue(adopted["ok"])
            self.assertEqual((self.repo / new_name).read_text(encoding="utf-8"), "终稿\n")
            self.assertIn("22", (self.repo / "mod_a/a.py").read_text())
            with self.assertRaises(ValueError):
                mesh_worktree.provision_member_worktree(self.bus, mid, "codex")
            self.assertTrue(mesh_worktree.rollback_worktree(self.bus, mid, "codex")["ok"])
            self.assertFalse((self.repo / new_name).exists())
            self.assertFalse((self.repo / "mod_a/kept.log").exists())

    def test_manual_lead_retry_stays_read_only_and_hides_verification_snapshot(self):
        ro = self.tmp_path / "ref"
        ro.mkdir()
        (ro / "local-reference.txt").write_text("sample")
        mission = self.bus.create_mission(title="Manual reviewer", participants=["antigravity", "dsh"],
            brief={"goal": "Review", "workdir": str(self.repo),
                   "mounts": [{"path": str(self.repo), "mode": "RW"}, {"path": str(ro), "mode": "RO"}]})
        mid = mission["mission_id"]
        grant = str(self.repo / "mod_a")
        approved = approve_charter(self.bus, mid, lead="antigravity", queue_if_sync_only=True, members=[
            {"agent": "antigravity", "role": "Reviewer", "allowed_write_paths": [grant]},
            {"agent": "dsh", "role": "Dev", "allowed_write_paths": [str(self.repo / "mod_b")]}])
        first = approved["charter_message"]
        self.assertIn("本指令只读", approved["kickoff_prompt"])
        self.assertIn("主项目禁止写入", first["body"])
        self.assertNotIn("写入权限: " + grant, first["body"])
        self.assertFalse(first["allowed_write_paths"])
        peer = BridgeMCPServer(agent_id="dsh", db_path=str(self.bus.db_path))
        for query in ({"mission_id": mid}, {}):
            result = peer._dispatch_tool("bridge_get_mission", query)
            self.assertNotIn("ro_baseline", json.dumps(result))
            self.assertNotIn("local-reference.txt", json.dumps(result))
        self.assertTrue(self.bus.get_mission(mid)["charter"]["ro_baseline"])
        key = first["message_id"]
        cid = self.bus.claim_delivery("antigravity", key)
        self.assertTrue(self.bus.fail_delivery("antigravity", key, cid, "Temporary failure"))
        mission_control(self.bus, mid, "retry-handoff", job_id=key, queue_if_sync_only=True)
        new = self.bus.fetch_inbox("antigravity", thread_id=mission["thread_id"], direct_only=True)
        self.assertEqual(len(new), 1)
        self.assertNotEqual(new[0]["message_id"], key)
        self.assertFalse(new[0]["allowed_write_paths"])

    def test_resign_revokes_old_grant_and_receipt(self):
        mid = self._create_chartered_mission([str(self.repo / "mod_a")], [str(self.repo / "mod_b")])
        with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root):
            tree = mesh_worktree.provision_member_worktree(self.bus, mid, "codex")
            task = mesh_worktree.dispatch_member_worktree(self.bus, mid, "codex", worktree_id=tree["worktree_id"])
            m = self.bus.get_mission(mid)
            self.bus.send_message(sender="codex", recipient="user", kind="reply", thread_id=m["thread_id"],
                                  in_reply_to=task["message_id"], body="first attempt")
            self.assertTrue(collect_phase_messages(self.bus, m)["receipt_id"])
            (Path(tree["worktree_path"]) / "mod_a/wip").write_text("private draft")
            approve_charter(self.bus, mid, lead="codex", members=m["charter"]["members"], notes="new terms")
            self.assertIsNone(collect_phase_messages(self.bus, self.bus.get_mission(mid))["receipt_id"])
            approve_charter(self.bus, mid, lead="codex", members=[
                dict(agent="codex", role="reviewer", allowed_write_paths=[]),
                dict(agent="dsh", role="dev", allowed_write_paths=[str(self.repo / "mod_b")])])
            with self.assertRaises(ValueError):
                mesh_worktree.adopt_worktree(self.bus, mid, "codex")
            self.assertFalse((self.repo / "mod_a/wip").exists())

    def test_cleanup_preserves_a_locked_checkout_and_unrelated_branch(self):
        mid = self._create_chartered_mission([str(self.repo / "mod_a")], [])
        with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root):
            tree = mesh_worktree.provision_member_worktree(self.bus, mid, "codex")
            folder = Path(tree["worktree_path"])
            marker = folder / "mod_a/wip"
            marker.write_text("keep")
            _git(self.repo, "worktree", "lock", str(folder))
            with self.assertRaises(ValueError):
                mesh_worktree.discard_worktree(self.bus, mid, "codex")
            self.assertEqual(marker.read_text(), "keep")
            _git(self.repo, "worktree", "unlock", str(folder))
            _git(folder, "checkout", "-b", "other")
            with self.assertRaisesRegex(ValueError, "分支"):
                mesh_worktree.discard_worktree(self.bus, mid, "codex")
            self.assertEqual(marker.read_text(), "keep")

    def test_unittest_evidence(self):
        mid = self._create_chartered_mission([str(self.repo / "mod_a")], [str(self.repo / "mod_b")])
        with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root):
            wt = mesh_worktree.provision_member_worktree(self.bus, mid, "codex")
            fixture = Path(wt["worktree_path"]) / "mod_a" / "test_result.py"
            fixture.write_text(
                "import unittest\n"
                "class Cases(unittest.TestCase):\n"
                "    @unittest.skip('unavailable')\n"
                "    def test_skip(self): pass\n"
                "    def test_run(self): print('Ran 0 tests in 0.000s')\n",
                encoding="utf-8",
            )
            for args, expected in [
                ("--help", False),
                ("discover -s mod_a -p missing*.py", False),
                ("mod_a.test_result.Cases.test_skip", False),
                ("-q mod_a.test_result", True),
            ]:
                with self.subTest(args=args):
                    result = mesh_worktree.run_worktree_tests(
                        self.bus, mid, target="codex", command=f'"{sys.executable}" -m unittest {args}'
                    )
                    self.assertEqual(result["passed"], expected, result["output"][:180])
                    saved = mesh_worktree._get_worktree_row(self.bus, mid, "codex")
                    self.assertEqual(saved["test_status"], "passed" if expected else "failed")
                    if not expected:
                        self.assertIn("未通过", saved["test_summary"])

    def test_pytest_evidence_requires_real_passes(self):
        check = mesh_worktree._pytest_issue
        passed = "=== \x1b[32m1 passed\x1b[0m, 2 skipped, 3 warnings in 0.81s ===\n"
        self.assertEqual(check(["-q"], passed), "")
        self.assertEqual(check([], "9 passed in 3640.00s (1:00:40)"), "")
        for flag in ("--co","--collect-only","--fixtures","--setup-only","--help","--version"):
            self.assertTrue(check([flag], passed))
        for output in ("2 skipped in 0.06s", "1 xpassed in 0.12s", "", passed+"no tests ran in 0.0s"):
            self.assertTrue(check([], output))

    @unittest.skipUnless(importlib.util.find_spec("pytest"), "Install pytest to exercise the real test runner")
    def test_pytest_real_discovery_skip_and_success(self):
        mid = self._create_chartered_mission([str(self.repo / "mod_a")], [str(self.repo / "mod_b")])
        (self.repo/"test_result.py").write_text(
            "import pytest\n@pytest.mark.skip(reason='no hardware')\ndef test_skip(): pass\n"
            "def test_real(): assert 2+2 == 4\n", encoding="utf8")
        with mock.patch.dict("os.environ", {"PYTEST_DISABLE_PLUGIN_AUTOLOAD":"1","PYTEST_ADDOPTS":""}):
            for flags, expected in [("--co test_result.py",False),("--help",False),
                                    ("test_result.py::test_skip",False),("test_result.py",True)]:
                with self.subTest(flags=flags):
                    result = mesh_worktree.run_worktree_tests(self.bus,mid,
                        command=f'"{sys.executable}" -m pytest -q -p no:cacheprovider {flags}')
                    self.assertEqual(result["passed"],expected,result["output"][-200:])
                    self.assertEqual(result["test_status"],"passed" if expected else "failed")

    def test_main_result_expires_and_mixed_baselines_are_not_provisioned(self):
        mid = self._create_chartered_mission([str(self.repo / "mod_a")], [str(self.repo / "mod_b")])
        with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root):
            mesh_worktree.provision_member_worktree(self.bus, mid, "codex")
            file = self.repo / "mod_b/b.py"
            file.write_text("VAL_B = 22\n")
            command = f'"{sys.executable}" -m unittest test_sample'
            test = mesh_worktree.run_worktree_tests(self.bus, mid, command=command)
            self.assertTrue(test["passed"] and test["preview_id"])
            file.write_text("VAL_B = 23\n")
            state = mesh_worktree.list_mission_worktrees(self.bus, mid, check_main=True)
            self.assertNotEqual(test["preview_id"], state["main_preview_id"])
            _git(self.repo, "commit", "-am", "new base")
            with self.assertRaisesRegex(ValueError, "基线"):
                mesh_worktree.provision_member_worktree(self.bus, mid, "dsh")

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

                st, ad = req("POST", f"/api/missions/{mid}/worktrees/codex/adopt",
                             {"preview_id": lst["worktrees"][0]["preview_id"]})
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

    def test_failed_dispatch_partial_changes_cannot_be_adopted(self) -> None:
        mid = self._create_chartered_mission([str(self.repo / "mod_a")], [])
        with mock.patch.object(mesh_worktree, "WORKTREE_ROOT", self.wt_root):
            wt = mesh_worktree.provision_member_worktree(self.bus, mid, "codex")
            sent = mesh_worktree.dispatch_member_worktree(self.bus, mid, "codex", worktree_id=wt["worktree_id"])
            # Simulate partial file written before the client exited/failed
            (Path(wt["worktree_path"]) / "mod_a" / "partial.py").write_text("HALF = 1\n", encoding="utf-8")
            self.bus.send_message(
                sender="codex",
                recipient="user",
                kind="status",
                subject="[codex 执行失败]",
                body="Simulated interrupted turn",
                thread_id=self.bus.get_mission(mid)["thread_id"],
                in_reply_to=sent["message_id"],
                authorization_source="test failure",
            )
            listed = mesh_worktree.list_mission_worktrees(self.bus, mid, include_diff=True)
            row = listed["worktrees"][0]
            self.assertEqual(row["dispatch_state"], "failed")
            self.assertTrue(row["has_changes"])
            self.assertFalse(row["can_adopt"])
            with self.assertRaisesRegex(ValueError, "半成品"):
                mesh_worktree.adopt_worktree(self.bus, mid, "codex", preview_id=row["preview_id"])
            self.assertFalse((self.repo / "mod_a" / "partial.py").exists())
            mesh_worktree.discard_worktree(self.bus, mid, "codex", final_status="abandoned")
            self.assertFalse(Path(wt["worktree_path"]).exists())


if __name__ == "__main__":
    unittest.main()
