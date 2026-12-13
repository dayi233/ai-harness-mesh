"""Magpie-style Automatic Local Agent Discovery & Surgical Reversible Connectors.

Automatically scans the host computer (Windows, macOS, Linux) for installed AI coding agents
using multi-signal fingerprinting (native config files, user directories, app bundles, VS Code
extension storage, and CLI binaries) — with zero hardcoded personal paths or credential access.

When an agent is toggled ON ("开启接入"):
- Surgically injects ONLY the `harness_bridge` MCP server / Skill / Streaming Plugin into that
  agent's config (creating an adjacent `.bridge.bak` backup and preserving all user keys/models).
- Registers and enables (`enabled = 1`) the agent in the Mesh `agents` table so it immediately
  appears in the active Mesh topology and the Mission secondary participant picker.

When toggled OFF ("关闭接入"):
- Surgically removes ONLY the `harness_bridge` entry (restoring the agent to what it had before)
  and marks `enabled = 0` in the Mesh `agents` table.
"""
from __future__ import annotations

import json
import os
import re
import time
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.dont_write_bytecode = True

from bridge_config import (
    ROOT,
    CODEX_MCP_NAME,
    discover_dsh_profiles,
    get_config,
    get_self_invocation,
    is_dsh_ui_profile,
    mesh_agent_token,
)
from cli_stream_bridge import find_agent_cli


def _pretty_home_path(p: Path | str) -> str:
    s = str(p)
    if not s:
        return ""
    home = str(Path.home())
    if os.name == "nt":
        if s.lower().startswith(home.lower()):
            return "~" + s[len(home) :]
    else:
        if s.startswith(home):
            return "~" + s[len(home) :]
    return s


def _appdata_roaming() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))


def _appdata_local() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share")))


def _backup_adjacent(path: Path) -> Optional[Path]:
    if not path.is_file():
        return None
    dest = path.with_name(f"{path.name}.bridge.bak")
    if dest.exists():
        dest = path.with_name(f"{path.name}.{time.time_ns()}.bridge.bak")
    try:
        shutil.copy2(path, dest)
        return dest
    except OSError:
        return None


def _strip_jsonc_comments(raw: str) -> str:
    """Safely parse JSON files that may contain `//` line comments or trailing commas (e.g. Zed/OpenCode)."""
    out: List[str] = []
    i = 0
    n = len(raw)
    in_str = False
    esc = False
    while i < n:
        ch = raw[i]
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and raw[i + 1] == "/":
            while i < n and raw[i] not in "\r\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and raw[i + 1] == "*":
            i += 2
            while i + 1 < n and not (raw[i] == "*" and raw[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    cleaned = "".join(out)
    cleaned = re.sub(r'"(?:\\.|[^"\\])*"|,\s*(?=[}\]])', lambda match: match[0] if match[0].startswith('"') else "", cleaned)
    return cleaned


def _read_json_dict(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8-sig", errors="replace").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = json.loads(_strip_jsonc_comments(raw))
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return parsed


def _write_json_dict(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        _backup_adjacent(path)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _mcp_invocation_for(agent_id: str, cfg: Dict[str, Any]) -> Tuple[str, List[str]]:
    inv = get_self_invocation("mcp", ["--agent", agent_id])
    if not getattr(sys, "frozen", False) and cfg.get("python_exe"):
        inv[0] = Path(cfg["python_exe"]).as_posix()
        inv[3] = Path(inv[3]).as_posix()
    else:
        inv[0] = Path(inv[0]).as_posix()
    return inv[0], inv[1:]


def _write_agent_skill(skill_dir: Path, agent_id: str, display_name: str, cfg: Dict[str, Any]) -> str:
    from setup_bridge import _build_skill_body_common

    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_file = skill_dir / "SKILL.md"
    content = (
        "---\n"
        "name: harness-bridge\n"
        f"description: Bidirectional MCP Mesh collaboration bridge connecting {display_name} (`{agent_id}`) with peer coding agents.\n"
        "---\n\n"
        + _build_skill_body_common(cfg)
    )
    skill_file.write_text(content, encoding="utf-8")
    return str(skill_file)


def _remove_agent_skill(skill_dir: Path) -> None:
    if skill_dir.exists():
        shutil.rmtree(skill_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Surgical JSON / Cordis Connectors
# ---------------------------------------------------------------------------

def _has_json_mcp_key(mcp_file: Path, top_key: str, server_name: str = "harness_bridge") -> bool:
    if not mcp_file.is_file():
        return False
    try:
        data = _read_json_dict(mcp_file)
        container = data.get(top_key)
        return isinstance(container, dict) and server_name in container
    except Exception:
        return False


def _connect_json_mcp(
    mcp_file: Path,
    top_key: str,
    entry_value: Dict[str, Any],
    *,
    skill_dir: Optional[Path] = None,
    agent_id: str,
    display_name: str,
    cfg: Dict[str, Any],
) -> Dict[str, Any]:
    data = _read_json_dict(mcp_file)
    container = data.get(top_key)
    if not isinstance(container, dict):
        container = {}
        data[top_key] = container
    prior = container.get("harness_bridge")
    if prior and prior != entry_value and not _mesh_managed_stdio(prior):
        return {"connected": False, "error": "配置中已存在其他应用的同名 MCP", "config_file": str(mcp_file)}
    container["harness_bridge"] = entry_value
    _write_json_dict(mcp_file, data)
    res: Dict[str, Any] = {"connected": True, "config_file": str(mcp_file)}
    if skill_dir is not None:
        res["skill_file"] = _write_agent_skill(skill_dir, agent_id, display_name, cfg)
    return res


def _mesh_managed_stdio(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    command = entry.get("command", "")
    args = entry.get("args") or []
    if isinstance(command, list):
        command, *args = command or [""]
    command = str(command).replace("\\", "/").lower()
    return (command.endswith("/ai-harness-mesh.exe") and "--mcp" in args) or any(
        isinstance(part, str) and part.replace("\\", "/").lower().endswith("/bridge_mcp.py") for part in args
    )


def _disconnect_json_mcp(mcp_file: Path, top_key: str, *, skill_dir: Optional[Path] = None) -> Dict[str, Any]:
    if mcp_file.is_file():
        data = _read_json_dict(mcp_file)
        container = data.get(top_key)
        if isinstance(container, dict) and "harness_bridge" in container:
            entry = container["harness_bridge"]
            if not _mesh_managed_stdio(entry) or ROOT.resolve().as_posix().casefold() not in json.dumps(entry).replace("\\\\", "/").casefold():
                return {"connected": True, "error": "注册属于其他安装目录或应用", "config_file": str(mcp_file)}
            container.pop("harness_bridge", None)
            _write_json_dict(mcp_file, data)
    if skill_dir is not None:
        _remove_agent_skill(skill_dir)
    return {"connected": False, "config_file": str(mcp_file)}


def _connect_cordis_home(agent_id: str, home_dir: Path, cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Generic Cordis 4 profile connector supporting both `dsh` (`~/.dsh`) and `ds-bot` (`~/.ds-bot`)."""
    from setup_bridge import _dsh_bundle_provides_marker, _strip_delimited_block, replace_plugin_copies

    profiles = discover_dsh_profiles(home_dir)
    if not profiles:
        return {
            "connected": False,
            "error": f"未在 {_pretty_home_path(home_dir / 'profiles')} 下探测到已初始化的配置档，请先至少启动一次客户端。",
        }

    skills_dir = home_dir / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    from setup_bridge import _build_skill_body_common

    (skills_dir / "harness-bridge.md").write_text(
        "---\n"
        "name: harness-bridge\n"
        "description: 与总控制台及其他已入网智能体进行合规双向协作的 MCP 桥接说明\n"
        "---\n\n"
        + _build_skill_body_common(cfg),
        encoding="utf-8",
    )

    cmd_bin, cmd_args = _mcp_invocation_for(agent_id, cfg)
    root_posix = ROOT.resolve().as_posix()
    args_yaml = "\n".join(f"          - {json.dumps(a)}" for a in cmd_args)
    yaml_snippet = (
        "\n# --- BEGIN ai-harness-bridge ---\n"
        "- insert:\n"
        "    - id: mcp-harness-bridge\n"
        '      name: "@deepseek-ai/dsh-mcp-client"\n'
        "      config:\n"
        "        serverName: harness_bridge\n"
        "        transport: stdio\n"
        f"        command: {json.dumps(cmd_bin)}\n"
        "        args:\n"
        f"{args_yaml}\n"
        "        env:\n"
        '          PYTHONUTF8: "1"\n'
        f"        cwd: {json.dumps(root_posix)}\n"
        "        toolCallTimeoutMs: 600000\n"
        "# --- END ai-harness-bridge ---\n"
    )

    plugin_src = ROOT / "dsh-plugin-harness-bridge"
    if not plugin_src.is_dir() and getattr(sys, "_MEIPASS", None):
        plugin_src = Path(getattr(sys, "_MEIPASS")) / "dsh-plugin-harness-bridge"
    console_url = cfg.get("console_url", "http://127.0.0.1:8765")

    connected_profiles: List[str] = []
    for pdir in profiles:
        patch_file = pdir / "cordis.patch.yml"
        existing = patch_file.read_text(encoding="utf-8") if patch_file.is_file() else ""
        updated = existing
        destinations = ()

        if not _dsh_bundle_provides_marker(pdir, ("id: mcp-harness-bridge",)):
            updated = _strip_delimited_block(updated, "# --- BEGIN ai-harness-bridge ---", "# --- END ai-harness-bridge ---")
            if "id: mcp-harness-bridge" not in updated:
                updated = (updated.rstrip() + "\n" + yaml_snippet).lstrip("\r\n")

        if plugin_src.is_dir() and (is_dsh_ui_profile(pdir) or pdir.name == "ds-bot"):
            destinations = (pdir / "dsh-plugin-harness-bridge", pdir / "node_modules" / "dsh-plugin-harness-bridge")
            entry_js = (pdir / "dsh-plugin-harness-bridge" / "lib" / "index.js").resolve().as_posix()
            if not _dsh_bundle_provides_marker(pdir, ("id: dsh-harness-bridge-stream", "dsh-plugin-harness-bridge")):
                updated = _strip_delimited_block(
                    updated, "# --- BEGIN dsh-harness-bridge-stream ---", "# --- END dsh-harness-bridge-stream ---"
                )
                stream_snippet = (
                    "\n# --- BEGIN dsh-harness-bridge-stream ---\n"
                    "- insert:\n"
                    "    - id: dsh-harness-bridge-stream\n"
                    f"      name: {json.dumps(entry_js)}\n"
                    "      disabled: false\n"
                    "      config:\n"
                    f"        agentId: {json.dumps(agent_id)}\n"
                    f"        consoleUrl: {json.dumps(console_url)}\n"
                    f"        agentToken: {json.dumps(mesh_agent_token(agent_id))}\n"
                    f"        stateDir: {json.dumps(cfg['state_dir'])}\n"
                    "        pollIntervalMs: 1500\n"
                    '        permissionMode: "read-only"\n'
                    "# --- END dsh-harness-bridge-stream ---\n"
                )
                updated = (updated.rstrip() + "\n" + stream_snippet).lstrip("\r\n")

        replace_plugin_copies(plugin_src, destinations, patch_file, updated, existing)
        connected_profiles.append(pdir.name)

    return {
        "connected": len(connected_profiles) > 0,
        "connected_profiles": connected_profiles,
        "restart_hint": f"已挂载至 [{', '.join(connected_profiles)}]，首次挂载或更新插件后请重启客户端生效。",
    }


def _disconnect_cordis_home(home_dir: Path) -> Dict[str, Any]:
    from setup_bridge import _strip_delimited_block

    for pdir in discover_dsh_profiles(home_dir):
        pf = pdir / "cordis.patch.yml"
        if pf.is_file():
            orig = pf.read_text(encoding="utf-8")
            cleaned = _strip_delimited_block(orig, "# --- BEGIN ai-harness-bridge ---", "# --- END ai-harness-bridge ---")
            cleaned = _strip_delimited_block(
                cleaned, "# --- BEGIN dsh-harness-bridge-stream ---", "# --- END dsh-harness-bridge-stream ---"
            )
            if cleaned != orig:
                _backup_adjacent(pf)
                pf.write_text(cleaned, encoding="utf-8")
        for dest in (pdir / "dsh-plugin-harness-bridge", pdir / "node_modules" / "dsh-plugin-harness-bridge"):
            if dest.exists():
                shutil.rmtree(dest, ignore_errors=True)
    sf = home_dir / "skills" / "harness-bridge.md"
    if sf.is_file():
        sf.unlink(missing_ok=True)
    return {"connected": False}


def _cordis_home_status(home_dir: Path) -> Tuple[bool, List[str], bool]:
    from setup_bridge import _dsh_profile_status

    connected = []
    stream = False
    for profile in discover_dsh_profiles(home_dir):
        has_bridge, has_stream = _dsh_profile_status(profile)
        if has_bridge:
            connected.append(profile.name)
        stream = stream or has_stream
    return bool(connected), connected, stream


# ---------------------------------------------------------------------------
# Declarative 18-Agent Catalog (Magpie-Style Multi-Signal Auto-Discovery)
# ---------------------------------------------------------------------------

def _find_ext_storage(ext_id: str) -> Optional[Path]:
    roam = _appdata_roaming()
    for ide_name in ("Code", "Cursor", "Windsurf", "VSCodium", "Trae"):
        cand = roam / ide_name / "User" / "globalStorage" / ext_id
        if cand.is_dir():
            return cand
    return None


def _build_catalog_entries(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    home = Path.home()
    roam = _appdata_roaming()
    local = _appdata_local()

    # 1. Google Antigravity
    agy_cfg = Path(cfg["agy_config_dir"])
    agy_signals = [
        home / ".antigravity" / "settings.json",
        home / ".gemini" / "antigravity",
        home / ".gemini" / "antigravity-ide",
        local / "Programs" / "antigravity" / "Antigravity.exe",
        Path("/Applications/Antigravity.app"),
    ]
    agy_hit = next((p for p in agy_signals if p.exists()), None)
    agy_conn = (agy_cfg / "plugins" / "ai-harness-bridge" / "plugin.json").is_file()
    agy_stream = (agy_cfg / "plugins" / "ai-harness-bridge" / "sidecars" / "mesh-listener" / "sidecar.json").is_file()

    # 2. OpenAI Codex
    codex_home = Path(cfg["codex_home"])
    codex_toml = codex_home / "config.toml"
    codex_exe = cfg.get("codex_exe") or ""
    codex_stream = bool(codex_exe and Path(codex_exe).is_file())
    codex_hit: Optional[Path] = codex_toml if codex_toml.is_file() else (Path(codex_exe) if codex_exe and Path(codex_exe).is_file() else (codex_home if codex_home.is_dir() else None))
    codex_conn = codex_toml.is_file() and f"[mcp_servers.{CODEX_MCP_NAME}]" in codex_toml.read_text(encoding="utf-8", errors="ignore")

    # 3. DeepSeek Harness (DSH)
    dsh_home = Path(cfg["dsh_home"])
    dsh_profs = discover_dsh_profiles(dsh_home)
    dsh_entry = cfg.get("dsh_entry") or ""
    dsh_hit = (dsh_profs[0] / "cordis.patch.yml" if (dsh_profs and (dsh_profs[0] / "cordis.patch.yml").is_file()) else (dsh_profs[0] if dsh_profs else (Path(dsh_entry) if dsh_entry and Path(dsh_entry).is_file() else None)))
    dsh_conn, dsh_conn_profs, dsh_stream = _cordis_home_status(dsh_home)

    # 4. Claude Code (`~/.claude/settings.json` / `~/.claude.json` / `claude` CLI)
    claude_settings = home / ".claude" / "settings.json"
    claude_global_mcp = home / ".claude.json"
    claude_cli = find_agent_cli("claude-code", cfg)
    claude_hit = (
        Path(claude_cli)
        if claude_cli
        else (claude_settings if claude_settings.is_file() else (claude_global_mcp if claude_global_mcp.is_file() else (home / ".claude" if (home / ".claude").is_dir() else None)))
    )
    claude_conn = _has_json_mcp_key(claude_global_mcp, "mcpServers")

    # 5. Cursor (`~/.cursor/cli-config.json` / `~/.cursor/mcp.json` / Cursor App / `cursor-agent` CLI)
    cursor_mcp = home / ".cursor" / "mcp.json"
    cursor_cli_cfg = home / ".cursor" / "cli-config.json"
    cursor_app = local / "Programs" / "cursor" / "Cursor.exe" if os.name == "nt" else Path("/Applications/Cursor.app")
    cursor_agent_cli = find_agent_cli("cursor", cfg)
    cursor_editor_bin = shutil.which("cursor")
    cursor_hit = next(
        (p for p in (Path(cursor_agent_cli) if cursor_agent_cli else None, cursor_cli_cfg, cursor_mcp, cursor_app, Path(cursor_editor_bin) if cursor_editor_bin else None) if p and p.exists()),
        None,
    )
    cursor_conn = _has_json_mcp_key(cursor_mcp, "mcpServers")

    # 6. OpenCode (`~/.config/opencode/opencode.json` / `opencode` CLI)
    opencode_dir = home / ".config" / "opencode"
    opencode_cfg = opencode_dir / "opencode.jsonc" if (opencode_dir / "opencode.jsonc").is_file() else (opencode_dir / "opencode.json")
    opencode_cli = find_agent_cli("opencode", cfg)
    opencode_hit = Path(opencode_cli) if opencode_cli else (opencode_cfg if opencode_cfg.is_file() else None)
    opencode_conn = _has_json_mcp_key(opencode_cfg, "mcp")

    # 7. Gemini CLI (`gemini` CLI / `~/.gemini/settings.json`)
    gem_settings = home / ".gemini" / "settings.json"
    gem_cli = find_agent_cli("gemini-cli", cfg)
    gem_hit = Path(gem_cli) if gem_cli else (gem_settings if gem_settings.is_file() else None)
    gem_conn = _has_json_mcp_key(gem_settings, "mcpServers")

    # 8. VS Code (GitHub Copilot Agent Mode — `<Code/User>/settings.json` -> `<Code/User>/mcp.json`)
    vsc_user = roam / "Code" / "User"
    vsc_settings = vsc_user / "settings.json"
    vsc_mcp = vsc_user / "mcp.json"
    vsc_hit = vsc_settings if vsc_settings.is_file() else (vsc_mcp if vsc_mcp.is_file() else None)
    vsc_conn = _has_json_mcp_key(vsc_mcp, "servers")

    # 9. DS Bot (`~/.ds-bot/profiles/*`)
    dsbot_home = home / ".ds-bot"
    dsbot_profs = discover_dsh_profiles(dsbot_home)
    dsbot_hit = (dsbot_profs[0] / "cordis.patch.yml" if (dsbot_profs and (dsbot_profs[0] / "cordis.patch.yml").is_file()) else (dsbot_profs[0] if dsbot_profs else None))
    dsbot_conn, dsbot_conn_profs, dsbot_stream = _cordis_home_status(dsbot_home)

    # 10. Windsurf (`~/.codeium/windsurf/mcp_config.json`)
    ws_mcp = home / ".codeium" / "windsurf" / "mcp_config.json"
    ws_app = local / "Programs" / "windsurf" / "Windsurf.exe" if os.name == "nt" else Path("/Applications/Windsurf.app")
    ws_hit = ws_mcp if ws_mcp.is_file() else (ws_app if ws_app.exists() else (ws_mcp.parent if ws_mcp.parent.is_dir() else None))
    ws_conn = _has_json_mcp_key(ws_mcp, "mcpServers")

    # 11. Cline (`globalStorage/saoudrizwan.claude-dev`)
    cline_dir = _find_ext_storage("saoudrizwan.claude-dev")
    cline_mcp = (cline_dir / "settings" / "cline_mcp_settings.json") if cline_dir else (home / ".cline_missing" / "mcp.json")
    cline_conn = _has_json_mcp_key(cline_mcp, "mcpServers") if cline_dir else False

    # 12. Roo Code (`globalStorage/rooveterinaryinc.roo-cline`)
    roo_dir = _find_ext_storage("rooveterinaryinc.roo-cline")
    roo_mcp = (roo_dir / "settings" / "mcp_settings.json") if roo_dir else (home / ".roo_missing" / "mcp.json")
    roo_conn = _has_json_mcp_key(roo_mcp, "mcpServers") if roo_dir else False

    # 13. Trae (`<Roaming>/Trae/User` or `~/.trae`)
    trae_user = roam / "Trae" / "User"
    trae_mcp = trae_user / "mcp.json"
    trae_hit = trae_user if trae_user.is_dir() else (home / ".trae" if (home / ".trae").is_dir() else None)
    trae_conn = _has_json_mcp_key(trae_mcp, "mcpServers")

    # 14. Zed (`<Roaming>/Zed/settings.json` or `~/.config/zed/settings.json`)
    zed_cfg = (roam / "Zed" / "settings.json") if os.name == "nt" else (home / ".config" / "zed" / "settings.json")
    zed_bin = shutil.which("zed")
    zed_hit = zed_cfg if zed_cfg.is_file() else (Path(zed_bin) if zed_bin else None)
    zed_conn = _has_json_mcp_key(zed_cfg, "context_servers")

    # 15. Kimi Code (`kimi` CLI or `~/.kimi`)
    kimi_dir = home / ".kimi"
    kimi_mcp = kimi_dir / "mcp.json"
    kimi_cli = find_agent_cli("kimi-code", cfg)
    kimi_hit = Path(kimi_cli) if kimi_cli else (kimi_mcp if kimi_mcp.is_file() else (kimi_dir if kimi_dir.is_dir() else None))
    kimi_conn = _has_json_mcp_key(kimi_mcp, "mcpServers")

    # 16. Qwen Code (`qwen` CLI or `~/.qwen/settings.json`)
    qwen_cfg = home / ".qwen" / "settings.json"
    qwen_cli = find_agent_cli("qwen-code", cfg)
    qwen_hit = Path(qwen_cli) if qwen_cli else (qwen_cfg if qwen_cfg.is_file() else None)
    qwen_conn = _has_json_mcp_key(qwen_cfg, "mcpServers")

    # 17. CodeBuddy / WorkBuddy (`~/.workbuddy` & `~/.workbuddy-ai`, plus optional `codebuddy` CLI)
    wb_dir = home / ".workbuddy"
    wb_mcp = wb_dir / ".mcp.json"
    wb_cli = find_agent_cli("codebuddy", cfg)
    wb_hit = Path(wb_cli) if wb_cli else ((wb_dir / "settings.json") if (wb_dir / "settings.json").is_file() else (wb_mcp if wb_mcp.is_file() else None))
    wb_conn = _has_json_mcp_key(wb_mcp, "mcpServers")

    wbai_dir = home / ".workbuddy-ai"
    wbai_mcp = wbai_dir / ".mcp.json"
    wbai_hit = (wbai_dir / "models.json") if (wbai_dir / "models.json").is_file() else ((wbai_dir / "settings.json") if (wbai_dir / "settings.json").is_file() else None)
    wbai_conn = _has_json_mcp_key(wbai_mcp, "mcpServers")

    entries: List[Dict[str, Any]] = [
        {
            "agent_id": "antigravity",
            "display_name": "Google Antigravity",
            "color": "#4f8cff",
            "transport": "agy_sidecar",
            "stream_mode": "native_live",
            "auto_stream": agy_stream,
            "cli_exe": "",
            "capability_tag": "Sidecar 会话同步 · MCP" if agy_stream else "MCP 接入",
            "default_role": "全局规划、跨端编排与可视化验收",
            "detected": agy_hit is not None,
            "connected": agy_conn,
            "detected_path": _pretty_home_path(agy_hit or (agy_cfg / "plugins")),
            "target_config": _pretty_home_path(agy_cfg / "plugins" / "ai-harness-bridge"),
        },
        {
            "agent_id": "codex",
            "display_name": "OpenAI Codex",
            "color": "#10b981",
            "transport": "codex_mesh",
            "stream_mode": "native_live",
            "auto_stream": codex_stream,
            "cli_exe": cfg.get("codex_exe") or "",
            "capability_tag": "AppServer 会话同步 · MCP" if codex_stream else "MCP 接入",
            "default_role": "深度代码审计、沙箱补丁验证与测试收敛",
            "detected": codex_hit is not None,
            "connected": codex_conn,
            "detected_path": _pretty_home_path(codex_hit or codex_toml),
            "target_config": _pretty_home_path(codex_toml),
        },
        {
            "agent_id": "dsh",
            "display_name": "DeepSeek Harness",
            "color": "#a855f7",
            "transport": "dsh_plugin",
            "stream_mode": "native_live",
            "auto_stream": dsh_stream,
            "cli_exe": "",
            "capability_tag": "Cordis 会话同步 · MCP" if dsh_stream else "MCP 接入",
            "default_role": "长上下文推演、复杂分支推理与独立复核",
            "detected": dsh_hit is not None,
            "connected": dsh_conn,
            "profiles": [p.name for p in dsh_profs],
            "connected_profiles": dsh_conn_profs,
            "detected_path": _pretty_home_path(dsh_hit or (dsh_home / "profiles")),
            "target_config": _pretty_home_path(dsh_home / "profiles"),
        },
        {
            "agent_id": "claude-code",
            "display_name": "Claude Code",
            "color": "#d97757",
            "transport": "cli_stream" if claude_cli else "mcp_stdio",
            "stream_mode": "cli_live" if claude_cli else "mcp_passive",
            "auto_stream": bool(claude_cli),
            "cli_exe": claude_cli or "",
            "capability_tag": "CLI 流式回传 · MCP" if claude_cli else "MCP 接入",
            "default_role": "架构重构、复杂工程实现与代码审阅",
            "detected": claude_hit is not None,
            "connected": claude_conn,
            "detected_path": _pretty_home_path(claude_hit or claude_settings),
            "target_config": _pretty_home_path(claude_global_mcp),
        },
        {
            "agent_id": "cursor",
            "display_name": "Cursor",
            "color": "#38bdf8",
            "transport": "mcp_stdio",
            "stream_mode": "mcp_passive",
            "auto_stream": False,
            "cli_exe": cursor_agent_cli or "",
            "capability_tag": "MCP 手动接单",
            "default_role": "多文件编辑实现、交互调试与前端精修",
            "detected": cursor_hit is not None,
            "connected": cursor_conn,
            "detected_path": _pretty_home_path(cursor_hit or cursor_mcp),
            "target_config": _pretty_home_path(cursor_mcp),
        },
        {
            "agent_id": "opencode",
            "display_name": "OpenCode",
            "color": "#f59e0b",
            "transport": "mcp_stdio",
            "stream_mode": "mcp_passive",
            "auto_stream": False,
            "cli_exe": opencode_cli or "",
            "capability_tag": "MCP 手动接单",
            "default_role": "终端敏捷编码、跨模型对比验证与脚本自动化",
            "detected": opencode_hit is not None,
            "connected": opencode_conn,
            "detected_path": _pretty_home_path(opencode_hit or opencode_cfg),
            "target_config": _pretty_home_path(opencode_cfg),
        },
        {
            "agent_id": "ds-bot",
            "display_name": "DS Bot",
            "color": "#8b5cf6",
            "transport": "dsh_plugin",
            "stream_mode": "native_live",
            "auto_stream": dsbot_stream,
            "cli_exe": "",
            "capability_tag": "Cordis 会话同步 · MCP" if dsbot_stream else "MCP 接入",
            "default_role": "自动化值守巡检、并行推理与交叉复核",
            "detected": dsbot_hit is not None,
            "connected": dsbot_conn,
            "profiles": [p.name for p in dsbot_profs],
            "connected_profiles": dsbot_conn_profs,
            "detected_path": _pretty_home_path(dsbot_hit or (dsbot_home / "profiles")),
            "target_config": _pretty_home_path(dsbot_home / "profiles"),
        },
        {
            "agent_id": "gemini-cli",
            "display_name": "Gemini CLI",
            "color": "#3b82f6",
            "transport": "mcp_stdio",
            "stream_mode": "mcp_passive",
            "auto_stream": False,
            "cli_exe": gem_cli or "",
            "capability_tag": "MCP 手动接单",
            "default_role": "超长上下文检索、多模态资料汇总与快速核查",
            "detected": gem_hit is not None,
            "connected": gem_conn,
            "detected_path": _pretty_home_path(gem_hit or gem_settings),
            "target_config": _pretty_home_path(gem_settings),
        },
        {
            "agent_id": "vscode",
            "display_name": "VS Code (Copilot)",
            "color": "#007acc",
            "transport": "mcp_stdio",
            "stream_mode": "mcp_passive",
            "auto_stream": False,
            "cli_exe": "",
            "capability_tag": "🔌 纯窗口被动 MCP（需端内值守唤醒）",
            "default_role": "IDE 工作区联调、测试运行与代码审查",
            "detected": vsc_hit is not None,
            "connected": vsc_conn,
            "detected_path": _pretty_home_path(vsc_hit or vsc_settings),
            "target_config": _pretty_home_path(vsc_mcp),
        },
        {
            "agent_id": "windsurf",
            "display_name": "Windsurf",
            "color": "#06b6d4",
            "transport": "mcp_stdio",
            "stream_mode": "mcp_passive",
            "auto_stream": False,
            "cli_exe": "",
            "capability_tag": "🔌 纯窗口被动 MCP（需端内值守唤醒）",
            "default_role": "Cascade 上下文感知编码与模块重塑",
            "detected": ws_hit is not None,
            "connected": ws_conn,
            "detected_path": _pretty_home_path(ws_hit or ws_mcp),
            "target_config": _pretty_home_path(ws_mcp),
        },
        {
            "agent_id": "cline",
            "display_name": "Cline",
            "color": "#ec4899",
            "transport": "mcp_stdio",
            "stream_mode": "mcp_passive",
            "auto_stream": False,
            "cli_exe": "",
            "capability_tag": "🔌 纯插件被动 MCP（需端内值守唤醒）",
            "default_role": "自主分步任务执行与终端命令验证",
            "detected": cline_dir is not None,
            "connected": cline_conn,
            "detected_path": _pretty_home_path(cline_mcp if cline_dir else "VS Code globalStorage/saoudrizwan.claude-dev"),
            "target_config": _pretty_home_path(cline_mcp),
        },
        {
            "agent_id": "roo-code",
            "display_name": "Roo Code",
            "color": "#f43f5e",
            "transport": "mcp_stdio",
            "stream_mode": "mcp_passive",
            "auto_stream": False,
            "cli_exe": "",
            "capability_tag": "🔌 纯插件被动 MCP（需端内值守唤醒）",
            "default_role": "多角色模式切换编码与架构审查",
            "detected": roo_dir is not None,
            "connected": roo_conn,
            "detected_path": _pretty_home_path(roo_mcp if roo_dir else "VS Code globalStorage/rooveterinaryinc.roo-cline"),
            "target_config": _pretty_home_path(roo_mcp),
        },
        {
            "agent_id": "trae",
            "display_name": "Trae",
            "color": "#14b8a6",
            "transport": "mcp_stdio",
            "stream_mode": "mcp_passive",
            "auto_stream": False,
            "cli_exe": "",
            "capability_tag": "🔌 纯窗口被动 MCP（需端内值守唤醒）",
            "default_role": "Builder 模式全栈开发与界面验证",
            "detected": trae_hit is not None,
            "connected": trae_conn,
            "detected_path": _pretty_home_path(trae_hit or trae_mcp),
            "target_config": _pretty_home_path(trae_mcp),
        },
        {
            "agent_id": "zed",
            "display_name": "Zed",
            "color": "#eab308",
            "transport": "mcp_stdio",
            "stream_mode": "mcp_passive",
            "auto_stream": False,
            "cli_exe": "",
            "capability_tag": "🔌 纯窗口被动 MCP（需端内值守唤醒）",
            "default_role": "极速编辑器端内推理与代码精修",
            "detected": zed_hit is not None,
            "connected": zed_conn,
            "detected_path": _pretty_home_path(zed_hit or zed_cfg),
            "target_config": _pretty_home_path(zed_cfg),
        },
        {
            "agent_id": "kimi-code",
            "display_name": "Kimi Code",
            "color": "#6366f1",
            "transport": "mcp_stdio",
            "stream_mode": "mcp_passive",
            "auto_stream": False,
            "cli_exe": kimi_cli or "",
            "capability_tag": "MCP 手动接单",
            "default_role": "长文档理解、逻辑查漏与专项实现",
            "detected": kimi_hit is not None,
            "connected": kimi_conn,
            "detected_path": _pretty_home_path(kimi_hit or kimi_mcp),
            "target_config": _pretty_home_path(kimi_mcp),
        },
        {
            "agent_id": "qwen-code",
            "display_name": "Qwen Code",
            "color": "#22c55e",
            "transport": "mcp_stdio",
            "stream_mode": "mcp_passive",
            "auto_stream": False,
            "cli_exe": qwen_cli or "",
            "capability_tag": "MCP 手动接单",
            "default_role": "多语言工程编码与测试生成",
            "detected": qwen_hit is not None,
            "connected": qwen_conn,
            "detected_path": _pretty_home_path(qwen_hit or qwen_cfg),
            "target_config": _pretty_home_path(qwen_cfg),
        },
        {
            "agent_id": "codebuddy",
            "display_name": "WorkBuddy",
            "color": "#0ea5e9",
            "transport": "mcp_stdio",
            "stream_mode": "mcp_passive",
            "auto_stream": False,
            "cli_exe": wb_cli or "",
            "capability_tag": "MCP 手动接单",
            "default_role": "桌面端研发助手与工作流协同",
            "detected": wb_hit is not None,
            "connected": wb_conn,
            "detected_path": _pretty_home_path(wb_hit or wb_mcp),
            "target_config": _pretty_home_path(wb_mcp),
        },
        {
            "agent_id": "codebuddy-pro",
            "display_name": "WorkBuddy AI",
            "color": "#0284c7",
            "transport": "mcp_stdio",
            "stream_mode": "mcp_passive",
            "auto_stream": False,
            "cli_exe": "",
            "capability_tag": "🔌 纯窗口被动 MCP（需端内值守唤醒）",
            "default_role": "企业工作区多模型研发协同",
            "detected": wbai_hit is not None,
            "connected": wbai_conn,
            "detected_path": _pretty_home_path(wbai_hit or wbai_mcp),
            "target_config": _pretty_home_path(wbai_mcp),
        },
    ]
    return entries


def discover_all_agents(cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Return full catalog of known AI agents with real-time `detected` and `connected` status."""
    effective_cfg = cfg or get_config()
    entries = _build_catalog_entries(effective_cfg)
    # Sort detected & connected first, then detected & disconnected, then undetected
    entries.sort(key=lambda e: (0 if e["connected"] else (1 if e["detected"] else 2)))
    return entries


def get_catalog_spec(agent_id: str, cfg: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    aid = (agent_id or "").lower().strip()
    for item in _build_catalog_entries(cfg or get_config()):
        if item["agent_id"] == aid:
            return item
    return None


def connect_catalog_agent(agent_id: str, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Surgically connect `agent_id` so it gains `harness_bridge` MCP / Plugin without clobbering user settings."""
    effective_cfg = cfg or get_config()
    aid = (agent_id or "").lower().strip()
    home = Path.home()
    roam = _appdata_roaming()

    if aid == "antigravity":
        from setup_bridge import install_antigravity_plugin

        return install_antigravity_plugin()
    if aid == "codex":
        from setup_bridge import install_codex_integration

        return install_codex_integration()
    if aid == "dsh":
        from setup_bridge import install_dsh_integration

        return install_dsh_integration()
    if aid == "ds-bot":
        return _connect_cordis_home("ds-bot", home / ".ds-bot", effective_cfg)

    cmd_bin, cmd_args = _mcp_invocation_for(aid, effective_cfg)
    stdio_entry = {
        "command": cmd_bin,
        "args": cmd_args,
        "env": {"PYTHONUTF8": "1"},
    }

    if aid == "claude-code":
        return _connect_json_mcp(
            home / ".claude.json",
            "mcpServers",
            {"type": "stdio", **stdio_entry},
            skill_dir=home / ".claude" / "skills" / "harness-bridge",
            agent_id=aid,
            display_name="Claude Code",
            cfg=effective_cfg,
        )
    if aid == "cursor":
        return _connect_json_mcp(
            home / ".cursor" / "mcp.json",
            "mcpServers",
            stdio_entry,
            skill_dir=home / ".cursor" / "skills" / "harness-bridge",
            agent_id=aid,
            display_name="Cursor",
            cfg=effective_cfg,
        )
    if aid == "opencode":
        opencode_dir = home / ".config" / "opencode"
        opencode_cfg = opencode_dir / "opencode.jsonc" if (opencode_dir / "opencode.jsonc").is_file() else (opencode_dir / "opencode.json")
        return _connect_json_mcp(
            opencode_cfg,
            "mcp",
            {
                "type": "local",
                "command": [cmd_bin, *cmd_args],
                "enabled": True,
                "environment": {"PYTHONUTF8": "1"},
            },
            skill_dir=opencode_dir / "skills" / "harness-bridge",
            agent_id=aid,
            display_name="OpenCode",
            cfg=effective_cfg,
        )
    if aid == "gemini-cli":
        return _connect_json_mcp(
            home / ".gemini" / "settings.json",
            "mcpServers",
            stdio_entry,
            agent_id=aid,
            display_name="Gemini CLI",
            cfg=effective_cfg,
        )
    if aid == "vscode":
        return _connect_json_mcp(
            roam / "Code" / "User" / "mcp.json",
            "servers",
            {"type": "stdio", **stdio_entry},
            agent_id=aid,
            display_name="VS Code",
            cfg=effective_cfg,
        )
    if aid == "windsurf":
        return _connect_json_mcp(
            home / ".codeium" / "windsurf" / "mcp_config.json",
            "mcpServers",
            stdio_entry,
            agent_id=aid,
            display_name="Windsurf",
            cfg=effective_cfg,
        )
    if aid == "cline":
        cdir = _find_ext_storage("saoudrizwan.claude-dev")
        if not cdir:
            return {"connected": False, "error": "本机未检测到 Cline 扩展目录。"}
        return _connect_json_mcp(
            cdir / "settings" / "cline_mcp_settings.json",
            "mcpServers",
            {
                **stdio_entry,
                "disabled": False,
                "autoApprove": [
                    "bridge_status",
                    "bridge_inbox",
                    "bridge_get_thread",
                    "bridge_list_threads",
                    "bridge_get_mission",
                ],
            },
            agent_id=aid,
            display_name="Cline",
            cfg=effective_cfg,
        )
    if aid == "roo-code":
        rdir = _find_ext_storage("rooveterinaryinc.roo-cline")
        if not rdir:
            return {"connected": False, "error": "本机未检测到 Roo Code 扩展目录。"}
        return _connect_json_mcp(
            rdir / "settings" / "mcp_settings.json",
            "mcpServers",
            {**stdio_entry, "disabled": False},
            agent_id=aid,
            display_name="Roo Code",
            cfg=effective_cfg,
        )
    if aid == "trae":
        return _connect_json_mcp(
            roam / "Trae" / "User" / "mcp.json",
            "mcpServers",
            stdio_entry,
            agent_id=aid,
            display_name="Trae",
            cfg=effective_cfg,
        )
    if aid == "zed":
        zed_cfg = (roam / "Zed" / "settings.json") if os.name == "nt" else (home / ".config" / "zed" / "settings.json")
        return _connect_json_mcp(
            zed_cfg,
            "context_servers",
            {"command": {"path": cmd_bin, "args": cmd_args, "env": {"PYTHONUTF8": "1"}}},
            agent_id=aid,
            display_name="Zed",
            cfg=effective_cfg,
        )
    if aid == "kimi-code":
        return _connect_json_mcp(
            home / ".kimi" / "mcp.json",
            "mcpServers",
            stdio_entry,
            agent_id=aid,
            display_name="Kimi Code",
            cfg=effective_cfg,
        )
    if aid == "qwen-code":
        return _connect_json_mcp(
            home / ".qwen" / "settings.json",
            "mcpServers",
            stdio_entry,
            agent_id=aid,
            display_name="Qwen Code",
            cfg=effective_cfg,
        )
    if aid == "codebuddy":
        return _connect_json_mcp(
            home / ".workbuddy" / ".mcp.json",
            "mcpServers",
            stdio_entry,
            skill_dir=home / ".workbuddy" / "skills" / "harness-bridge",
            agent_id=aid,
            display_name="WorkBuddy",
            cfg=effective_cfg,
        )
    if aid == "codebuddy-pro":
        return _connect_json_mcp(
            home / ".workbuddy-ai" / ".mcp.json",
            "mcpServers",
            stdio_entry,
            skill_dir=home / ".workbuddy-ai" / "skills" / "harness-bridge",
            agent_id=aid,
            display_name="WorkBuddy AI",
            cfg=effective_cfg,
        )

    raise ValueError(f"Unknown catalog agent '{agent_id}'")


def disconnect_catalog_agent(agent_id: str, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Surgically remove `harness_bridge` from `agent_id`, restoring its prior config cleanly."""
    effective_cfg = cfg or get_config()
    aid = (agent_id or "").lower().strip()
    home = Path.home()
    roam = _appdata_roaming()

    if aid == "antigravity":
        from setup_bridge import uninstall_antigravity_plugin

        return uninstall_antigravity_plugin()
    if aid == "codex":
        from setup_bridge import uninstall_codex_integration

        return uninstall_codex_integration()
    if aid == "dsh":
        from setup_bridge import uninstall_dsh_integration

        return uninstall_dsh_integration()
    if aid == "ds-bot":
        return _disconnect_cordis_home(home / ".ds-bot")
    if aid == "claude-code":
        return _disconnect_json_mcp(home / ".claude.json", "mcpServers", skill_dir=home / ".claude" / "skills" / "harness-bridge")
    if aid == "cursor":
        return _disconnect_json_mcp(home / ".cursor" / "mcp.json", "mcpServers", skill_dir=home / ".cursor" / "skills" / "harness-bridge")
    if aid == "opencode":
        opencode_dir = home / ".config" / "opencode"
        opencode_cfg = opencode_dir / "opencode.jsonc" if (opencode_dir / "opencode.jsonc").is_file() else (opencode_dir / "opencode.json")
        return _disconnect_json_mcp(opencode_cfg, "mcp", skill_dir=opencode_dir / "skills" / "harness-bridge")
    if aid == "gemini-cli":
        return _disconnect_json_mcp(home / ".gemini" / "settings.json", "mcpServers")
    if aid == "vscode":
        return _disconnect_json_mcp(roam / "Code" / "User" / "mcp.json", "servers")
    if aid == "windsurf":
        return _disconnect_json_mcp(home / ".codeium" / "windsurf" / "mcp_config.json", "mcpServers")
    if aid == "cline":
        cdir = _find_ext_storage("saoudrizwan.claude-dev")
        return _disconnect_json_mcp(cdir / "settings" / "cline_mcp_settings.json", "mcpServers") if cdir else {"connected": False}
    if aid == "roo-code":
        rdir = _find_ext_storage("rooveterinaryinc.roo-cline")
        return _disconnect_json_mcp(rdir / "settings" / "mcp_settings.json", "mcpServers") if rdir else {"connected": False}
    if aid == "trae":
        return _disconnect_json_mcp(roam / "Trae" / "User" / "mcp.json", "mcpServers")
    if aid == "zed":
        zed_cfg = (roam / "Zed" / "settings.json") if os.name == "nt" else (home / ".config" / "zed" / "settings.json")
        return _disconnect_json_mcp(zed_cfg, "context_servers")
    if aid == "kimi-code":
        return _disconnect_json_mcp(home / ".kimi" / "mcp.json", "mcpServers")
    if aid == "qwen-code":
        return _disconnect_json_mcp(home / ".qwen" / "settings.json", "mcpServers")
    if aid == "codebuddy":
        return _disconnect_json_mcp(home / ".workbuddy" / ".mcp.json", "mcpServers", skill_dir=home / ".workbuddy" / "skills" / "harness-bridge")
    if aid == "codebuddy-pro":
        return _disconnect_json_mcp(home / ".workbuddy-ai" / ".mcp.json", "mcpServers", skill_dir=home / ".workbuddy-ai" / "skills" / "harness-bridge")

    raise ValueError(f"Unknown catalog agent '{agent_id}'")
