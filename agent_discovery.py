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

import hashlib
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
    STATE_DIR,
    CODEX_MCP_NAME,
    discover_dsh_profiles,
    get_config,
    get_self_invocation,
    is_dsh_ui_profile,
    mesh_agent_token,
    mesh_agent_token_file,
    revoke_agent_token_file,
    local_process_lock,
    safe_which,
    validate_loopback_console_url,
)
from cli_stream_bridge import find_agent_cli
import mesh_jsonc
import mesh_opencode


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


def _is_unsafe_env_root(raw: str) -> bool:
    if not raw or any(ord(c) < 32 for c in raw):
        return True
    if raw.startswith("\\\\") or raw.startswith("//"):
        return True
    p = Path(raw).expanduser()
    return not p.is_absolute() or ".." in p.parts


def _appdata_roaming() -> Path:
    if os.name == "nt":
        raw = os.environ.get("APPDATA", "").strip()
        if raw and not _is_unsafe_env_root(raw):
            return Path(raw)
        return Path.home() / "AppData" / "Roaming"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    raw = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if raw and not _is_unsafe_env_root(raw):
        return Path(raw)
    return Path.home() / ".config"


def _appdata_local() -> Path:
    if os.name == "nt":
        raw = os.environ.get("LOCALAPPDATA", "").strip()
        if raw and not _is_unsafe_env_root(raw):
            return Path(raw)
        return Path.home() / "AppData" / "Local"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    raw = os.environ.get("XDG_DATA_HOME", "").strip()
    if raw and not _is_unsafe_env_root(raw):
        return Path(raw)
    return Path.home() / ".local" / "share"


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
    return mesh_jsonc.masked(raw)


def _read_json_dict(path: Path) -> Dict[str, Any]:
    return mesh_jsonc.parse(mesh_jsonc.read_bytes(path))


def _claude_paths(home: Path, *, writing: bool = False) -> Tuple[Optional[Path], Optional[Path]]:
    directory = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip()
    if directory:
        if _is_unsafe_env_root(directory):
            if writing:
                raise ValueError("CLAUDE_CONFIG_DIR 必须是本机绝对路径，不能为相对或网络路径")
            return None, None
        root = Path(directory).expanduser()
        return root, root / ".claude.json"
    return home / ".claude", home / ".claude.json"


def _profile_file(home: Path, variable: str, *, writing: bool = False) -> Optional[Path]:
    """Use each CLI's user profile, never a relative, traversal, or UNC network path."""
    value = os.environ.get(variable, "").strip()
    if value:
        if _is_unsafe_env_root(value):
            if writing:
                raise ValueError(f"{variable} 必须是本机绝对路径，不能为相对或网络路径")
            return None
        root = Path(value).expanduser()
    else:
        if variable == "KIMI_CODE_HOME":
            root = home / ".kimi-code"
        elif variable == "MINIMAX_DATA_DIR":
            root = home / ".minimax"
        else:
            root = home
    if variable in ("KIMI_CODE_HOME", "MINIMAX_DATA_DIR"):
        return root / "mcp.json"
    if variable == "GEMINI_CLI_HOME":
        return root / ".gemini" / "settings.json"
    raise ValueError("Unknown CLI profile")


def _servers(data: dict, key: str) -> dict:
    for name in key.split("."):
        data = data.get(name, {})
        if not isinstance(data, dict):
            raise ValueError("MCP 配置字段类型不匹配")
    return data


def _edit_server(path: Path, top_key: str, entry: Any) -> None:
    mesh_jsonc._reject_links(path)
    with local_process_lock(path.with_name(".mesh-model.lock")) as locked:
        if not locked:
            raise ValueError("客户端配置正忙，请稍后重试")
        before = mesh_jsonc.read_bytes(path)
        data = mesh_jsonc.parse(before)
        container = _servers(data, top_key)
        if "harness_bridge" in container:
            prior = container["harness_bridge"]
            if prior == entry:
                return
            if not _mesh_managed_stdio(prior):
                raise ValueError("配置中已存在其他应用的同名 MCP")
            if entry is mesh_jsonc.DELETE and not _current_install(prior):
                raise ValueError("注册属于其他安装目录或应用")
            if entry is not mesh_jsonc.DELETE:
                if prior.get("disabled") is True or prior.get("enabled") is False:
                    raise ValueError("宿主已停用此服务，请先在宿主中核对接入状态")
                # Never broaden the host's own approval policy on re-registration.
                for name in ("autoApprove", "alwaysAllow", "allowedTools", "disabledTools", "trust"):
                    if name in prior:
                        entry[name] = prior[name]
                if prior == entry:
                    return
        elif entry is mesh_jsonc.DELETE:
            return
        content = mesh_jsonc.edit(before, [*top_key.split("."), "harness_bridge"], entry)
        if before and not _backup_adjacent(path):
            raise ValueError("无法备份客户端配置，未执行写入")
        mesh_jsonc.replace(path, before, content)


def _command_parts(entry: dict) -> list:
    command = entry.get("command", "")
    if isinstance(command, list):
        return command
    if isinstance(command, dict):
        # Older Zed registrations used a nested command object.
        entry = command
        command = entry.get("path")
    args = entry.get("args", [])
    return [command, *args] if isinstance(command, str) and isinstance(args, list) else []


def _current_install(entry: dict) -> bool:
    parts = _command_parts(entry)
    root = ROOT.resolve().as_posix().casefold()
    valid_bins = (root + "/bridge_mcp.py", root + "/ai-harness-mesh.exe", root + "/ai-harness-mesh")
    return any(isinstance(p, str) and p.replace("\\", "/").casefold() in valid_bins for p in parts)


def _mcp_invocation_for(agent_id: str, cfg: Dict[str, Any]) -> Tuple[str, List[str]]:
    inv = get_self_invocation("mcp", ["--agent", agent_id])
    if not getattr(sys, "frozen", False) and cfg.get("python_exe"):
        inv[0] = Path(cfg["python_exe"]).as_posix()
        inv[3] = Path(inv[3]).as_posix()
    else:
        inv[0] = Path(inv[0]).as_posix()
    return inv[0], inv[1:]


def _skill_stamp(body: bytes) -> bytes:
    owner = os.path.normcase(str(ROOT.resolve())).encode("utf-8")
    checksum = hashlib.sha256(owner + b"\0" + body).hexdigest().encode("ascii")
    return b"\n<!-- ai-harness-mesh " + checksum + b" -->\n"


def _managed_skill(data: bytes) -> bool:
    body, marker, tail = data.rpartition(b"\n<!-- ai-harness-mesh ")
    return bool(marker and marker + tail == _skill_stamp(body))


def _skill_is_link(path: Path) -> bool:
    from bridge_config import is_symlink_or_junction
    return is_symlink_or_junction(path)


def _write_agent_skill(skill_dir: Path, agent_id: str, display_name: str, cfg: Dict[str, Any]) -> str:
    from setup_bridge import _build_skill_body_common

    for anc in (skill_dir, skill_dir.parent, skill_dir.parent.parent):
        if _skill_is_link(anc):
            raise ValueError("技能目录是链接，已保留")
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_file = skill_dir / "SKILL.md"
    content = (
        "---\n"
        "name: harness-bridge\n"
        f"description: Bidirectional MCP Mesh collaboration bridge connecting {display_name} (`{agent_id}`) with peer coding agents.\n"
        "---\n\n"
        + _build_skill_body_common(cfg)
    )
    body = content.encode("utf-8")
    before = mesh_jsonc.read_bytes(skill_file)
    if (skill_file.exists() and not _managed_skill(before) and
            before.replace(b"\r\n", b"\n") != body):
        raise ValueError("保留现有的自定义技能文件")
    data = body + _skill_stamp(body)
    if data != before:
        mesh_jsonc.replace(skill_file, before, data)
    return str(skill_file)


def _remove_agent_skill(skill_dir: Path) -> None:
    skill = skill_dir / "SKILL.md"
    for anc in (skill, skill_dir, skill_dir.parent, skill_dir.parent.parent):
        if _skill_is_link(anc):
            raise ValueError("技能路径是链接，已保留")
    if not skill.is_file():
        return
    if not _managed_skill(mesh_jsonc.read_bytes(skill)):
        raise ValueError("保留已修改或无法确认归属的技能文件")
    skill.unlink()
    try:
        skill_dir.rmdir()
    except OSError:
        pass  # Never remove other files placed here by the user.


# ---------------------------------------------------------------------------
# Surgical JSON / Cordis Connectors
# ---------------------------------------------------------------------------

def _has_json_mcp_key(mcp_file: Path, top_key: str, server_name: str = "harness_bridge") -> bool:
    if not mcp_file.is_file():
        return False
    try:
        data = _read_json_dict(mcp_file)
        entry = _servers(data, top_key).get(server_name)
        return (_mesh_managed_stdio(entry) and _current_install(entry)
                and entry.get("enabled") is not False and entry.get("disabled") is not True)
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
    try:
        _edit_server(mcp_file, top_key, entry_value)
    except ValueError as exc:
        return {"connected": False, "error": str(exc), "config_file": str(mcp_file)}
    res: Dict[str, Any] = {"connected": True, "config_file": str(mcp_file)}
    if skill_dir is not None:
        try:
            res["skill_file"] = _write_agent_skill(skill_dir, agent_id, display_name, cfg)
        except (OSError, ValueError) as exc:
            res["skill_warning"] = str(exc)
    return res


def _mesh_managed_stdio(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    command, *args = _command_parts(entry) or [""]
    command = str(command).replace("\\", "/").lower()
    is_frozen_cmd = (command.endswith("/ai-harness-mesh.exe") or command.endswith("/ai-harness-mesh")) and "--mcp" in args
    return is_frozen_cmd or any(
        isinstance(part, str) and part.replace("\\", "/").lower().endswith("/bridge_mcp.py") for part in args
    )


def _disconnect_json_mcp(mcp_file: Path, top_key: str, *, skill_dir: Optional[Path] = None) -> Dict[str, Any]:
    if mcp_file.is_file():
        try:
            _edit_server(mcp_file, top_key, mesh_jsonc.DELETE)
        except ValueError as exc:
            return {"connected": True, "error": str(exc), "config_file": str(mcp_file)}
    if skill_dir is not None:
        try:
            _remove_agent_skill(skill_dir)
        except (OSError, ValueError) as exc:
            return {"connected": False, "config_file": str(mcp_file), "skill_warning": str(exc)}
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

    console_url = validate_loopback_console_url(cfg.get("console_url", "http://127.0.0.1:8765"))
    skills_dir = home_dir / "skills"
    for anc in (home_dir, skills_dir, skills_dir / "harness-bridge.md"):
        if _skill_is_link(anc):
            raise ValueError("Cordis 技能路径是链接，已拒绝写入")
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
                eff_state_dir = Path(cfg["state_dir"])
                token_file = mesh_agent_token_file(
                    agent_id,
                    state_dir=eff_state_dir,
                    token=mesh_agent_token(agent_id, state_dir=eff_state_dir),
                )
                stream_snippet = (
                    "\n# --- BEGIN dsh-harness-bridge-stream ---\n"
                    "- insert:\n"
                    "    - id: dsh-harness-bridge-stream\n"
                    f"      name: {json.dumps(entry_js, ensure_ascii=False)}\n"
                    "      disabled: false\n"
                    "      config:\n"
                    f"        agentId: {json.dumps(agent_id, ensure_ascii=False)}\n"
                    f"        consoleUrl: {json.dumps(console_url, ensure_ascii=False)}\n"
                    f"        agentTokenFile: {json.dumps(token_file.resolve().as_posix(), ensure_ascii=False)}\n"
                    f"        stateDir: {json.dumps(eff_state_dir.resolve().as_posix(), ensure_ascii=False)}\n"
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


def _disconnect_cordis_home(home_dir: Path, *, agent_id: str = "", state_dir: Optional[Path] = None) -> Dict[str, Any]:
    from setup_bridge import _strip_delimited_block, atomic_config_write

    for pdir in discover_dsh_profiles(home_dir):
        if _skill_is_link(pdir):
            continue
        pf = pdir / "cordis.patch.yml"
        if pf.is_file() and not _skill_is_link(pf):
            orig = pf.read_text(encoding="utf-8")
            cleaned = _strip_delimited_block(orig, "# --- BEGIN ai-harness-bridge ---", "# --- END ai-harness-bridge ---")
            cleaned = _strip_delimited_block(
                cleaned, "# --- BEGIN dsh-harness-bridge-stream ---", "# --- END dsh-harness-bridge-stream ---"
            )
            if cleaned != orig:
                atomic_config_write(pf, cleaned)
        for dest in (pdir / "dsh-plugin-harness-bridge", pdir / "node_modules" / "dsh-plugin-harness-bridge"):
            if _skill_is_link(dest) or _skill_is_link(dest.parent):
                continue
            if dest.exists():
                shutil.rmtree(dest, ignore_errors=True)
    sf = home_dir / "skills" / "harness-bridge.md"
    if sf.is_file() and not _skill_is_link(sf) and not _skill_is_link(sf.parent):
        sf.unlink(missing_ok=True)
    if agent_id:
        revoke_agent_token_file(agent_id, state_dir=state_dir)
    return {"connected": False, "token_revoked": bool(agent_id)}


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
    agy_manifest = agy_cfg / "plugins" / "ai-harness-bridge" / "plugin.json"
    agy_signals = [
        home / ".antigravity" / "settings.json",
        home / ".gemini" / "antigravity",
        home / ".gemini" / "antigravity-ide",
        local / "Programs" / "antigravity" / "Antigravity.exe",
        local / "Programs" / "antigravity-ide" / "Antigravity.exe",
        local / "Programs" / "antigravity-ide" / "Antigravity IDE.exe",
        Path("/Applications/Antigravity.app"),
        Path("/Applications/Antigravity IDE.app"),
    ]
    agy_hit = next((p for p in agy_signals if p.exists()), None)
    agy_conn = agy_manifest.is_file()
    if agy_hit is None and agy_conn:
        agy_hit = agy_manifest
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
    claude_dir, claude_global_mcp = _claude_paths(home)
    claude_settings = (claude_dir / "settings.json") if claude_dir else None
    claude_cli = find_agent_cli("claude-code", cfg)
    claude_hit = (
        Path(claude_cli)
        if claude_cli
        else (
            claude_settings if (claude_settings and claude_settings.is_file())
            else (
                claude_global_mcp if (claude_global_mcp and claude_global_mcp.is_file())
                else (claude_dir if (claude_dir and claude_dir.is_dir()) else None)
            )
        )
    )
    claude_conn = bool(claude_global_mcp and _has_json_mcp_key(claude_global_mcp, "mcpServers"))

    # 5. Cursor (`~/.cursor/cli-config.json` / `~/.cursor/mcp.json` / Cursor App / `cursor-agent` CLI)
    cursor_mcp = home / ".cursor" / "mcp.json"
    cursor_cli_cfg = home / ".cursor" / "cli-config.json"
    cursor_app = local / "Programs" / "cursor" / "Cursor.exe" if os.name == "nt" else Path("/Applications/Cursor.app")
    cursor_agent_cli = find_agent_cli("cursor", cfg)
    cursor_editor_bin = safe_which("cursor")
    cursor_hit = next(
        (p for p in (Path(cursor_agent_cli) if cursor_agent_cli else None, cursor_cli_cfg, cursor_mcp, cursor_app, Path(cursor_editor_bin) if cursor_editor_bin else None) if p and p.exists()),
        None,
    )
    cursor_conn = _has_json_mcp_key(cursor_mcp, "mcpServers")

    # 6. OpenCode (`~/.config/opencode/opencode.json` / `opencode` CLI)
    try:
        opencode_cfg = mesh_opencode.config_path()
    except ValueError:
        opencode_cfg = None
    opencode_cli = find_agent_cli("opencode", cfg)
    opencode_hit = Path(opencode_cli) if opencode_cli else (opencode_cfg if (opencode_cfg and opencode_cfg.is_file()) else None)
    opencode_major = mesh_opencode.major(opencode_cli) if (opencode_cfg and opencode_cfg.exists()) else None
    oc_key = mesh_opencode.mcp_key(opencode_cfg, opencode_major) if opencode_cfg else "mcp"
    opencode_conn = bool(opencode_cfg and _has_json_mcp_key(opencode_cfg, oc_key))
    oc_stream = opencode_major in (1, 2) and not mesh_opencode.external_config()

    # 7. Gemini CLI (`gemini` CLI / `~/.gemini/settings.json`)
    gem_settings = _profile_file(home, "GEMINI_CLI_HOME")
    gem_cli = find_agent_cli("gemini-cli", cfg)
    gem_hit = Path(gem_cli) if gem_cli else (gem_settings if gem_settings and gem_settings.is_file() else None)
    gem_conn = bool(gem_settings and _has_json_mcp_key(gem_settings, "mcpServers"))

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
    zed_bin = safe_which("zed")
    zed_hit = zed_cfg if zed_cfg.is_file() else (Path(zed_bin) if zed_bin else None)
    zed_conn = _has_json_mcp_key(zed_cfg, "context_servers")

    # 15. Kimi Code 2.x. Leave the legacy Python client's .kimi profile intact.
    kimi_mcp = _profile_file(home, "KIMI_CODE_HOME")
    kimi_cli = find_agent_cli("kimi-code", cfg)
    kimi_hit = Path(kimi_cli) if kimi_cli else None
    if not kimi_hit and kimi_mcp and kimi_mcp.parent.is_dir():
        kimi_hit = kimi_mcp if kimi_mcp.is_file() else kimi_mcp.parent
    kimi_conn = bool(kimi_mcp and _has_json_mcp_key(kimi_mcp, "mcpServers"))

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

    # 19. MiniMax Code (`mcode` CLI / `~/.minimax/mcp.json` / `~/.minimax/config.yaml`)
    minimax_mcp = _profile_file(home, "MINIMAX_DATA_DIR")
    minimax_dir = minimax_mcp.parent if minimax_mcp else None
    minimax_cli = find_agent_cli("minimax-code", cfg)
    minimax_hit = Path(minimax_cli) if minimax_cli else None
    if not minimax_hit and minimax_dir:
        minimax_yaml = minimax_dir / "config.yaml"
        if minimax_mcp and minimax_mcp.is_file():
            minimax_hit = minimax_mcp
        elif minimax_yaml.is_file():
            minimax_hit = minimax_yaml
        elif minimax_dir.is_dir():
            minimax_hit = minimax_dir
    minimax_conn = bool(minimax_mcp and _has_json_mcp_key(minimax_mcp, "mcpServers"))

    # 20. Devin (`devin` CLI / `%APPDATA%\devin\mcp_config.json` or `~/.config/devin/mcp_config.json`)
    devin_mcp = (roam / "devin" / "mcp_config.json") if os.name == "nt" else (home / ".config" / "devin" / "mcp_config.json")
    devin_cfg = devin_mcp.parent / "config.json"
    devin_bin = safe_which("devin")
    devin_hit = (
        Path(devin_bin)
        if devin_bin
        else (devin_mcp if devin_mcp.is_file() else (devin_cfg if devin_cfg.is_file() else (devin_mcp.parent if devin_mcp.parent.is_dir() else None)))
    )
    devin_conn = _has_json_mcp_key(devin_mcp, "mcpServers")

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
            "detected_path": _pretty_home_path(claude_hit or claude_settings or ""),
            "target_config": _pretty_home_path(claude_global_mcp or ""),
        },
        {
            "agent_id": "cursor",
            "display_name": "Cursor",
            "color": "#38bdf8",
            "transport": "cli_stream" if cursor_agent_cli else "mcp_stdio",
            "stream_mode": "cli_live" if cursor_agent_cli else "mcp_passive",
            "auto_stream": bool(cursor_agent_cli),
            "cli_exe": cursor_agent_cli or "",
            "capability_tag": "只读 CLI · 可选" if cursor_agent_cli else "MCP 手动接单",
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
            "transport": "cli_stream" if oc_stream else "mcp_stdio",
            "stream_mode": "cli_live" if oc_stream else "mcp_passive",
            "auto_stream": oc_stream,
            "cli_exe": opencode_cli or "",
            "capability_tag": "只读 CLI · 可选" if oc_stream else "MCP 手动接单",
            "default_role": "终端敏捷编码、跨模型对比验证与脚本自动化",
            "detected": opencode_hit is not None,
            "connected": opencode_conn,
            "detected_path": _pretty_home_path(opencode_hit or opencode_cfg or ""),
            "target_config": _pretty_home_path(opencode_cfg or ""),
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
            "transport": "cli_stream" if gem_cli else "mcp_stdio",
            "stream_mode": "cli_live" if gem_cli else "mcp_passive",
            "auto_stream": bool(gem_cli),
            "cli_exe": gem_cli or "",
            "capability_tag": "只读 CLI · 可选" if gem_cli else "MCP 手动接单",
            "default_role": "超长上下文检索、多模态资料汇总与快速核查",
            "detected": gem_hit is not None,
            "connected": gem_conn,
            "detected_path": _pretty_home_path(gem_hit or gem_settings or ""),
            "target_config": _pretty_home_path(gem_settings or ""),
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
            "transport": "cli_stream" if kimi_cli else "mcp_stdio",
            "stream_mode": "cli_live" if kimi_cli else "mcp_passive",
            "auto_stream": bool(kimi_cli),
            "cli_exe": kimi_cli or "",
            "capability_tag": "只读 CLI · 可选" if kimi_cli else "MCP 手动接单",
            "default_role": "长文档理解、逻辑查漏与专项实现",
            "detected": kimi_hit is not None,
            "connected": kimi_conn,
            "detected_path": _pretty_home_path(kimi_hit or kimi_mcp or ""),
            "target_config": _pretty_home_path(kimi_mcp or ""),
        },
        {
            "agent_id": "qwen-code",
            "display_name": "Qwen Code",
            "color": "#22c55e",
            "transport": "cli_stream" if qwen_cli else "mcp_stdio",
            "stream_mode": "cli_live" if qwen_cli else "mcp_passive",
            "auto_stream": bool(qwen_cli),
            "cli_exe": qwen_cli or "",
            "capability_tag": "只读 CLI · 可选" if qwen_cli else "MCP 手动接单",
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
            "transport": "cli_stream" if wb_cli else "mcp_stdio",
            "stream_mode": "cli_live" if wb_cli else "mcp_passive",
            "auto_stream": bool(wb_cli),
            "cli_exe": wb_cli or "",
            "capability_tag": "只读 CLI · 可选" if wb_cli else "MCP 手动接单",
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
        {
            "agent_id": "minimax-code",
            "display_name": "MiniMax Code",
            "color": "#f97316",
            "transport": "cli_stream" if minimax_cli else "mcp_stdio",
            "stream_mode": "cli_live" if minimax_cli else "mcp_passive",
            "auto_stream": bool(minimax_cli),
            "cli_exe": minimax_cli or "",
            "capability_tag": "只读 CLI · 可选" if minimax_cli else "MCP 手动接单",
            "default_role": "终端流式编码、长上下文工程分析与交叉复核",
            "detected": minimax_hit is not None,
            "connected": minimax_conn,
            "detected_path": _pretty_home_path(minimax_hit or minimax_mcp or ""),
            "target_config": _pretty_home_path(minimax_mcp or ""),
        },
        {
            "agent_id": "devin",
            "display_name": "Devin",
            "color": "#10b981",
            "transport": "mcp_stdio",
            "stream_mode": "mcp_passive",
            "auto_stream": False,
            "cli_exe": devin_bin or "",
            "capability_tag": "MCP 手动接单",
            "default_role": "自主软件工程、多步骤仓库分析与端到端实现",
            "detected": devin_hit is not None,
            "connected": devin_conn,
            "detected_path": _pretty_home_path(devin_hit or devin_mcp),
            "target_config": _pretty_home_path(devin_mcp),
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
        cdir, cmcp = _claude_paths(home, writing=True)
        return _connect_json_mcp(
            cmcp,
            "mcpServers",
            {"type": "stdio", **stdio_entry},
            skill_dir=cdir / "skills" / "harness-bridge",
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
        opencode_cfg = mesh_opencode.config_path()
        mesh_opencode.require_standard_path(opencode_cfg)
        opencode_dir = opencode_cfg.parent
        key = mesh_opencode.mcp_key(opencode_cfg, mesh_opencode.major(find_agent_cli(aid, effective_cfg)))
        return _connect_json_mcp(
            opencode_cfg,
            key,
            {
                "type": "local",
                "command": [cmd_bin, *cmd_args],
                **({"enabled": True} if key == "mcp" else {}),
                "environment": {"PYTHONUTF8": "1"},
            },
            skill_dir=opencode_dir / "skills" / "harness-bridge",
            agent_id=aid,
            display_name="OpenCode",
            cfg=effective_cfg,
        )
    if aid == "gemini-cli":
        return _connect_json_mcp(
            _profile_file(home, "GEMINI_CLI_HOME", writing=True),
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
            stdio_entry,
            agent_id=aid,
            display_name="Zed",
            cfg=effective_cfg,
        )
    if aid == "kimi-code":
        return _connect_json_mcp(
            _profile_file(home, "KIMI_CODE_HOME", writing=True),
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
    if aid == "minimax-code":
        mm_mcp = _profile_file(home, "MINIMAX_DATA_DIR", writing=True)
        return _connect_json_mcp(
            mm_mcp,
            "mcpServers",
            stdio_entry,
            skill_dir=mm_mcp.parent / "skills" / "harness-bridge",
            agent_id=aid,
            display_name="MiniMax Code",
            cfg=effective_cfg,
        )
    if aid == "devin":
        devin_mcp = (roam / "devin" / "mcp_config.json") if os.name == "nt" else (home / ".config" / "devin" / "mcp_config.json")
        return _connect_json_mcp(
            devin_mcp,
            "mcpServers",
            stdio_entry,
            agent_id=aid,
            display_name="Devin",
            cfg=effective_cfg,
        )

    raise ValueError(f"Unknown catalog agent '{agent_id}'")


def disconnect_catalog_agent(agent_id: str, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Surgically remove `harness_bridge` from `agent_id`, restoring its prior config cleanly."""
    effective_cfg = cfg or get_config()
    aid = (agent_id or "").lower().strip()
    home = Path.home()
    roam = _appdata_roaming()
    state_dir = Path(effective_cfg.get("state_dir") or STATE_DIR)

    def _finalize(res: Dict[str, Any]) -> Dict[str, Any]:
        if isinstance(res, dict) and not res.get("connected") and not res.get("error"):
            revoke_agent_token_file(aid, state_dir=state_dir)
            res.setdefault("token_revoked", True)
        return res

    if aid == "antigravity":
        from setup_bridge import uninstall_antigravity_plugin

        return _finalize(uninstall_antigravity_plugin())
    if aid == "codex":
        from setup_bridge import uninstall_codex_integration

        return _finalize(uninstall_codex_integration())
    if aid == "dsh":
        from setup_bridge import uninstall_dsh_integration

        return uninstall_dsh_integration()
    if aid == "ds-bot":
        return _disconnect_cordis_home(home / ".ds-bot", agent_id=aid, state_dir=state_dir)
    if aid == "claude-code":
        cdir, cmcp = _claude_paths(home, writing=True)
        return _finalize(_disconnect_json_mcp(cmcp, "mcpServers", skill_dir=cdir / "skills" / "harness-bridge"))
    if aid == "cursor":
        return _finalize(_disconnect_json_mcp(home / ".cursor" / "mcp.json", "mcpServers", skill_dir=home / ".cursor" / "skills" / "harness-bridge"))
    if aid == "opencode":
        opencode_cfg = mesh_opencode.config_path()
        mesh_opencode.require_standard_path(opencode_cfg)
        key = mesh_opencode.mcp_key(opencode_cfg, mesh_opencode.major(find_agent_cli(aid, effective_cfg)))
        # A previous version may have mounted a legacy entry. Only remove
        # records positively owned by this copy of Mesh.
        for section in ("mcp", "mcp.servers"):
            if section != key and _has_json_mcp_key(opencode_cfg, section):
                _disconnect_json_mcp(opencode_cfg, section)
        return _finalize(_disconnect_json_mcp(opencode_cfg, key, skill_dir=opencode_cfg.parent / "skills" / "harness-bridge"))
    if aid == "gemini-cli":
        return _finalize(_disconnect_json_mcp(_profile_file(home, "GEMINI_CLI_HOME", writing=True), "mcpServers"))
    if aid == "vscode":
        return _finalize(_disconnect_json_mcp(roam / "Code" / "User" / "mcp.json", "servers"))
    if aid == "windsurf":
        return _finalize(_disconnect_json_mcp(home / ".codeium" / "windsurf" / "mcp_config.json", "mcpServers"))
    if aid == "cline":
        cdir = _find_ext_storage("saoudrizwan.claude-dev")
        return _finalize(_disconnect_json_mcp(cdir / "settings" / "cline_mcp_settings.json", "mcpServers") if cdir else {"connected": False})
    if aid == "roo-code":
        rdir = _find_ext_storage("rooveterinaryinc.roo-cline")
        return _finalize(_disconnect_json_mcp(rdir / "settings" / "mcp_settings.json", "mcpServers") if rdir else {"connected": False})
    if aid == "trae":
        return _finalize(_disconnect_json_mcp(roam / "Trae" / "User" / "mcp.json", "mcpServers"))
    if aid == "zed":
        zed_cfg = (roam / "Zed" / "settings.json") if os.name == "nt" else (home / ".config" / "zed" / "settings.json")
        return _finalize(_disconnect_json_mcp(zed_cfg, "context_servers"))
    if aid == "kimi-code":
        return _finalize(_disconnect_json_mcp(_profile_file(home, "KIMI_CODE_HOME", writing=True), "mcpServers"))
    if aid == "qwen-code":
        return _finalize(_disconnect_json_mcp(home / ".qwen" / "settings.json", "mcpServers"))
    if aid == "codebuddy":
        return _finalize(_disconnect_json_mcp(home / ".workbuddy" / ".mcp.json", "mcpServers", skill_dir=home / ".workbuddy" / "skills" / "harness-bridge"))
    if aid == "codebuddy-pro":
        return _finalize(_disconnect_json_mcp(home / ".workbuddy-ai" / ".mcp.json", "mcpServers", skill_dir=home / ".workbuddy-ai" / "skills" / "harness-bridge"))
    if aid == "minimax-code":
        mm_mcp = _profile_file(home, "MINIMAX_DATA_DIR", writing=True)
        return _finalize(_disconnect_json_mcp(mm_mcp, "mcpServers", skill_dir=mm_mcp.parent / "skills" / "harness-bridge"))
    if aid == "devin":
        devin_mcp = (roam / "devin" / "mcp_config.json") if os.name == "nt" else (home / ".config" / "devin" / "mcp_config.json")
        return _finalize(_disconnect_json_mcp(devin_mcp, "mcpServers"))

    raise ValueError(f"Unknown catalog agent '{agent_id}'")
