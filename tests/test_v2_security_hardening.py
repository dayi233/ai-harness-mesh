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

    def test_b1_single_use_bootstrap_isolated_window_session_and_revocation(self) -> None:
        from http.cookiejar import CookieJar
        import bridge_config as bc

        old_bus = getattr(bridge_gui.BridgeGUIHandler, "bus", None)
        old_cx = getattr(bridge_gui.BridgeGUIHandler, "codex_worker", None)
        old_cli = getattr(bridge_gui.BridgeGUIHandler, "cli_worker", None)
        bridge_gui.BridgeGUIHandler.bus = self.bus
        bridge_gui.BridgeGUIHandler.codex_worker = SimpleNamespace(enabled=False, request_reconnect=lambda: None)
        bridge_gui.BridgeGUIHandler.cli_worker = SimpleNamespace(enabled=False)
        bridge_gui.BridgeGUIHandler.reset_sessions()
        server = bridge_gui.MeshHTTPServer(("127.0.0.1", 0), bridge_gui.BridgeGUIHandler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            # 1. Single-use bootstrap code redeems into isolated cookie + per-page CSRF (never browser_token)
            boot_code = bridge_gui.BridgeGUIHandler.issue_bootstrap_code(ttl_sec=60.0)
            self.assertNotEqual(boot_code, bridge_gui.BridgeGUIHandler.browser_token)

            jar = CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
            with opener.open(f"http://127.0.0.1:{port}/?bootstrap={boot_code}", timeout=5) as resp:
                html = resp.read().decode("utf-8")
            cookies = {c.name: c.value for c in jar}
            self.assertIn("mesh_ui_session", cookies)
            self.assertNotEqual(cookies["mesh_ui_session"], bridge_gui.BridgeGUIHandler.browser_token)
            self.assertNotIn(bridge_gui.BridgeGUIHandler.browser_token, html)

            # Extract injected page CSRF token from HTML
            import re as _re
            m_csrf = _re.search(r"X-Mesh-Session',\s*\"([^\"]+)\"", html)
            self.assertIsNotNone(m_csrf)
            page_csrf = m_csrf.group(1)
            self.assertNotEqual(page_csrf, bridge_gui.BridgeGUIHandler.browser_token)
            self.assertNotEqual(page_csrf, cookies["mesh_ui_session"])

            # 2. Replaying the same single-use bootstrap code MUST NOT grant a new session
            jar2 = CookieJar()
            opener2 = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar2))
            with opener2.open(f"http://127.0.0.1:{port}/?bootstrap={boot_code}", timeout=5) as resp2:
                html2 = resp2.read().decode("utf-8")
            self.assertNotIn("mesh_ui_session", {c.name for c in jar2})
            self.assertIn("unlockForm", html2)

            # 3. Authenticated API call works with window cookie + page CSRF, and stops working after revoke
            req_ok = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/agents",
                headers={"X-Mesh-Session": page_csrf},
            )
            with opener.open(req_ok, timeout=5) as r_ok:
                self.assertEqual(r_ok.status, 200)

            req_rev = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/session/revoke",
                data=b"{}",
                headers={"Content-Type": "application/json", "X-Mesh-Session": page_csrf},
                method="POST",
            )
            with opener.open(req_rev, timeout=5) as r_rev:
                self.assertEqual(r_rev.status, 200)

            with self.assertRaises(urllib.error.HTTPError) as ctx_after:
                opener.open(
                    urllib.request.Request(f"http://127.0.0.1:{port}/api/agents", headers={"X-Mesh-Session": page_csrf}),
                    timeout=5,
                )
            self.assertEqual(ctx_after.exception.code, 401)

            # 4. Restart / reset_sessions invalidates old sessions
            boot2 = bridge_gui.BridgeGUIHandler.issue_bootstrap_code(ttl_sec=60.0)
            jar3 = CookieJar()
            opener3 = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar3))
            with opener3.open(f"http://127.0.0.1:{port}/?bootstrap={boot2}", timeout=5) as resp3:
                html3 = resp3.read().decode("utf-8")
            csrf3 = _re.search(r"X-Mesh-Session',\s*\"([^\"]+)\"", html3).group(1)
            bridge_gui.BridgeGUIHandler.reset_sessions()
            with self.assertRaises(urllib.error.HTTPError) as ctx_rst:
                opener3.open(
                    urllib.request.Request(f"http://127.0.0.1:{port}/api/agents", headers={"X-Mesh-Session": csrf3}),
                    timeout=5,
                )
            self.assertEqual(ctx_rst.exception.code, 401)

            # 5. B1 Mocked clock tests for 4h idle timeout (14400s) and 24h max lifetime (86400s)
            fake_clock = [1000000.0]
            with patch.object(bridge_gui.time, "time", side_effect=lambda: fake_clock[0]):
                boot_idle = bridge_gui.BridgeGUIHandler.issue_bootstrap_code(ttl_sec=60.0)
                jar_idle = CookieJar()
                op_idle = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar_idle))
                with op_idle.open(f"http://127.0.0.1:{port}/?bootstrap={boot_idle}", timeout=5) as r_i:
                    csrf_idle = _re.search(r"X-Mesh-Session',\s*\"([^\"]+)\"", r_i.read().decode("utf-8")).group(1)
                # Within 4h idle (e.g. 3600s) succeeds and refreshes last_seen
                fake_clock[0] += 3600.0
                with op_idle.open(urllib.request.Request(f"http://127.0.0.1:{port}/api/agents", headers={"X-Mesh-Session": csrf_idle}), timeout=5) as r_ok2:
                    self.assertEqual(r_ok2.status, 200)
                # Exceeding 4h idle (14401s after last request) rejects with 401
                fake_clock[0] += 14401.0
                with self.assertRaises(urllib.error.HTTPError) as ctx_idle_exp:
                    op_idle.open(urllib.request.Request(f"http://127.0.0.1:{port}/api/agents", headers={"X-Mesh-Session": csrf_idle}), timeout=5)
                self.assertEqual(ctx_idle_exp.exception.code, 401)

                # Max lifetime (86400s = 24h): keep activity within 4h steps up to 23h, then cross 24h -> 401
                boot_max = bridge_gui.BridgeGUIHandler.issue_bootstrap_code(ttl_sec=60.0)
                jar_max = CookieJar()
                op_max = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar_max))
                with op_max.open(f"http://127.0.0.1:{port}/?bootstrap={boot_max}", timeout=5) as r_m:
                    csrf_max = _re.search(r"X-Mesh-Session',\s*\"([^\"]+)\"", r_m.read().decode("utf-8")).group(1)
                t0 = fake_clock[0]
                for step_h in (3, 6, 9, 12, 15, 18, 21, 23):
                    fake_clock[0] = t0 + step_h * 3600.0
                    with op_max.open(urllib.request.Request(f"http://127.0.0.1:{port}/api/agents", headers={"X-Mesh-Session": csrf_max}), timeout=5) as r_alive:
                        self.assertEqual(r_alive.status, 200)
                fake_clock[0] = t0 + 86401.0  # only 1h since t=23h, but > 24h total lifetime
                with self.assertRaises(urllib.error.HTTPError) as ctx_max_exp:
                    op_max.open(urllib.request.Request(f"http://127.0.0.1:{port}/api/agents", headers={"X-Mesh-Session": csrf_max}), timeout=5)
                self.assertEqual(ctx_max_exp.exception.code, 401)
        finally:
            bridge_gui.BridgeGUIHandler.reset_sessions()
            server.shutdown()
            server.server_close()
            bridge_gui.BridgeGUIHandler.bus = old_bus
            bridge_gui.BridgeGUIHandler.codex_worker = old_cx
            bridge_gui.BridgeGUIHandler.cli_worker = old_cli

    def test_b3_disabled_agent_persists_across_mcp_init_and_final_unbind_revokes_token(self) -> None:
        import bridge_config as bc
        import setup_bridge

        # 1. Disabling a registered agent persists across BridgeMCPServer.__init__ and blocks tool calls
        self.bus.register_agent(agent_id="custom-mcp", display_name="Custom MCP", transport="mcp_stdio")
        self.bus.set_agent_enabled("custom-mcp", False, manual=True)
        srv = BridgeMCPServer("custom-mcp", db_path=str(self.db))
        self.assertFalse(self.bus.is_agent_enabled("custom-mcp"))
        with self.assertRaisesRegex(ValueError, "已被禁用"):
            srv._dispatch_tool("bridge_status", {})

        # Passive sync_catalog_roster never silently re-enables manually disabled agent
        self.bus.set_agent_enabled("dsh", False, manual=True)
        self.bus.sync_catalog_roster([{"agent_id": "dsh", "connected": True}], enable_connected=False)
        self.assertFalse(self.bus.is_agent_enabled("dsh"))
        # Explicit enable_connected=True re-enables it
        self.bus.sync_catalog_roster([{"agent_id": "dsh", "connected": True}], enable_connected=True)
        self.assertTrue(self.bus.is_agent_enabled("dsh"))

        # 2. DSH install -> uninstall removes token file and rotates epoch so reinstall yields a new token
        dsh_home = self.root / "dsh_b3"
        web_prof = dsh_home / "profiles" / "web"
        web_prof.mkdir(parents=True)
        (web_prof / "cordis.patch.yml").write_text("[]\n", encoding="utf-8")
        st_dir = self.root / "state_b3"
        cfg = {
            **bc.get_config(),
            "state_dir": str(st_dir),
            "dsh_home": str(dsh_home),
            "agy_config_dir": str(self.root / "agy_b3"),
            "codex_home": str(self.root / "codex_b3"),
            "console_url": "http://127.0.0.1:43212",
        }
        with patch.object(bc, "STATE_DIR", st_dir), \
                patch.object(setup_bridge, "STATE_DIR", st_dir), \
                patch.object(setup_bridge, "get_config", return_value=cfg):
            res_in = setup_bridge.install_dsh_integration()
            self.assertTrue(res_in["connected"])
            tok_file = st_dir / "tokens" / "dsh.token"
            self.assertTrue(tok_file.is_file())
            tok_before = tok_file.read_text(encoding="utf-8").strip()

            # Partial DSH unbind (one profile owned + one profile owned by another install) keeps dsh.token intact
            foreign_prof = dsh_home / "profiles" / "desktop"
            foreign_prof.mkdir(parents=True)
            foreign_txt = (web_prof / "cordis.patch.yml").read_text(encoding="utf-8").replace(
                setup_bridge.ROOT.resolve().as_posix(), "C:/OtherInstall/Mesh"
            )
            (foreign_prof / "cordis.patch.yml").write_text(foreign_txt, encoding="utf-8")
            res_partial = setup_bridge.uninstall_dsh_integration()
            self.assertTrue(res_partial["connected"])
            self.assertEqual(res_partial.get("skipped_profiles"), ["desktop"])
            self.assertEqual(tok_file.read_text(encoding="utf-8").strip(), tok_before)
            (foreign_prof / "cordis.patch.yml").unlink()

            # Other member's token file & enabled state remain untouched when dsh disconnects
            codex_tok_file = bc.mesh_agent_token_file("codex", state_dir=st_dir, token=bc.mesh_agent_token("codex", state_dir=st_dir))
            codex_tok_before = codex_tok_file.read_text(encoding="utf-8").strip()

            res_out = setup_bridge.uninstall_dsh_integration()
            self.assertFalse(res_out["connected"])
            self.assertTrue(res_out.get("token_revoked"))
            self.assertFalse(tok_file.exists())
            self.assertEqual(codex_tok_file.read_text(encoding="utf-8").strip(), codex_tok_before)

            res_re = setup_bridge.install_dsh_integration()
            self.assertTrue(res_re["connected"])
            tok_after = tok_file.read_text(encoding="utf-8").strip()
            self.assertNotEqual(tok_before, tok_after)
            self.assertNotEqual(tok_before, bc.mesh_agent_token("dsh", state_dir=st_dir))
            self.assertEqual(codex_tok_file.read_text(encoding="utf-8").strip(), codex_tok_before)

        # 3. Connecting one agent via /api/integrations/toggle MUST NOT silently re-enable another manually disabled agent
        self.bus.set_agent_enabled("codex", False, manual=True)
        discovered_rows = [
            {"agent_id": "codex", "display_name": "OpenAI Codex", "detected": True, "connected": True, "color": "#10b981", "transport": "codex_mesh"},
            {"agent_id": "dsh", "display_name": "DeepSeek DSH", "detected": True, "connected": True, "color": "#a855f7", "transport": "dsh_plugin"},
        ]
        self.bus.sync_catalog_roster(discovered_rows, enable_connected=True, enable_agents={"dsh"})
        self.assertFalse(self.bus.is_agent_enabled("codex"))
        self.assertTrue(self.bus.is_agent_enabled("dsh"))

        # End-to-end HTTP /api/integrations/toggle preserves disabled codex AND rejects old rotated dsh token (401)
        old_bus = getattr(bridge_gui.BridgeGUIHandler, "bus", None)
        old_cx = getattr(bridge_gui.BridgeGUIHandler, "codex_worker", None)
        old_cli = getattr(bridge_gui.BridgeGUIHandler, "cli_worker", None)
        bridge_gui.BridgeGUIHandler.bus = self.bus
        bridge_gui.BridgeGUIHandler.codex_worker = SimpleNamespace(enabled=False, cfg={})
        bridge_gui.BridgeGUIHandler.cli_worker = SimpleNamespace(enabled=False)
        srv_b3 = bridge_gui.MeshHTTPServer(("127.0.0.1", 0), bridge_gui.BridgeGUIHandler)
        th_b3 = threading.Thread(target=srv_b3.serve_forever, daemon=True)
        th_b3.start()
        try:
            req_tog = urllib.request.Request(
                f"http://127.0.0.1:{srv_b3.server_address[1]}/api/integrations/toggle",
                data=json.dumps({"target": "dsh", "connect": True}).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Mesh-Session": bridge_gui.BridgeGUIHandler.browser_token},
                method="POST",
            )
            with patch.object(bridge_gui, "discover_all_agents", return_value=discovered_rows), \
                    patch.object(bridge_gui, "connect_catalog_agent", return_value={"connected": True}), \
                    patch.object(bridge_gui, "get_integrations_status", return_value={}):
                with urllib.request.urlopen(req_tog, timeout=5) as resp_tog:
                    self.assertEqual(resp_tog.status, 200)
            self.assertFalse(self.bus.is_agent_enabled("codex"))
            self.assertTrue(self.bus.is_agent_enabled("dsh"))

            with patch.object(bc, "STATE_DIR", st_dir):
                req_stale = urllib.request.Request(
                    f"http://127.0.0.1:{srv_b3.server_address[1]}/api/mesh/dsh/poll",
                    headers={"Authorization": f"Bearer {tok_before}"},
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_stale:
                    urllib.request.urlopen(req_stale, timeout=5)
                self.assertEqual(ctx_stale.exception.code, 401)
                req_fresh = urllib.request.Request(
                    f"http://127.0.0.1:{srv_b3.server_address[1]}/api/mesh/dsh/poll",
                    headers={"Authorization": f"Bearer {tok_after}"},
                )
                with urllib.request.urlopen(req_fresh, timeout=5) as resp_fresh:
                    self.assertEqual(resp_fresh.status, 200)

                # 4. Synthetic legacy 2.0.0 DB (enabled=0 via set_agent_enabled(..., False)):
                # Must stay disabled across 2.0.1 open, BridgeMCPServer.__init__ restart, passive sync_catalog_roster,
                # and connecting another member — until explicitly re-enabled/reconnected for that member.
                from contextlib import closing as _closing
                import http.client
                import io as _io
                import sqlite3
                legacy_db = self.root / "legacy_200_b3.db"
                legacy_bus_seed = BridgeBus(db_path=str(legacy_db))
                with _closing(sqlite3.connect(legacy_db)) as conn:
                    conn.execute("UPDATE agents SET enabled = 0 WHERE agent_id = 'dsh'")
                    conn.execute("UPDATE agents SET enabled = 1 WHERE agent_id = 'codex'")
                    conn.commit()
                upgraded_bus = BridgeBus(db_path=str(legacy_db))
                self.assertFalse(upgraded_bus.is_agent_enabled("dsh"))
                self.assertTrue(upgraded_bus.is_agent_enabled("codex"))
                raw_dsh = upgraded_bus.get_agent("dsh")
                self.assertEqual(raw_dsh["enabled"], 0)

                # Restarting MCP stdio server for legacy disabled agent keeps enabled == 0
                srv_legacy_mcp = BridgeMCPServer("dsh", db_path=str(legacy_db))
                self.assertFalse(upgraded_bus.is_agent_enabled("dsh"))
                with self.assertRaisesRegex(ValueError, "已被禁用"):
                    srv_legacy_mcp._dispatch_tool("bridge_status", {})

                # Passive directory sync even when host config looks connected MUST NOT re-enable legacy 0
                leg_rows = [
                    {"agent_id": "dsh", "display_name": "DeepSeek DSH", "detected": True, "connected": True, "color": "#a855f7", "transport": "dsh_plugin"},
                    {"agent_id": "codex", "display_name": "OpenAI Codex", "detected": True, "connected": True, "color": "#10b981", "transport": "codex_mesh"},
                    {"agent_id": "claude-code", "display_name": "Claude Code", "detected": True, "connected": False, "color": "#f97316", "transport": "cli_stream"},
                ]
                upgraded_bus.sync_catalog_roster(leg_rows, enable_connected=False)
                self.assertFalse(upgraded_bus.is_agent_enabled("dsh"))
                self.assertTrue(upgraded_bus.is_agent_enabled("codex"))

                # Connecting another member ('claude-code') via toggle keeps legacy disabled 'dsh' disabled
                bridge_gui.BridgeGUIHandler.bus = upgraded_bus
                leg_rows[2]["connected"] = True
                req_other = urllib.request.Request(
                    f"http://127.0.0.1:{srv_b3.server_address[1]}/api/integrations/toggle",
                    data=json.dumps({"target": "claude-code", "connect": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Mesh-Session": bridge_gui.BridgeGUIHandler.browser_token},
                    method="POST",
                )
                with patch.object(bridge_gui, "discover_all_agents", return_value=leg_rows), \
                        patch.object(bridge_gui, "connect_catalog_agent", return_value={"connected": True}), \
                        patch.object(bridge_gui, "get_integrations_status", return_value={}):
                    with urllib.request.urlopen(req_other, timeout=5) as r_oth:
                        self.assertEqual(r_oth.status, 200)
                self.assertFalse(upgraded_bus.is_agent_enabled("dsh"))
                self.assertTrue(upgraded_bus.is_agent_enabled("claude-code"))
                self.assertTrue(upgraded_bus.is_agent_enabled("codex"))

                # Operator explicitly connecting 'dsh' via /api/integrations/toggle restores enabled == 1
                req_re_dsh = urllib.request.Request(
                    f"http://127.0.0.1:{srv_b3.server_address[1]}/api/integrations/toggle",
                    data=json.dumps({"target": "dsh", "connect": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Mesh-Session": bridge_gui.BridgeGUIHandler.browser_token},
                    method="POST",
                )
                with patch.object(bridge_gui, "discover_all_agents", return_value=leg_rows), \
                        patch.object(bridge_gui, "connect_catalog_agent", return_value={"connected": True}), \
                        patch.object(bridge_gui, "get_integrations_status", return_value={}):
                    with urllib.request.urlopen(req_re_dsh, timeout=5) as r_re:
                        self.assertEqual(r_re.status, 200)
                self.assertTrue(upgraded_bus.is_agent_enabled("dsh"))

                # 5. Long-lived MCP stdio session & keep-alive HTTP connection enforce gate on subsequent requests after disable
                out_keep = _io.BytesIO()
                req1 = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "bridge_status", "arguments": {}}}) + "\n"
                req2 = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "bridge_status", "arguments": {}}}) + "\n"
                live_srv = BridgeMCPServer("dsh", db_path=str(legacy_db))
                # Inject a single stdio session where the first call succeeds and mutates DB to disabled before second call
                orig_run_tool = live_srv._run_tool
                def _disable_after_first(tname, targs, cancel_event=None):
                    res = orig_run_tool(tname, targs, cancel_event=cancel_event)
                    upgraded_bus.set_agent_enabled("dsh", False, manual=True)
                    return res
                with patch.object(live_srv, "_run_tool", side_effect=_disable_after_first):
                    live_srv.serve_stdio(_io.BytesIO((req1 + req2).encode("utf-8")), out_keep)
                lines_keep = [json.loads(ln) for ln in out_keep.getvalue().decode("utf-8").splitlines() if ln.strip()]
                self.assertEqual(len(lines_keep), 2)
                self.assertFalse(lines_keep[0]["result"]["isError"])
                self.assertTrue(lines_keep[1]["result"]["isError"])
                self.assertIn("已被禁用", lines_keep[1]["result"]["content"][0]["text"])

                upgraded_bus.set_agent_enabled("dsh", True, manual=True)
                ka_conn = http.client.HTTPConnection("127.0.0.1", srv_b3.server_address[1], timeout=5)
                try:
                    hdr_dsh = {"Authorization": f"Bearer {tok_after}"}
                    ka_conn.request("GET", "/api/mesh/dsh/poll", headers=hdr_dsh)
                    r_ka1 = ka_conn.getresponse()
                    r_ka1.read()
                    self.assertEqual(r_ka1.status, 200)
                    upgraded_bus.set_agent_enabled("dsh", False, manual=True)
                    ka_conn.request("GET", "/api/mesh/dsh/poll", headers=hdr_dsh)
                    r_ka2 = ka_conn.getresponse()
                    r_ka2.read()
                    self.assertEqual(r_ka2.status, 403)
                finally:
                    ka_conn.close()
        finally:
            srv_b3.shutdown()
            srv_b3.server_close()
            bridge_gui.BridgeGUIHandler.bus = old_bus
            bridge_gui.BridgeGUIHandler.codex_worker = old_cx
            bridge_gui.BridgeGUIHandler.cli_worker = old_cli

    def test_b4_q1_c3_minimal_env_frozen_python_guard_and_unified_credentials(self) -> None:
        import bridge_config as bc
        from mesh_inputs import attachment_name

        # B4: Unrelated cloud/repo/other-provider secrets never leak into git/test/client child envs,
        # while legitimate adapter/toolchain vars (e.g., CLAUDE_CODE_GIT_BASH_PATH, CONDA_DEFAULT_ENV) are preserved
        poison = {
            "AWS_SECRET_ACCESS_KEY": "SYNTHETIC_AWS_SECRET",
            "GITHUB_TOKEN": "ghp_synthetic12345678901234567890",
            "OPENAI_API_KEY": "sk-synthetic_openai_1234567890",
            "DEEPSEEK_API_KEY": "sk-synthetic_deepseek_1234567890",
            "ANTIGRAVITY_CSRF_TOKEN": "csrf-synthetic-123",
            "AI_BRIDGE_UI_TOKEN": "ui-synthetic-123",
            "CLAUDE_CODE_GIT_BASH_PATH": r"C:\Program Files\Git\bin\bash.exe",
            "CONDA_DEFAULT_ENV": "mesh-test",
        }
        with patch.dict(os.environ, poison):
            git_env = bc.build_minimal_child_env("git")
            test_env = bc.build_minimal_child_env("test")
            dsh_env = bc.build_minimal_child_env("client", agent_id="dsh")
            codex_env = bc.build_minimal_child_env("client", agent_id="codex")
            claude_env = bc.build_minimal_child_env("client", agent_id="claude-code")
        for env_map in (git_env, test_env):
            for k in ("AWS_SECRET_ACCESS_KEY", "GITHUB_TOKEN", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "ANTIGRAVITY_CSRF_TOKEN", "AI_BRIDGE_UI_TOKEN"):
                self.assertNotIn(k, env_map)
        self.assertEqual(test_env.get("CONDA_DEFAULT_ENV"), "mesh-test")
        self.assertEqual(claude_env.get("CLAUDE_CODE_GIT_BASH_PATH"), r"C:\Program Files\Git\bin\bash.exe")
        self.assertIn("DEEPSEEK_API_KEY", dsh_env)
        self.assertNotIn("OPENAI_API_KEY", dsh_env)
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", dsh_env)
        self.assertNotIn("ANTIGRAVITY_CSRF_TOKEN", dsh_env)
        self.assertIn("OPENAI_API_KEY", codex_env)
        self.assertNotIn("DEEPSEEK_API_KEY", codex_env)

        # B4: Document preview & third-party CLI version/help probes never inherit unrelated secrets
        import io as _io
        import mesh_documents
        import mesh_models_v2
        import mesh_native
        import mesh_opencode
        with patch.dict(os.environ, poison):
            doc_env = bc.build_minimal_child_env("document")
            tool_env = bc.build_minimal_child_env("tool")
            for k in ("AWS_SECRET_ACCESS_KEY", "GITHUB_TOKEN", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY", "ANTIGRAVITY_CSRF_TOKEN", "AI_BRIDGE_UI_TOKEN", "_MEIPASS2"):
                self.assertNotIn(k, doc_env)
                self.assertNotIn(k, tool_env)

            # Verify extract_document passes explicit minimal env even alongside -I -B
            import zipfile as _zf
            docx_buf = _io.BytesIO()
            with _zf.ZipFile(docx_buf, "w") as zf:
                zf.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>DocEnv-OK</w:t></w:r></w:p></w:body></w:document>')
            import subprocess as _sp
            real_run = _sp.run
            seen_envs = []
            def _spy_run(argv, *args, **kwargs):
                seen_envs.append((list(argv), dict(kwargs.get("env") or {})))
                return real_run(argv, *args, **kwargs)
            if mesh_documents.docx_xml_preview_supported():
                with patch.object(mesh_documents.subprocess, "run", side_effect=_spy_run):
                    extracted = mesh_documents.extract_document("probe.docx", docx_buf.getvalue(), "1")
                self.assertEqual(extracted, b"DocEnv-OK")
                self.assertTrue(seen_envs)
                for _argv, passed_env in seen_envs:
                    self.assertNotIn("AWS_SECRET_ACCESS_KEY", passed_env)
                    self.assertNotIn("GITHUB_TOKEN", passed_env)
                    self.assertNotIn("OPENAI_API_KEY", passed_env)

            # Verify third-party CLI probes pass scrubbed minimal child envs
            fake_cli = self.root / ("probe.exe" if os.name == "nt" else "probe")
            fake_cli.write_bytes(b"")
            with patch.object(mesh_opencode.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=b"opencode v2.1.0")) as mock_oc:
                self.assertEqual(mesh_opencode._major(str(fake_cli), 1), 2)
                oc_env = mock_oc.call_args.kwargs["env"]
                self.assertNotIn("AWS_SECRET_ACCESS_KEY", oc_env)
                self.assertNotIn("AI_BRIDGE_UI_TOKEN", oc_env)

            with patch("cli_stream_bridge.find_agent_cli", return_value=str(fake_cli)), \
                    patch.object(mesh_native.subprocess, "run", side_effect=[
                        SimpleNamespace(returncode=0, stdout=b"2.1.260"),
                        SimpleNamespace(returncode=0, stdout=json.dumps({"response": {"request_id": "mesh-init", "response": {"models": [{"value": "default", "displayName": "Default"}]}}})),
                    ]) as mock_cl:
                models = mesh_native._claude_models()
                self.assertEqual(models[0]["model"], "default")
                for c in mock_cl.call_args_list:
                    cl_env = c.kwargs["env"]
                    self.assertNotIn("AWS_SECRET_ACCESS_KEY", cl_env)
                    self.assertNotIn("OPENAI_API_KEY", cl_env)
                    self.assertNotIn("ANTIGRAVITY_CSRF_TOKEN", cl_env)
                    self.assertEqual(cl_env.get("CLAUDE_CODE_GIT_BASH_PATH"), r"C:\Program Files\Git\bin\bash.exe")

            with patch.object(mesh_models_v2.subprocess, "run", side_effect=[
                SimpleNamespace(returncode=0, stdout=b"dev@example.com\n", stderr=b""),
                SimpleNamespace(returncode=0, stdout="[]", stderr=""),
            ]) as mock_agy:
                self.assertTrue(bool(mesh_models_v2._agy_identity(str(fake_cli))))
                mesh_models_v2._query_agy_catalog(str(fake_cli), None)
                for c in mock_agy.call_args_list:
                    agy_env = c.kwargs["env"]
                    self.assertNotIn("AWS_SECRET_ACCESS_KEY", agy_env)
                    self.assertNotIn("GITHUB_TOKEN", agy_env)
                    self.assertNotIn("OPENAI_API_KEY", agy_env)
                    self.assertEqual(agy_env.get("NO_COLOR"), "1")

        # C3: Windows OneDrive / Cloud Files non-surrogate tags (0x9000101A, 0x80000013, 0x80000021) MUST NOT be
        # falsely rejected, while Microsoft Name Surrogate bit 0x20000000 tags (symlink 0xA000000C, mount 0xA0000003,
        # LX symlink 0xA000001D, custom surrogate 0x20000001) are rejected
        if os.name == "nt":
            normal_file = self.root / "onedrive_like.txt"
            normal_file.write_text("ok", encoding="utf-8")
            for benign_tag in (0x9000101A, 0x80000013, 0x80000021):
                with patch.object(bc.os, "lstat", return_value=SimpleNamespace(st_file_attributes=0x0400, st_reparse_tag=benign_tag)):
                    self.assertFalse(bc.is_symlink_or_junction(normal_file), hex(benign_tag))
            for surrogate_tag in (0xA000000C, 0xA0000003, 0xA000001D, 0x20000001):
                with patch.object(bc.os, "lstat", return_value=SimpleNamespace(st_file_attributes=0x0400, st_reparse_tag=surrogate_tag)):
                    self.assertTrue(bc.is_symlink_or_junction(normal_file), hex(surrogate_tag))

        # C2: MCP stdio accepts legitimate >64 KiB newline-delimited JSON-RPC payloads (up to 4 MiB)
        # while still rejecting oversized payloads cleanly
        mcp_srv = BridgeMCPServer("codex", db_path=str(self.db))
        big_msg = json.dumps({"jsonrpc": "2.0", "id": 77, "method": "ping", "params": {"pad": "x" * 80000}}) + "\n"
        out_buf = _io.BytesIO()
        mcp_srv.serve_stdio(_io.BytesIO(big_msg.encode("utf-8")), out_buf)
        reply_obj = json.loads(out_buf.getvalue().decode("utf-8").strip())
        self.assertEqual(reply_obj.get("id"), 77)
        self.assertIn("result", reply_obj)

        # Q1: Frozen runtime rejects self executable and missing python_exe
        with patch.object(mesh_worktree, "is_frozen_binary", return_value=True), \
                patch.object(mesh_worktree.sys, "executable", str(self.root / "AI-Harness-Mesh.exe")), \
                patch.object(mesh_worktree, "safe_which", return_value=None):
            fake_exe = self.root / "AI-Harness-Mesh.exe"
            fake_exe.write_bytes(b"MZ")
            with self.assertRaisesRegex(ValueError, "独立 Python 3"):
                mesh_worktree.resolve_trusted_test_python({"python_exe": str(fake_exe)})

        # C3: Unified credential path policy blocks .token alongside .pem/.key/.env
        with self.assertRaises(ValueError):
            attachment_name("dsh.token")
        with self.assertRaises(ValueError):
            check_compliance_and_secrets("", allowed_read_paths=["agent.token"])

        # C2: MeshHTTPServer rejects requests cleanly with 503 when concurrent request budget is exhausted
        srv = bridge_gui.MeshHTTPServer(("127.0.0.1", 0), bridge_gui.BridgeGUIHandler)
        srv.max_concurrent_requests = 1
        srv._conn_semaphore = threading.BoundedSemaphore(1)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            self.assertTrue(srv._conn_semaphore.acquire(blocking=False))
            try:
                with self.assertRaises(urllib.error.HTTPError) as ctx_503:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5)
                self.assertEqual(ctx_503.exception.code, 503)
                self.assertIn(b"too_many_requests", ctx_503.exception.read())
            finally:
                srv._conn_semaphore.release()
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
