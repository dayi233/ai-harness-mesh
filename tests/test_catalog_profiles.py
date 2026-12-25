"""Exercise the 12 registration formats in isolated profiles. This does not run their clients."""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import agent_discovery as hosts
from bridge_config import get_config


class CatalogProfiles(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.home = h = self.root / "Test user 中文"
        self.roam = r = h / "AppData/Roaming"
        r.mkdir(parents=True)
        overrides = {"HOME": str(h), "USERPROFILE": str(h), "APPDATA": str(r),
                     "LOCALAPPDATA": str(h/"local"), "XDG_CONFIG_HOME": str(h/".config"),
                     "AI_BRIDGE_DB": str(h/"test.db"), "AI_BRIDGE_STATE_DIR": str(h/"state"),
                     "AI_BRIDGE_WORKSPACE_DIR": str(h/"workspace"), "AI_BRIDGE_PYTHON": sys.executable,
                     "AGY_CONFIG_DIR": str(h/"agy"), "CODEX_HOME": str(h/"codex"),
                     "DSH_HOME": str(h/"dsh"), "CLAUDE_CONFIG_DIR": str(h/".claude"),
                     "KIMI_CODE_HOME":"", "GEMINI_CLI_HOME":"", "MINIMAX_DATA_DIR":"", "PYTHONDONTWRITEBYTECODE":"1"}
        stack.enter_context(patch.dict(os.environ, overrides))
        stack.enter_context(patch.object(hosts, "_appdata_roaming", return_value=r))
        stack.enter_context(patch.object(hosts, "find_agent_cli", return_value=None))
        stack.enter_context(patch.object(hosts, "_appdata_local", return_value=h/"local"))
        self.cfg = dict(get_config(), python_exe=sys.executable, codex_home=str(h/"codex"), agy_config_dir=str(h/"agy"),
                        dsh_home=str(h/"dsh"), db_path=str(h/"test.db"))
        ext = r/"Code/User/globalStorage"
        self.paths = {
            "cursor": h/".cursor/mcp.json",
            "vscode": r/"Code/User/mcp.json",
            "gemini-cli": h/".gemini/settings.json",
            "windsurf": h/".codeium/windsurf/mcp_config.json",
            "cline": ext/"saoudrizwan.claude-dev/settings/cline_mcp_settings.json",
            "roo-code": ext/"rooveterinaryinc.roo-cline/settings/mcp_settings.json",
            "trae": r/"Trae/User/mcp.json",
            "zed": r/"Zed/settings.json" if os.name == "nt" else h/".config/zed/settings.json",
            "kimi-code": h/".kimi-code/mcp.json",
            "qwen-code": h/".qwen/settings.json",
            "codebuddy": h/".workbuddy/.mcp.json",
            "codebuddy-pro": h/".workbuddy-ai/.mcp.json",
            "minimax-code": h/".minimax/mcp.json",
            "devin": r/"devin/mcp_config.json" if os.name == "nt" else h/".config/devin/mcp_config.json",
        }
        self.assertEqual(Path.home(), h)

    def check_stdio(self, agent, entry):
        self.assertIsInstance(entry["command"], str)
        args = entry["args"]
        self.assertEqual(args[-2:], ["--agent", agent])
        messages = [
            {"id":1, "method":"initialize", "params":{"protocolVersion":"2025-06-18",
                "capabilities":{}, "clientInfo":{"name":"fixture","version":"1"}}},
            {"method":"notifications/initialized"},
            {"id":2, "method":"tools/list", "params":{}},
        ]
        data = "".join(json.dumps(dict(m, jsonrpc="2.0")) + "\n" for m in messages)
        result = subprocess.run([entry["command"], *args], input=data.encode(), cwd=self.home,
                                env={**os.environ, **entry["env"]}, capture_output=True, timeout=25,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(result.returncode, 0, result.stderr[-240:])
        rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        data = {r["id"]: r["result"] for r in rows if "id" in r}
        self.assertIn("serverInfo", data[1])
        self.assertTrue({"bridge_inbox", "bridge_reply"} <= {t["name"] for t in data[2]["tools"]})

    def test_antigravity_custom_config_is_detected_without_a_standard_home(self):
        manifest = Path(self.cfg["agy_config_dir"])/"plugins/ai-harness-bridge/plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text("{}")
        entry = hosts.get_catalog_spec("antigravity", self.cfg)
        self.assertTrue(entry["detected"])
        self.assertTrue(entry["connected"])
        self.assertFalse(entry["auto_stream"])

    def test_twelve_profiles_real_stdio_twice_and_clean_disconnect(self):
        self.assertEqual(len(self.paths), 14)
        for agent, path in self.paths.items():
            with self.subTest(agent=agent):
                key = {"zed":"context_servers", "vscode":"servers"}.get(agent, "mcpServers")
                original = {"otherSetting": "保留 🌱", key: {"other_server": {"command":"preserve"}}}
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
                result = hosts.connect_catalog_agent(agent, self.cfg)
                self.assertTrue(result["connected"], result)
                self.assertEqual(Path(result["config_file"]), path)
                self.assertNotIn("skill_warning", result)
                before = path.read_bytes()
                self.assertTrue(hosts.connect_catalog_agent(agent, self.cfg)["connected"])
                self.assertEqual(path.read_bytes(), before)
                self.assertTrue(hosts.get_catalog_spec(agent, self.cfg)["connected"])
                entry = json.loads(before)[key]["harness_bridge"]
                self.assertNotIn("autoApprove", entry)
                self.check_stdio(agent, entry)
                for _ in range(2):
                    self.assertFalse(hosts.disconnect_catalog_agent(agent, self.cfg)["connected"])
                self.assertEqual(json.loads(path.read_bytes()), original)
                self.assertFalse(hosts.get_catalog_spec(agent, self.cfg)["connected"])
                if result.get("skill_file"):
                    self.assertFalse(Path(result["skill_file"]).exists())

    def test_active_profiles_and_legacy_kimi_are_distinct(self):
        legacy = self.home/".kimi/mcp.json"
        legacy.parent.mkdir()
        legacy.write_bytes(b'{"keep":true}')
        for agent, variable, suffix in (("kimi-code","KIMI_CODE_HOME","mcp.json"),
                                       ("gemini-cli","GEMINI_CLI_HOME",".gemini/settings.json"),
                                       ("minimax-code","MINIMAX_DATA_DIR","mcp.json")):
            folder = self.home / "custom" / agent
            with patch.dict(os.environ, {variable: str(folder)}):
                result = hosts.connect_catalog_agent(agent, self.cfg)
                self.assertTrue(result["connected"])
                self.assertEqual(Path(result["config_file"]), folder/suffix)
                self.assertTrue(hosts.get_catalog_spec(agent, self.cfg)["connected"])
                self.assertFalse(hosts.disconnect_catalog_agent(agent, self.cfg)["connected"])
                self.assertFalse(self.paths[agent].exists())
            with patch.dict(os.environ, {variable:"relative"}):
                self.assertFalse(hosts.get_catalog_spec(agent, self.cfg)["connected"])
                for action in (hosts.connect_catalog_agent, hosts.disconnect_catalog_agent):
                    with self.assertRaises(ValueError):
                        action(agent, self.cfg)
        self.assertEqual(legacy.read_bytes(), b'{"keep":true}')

    def test_legacy_zed_entry_is_recognized_and_migrated(self):
        file = self.paths["zed"]
        file.parent.mkdir(parents=True, exist_ok=True)
        command, args = hosts._mcp_invocation_for("zed", self.cfg)
        old = {"command":{"path":command, "args":args, "env":{"PYTHONUTF8":"1"}}}
        file.write_text(json.dumps({"context_servers":{"harness_bridge":old}}))
        self.assertTrue(hosts.get_catalog_spec("zed", self.cfg)["connected"])
        self.assertTrue(hosts.connect_catalog_agent("zed", self.cfg)["connected"])
        updated = json.loads(file.read_bytes())["context_servers"]["harness_bridge"]
        self.assertEqual((updated["command"],updated["args"]), (command,args))
        self.assertFalse(hosts.disconnect_catalog_agent("zed", self.cfg)["connected"])

    def test_preserve_modified_skills_and_unrelated_files(self):
        skill = self.home/".cursor/skills/harness-bridge/SKILL.md"
        result = hosts.connect_catalog_agent("cursor", self.cfg)
        self.assertEqual(Path(result["skill_file"]), skill)
        note = skill.with_name("notes.txt")
        note.write_bytes(b"local")
        hosts.disconnect_catalog_agent("cursor", self.cfg)
        self.assertFalse(skill.exists())
        self.assertEqual(note.read_bytes(), b"local")
        hosts.connect_catalog_agent("cursor", self.cfg)
        modified = skill.read_bytes() + b"local edits"
        skill.write_bytes(modified)
        self.assertIn("skill_warning", hosts.disconnect_catalog_agent("cursor", self.cfg))
        self.assertIn("skill_warning", hosts.connect_catalog_agent("cursor", self.cfg))
        self.assertEqual(skill.read_bytes(), modified)
        self.assertEqual(note.read_bytes(), b"local")

    def test_no_overwrite_foreign_or_disabled_and_no_extra_approvals(self):
        path = self.paths["cline"]
        path.parent.mkdir(parents=True)
        servers = {"harness_bridge":{"command":"foreign"}}
        path.write_text(json.dumps({"mcpServers":servers}))
        before = path.read_bytes()
        self.assertIn("error", hosts.connect_catalog_agent("cline", self.cfg))
        self.assertIn("error", hosts.disconnect_catalog_agent("cline", self.cfg))
        self.assertEqual(path.read_bytes(), before)
        command, args = hosts._mcp_invocation_for("cline", self.cfg)
        entry = dict(command=command, args=args, autoApprove=["bridge_status"], disabled=True)
        servers["harness_bridge"] = entry
        path.write_text(json.dumps({"mcpServers":servers}))
        self.assertFalse(hosts.connect_catalog_agent("cline", self.cfg)["connected"])
        self.assertEqual(json.loads(path.read_bytes())["mcpServers"], servers)
        entry["disabled"] = False
        path.write_text(json.dumps({"mcpServers":servers}))
        self.assertTrue(hosts.connect_catalog_agent("cline", self.cfg)["connected"])
        self.assertEqual(json.loads(path.read_bytes())["mcpServers"]["harness_bridge"]["autoApprove"],
                         ["bridge_status"])
