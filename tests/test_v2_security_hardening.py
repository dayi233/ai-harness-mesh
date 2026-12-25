"""Permanent regression tests for v2.0.0 Security Hardening (SEC-1..SEC-9) and Everyday Dispatch Fixes (ENG-1..ENG-9)."""
from __future__ import annotations

import json
import os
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

import bridge_gui
import bridge_missions
import cli_stream_bridge
import codex_appserver_bridge
import mesh_orchestrator
import mesh_readiness
import mesh_workspace
import mesh_worktree
from bridge_bus import BridgeBus, check_compliance_and_secrets
from bridge_mcp import BridgeMCPServer
from mesh_gui_services import validate_config_overrides


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class V2SecurityAndEngineeringHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="mesh-v2-hard-")
        self.root = Path(self._tmp.name)
        self.db = self.root / "hard.db"
        self.bus = BridgeBus(str(self.db))
        for ag in ("antigravity", "codex", "dsh"):
            self.bus.touch_presence(ag, status="listening", note=f"{ag}-ok")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _ready_patch(self):
        return patch.multiple(
            mesh_readiness,
            plugin_preflight=lambda _c: {a: {"status": "ok"} for a in ("codex", "dsh", "antigravity")},
            agent_auto_sync_enabled=lambda *_a, **_k: True,
            agy_dispatch_enabled=lambda: True,
            agy_link_blocked=lambda *_a: False,
        )

    def test_sec1_unauthenticated_root_never_leaks_session_token_and_bootstrap_sets_httponly_cookie(self) -> None:
        old_bus = getattr(bridge_gui.BridgeGUIHandler, "bus", None)
        old_cx = getattr(bridge_gui.BridgeGUIHandler, "codex_worker", None)
        old_cli = getattr(bridge_gui.BridgeGUIHandler, "cli_worker", None)
        bridge_gui.BridgeGUIHandler.bus = self.bus
        bridge_gui.BridgeGUIHandler.codex_worker = SimpleNamespace(enabled=False, request_reconnect=lambda: None)
        bridge_gui.BridgeGUIHandler.cli_worker = SimpleNamespace(enabled=False)
        server = bridge_gui.MeshHTTPServer(("127.0.0.1", 0), bridge_gui.BridgeGUIHandler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        tok = bridge_gui.BridgeGUIHandler.browser_token
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
                html = resp.read().decode("utf-8")
            self.assertNotIn(tok, html, "Unauthenticated GET / must NEVER embed browser_token")

            opener = urllib.request.build_opener(_NoRedirect())
            with self.assertRaises(urllib.error.HTTPError) as redir:
                opener.open(f"http://127.0.0.1:{port}/?bootstrap={tok}", timeout=5)
            self.assertEqual(redir.exception.code, 302)
            set_cookie = redir.exception.headers.get("Set-Cookie", "")
            self.assertIn("HttpOnly", set_cookie)
            self.assertIn("SameSite=Strict", set_cookie)

            # /api/health must expose install_root_sha256 instead of plaintext install_root/username
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as hresp:
                hdata = json.loads(hresp.read().decode("utf-8"))
            self.assertNotIn("install_root", hdata)
            self.assertRegex(hdata.get("install_root_sha256", ""), r"^[0-9a-f]{64}$")

            # Re-registering existing agent 'dsh' must be rejected (no Bearer token harvesting)
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/agents",
                data=json.dumps({"agent_id": "dsh", "display_name": "DSH"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Mesh-Session": tok},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as err_ag:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(err_ag.exception.code, 400)

            # Arbitrary executable override (e.g., python.exe as codex_exe) must be rejected
            with self.assertRaises(ValueError):
                validate_config_overrides({"codex_exe": sys.executable})
        finally:
            server.shutdown()
            server.server_close()
            bridge_gui.BridgeGUIHandler.bus = old_bus
            bridge_gui.BridgeGUIHandler.codex_worker = old_cx
            bridge_gui.BridgeGUIHandler.cli_worker = old_cli

    def test_sec2_sec3_sec5_sec7_sec8_mcp_and_bus_trust_boundaries(self) -> None:
        mcp_dsh = BridgeMCPServer("dsh", db_path=str(self.db))
        mcp_codex = BridgeMCPServer("codex", db_path=str(self.db))

        # SEC-2: Path traversal via thread_id blocked
        with self.assertRaisesRegex(ValueError, "Invalid thread_id"):
            mcp_dsh._dispatch_tool("bridge_delegate_headless", {
                "target_harness": "codex",
                "question": "probe",
                "authorization_source": "test",
                "thread_id": str(self.root / "escape"),
                "execute": False,
            })

        # SEC-3: Cross-mission injection via in_reply_to without thread_id blocked
        priv_m = self.bus.create_mission(title="Priv", brief={"goal": "G"}, participants=["codex", "antigravity"])
        priv_msg = self.bus.send_message(sender="user", recipient="codex", kind="proposal", thread_id=priv_m["thread_id"], body="Secret")
        with self.assertRaisesRegex(ValueError, "无权"):
            mcp_dsh._dispatch_tool("bridge_send_message", {
                "recipient": "codex",
                "kind": "proposal",
                "in_reply_to": priv_msg["message_id"],
                "body": "Injected",
            })

        # SEC-5: Self-verification and agent 'integrated' marking blocked
        own = self.bus.send_message(sender="dsh", recipient="codex", kind="reply", body="Draft")
        with self.assertRaisesRegex(ValueError, "禁止自证核验"):
            mcp_dsh._dispatch_tool("bridge_mark_review", {"message_id": own["message_id"], "review_status": "verified"})
        with self.assertRaisesRegex(ValueError, "仅允许人类"):
            mcp_codex._dispatch_tool("bridge_mark_review", {"message_id": own["message_id"], "review_status": "integrated"})

        # SEC-7 + L2-SEC-1: Private standalone thread hidden AND cannot be self-joined by sending into it
        priv_tid = self.bus.ensure_thread("thr_priv_1on1", title="Private", created_by="user")["thread_id"]
        self.bus.send_message(sender="user", recipient="antigravity", kind="question", thread_id=priv_tid, body="Private note")
        listed = [t["thread_id"] for t in mcp_codex._dispatch_tool("bridge_list_threads", {})["threads"]]
        self.assertNotIn(priv_tid, listed)
        with self.assertRaisesRegex(ValueError, "无权"):
            mcp_codex._dispatch_tool("bridge_send_message", {"recipient": "antigravity", "thread_id": priv_tid, "body": "self-join"})
        with self.assertRaisesRegex(ValueError, "无权"):
            mcp_codex._dispatch_tool("bridge_consult_peer", {"recipient": "antigravity", "thread_id": priv_tid, "body": "self-join"})
        with self.assertRaisesRegex(ValueError, "无权"):
            mcp_codex._dispatch_tool("bridge_get_thread", {"thread_id": priv_tid})
        with self.assertRaisesRegex(ValueError, "无权"):
            mcp_codex._dispatch_tool("bridge_log_guidance", {"thread_id": priv_tid, "user_instruction": "Spoofed"})

        # SEC-8: max_hops applies to all direct-pickup kinds (including 'evidence')
        with patch.dict(os.environ, {"AI_BRIDGE_HOP_DEPTH": "5"}):
            with self.assertRaisesRegex(ValueError, "hop limit"):
                mcp_dsh._dispatch_tool("bridge_send_message", {"recipient": "codex", "kind": "evidence", "body": "loop"})

    def test_sec4_sec6_sec9_write_charter_test_argv_and_secrets(self) -> None:
        rw_dir = self.root / "rw"
        rw_dir.mkdir()
        m = self.bus.create_mission(title="Charter", brief={"goal": "G", "mounts": [{"path": str(rw_dir), "mode": "RW"}]}, participants=["antigravity", "codex", "dsh"])
        self.bus.update_mission(m["mission_id"], status="executing", lead="antigravity", charter={
            "lead": "antigravity",
            "isolation_mode": "single_writer_fallback",
            "members": [
                {"agent": "codex", "permission_mode": "workspace-write", "allowed_write_paths": [str(rw_dir)]},
                {"agent": "dsh", "permission_mode": "read-only", "allowed_write_paths": []},
            ],
        })
        rogue_msg = self.bus.send_message(
            sender="dsh", recipient="codex", kind="question", thread_id=m["thread_id"],
            allowed_write_paths=[str(rw_dir)], body="Write file",
        )
        cx = codex_appserver_bridge.CodexAppServerBridge.__new__(codex_appserver_bridge.CodexAppServerBridge)
        with self.assertRaisesRegex(ValueError, "仅人类或任务主责"):
            cx._resolve_thread_permissions(self.bus, m["thread_id"], rogue_msg)

        # SEC-6 + L2-SEC-2: Dangerous test runner invocations blocked across all runners
        for bad_cmd in (
            [r"C:\evil\pytest.exe"],
            ["node", "--test", "-e", "process.exit(0)"],
            ["node", "--test", "--test-reporter=evil.mjs"],
            ["node", "--test", "--test-global-setup=evil.mjs"],
            ["go", "test", "-exec", "calc.exe"],
            ["pytest.bat", "%OS%"],
            ["ctest", "--launch", "--", "calc.exe"],
            ["ctest", "--build-and-test", ".", ".", "--test-command", "calc.exe"],
            ["cargo", "test", "--config", "build.rustc-wrapper=calc.exe"],
            ["npm", "test", "--script-shell=calc.exe"],
            ["dotnet", "test", "/p:PreBuildEvent=calc.exe"],
            ["gradle", "test", "--init-script", "evil.gradle"],
        ):
            with self.assertRaises(ValueError, msg=f"Should reject {bad_cmd}"):
                mesh_worktree._validate_test_argv(bad_cmd)

        # SEC-9: Secret patterns, credential files, and validate_write_paths with grants
        with self.assertRaises(ValueError):
            check_compliance_and_secrets("", allowed_read_paths=[".env.production"])
        with self.assertRaises(ValueError):
            check_compliance_and_secrets("ghp_1234567890abcdefghij1234567890")
        other_dir = self.root / "other"
        other_dir.mkdir()
        with self.assertRaises(ValueError):
            mesh_workspace.validate_write_paths([], [str(other_dir)], grants=[str(rw_dir)])

    def test_eng1_eng3_eng6_eng7_eng8_eng9_everyday_workflows_and_resilience(self) -> None:
        with self._ready_patch():
            # ENG-1 & ENG-7: Pipeline preserves scope, preferred_lead, and approves charter to 'executing'
            m = self.bus.create_mission(
                title="Full Pipeline",
                brief={"goal": "G", "scope": "SCOPE_TOKEN_99", "acceptance": "ACC_88"},
                participants=["antigravity", "codex", "dsh"],
            )
            mid, tid = m["mission_id"], m["thread_id"]
            self.bus.save_mission_policy(mid, workflow_mode="pipeline", auto_advance=True, preferred_lead="dsh")
            bridge_missions.start_proposals(self.bus, mid)
            stages = self.bus.list_jobs(mid)
            self.assertIn("SCOPE_TOKEN_99", self.bus.get_message(stages[0]["request_message_id"])["body"])

            # Complete all 3 stages -> auto_advance approves charter and moves to executing!
            for _ in range(3):
                for j in self.bus.list_jobs(mid):
                    if j["status"] == "awaiting_reply":
                        self.bus.send_message(sender=j["agent"], recipient="user", kind="reply", thread_id=tid, in_reply_to=j["request_message_id"], body="Done")
                mesh_orchestrator.tick_orchestrator(self.bus, mission_id=mid)
            self.assertEqual(self.bus.get_mission(mid)["status"], "executing")
            self.assertEqual(self.bus.get_mission(mid)["lead"], "dsh")

            # ENG-3: Idle collect_phase_messages acquires ZERO write transactions
            tx_count = 0
            orig_tx = self.bus.transaction
            def _count_tx():
                nonlocal tx_count
                tx_count += 1
                return orig_tx()
            with patch.object(self.bus, "transaction", side_effect=_count_tx):
                bridge_missions.collect_phase_messages(self.bus, self.bus.get_mission(mid))
            self.assertEqual(tx_count, 0)

            # ENG-6: Failed pipeline stage job can be retried cleanly via retry_job
            m_fail = self.bus.create_mission(title="Retry Stage", brief={"goal": "G"}, participants=["codex"])
            fmid, ftid = m_fail["mission_id"], m_fail["thread_id"]
            self.bus.save_mission_policy(fmid, workflow_mode="pipeline", auto_advance=False)
            bridge_missions.start_proposals(self.bus, fmid)
            fj = self.bus.list_jobs(fmid)[0]
            self.bus.send_message(
                sender="codex", recipient="user", kind="status", thread_id=ftid,
                in_reply_to=fj["request_message_id"], subject="[codex 失败]", body="boom", allow_duplicate=True,
            )
            from mesh_workflows_v2 import reconcile_and_advance_pipeline
            res_fail = reconcile_and_advance_pipeline(self.bus, fmid)
            self.assertEqual(res_fail["action"], "stage_failed")
            retried = bridge_missions.retry_job(self.bus, fmid, fj["job_id"])
            self.assertTrue(retried["ok"])
            self.assertEqual(self.bus.get_mission(fmid)["status"], "proposing")

            # ENG-8: master_slave rejects unsolicited /stages/advance
            ms = self.bus.create_mission(title="MS", brief={"goal": "G"}, participants=["codex", "dsh"])
            self.bus.save_mission_policy(ms["mission_id"], workflow_mode="master_slave")
            with self.assertRaisesRegex(ValueError, "非流水线模式"):
                reconcile_and_advance_pipeline(self.bus, ms["mission_id"])

            # ENG-9: One failing mission in tick_orchestrator does not starve other missions
            m_bad = self.bus.create_mission(title="Bad", brief={"goal": "G"}, participants=["codex"])
            m_good = self.bus.create_mission(title="Good", brief={"goal": "G"}, participants=["codex"])
            for x in (m_bad, m_good):
                self.bus.save_mission_policy(x["mission_id"], auto_advance=True, workflow_mode="single", include_review=False)
                self.bus.update_mission(x["mission_id"], status="proposals_ready")
            orig_collect = mesh_orchestrator.collect_phase_messages
            def _flaky(b, mission):
                if mission["mission_id"] == m_bad["mission_id"]:
                    raise OSError("broken mount")
                return orig_collect(b, mission)
            with patch.object(mesh_orchestrator, "collect_phase_messages", side_effect=_flaky):
                evs = mesh_orchestrator.tick_orchestrator(self.bus)
            self.assertTrue(any(e["mission_id"] == m_bad["mission_id"] and e["action"] == "paused_error" for e in evs))
            self.assertEqual(self.bus.get_mission(m_good["mission_id"])["status"], "executing")

    def test_eng4_cli_stream_bridge_confirms_delivery_before_turn_for_accurate_timing(self) -> None:
        self.bus.register_agent(agent_id="claude-code", display_name="Claude Code", transport="cli_stream")
        m = self.bus.create_mission(title="CLI", brief={"goal": "G"}, participants=["claude-code"])
        req = self.bus.send_message(sender="user", recipient="claude-code", kind="task_request", thread_id=m["thread_id"], body="Hi")
        claim = self.bus.claim_delivery("claude-code", req["message_id"])
        seen_mid_status = None
        def _fake_exec(**_kw):
            nonlocal seen_mid_status
            time.sleep(0.2)
            seen_mid_status = self.bus.get_message(req["message_id"])["delivery_status"]
            return {"ok": True, "answer_text": "Done", "returncode": 0, "error": "", "session_id": "s1", "usage": {}}
        worker = cli_stream_bridge.UniversalCliStreamBridge.__new__(cli_stream_bridge.UniversalCliStreamBridge)
        worker.db_path = str(self.db)
        worker._lock = threading.Lock()
        worker._agent_locks = {}
        worker._active_cancels = {}
        worker._inflight_msg_ids = set()
        with patch.object(cli_stream_bridge, "execute_cli_streaming_turn", side_effect=_fake_exec):
            worker._run_message_turn("claude-code", sys.executable, req, claim)
        self.assertEqual(seen_mid_status, "read")
        fin = self.bus.get_message(req["message_id"])
        rep = self.bus.find_reply(req["message_id"])
        self.assertGreaterEqual(rep["created_at"] - fin["read_at"], 0.15)

    def test_l2_eng3_eng4_eng5_arbitration_retry_toctou_guard_and_mounted_git_diff(self) -> None:
        import subprocess as sp
        from mesh_evidence import add_ledger_entry, create_claim
        from mesh_gui_services import inspect_git_diff
        from mesh_workflows_v2 import dispatch_dispute_arbitration, list_pipeline_stages

        # L2-ENG-4: Guarded update_job never overwrites a concurrently 'retried' job back to 'failed'
        m_g = self.bus.create_mission(title="Guard", brief={"goal": "G"}, participants=["codex"])
        jid = self.bus.create_job(m_g["mission_id"], "proposal", "codex", "interactive", 60)
        self.bus.update_job(jid, status="retried")
        changed = self.bus.update_job(jid, expected_statuses=("awaiting_reply",), status="failed", error="stale")
        self.assertFalse(changed)
        self.assertEqual(self.bus.list_jobs(m_g["mission_id"])[0]["status"], "retried")

        # L2-ENG-3: Retrying a failed arbitration stage works in 'proposals_ready' and uses sender='user'
        m_a = self.bus.create_mission(title="Arb Retry", brief={"goal": "G"}, participants=["antigravity", "codex", "dsh"])
        amid, atid = m_a["mission_id"], m_a["thread_id"]
        self.bus.update_mission(amid, status="proposals_ready")
        ma = self.bus.send_message(sender="codex", recipient="user", kind="proposal", thread_id=atid, body="A")
        mb = self.bus.send_message(sender="dsh", recipient="user", kind="proposal", thread_id=atid, body="B")
        ca = create_claim(self.bus, amid, source_message_id=ma["message_id"], claim_text="A")
        cb = create_claim(self.bus, amid, source_message_id=mb["message_id"], claim_text="B")
        ent = add_ledger_entry(self.bus, amid, category="disagreement", summary="A vs B", claim_pair=[ca["claim_id"], cb["claim_id"]], verification_method="test")
        with self._ready_patch():
            arb = dispatch_dispute_arbitration(self.bus, amid, ent["entry_id"], arbitrator="antigravity", actor="codex")
            self.bus.send_message(
                sender="antigravity", recipient="codex", kind="status", thread_id=atid,
                in_reply_to=arb["request_message"]["message_id"], subject="[antigravity 失败]", body="timeout", allow_duplicate=True,
            )
            self.assertEqual(list_pipeline_stages(self.bus, amid)[-1]["status"], "failed")
            retried = bridge_missions.retry_job(self.bus, amid, arb["job_id"])
            self.assertTrue(retried["ok"])
            new_job = next(j for j in self.bus.list_jobs(amid) if j["job_id"] == retried["job_id"])
            self.assertEqual(self.bus.get_message(new_job["request_message_id"])["sender"], "user")

        # L2-ENG-5: inspect_git_diff allows mounted Git repo even when brief.workdir is blank
        repo = self.root / "mounted_repo"
        repo.mkdir()
        sp.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
        (repo / "a.txt").write_text("hello\n", encoding="utf-8")
        m_diff = self.bus.create_mission(
            title="Mount Diff",
            brief={"goal": "G", "workdir": "", "scope": "free text", "mounts": [{"path": str(repo), "mode": "RW"}]},
            participants=["codex"],
        )
        diff_res = inspect_git_diff(str(repo), self.bus, mission_id=m_diff["mission_id"])
        self.assertTrue(diff_res["ok"], diff_res)
        self.assertEqual(Path(diff_res["repo_root"]).resolve(), repo.resolve())


if __name__ == "__main__":
    unittest.main()
