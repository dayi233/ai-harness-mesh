"""Offline installation/migration tests; no external profile or host required."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import setup_bridge as setup
from mesh_preflight import plugin_preflight


class Preflight(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        # Match get_config(), which expands Windows short paths before installation.
        # On hosted Windows runners TEMP may contain an 8.3 profile name.
        self.root = Path(work.name).resolve() / "测试目录 with spaces"
        self.cfg = {"python_exe": sys.executable, "db_path": str(self.root / "test.db"),
                    "dsh_home": str(self.root / "dsh"), "agy_config_dir": str(self.root / "agy"),
                    "console_url": "http://127.0.0.1:43210"}
        self.profile = self.root / "dsh/profiles/web"
        self.plugin = self.root / "agy/plugins/ai-harness-bridge"
        self.sidecar = self.plugin / "sidecars/mesh-listener/sidecar.json"
        for obj in (patch.object(setup, "get_config", return_value=self.cfg),
                    patch.object(setup, "STATE_DIR", self.root / "state"),
                    patch.object(setup, "mesh_agent_token", return_value="local-dummy")):
            obj.start()
            self.addCleanup(obj.stop)

    def check(self, name, expected):
        result = plugin_preflight(self.cfg)
        self.assertNotIn("local-dummy", str(result))
        self.assertNotIn("测试目录", str(result))
        self.assertEqual(result[name]["status"], expected, result)

    def test_codex_mcp_registration(self):
        directory = self.root / "codex"
        directory.mkdir(parents=True)
        self.cfg.update(codex_home=str(directory))
        self.check("codex", "missing")
        setup.install_codex_integration()
        self.check("codex", "ok")
        config = directory / "config.toml"
        content = config.read_text(encoding="utf-8")
        config.write_text(content.replace("test.db", "other.db"), encoding="utf-8")
        self.check("codex", "warning")
        setup.install_codex_integration()
        self.check("codex", "ok")

    def test_agy_uninstall_keeps_a_recoverable_copy(self):
        setup.install_antigravity_plugin()
        (self.plugin/"local-note.md").write_text("custom")
        self.assertTrue(setup.uninstall_antigravity_plugin()["removed"])
        self.check("antigravity", "missing")
        backups = self.root / "agy/mesh-backups"
        self.assertEqual(next(backups.glob("antigravity-uninstall-*/local-note.md")).read_text(), "custom")

    def test_match_encoded_launcher_path_in_three_hosts(self):
        for agent in ("codex", "antigravity", "dsh"):
            for compiled in (False, True):
                for escaped in (True, False):
                    with self.subTest(agent=agent, compiled=compiled, escaped=escaped):
                        exe = (self.root / "AI-Harness-Mesh.exe").as_posix()
                        script = (self.root / "bridge_mcp.py").as_posix()
                        command = exe if compiled else sys.executable
                        args = (["--mcp"] if compiled else ["-X", "utf8", script]) + ["--agent", agent]
                        encode = lambda x: json.dumps(x, ensure_ascii=escaped)
                        if agent == "antigravity":
                            block = encode({"mcpServers":{"bridge":{"command":command, "args":args}}})
                        elif agent == "codex":
                            block = "command = " + encode(command) + "\nargs = " + encode(args)
                        else:
                            block = "  command: " + encode(command) + "\n  args:\n" + "".join(
                                "    - " + encode(value) + "\n" for value in args)
                        with patch.object(setup, "ROOT", self.root):
                            self.assertTrue(setup._belongs_to_install(block, agent, self.cfg))
                        with patch.object(setup, "ROOT", self.root / "other"):
                            self.assertFalse(setup._belongs_to_install(block, agent, self.cfg))
                        with patch.object(setup, "ROOT", self.root):
                            changed = block.replace("AI-Harness-Mesh.exe", "AI-Harness-Mesh.exe.bak")
                            changed = changed.replace("bridge_mcp.py", "bridge_mcp.py.bak")
                            self.assertFalse(setup._belongs_to_install(changed, agent, self.cfg))

    def test_no_side_effects(self):
        self.check("antigravity", "missing")
        self.check("dsh", "missing")
        self.assertFalse(self.root.exists())

    def test_dsh(self):
        self.profile.mkdir(parents=True)
        file = self.profile / "cordis.patch.yml"
        file.write_text("[]\n", encoding="utf-8")
        self.check("dsh", "unknown")
        file.write_text("", encoding="utf-8")
        setup.install_dsh_integration()
        before = file.read_bytes()
        self.check("dsh", "ok")
        self.assertEqual(before, file.read_bytes())
        stale = before.replace(b"/lib/index.js", b"/lib/old.js")
        self.assertNotEqual(stale, before)
        file.write_bytes(stale)
        self.check("dsh", "warning")
        self.assertIn("流式插件路径已变更", plugin_preflight(self.cfg)["dsh"]["detail"])
        file.write_bytes(before)
        manifest = self.profile / "dsh-plugin-harness-bridge-v1/package.json"
        manifest.write_text('{"version":"0.1"}')
        self.check("dsh", "warning")
        setup.install_dsh_integration()
        self.check("dsh", "ok")
        (manifest.parent / "lib/index.js").unlink()
        self.check("dsh", "warning")

    def test_web_and_unlinked_custom_profiles_have_separate_results(self):
        self.profile.mkdir(parents=True)
        (self.profile / "cordis.patch.yml").write_text("")
        headless = self.profile.parent / "headless"
        headless.mkdir()
        (headless / "cordis.patch.yml").write_text("")
        setup.install_dsh_integration()
        other = self.profile.parent / "private-other"
        other.mkdir()
        path = other / "cordis.patch.yml"
        path.write_text("# keep private settings\n")
        check = plugin_preflight(self.cfg)["dsh"]
        self.assertEqual(check["status"], "ok")
        self.assertEqual([(p["profile"], p["status"]) for p in check["profiles"]],
                         [("Web", "ok"), ("Headless", "ok"), ("custom", "unlinked")])
        self.assertNotIn("private", str(check))
        self.assertEqual(path.read_text(), "# keep private settings\n")
        (self.profile/"dsh-plugin-harness-bridge-v1/lib/index.js").unlink()
        self.check("dsh", "warning")
        (self.profile / "cordis.patch.yml").write_text("")
        self.check("dsh", "unknown")

    def test_dsh_missing_bundle_does_not_claim_web_ready(self):
        self.profile.mkdir(parents=True)
        path = self.profile / "cordis.patch.yml"
        path.write_text("# local patch\n")
        with patch.object(setup, "_dsh_plugin_source", return_value=self.root / "absent"):
            with self.assertRaisesRegex(ValueError, "缺少 DSH"):
                setup.install_dsh_integration()
        self.assertEqual(path.read_text(), "# local patch\n")

    def test_model_appended_before_end_survives_reconnect_and_disconnect(self):
        self.profile.mkdir(parents=True)
        file = self.profile / "cordis.patch.yml"
        file.write_text("", encoding="utf-8")
        setup.install_dsh_integration()
        original = file.read_text(encoding="utf-8")
        model = ('# Keep model and reasoning setting\n- id: agent-default-model\n'
                 '  name: "@test/model"\n  config:\n    provider: local\n'
                 '    model: "example"\n    reasoningEffort: high\n')
        for mode in ("mcp", "stream"):
            for opening in (True,False):
                with self.subTest(mode=mode, opening=opening):
                    # The previous case uninstalled its plugin files as well.
                    file.write_text("", encoding="utf-8")
                    setup.install_dsh_integration()
                    begin = f"# --- BEGIN mesh-v1-cordis-{mode} ---"
                    end = f"# --- END mesh-v1-cordis-{mode} ---"
                    text = original.replace(end, model+"\n"+end)
                    if not opening:
                        text = text.replace(begin+"\n","")
                    file.write_text(text, encoding="utf-8")
                    self.check("dsh","ok")
                    self.assertTrue(setup.install_dsh_integration()["connected"])
                    first = file.read_text(encoding="utf-8")
                    self.assertIn(model.strip(), first)
                    self.assertLess(first.index(end), first.index("agent-default-model"))
                    self.assertEqual(first.count("agent-default-model"), 1)
                    setup.install_dsh_integration()
                    self.assertEqual(first, file.read_text(encoding="utf-8"))
                    self.assertFalse(setup.uninstall_dsh_integration()["connected"])
                    self.assertEqual(file.read_text(encoding="utf-8").strip(), model.strip())

    def test_siblings_inside_both_markers_preserve_order_and_crlf(self):
        self.profile.mkdir(parents=True)
        file = self.profile / "cordis.patch.yml"
        file.write_text("", encoding="utf-8")
        setup.install_dsh_integration()
        text = file.read_text(encoding="utf-8")
        begin = "# --- BEGIN mesh-v1-cordis-stream ---"
        end = "# --- END mesh-v1-cordis-stream ---"
        first = "- id: user-one\n  config:\n    x: 1\n"
        last = "- insert:\n    - id: user-two\n      name: custom\n"
        mixed = text.replace(begin+"\n", begin+"\n"+first).replace(end,last+end)
        normalized = setup.normalize_markers(mixed.replace("\n","\r\n"))
        self.assertEqual(setup.normalize_markers(normalized),normalized)
        self.assertIn(first.replace("\n","\r\n")+begin, normalized)
        self.assertIn(end+"\r\n"+last.replace("\n","\r\n"), normalized)

    def test_ambiguous_nested_unmanaged_plugin_prevents_replacement(self):
        self.profile.mkdir(parents=True)
        file = self.profile / "cordis.patch.yml"
        file.write_text("", encoding="utf-8")
        setup.install_dsh_integration()
        original = file.read_text(encoding="utf-8")
        end = "# --- END mesh-v1-cordis-stream ---"
        text = original.replace(end, "    - id: user-plugin\n      name: user-owned\n"+end)
        file.write_text(text, encoding="utf-8")
        for change in (setup.install_dsh_integration,setup.uninstall_dsh_integration):
            with self.assertRaises(ValueError):
                change()
            self.assertEqual(file.read_text(encoding="utf-8"),text)

    def test_reformatted_patch_retains_other_settings(self):
        self.profile.mkdir(parents=True)
        file = self.profile / "cordis.patch.yml"
        custom = "- insert:\n    - id: user-data\n      name: unchanged\n"
        file.write_text(custom)
        setup.install_dsh_integration()
        original = file.read_text(encoding="utf-8")
        text = original.replace("# --- BEGIN mesh-v1-cordis-mcp ---\n","")
        text = text.replace("# --- BEGIN mesh-v1-cordis-stream ---\n","")
        text = text.replace("bridge_mcp.py", "bridge_m\\\n            cp.py")
        text = text.replace("index.js", "index\\\n        .js").replace("disabled: false","disabled: true")
        file.write_text(text, encoding="utf-8")
        self.check("dsh", "ok")
        setup.install_dsh_integration()
        result = file.read_text(encoding="utf-8")
        self.assertEqual(result.count("id: mcp-harness-bridge"), 1)
        self.assertIn("disabled: true", result)
        self.assertTrue(result.startswith(custom))
        self.assertIn("# --- BEGIN mesh-v1-cordis-mcp", result)
        setup.install_dsh_integration()
        self.assertEqual(file.read_text(encoding="utf-8"),result)
        file.write_text(text, encoding="utf-8")
        self.assertFalse(setup.uninstall_dsh_integration()["connected"])
        self.assertEqual(file.read_text(encoding="utf-8"),custom)

    def test_ambiguous_profile_aborts(self):
        self.profile.mkdir(parents=True)
        file = self.profile / "cordis.patch.yml"
        file.write_text("- insert:\n    - id: mcp-harness-bridge\n      name: custom\n# --- END mesh-v1-cordis-mcp ---\n")
        old = file.read_bytes()
        self.check("dsh", "unknown")
        with self.assertRaises(ValueError):
            setup.install_dsh_integration()
        self.assertEqual(file.read_bytes(), old)

    def test_transient_windows_lock_on_dsh_stage(self):
        self.profile.mkdir(parents=True)
        destination = self.profile / "agent-plugin"
        config = self.profile / "cordis.patch.yml"
        rename = Path.rename
        blocked = []

        def busy_once(source, destination):
            if source.name == "new-0" and not blocked:
                blocked.append(destination)
                error = PermissionError("transient directory lock")
                error.winerror = 5
                raise error
            return rename(source, destination)

        with patch.object(Path, "rename", busy_once), patch.object(setup.time, "sleep") as pause:
            setup.replace_plugin_copies(setup.ROOT / "dsh-plugin-harness-bridge", (destination,),
                                        config, "installed", "")
        self.assertEqual(blocked, [destination])
        self.assertTrue((destination / "lib/index.js").is_file())
        self.assertEqual(config.read_bytes(), b"installed")
        pause.assert_any_call(0.05)

    def test_persistent_windows_lock_restores_previous_dsh_plugin(self):
        self.profile.mkdir(parents=True)
        destination = self.profile / "agent-plugin"
        destination.mkdir()
        (destination / "original").write_bytes(b"preserve")
        config = self.profile / "cordis.patch.yml"
        config.write_bytes(b"unchanged")
        rename = Path.rename
        attempted = []

        def busy(source, target):
            if source.name == "new-0":
                attempted.append(target)
                error = PermissionError("locked")
                error.winerror = 32
                raise error
            return rename(source, target)

        with patch.object(Path, "rename", busy), patch.object(setup.time, "sleep"), self.assertRaises(PermissionError):
            setup.replace_plugin_copies(setup.ROOT / "dsh-plugin-harness-bridge", (destination,),
                                        config, "changed", "unchanged")
        self.assertEqual(len(attempted), 5)
        self.assertEqual((destination / "original").read_bytes(), b"preserve")
        self.assertEqual(config.read_bytes(), b"unchanged")

    def test_rollback_all_profiles(self):
        self.profile.mkdir(parents=True)
        other = self.profile.parent/"headless"
        other.mkdir()
        for path in (other, self.profile):
            (path/"cordis.patch.yml").write_text("# initial\n")
        replace = setup.os.replace
        def locked(source, destination):
            if destination.name == "harness-bridge.md":
                raise PermissionError("locked skill")
            return replace(source,destination)
        with patch.object(setup.os,"replace",locked), self.assertRaises(PermissionError):
            setup.install_dsh_integration()
        for path in (other, self.profile):
            self.assertEqual((path/"cordis.patch.yml").read_text(), "# initial\n")
            self.assertFalse((path/"dsh-plugin-harness-bridge-v1").exists())

    def test_legacy_dsh_registration(self):
        self.profile.mkdir(parents=True)
        (self.profile / "cordis.patch.yml").write_text("- id: mcp-harness-bridge\n")
        self.check("dsh", "warning")

    def test_legacy_agy_and_backup(self):
        setup.install_antigravity_plugin()
        self.check("antigravity", "ok")
        data = json.loads(self.sidecar.read_text(encoding="utf-8"))
        data["args"][2] = str(self.root / "stale/agy_sidebar_bridge.py")
        data["args"].extend(["--model", "test-medium", "--poll-interval=2"])
        data["customSetting"] = "local-dummy"
        self.sidecar.write_text(json.dumps(data))
        old = self.sidecar.read_bytes()
        self.check("antigravity", "warning")
        self.assertEqual(self.sidecar.read_bytes(), old)
        setup.install_antigravity_plugin()
        self.assertEqual(json.loads(self.sidecar.read_text(encoding="utf-8"))["customSetting"],"local-dummy")
        self.assertEqual(json.loads(self.sidecar.read_text(encoding="utf-8"))["args"][-2:],
                         ["--model=test-medium", "--poll-interval=2"])
        self.assertEqual(next((self.root / "agy/mesh-backups").glob("*/sidecar.json")).read_bytes(), old)
        self.check("antigravity", "ok")
        self.sidecar.unlink()
        self.check("antigravity", "warning")

    def test_invalid_manifest_aborts_before_write(self):
        setup.install_antigravity_plugin()
        self.sidecar.write_text("bad data local-dummy")
        manifest = self.plugin / "plugin.json"
        manifest.write_text('{"version":"old"}')
        self.check("antigravity","unknown")
        with self.assertRaises(ValueError):
            setup.install_antigravity_plugin()
        self.assertEqual(json.loads(manifest.read_text()), {"version":"old"})

    def test_rollback(self):
        setup.install_antigravity_plugin()
        manifest = self.plugin / "plugin.json"
        manifest.write_text('{"version":"old"}')
        self.sidecar.write_text("{}")
        self.check("antigravity", "warning")
        replace = Path.replace
        def fail_last(path, target):
            if target == self.sidecar:
                raise PermissionError
            return replace(path, target)
        with patch.object(Path, "replace", fail_last), self.assertRaises(PermissionError):
            setup.install_antigravity_plugin()
        self.assertEqual(json.loads(manifest.read_text()), {"version":"old"})
