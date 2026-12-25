"""Read-only checks of local Mesh plugin registrations, independent of host uptime."""
from __future__ import annotations

import json
import re
from pathlib import Path

from mesh_cordis_config import normalize_markers, unfold_quoted
from bridge_config import APP_VERSION, ROOT, discover_dsh_profiles, is_dsh_ui_profile


def _result(status, detail):
    return {"status": status, "detail": detail}


def _json(file):
    data = json.loads(file.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("Invalid manifest")
    return data


def _launch(command, args, mode, db_path, agent=""):
    """Allow a Python or packaged registration rooted in this installation."""
    if not isinstance(command, str) or not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        return "启动配置不完整"
    exe = Path(command)
    script = "bridge_mcp.py" if mode == "mcp" else "agy_sidebar_bridge.py"
    if args[:1] == ["--" + mode]:
        if exe.parent != ROOT:
            return "启动路径指向其他安装目录"
    elif len(args) >= 3 and args[:2] == ["-X", "utf8"]:
        if Path(args[2]) != ROOT / script:
            return "脚本路径指向其他安装目录"
        if not (ROOT / script).is_file():
            return "启动脚本缺失"
    else:
        return "启动方式与本版不符"
    if not exe.is_absolute() or not exe.is_file():
        return "启动程序缺失"
    if agent and ("--agent" not in args or args[args.index("--agent")+1:args.index("--agent")+2] != [agent]):
        return "接收方与当前客户端不一致"
    if mode == "mcp" and db_path:
        if "--db" not in args or args.index("--db") + 1 >= len(args) or Path(args[args.index("--db")+1]).resolve() != Path(db_path).resolve():
            return "数据库位置不一致"
    return ""


def _antigravity(cfg):
    root = Path(cfg["agy_config_dir"]) / "plugins" / "ai-harness-bridge"
    if not root.is_dir():
        return _result("missing", "未找到 Mesh 插件")
    manifest = root / "plugin.json"
    sidecar = root / "sidecars" / "mesh-listener" / "sidecar.json"
    mcp = root / "mcp_config.json"
    if not all(path.is_file() for path in (manifest, sidecar, mcp)):
        return _result("warning", "插件文件不完整，请重新挂载后重启")
    issues = []
    for mode, row in (("agy-sidebar", _json(sidecar)), ("mcp", _json(mcp)["mcpServers"]["bridge"])):
        issue = _launch(row.get("command"), row.get("args"), mode, cfg.get("db_path"),
                        "antigravity" if mode == "mcp" else "")
        if issue:
            issues.append(("监听器" if mode == "agy-sidebar" else "MCP") + issue)
    if _json(manifest).get("version") != APP_VERSION:
        issues.append("插件版本不一致")
    if issues:
        return _result("warning", "、".join(issues) + "，请重新挂载后重启")
    return _result("ok", "监听器、MCP 路径与插件版本匹配")


def _codex(cfg):
    from setup_bridge import _codex_registration

    file = Path(cfg["codex_home"]) / "config.toml"
    if not file.is_file():
        return _result("missing", "未找到 Codex 用户配置")
    reg = _codex_registration(file.read_text(encoding="utf-8-sig"))
    if not reg:
        return _result("missing", "未找到 Mesh 的 MCP 注册")
    from setup_bridge import _registered_launch
    command, args = _registered_launch(reg, "codex")
    issue = _launch(command, args, "mcp", cfg.get("db_path"), "codex")
    if issue:
        return _result("warning", "MCP " + issue + "，请更新后重启")
    return _result("ok", "MCP 路径与数据库匹配")


def _block(text, key):
    begin = "# --- BEGIN mesh-v1-cordis-" + key + " ---"
    end = "# --- END mesh-v1-cordis-" + key + " ---"
    if text.count(begin) != 1 or text.count(end) != 1:
        return ""
    block, marker, _ = text.partition(begin)[2].partition(end)
    return unfold_quoted(block) if marker else ""


def _value(block, key):
    # The installer serializes each scalar with json.dumps; avoid parsing any
    # unrelated provider or authentication fields from the host's YAML.
    match = re.search(r"(?m)^ +" + key + r": +(.+)$", block)
    if not match:
        return ""
    value = match.group(1).strip()
    return json.loads(value) if value.startswith('"') else value


def _check_profile(profile, cfg):
    file = profile / "cordis.patch.yml"
    text = file.read_text(encoding="utf-8-sig") if file.is_file() else ""
    text = normalize_markers(text)
    mcp = _block(text, "mcp")
    if not mcp:
        if "id: mcp-harness-bridge" in text:
            return "旧版或非标准 MCP 配置"
        return None
    from setup_bridge import _registered_launch
    command, args = _registered_launch(mcp, "dsh")
    issue = _launch(command, args, "mcp", cfg.get("db_path"), "dsh")
    if issue:
        return issue
    if Path(_value(mcp, "cwd")).resolve() != ROOT.resolve():
        return "工作目录与本版不一致"
    if not is_dsh_ui_profile(profile):
        return ""
    stream = _block(text, "stream")
    if not stream:
        return "未发现本版管理的流式插件配置"
    plugin = profile / "dsh-plugin-harness-bridge-v1"
    entry = plugin / "lib" / "index.js"
    if Path(_value(stream, "name")).resolve() != entry.resolve():
        return "流式插件路径已变更"
    if not entry.is_file() or not (plugin / "package.json").is_file():
        return "流式插件文件缺失"
    if _json(plugin / "package.json").get("version") != APP_VERSION:
        return "流式插件版本不一致"
    if cfg.get("console_url") and _value(stream, "consoleUrl") != cfg["console_url"]:
        return "控制台地址与当前配置不一致"
    tok_path_str = _value(stream, "agentTokenFile")
    if tok_path_str:
        tok_path = Path(tok_path_str)
        if not tok_path.is_file() or tok_path.stat().st_size == 0:
            return "流式插件令牌文件缺失或路径不一致"
        if cfg.get("state_dir"):
            expected_tok = (Path(cfg["state_dir"]) / "tokens" / "dsh.token").resolve()
            if tok_path.resolve() != expected_tok:
                return "流式插件令牌文件缺失或路径不一致"
    return ""


def _dsh(cfg):
    profiles = discover_dsh_profiles(Path(cfg["dsh_home"]))
    if not profiles:
        return _result("missing", "未发现已初始化的 DSH 配置档。请先打开一次 Web 或桌面端，若已打开请核对 DSH 主目录")
    # Keep the Web, desktop and CLI registrations distinct. A separate
    # unlinked custom profile does not invalidate a verified Web plug-in.
    rows = []
    names = {"web": "Web", "desktop": "Desktop", "headless": "Headless", "tui": "TUI"}
    for profile in profiles:
        try:
            issue = _check_profile(profile, cfg)
            interactive = is_dsh_ui_profile(profile)
            status = "unlinked" if issue is None else ("warning" if issue else "ok")
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            issue = "无法读取或识别插件配置，请在宿主中核对"
            status, interactive = "unknown", False
        rows.append({"profile": names.get(profile.name, "custom"), "status": status,
                     "interactive": interactive, "detail": issue or ""})
    issues = sorted({row["detail"] for row in rows if row["status"] == "warning"})
    unlinked = [r for r in rows if r["status"] == "unlinked"]
    if issues:
        result = _result("warning", "、".join(issues) + "，请核对插件来源后更新并重启")
    elif any(r["status"] == "unknown" for r in rows):
        result = _result("unknown", "无法读取或识别插件配置，请在宿主中核对")
    elif unlinked and not any(r["status"] == "ok" and r["interactive"] for r in rows):
        result = _result("unknown", "部分配置档未挂载或由宿主包管理，需单独核对")
    elif unlinked:
        result = _result("ok", "已挂载的 DSH 配置档通过检查，其他配置档未核实")
    elif not any(r["interactive"] for r in rows):
        result = _result("ok", "仅检测到无界面配置，MCP 路径匹配")
    else:
        result = _result("ok", "MCP、流式插件路径与版本匹配")
    return dict(result, profiles=rows)


def plugin_preflight(cfg):
    """Return fixed, localized notices without paths, configuration values or exception text."""
    report = {}
    for agent, check in (("dsh", _dsh), ("antigravity", _antigravity), ("codex", _codex)):
        try:
            report[agent] = check(cfg)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            report[agent] = _result("unknown", "无法读取或识别插件配置，请在宿主中核对")
    return report


def catalog_preflight(cfg, *, discovered=None, handshakes=None):
    """Inspect all 18+ catalog agents (built-in preflight + catalog connectivity + plugin drift)."""
    from agent_discovery import discover_all_agents
    from mesh_capabilities import detect_plugin_drift

    base = plugin_preflight(cfg)
    disc = discovered if discovered is not None else discover_all_agents(cfg)
    hs_map = handshakes or {}
    report = dict(base)
    for item in disc:
        aid = str(item.get("agent_id") or "").lower().strip()
        if not aid:
            continue
        drift = detect_plugin_drift(aid, hs_map.get(aid))
        if aid in report:
            if drift and drift["drifted"] and report[aid].get("status") == "ok":
                report[aid] = _result("warning", drift["message"])
            continue
        if not item.get("detected"):
            report[aid] = _result("not_installed", "未检测到该客户端安装")
        elif not item.get("connected"):
            report[aid] = _result("unlinked", "已检测到客户端，尚未挂载 Mesh 接入")
        elif drift and drift["drifted"]:
            report[aid] = _result("warning", drift["message"])
        else:
            report[aid] = _result("ok", "已挂载 Mesh 配置")
    return report
