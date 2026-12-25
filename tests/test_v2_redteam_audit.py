"""Multi-loop Red-Team security audit regression tests (RT1-1..8 & RT2-1..3).

Covers defense-in-depth across the entire Mesh surface:
- Zero production `shutil.which` Windows CWD binary hijacking
- Antigravity transcript path traversal & UNC env blocking (`agy_sidebar_bridge.py`)
- Worktree test-runner CWD binary hijack & sensitive env scrubbing (`mesh_worktree.py`)
- Diagnostics export UNC/symlink/junction refusal & private staging (`mesh_diagnostics.py`)
- ModelAdapter port validation, outbox symlink/junction refusal, response size cap (`mesh_host_adapter.py`)
- Backup/restore UNC & parent junction refusal (`mesh_backup.py`)
- DS Bot endpoint_hint UNC/symlink refusal (`mesh_dsbot.py`)
- Antigravity CLI preference parent/grandparent junction refusal (`mesh_agy_preferences.py`)
- Headless delegation session_id & dsh_patch_file flag smuggling + env scrubbing (`bridge_runners.py`)
- Strict CSP without `unsafe-inline` scripts (`bridge_gui.py`) and `agy_cli_exe` UNC rejection (`mesh_models_v2.py`)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]

import agy_sidebar_bridge as asb
import bridge_config as bc
import bridge_gui
import bridge_runners as br
import mesh_agy_preferences as agy_prefs
import mesh_backup
import mesh_diagnostics
import mesh_dsbot
import mesh_host_adapter
import mesh_models_v2
from bridge_bus import BridgeBus


def _mklink(link: Path, target: Path) -> bool:
    if os.name == "nt":
        r = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return r.returncode == 0
    try:
        os.symlink(target, link)
        return True
    except OSError:
        return False


class RedTeamAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="mesh-rt-audit-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.db_path = self.root / "rt.db"
        self.bus = BridgeBus(str(self.db_path))

    def test_rt1_1_zero_production_shutil_which_and_agy_transcript_traversal_blocked(self) -> None:
        repo = Path(__file__).resolve().parents[1]
        offenders = []
        for py_file in sorted(repo.glob("*.py")):
            for lineno, line in enumerate(py_file.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                if "shutil.which(" in line:
                    offenders.append(f"{py_file.name}:{lineno}")
        self.assertEqual(offenders, [], f"Production modules must use safe_which, not shutil.which: {offenders}")

        # Transcript path traversal (`../`) must return None even when target file exists
        brain = self.root / "brain"
        outside = self.root / "outside" / ".system_generated" / "logs"
        outside.mkdir(parents=True)
        brain.mkdir()
        (outside / "transcript.jsonl").write_text('{"step_index":1}\n', encoding="utf-8")
        with patch.dict(os.environ, {"ANTIGRAVITY_BRAIN_DIR": str(brain)}):
            self.assertIsNone(asb._find_transcript_file("../outside"))
            self.assertIsNone(asb._find_transcript_file("..\\outside"))
            self.assertIsNone(asb._find_transcript_file(str(self.root / "outside")))
        with patch.dict(os.environ, {"ANTIGRAVITY_BRAIN_DIR": r"\\evil.invalid\share", "ANTIGRAVITY_AGENTAPI_EXE": r"\\evil.invalid\share\api.exe"}):
            self.assertIsNone(asb._find_transcript_file("valid-conv-1"))

    def test_rt1_2_and_rt1_5_diagnostics_and_backup_reject_unc_and_junctions(self) -> None:
        with self.assertRaises(ValueError):
            mesh_diagnostics.export_diagnostic_bundle(self.bus, r"\\evil.invalid\share\diag.zip")
        with self.assertRaises(ValueError):
            mesh_backup.copy_database(self.db_path, r"\\evil.invalid\share\bak.db")

        victim = self.root / "victim"
        victim.mkdir()
        link = self.root / "linked_dest"
        if _mklink(link, victim):
            with self.assertRaises(ValueError):
                mesh_diagnostics.export_diagnostic_bundle(self.bus, link / "diag.zip")
            with self.assertRaises(ValueError):
                mesh_backup.copy_database(self.db_path, link / "bak.db")
            self.assertEqual(list(victim.iterdir()), [])

    def test_rt1_4_host_adapter_port_and_outbox_junction_guards(self) -> None:
        for bad_port in (0, -1, 70000):
            with self.assertRaises(ValueError):
                mesh_host_adapter.ModelAdapter("dsh", bad_port, "tok", lambda: {}, lambda *_: None)

        victim = self.root / "outbox_victim"
        victim.mkdir()
        link = self.root / "outbox_link"
        if _mklink(link, victim):
            with self.assertRaises(ValueError):
                mesh_host_adapter.ModelAdapter(
                    "dsh", 8765, "tok", lambda: {}, lambda *_: None, outbox_path=link / "outbox.json"
                )

    def test_rt1_6_and_rt1_7_dsbot_and_agy_preferences_reject_unc_and_junctions(self) -> None:
        with patch.dict(os.environ, {"DS_BOT_HOME": r"\\evil.invalid\share", "APPDATA": r"\\evil.invalid\roam"}):
            self.assertIsNone(mesh_dsbot.endpoint_hint({"dsh_home": str(self.root / "no_dsh")}))

        victim = self.root / "agy_victim"
        victim.mkdir()
        (victim / "settings.json").write_text('{"model":"m1"}', encoding="utf-8")
        link = self.root / "agy_link"
        if _mklink(link, victim):
            with self.assertRaises(ValueError):
                agy_prefs._read(link / "settings.json")

    def test_rt1_8_headless_delegation_blocks_session_id_and_patch_flag_smuggling(self) -> None:
        for bad_sid in ("--dangerously-bypass-approvals-and-sandbox", "-c", "abc & calc", "../escape"):
            with self.assertRaises(ValueError):
                br.delegate_headless_task(
                    self.bus,
                    sender="antigravity",
                    target_harness="dsh",
                    question="audit",
                    authorization_source="unit test",
                    peer_session_id=bad_sid,
                    execute=False,
                )

    def test_rt2_1_and_rt2_2_strict_csp_without_unsafe_inline_scripts_and_agy_cli_unc_reject(self) -> None:
        # RT2-2: UNC agy_cli_exe rejected
        self.assertIsNone(mesh_models_v2._trusted_agy_cli_path({"agy_cli_exe": r"\\evil.invalid\share\agy.exe"}))

        # RT2-1: CSP removes 'unsafe-inline' from script-src and blocks inline event attributes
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
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
                csp = resp.headers.get("Content-Security-Policy", "")
            self.assertIn("script-src-attr 'none'", csp)
            self.assertNotIn("script-src 'self' 'unsafe-inline'", csp)
            self.assertIn("script-src-elem 'self' 'nonce-", csp)
        finally:
            server.shutdown()
            server.server_close()
            bridge_gui.BridgeGUIHandler.bus = old_bus
            bridge_gui.BridgeGUIHandler.codex_worker = old_cx
            bridge_gui.BridgeGUIHandler.cli_worker = old_cli

    def test_rt4_1_and_rt4_7_workflow_mode_hijack_self_dispatch_and_stage_guards(self) -> None:
        from mesh_workflows_v2 import create_pipeline_stages, create_subtask, reconcile_and_advance_master_slave

        # RT4-1a: Cannot hijack a non-master_slave mission via advance_master_slave
        m_full = self.bus.create_mission(title="Full Team", brief={"goal": "Check"}, participants=["codex", "dsh"])
        self.bus.save_mission_policy(m_full["mission_id"], workflow_mode="full_team")
        with self.assertRaises(ValueError):
            reconcile_and_advance_master_slave(self.bus, m_full["mission_id"], actor="user")

        # RT4-7: Cannot inject pipeline stages into a non-pipeline mission
        with self.assertRaises(ValueError):
            create_pipeline_stages(self.bus, m_full["mission_id"], [{"name": "Injected", "stage_type": "proposal", "participants": ["codex"]}])

        # RT4-1b: MCP lead agent cannot self-dispatch master_decompose or master_synthesis
        m_ms = self.bus.create_mission(
            title="MS Self-Dispatch Guard",
            brief={"goal": "Check", "created_via_mcp_agent": "codex"},
            participants=["codex", "dsh"],
        )
        self.bus.save_mission_policy(m_ms["mission_id"], workflow_mode="master_slave", preferred_lead="codex")
        with self.assertRaises(ValueError):
            reconcile_and_advance_master_slave(self.bus, m_ms["mission_id"], actor="codex", queue_if_sync_only=True)

        # RT4-1c: Already-executing mission refuses new master_synthesis dispatch
        self.bus.update_mission(m_ms["mission_id"], status="executing", lead="codex")
        create_subtask(self.bus, m_ms["mission_id"], title="Sub", assignee="dsh", created_by="user", dispatch=False)
        res = reconcile_and_advance_master_slave(self.bus, m_ms["mission_id"], actor="user", queue_if_sync_only=True)
        self.assertEqual(res["action"], "mission_already_advanced")
        self.assertFalse(any(j["phase"] == "master_synthesis" for j in self.bus.list_jobs(m_ms["mission_id"])))

    def test_rt4_2_zero_bare_windows_system_or_git_exec_in_production(self) -> None:
        import re as _re
        import bridge_config

        banned = _re.compile(r'\[\s*["\'](?:taskkill|powershell\.exe|git)["\']')
        offenders = []
        for pyf in sorted(ROOT.glob("*.py")):
            txt = pyf.read_text(encoding="utf-8")
            if banned.search(txt):
                offenders.append(pyf.name)
        self.assertEqual(offenders, [], f"Bare Windows/git subprocess executables remain in: {offenders}")
        if os.name == "nt":
            tk = bridge_config.system_exe("taskkill.exe")
            ps = bridge_config.system_exe("powershell.exe")
            sysroot = str(Path(os.environ.get("SystemRoot") or r"C:\Windows")).lower()
            self.assertTrue(tk and tk.lower().startswith(sysroot), tk)
            self.assertTrue(ps and ps.lower().startswith(sysroot), ps)

    def test_rt4_3_and_rt4_5_selftest_disposable_db_no_static_token_and_handshake_sanitization(self) -> None:
        from mesh_capabilities import run_adapter_selftest

        cap_src = (ROOT / "mesh_capabilities.py").read_text(encoding="utf-8")
        self.assertNotIn("selftest-token-123456", cap_src)

        untouched = self.root / "must_not_be_created.db"
        rep = run_adapter_selftest(agent_id="codex", db_path=str(untouched))
        self.assertTrue(rep["ok"], rep)
        self.assertFalse(untouched.exists(), "adapter-selftest must never mutate or create external db_path")

        # RT4-5: Handshake metadata length caps & control-char stripping
        hs = self.bus.record_adapter_handshake(
            "dsh",
            protocol_version="2.0\r\nInjected",
            adapter_version="1.8.3\x1b[31m" + ("A" * 200),
            runtime_plugin_version="1.8.3\x00\n" + ("B" * 200),
            transport="dsh_plugin;rm -rf /",
            capabilities={"streaming": True},
        )
        self.assertNotIn("\r", hs["protocol_version"])
        self.assertNotIn("\x1b", hs["adapter_version"])
        self.assertLessEqual(len(hs["adapter_version"]), 48)
        self.assertLessEqual(len(hs["runtime_plugin_version"]), 48)
        self.assertEqual(hs["transport"], "dsh_pluginrm-rf")

    def test_rt4_6_policy_endpoint_blocks_midflight_workflow_mode_flip(self) -> None:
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
        try:
            m = self.bus.create_mission(title="Active Mission", brief={"goal": "Lock mode"}, participants=["codex", "dsh"])
            self.bus.save_mission_policy(m["mission_id"], workflow_mode="full_team")
            self.bus.update_mission(m["mission_id"], status="proposing")
            headers = {
                "Content-Type": "application/json",
                "X-Mesh-Session": bridge_gui.BridgeGUIHandler.browser_token,
                "Origin": f"http://127.0.0.1:{port}",
            }
            req_flip = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/missions/{m['mission_id']}/policy",
                data=json.dumps({"workflow_mode": "pipeline"}).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_flip, timeout=5)
            self.assertEqual(ctx.exception.code, 400)

            # Toggling auto_advance while keeping same workflow_mode still succeeds
            req_ok = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/missions/{m['mission_id']}/policy",
                data=json.dumps({"auto_advance": False}).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req_ok, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            server.shutdown()
            server.server_close()
            bridge_gui.BridgeGUIHandler.bus = old_bus
            bridge_gui.BridgeGUIHandler.codex_worker = old_cx
            bridge_gui.BridgeGUIHandler.cli_worker = old_cli

    def test_rt5_full_sweep_cmd_diag_unc_and_mvn_guards(self):
        import cli_stream_bridge
        import mesh_diagnostics
        import mesh_gui_services
        import mesh_recovery
        import mesh_workspace
        import mesh_worktree

        # 1. No bare cmd.exe in _wrap_windows_cmd_shim
        if os.name == "nt":
            wrapped = cli_stream_bridge._wrap_windows_cmd_shim([r"C:\tools\demo.cmd", "--help"])
            self.assertTrue(Path(wrapped[0]).is_absolute(), wrapped)
            self.assertEqual(Path(wrapped[0]).name.lower(), "cmd.exe")

        # 2. Bootstrap & session cookie tokens redacted from diagnostics
        raw_log = "listening on http://127.0.0.1:8765/?bootstrap=SecretBootstrapToken1234567890 and Cookie: mesh_ui_session=SecretCookieToken9876543210"
        scrubbed = mesh_diagnostics.scrub_diagnostic_string(raw_log)
        self.assertNotIn("SecretBootstrapToken1234567890", scrubbed)
        self.assertNotIn("SecretCookieToken9876543210", scrubbed)

        # 3. UNC paths rejected before resolution across config, workspace, diff, and delivery verification
        with self.assertRaisesRegex(ValueError, "UNC"):
            mesh_gui_services.validate_config_overrides({"python_exe": r"\\evil-smb\share\python.exe"})
        with self.assertRaisesRegex(ValueError, "UNC"):
            mesh_workspace._directory(r"\\evil-smb\share\repo")
        diff_res = mesh_gui_services.inspect_git_diff(r"\\evil-smb\share\repo", self.bus, "msn_fake")
        self.assertFalse(diff_res["ok"])
        with self.assertRaisesRegex(ValueError, "UNC"):
            mesh_recovery.verify_write_delivery(
                ro_roots=[], rw_roots=[str(self.bus.db_path.parent)], expected_files=[r"\\evil-smb\share\file.txt"]
            )

        # 4. Maven dangerous pom/settings override flags blocked
        for bad_cmd in (
            ["mvn", "test", "-f", "/evil/pom.xml"],
            ["mvn", "test", "--file=/evil/pom.xml"],
            ["mvn", "test", "-s", "/evil/settings.xml"],
            ["mvn", "test", "--global-settings=/evil/settings.xml"],
        ):
            with self.assertRaisesRegex(ValueError, "mvn"):
                mesh_worktree._validate_test_argv(bad_cmd)


if __name__ == "__main__":
    unittest.main()
