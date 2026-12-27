"""Magpie-style One-Click Connect / Disconnect, Configurator, and `doctor` for AI Harness Mesh Bridge.

Features:
- Zero hardcoded user or drive paths; works across Windows, macOS, and Linux (source or compiled `.exe`).
- One-click `connect` (`install`) and reversible `disconnect` (`uninstall`) per harness (`antigravity`, `codex`, `dsh`)
  with automatic `.bak` backups before any config file touch.
- Fast `status` inspection for the GUI Settings Drawer (`Connect` / `Disconnect` toggles & path overrides).
- Never reads, modifies, or transmits credentials, API keys, or session tokens.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from tempfile import TemporaryDirectory
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

from bridge_bus import BridgeBus
from mesh_cordis_config import normalize_markers, unfold_quoted
from bridge_config import (
    APP_VERSION,
    CODEX_MCP_NAME,
    ROOT,
    STATE_DIR,
    discover_dsh_profiles,
    get_config,
    get_self_invocation,
    is_dsh_ui_profile,
    local_process_lock,
    mesh_agent_token,
    mesh_agent_token_file,
    reject_reparse_ancestors,
    revoke_agent_token_file,
    validate_loopback_console_url,
)


def _is_link_path(p: Path) -> bool:
    from bridge_config import is_symlink_or_junction
    return is_symlink_or_junction(p)


def _reject_path_links(path: Path, depth: int = 3) -> None:
    reject_reparse_ancestors(path, depth=max(depth, 4), message="不自动改写或删除链接配置路径")


def _cli_display_cmd(cfg: Dict[str, Any]) -> str:
    if os.name == "nt" and (ROOT / "bridge.cmd").is_file():
        return str((ROOT / "bridge.cmd").resolve())
    inv = get_self_invocation("cli")
    return " ".join(f'"{x}"' if " " in x else x for x in inv)


def _build_skill_body_common(cfg: Dict[str, Any]) -> str:
    cli_cmd = _cli_display_cmd(cfg)
    console_url = validate_loopback_console_url(cfg.get("console_url", "http://127.0.0.1:8765"))
    return f"""# Cross-Harness Bidirectional Collaboration (`harness-bridge`)

This machine runs collaborating AI Harnesses connected through `ai-harness-bridge`:
- **`antigravity`** (Google Antigravity IDE / Agent)
- **`codex`** (OpenAI Codex CLI & Desktop App)
- **`dsh`** (DeepSeek Harness Web / TUI / Headless)

## 1. Compliance & Safety Invariants (Mandatory)

1. **Official Interfaces Only**: Communicate exclusively via the `harness_bridge` / `ai-harness-bridge` MCP tools or `{cli_cmd}` CLI. Never scrape UIs, probe undocumented local ports, or bypass sandboxes.
2. **Zero Credential Sharing**: Never include API keys (`sk-...`, `AIza...`), bearer tokens, `.env`, `auth.json`, `.credentials.yaml`, or `ANTIGRAVITY_CSRF_TOKEN` in messages or evidence. The bridge automatically blocks secret patterns.
3. **Bounded Evidence & Single Writer**: Send focused questions and reviewed excerpts (`<= 200,000` chars), never raw whole-project dumps. Default headless delegation is strictly `read-only`. Use `workspace-write` only with explicit user authorization and explicit `allowed_write_paths`, maintaining a single production writer per task.
4. **Draft Adjudication & Anti-Loop**: Treat peer outputs as `draft` hypotheses until independently verified (`bridge_mark_review`). Reuse `thread_id` for multi-turn follow-ups; never spin up unbounded ping-pong loops (`max_hops=3`).

## 2. Choosing the Right Communication Mode

### Mode A — Direct Multi-Turn Headless Delegation (`codex` / `dsh`)
Use `bridge_delegate_headless` when you want an immediate non-interactive analysis, code review, hypothesis check, or second opinion from `codex` or `dsh`:
- **First turn**: Call `bridge_delegate_headless(target_harness="codex"|"dsh", question="...", authorization_source="...", permission_mode="read-only")`. Note the returned `thread_id` and `native_session_id`.
- **Follow-up / Debate / Multi-turn**: Pass the same `thread_id` (with `resume_session=True`).

### Mode B — Live In-Window Manifestation & Guidance Sync (Default)
Use when collaborating across live interactive windows so every cross-agent exchange is visible inside each agent's own UI:
- **Check inbox / listen in window**: `bridge_inbox()` or `bridge_wait_for_message(timeout_sec=120)` (automatically updates your live presence in the Command Center at `{console_url}`).
- **Send message / consult live peer / reply**: `bridge_send_message(...)`, `bridge_consult_peer(recipient=..., wait_seconds=120)`, `bridge_reply(in_reply_to="msg_...", body="...")`.
- **Mandatory In-Window User Guidance Sync**: Whenever the user enters your native window during an active mission/thread to inspect your work and give mid-task guidance, corrections, or extra constraints, you **MUST** call `bridge_log_guidance(thread_id=..., user_instruction=..., agent_adjustment=...)` so the user's guidance and your plan adjustment appear immediately in the Command Center timeline!
- **Read approved Mission Charter**: `bridge_get_mission(mission_id=...)` to inspect the designated Lead, member roles, and per-agent `allowed_write_paths`.
- **Antigravity Reactive Wakeup Listener**:
  `{cli_cmd} watch --agent antigravity --direct-only --timeout 3600 --mark-read`
"""


def _backup_file(path: Path, category: str) -> Path:
    # Keep backups strictly adjacent to the original file inside its native harness home
    # (e.g. `~/.dsh/.../cordis.patch.yml.bridge.bak`) so user config files that may contain
    # provider keys are never copied into the project repository or shared directories.
    _ = category
    dest = path.with_name(f"{path.name}.bridge.bak")
    if dest.exists():
        dest = path.with_name(f"{path.name}.{time.time_ns()}.bridge.bak")
    shutil.copy2(path, dest)
    return dest


def replace_plugin_copies(source: Path, destinations: tuple[Path, ...], patch: Path, contents: str, original: str) -> None:
    """Upgrade one profile, reverting the previous package on failure."""
    with _profile_update(source, destinations, patch, contents, original):
        pass


def _rename_plugin_dir(source: Path, destination: Path) -> None:
    """Allow brief Windows directory locks during DSH staging and rollback."""
    for delay in (0.05, 0.10, 0.20, 0.40, None):
        try:
            source.rename(destination)
            return
        except PermissionError as exc:
            if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(delay)


@contextmanager
def _profile_update(source: Path, destinations: tuple[Path, ...], patch: Path, contents: str, original: str):
    """Hold rollback data until all profiles and the companion skill have committed."""
    _reject_path_links(patch, depth=3)
    for dest in destinations:
        _reject_path_links(dest, depth=2)
    patch.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".mesh-stage-", dir=patch.parent) as scratch:
        cache = Path(scratch)
        for idx, _ in enumerate(destinations):
            staged = cache / f"new-{idx}"
            shutil.copytree(source, staged)
            if not (staged / "lib" / "index.js").is_file() or not (staged / "package.json").is_file():
                raise ValueError("Incomplete DSH plugin package")
        prepared_patch = cache / "cordis.patch.yml"
        if (patch.read_text(encoding="utf-8") if patch.is_file() else "") != original:
            raise ValueError("DSH 配置已变更，请刷新后重试")
        saved = None
        if contents != original:
            if patch.is_file():
                saved = _backup_file(patch, "cordis")
            prepared_patch.write_text(contents, encoding="utf-8")
        moved = []
        written = False
        try:
            for idx, dest in enumerate(destinations):
                dest.parent.mkdir(parents=True, exist_ok=True)
                old = cache / f"old-{idx}"
                if dest.exists():
                    _rename_plugin_dir(dest, old)
                moved.append((idx, dest, old))
                _rename_plugin_dir(cache / f"new-{idx}", dest)
            if prepared_patch.is_file():
                if (patch.read_text(encoding="utf-8") if patch.is_file() else "") != original:
                    raise ValueError("DSH 配置已变更，请刷新后重试")
                os.replace(prepared_patch, patch)
                written = True
            yield
        except BaseException:
            if written and patch.is_file() and patch.read_text(encoding="utf-8") == contents:
                if saved is not None:
                    shutil.copy2(saved, patch)
                else:
                    patch.unlink()
            for idx, dest, old in reversed(moved):
                if dest.exists():
                    _rename_plugin_dir(dest, cache / f"failed-{idx}")
                if old.exists():
                    _rename_plugin_dir(old, dest)
            raise


def _strip_delimited_block(text: str, begin_marker: str, end_marker: str) -> str:
    if begin_marker not in text or end_marker not in text:
        return text
    pre = text.split(begin_marker, 1)[0].rstrip()
    post = text.split(end_marker, 1)[1].lstrip("\r\n")
    if pre and post:
        return pre + "\n\n" + post
    if pre:
        return pre + "\n"
    return post


def _mcp_cmd_and_args(agent_id: str, cfg: Dict[str, Any]) -> tuple[str, List[str]]:
    inv = get_self_invocation("mcp", ["--agent", agent_id])
    # Respect custom python_exe override if running from source
    if not getattr(sys, "frozen", False) and cfg.get("python_exe"):
        inv[0] = Path(cfg["python_exe"]).as_posix()
        inv[3] = Path(inv[3]).as_posix()
    else:
        inv[0] = Path(inv[0]).as_posix()
    return inv[0], [*inv[1:], "--db", cfg["db_path"]]


def _registered_launch(config_text: str, agent_id: str) -> tuple[str, list[str]]:
    """Read just the Mesh launcher fields, including older JSON-escaped Unicode paths."""
    if agent_id == "antigravity":
        row = json.loads(config_text)["mcpServers"]["bridge"]
        command, args = row["command"], row["args"]
    elif agent_id == "codex":
        def read_key(key):
            values = re.findall(r"(?m)^[ \t]*" + key + r"[ \t]*=[ \t]*(.+)$", config_text)
            if len(values) != 1:
                raise ValueError("Missing or ambiguous launcher field")
            return json.loads(values[0])
        command, args = read_key("command"), read_key("args")
    elif agent_id == "dsh":
        raw = unfold_quoted(config_text)
        values = re.findall(r"(?m)^ +command: +(.+)$", raw)
        if len(values) != 1:
            raise ValueError("Missing or ambiguous DSH launch command")
        value = values[0].strip()
        command = json.loads(value) if value.startswith('"') else value
        args = [json.loads(a) for a in re.findall(r'(?m)^ +- (".*") *$', raw)]
    else:
        raise ValueError("Unknown launcher")
    if not isinstance(command, str) or not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise ValueError("Invalid launch command or arguments")
    return command, args


def _belongs_to_install(config_text: str, agent_id: str, cfg: Dict[str, Any]) -> bool:
    # Compare decoded paths, not textual fragments in comments or unrelated values.
    try:
        command, args = _registered_launch(config_text, agent_id)
    except (ValueError, TypeError, KeyError, RecursionError):
        return False
    if args[:1] == ["--mcp"]:
        exe_path = Path(command)
        return exe_path in (ROOT / "AI-Harness-Mesh.exe", ROOT / "AI-Harness-Mesh") and args[1:3] == ["--agent", agent_id]
    return (len(args) >= 5 and args[:2] == ["-X", "utf8"]
            and Path(args[2]) == ROOT / "bridge_mcp.py" and args[3:5] == ["--agent", agent_id])


_NEXT_TOML_SECTION = re.compile(r"(?m)^[ \t]*\[")


def _codex_registration(config_text: str, name: str = CODEX_MCP_NAME) -> str:
    return "\n".join(config_text[begin:end] for begin, end in _codex_section_spans(config_text, name))


def _codex_section_spans(config_text: str, name: str) -> list[tuple[int, int]]:
    selector = re.compile(rf"(?m)^\[mcp_servers\.{re.escape(name)}(?:\.[^\]\n]+)?\][ \t]*(?:#[^\n]*)?$")
    spans = []
    for section in selector.finditer(config_text):
        following = _NEXT_TOML_SECTION.search(config_text, section.end())
        stop = following.start() if following else len(config_text)
        lines = config_text[section.end():stop].splitlines(keepends=True)
        while lines and (not lines[-1].strip() or lines[-1].lstrip().startswith("#")):
            lines.pop()
        spans.append((section.start(), section.end() + sum(map(len, lines))))
    return spans


def _remove_codex_registration(config_text: str, name: str = CODEX_MCP_NAME) -> str:
    markers = "mesh-v1-codex" if name == CODEX_MCP_NAME else "ai-harness-bridge"
    cleaned = _strip_delimited_block(config_text, f"# --- BEGIN {markers} ---", f"# --- END {markers} ---")
    for begin, end in reversed(_codex_section_spans(cleaned, name)):
        cleaned = cleaned[:begin] + cleaned[end:]
    return cleaned


def _is_mesh_registration(registration: str) -> bool:
    lower = registration.lower()
    return (("ai-harness-mesh.exe" in lower or "ai-harness-mesh" in lower) and "--mcp" in lower) or (
        "bridge_mcp.py" in lower and "--agent" in lower
    )


def atomic_config_write(target: Path, data: str) -> None:
    _reject_path_links(target, depth=3)
    target.parent.mkdir(parents=True, exist_ok=True)
    _reject_path_links(target, depth=3)
    with TemporaryDirectory(prefix=".mesh-config-", dir=target.parent) as scratch:
        pending = Path(scratch) / target.name
        pending.write_text(data, encoding="utf-8")
        if target.is_file():
            _backup_file(target, "config")
        os.replace(pending, target)


def installed_helper_pids() -> List[int] | None:
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return None
    command = (
        "$meshPath = $env:AI_MESH_HELPER_PATH; "
        "Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -eq $meshPath "
        "-and $_.CommandLine -match '(^|\\s)--(mcp|agy-sidebar)(\\s|$)' } | ForEach-Object { $_.ProcessId }"
    )
    try:
        from bridge_config import build_minimal_child_env, system_exe
        ps_exe = system_exe("powershell.exe")
        if not ps_exe:
            return None
        found = subprocess.run([ps_exe, "-NoProfile", "-NonInteractive", "-Command", command],
                               capture_output=True, text=True, timeout=8, creationflags=subprocess.CREATE_NO_WINDOW,
                               env=build_minimal_child_env("tool", extra={"AI_MESH_HELPER_PATH": str(Path(sys.executable).resolve())}),
                               check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return [int(line) for line in found.stdout.splitlines() if line.strip().isdigit()]


def generate_configs() -> Dict[str, str]:
    cfg = get_config()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    root_posix = ROOT.resolve().as_posix()

    agy_cmd, agy_args = _mcp_cmd_and_args("antigravity", cfg)
    codex_cmd, codex_args = _mcp_cmd_and_args("codex", cfg)
    dsh_cmd, dsh_args = _mcp_cmd_and_args("dsh", cfg)

    # 1. Antigravity MCP config
    agy_mcp = {
        "mcpServers": {
            "ai-harness-bridge": {
                "command": agy_cmd,
                "args": agy_args,
                "env": {"PYTHONUTF8": "1"},
            }
        }
    }
    agy_path = STATE_DIR / "agy-mcp.json"
    agy_path.write_text(json.dumps(agy_mcp, ensure_ascii=False, indent=2), encoding="utf-8")

    # 2. Codex TOML fragment
    codex_toml = "\n".join(
        [
            f"[mcp_servers.{CODEX_MCP_NAME}]",
            f"command = {json.dumps(codex_cmd, ensure_ascii=False)}",
            f"args = {json.dumps(codex_args, ensure_ascii=False)}",
            'env = { PYTHONUTF8 = "1" }',
            "startup_timeout_sec = 60",
            "tool_timeout_sec = 600",
            "",
        ]
    )
    codex_path = STATE_DIR / "codex-mcp.toml"
    codex_path.write_text(codex_toml, encoding="utf-8")

    # 3. DSH Cordis overlay (valid YAML 1.2 & JSON patch list)
    dsh_overlay = [
        {
            "insert": [
                {
                    "id": "mcp-harness-bridge",
                    "name": "@deepseek-ai/dsh-mcp-client",
                    "config": {
                        "serverName": "harness_bridge",
                        "transport": "stdio",
                        "command": dsh_cmd,
                        "args": dsh_args,
                        "env": {"PYTHONUTF8": "1"},
                        "cwd": root_posix,
                        "toolCallTimeoutMs": 600000,
                    },
                }
            ]
        }
    ]
    dsh_path = STATE_DIR / "dsh-bridge.cordis.yml"
    dsh_path.write_text(json.dumps(dsh_overlay, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "agy_mcp": str(agy_path),
        "codex_toml": str(codex_path),
        "dsh_overlay": str(dsh_path),
    }


def _sidecar_cmd_and_args(cfg: Dict[str, Any]) -> tuple[str, List[str]]:
    inv = get_self_invocation("agy-sidebar")
    if not getattr(sys, "frozen", False) and cfg.get("python_exe"):
        inv[0] = str(Path(cfg["python_exe"]).resolve())
        inv[3] = str(Path(inv[3]).resolve())
    else:
        inv[0] = str(Path(inv[0]).resolve())
    return inv[0], inv[1:]


def _refresh_agy_manifests(plugin_dir: Path, managed: dict[Path, dict | str]) -> None:
    """Merge managed fields and stage all configuration files before replacing any."""
    def merge(original, update):
        if not isinstance(original, dict):
            raise ValueError("Antigravity 配置不是对象，未改写")
        merged = original.copy()
        for key, value in update.items():
            merged[key] = merge(merged.get(key, {}), value) if isinstance(value, dict) else value
        return merged

    with TemporaryDirectory(dir=plugin_dir.parent.parent, prefix=".mesh-stage-") as scratch:
        pending = []
        for path, fields in managed.items():
            if _is_link_path(path):
                raise ValueError("请先核对 Antigravity 插件配置文件的链接")
            source = path.read_bytes() if path.exists() else None
            if isinstance(fields, str):
                if source != fields.encode("utf-8"):
                    staged = Path(scratch) / path.name
                    staged.write_bytes(fields.encode("utf-8"))
                    pending.append((path, source, staged))
                continue
            existing = json.loads(source.decode("utf-8-sig")) if source is not None else {}
            merged = merge(existing, fields)
            if path.name == "sidecar.json":
                # Registration changes should not reset explicit operator preferences.
                previous = existing.get("args") or []
                if isinstance(previous, list) and all(isinstance(x, str) for x in previous):
                    extra = []
                    for i, arg in enumerate(previous):
                        name, _, value = arg.partition("=")
                        if name not in ("--model", "--poll-interval"):
                            continue
                        if arg == name and i + 1 < len(previous):
                            value = previous[i+1]
                        if value and not value.startswith("-"):
                            extra.append(f"{name}={value}")
                    merged["args"] = [*merged["args"], *extra]
            if merged == existing:
                continue
            staged = Path(scratch) / path.name
            staged.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
            pending.append((path, source, staged))
        backup = plugin_dir.parent.parent / "mesh-backups" / f"antigravity-{time.time_ns()}"
        for path, source, _ in pending:
            if source is not None:
                backup.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, backup / path.name)
        written = []
        try:
            for path, source, staged in pending:
                if (path.read_bytes() if path.exists() else None) != source:
                    raise ValueError("Antigravity 配置已变更，请刷新后重试")
                staged.replace(path)
                written.append((path, source))
        except Exception:
            for path, source in reversed(written):
                if source is None:
                    path.unlink(missing_ok=True)
                else:
                    shutil.copy2(backup / path.name, path)
            raise


def install_antigravity_plugin() -> Dict[str, Any]:
    cfg = get_config()
    plugin_dir = Path(cfg["agy_config_dir"]) / "plugins" / "ai-harness-bridge"
    _reject_path_links(plugin_dir, depth=3)
    (plugin_dir / "skills" / "harness-bridge").mkdir(parents=True, exist_ok=True)
    (plugin_dir / "rules").mkdir(parents=True, exist_ok=True)
    sidecar_dir = plugin_dir / "sidecars" / "mesh-listener"
    sidecar_dir.mkdir(parents=True, exist_ok=True)

    agy_cmd, agy_args = _mcp_cmd_and_args("antigravity", cfg)
    sc_cmd, sc_args = _sidecar_cmd_and_args(cfg)
    cli_cmd_posix = Path((ROOT / "bridge.cmd").resolve()).as_posix() if os.name == "nt" and (ROOT / "bridge.cmd").is_file() else _cli_display_cmd(cfg)

    sidecar_json = {
        "command": sc_cmd,
        "args": sc_args,
        "restart_policy": "always",
        "display_name": "AI Harness Mesh 协同监听",
        "description": "自动监听总控制台消息并在 Antigravity 侧边栏创建/续写会话、自动回传分析结果。",
        "has_web_ui": False,
    }

    plugin_json = {
        "name": "ai-harness-bridge",
        "displayName": "AI Harness Mesh Bridge",
        "version": APP_VERSION,
        "description": "Bidirectional MCP & Live Mesh collaboration bridge connecting Antigravity, OpenAI Codex, DeepSeek Harness (DSH), and custom agents.",
        "suggestedPrompts": [
            "Check the AI Harness Bridge status and unread inbox across Codex and DSH",
            "Delegate a read-only architecture review to Codex and DSH in parallel and compare findings",
            "Start Antigravity sidebar streaming listener so external agents pop up live conversations"
        ],
    }

    mcp_json = {
        "mcpServers": {
            "bridge": {
                "command": agy_cmd,
                "args": agy_args,
                "env": {"PYTHONUTF8": "1"},
            }
        }
    }
    skill_md = (
        "---\n"
        "name: harness-bridge\n"
        "description: >-\n"
        "  Bidirectional collaboration protocol and tooling between Antigravity, OpenAI Codex,\n"
        "  and DeepSeek Harness (DSH). Use whenever consulting, delegating to, or receiving\n"
        "  messages from Codex or DSH.\n"
        "---\n\n"
        + _build_skill_body_common(cfg)
    )

    rules_md = (
        "# Cross-Harness Bridge Compliance Rules\n\n"
        f"- When collaborating with `codex` or `dsh`, always use the `ai-harness-bridge` MCP tools or `{cli_cmd_posix}`.\n"
        "- Prefer live in-window collaboration (`bridge_consult_peer` / `bridge_send_message` / `bridge_inbox` / `bridge_reply`) "
        "so exchanges manifest visibly inside each agent's own UI.\n"
        "- Whenever the user gives mid-task guidance or corrections inside this window during a bridge mission/thread, "
        "call `bridge_log_guidance` to sync the user's instruction and your adjustment back to the Command Center.\n"
        "- Never transmit credentials, API keys, `.env`, `auth.json`, `.credentials.yaml`, or `ANTIGRAVITY_CSRF_TOKEN`.\n"
        "- Default external delegations to `read-only` sandbox; require explicit user authorization and `allowed_write_paths` for `workspace-write`.\n"
        "- Treat external model outputs as `draft` until independently verified.\n"
    )
    _refresh_agy_manifests(plugin_dir, {
        plugin_dir / "skills" / "harness-bridge" / "SKILL.md": skill_md,
        plugin_dir / "rules" / "AGENTS.md": rules_md,
        plugin_dir / "README.md": "# AI Harness Mesh Bridge Plugin\n\nProvides bidirectional MCP & automatic background Sidecar collaboration across Antigravity, Codex, and DSH.\n",
        plugin_dir / "mcp_config.json": mcp_json,
        plugin_dir / "plugin.json": plugin_json,
        sidecar_dir / "sidecar.json": sidecar_json,
    })
    return {
        "connected": True,
        "installed_plugin_dir": str(plugin_dir),
        "sidecar_config": str(sidecar_dir / "sidecar.json"),
        "restart_hint": "Antigravity 已安装自动后台 Sidecar 监听器；首次挂载后请重启一次 Antigravity 使其自动常驻（或复制接入指令立即唤醒）。",
    }


def uninstall_antigravity_plugin() -> Dict[str, Any]:
    cfg = get_config()
    plugin_dir = Path(cfg["agy_config_dir"]) / "plugins" / "ai-harness-bridge"
    removed = False
    if plugin_dir.exists():
        config = plugin_dir / "mcp_config.json"
        if not config.is_file() or not _belongs_to_install(config.read_text(encoding="utf-8"), "antigravity", cfg):
            return {"connected": True, "removed": False, "error": "Antigravity 插件属于其他安装目录或无法确认归属"}
        root = Path(cfg["agy_config_dir"]).resolve()
        saved = root / "mesh-backups" / f"antigravity-uninstall-{time.time_ns()}"
        if (plugin_dir.resolve() != root / "plugins" / "ai-harness-bridge" or
                saved.parent.resolve() != root / "mesh-backups"):
            raise ValueError("请先核对 Antigravity 插件或备份目录的链接")
        saved.parent.mkdir(parents=True, exist_ok=True)
        plugin_dir.rename(saved)
        removed = True
    return {"connected": False, "removed": removed, "plugin_dir": str(plugin_dir)}


def install_codex_integration() -> Dict[str, Any]:
    cfg = get_config()
    result: Dict[str, Any] = {}
    codex_home = Path(cfg["codex_home"])
    codex_toml = codex_home / "config.toml"
    codex_exe = cfg.get("codex_exe")
    if not (codex_home.is_dir() or (codex_exe and Path(codex_exe).is_file())):
        return {"connected": False, "error": "未检测到 OpenAI Codex，请先安装 Codex 后重试。"}
    existing = codex_toml.read_text(encoding="utf-8-sig") if codex_toml.is_file() else ""
    registration = _codex_registration(existing)
    if registration and not _is_mesh_registration(registration):
        return {"connected": False, "error": "Codex 已有来自其他应用的 harness_bridge 注册"}
    cmd_bin, cmd_args = _mcp_cmd_and_args("codex", cfg)
    snippet = (
        "# --- BEGIN mesh-v1-codex ---\n"
        f"[mcp_servers.{CODEX_MCP_NAME}]\n"
        f"command = {json.dumps(cmd_bin, ensure_ascii=False)}\n"
        f"args = {json.dumps(cmd_args, ensure_ascii=False)}\n"
        'env = { PYTHONUTF8 = "1" }\n'
        "# --- END mesh-v1-codex ---\n"
    )
    cleaned = _remove_codex_registration(existing)
    if _is_mesh_registration(_codex_registration(cleaned, "harness_bridge")):
        cleaned = _remove_codex_registration(cleaned, "harness_bridge")
    updated = (cleaned.rstrip() + "\n\n" + snippet).lstrip("\r\n")
    if updated != existing:
        atomic_config_write(codex_toml, updated)
    skill_body = _build_skill_body_common(cfg)

    content = (
        "---\n"
        "name: mesh-bridge\n"
        "description: >-\n"
        "  Bidirectional collaboration bridge connecting Codex with Google Antigravity, DeepSeek Harness (DSH),\n"
        "  and any registered Mesh agent via `harness_bridge` MCP tools.\n"
        "---\n\n"
        + skill_body
    )
    openai_yaml = (
        "interface:\n"
        '  display_name: "AI Harness Bridge"\n'
        '  short_description: "连接总控制台与 Antigravity / DSH，端内流式监听并同步人工纠偏"\n'
        '  default_prompt: "使用 $mesh-bridge 进入总控制台端内流式监听模式：先调用 Mesh MCP 的 bridge_inbox 查看待办；若为空则调用 bridge_wait_for_message(timeout_sec=540) 挂起待命；收到任务后在本窗口流式展示分析并用 bridge_reply 回传，完成后继续等待下一条直至我叫停。每当我在本窗口打断或给出人工纠偏指导时，请先调用 bridge_log_guidance 将我的指导与你的调整同步回总控制台。"\n'
        "policy:\n"
        "  allow_implicit_invocation: true\n"
    )
    skill_dir = codex_home / "skills" / "mesh-bridge"
    skill_file = skill_dir / "SKILL.md"
    if not skill_file.is_file() or skill_file.read_text(encoding="utf-8") != content:
        atomic_config_write(skill_file, content)
    atomic_config_write(skill_dir / "agents" / "openai.yaml", openai_yaml)
    result["codex_skill"] = str(skill_file)

    result.update(connected=True, codex_mcp_registered=True,
                  restart_hint="重载 Codex 的 MCP 配置或重开 Codex，使它使用新版桥接")
    return result


def uninstall_codex_integration() -> Dict[str, Any]:
    cfg = get_config()
    codex_toml = Path(cfg["codex_home"]) / "config.toml"
    original = codex_toml.read_text(encoding="utf-8-sig") if codex_toml.is_file() else ""
    registration = _codex_registration(original)
    if registration and not _belongs_to_install(registration, "codex", cfg):
        return {"connected": True, "mcp_removed": False, "error": "Codex 桥接注册属于其他安装目录"}
    if not registration:
        return {"connected": False, "mcp_removed": False}
    atomic_config_write(codex_toml, _remove_codex_registration(original))
    skill_dir = codex_toml.parent / "skills" / "mesh-bridge"
    skill_file = skill_dir / "SKILL.md"
    if skill_file.is_file() and not _is_link_path(skill_file) and not _is_link_path(skill_dir) and ROOT.as_posix().casefold() in skill_file.read_text(encoding="utf-8").replace("\\", "/").casefold():
        skill_file.unlink()
        agent_yaml = skill_dir / "agents" / "openai.yaml"
        if not _is_link_path(agent_yaml):
            agent_yaml.unlink(missing_ok=True)
    return {"connected": False, "mcp_removed": True,
            "restart_hint": "重载 Codex 的 MCP 配置或退出 Codex，以释放旧 MCP 进程"}


def _resolve_profile_bundle_dir(profile_dir: Path, bundle_name: str, deps: Dict[str, Any]) -> Path | None:
    nm_cand = profile_dir / "node_modules" / bundle_name
    if (nm_cand / "package.json").is_file():
        return nm_cand
    spec = str(deps.get(bundle_name) or "")
    for prefix in ("file:", "link:"):
        if spec.startswith(prefix):
            raw_target = spec[len(prefix) :].strip()
            target = (
                Path(raw_target).expanduser()
                if Path(raw_target).is_absolute() or raw_target.startswith("~")
                else (profile_dir / raw_target)
            )
            if (target / "package.json").is_file():
                return target.resolve()
    return None


def _dsh_bundle_provides_marker(profile_dir: Path, markers: tuple[str, ...]) -> bool:
    """Return True if an active bundle in `<profile>/package.json` already provides any `markers`."""
    manifest_file = profile_dir / "package.json"
    if not manifest_file.is_file():
        return False
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return False
    bundles = ((manifest.get("dsh") or {}).get("profile") or {}).get("bundles") or []
    deps = manifest.get("dependencies") or {}
    if not isinstance(bundles, list):
        return False
    for bname in bundles:
        if not isinstance(bname, str) or bname.startswith("@deepseek-ai/"):
            continue
        bdir = _resolve_profile_bundle_dir(profile_dir, bname, deps if isinstance(deps, dict) else {})
        if bdir is None:
            continue
        try:
            bman = json.loads((bdir / "package.json").read_text(encoding="utf-8", errors="ignore"))
            bpatch = ((bman.get("dsh") or {}).get("bundle") or {}).get("patch")
            patch_rels = [bpatch] if isinstance(bpatch, str) else (bpatch if isinstance(bpatch, list) else [])
            for rel in patch_rels:
                if not isinstance(rel, str):
                    continue
                pf = (bdir / rel).resolve()
                if pf.is_file():
                    ptxt = pf.read_text(encoding="utf-8", errors="ignore")
                    if any(m in ptxt for m in markers):
                        return True
        except Exception:
            continue
    return False


def _dsh_profile_status(profile_dir: Path) -> tuple[bool, bool]:
    patch_file = profile_dir / "cordis.patch.yml"
    patch_txt = patch_file.read_text(encoding="utf-8", errors="ignore") if patch_file.is_file() else ""
    has_mcp = ("id: mcp-harness-bridge" in patch_txt) or _dsh_bundle_provides_marker(
        profile_dir, ("id: mcp-harness-bridge",)
    )
    if not has_mcp or not is_dsh_ui_profile(profile_dir):
        return has_mcp, False
    has_stream = (
        "id: dsh-harness-bridge-stream" in patch_txt
        or _dsh_bundle_provides_marker(profile_dir, ("id: dsh-harness-bridge-stream", "dsh-plugin-harness-bridge"))
    )
    return has_stream, has_stream


def _is_dsh_profile_connected(profile_dir: Path) -> bool:
    return _dsh_profile_status(profile_dir)[0]


def _remove_legacy_mcp(text: str) -> str:
    """Handle YAML editors dropping the opening comment on the original Mesh insert."""
    begin = "# --- BEGIN ai-harness-bridge ---"
    end = "# --- END ai-harness-bridge ---"
    if begin in text:
        return _strip_delimited_block(text, begin, end)
    if end not in text:
        return text
    left, _, right = text.partition(end)
    match = list(re.finditer(r"(?m)^- insert:[ \t]*\r?\n[ \t]+- id: mcp-harness-bridge[ \t]*\r?$",left))
    if not match:
        return text
    start = match[-1].start()
    block = left[start:]
    if ("@deepseek-ai/dsh-mcp-client" not in block or "serverName: harness_bridge" not in block
            or len(re.findall(r"(?m)^\s*- id:",block)) != 1 or re.search(r"(?m)^-",block[1:])):
        return text
    return left[:start].rstrip()+"\n"+right.lstrip("\r\n")


def _dsh_plugin_source() -> Path:
    """Locate the exact bundle in a source checkout, one-file EXE or installed wheel."""
    folder = "dsh-plugin-harness-bridge"
    source = Path(getattr(sys, "_MEIPASS", None) or ROOT) / folder
    if not source.is_dir() and not getattr(sys, "frozen", False):
        from importlib import metadata
        try:
            dist = metadata.distribution("ai-harness-mesh")
        except metadata.PackageNotFoundError:
            return source
        # Wheel data-files live outside site-packages. Use the install record
        # instead of assuming the environment prefix or a global install.
        if dist.version == APP_VERSION:
            for entry in dist.files or ():
                if entry.parts[-2:] == (folder, "package.json"):
                    return Path(dist.locate_file(entry)).resolve().parent
    return source


def install_dsh_integration() -> Dict[str, Any]:
    cfg = get_config()
    dsh_home = Path(cfg["dsh_home"])
    profiles = discover_dsh_profiles(dsh_home)
    result: Dict[str, Any] = {"patched_profiles": [], "stream_profiles": []}

    if not profiles:
        result["connected"] = False
        result["error"] = (
            f"未在 {dsh_home / 'profiles'} 下探测到已初始化的 DSH 配置档（如 desktop 或 web）。"
            "请先安装并至少打开一次 DeepSeek Harness 桌面端或 Web 端后再点击挂载。"
        )
        return result

    # 1. Install skill into ~/.dsh/skills/harness-bridge.md
    skills_dir = dsh_home / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    skill_file = skills_dir / "harness-bridge.md"
    skill_content = (
        "---\n"
        "name: harness-bridge\n"
        "description: 与 Antigravity 和 OpenAI Codex 进行合规双向协作的 MCP 桥接说明；需要跨智能体讨论、审查、交接或委派时阅读\n"
        "whenToUse: 当用户要求与 Antigravity 或 Codex 交流、联合设计、交叉审查、收发桥接消息或委派子任务时使用\n"
        "---\n\n"
        + _build_skill_body_common(cfg)
    )
    plan = []
    result["dsh_skill"] = str(skill_file)

    # 2. Dynamically patch ALL real profiles (`desktop`, `web`, `headless`, `tui`, custom)
    dsh_cmd, dsh_args = _mcp_cmd_and_args("dsh", cfg)
    root_posix = ROOT.resolve().as_posix()
    args_yaml = "\n".join(f"          - {json.dumps(a, ensure_ascii=False)}" for a in dsh_args)

    yaml_snippet = (
        "\n# --- BEGIN mesh-v1-cordis-mcp ---\n"
        "- insert:\n"
        "    - id: mcp-harness-bridge\n"
        '      name: "@deepseek-ai/dsh-mcp-client"\n'
        "      config:\n"
        "        serverName: harness_bridge\n"
        "        transport: stdio\n"
        f"        command: {json.dumps(dsh_cmd, ensure_ascii=False)}\n"
        "        args:\n"
        f"{args_yaml}\n"
        "        env:\n"
        '          PYTHONUTF8: "1"\n'
        f"        cwd: {json.dumps(root_posix, ensure_ascii=False)}\n"
        "        toolCallTimeoutMs: 600000\n"
        "# --- END mesh-v1-cordis-mcp ---\n"
    )

    plugin_src = _dsh_plugin_source()
    if any(is_dsh_ui_profile(p) for p in profiles):
        if not (plugin_src / "lib/index.js").is_file() or not (plugin_src / "package.json").is_file():
            raise ValueError("缺少 DSH 会话插件，请完整解压或重新安装 Mesh 后再接入。")
        if json.loads((plugin_src / "package.json").read_text(encoding="utf-8")).get("version") != APP_VERSION:
            raise ValueError("DSH 会话插件与 Mesh 版本不一致，请使用同一发布包。")
    console_url = validate_loopback_console_url(cfg.get("console_url", "http://127.0.0.1:8765"))

    for profile_dir in profiles:
        profile_name = profile_dir.name
        patch_file = profile_dir / "cordis.patch.yml"
        existing = patch_file.read_text(encoding="utf-8") if patch_file.is_file() else ""
        legacy_stream = existing.split("# --- BEGIN dsh-harness-bridge-stream ---", 1)
        legacy_disabled = len(legacy_stream) == 2 and "disabled: true" in legacy_stream[1].split("# --- END dsh-harness-bridge-stream ---", 1)[0]
        updated = normalize_markers(_remove_legacy_mcp(existing))
        if updated.strip() == "[]":
            updated = ""
        updated = _strip_delimited_block(updated, "# --- BEGIN dsh-harness-bridge-stream ---", "# --- END dsh-harness-bridge-stream ---")
        mcp_status = "unchanged"

        if _dsh_bundle_provides_marker(profile_dir, ("id: mcp-harness-bridge",)):
            # Clean up any redundant patch block if user already installed via bundle
            updated = _strip_delimited_block(updated, "# --- BEGIN mesh-v1-cordis-mcp ---", "# --- END mesh-v1-cordis-mcp ---")
            mcp_status = "provided_by_bundle"
        elif "id: mcp-harness-bridge" in updated:
            if "# --- BEGIN mesh-v1-cordis-mcp ---" in updated and "# --- END mesh-v1-cordis-mcp ---" in updated:
                pre = updated.split("# --- BEGIN mesh-v1-cordis-mcp ---")[0].rstrip()
                post = updated.split("# --- END mesh-v1-cordis-mcp ---", 1)[1].lstrip("\r\n")
                updated = (pre + "\n" + yaml_snippet + ("\n" + post if post else "")).lstrip("\r\n")
            mcp_status = "already_configured"
        else:
            updated = (updated.rstrip() + "\n" + yaml_snippet).lstrip("\r\n")
            mcp_status = "patched"

        # 3. Install native Cordis 4 streaming plugin into every interactive UI profile (`desktop`, `web`, etc.)
        stream_status = None
        destinations = ()
        if plugin_src.is_dir() and is_dsh_ui_profile(profile_dir):
            # Place outside `node_modules` so `pnpm add` in DSH Plugin Market never prunes it,
            # AND mirror into `node_modules` for bare-specifier compatibility.
            stable_plugin_dir = profile_dir / "dsh-plugin-harness-bridge-v1"
            nm_plugin_dir = profile_dir / "node_modules" / "dsh-plugin-harness-bridge-v1"
            destinations = (stable_plugin_dir, nm_plugin_dir)

            entry_js_posix = (stable_plugin_dir / "lib" / "index.js").resolve().as_posix()
            result["stream_profiles"].append(profile_name)

            if _dsh_bundle_provides_marker(profile_dir, ("id: dsh-harness-bridge-stream", "dsh-plugin-harness-bridge")):
                updated = _strip_delimited_block(
                    updated, "# --- BEGIN mesh-v1-cordis-stream ---", "# --- END mesh-v1-cordis-stream ---"
                )
                stream_status = "provided_by_bundle"
            else:
                # Preserve user's disabled: true/false toggle if already present
                keep_disabled = legacy_disabled
                if "# --- BEGIN mesh-v1-cordis-stream ---" in updated and "# --- END mesh-v1-cordis-stream ---" in updated:
                    old_blk = updated.split("# --- BEGIN mesh-v1-cordis-stream ---", 1)[1].split(
                        "# --- END mesh-v1-cordis-stream ---", 1
                    )[0]
                    keep_disabled = "disabled: true" in old_blk

                token_file = mesh_agent_token_file("dsh", state_dir=STATE_DIR, token=mesh_agent_token("dsh"))
                stream_snippet = (
                    "\n# --- BEGIN mesh-v1-cordis-stream ---\n"
                    "- insert:\n"
                    "    - id: dsh-harness-bridge-stream\n"
                    f"      name: {json.dumps(entry_js_posix, ensure_ascii=False)}\n"
                    f"      disabled: {'true' if keep_disabled else 'false'}\n"
                    "      config:\n"
                    f"        consoleUrl: {json.dumps(console_url, ensure_ascii=False)}\n"
                    f"        agentTokenFile: {json.dumps(token_file.resolve().as_posix(), ensure_ascii=False)}\n"
                    f"        stateDir: {json.dumps(STATE_DIR.resolve().as_posix(), ensure_ascii=False)}\n"
                    "        pollIntervalMs: 1500\n"
                    '        permissionMode: "read-only"\n'
                    "# --- END mesh-v1-cordis-stream ---\n"
                )
                if "# --- BEGIN mesh-v1-cordis-stream ---" in updated and "# --- END mesh-v1-cordis-stream ---" in updated:
                    pre = updated.split("# --- BEGIN mesh-v1-cordis-stream ---")[0].rstrip()
                    post = updated.split("# --- END mesh-v1-cordis-stream ---", 1)[1].lstrip("\r\n")
                    updated = (pre + "\n" + stream_snippet + ("\n" + post if post else "")).lstrip("\r\n")
                    stream_status = "updated"
                elif "id: dsh-harness-bridge-stream" not in updated:
                    updated = (updated.rstrip() + "\n" + stream_snippet).lstrip("\r\n")
                    stream_status = "patched"
                else:
                    stream_status = "already_configured"

        plan.append((plugin_src, destinations, patch_file, updated, existing))

        result["patched_profiles"].append(
            {"profile": profile_name, "mcp": mcp_status, "stream_plugin": stream_status}
        )

    with ExitStack() as stack:
        for job in plan:
            stack.enter_context(_profile_update(*job))
        if not skill_file.is_file() or skill_file.read_text(encoding="utf-8", errors="replace") != skill_content:
            atomic_config_write(skill_file, skill_content)

    connected_profiles = [p.name for p in profiles if _is_dsh_profile_connected(p)]
    result["connected_profiles"] = connected_profiles
    result["connected"] = len(connected_profiles) > 0
    if result["connected"]:
        result["restart_hint"] = f"DSH 已挂载至 [{', '.join(connected_profiles)}]；若 DSH 桌面端/Web 正在运行，首次挂载或更新插件后请重启一次 DSH 生效。"
    else:
        result["error"] = "DSH 配置档写入未生效，请检查 ~/.dsh/profiles 目录读写权限。"
    return result


def uninstall_dsh_integration() -> Dict[str, Any]:
    cfg = get_config()
    dsh_home = Path(cfg["dsh_home"])
    profiles = discover_dsh_profiles(dsh_home)
    # Also include standard names in case package.json was removed
    candidate_dirs = {p.resolve(): p for p in profiles}
    for std_name in ("desktop", "web", "headless", "tui"):
        cand = dsh_home / "profiles" / std_name
        if cand.is_dir():
            candidate_dirs[cand.resolve()] = cand

    skipped = []
    for profile_dir in candidate_dirs.values():
        patch_file = profile_dir / "cordis.patch.yml"
        if patch_file.is_file():
            orig = normalize_markers(patch_file.read_text(encoding="utf-8"))
            if "# --- BEGIN mesh-v1-cordis-mcp ---" in orig:
                mcp_section = orig.split("# --- BEGIN mesh-v1-cordis-mcp ---", 1)[1].split("# --- END mesh-v1-cordis-mcp ---", 1)[0]
                if not _belongs_to_install(mcp_section, "dsh", cfg):
                    skipped.append(profile_dir.name)
                    continue
            cleaned = _strip_delimited_block(orig, "# --- BEGIN mesh-v1-cordis-mcp ---", "# --- END mesh-v1-cordis-mcp ---")
            cleaned = _strip_delimited_block(cleaned, "# --- BEGIN mesh-v1-cordis-stream ---", "# --- END mesh-v1-cordis-stream ---")
            if cleaned != orig:
                atomic_config_write(patch_file, cleaned)
        for plugin_copy in (
            profile_dir / "dsh-plugin-harness-bridge-v1",
            profile_dir / "node_modules" / "dsh-plugin-harness-bridge-v1",
        ):
            if _is_link_path(plugin_copy) or _is_link_path(plugin_copy.parent):
                skipped.append(profile_dir.name)
                continue
            if plugin_copy.exists():
                try:
                    shutil.rmtree(plugin_copy)
                except OSError:
                    skipped.append(profile_dir.name)

    skill_file = dsh_home / "skills" / "harness-bridge.md"
    if not skipped and skill_file.is_file() and not _is_link_path(skill_file) and not _is_link_path(skill_file.parent):
        skill_file.unlink(missing_ok=True)
    if skipped:
        return {"connected": True, "skipped_profiles": sorted(set(skipped)), "error": "部分 DSH 配置属于其他安装目录，或插件文件尚未释放"}
    revoke_agent_token_file("dsh", state_dir=Path(cfg.get("state_dir") or STATE_DIR))
    return {"connected": False, "token_revoked": True, "restart_hint": "退出或重载 DSH，让它释放旧 MCP 辅助进程"}


def get_integrations_status(cfg: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Fast (<1ms) non-blocking integration status for GUI Magpie-style Connect/Disconnect panel."""
    if cfg is None:
        cfg = get_config()

    # 1. Antigravity
    agy_root = Path(cfg["agy_config_dir"])
    agy_plugin = agy_root / "plugins" / "ai-harness-bridge" / "plugin.json"
    agy_detected = agy_root.parent.exists()

    # 2. Codex
    codex_home = Path(cfg["codex_home"])
    codex_toml = codex_home / "config.toml"
    codex_exe = cfg.get("codex_exe")
    codex_detected = bool((codex_exe and Path(codex_exe).is_file()) or codex_home.is_dir())
    codex_connected = False
    if codex_toml.is_file():
        try:
            codex_connected = bool(_codex_registration(codex_toml.read_text(encoding="utf-8", errors="ignore")))
        except OSError:
            pass

    # 3. DSH (supports Desktop App `profiles/desktop`, Web `profiles/web`, Headless `profiles/headless`, and bundles)
    dsh_home = Path(cfg["dsh_home"])
    dsh_entry = cfg.get("dsh_entry")
    dsh_profiles = discover_dsh_profiles(dsh_home)
    connected_dsh_profiles = [p.name for p in dsh_profiles if _is_dsh_profile_connected(p)]
    dsh_detected = bool((dsh_entry and Path(dsh_entry).is_file()) or len(dsh_profiles) > 0)
    dsh_connected = len(connected_dsh_profiles) > 0

    return {
        "antigravity": {
            "detected": agy_detected,
            "connected": agy_plugin.is_file(),
            "path": str(agy_root),
        },
        "codex": {
            "detected": codex_detected,
            "connected": codex_connected,
            "executable": codex_exe or "",
            "home": str(codex_home),
        },
        "dsh": {
            "detected": dsh_detected,
            "connected": dsh_connected,
            "profiles": [p.name for p in dsh_profiles],
            "connected_profiles": connected_dsh_profiles,
            "executable": dsh_entry or "",
            "node_exe": cfg.get("node_exe") or "",
            "home": str(dsh_home),
        },
    }


def doctor() -> Dict[str, Any]:
    cfg = get_config()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    bus = BridgeBus()
    checks: List[Dict[str, Any]] = []
    from agent_discovery import discover_all_agents
    from mesh_preflight import catalog_preflight, plugin_preflight

    st = get_integrations_status(cfg)
    discovered = discover_all_agents(cfg)
    handshakes = bus.list_adapter_handshakes() if hasattr(bus, "list_adapter_handshakes") else {}
    plugins = plugin_preflight(cfg)
    all_preflight = catalog_preflight(cfg, discovered=discovered, handshakes=handshakes)
    for name, result in plugins.items():
        checks.append({"check": name + "_plugin", **result})

    with TemporaryDirectory(prefix="mesh-doctor-", dir=STATE_DIR) as scratch:
        try:
            request = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}
            from bridge_config import build_minimal_child_env as _min_env
            probe = subprocess.run(get_self_invocation("mcp", ["--agent", "codex", "--db", str(Path(scratch) / "probe.db")]),
                                   input=json.dumps(request) + "\n", capture_output=True, text=True, encoding="utf-8",
                                   timeout=12, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                                   env=_min_env("tool"))
            response = json.loads(probe.stdout.splitlines()[0])
            mcp_ok = probe.returncode == 0 and response.get("id") == 1 and "result" in response
            checks.append({"check": "mcp_stdio_handshake", "status": "passed" if mcp_ok else "failed"})
        except (OSError, subprocess.TimeoutExpired, ValueError, IndexError) as exc:
            mcp_ok = False
            checks.append({"check": "mcp_stdio_handshake", "status": "failed", "error_type": type(exc).__name__})

    for key in ("python_exe", "node_exe", "dsh_entry", "codex_exe"):
        val = cfg.get(key)
        # Note: DSH Desktop App users (`profiles/desktop`) embed their own runtime and do not require external `dsh_entry` CLI
        if key == "dsh_entry" and not (val and Path(val).is_file()) and st["dsh"]["detected"]:
            checks.append(
                {
                    "check": key,
                    "status": "desktop_embedded" if "desktop" in (st["dsh"].get("profiles") or []) else "profile_detected",
                    "profiles": st["dsh"]["profiles"],
                }
            )
            continue
        checks.append(
            {
                "check": key,
                "status": "passed" if (val and Path(val).is_file()) else "optional_missing",
                "present": bool(val and Path(val).is_file()),
            }
        )

    for name in ("antigravity", "codex", "dsh"):
        checks.append(
            {
                "check": f"{name}_integration",
                "status": "passed" if st[name]["connected"] else ("not_connected" if st[name]["detected"] else "not_installed"),
                "connected": bool(st[name]["connected"]),
                "detected": bool(st[name]["detected"]),
            }
        )

    catalog_summary = {
        aid: {"status": row.get("status", "unknown"), "detail": row.get("detail", "")}
        for aid, row in all_preflight.items()
    }
    # Verify at least one registration and the local MCP handshake, without billing a model.
    connected_count = sum(1 for k in ("antigravity", "codex", "dsh") if st[k]["connected"])
    summary = {
        "bridge_version": APP_VERSION,
        "ok": mcp_ok and any(st[name]["connected"] and (name not in plugins or plugins[name]["status"] == "ok")
                             for name in ("antigravity", "codex", "dsh")),
        "connected_harnesses": connected_count,
        "catalog_detected": sum(1 for d in discovered if d.get("detected")),
        "catalog_connected": sum(1 for d in discovered if d.get("connected")),
        "catalog_preflight": catalog_summary,
        "checks": checks,
        "bus": bus.bus_summary(),
    }
    (STATE_DIR / "doctor.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("generate", help="Generate MCP config fragments under .state/ only.")
    sub.add_parser("status", help="Show fast integration detection and connection status.")

    p_inst = sub.add_parser("install", help="Connect (install) plugin, MCP configs, and skills.")
    p_inst.add_argument(
        "--targets",
        nargs="+",
        choices=["antigravity", "codex", "dsh", "all"],
        default=["all"],
    )

    p_uninst = sub.add_parser("uninstall", help="Disconnect (cleanly remove) bridge configs and skills.")
    p_uninst.add_argument(
        "--targets",
        nargs="+",
        choices=["antigravity", "codex", "dsh", "all"],
        default=["all"],
    )

    sub.add_parser("doctor", help="Run non-model health and composition checks.")

    args = parser.parse_args()
    if args.cmd == "generate":
        print(json.dumps(generate_configs(), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "status":
        print(json.dumps(get_integrations_status(), ensure_ascii=False, indent=2))
        return 0

    if args.cmd in ("install", "uninstall"):
        with local_process_lock(STATE_DIR / "setup.lock") as acquired:
            if not acquired:
                print(json.dumps({"ok": False, "error": "另一个挂载或卸载操作正在运行"}, ensure_ascii=False))
                return 2
            return _apply_setup(args)

    if args.cmd == "doctor":
        doc = doctor()
        print(json.dumps(doc, ensure_ascii=False, indent=2))
        return 0 if doc["ok"] else 2
    return 2


def _apply_setup(args: argparse.Namespace) -> int:
    if args.cmd == "install":
        targets = set(args.targets)
        if "all" in targets:
            targets = {"antigravity", "codex", "dsh"}
        out: Dict[str, Any] = {"generated": generate_configs()}
        if "antigravity" in targets:
            out["antigravity"] = install_antigravity_plugin()
        if "codex" in targets:
            out["codex"] = install_codex_integration()
        if "dsh" in targets:
            out["dsh"] = install_dsh_integration()
        out["integrations"] = get_integrations_status()
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if all(out[name].get("connected") for name in targets) else 2

    if args.cmd == "uninstall":
        targets = set(args.targets)
        if "all" in targets:
            targets = {"antigravity", "codex", "dsh"}
        out_u: Dict[str, Any] = {}
        if "antigravity" in targets:
            out_u["antigravity"] = uninstall_antigravity_plugin()
        if "codex" in targets:
            out_u["codex"] = uninstall_codex_integration()
        if "dsh" in targets:
            out_u["dsh"] = uninstall_dsh_integration()
        out_u["integrations"] = get_integrations_status()
        helpers = installed_helper_pids()
        if helpers is not None:
            out_u["running_helper_pids"] = helpers
        if helpers:
            out_u["restart_hint"] = "配置已处理。退出对应宿主并确认辅助进程释放后，再移动或删除本程序。"
        print(json.dumps(out_u, ensure_ascii=False, indent=2))
        return 2 if helpers or any(out_u[name].get("error") for name in targets) else 0


    return 1


if __name__ == "__main__":
    sys.exit(main())
