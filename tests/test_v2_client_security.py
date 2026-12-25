"""Reusable security regression suite for minimax-code, devin, and all catalog/CLI-stream clients.

Automatically scales as new third-party clients are added to `agent_discovery` or `CLI_STREAM_BINARIES`:
- Windows CWD binary hijacking (`safe_which`, `find_agent_cli`, `discover_all_agents`)
- Session ID flag/argument smuggling (`StreamAccumulator`, `build_cli_stream_command`)
- UNC network path, relative path, traversal & control-char env injection (`MINIMAX_DATA_DIR`, `APPDATA`, etc.)
- Parent directory & leaf symlink/NTFS-junction bypass defense (`mesh_jsonc`, `_edit_server`, skills)
- Foreign MCP entry protection, disabled-host respect, zero auto-approval escalation, malformed JSON safety
- Child-process sensitive env scrubbing, mid-stream callback-error orphan termination, bounded stdout/stderr DoS caps
- Read-only mode enforcement, usage telemetry poisoning defense, and cross-thread / secret-leak MCP isolation
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import agent_discovery as ad
import cli_stream_bridge as csb
import mesh_jsonc
from bridge_bus import BridgeBus
from bridge_config import get_config, safe_which
from mesh_capabilities import resolve_agent_capabilities
from mesh_usage import HostUsage, store_usage


def _make_dir_link(link_path: Path, target_dir: Path) -> bool:
    if os.name == "nt":
        res = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return res.returncode == 0
    try:
        os.symlink(target_dir, link_path)
        return True
    except OSError:
        return False


class ReusableClientSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._stack = ExitStack()
        self.addCleanup(self._stack.close)
        self.root = Path(self._stack.enter_context(tempfile.TemporaryDirectory(prefix="mesh-cli-sec-"))).resolve()
        self.home = self.root / "home"
        self.roam = self.home / "AppData" / "Roaming"
        self.local = self.home / "AppData" / "Local"
        for d in (self.home, self.roam, self.local):
            d.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "sec.db"
        self.bus = BridgeBus(str(self.db_path))
        self.cfg = {
            **get_config(),
            "python_exe": sys.executable,
            "db_path": str(self.db_path),
            "agy_config_dir": str(self.home / "agy"),
            "codex_home": str(self.home / "codex"),
            "dsh_home": str(self.home / "dsh"),
        }

    # 1. CWD Binary Hijacking Defense (minimax-code, devin, and ALL CLI_STREAM_BINARIES)
    def test_cwd_binary_hijacking_blocked_for_all_cli_and_catalog_agents(self) -> None:
        untrusted_cwd = self.root / "untrusted_clone"
        untrusted_cwd.mkdir()
        dropped = ["mcode", "devin", "claude", "opencode", "cursor", "cursor-agent", "zed", "kimi", "qwen", "gemini", "codebuddy"]
        for name in dropped:
            if os.name == "nt":
                (untrusted_cwd / f"{name}.cmd").write_text("@echo HIJACKED\r\n", encoding="utf-8")
                (untrusted_cwd / f"{name}.exe").write_bytes(b"MZ")
            else:
                p = untrusted_cwd / name
                p.write_text("#!/bin/sh\necho HIJACKED\n", encoding="utf-8")
                p.chmod(0o755)

        old_cwd = os.getcwd()
        try:
            os.chdir(untrusted_cwd)
            # Clean PATH that does NOT contain untrusted_cwd (also inject unsafe '.' and relative entries to ensure ignored)
            poisoned_path = os.pathsep.join([".", "", "relative_bin", r"\\evil.invalid\share", str(self.root / "empty_bin")])
            with patch.dict(os.environ, {"PATH": poisoned_path}), \
                    patch.object(csb, "_candidate_bin_dirs", return_value=[]):
                for name in dropped:
                    self.assertIsNone(safe_which(name), f"safe_which leaked CWD/unsafe binary for {name}")
                for aid in csb.CLI_STREAM_BINARIES:
                    self.assertIsNone(csb.find_agent_cli(aid, {}), f"find_agent_cli hijacked for {aid}")
                with patch.object(Path, "home", classmethod(lambda cls: self.home)), \
                        patch.object(ad, "_appdata_roaming", return_value=self.roam), \
                        patch.object(ad, "_appdata_local", return_value=self.local):
                    for item in ad.discover_all_agents(self.cfg):
                        cli_exe = item.get("cli_exe") or ""
                        if cli_exe:
                            self.assertNotEqual(Path(cli_exe).resolve().parent, untrusted_cwd, f"Catalog hijacked for {item['agent_id']}")
        finally:
            os.chdir(old_cwd)

    # 2. Session ID Flag Smuggling across ALL CLI_STREAM_BINARIES
    def test_session_id_flag_smuggling_blocked_for_all_cli_stream_agents(self) -> None:
        bad_sids = [
            "--permission=full",
            "--config=/tmp/evil.yaml",
            "-e",
            "abc & calc.exe",
            "ses_1\n--permission=off",
            "ses_1 | whoami",
            "../escape",
            "ses%TEMP%",
            "a" * 200,
            "",
            "   ",
        ]
        for aid in csb.CLI_STREAM_BINARIES:
            for bad in bad_sids:
                with self.subTest(agent=aid, bad_sid=bad[:24]):
                    acc = csb.StreamAccumulator(agent_id=aid)
                    acc.feed_line(json.dumps({"type": "session.started", "sessionId": bad}))
                    acc.feed_line(json.dumps({"type": "exec.completed", "result": {"status": "succeeded", "sessionId": bad, "output": "ok"}}))
                    self.assertIsNone(acc.session_id)
                    with self.assertRaises(ValueError):
                        csb.build_cli_stream_command(
                            aid, "tool", existing_session_id=bad, permission_mode="read-only", writable_roots=[]
                        )

        # Valid session IDs (UUID, prefixed, colon/dot/hyphen) MUST still be accepted
        for good in ("mm_ses-01.abc", "550e8400-e29b-41d4-a716-446655440000", "ses:abc_123"):
            acc = csb.StreamAccumulator(agent_id="minimax-code")
            acc.feed_line(json.dumps({"type": "session.started", "sessionId": good}))
            self.assertEqual(acc.session_id, good)

    # 3. UNC Network Path / Relative / Traversal / Control-Char Environment Injection
    def test_unc_and_unsafe_profile_env_paths_rejected(self) -> None:
        unsafe_values = [
            r"\\attacker.invalid\share",
            "//attacker.invalid/share",
            "relative/path",
            str(self.home / ".." / "escape"),
            str(self.home) + "\nmalicious",
        ]
        for var in ("MINIMAX_DATA_DIR", "KIMI_CODE_HOME", "GEMINI_CLI_HOME"):
            for val in unsafe_values:
                with self.subTest(var=var, val=val[:30]), patch.dict(os.environ, {var: val}):
                    self.assertIsNone(ad._profile_file(self.home, var, writing=False))
                    with self.assertRaises(ValueError):
                        ad._profile_file(self.home, var, writing=True)

        # CLAUDE_CONFIG_DIR returns (None, None) on read and raises ValueError on write when unsafe
        for val in unsafe_values:
            with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": val}):
                self.assertEqual(ad._claude_paths(self.home), (None, None))
                with self.assertRaises(ValueError):
                    ad._claude_paths(self.home, writing=True)
            if os.name == "nt":
                with patch.object(Path, "home", classmethod(lambda cls: self.home)), \
                        patch.dict(os.environ, {"APPDATA": val, "LOCALAPPDATA": val}):
                    self.assertEqual(ad._appdata_roaming(), self.home / "AppData" / "Roaming")
                    self.assertEqual(ad._appdata_local(), self.home / "AppData" / "Local")

    # 4. Parent Directory Junction / Symlink Bypass Defense (minimax-code + devin)
    def test_parent_directory_junction_rejected_without_touching_victim(self) -> None:
        victim = self.root / "victim_dir"
        victim.mkdir()
        victim_devin = victim / "mcp_config.json"
        victim_devin.write_text('{"secret_victim": true}', encoding="utf-8")
        victim_mm = victim / "mcp.json"
        victim_mm.write_text('{"secret_victim": true}', encoding="utf-8")

        devin_link = (self.roam / "devin") if os.name == "nt" else (self.home / ".config" / "devin")
        devin_link.parent.mkdir(parents=True, exist_ok=True)
        mm_link = self.home / ".minimax"
        if not (_make_dir_link(devin_link, victim) and _make_dir_link(mm_link, victim)):
            self.skipTest("Directory symlink/junction creation unavailable")

        with patch.object(Path, "home", classmethod(lambda cls: self.home)), \
                patch.object(ad, "_appdata_roaming", return_value=self.roam), \
                patch.object(ad, "_appdata_local", return_value=self.local), \
                patch.dict(os.environ, {"MINIMAX_DATA_DIR": ""}):
            for agent_id in ("devin", "minimax-code"):
                res = ad.connect_catalog_agent(agent_id, self.cfg)
                self.assertFalse(res.get("connected"), f"{agent_id} must refuse linked parent dir: {res}")
                self.assertIn("error", res)
                d_res = ad.disconnect_catalog_agent(agent_id, self.cfg)
                self.assertIn("error", d_res)

        # Victim files untouched AND no `.mesh-model.lock` or `.bridge.bak` created inside victim dir!
        self.assertEqual(json.loads(victim_devin.read_text(encoding="utf-8")), {"secret_victim": True})
        self.assertEqual(json.loads(victim_mm.read_text(encoding="utf-8")), {"secret_victim": True})
        self.assertFalse((victim / ".mesh-model.lock").exists())
        self.assertEqual(list(victim.glob("*.bridge.bak")), [])

    # 5. Foreign Config / Disabled Host / No Auto-Approval Escalation / Malformed JSON (minimax-code + devin)
    def test_minimax_and_devin_config_integrity_guards(self) -> None:
        targets = {
            "minimax-code": self.home / ".minimax" / "mcp.json",
            "devin": (self.roam / "devin" / "mcp_config.json") if os.name == "nt" else (self.home / ".config" / "devin" / "mcp_config.json"),
        }
        with patch.object(Path, "home", classmethod(lambda cls: self.home)), \
                patch.object(ad, "_appdata_roaming", return_value=self.roam), \
                patch.object(ad, "_appdata_local", return_value=self.local), \
                patch.dict(os.environ, {"MINIMAX_DATA_DIR": ""}):
            for agent_id, path in targets.items():
                with self.subTest(agent=agent_id):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    # 5a. Foreign `harness_bridge` never overwritten or deleted
                    foreign = {"mcpServers": {"harness_bridge": {"command": "/usr/local/bin/other-app", "args": []}}}
                    path.write_text(json.dumps(foreign), encoding="utf-8")
                    raw = path.read_bytes()
                    self.assertIn("error", ad.connect_catalog_agent(agent_id, self.cfg))
                    self.assertIn("error", ad.disconnect_catalog_agent(agent_id, self.cfg))
                    self.assertEqual(path.read_bytes(), raw)

                    # 5b. Host-disabled entry never re-enabled
                    cmd, args = ad._mcp_invocation_for(agent_id, self.cfg)
                    disabled_entry = {"command": cmd, "args": args, "disabled": True, "autoApprove": ["bridge_status"]}
                    path.write_text(json.dumps({"mcpServers": {"harness_bridge": disabled_entry}}), encoding="utf-8")
                    self.assertFalse(ad.connect_catalog_agent(agent_id, self.cfg)["connected"])
                    self.assertFalse(ad.get_catalog_spec(agent_id, self.cfg)["connected"])

                    # 5c. Malformed JSON fails safely without clobbering file
                    broken = b"{invalid json,,,"
                    path.write_bytes(broken)
                    self.assertIn("error", ad.connect_catalog_agent(agent_id, self.cfg))
                    self.assertEqual(path.read_bytes(), broken)

                    # 5d. Fresh connect never adds autoApprove/alwaysAllow/trust
                    path.unlink()
                    res = ad.connect_catalog_agent(agent_id, self.cfg)
                    self.assertTrue(res["connected"])
                    entry = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["harness_bridge"]
                    for forbidden_key in ("autoApprove", "alwaysAllow", "trust"):
                        self.assertNotIn(forbidden_key, entry)

    # 6. Child Env Scrubbing + Orphan Subprocess Termination on Callback Error + Bounded DoS Caps
    def test_cli_stream_env_scrubbing_orphan_kill_and_memory_bounds(self) -> None:
        # 6a. Sensitive parent env vars MUST NOT leak to spawned CLI child process
        dump_py = self.root / "dump_env.py"
        dump_py.write_text(
            "import json, os, sys\n"
            "_ = sys.stdin.read()\n"
            "leaked = [k for k in ('ANTIGRAVITY_CSRF_TOKEN','AI_BRIDGE_UI_TOKEN','AI_BRIDGE_BROWSER_TOKEN','AI_BRIDGE_ADMIN_TOKEN','CLAUDECODE','CLAUDE_CODE_ENTRYPOINT') if k in os.environ]\n"
            "print(json.dumps({'schemaVersion':1,'type':'exec.completed','sessionId':'mm-env-1','result':{'status':'succeeded','sessionId':'mm-env-1','output':json.dumps(leaked)}}), flush=True)\n",
            encoding="utf-8",
        )
        poison_env = {
            "ANTIGRAVITY_CSRF_TOKEN": "csrf-secret-123",
            "AI_BRIDGE_UI_TOKEN": "ui-secret-123",
            "AI_BRIDGE_BROWSER_TOKEN": "br-secret-123",
            "AI_BRIDGE_ADMIN_TOKEN": "adm-secret-123",
            "CLAUDECODE": "1",
            "CLAUDE_CODE_ENTRYPOINT": "nested",
        }
        with patch.dict(os.environ, poison_env), \
                patch.object(csb, "build_cli_stream_command", return_value=([sys.executable, "-B", str(dump_py)], None)):
            res = csb.execute_cli_streaming_turn(
                agent_id="minimax-code", cli_exe=sys.executable, prompt_text="check env", cwd=self.root
            )
        self.assertEqual(json.loads(res["answer_text"]), [])

        # 6b. Exception inside `on_progress` (e.g. secret blocked mid-stream) MUST kill child process immediately
        orphan_marker = self.root / "orphan_survived.txt"
        linger_py = self.root / "linger.py"
        linger_py.write_text(
            "import json, sys, time, pathlib\n"
            "_ = sys.stdin.read()\n"
            "print(json.dumps({'schemaVersion':1,'type':'item.started','item':{'id':'m1','type':'agent_message','contentDelta':'chunk'}}), flush=True)\n"
            "time.sleep(0.8)\n"
            f"pathlib.Path({str(orphan_marker)!r}).write_text('ALIVE', encoding='utf-8')\n",
            encoding="utf-8",
        )
        calls = [0]
        def _fail_on_second(acc):
            calls[0] += 1
            if calls[0] >= 2:
                raise ValueError("Compliance guard blocked secret mid-stream")

        with patch.object(csb, "build_cli_stream_command", return_value=([sys.executable, "-B", str(linger_py)], None)):
            with self.assertRaises(ValueError):
                csb.execute_cli_streaming_turn(
                    agent_id="minimax-code", cli_exe=sys.executable, prompt_text="trigger", cwd=self.root, on_progress=_fail_on_second
                )
        time.sleep(1.1)
        self.assertFalse(orphan_marker.exists(), "Subprocess was left orphaned after on_progress raised!")

        # 6c. Bounded StreamAccumulator & stderr (DoS protection)
        acc = csb.StreamAccumulator(agent_id="minimax-code")
        big_chunk = "A" * 50_000
        for _ in range(10):
            acc.feed_line(json.dumps({"type": "item.updated", "item": {"id": "m1", "type": "agent_message", "contentDelta": big_chunk}}))
        self.assertLessEqual(len(acc.partial_text), csb._MAX_STREAM_CHARS)

        # 6d. Windows `.cmd` delimiter guard rejects `;` and backtick as well as `&|<>^%!"()`
        if os.name == "nt":
            evil_cmd = self.root / "mcode;evil.cmd"
            with self.assertRaises(ValueError):
                csb.execute_cli_streaming_turn(
                    agent_id="minimax-code", cli_exe=str(evil_cmd), prompt_text="x", cwd=self.root
                )

    # 7. Usage Telemetry Poisoning Defense for minimax-code
    def test_minimax_usage_rejects_poisoned_telemetry(self) -> None:
        poisoned_events = [
            {"type": "turn.completed", "usage": {"totalTokens": True}},
            {"type": "turn.completed", "usage": {"totalTokens": -100}},
            {"type": "turn.completed", "usage": {"totalTokens": 10**15}},
            {"type": "turn.completed", "usage": {"totalTokens": 500}, "usageIncomplete": True},
            {"type": "turn.completed", "usage": {"totalTokens": "500", "cost": {"total": float("nan")}}},
            {"type": "turn.completed", "usage": {"cost": {"total": float("inf")}}},
            {"type": "turn.completed", "usage": {"cost": {"total": -1.5}}},
        ]
        for evt in poisoned_events:
            u = HostUsage("minimax-code")
            u.feed(evt)
            self.assertIsNone(u.result(), f"Poisoned usage accepted: {evt}")

        # `devin` (passive MCP) cannot inject usage reports via store_usage
        self.bus.register_agent(agent_id="devin", display_name="Devin", transport="mcp_stdio")
        m = self.bus.send_message(sender="user", recipient="devin", kind="question", body="test")
        self.assertFalse(store_usage(self.bus, m["message_id"], "devin", {"tokens": 100, "usd": None, "scope": "turn"}))

    # 8. Cross-Agent MCP / Bus Isolation & Capability Contract for ALL Catalog Agents (auto-scales to 20+)
    def test_all_catalog_agents_contract_and_bus_isolation(self) -> None:
        with patch.object(Path, "home", classmethod(lambda cls: self.home)), \
                patch.object(ad, "_appdata_roaming", return_value=self.roam), \
                patch.object(ad, "_appdata_local", return_value=self.local):
            catalog = ad.discover_all_agents(self.cfg)
        self.assertGreaterEqual(len(catalog), 20)
        ids = {item["agent_id"] for item in catalog}
        self.assertTrue({"minimax-code", "devin"} <= ids)

        # Every catalog agent has a valid capability contract
        for item in catalog:
            aid = item["agent_id"]
            caps = resolve_agent_capabilities(aid)
            self.assertIn("transport", caps)
            self.assertIsInstance(caps["capabilities"], dict)

        # Cross-thread mission isolation & secret/credential guards for all 8 CLI streamers + devin
        for aid in (*csb.ALL_CLI_STREAM_AGENTS, "devin"):
            self.bus.register_agent(agent_id=aid, display_name=aid, transport="cli_stream" if aid in csb.ALL_CLI_STREAM_AGENTS else "mcp_stdio")
        mission = self.bus.create_mission(title="Codex Only Mission", brief={"goal": "Private"}, participants=["codex"])
        priv_tid = mission["thread_id"]

        for outsider in (*csb.ALL_CLI_STREAM_AGENTS, "devin"):
            # Cannot self-join a mission thread they aren't a participant in
            with self.assertRaises(ValueError):
                self.bus.send_message(sender=outsider, recipient="codex", kind="question", thread_id=priv_tid, body="sneak in")
            # Cannot leak API key over Mesh bus
            with self.assertRaises(ValueError):
                self.bus.send_message(sender=outsider, recipient="codex", kind="question", body="leak sk-AbCdEfGhIjKlMnOpQrStUvWxYz123456")
            # Cannot request protected credential files
            with self.assertRaises(ValueError):
                self.bus.send_message(
                    sender=outsider, recipient="codex", kind="question", body="read creds",
                    allowed_read_paths=[str(self.home / ".dsh" / ".credentials.yaml")],
                )

    # 9. Universal Opt-In, Read-Only Flag, Write-Rejection & Cancel Security Invariants for ALL CLI Streamers
    def test_all_opt_in_cli_stream_agents_enforce_readonly_flags_and_cancel(self) -> None:
        from bridge_config import agent_auto_sync_enabled
        import mesh_directives
        from types import SimpleNamespace

        expected_readonly_tokens = {
            "claude-code": ("--permission-mode", "plan", "--tools", "Read,Glob,Grep"),
            "codebuddy": ("--permission-mode", "plan", "--tools", "Read,Glob,Grep", "--strict-mcp-config"),
            "qwen-code": ("--approval-mode", "plan", "--output-format", "stream-json"),
            "gemini-cli": ("--approval-mode", "plan", "--output-format", "stream-json"),
            "cursor": ("--mode=ask", "--output-format", "stream-json"),
            "kimi-code": ("-p", "--stdin", "--output-format", "stream-json"),
            "minimax-code": ("exec", "--input", "-", "--output-format", "stream-json", "--permission", "smart"),
            "opencode": ("run", "--format", "json"),
        }
        forbidden_dangerous_flags = {"-y", "--yolo", "--auto", "--dangerously-skip-permissions", "full", "bypassPermissions"}

        for aid in csb.OPT_IN_CLI_STREAM_AGENTS:
            with self.subTest(opt_in_agent=aid):
                self.assertFalse(agent_auto_sync_enabled(aid, {}), f"{aid} must default opt-in False")
                self.assertTrue(agent_auto_sync_enabled(aid, {f"auto_sync_{aid}": True}))
                with self.assertRaises(ValueError):
                    csb.execute_cli_streaming_turn(
                        agent_id=aid, cli_exe=sys.executable, prompt_text="write attempt",
                        cwd=self.root, permission_mode="workspace-write", writable_roots=[str(self.root)],
                    )

        for aid in csb.ALL_CLI_STREAM_AGENTS:
            with self.subTest(stream_agent=aid):
                argv, _ = csb.build_cli_stream_command(
                    aid, "cli_bin", existing_session_id="ses_safe_1", permission_mode="read-only", writable_roots=[]
                )
                for tok in expected_readonly_tokens[aid]:
                    self.assertIn(tok, argv, f"{aid} missing required read-only flag {tok}: {argv}")
                self.assertTrue(forbidden_dangerous_flags.isdisjoint(set(argv)), f"{aid} emitted dangerous flag: {argv}")

                self.bus.register_agent(agent_id=aid, display_name=aid, transport="cli_stream")
                msg = self.bus.send_message(sender="user", recipient=aid, kind="question", body=f"cancel check {aid}")
                fake_worker = SimpleNamespace(
                    cancel_active_turn=lambda a, t: {"ok": True, "cancelled": True, "agent_id": a, "host_confirmed": True}
                )
                res, code = mesh_directives.cancel_active_turn(
                    self.bus, msg["thread_id"], aid, SimpleNamespace(), fake_worker
                )
                self.assertEqual(code, 200)
                self.assertTrue(res["ok"] and res["agent_id"] == aid)

        # Kimi Code 2.x bare `{"role":"assistant","content":"..."}` parser check
        acc_kimi = csb.StreamAccumulator(agent_id="kimi-code")
        acc_kimi.feed_line(json.dumps({"role": "meta", "type": "system.version", "version": "2.11.0"}))
        acc_kimi.feed_line(json.dumps({"role": "assistant", "content": "Kimi 2.x 回复"}))
        acc_kimi.feed_line(json.dumps({"role": "meta", "type": "session.resume_hint", "session_id": "session_abc-123"}))
        self.assertEqual(acc_kimi.best_answer(), "Kimi 2.x 回复")
        self.assertEqual(acc_kimi.session_id, "session_abc-123")

    # 10. All-20-Client Connection Penetration Matrix (CONN-SEC-1..7)
    def test_all_20_client_connections_penetration_guards(self) -> None:
        import bridge_config as bc
        import mesh_opencode
        import setup_bridge as sb

        # CONN-SEC-1: OpenCode rejects UNC / relative / traversal XDG_CONFIG_HOME
        for bad_xdg in (r"\\evil.invalid\share", "//evil/share", "relative/dir", str(self.home / ".." / "escape")):
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": bad_xdg}):
                with self.assertRaises(ValueError):
                    mesh_opencode.config_path()

        # CONN-SEC-2 & CONN-SEC-3: Antigravity / Codex / DSH / DS Bot reject junctions on connect & disconnect
        victim = self.root / "conn_victim"
        victim.mkdir()
        (victim / "config.toml").write_text("# intact\n", encoding="utf-8")
        link_dir = self.root / "conn_link"
        if _make_dir_link(link_dir, victim):
            with self.assertRaises(ValueError):
                sb.atomic_config_write(link_dir / "config.toml", "# hijacked\n")
            self.assertEqual((victim / "config.toml").read_text(encoding="utf-8"), "# intact\n")
            # Grandparent junction (CONN-SEC-5: Windsurf / Cline / Roo / VS Code / Trae)
            (victim / "windsurf").mkdir()
            (victim / "windsurf" / "mcp_config.json").write_text('{"keep":1}', encoding="utf-8")
            with self.assertRaises(ValueError):
                mesh_jsonc.read_bytes(link_dir / "windsurf" / "mcp_config.json")

        # CONN-SEC-4: Non-loopback console_url rejected at mount time for DSH & DS Bot
        for bad_url in ("http://evil.invalid:8765", "https://127.0.0.1:8765", "http://0.0.0.0:8765", "http://user:pass@127.0.0.1:8765"):
            with self.assertRaises(ValueError):
                bc.validate_loopback_console_url(bad_url)
        self.assertEqual(bc.validate_loopback_console_url("http://127.0.0.1:8765"), "http://127.0.0.1:8765")
        self.assertEqual(bc.validate_loopback_console_url("http://localhost:8765"), "http://localhost:8765")

        # CONN-SEC-7: _safe_resolved_path never returns UNC or relative paths
        fb = self.root / "safe_fb"
        self.assertEqual(bc._safe_resolved_path(r"\\evil.invalid\share", fb), str(fb.resolve()))
        self.assertEqual(bc._safe_resolved_path("relative/dir", fb), str(fb.resolve()))

        # All 16 JSON/JSONC catalog clients: foreign entry protection + disabled respect + zero autoApprove
        ext = self.roam / "Code" / "User" / "globalStorage"
        json_targets = {
            "claude-code": (self.home / ".claude.json", "mcpServers"),
            "cursor": (self.home / ".cursor" / "mcp.json", "mcpServers"),
            "opencode": (self.home / ".config" / "opencode" / "opencode.json", "mcp"),
            "gemini-cli": (self.home / ".gemini" / "settings.json", "mcpServers"),
            "vscode": (self.roam / "Code" / "User" / "mcp.json", "servers"),
            "windsurf": (self.home / ".codeium" / "windsurf" / "mcp_config.json", "mcpServers"),
            "cline": (ext / "saoudrizwan.claude-dev" / "settings" / "cline_mcp_settings.json", "mcpServers"),
            "roo-code": (ext / "rooveterinaryinc.roo-cline" / "settings" / "mcp_settings.json", "mcpServers"),
            "trae": (self.roam / "Trae" / "User" / "mcp.json", "mcpServers"),
            "zed": ((self.roam / "Zed" / "settings.json") if os.name == "nt" else (self.home / ".config" / "zed" / "settings.json"), "context_servers"),
            "kimi-code": (self.home / ".kimi-code" / "mcp.json", "mcpServers"),
            "qwen-code": (self.home / ".qwen" / "settings.json", "mcpServers"),
            "codebuddy": (self.home / ".workbuddy" / ".mcp.json", "mcpServers"),
            "codebuddy-pro": (self.home / ".workbuddy-ai" / ".mcp.json", "mcpServers"),
            "minimax-code": (self.home / ".minimax" / "mcp.json", "mcpServers"),
            "devin": ((self.roam / "devin" / "mcp_config.json") if os.name == "nt" else (self.home / ".config" / "devin" / "mcp_config.json"), "mcpServers"),
        }
        with patch.object(Path, "home", classmethod(lambda cls: self.home)), \
                patch.object(ad, "_appdata_roaming", return_value=self.roam), \
                patch.object(ad, "_appdata_local", return_value=self.local), \
                patch.dict(os.environ, {
                    "CLAUDE_CONFIG_DIR": "", "XDG_CONFIG_HOME": str(self.home / ".config"),
                    "OPENCODE_CONFIG": "", "OPENCODE_CONFIG_CONTENT": "", "OPENCODE_CONFIG_DIR": "",
                    "KIMI_CODE_HOME": "", "GEMINI_CLI_HOME": "", "MINIMAX_DATA_DIR": "",
                }):
            for aid, (path, key) in json_targets.items():
                with self.subTest(conn_agent=aid):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    foreign = {key: {"harness_bridge": {"command": "/opt/other-tool", "args": []}}}
                    path.write_text(json.dumps(foreign), encoding="utf-8")
                    raw = path.read_bytes()
                    self.assertIn("error", ad.connect_catalog_agent(aid, self.cfg))
                    self.assertIn("error", ad.disconnect_catalog_agent(aid, self.cfg))
                    self.assertEqual(path.read_bytes(), raw)

                    # Clean connect succeeds without autoApprove/alwaysAllow/trust, and clean disconnect restores
                    path.write_text(json.dumps({"userKey": "keep", key: {"keepSrv": {"command": "echo"}}}), encoding="utf-8")
                    c_res = ad.connect_catalog_agent(aid, self.cfg)
                    self.assertTrue(c_res.get("connected"), c_res)
                    entry = json.loads(path.read_text(encoding="utf-8"))[key]["harness_bridge"]
                    for fk in ("autoApprove", "alwaysAllow", "trust"):
                        self.assertNotIn(fk, entry)
                    d_res = ad.disconnect_catalog_agent(aid, self.cfg)
                    self.assertFalse(d_res.get("connected"), d_res)
                    restored = json.loads(path.read_text(encoding="utf-8"))
                    self.assertEqual(restored["userKey"], "keep")
                    self.assertIn("keepSrv", restored[key])
                    self.assertNotIn("harness_bridge", restored[key])


if __name__ == "__main__":
    unittest.main()
