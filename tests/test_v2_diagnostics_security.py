"""v2.0 Diagnostics redaction, HTTP security headers, config validation, concurrent MCP, and cross-platform ownership tests."""
from __future__ import annotations

import io
import json
import os
import subprocess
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
from zipfile import ZipFile

from bridge_bus import BridgeBus
import bridge_config
import bridge_gui
from bridge_mcp import BridgeMCPServer
from mesh_diagnostics import build_redacted_diagnostics, export_diagnostic_bundle
from mesh_gui_services import validate_config_overrides
import agent_discovery
import setup_bridge

ROOT = Path(__file__).resolve().parents[1]


class V2DiagnosticsAndSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="mesh-v2-sec-")
        self.root = Path(self._tmp.name).resolve()
        self.db = self.root / "sec.db"
        self.bus = BridgeBus(str(self.db))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_diagnostic_bundle_redacts_secrets_home_paths_and_chat_bodies(self) -> None:
        secret_body = "PRIVATE_CHAT_PAYLOAD_NEVER_EXPORT_987654"
        self.bus.send_message(sender="user", recipient="codex", body=secret_body)
        fake_state = self.root / "state"
        fake_state.mkdir()
        home_str = str(Path.home())
        (fake_state / "desktop_app.log").write_text(
            f"Started under {home_str}\\secret-project and C:\\Users\\Jane Doe\\work with key sk-abcdef1234567890abcdef1234567890 "
            "ghp_1234567890abcdefghij1234567890 AKIAIOSFODNN7EXAMPLE Bearer abcdefghijklmnopqrstuvwxyz0123456789\n",
            encoding="utf-8",
        )
        self.bus.record_adapter_handshake(
            "dsh",
            protocol_version="2.0",
            adapter_version="1.8.3",
            runtime_plugin_version="1.8.3",
            transport=f"{home_str}\\custom_transport",
            capabilities={"streaming": True},
        )
        cfg = {**bridge_config.get_config(), "state_dir": str(fake_state)}
        snap_default = build_redacted_diagnostics(self.bus, cfg=cfg)
        self.assertTrue(snap_default["ok"])
        self.assertFalse(snap_default["logs_included"])
        self.assertEqual(snap_default["log_tail"], [])
        self.assertEqual(snap_default["db"]["integrity"], "ok")
        self.assertEqual(snap_default["db"]["schema_revision"], 2)

        # C1: Default bundle exports only structured metadata (no free-text log_tail)
        bundle_default = self.root / "support_default.zip"
        meta_default = export_diagnostic_bundle(self.bus, bundle_default, cfg=cfg)
        self.assertFalse(meta_default["logs_included"])
        with ZipFile(bundle_default) as zf:
            self.assertFalse(any(n.endswith("redacted_log_tail.txt") for n in zf.namelist()))
            combined_def = "\n".join(zf.read(name).decode("utf-8") for name in zf.namelist())
        self.assertNotIn("secret-project", combined_def)
        self.assertNotIn("Jane Doe", combined_def)

        # Explicit opt-in include_logs=True includes redacted log tail with secrets & home paths scrubbed
        bundle_path = self.root / "support.zip"
        meta = export_diagnostic_bundle(self.bus, bundle_path, cfg=cfg, include_logs=True)
        self.assertTrue(meta["ok"] and meta["redacted"] and meta["logs_included"])
        with ZipFile(bundle_path) as zf:
            self.assertTrue(any(n.endswith("redacted_log_tail.txt") for n in zf.namelist()))
            combined = "\n".join(zf.read(name).decode("utf-8") for name in zf.namelist())
        self.assertNotIn(secret_body, combined)
        self.assertNotIn("sk-abcdef1234567890", combined)
        self.assertNotIn("ghp_1234567890abcdefghij", combined)
        self.assertNotIn("AKIAIOSFODNN7EXAMPLE", combined)
        self.assertNotIn("Jane Doe", combined)
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz0123456789", combined)
        if len(home_str) > 3:
            self.assertNotIn(home_str, combined)
        self.assertIn("[REDACTED]", combined)

    def test_cli_diagnostics_command_exports_zip_offline(self) -> None:
        out_zip = self.root / "cli-diag.zip"
        env = dict(os.environ, AI_BRIDGE_STATE_DIR=str(self.root / "s"), AI_BRIDGE_DB=str(self.db))
        res = subprocess.run(
            [sys.executable, "-B", str(ROOT / "bridge_cli.py"), "--db", str(self.db), "diagnostics", "--out", str(out_zip)],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", env=env, timeout=25,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["ok"] and out_zip.is_file())

    def test_validate_config_overrides_rejects_bad_max_hops(self) -> None:
        self.assertEqual(validate_config_overrides({"max_hops": 5})["max_hops"], 5)
        self.assertEqual(validate_config_overrides({"max_hops": "10"})["max_hops"], 10)
        for bad in ("abc", 0, -3, 999, True, 3.5):
            with self.assertRaises(ValueError):
                validate_config_overrides({"max_hops": bad})
        for bad_path in ("C:\\bad\x00path", "x" * 2000, "bad\npath"):
            with self.assertRaises(ValueError):
                validate_config_overrides({"dsh_home": bad_path})

    def test_http_csp_headers_get_error_boundary_and_modelpoll_auth(self) -> None:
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
        token = bridge_gui.BridgeGUIHandler.browser_token

        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
                csp = resp.headers.get("Content-Security-Policy", "")
                html_text = resp.read().decode("utf-8")
                self.assertIn("default-src 'self'", csp)
                self.assertIn("script-src-elem 'self' 'nonce-", csp)
                nonce = csp.split("script-src-elem 'self' 'nonce-", 1)[1].split("'", 1)[0]
                self.assertIn(f'<script nonce="{nonce}">', html_text)
                self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")
                self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")

            # Invalid after_seq must return structured JSON 400, not raw 500 HTML
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/thread/thr_x?after_seq=notanint",
                headers={"X-Mesh-Session": token},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 400)
            err_body = json.loads(ctx.exception.read().decode("utf-8"))
            self.assertFalse(err_body["ok"])
            self.assertIn("error_code", err_body)

            # Unregistered agent on /modelpoll must get 403
            ghost_tok = bridge_config.mesh_agent_token("ghost-agent")
            req2 = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/mesh/ghost-agent/modelpoll",
                headers={"Authorization": f"Bearer {ghost_tok}"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx2:
                urllib.request.urlopen(req2, timeout=5)
            self.assertEqual(ctx2.exception.code, 403)

            # /api/diagnostics/bundle returns a valid ZIP
            req3 = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/diagnostics/bundle",
                headers={"X-Mesh-Session": token},
            )
            with urllib.request.urlopen(req3, timeout=10) as zresp:
                self.assertEqual(zresp.headers.get("Content-Type"), "application/zip")
                with ZipFile(io.BytesIO(zresp.read())) as zf:
                    self.assertTrue(any(n.endswith("diagnostics.json") for n in zf.namelist()))
        finally:
            server.shutdown()
            server.server_close()
            bridge_gui.BridgeGUIHandler.bus = old_bus
            bridge_gui.BridgeGUIHandler.codex_worker = old_cx
            bridge_gui.BridgeGUIHandler.cli_worker = old_cli

    def test_mcp_concurrent_ping_not_blocked_by_wait_and_honors_cancelled(self) -> None:
        srv = BridgeMCPServer("codex", db_path=str(self.db))
        # Pre-cancel request id 99 via notification
        srv.handle_rpc({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 99}})
        cancelled_resp = srv.handle_rpc({
            "jsonrpc": "2.0", "id": 99, "method": "tools/call",
            "params": {"name": "bridge_status", "arguments": {}},
        })
        self.assertEqual(cancelled_resp["error"]["code"], -32800)

        # Concurrent ping completes while bridge_wait_for_message is waiting, AND in-flight
        # notifications/cancelled wakes a 30s wait immediately instead of hanging until timeout!
        wait_req = json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "bridge_wait_for_message", "arguments": {"timeout_sec": 30}},
        }) + "\n"
        ping_req = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}}) + "\n"
        cancel_notif = json.dumps({
            "jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1},
        }) + "\n"
        stdin = io.BytesIO((wait_req + ping_req + cancel_notif).encode("utf-8"))
        stdout = io.BytesIO()
        t0 = time.monotonic()
        srv.serve_stdio(stdin, stdout)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 3.0, f"serve_stdio hung for {elapsed:.2f}s despite cancel+EOF")
        lines = [json.loads(l) for l in stdout.getvalue().decode("utf-8").splitlines() if l.strip()]
        by_id = {l["id"]: l for l in lines}
        self.assertEqual(set(by_id.keys()), {1, 2})
        self.assertEqual(lines[0]["id"], 2, "ping (id=2) should respond before cancelled wait (id=1)")
        self.assertEqual(by_id[1]["error"]["code"], -32800)

        # Non-dict params returns JSON-RPC -32602 cleanly
        bad_params = srv.handle_rpc({"jsonrpc": "2.0", "id": 5, "method": "ping", "params": ["not", "a", "dict"]})
        self.assertEqual(bad_params["error"]["code"], -32602)
        # Unhashable id / requestId must never crash with TypeError
        bad_id = srv.handle_rpc({"jsonrpc": "2.0", "id": [], "method": "tools/call", "params": {"name": "bridge_status"}})
        self.assertEqual(bad_id["error"]["code"], -32600)
        bad_cancel = srv.handle_rpc({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": {"k": "v"}}})
        self.assertIsNone(bad_cancel)

        # C2: Oversized MCP batch rejected with -32600
        big_batch = json.dumps([{"jsonrpc": "2.0", "id": i, "method": "ping", "params": {}} for i in range(60)]) + "\n"
        out_batch = io.BytesIO()
        srv.serve_stdio(io.BytesIO(big_batch.encode("utf-8")), out_batch)
        batch_resp = json.loads(out_batch.getvalue().decode("utf-8").splitlines()[0])
        self.assertEqual(batch_resp["error"]["code"], -32600)

    def test_cross_platform_frozen_binary_ownership_without_exe_suffix(self) -> None:
        posix_bin = (setup_bridge.ROOT / "AI-Harness-Mesh").as_posix()
        entry = {"command": posix_bin, "args": ["--mcp", "--agent", "cursor"]}
        self.assertTrue(agent_discovery._mesh_managed_stdio(entry))
        self.assertTrue(agent_discovery._current_install(entry))
        toml_reg = f'command = "{posix_bin}"\nargs = ["--mcp", "--agent", "codex"]\n'
        self.assertTrue(setup_bridge._is_mesh_registration(toml_reg))
        self.assertTrue(setup_bridge._belongs_to_install(toml_reg, "codex", {}))

    def test_preflight_detects_missing_or_empty_dsh_agent_token_file(self) -> None:
        from mesh_preflight import plugin_preflight

        dsh_home = self.root / "dsh_pf"
        web_profile = dsh_home / "profiles" / "web"
        web_profile.mkdir(parents=True)
        (web_profile / "cordis.patch.yml").write_text("[]\n", encoding="utf-8")
        state_dir = self.root / "pf_state"
        cfg = {
            "python_exe": sys.executable,
            "db_path": str(self.db),
            "dsh_home": str(dsh_home),
            "agy_config_dir": str(self.root / "agy"),
            "codex_home": str(self.root / "codex"),
            "state_dir": str(state_dir),
            "console_url": "http://127.0.0.1:43211",
        }
        with patch.object(setup_bridge, "get_config", return_value=cfg), \
                patch.object(setup_bridge, "STATE_DIR", state_dir), \
                patch.object(setup_bridge, "mesh_agent_token", return_value="tok_pf_dummy"):
            setup_bridge.install_dsh_integration()
        self.assertEqual(plugin_preflight(cfg)["dsh"]["status"], "ok")
        tok_file = state_dir / "tokens" / "dsh.token"
        self.assertTrue(tok_file.is_file())
        tok_file.unlink()
        pf_missing = plugin_preflight(cfg)["dsh"]
        self.assertEqual(pf_missing["status"], "warning")
        self.assertIn("令牌文件", pf_missing["detail"])

    def test_en_ui_notice_translates_plugin_version_drift_warning(self) -> None:
        from mesh_capabilities import detect_plugin_drift
        from mesh_i18n import UI_SCRIPT

        drift = detect_plugin_drift("dsh", {"runtime_plugin_version": "1.8.3"})
        self.assertIsNotNone(drift)
        script = (
            "const localStorage = { getItem: () => 'en', setItem: () => {} };\n"
            + UI_SCRIPT
            + "\nconsole.log(uiNotice(" + json.dumps(drift["message"]) + "));\n"
        )
        res = subprocess.run(["node"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = res.stdout.strip()
        self.assertIn("dsh · Running plugin version (1.8.3)", out)
        self.assertFalse(any("\u4e00" <= ch <= "\u9fff" for ch in out), f"Untranslated CJK in: {out}")


if __name__ == "__main__":
    unittest.main()
