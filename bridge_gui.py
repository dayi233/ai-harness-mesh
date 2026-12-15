"""Live Extensible N-Agent Mesh Command Center (`http://127.0.0.1:8765`).

Features:
- Dynamic Agent Registry (`agents` table): built-in `antigravity`, `codex`, `dsh`, plus unlimited
  future agents (`claude-code`, `cursor`, `gemini-cli`, custom agents) onboarded via UI or API.
- Universal Mesh Streaming Protocol (`/api/mesh/<agent_id>/poll|bind|guidance|reply`, with
  backwards-compatible `/api/dsh/*` aliases) so any agent plugin or adapter gets live streaming,
  persistent session binding, and automatic in-window human guidance sync.
- Live toggleable listeners: DSH native Cordis hot-reload plugin (`⚡ 插件监听`) and Codex mesh
  auto-responder (`⚡ 网状监听`), plus one-click `codex resume <sid>` takeover copy.
- Dynamic N-node SVG Mesh Topology & Mission Workflow (Brief -> Proposals -> Peer Reviews -> Charter).
"""
from __future__ import annotations

import argparse
import json
import hmac
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import mesh_inputs
import mesh_directives
import mesh_native
from mesh_controls import CONTROLS
from mesh_i18n import UI_SCRIPT
from mesh_workspace import normalize_mounts, validate_write_paths
from mesh_workspace_ui import WORKSPACE_UI, pick_folder
from mesh_preflight import plugin_preflight
from mesh_readiness import evaluate_agent_readiness, evaluate_all_readiness, query_tracking_status
from mesh_recovery import classify_error, inspect_mission_recovery, verify_write_delivery
from mesh_models_v2 import agy_model_status_v2, enrich_native_model_result
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True

from agent_discovery import (
    connect_catalog_agent,
    disconnect_catalog_agent,
    discover_all_agents,
    get_catalog_spec,
)
from bridge_bus import BridgeBus, _FORBIDDEN_FILE_NAMES, _SECRET_PATTERNS
from bridge_config import (
    APP_VERSION,
    agy_dispatch_enabled, agy_model_id, load_overrides,
    agent_auto_sync_enabled,
    discover_dsh_profiles,
    get_config,
    get_self_invocation,
    is_dsh_ui_profile,
    local_process_lock,
    mesh_agent_token,
    resolve_safe_workspace_dir,
    save_overrides,
    save_agent_auto_sync,
    STATE_DIR,
)
from bridge_missions import (
    approve_charter,
    collect_phase_messages,
    start_peer_reviews,
    start_proposals,
    retry_job, mission_control,
)
from codex_appserver_bridge import CodexAppServerBridge, open_thread_in_codex_desktop
from cli_stream_bridge import UniversalCliStreamBridge, open_cli_session_in_terminal
from setup_bridge import (
    generate_configs,
    atomic_config_write,
    get_integrations_status,
    install_antigravity_plugin,
    install_codex_integration,
    install_dsh_integration,
    uninstall_antigravity_plugin,
    uninstall_codex_integration,
    uninstall_dsh_integration,
)


_CORDIS_STREAM_MARKERS = ("mesh-v1-cordis-stream", "dsh-harness-bridge-stream")


def _cordis_stream_blocks(agent_id: str, cfg: Dict[str, Any]):
    home = Path(cfg["dsh_home"]) if agent_id == "dsh" else Path.home() / ".ds-bot"
    for profile in discover_dsh_profiles(home):
        if not is_dsh_ui_profile(profile) and not (agent_id == "ds-bot" and profile.name == "ds-bot"):
            continue
        patch_file = profile / "cordis.patch.yml"
        if not patch_file.is_file():
            continue
        contents = patch_file.read_text(encoding="utf-8")
        for marker in _CORDIS_STREAM_MARKERS:
            before, start, tail = contents.partition(f"# --- BEGIN {marker} ---")
            block, end, after = tail.partition(f"# --- END {marker} ---")
            if start and end:
                yield patch_file, before + start, block, end + after
                break


def _set_cordis_plugin_enabled(agent_id: str, enabled: bool, cfg: Dict[str, Any]) -> None:
    target = f"      disabled: {'false' if enabled else 'true'}"
    for patch_file, before, block, after in _cordis_stream_blocks(agent_id, cfg):
        updated, count = re.subn(r"(?m)^      disabled:\s*(?:true|false)[ \t]*$", target, block, count=1)
        if not count:
            updated, count = re.subn(r"(?m)^(      name:[^\n]+)$", rf"\1\n{target}", block, count=1)
        if count and updated != block:
            atomic_config_write(patch_file, before + updated + after)


def _get_dsh_plugin_status() -> Dict[str, Any]:
    cfg = get_config()
    blocks = list(_cordis_stream_blocks("dsh", cfg))
    return {"installed": bool(blocks), "patch_files": [str(item[0]) for item in blocks],
            "enabled": agent_auto_sync_enabled("dsh", cfg["overrides"]) and any("disabled: true" not in block for _, _, block, _ in blocks)}


def _inspect_git_diff(target_path: str, bus: BridgeBus, mission_id: str = "") -> Dict[str, Any]:
    raw = (target_path or "").strip()
    if not raw:
        return {"ok": False, "error": "请先输入或选择要审阅的工作区/仓库路径。"}
    p = Path(raw).expanduser().resolve()
    if not p.exists():
        return {"ok": False, "error": f"路径不存在：{p}"}
    work_dir = p if p.is_dir() else p.parent
    no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    top = subprocess.run(
        ["git", "-C", str(work_dir), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=no_win, timeout=5,
    )
    if top.returncode != 0:
        return {"ok": False, "is_git": False, "path": str(work_dir), "error": "该目录不是 Git 仓库（无法生成 git diff）。"}

    repo_root = Path(top.stdout.strip()).resolve()
    mission = bus.get_mission(mission_id) if mission_id else None
    if not mission:
        return {"ok": False, "error": "请从任务内选择已登记的 Git 工作区。"}
    brief = mission.get("brief") or {}
    configured_root = brief.get("workdir") or brief.get("scope") or ""
    if not configured_root or not Path(configured_root).is_absolute() or Path(configured_root).resolve() != repo_root:
        return {"ok": False, "error": "目标必须与任务书登记的 Git 仓库根路径一致。"}
    exclusions = [f":(exclude,glob,icase)**/{name}" for name in sorted(_FORBIDDEN_FILE_NAMES)]
    pathspec = ["--", ".", *exclusions]
    st = subprocess.run(
        ["git", "-C", str(repo_root), "status", "--porcelain", *pathspec],
        capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=no_win, timeout=8,
    )
    stat = subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--no-ext-diff", "--no-textconv", "--stat", *pathspec],
        capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=no_win, timeout=8,
    )
    diff = subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--no-ext-diff", "--no-textconv", *pathspec],
        capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=no_win, timeout=10,
    )

    changed_files = []
    for line in st.stdout.splitlines():
        if len(line) >= 4:
            rel = line[3:].strip().strip('"')
            if " -> " in rel:
                rel = rel.split(" -> ", 1)[1].strip()
            # Never expose protected credential filenames
            if Path(rel).name.lower() in _FORBIDDEN_FILE_NAMES:
                continue
            changed_files.append({"code": line[:2], "file": rel, "abs_path": str((repo_root / rel).resolve())})

    out_of_scope: list[str] = []
    if mission_id:
        m = bus.get_mission(mission_id)
        if m and m.get("charter"):
            granted: list[str] = []
            for mem in m["charter"].get("members") or []:
                for gp in mem.get("allowed_write_paths") or []:
                    granted.append(str(Path(gp).resolve()).lower())
            for cf in changed_files:
                ap = cf["abs_path"].lower()
                if not granted or not any(ap == g or ap.startswith(g.rstrip("\\/") + os.sep) for g in granted):
                    out_of_scope.append(cf["file"])

    diff_text = diff.stdout or ""
    for secret_pattern, _ in _SECRET_PATTERNS:
        diff_text = secret_pattern.sub("[REDACTED]", diff_text)
    truncated = len(diff_text) > 40000
    if truncated:
        diff_text = diff_text[:40000] + "\n\n... [Diff 输出已截断至 40,000 字符]"

    return {
        "ok": True,
        "is_git": True,
        "repo_root": str(repo_root),
        "changed_files": changed_files,
        "out_of_scope_files": out_of_scope,
        "diff_stat": stat.stdout.strip(),
        "diff_text": diff_text,
        "truncated": truncated,
    }


def _format_shell_cmd(argv: list[str]) -> str:
    if os.name == "nt":
        parts = [f'"{x}"' if (" " in x or "\\" in x or "/" in x) else x for x in argv]
        return "& " + " ".join(parts)
    return " ".join(f'"{x}"' if " " in x else x for x in argv)


def _build_onboarding_snippets(agent_id: str) -> Dict[str, Any]:
    cfg = get_config()
    mcp_argv = get_self_invocation("mcp", ["--agent", agent_id])
    cmd_bin = Path(mcp_argv[0]).as_posix()
    cmd_args = [Path(a).as_posix() if (os.sep in a and Path(a).exists()) else a for a in mcp_argv[1:]]
    base_url = cfg.get("console_url", "http://127.0.0.1:8765")
    cli_script = "bridge.cmd" if os.name == "nt" else "bridge"
    return {
        "mcp_config_json": json.dumps(
            {
                "mcpServers": {
                    "harness_bridge": {
                        "command": cmd_bin,
                        "args": cmd_args,
                        "env": {"PYTHONUTF8": "1"},
                    }
                }
            },
            ensure_ascii=False,
            indent=2,
        ),
        "http_mesh_endpoints": {
            "poll": f"GET  {base_url}/api/mesh/{agent_id}/poll",
            "claim": f"POST {base_url}/api/mesh/{agent_id}/claim",
            "ack": f"POST {base_url}/api/mesh/{agent_id}/ack",
            "bind": f"POST {base_url}/api/mesh/{agent_id}/bind",
            "guidance": f"POST {base_url}/api/mesh/{agent_id}/guidance",
            "reply": f"POST {base_url}/api/mesh/{agent_id}/reply",
        },
        "http_authorization": f"Authorization: Bearer {mesh_agent_token(agent_id)}",
        "cli_watch_cmd": f'"{(ROOT / cli_script).resolve()}" watch --agent {agent_id} --timeout 300',
    }


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>AI Harness · 多智能体全网状协作总控制台</title>
<style>
  :root,
  body[data-palette="deepseek"] {
    --frame-bg: #07090e;
    --sidebar-bg: #0a0d14;
    --canvas-bg: #0f121a;
    --canvas-glow: radial-gradient(920px 320px at 50% -110px, rgba(77, 107, 254, 0.13), rgba(14, 165, 233, 0.03) 48%, transparent 75%);
    --surface-1: #141824;
    --surface-2: #1a2030;
    --surface-3: #22293d;
    --surface-sunken: #0a0d14;
    --code-bg: #090c12;
    --header-glass: rgba(15, 18, 26, 0.82);
    --composer-glass: rgba(20, 24, 36, 0.92);
    --drawer-glass: rgba(14, 17, 26, 0.96);

    --border-subtle: rgba(255, 255, 255, 0.065);
    --border-default: rgba(255, 255, 255, 0.105);
    --border-strong: rgba(255, 255, 255, 0.18);
    --inner-hi: inset 0 1px 0 rgba(255, 255, 255, 0.05);

    --text-1: #f1f5f9;
    --text-2: #94a3b8;
    --text-3: #64748b;

    --accent: #4d6bfe;
    --accent-hover: #637dff;
    --accent-soft: rgba(77, 107, 254, 0.14);
    --accent-ring: rgba(77, 107, 254, 0.28);
    --on-accent: #ffffff;

    --ok: #10b981;
    --ok-soft: rgba(16, 185, 129, 0.13);
    --warn: #f59e0b;
    --warn-soft: rgba(245, 158, 11, 0.12);
    --danger: #ef4444;
    --danger-soft: rgba(239, 68, 68, 0.12);

    --shadow-canvas: 0 12px 40px rgba(0, 0, 0, 0.45);
    --shadow-card: 0 2px 8px rgba(0, 0, 0, 0.22);
    --shadow-float: 0 14px 44px rgba(0, 0, 0, 0.48), 0 2px 10px rgba(0, 0, 0, 0.28);
  }

  body[data-palette="obsidian"] {
    --frame-bg: #060608;
    --sidebar-bg: #09090b;
    --canvas-bg: #0e0e11;
    --canvas-glow: radial-gradient(860px 280px at 50% -110px, rgba(99, 102, 241, 0.10), transparent 72%);
    --surface-1: #141418;
    --surface-2: #1b1b21;
    --surface-3: #24242c;
    --surface-sunken: #09090b;
    --code-bg: #08080a;
    --header-glass: rgba(14, 14, 17, 0.84);
    --composer-glass: rgba(20, 20, 24, 0.94);
    --drawer-glass: rgba(13, 13, 16, 0.97);

    --border-subtle: rgba(255, 255, 255, 0.06);
    --border-default: rgba(255, 255, 255, 0.10);
    --border-strong: rgba(255, 255, 255, 0.17);
    --inner-hi: inset 0 1px 0 rgba(255, 255, 255, 0.045);

    --text-1: #f4f4f5;
    --text-2: #a1a1aa;
    --text-3: #71717a;

    --accent: #5e6ad2;
    --accent-hover: #707ce0;
    --accent-soft: rgba(94, 106, 210, 0.15);
    --accent-ring: rgba(94, 106, 210, 0.30);
    --on-accent: #ffffff;
  }

  body[data-palette="porcelain"] {
    --frame-bg: #eef0f4;
    --sidebar-bg: #f3f5f8;
    --canvas-bg: #ffffff;
    --canvas-glow: radial-gradient(900px 300px at 50% -120px, rgba(77, 107, 254, 0.065), transparent 72%);
    --surface-1: #ffffff;
    --surface-2: #f8fafc;
    --surface-3: #f1f5f9;
    --surface-sunken: #f1f4f9;
    --code-bg: #f6f8fb;
    --header-glass: rgba(255, 255, 255, 0.86);
    --composer-glass: rgba(255, 255, 255, 0.95);
    --drawer-glass: rgba(255, 255, 255, 0.97);

    --border-subtle: rgba(15, 23, 42, 0.065);
    --border-default: rgba(15, 23, 42, 0.105);
    --border-strong: rgba(15, 23, 42, 0.18);
    --inner-hi: inset 0 1px 0 rgba(255, 255, 255, 0.8);

    --text-1: #0f172a;
    --text-2: #475569;
    --text-3: #94a3b8;

    --accent: #4d6bfe;
    --accent-hover: #3b58eb;
    --accent-soft: rgba(77, 107, 254, 0.10);
    --accent-ring: rgba(77, 107, 254, 0.22);
    --on-accent: #ffffff;

    --ok: #059669;
    --ok-soft: rgba(5, 150, 105, 0.10);
    --warn: #d97706;
    --warn-soft: rgba(217, 119, 6, 0.10);
    --danger: #dc2626;
    --danger-soft: rgba(220, 38, 38, 0.09);

    --shadow-canvas: 0 4px 24px rgba(15, 23, 42, 0.06);
    --shadow-card: 0 1px 3px rgba(15, 23, 42, 0.04), 0 1px 2px rgba(15, 23, 42, 0.02);
    --shadow-float: 0 12px 36px rgba(15, 23, 42, 0.10), 0 2px 8px rgba(15, 23, 42, 0.05);
  }

  :root {
    --font-sans: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    --font-mono: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --radius-xs: 6px;
    --radius-sm: 8px;
    --radius-md: 12px;
    --radius-lg: 16px;
  }

  *, *::before, *::after { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; padding: 0; overflow: hidden; }
  body {
    font-family: var(--font-sans);
    font-size: 13.5px;
    line-height: 1.55;
    background: var(--frame-bg);
    color: var(--text-1);
    -webkit-font-smoothing: antialiased;
    text-rendering: optimizeLegibility;
    transition: background 0.2s ease, color 0.2s ease;
  }

  ::-webkit-scrollbar { width: 6px; height: 6px; }
  ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-thumb { background: var(--border-default); border-radius: 999px; }
  ::-webkit-scrollbar-thumb:hover { background: var(--border-strong); }

  button, input, select, textarea { font: inherit; color: inherit; }
  button { cursor: pointer; background: none; border: none; padding: 0; }
  button:disabled { opacity: 0.45; cursor: not-allowed; }
  :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .mono { font-family: var(--font-mono); }

  /* App Shell */
  .app-shell {
    display: grid;
    grid-template-columns: 268px minmax(0, 1fr);
    height: 100vh;
    width: 100vw;
    transition: grid-template-columns 0.22s cubic-bezier(0.16, 1, 0.3, 1);
  }
  .app-shell.sidebar-collapsed { grid-template-columns: 0px minmax(0, 1fr); }

  /* Sidebar */
  .sidebar {
    background: var(--sidebar-bg);
    display: flex;
    flex-direction: column;
    min-width: 0;
    overflow: hidden;
    padding: 14px 12px 12px;
    user-select: none;
  }
  .app-shell.sidebar-collapsed .sidebar { padding-left: 0; padding-right: 0; opacity: 0; pointer-events: none; }

  .brand-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 2px 6px 12px;
    gap: 8px;
  }
  .brand-id { display: flex; align-items: center; gap: 9px; min-width: 0; }
  .brand-mark {
    width: 28px;
    height: 28px;
    border-radius: 8px;
    background: linear-gradient(135deg, var(--accent), #2dd4bf);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: #fff;
    box-shadow: 0 2px 10px var(--accent-ring), inset 0 1px 0 rgba(255,255,255,0.3);
    flex-shrink: 0;
  }
  .brand-text { display: flex; flex-direction: column; line-height: 1.15; }
  .brand-text strong { font-size: 14px; font-weight: 650; letter-spacing: -0.015em; }
  .brand-text span { font-size: 10.5px; color: var(--text-3); font-family: var(--font-mono); }

  .icon-btn {
    width: 28px;
    height: 28px;
    border-radius: var(--radius-sm);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: var(--text-2);
    transition: background 0.14s, color 0.14s;
    flex-shrink: 0;
  }
  .icon-btn:hover { background: var(--surface-2); color: var(--text-1); }

  .new-mission-cta {
    width: 100%;
    height: 36px;
    border-radius: 10px;
    background: var(--accent);
    color: var(--on-accent);
    font-size: 13px;
    font-weight: 550;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 7px;
    box-shadow: 0 2px 10px var(--accent-ring), inset 0 1px 0 rgba(255,255,255,0.22);
    transition: background 0.15s, transform 0.12s;
    margin-bottom: 14px;
    flex-shrink: 0;
  }
  .new-mission-cta:hover { background: var(--accent-hover); }
  .new-mission-cta:active { transform: translateY(1px); }

  .nav-scroll {
    flex: 1;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 16px;
    padding-right: 2px;
  }
  .nav-group { display: flex; flex-direction: column; gap: 3px; }
  .nav-group-hdr {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 8px 4px;
    font-size: 11px;
    font-weight: 600;
    color: var(--text-3);
    letter-spacing: 0.02em;
  }
  .nav-group-actions { display: flex; align-items: center; gap: 4px; }

  .mini-pill {
    font-size: 10.5px;
    padding: 2px 7px;
    border-radius: 999px;
    color: var(--text-3);
    border: 1px solid transparent;
    transition: all 0.14s;
  }
  .mini-pill:hover { color: var(--text-1); background: var(--surface-2); }
  .mini-pill.on {
    color: var(--accent);
    background: var(--accent-soft);
    border-color: var(--accent-ring);
    font-weight: 550;
  }

  .nav-item {
    display: flex;
    align-items: center;
    gap: 9px;
    width: 100%;
    padding: 8px 9px;
    border-radius: 9px;
    text-align: left;
    color: var(--text-2);
    border: 1px solid transparent;
    transition: background 0.13s, color 0.13s, border-color 0.13s;
    position: relative;
  }
  .nav-item:hover { background: var(--surface-1); color: var(--text-1); }
  .nav-item.active {
    background: var(--surface-2);
    color: var(--text-1);
    border-color: var(--border-subtle);
    box-shadow: var(--shadow-card), var(--inner-hi);
  }
  .nav-item.active::before {
    content: "";
    position: absolute;
    left: -1px;
    top: 8px;
    bottom: 8px;
    width: 3px;
    border-radius: 999px;
    background: var(--accent);
  }

  .status-dot { width: 7px; height: 7px; border-radius: 50%; flex-shrink: 0; }
  .status-dot.executing { background: var(--ok); box-shadow: 0 0 0 3px var(--ok-soft); }
  .status-dot.reviewing { background: var(--warn); box-shadow: 0 0 0 3px var(--warn-soft); }
  .status-dot.resolved { background: var(--text-3); opacity: 0.65; }

  .nav-item-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
  .nav-item-title { font-size: 12.8px; font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .nav-item.active .nav-item-title { font-weight: 600; }
  .nav-item-sub { font-size: 10.5px; color: var(--text-3); font-family: var(--font-mono); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .nav-count {
    font-family: var(--font-mono);
    font-size: 10.5px;
    color: var(--text-3);
    background: var(--surface-1);
    border: 1px solid var(--border-subtle);
    padding: 1px 6px;
    border-radius: 999px;
    flex-shrink: 0;
  }
  .nav-item .hover-act {
    opacity: 0;
    width: 22px;
    height: 22px;
    border-radius: 6px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: var(--text-3);
    transition: opacity 0.14s, background 0.14s, color 0.14s;
  }
  .nav-item:hover .hover-act { opacity: 1; }
  .nav-item .hover-act:hover { background: var(--surface-3); color: var(--text-1); }

  .sidebar-footer {
    margin-top: 10px;
    padding-top: 10px;
    border-top: 1px solid var(--border-subtle);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
  }
  .mesh-pill {
    flex: 1;
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 7px 10px;
    border-radius: 9px;
    background: var(--surface-1);
    border: 1px solid var(--border-subtle);
    font-size: 12px;
    color: var(--text-2);
    transition: border-color 0.15s, color 0.15s;
  }
  .mesh-pill:hover { border-color: var(--border-default); color: var(--text-1); }
  .avatar-stack { display: flex; align-items: center; }
  .avatar-stack i {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    border: 1.5px solid var(--surface-1);
    margin-left: -2px;
    display: inline-block;
  }
  .avatar-stack i:first-child { margin-left: 0; }

  /* Workspace Canvas */
  .workspace-wrap { padding: 8px 8px 8px 0; min-width: 0; height: 100vh; display: flex; }
  .app-shell.sidebar-collapsed .workspace-wrap { padding-left: 8px; }
  .workspace {
    flex: 1;
    background-color: var(--canvas-bg);
    background-image: var(--canvas-glow);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-lg);
    box-shadow: var(--shadow-canvas);
    display: flex;
    flex-direction: column;
    min-width: 0;
    overflow: hidden;
    position: relative;
  }

  .ws-header {
    height: 56px;
    padding: 0 20px;
    border-bottom: 1px solid var(--border-subtle);
    background: var(--header-glass);
    backdrop-filter: blur(16px);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    flex-shrink: 0;
    z-index: 5;
  }
  .ws-title-group { display: flex; align-items: center; gap: 10px; min-width: 0; }
  .ws-title { font-size: 14.5px; font-weight: 600; letter-spacing: -0.01em; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .ws-actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }

  .seg-ctrl {
    display: inline-flex;
    align-items: center;
    background: var(--surface-sunken);
    border: 1px solid var(--border-subtle);
    border-radius: 9px;
    padding: 2px;
    gap: 2px;
  }
  .seg-btn { padding: 4px 10px; border-radius: 7px; font-size: 11.5px; font-weight: 500; color: var(--text-2); transition: all 0.14s; white-space: nowrap; }
  .seg-btn:hover { color: var(--text-1); }
  .seg-btn.on { background: var(--surface-2); color: var(--text-1); box-shadow: var(--shadow-card), var(--inner-hi); }

  .btn {
    height: 32px;
    padding: 0 12px;
    border-radius: var(--radius-sm);
    font-size: 12.5px;
    font-weight: 500;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    background: var(--surface-1);
    border: 1px solid var(--border-default);
    color: var(--text-1);
    box-shadow: var(--inner-hi);
    transition: all 0.14s;
    white-space: nowrap;
  }
  .btn:hover:not(:disabled) { background: var(--surface-2); border-color: var(--border-strong); }
  .btn.sm { height: 27px; padding: 0 9px; font-size: 11.5px; border-radius: 7px; }
  .btn.primary {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--on-accent);
    box-shadow: 0 2px 8px var(--accent-ring), inset 0 1px 0 rgba(255,255,255,0.22);
  }
  .btn.primary:hover:not(:disabled) { background: var(--accent-hover); border-color: var(--accent-hover); }
  .btn.subtle { background: var(--accent-soft); border-color: var(--accent-ring); color: var(--accent); }
  .btn.subtle:hover:not(:disabled) { background: var(--accent-ring); }

  .pill-badge {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    font-size: 11px;
    font-weight: 550;
    padding: 2px 8px;
    border-radius: 999px;
    border: 1px solid var(--border-subtle);
    background: var(--surface-1);
    color: var(--text-2);
    white-space: nowrap;
  }
  .pill-badge.ok { color: var(--ok); background: var(--ok-soft); border-color: rgba(16,185,129,0.25); }
  .pill-badge.warn { color: var(--warn); background: var(--warn-soft); border-color: rgba(245,158,11,0.25); }
  .pill-badge.accent { color: var(--accent); background: var(--accent-soft); border-color: var(--accent-ring); }
  .pill-badge.err { color: var(--danger); background: var(--danger-soft); border-color: rgba(239,68,68,0.28); }

  /* Auto-Pipeline Stepper & Option Cards */
  @keyframes pulseGlow {
    0%, 100% { opacity: 1; transform: scale(1); }
    50% { opacity: 0.45; transform: scale(0.86); }
  }
  .pipeline-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 12px;
    padding: 11px 16px;
    background: var(--surface-1);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-md);
    box-shadow: var(--shadow-card), var(--inner-hi);
  }
  .pipe-steps { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
  .pipe-step {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 11.8px;
    font-weight: 500;
    color: var(--text-3);
    background: var(--surface-sunken);
    border: 1px solid var(--border-subtle);
    transition: all 0.2s ease;
  }
  .pipe-step.done { color: var(--ok); background: var(--ok-soft); border-color: rgba(16, 185, 129, 0.24); }
  .pipe-step.active {
    color: var(--accent);
    background: var(--accent-soft);
    border-color: var(--accent-ring);
    font-weight: 600;
    box-shadow: 0 0 0 3px rgba(77, 107, 254, 0.08);
  }
  .pipe-step.active .pulse-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--accent); animation: pulseGlow 1.2s infinite; }
  .pipe-step.skipped { opacity: 0.55; text-decoration: line-through; border-style: dashed; }
  .pipe-sep { color: var(--text-3); opacity: 0.45; display: inline-flex; align-items: center; }

  .opt-toggle-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
  .opt-card {
    text-align: left;
    padding: 12px 14px;
    border-radius: 11px;
    background: var(--surface-sunken);
    border: 1px solid var(--border-default);
    display: flex;
    align-items: flex-start;
    gap: 10px;
    transition: all 0.15s ease;
  }
  .opt-card:hover { border-color: var(--border-strong); background: var(--surface-2); }
  .opt-card.selected { background: var(--accent-soft); border-color: var(--accent); box-shadow: 0 0 0 2px rgba(77, 107, 254, 0.12); }
  .opt-radio {
    width: 16px;
    height: 16px;
    border-radius: 50%;
    border: 1.5px solid var(--text-3);
    margin-top: 2px;
    flex-shrink: 0;
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }
  .opt-card.selected .opt-radio { border-color: var(--accent); background: var(--accent); color: #fff; }

  .subnav-bar { border-bottom: 1px solid var(--border-subtle); padding: 0 24px; background: rgba(128, 128, 128, 0.015); flex-shrink: 0; }
  .subnav-inner { max-width: 1020px; margin: 0 auto; display: flex; align-items: center; gap: 4px; overflow-x: auto; }
  .subtab {
    padding: 11px 14px;
    font-size: 13px;
    font-weight: 500;
    color: var(--text-2);
    border-bottom: 2px solid transparent;
    display: inline-flex;
    align-items: center;
    gap: 7px;
    transition: color 0.14s, border-color 0.14s;
    white-space: nowrap;
  }
  .subtab:hover { color: var(--text-1); }
  .subtab.on { color: var(--text-1); font-weight: 600; border-bottom-color: var(--accent); }
  .subtab-cnt { font-family: var(--font-mono); font-size: 10.5px; padding: 1px 6px; border-radius: 999px; background: var(--surface-2); color: var(--text-2); }
  .subtab.on .subtab-cnt { background: var(--accent-soft); color: var(--accent); }

  .canvas-scroll { flex: 1; overflow-y: auto; padding: 24px 28px 36px; }
  .canvas-scroll.chat-layout { padding-bottom: 14px; }
  .container { max-width: 1020px; margin: 0 auto; display: flex; flex-direction: column; gap: 18px; }

  .surface-card {
    background: var(--surface-1);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-md);
    padding: 18px 20px;
    box-shadow: var(--shadow-card), var(--inner-hi);
  }
  .brief-grid {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 14px;
    margin-top: 14px;
    padding-top: 14px;
    border-top: 1px solid var(--border-subtle);
  }
  .brief-col-lbl { font-size: 11px; font-weight: 600; color: var(--text-3); margin-bottom: 4px; text-transform: uppercase; letter-spacing: 0.04em; }
  .brief-col-val { font-size: 13px; color: var(--text-2); line-height: 1.55; white-space: pre-wrap; word-break: break-word; }

  .section-title-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 10px; }
  .section-title { font-size: 13px; font-weight: 600; color: var(--text-2); display: flex; align-items: center; gap: 7px; }
  .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 14px; }

  /* Agent Emblems & Dialogue Stream */
  .ag-emblem {
    width: 34px;
    height: 34px;
    border-radius: 10px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    position: relative;
    box-shadow: 0 2px 8px rgba(0,0,0,0.2), inset 0 1px 0 rgba(255,255,255,0.28);
    color: #ffffff;
  }
  .ag-emblem.sm { width: 24px; height: 24px; border-radius: 7px; }

  .chat-controls {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 10px;
    padding: 10px 12px;
    background: var(--surface-1);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-md);
    box-shadow: var(--shadow-card);
  }
  .filter-pills { display: flex; align-items: center; flex-wrap: wrap; gap: 5px; }
  .fpill {
    height: 28px;
    padding: 0 10px;
    border-radius: 8px;
    font-size: 12px;
    font-weight: 500;
    color: var(--text-2);
    display: inline-flex;
    align-items: center;
    gap: 6px;
    border: 1px solid transparent;
    transition: all 0.14s;
  }
  .fpill:hover { background: var(--surface-2); color: var(--text-1); }
  .fpill.on { background: var(--accent-soft); color: var(--accent); border-color: var(--accent-ring); font-weight: 600; }
  .fpill .cnt { font-family: var(--font-mono); font-size: 10.5px; opacity: 0.78; }

  .search-box {
    display: flex;
    align-items: center;
    gap: 6px;
    background: var(--surface-sunken);
    border: 1px solid var(--border-subtle);
    border-radius: 8px;
    padding: 0 9px;
    height: 28px;
    min-width: 185px;
    transition: border-color 0.14s;
  }
  .search-box:focus-within { border-color: var(--accent); }
  .search-box input { background: transparent; border: 0; outline: none; font-size: 12px; width: 100%; }

  .dialogue-stream { display: flex; flex-direction: column; gap: 16px; position: relative; }
  .turn-row { display: grid; grid-template-columns: 36px minmax(0, 1fr); gap: 13px; align-items: flex-start; position: relative; }
  .turn-row:not(:last-child)::after {
    content: "";
    position: absolute;
    left: 17px;
    top: 40px;
    bottom: -14px;
    width: 1px;
    background: var(--border-subtle);
  }

  .turn-card {
    background: var(--surface-1);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-md);
    padding: 14px 18px;
    box-shadow: var(--shadow-card), var(--inner-hi);
    transition: border-color 0.18s, box-shadow 0.18s;
    position: relative;
    overflow: hidden;
  }
  .turn-card::before {
    content: "";
    position: absolute;
    left: 0;
    top: 0;
    bottom: 0;
    width: 3px;
    background: var(--turn-color, var(--accent));
    opacity: 0.88;
  }
  .turn-card.is-user {
    background: linear-gradient(135deg, rgba(245, 158, 11, 0.08), var(--surface-1) 55%);
    border-color: rgba(245, 158, 11, 0.25);
  }
  .turn-card.is-guidance {
    background: linear-gradient(135deg, rgba(77, 107, 254, 0.09), var(--surface-1) 58%);
    border-color: rgba(77, 107, 254, 0.28);
  }
  .turn-card.is-highlighted { border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-ring), var(--shadow-card); }
  .turn-card.is-streaming {
    border-color: var(--accent-ring);
    background: linear-gradient(135deg, rgba(77, 107, 254, 0.08), var(--surface-1) 60%);
    box-shadow: 0 0 0 1px var(--accent-soft), var(--shadow-card);
  }
  @keyframes streamBlink { 0%, 48% { opacity: 1; } 52%, 100% { opacity: 0.18; } }
  .stream-cursor {
    display: inline-block;
    width: 7px;
    height: 14px;
    margin-left: 3px;
    vertical-align: text-bottom;
    border-radius: 2px;
    background: var(--accent);
    animation: streamBlink 0.9s infinite;
  }

  .turn-hdr { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; margin-bottom: 8px; }
  .turn-who { display: flex; align-items: center; flex-wrap: wrap; gap: 7px; }
  .sender-name { font-weight: 650; font-size: 13.5px; letter-spacing: -0.01em; }
  .role-chip { font-size: 10.5px; padding: 1px 6px; border-radius: 5px; background: var(--surface-2); color: var(--text-2); border: 1px solid var(--border-subtle); }
  .route-arrow { color: var(--text-3); display: inline-flex; align-items: center; }
  .rcpt-pill { font-size: 11px; font-weight: 550; padding: 1px 8px; border-radius: 999px; border: 1px solid var(--border-default); background: var(--surface-2); }
  .reply-jump { font-size: 11px; font-family: var(--font-mono); color: var(--accent); background: var(--accent-soft); padding: 1px 7px; border-radius: 6px; display: inline-flex; align-items: center; gap: 4px; transition: background 0.14s; }
  .reply-jump:hover { background: var(--accent-ring); }

  .turn-meta-right { display: flex; align-items: center; flex-wrap: wrap; gap: 7px; font-size: 11px; color: var(--text-3); font-family: var(--font-mono); }
  .micro-act {
    font-family: var(--font-sans);
    font-size: 11px;
    padding: 2px 7px;
    border-radius: 6px;
    color: var(--text-2);
    border: 1px solid var(--border-subtle);
    background: var(--surface-2);
    display: inline-flex;
    align-items: center;
    gap: 4px;
    transition: all 0.13s;
  }
  .micro-act:hover { color: var(--text-1); border-color: var(--border-strong); }
  .micro-act.verified { color: var(--ok); background: var(--ok-soft); border-color: rgba(16, 185, 129, 0.25); cursor: default; }

  .turn-subject { font-size: 13.5px; font-weight: 600; color: var(--text-1); margin-bottom: 7px; }
  .turn-foot-hash { margin-top: 9px; padding-top: 7px; border-top: 1px dashed var(--border-subtle); font-family: var(--font-mono); font-size: 10.5px; color: var(--text-3); display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px; }

  .md-body { font-size: 13.2px; line-height: 1.68; color: var(--text-2); overflow-wrap: anywhere; }
  .md-body p { margin: 0 0 9px; }
  .md-body p:last-child { margin-bottom: 0; }
  .md-body h4 { margin: 12px 0 6px; font-size: 13px; font-weight: 650; color: var(--text-1); }
  .md-body ul { margin: 4px 0 10px; padding-left: 18px; }
  .md-body li { margin: 3px 0; }
  .md-body strong { color: var(--text-1); font-weight: 600; }
  .md-body code.ic { font-family: var(--font-mono); font-size: 11.8px; padding: 1.5px 5.5px; border-radius: 5px; background: var(--surface-2); border: 1px solid var(--border-subtle); color: var(--text-1); }

  .code-block { margin: 10px 0; border-radius: 10px; border: 1px solid var(--border-default); background: var(--code-bg); overflow: hidden; }
  .code-hdr { display: flex; align-items: center; justify-content: space-between; padding: 6px 12px; background: var(--surface-2); border-bottom: 1px solid var(--border-subtle); font-family: var(--font-mono); font-size: 10.5px; color: var(--text-3); }
  .code-block pre { margin: 0; padding: 12px 14px; overflow-x: auto; font-family: var(--font-mono); font-size: 11.8px; line-height: 1.58; color: var(--text-1); white-space: pre-wrap; word-break: break-word; }

  .fold-wrap { position: relative; }
  .fold-wrap.collapsed { max-height: 210px; overflow: hidden; }
  .fold-wrap.collapsed::after {
    content: "";
    position: absolute;
    left: 0;
    right: 0;
    bottom: 0;
    height: 70px;
    background: linear-gradient(180deg, transparent, var(--surface-1) 90%);
    pointer-events: none;
  }
  .fold-btn-bar { margin-top: 8px; display: flex; align-items: center; }
  .fold-toggle {
    font-size: 11.8px;
    font-weight: 550;
    color: var(--accent);
    background: var(--accent-soft);
    border: 1px solid var(--accent-ring);
    padding: 4px 11px;
    border-radius: 999px;
    display: inline-flex;
    align-items: center;
    gap: 5px;
    transition: background 0.14s;
  }
  .fold-toggle:hover { background: var(--accent-ring); }

  /* Persistent Floating Composer Dock (Immune to Polling Re-Renders) */
  .composer-dock { padding: 8px 28px 16px; flex-shrink: 0; z-index: 6; }
  .composer-dock.hidden { display: none; }
  .composer-capsule {
    max-width: 1020px;
    margin: 0 auto;
    background: var(--composer-glass);
    backdrop-filter: blur(20px);
    border: 1px solid var(--border-default);
    border-radius: 16px;
    padding: 11px 13px 9px 15px;
    box-shadow: var(--shadow-float), var(--inner-hi);
    transition: border-color 0.16s, box-shadow 0.16s;
  }
  .composer-capsule:focus-within { border-color: var(--accent); box-shadow: var(--shadow-float), 0 0 0 3px var(--accent-soft); }
  .composer-textarea { width: 100%; border: 0; outline: none; background: transparent; resize: none; min-height: 40px; max-height: 140px; font-size: 13.5px; line-height: 1.5; color: var(--text-1); }
  .composer-textarea::placeholder { color: var(--text-3); }
  .composer-footer { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-top: 6px; padding-top: 6px; border-top: 1px solid var(--border-subtle); }
  .target-select-wrap { display: inline-flex; align-items: center; gap: 6px; background: var(--surface-2); border: 1px solid var(--border-subtle); border-radius: 999px; padding: 3px 10px; font-size: 12px; color: var(--text-2); }
  .target-select-wrap select { background: transparent; border: 0; outline: none; font-weight: 550; color: var(--text-1); cursor: pointer; }
  .target-select-wrap select option { background: var(--surface-1); color: var(--text-1); }
  .send-pill-btn { height: 32px; padding: 0 14px; border-radius: 999px; background: var(--accent); color: var(--on-accent); font-size: 12.5px; font-weight: 600; display: inline-flex; align-items: center; gap: 6px; box-shadow: 0 2px 10px var(--accent-ring); transition: background 0.14s; }
  .send-pill-btn:hover { background: var(--accent-hover); }

  /* Forms & Diff */
  .form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
  .field-box { display: flex; flex-direction: column; gap: 6px; }
  .field-box.full { grid-column: 1 / -1; }
  .field-lbl { font-size: 12px; font-weight: 550; color: var(--text-2); }
  .modern-input { background: var(--surface-sunken); border: 1px solid var(--border-default); border-radius: 9px; padding: 8px 11px; font-size: 13px; color: var(--text-1); width: 100%; transition: border-color 0.15s, box-shadow 0.15s; }
  .modern-input:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft); }
  textarea.modern-input { min-height: 74px; resize: vertical; line-height: 1.55; }

  .member-card { background: var(--surface-1); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: 15px 18px; display: flex; flex-direction: column; gap: 12px; transition: border-color 0.15s; }
  .member-card.is-lead { border-color: var(--accent-ring); box-shadow: 0 0 0 1px var(--accent-soft); }

  .diff-viewer { border-radius: var(--radius-md); border: 1px solid var(--border-default); background: var(--code-bg); overflow: hidden; font-family: var(--font-mono); font-size: 12px; max-height: 540px; display: flex; flex-direction: column; }
  .diff-scroll { overflow: auto; flex: 1; }
  .diff-line { padding: 2px 14px; white-space: pre; line-height: 1.58; color: var(--text-2); }
  .diff-line.add { background: var(--ok-soft); color: var(--ok); }
  .diff-line.del { background: var(--danger-soft); color: var(--danger); }
  .diff-line.hunk { color: var(--accent); background: var(--accent-soft); font-weight: 600; }

  .alert-banner { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 12px 16px; border-radius: var(--radius-md); background: var(--danger-soft); border: 1px solid rgba(239, 68, 68, 0.35); color: var(--danger); font-size: 13px; }

  /* Slide-Over Frosted Settings Drawer */
  .drawer-scrim { position: fixed; inset: 0; background: rgba(5, 7, 12, 0.52); backdrop-filter: blur(4px); opacity: 0; pointer-events: none; transition: opacity 0.2s ease; z-index: 40; }
  .drawer-scrim.open { opacity: 1; pointer-events: auto; }
  .settings-drawer {
    position: fixed;
    top: 10px;
    right: 10px;
    bottom: 10px;
    width: 440px;
    max-width: calc(100vw - 20px);
    background: var(--drawer-glass);
    backdrop-filter: blur(24px);
    border: 1px solid var(--border-default);
    border-radius: var(--radius-lg);
    box-shadow: var(--shadow-float);
    transform: translateX(calc(100% + 20px));
    transition: transform 0.24s cubic-bezier(0.16, 1, 0.3, 1);
    z-index: 41;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  .settings-drawer.open { transform: translateX(0); }
  .drawer-hdr { padding: 16px 20px 12px; border-bottom: 1px solid var(--border-subtle); display: flex; align-items: center; justify-content: space-between; }
  .drawer-tabs { display: flex; gap: 4px; padding: 10px 20px; border-bottom: 1px solid var(--border-subtle); background: rgba(128, 128, 128, 0.02); }
  .drawer-body { flex: 1; overflow-y: auto; padding: 18px 20px; display: flex; flex-direction: column; gap: 16px; }

  .setting-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 14px; border-radius: 11px; background: var(--surface-1); border: 1px solid var(--border-subtle); }
  .setting-info strong { display: block; font-size: 13px; font-weight: 600; }
  .setting-info span { font-size: 11.5px; color: var(--text-3); }

  .ios-switch { width: 38px; height: 21px; border-radius: 999px; background: var(--surface-3); border: 1px solid var(--border-default); position: relative; transition: background 0.18s, border-color 0.18s; flex-shrink: 0; }
  .ios-switch::after { content: ""; position: absolute; top: 2px; left: 2px; width: 15px; height: 15px; border-radius: 50%; background: #fff; box-shadow: 0 1px 3px rgba(0,0,0,0.3); transition: transform 0.18s cubic-bezier(0.16, 1, 0.3, 1); }
  .ios-switch.on { background: var(--accent); border-color: var(--accent); }
  .ios-switch.on::after { transform: translateX(17px); }
  .ios-switch.partial { background: var(--warn); border-color: var(--warn); }
  .ios-switch.partial::after { transform: translateX(8px); }
  .adapter-note {display:flex;gap:4px 10px;flex-wrap:wrap;align-items:center;font-size:11.5px;line-height:1.5;color:var(--text-2);overflow-wrap:anywhere}
  .settings-drawer .adapter-note {padding:4px 12px 8px}
  .runtime-row {display:flex;align-items:center;flex-wrap:wrap;gap:8px;min-width:0;font-size:12px;color:var(--text-2)}
  .runtime-row label {display:flex;align-items:center;gap:6px;flex:1 1 146px;white-space:nowrap}
  .runtime-row select {font:inherit;color:var(--text-1);background:var(--surface-sunken);border:1px solid var(--border-default);border-radius:8px;min-width:0;width:100%;padding:6px;cursor:pointer}
  .runtime-row select:focus {outline:1px solid var(--accent)}
  .runtime-row small {color:var(--text-3)}
  .settings-drawer .runtime-row {padding:8px 12px;gap:10px}
  .settings-drawer .runtime-row label {flex:1 1 120px;display:grid;grid-template-columns:minmax(0,1fr);gap:4px;font-weight:500;font-size:11.5px;color:var(--text-2)}
  .settings-drawer .runtime-row select {font-size:12px;padding:7px 8px;font-weight:500;background:var(--surface-1);border-color:var(--border-default)}
  .settings-drawer .runtime-row button {align-self:flex-end;height:32px}
  .settings-drawer .runtime-row + .sync-row {padding:9px 12px 10px}
  #runtimeComposer {padding-top:6px;max-width:560px}
  .sync-row { display:flex; align-items:center; justify-content:space-between; gap:12px; padding:9px 12px; border-top:1px solid var(--border-subtle); }
  .adv-fold { border-top:1px solid var(--border-subtle); padding:6px 12px 8px; font-size:11.5px; color:var(--text-3); }
  .adv-fold summary { cursor:pointer; user-select:none; color:var(--text-2); font-weight:500; }
  .adv-fold-body { margin-top:6px; display:flex; flex-direction:column; gap:5px; overflow-wrap:anywhere; }

  .kv-list { display: flex; flex-direction: column; border-radius: 11px; border: 1px solid var(--border-subtle); background: var(--surface-1); overflow: hidden; }
  .kv-item { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 14px; border-bottom: 1px solid var(--border-subtle); font-size: 12.5px; }
  .kv-item:last-child { border-bottom: 0; }

  .toast-pill {
    position: fixed;
    bottom: 24px;
    left: 50%;
    transform: translateX(-50%) translateY(14px);
    background: var(--surface-2);
    color: var(--text-1);
    border: 1px solid var(--border-strong);
    border-radius: 999px;
    padding: 8px 16px;
    font-size: 12.5px;
    font-weight: 500;
    box-shadow: var(--shadow-float);
    display: flex;
    align-items: center;
    gap: 8px;
    opacity: 0;
    pointer-events: none;
    transition: opacity 0.18s, transform 0.18s;
    z-index: 60;
  }
  .toast-pill.show { opacity: 1; transform: translateX(-50%) translateY(0); }
  .empty-box { padding: 36px 20px; text-align: center; border-radius: var(--radius-md); border: 1px dashed var(--border-default); color: var(--text-3); font-size: 13px; }

  @media (max-width: 960px) {
    .app-shell { grid-template-columns: 0px minmax(0, 1fr); }
    .app-shell .sidebar { padding: 0; opacity: 0; pointer-events: none; }
    .workspace-wrap { padding: 6px; }
    .brief-grid, .form-grid, .opt-toggle-grid { grid-template-columns: 1fr; }
    .seg-ctrl.palette-seg { display: none; }
  }

  .language-picker { flex: 0 0 auto; }
  .language-picker .seg-btn { min-width: 38px; line-height: 18px; padding-inline: 8px; }
  .language-picker .seg-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .language-picker .seg-btn.on { color: var(--accent); }
  .drawer-hdr { gap: 10px; }
  .drawer-hdr .icon-btn { flex-shrink: 0; }
  .drawer-body > .setting-row { flex-wrap: wrap; }
  .drawer-body > .setting-row > .setting-info { flex: 1 1 120px; min-width: 0; }
  .drawer-body > .setting-row > .seg-ctrl { flex-shrink: 0; }
  .ws-title-group .pill-badge { max-width: 20vw; overflow: hidden; text-overflow: ellipsis; }
  html[lang="en"] .nav-group-hdr { letter-spacing: 0; }
  html[lang="en"] .drawer-hdr .micro-act { white-space: normal; line-height: 1.3; max-width: 142px; }
  html[lang="en"] .setting-info, html[lang="en"] .kv-item { overflow-wrap: anywhere; }
  html[lang="en"] .setting-info { min-width: 0; }
  html[lang="en"] .pipeline-bar, .composer-footer { flex-wrap: wrap; }
  html[lang="en"] .composer-footer { row-gap: 6px; }
  @media (max-width: 1190px) {
    .seg-ctrl.palette-seg { display:none; }
  }
  @media (max-width: 740px) {
    .ws-header { padding-inline: 10px; gap: 6px; }
    .ws-header .ws-title-group .pill-badge, .ws-header [data-act="open-settings"] span { display:none; }
    .ws-header [data-act="open-settings"] { padding-inline: 8px; }
    .drawer-body { padding: 12px; }
  }
</style>
</head>
<body data-palette="deepseek">
  <div class="app-shell" id="appShell">
    <aside class="sidebar" id="sidebarPane"></aside>
    <div class="workspace-wrap">
      <div class="workspace">
        <header class="ws-header" id="wsHeader"></header>
        <div id="subnavMount"></div>
        <main class="canvas-scroll" id="mainScroll"></main>
        <div class="composer-dock hidden" id="composerDock">
          <div class="composer-capsule">
            <div id="meshChips" style="display:flex;gap:6px;flex-wrap:wrap"></div>
            <div id="composerReadiness" hidden style="margin-bottom:6px;padding:6px 10px;border-radius:8px;background:rgba(245,158,11,0.1);border:1px solid rgba(245,158,11,0.28);font-size:11.5px;color:var(--warn)"></div>
            <textarea class="composer-textarea" id="composerInput" rows="2" placeholder="以指挥官身份向当前会话成员下达指令…（Enter 发送，Shift + Enter 换行）"></textarea>
            <div id="runtimeComposer" hidden></div>
            <div class="composer-footer">
              <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
                <label class="target-select-wrap">
                  <span style="color:var(--text-3)" data-ui-label="发送至">发送至</span>
                  <select id="recipientSelect"></select>
                </label>
                <button class="micro-act hidden" id="mountRefBtn" data-folder="reference" data-ui-label="@ 目录">@ 目录</button>
                <button class="micro-act" data-act="file-add" title="支持图片、PDF、文件、ZIP，合计 12 MiB" data-ui-title="支持图片、PDF、文件、ZIP，合计 12 MiB" data-ui-label="＋ 附件">＋ 附件</button>
              </div>
              <button class="send-pill-btn" data-act="send-message" id="sendMsgBtn"></button>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>

  <div class="drawer-scrim" id="drawerScrim" data-act="close-settings"></div>
  <aside class="settings-drawer" id="settingsDrawer" aria-hidden="true"></aside>
  <div class="toast-pill" id="toastPill"></div>

<script>
const IC = {
  prism: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/></svg>',
  sidebar: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="3"/><line x1="9" y1="3" x2="9" y2="21"/></svg>',
  plus: '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>',
  settings: '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>',
  chat: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
  sparkles: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z"/></svg>',
  shield: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>',
  diff: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M20 4 8.12 15.88"/><circle cx="18" cy="18" r="3"/><path d="M14.47 14.48 20 20"/></svg>',
  search: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>',
  send: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>',
  check: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>',
  copy: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
  archive: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="21 8 21 21 3 21 3 8"/><rect x="1" y="3" width="22" height="5"/><line x1="10" y1="12" x2="14" y2="12"/></svg>',
  restore: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/></svg>',
  clean: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/></svg>',
  arrowRight: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="5" y1="12" x2="19" y2="12"/><polyline points="12 5 19 12 12 19"/></svg>',
  reply: '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 17 4 12 9 7"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/></svg>',
  close: '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
  refresh: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/></svg>',
  terminal: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>',
  chevDown: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>',
  chevUp: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><polyline points="18 15 12 9 6 15"/></svg>',
  userGlyph: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>',
  agyGlyph: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3 4 20h4.5l3.5-8 3.5 8H20L12 3z"/><circle cx="12" cy="18" r="1.5"/></svg>',
  dshGlyph: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12c2.5-4 6.5-6 11-6 4 0 7 2 9 6-2 4-5 6-9 6-4.5 0-8.5-2-11-6z"/><circle cx="15" cy="11" r="1.5"/></svg>',
  codexGlyph: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>'
};

applyLanguage();

/* ==========================================================================
   Persistent Preferences & Live Bus State
   ========================================================================== */
const PREF_KEY = "harness_auto_prefs_v1";
const PALETTE_KEY = "harness_ui_palette_v1";

function loadMissionPrefs() {
  try { return JSON.parse(localStorage.getItem(PREF_KEY) || "{}"); }
  catch (_) { return {}; }
}
function saveMissionPrefs(map) {
  try { localStorage.setItem(PREF_KEY, JSON.stringify(map)); }
  catch (_) {}
}

let missionPrefs = loadMissionPrefs();
let autoStepGuard = {};

const S = {
  palette: (function() { try { return localStorage.getItem(PALETTE_KEY) || "deepseek"; } catch (_) { return "deepseek"; } })(),
  sidebarCollapsed: false,
  initialized: false,
  mode: "new_mission",         // "mission" | "thread" | "new_mission" | "new_agent"
  missionId: null,
  threadId: null,
  missionTab: "dialogue",      // "dialogue" | "proposals" | "charter" | "diff"
  showArchived: false,
  agentFilter: "all",
  searchQuery: "",
  expandAll: false,
  expandedMap: {},
  expandedProp: {},
  highlightMsgId: null,
  settingsOpen: false,
  settingsTab: "connect",      // "connect" | "topology" | "audit"
  showEnvForm: false,
  showUndetectedAgents: false,
  connectingTarget: null,
  envDraft: null,
  newMission: {
    title: "", goal: "", scope: "", accept: "", paths: "", workdir: "",
    parts: [],
    includeReview: true,
    lead: "antigravity",
    dispatch: "interactive"
  },
  newAgent: { id: "", name: "", color: "#f97316", transport: "mcp_stdio", role: null },
  createdAgentResult: null,
  charterDraftByMission: {},
  diffCacheByMission: {},
  trackQuery: "",
  trackResult: null,
  recoveryReport: null
};

let overviewData = {
  bus: { total_messages: 0, total_threads: 0 },
  agents: [],
  all_known_agents: [],
  discovered_agents: [],
  agent_auto_sync: {},
  presence: {},
  integrations: {},
  missions: [],
  threads: [],
  config: { bridge_root: "", codex_exe: "" }
};
let agentsById = {};
let activeMissionDetail = null;
let activeThreadDetail = null;

let lastSidebarHash = "";
let lastHeaderHash = "";
let lastSubnavHash = "";
let lastMainHash = "";
let lastDrawerHash = "";
let lastRecipientSig = "";
let isComposingIME = false;

const ESC_MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, function(c) { return ESC_MAP[c]; });
}

function fmtTime(ts) {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleTimeString(uiLanguage, { hour12: false });
}

function actorOf(id) {
  if (id === "user") {
    return { id: "user", name: uiLabel("指挥官 (User)"), role: uiLabel("人类决策总控"), color: "#f59e0b", grad: "linear-gradient(135deg, #f59e0b, #ea580c)", glyph: IC.userGlyph };
  }
  if (id === "broadcast") {
    return { id: "broadcast", name: uiLabel("全员广播"), role: uiLabel("Mesh 全节点"), color: "#38bdf8", grad: "linear-gradient(135deg, #0ea5e9, #38bdf8)", glyph: IC.prism };
  }
  var ag = agentsById[id];
  var c = /^#[0-9a-f]{6}$/i.test(ag?.color || "") ? ag.color : (id === "antigravity" ? "#4d6bfe" : id === "dsh" ? "#10b981" : id === "codex" ? "#8b5cf6" : "#64748b");
  var glyph = id === "antigravity" ? IC.agyGlyph : id === "dsh" ? IC.dshGlyph : id === "codex" ? IC.codexGlyph : IC.prism;
  return {
    id: id,
    name: ag?.display_name || id,
    role: ag?.default_role || uiLabel("协作智能体"),
    color: c,
    grad: "linear-gradient(135deg, " + c + ", " + c + "cc)",
    glyph: glyph
  };
}

function emblemHTML(id, sizeCls) {
  var a = actorOf(id);
  return '<span class="ag-emblem ' + (sizeCls || "") + '" style="background:' + a.grad + '">' + a.glyph + '</span>';
}

function toast(msg, isErr) {
  var el = document.getElementById("toastPill");
  var col = isErr ? "var(--danger)" : "var(--ok)";
  el.innerHTML = '<span style="color:' + col + ';display:inline-flex">' + IC.check + '</span><span>' + esc(uiNotice(msg)) + '</span>';
  el.classList.add("show");
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(function() { el.classList.remove("show"); }, 2500);
}

function copyTextRaw(text, label) {
  if (navigator.clipboard) {
    navigator.clipboard.writeText(text).then(function() {
      toast(label || uiLabel("已复制到剪贴板"));
    }).catch(function() { toast(label || uiLabel("已复制")); });
  } else {
    toast(label || uiLabel("已复制"));
  }
}

/* ==========================================================================
   Safe Rich Markdown & Code Block Renderer
   ========================================================================== */
const FENCE = String.fromCharCode(96, 96, 96);

function formatInline(text) {
  var safe = esc(text);
  safe = safe.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  safe = safe.replace(/`([^`]+)`/g, '<code class="ic">$1</code>');
  return safe;
}

function renderTextSegment(seg) {
  var blocks = seg.split(/\n{2,}/).filter(function(b) { return b.trim(); });
  return blocks.map(function(block) {
    var lines = block.split("\n");
    if (lines.length === 1 && /^#{1,4}\s+/.test(lines[0])) {
      return "<h4>" + formatInline(lines[0].replace(/^#{1,4}\s+/, "")) + "</h4>";
    }
    if (lines.every(function(l) { return /^\s*[-*]\s+/.test(l) || !l.trim(); })) {
      var items = lines.filter(function(l) { return l.trim(); }).map(function(l) {
        return "<li>" + formatInline(l.replace(/^\s*[-*]\s+/, "")) + "</li>";
      }).join("");
      return "<ul>" + items + "</ul>";
    }
    return "<p>" + lines.map(function(l) {
      if (/^#{1,4}\s+/.test(l)) return "<strong>" + formatInline(l.replace(/^#{1,4}\s+/, "")) + "</strong>";
      return formatInline(l);
    }).join("<br/>") + "</p>";
  }).join("");
}

function renderMarkdown(raw) {
  var src = String(raw || "");
  var parts = [];
  var idx = 0;
  while (true) {
    var open = src.indexOf(FENCE, idx);
    if (open < 0) { parts.push({ type: "text", content: src.slice(idx) }); break; }
    if (open > idx) parts.push({ type: "text", content: src.slice(idx, open) });
    var close = src.indexOf(FENCE, open + 3);
    if (close < 0) { parts.push({ type: "text", content: src.slice(open) }); break; }
    var inside = src.slice(open + 3, close);
    var firstNl = inside.indexOf("\n");
    var lang = "code";
    var codeBody = inside;
    if (firstNl >= 0) {
      var maybeLang = inside.slice(0, firstNl).trim();
      if (/^[a-zA-Z0-9_+-]{1,18}$/.test(maybeLang)) lang = maybeLang;
      codeBody = inside.slice(firstNl + 1);
    }
    codeBody = codeBody.replace(/^\n+|\n+$/g, "");
    parts.push({ type: "code", lang: lang.toUpperCase(), content: codeBody });
    idx = close + 3;
  }

  return parts.map(function(p) {
    if (p.type === "code") {
      var enc = encodeURIComponent(p.content);
      return '<div class="code-block">' +
        '<div class="code-hdr"><span>' + esc(p.lang) + '</span>' +
        '<button class="micro-act" data-act="copy-raw" data-val="' + enc + '">' + IC.copy + uiLabel(" 复制代码") + '</button></div>' +
        '<pre>' + esc(p.content) + '</pre></div>';
    }
    return renderTextSegment(p.content);
  }).join("");
}

/* ==========================================================================
   Frontend Automated Mission Pipeline Coordinator (Zero Backend Modification)
   ========================================================================== */
function getMissionPref(mid) {
  return missionPrefs[mid] || { auto: false, includeReview: true, lead: "antigravity", dispatchMode: "interactive", candidatePaths: "" };
}

function setMissionPref(mid, patch) {
  var cur = getMissionPref(mid);
  missionPrefs[mid] = Object.assign({}, cur, patch);
  saveMissionPrefs(missionPrefs);
}

function pauseAutoAdvance(mid, guardKey) {
  delete autoStepGuard[guardKey];
  setMissionPref(mid,{auto:false});
  toast(uiLabel("自动流转未获确认，已暂停。请核实当前阶段，再决定是否继续。"), true);
}

async function autoAdvanceMissionIfNeeded(detail) {
  if (!detail || !detail.mission) return;
  var m = detail.mission;
  var mid = m.mission_id;
  var pref = missionPrefs[mid];
  if (!pref || !pref.auto) return;
  if ((detail.jobs||[]).some(j=>j.overflow && j.phase===(m.status==="proposals_ready"?"proposal":"review"))){
    setMissionPref(mid,{auto:false});
    return;
  }

  var st = m.status;
  var guardKey = mid + ":" + st;
  if (autoStepGuard[guardKey]) return;

  if (st === "proposals_ready") {
    autoStepGuard[guardKey] = true;
    if (pref.includeReview !== false && (m.participants || []).length > 1) {
      try {
        var rResp = await fetch("/api/missions/" + encodeURIComponent(mid) + "/review", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ dispatch_mode: pref.dispatchMode || "interactive" })
        });
        if (rResp.ok) {
          toast(uiLabel("各方方案已就绪，已自动启动交叉互评审阅"));
        } else {
          pauseAutoAdvance(mid,guardKey);
        }
      } catch (_) {
        pauseAutoAdvance(mid,guardKey);
      }
    } else {
      await executeAutoCharterApprove(m, pref, true, guardKey);
    }
  } else if (st === "ready_to_approve") {
    autoStepGuard[guardKey] = true;
    await executeAutoCharterApprove(m, pref, false, guardKey);
  }
}

async function executeAutoCharterApprove(m, pref, skippedReview, guardKey) {
  var mid = m.mission_id;
  var parts = (m.participants && m.participants.length) ? m.participants : overviewData.agents.map(function(a) { return a.agent_id; });
  var chosenLead = (pref.lead && parts.indexOf(pref.lead) >= 0) ? pref.lead : (parts.indexOf("antigravity") >= 0 ? "antigravity" : parts[0]);
  if (String(pref.candidatePaths || m.brief?.candidate_write_paths || "").trim() || m.brief?.mounts?.some(row=>row.mode==="RW")) {
    setMissionPref(mid,{auto:false});
    toast(uiLabel("候选写入范围需要在章程中手动确认"));
    return;
  }
  var members = parts.map(function(ag) {
    return {
      agent: ag,
      role: uiLabel(actorOf(ag).role),
      allowed_write_paths: []
    };
  });
  var noteStr = skippedReview
    ? uiLabel("自动流水线签发（已按任务书设定省去交叉互评审阅环节）")
    : uiLabel("自动流水线签发（并行方案与交叉互评已全部完成）");
  try {
    var aResp = await fetch("/api/missions/" + encodeURIComponent(mid) + "/approve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lead: chosenLead, members: members, notes: noteStr })
    });
    if (aResp.ok) {
      toast(skippedReview ? uiLabel("方案已收齐（省去互评），已自动签发章程进入智能体对话") : uiLabel("交叉互评完成，已自动定稿章程进入智能体对话"));
      if (S.missionId === mid) S.missionTab = "dialogue";
    } else {
      pauseAutoAdvance(mid,guardKey);
    }
  } catch (_) {
    pauseAutoAdvance(mid,guardKey);
  }
}

/* ==========================================================================
   Sidebar, Header & Sub-Navigation Renderers
   ========================================================================== */
const MISSION_STATUS_MAP = {
  draft: ["草稿", ""],
  proposing: ["自动出方案中", "accent"],
  proposal_failed: ["方案失败", "warn"],
  review_failed: ["互评失败", "warn"],
  proposals_ready: ["方案已就绪", "ok"],
  reviewing: ["交叉互评中", "warn"],
  ready_to_approve: ["待定稿签发", "accent"],
  executing: ["对话执行中", "ok"],
  cancelled: ["已取消", ""],
  resolved: ["已结项", ""]
};

function renderSidebar() {
  var mList = overviewData.missions || [];
  var mItems = mList.length ? mList.map(function(ms) {
    var active = S.mode === "mission" && S.missionId === ms.mission_id;
    var stInfo = MISSION_STATUS_MAP[ms.status] || [ms.status, ""];
    var dotCls = ms.status === "executing" ? "executing" : (ms.status === "resolved" ? "resolved" : "reviewing");
    var subLead = ms.lead ? ("Lead " + actorOf(ms.lead).name) : ms.mission_id;
    return '<button class="nav-item ' + (active ? "active" : "") + '" data-act="select-mission" data-val="' + esc(ms.mission_id) + '">' +
      '<span class="status-dot ' + dotCls + '"></span>' +
      '<span class="nav-item-body">' +
        '<span class="nav-item-title">' + esc(ms.title) + '</span>' +
        '<span class="nav-item-sub">' + esc(uiLabel(stInfo[0])) + ' · ' + esc(subLead) + '</span>' +
      '</span>' +
    '</button>';
  }).join("") : '<div class="empty-box" style="padding:16px 10px;font-size:12px">' + uiLabel("暂无协作任务书") + '</div>';

  var tList = overviewData.threads || [];
  var tItems = tList.length ? tList.map(function(t) {
    var active = S.mode === "thread" && S.threadId === t.thread_id;
    var isArch = t.status === "archived";
    return '<div class="nav-item ' + (active ? "active" : "") + '" data-act="select-thread" data-val="' + esc(t.thread_id) + '" style="cursor:pointer">' +
      '<span style="color:var(--text-3);display:inline-flex">' + IC.chat + '</span>' +
      '<span class="nav-item-body">' +
        '<span class="nav-item-title">' + esc(t.title) + '</span>' +
        '<span class="nav-item-sub">' + esc(t.thread_id) + ' · ' + uiCount(t.message_count || 0, " 条消息", "message") + '</span>' +
      '</span>' +
      '<button class="hover-act" title="' + (isArch ? uiLabel("恢复至活跃列表") : uiLabel("归档隐藏")) + '" data-act="toggle-archive" data-val="' + esc(t.thread_id) + '" data-arch="' + (isArch ? "0" : "1") + '">' +
        (isArch ? IC.restore : IC.archive) +
      '</button>' +
    '</div>';
  }).join("") : '<div class="empty-box" style="padding:16px 10px;font-size:12px">' + (S.showArchived ? uiLabel("暂无已归档线程") : uiLabel("暂无活跃线程")) + '</div>';

  var ags = overviewData.agents || [];
  var disc = overviewData.discovered_agents || [];
  var detCnt = disc.filter(function(d) { return d.detected; }).length;
  var onlineCnt = ags.filter(function(a) {
    if (overviewData.agent_auto_sync?.[a.agent_id]) return agentSyncListening(a.agent_id);
    var st = overviewData.presence?.[a.agent_id]?.status || "offline";
    return st === "listening" || st === "online";
  }).length;
  var dots = ags.map(function(a) { return '<i style="background:' + esc(a.color || "#4d6bfe") + '"></i>'; }).join("");

  return '<div class="brand-row">' +
      '<div class="brand-id">' +
        '<span class="brand-mark">' + IC.prism + '</span>' +
        '<div class="brand-text"><strong>AI Harness</strong><span>Mesh Console</span></div>' +
      '</div>' +
      '<button class="icon-btn" title="' + uiLabel("收起侧边栏") + '" data-act="toggle-sidebar">' + IC.sidebar + '</button>' +
    '</div>' +
    '<button class="new-mission-cta" data-act="open-new-mission">' + IC.plus + '<span>' + uiLabel("新建协作任务书") + '</span></button>' +
    '<button class="nav-item ' + (S.mode === "agent_hub" ? "active" : "") + '" style="margin:6px 0 2px;border:1px solid var(--border-default)" data-act="open-agent-hub">' +
      '<span style="color:var(--accent);display:inline-flex">' + IC.sparkles + '</span>' +
      '<span class="nav-item-body">' +
        '<span class="nav-item-title">' + uiLabel("本机智能体接入中心") + '</span>' +
        '<span class="nav-item-sub">' + uiLabel("已入网 ") + ags.length + uiLabel(" / 本机已识别 ") + detCnt + '</span>' +
      '</span>' +
    '</button>' +
    '<div class="nav-scroll">' +
      '<div class="nav-group">' +
        '<div class="nav-group-hdr"><span>' + uiLabel("任务中心 (MISSIONS)") + '</span><span class="mono">' + mList.length + '</span></div>' +
        mItems +
      '</div>' +
      '<div class="nav-group">' +
        '<div class="nav-group-hdr">' +
          '<span>' + uiLabel("网状线程 (") + tList.length + ')</span>' +
          '<div class="nav-group-actions">' +
            '<button class="mini-pill ' + (!S.showArchived ? "on" : "") + '" data-act="set-arch-view" data-val="0">' + uiLabel("活跃") + '</button>' +
            '<button class="mini-pill ' + (S.showArchived ? "on" : "") + '" data-act="set-arch-view" data-val="1">' + uiLabel("已归档") + '</button>' +
            '<button class="icon-btn" style="width:22px;height:22px" title="' + uiLabel("一键归档非任务测试线程") + '" data-act="archive-tests">' + IC.clean + '</button>' +
          '</div>' +
        '</div>' +
        tItems +
      '</div>' +
    '</div>' +
    '<div class="sidebar-footer">' +
      '<button class="mesh-pill" data-act="open-settings">' +
        '<span class="avatar-stack">' + dots + '</span>' +
        '<span>' + onlineCnt + '/' + ags.length + uiLabel(" 节点在线 · 总消息 ") + (overviewData.bus?.total_messages || 0) + '</span>' +
      '</button>' +
      '<button class="icon-btn" style="width:34px;height:34px;border:1px solid var(--border-subtle);background:var(--surface-1)" title="' + uiLabel("设置与运行态") + '" data-act="open-settings">' +
        IC.settings +
      '</button>' +
    '</div>';
}

function renderHeader() {
  var expandBtn = S.sidebarCollapsed
    ? '<button class="icon-btn" title="' + uiLabel("展开侧边栏") + '" data-act="toggle-sidebar">' + IC.sidebar + '</button>'
    : '';

  var titleHTML = "";
  if (S.mode === "mission" && activeMissionDetail?.mission) {
    var m = activeMissionDetail.mission;
    var stInfo = MISSION_STATUS_MAP[m.status] || [m.status, ""];
    titleHTML = '<span class="ws-title">' + esc(m.title) + '</span>' +
      '<span class="pill-badge ' + stInfo[1] + '">' + esc(uiLabel(stInfo[0])) + '</span>' +
      (m.lead ? '<span class="pill-badge accent">Lead · ' + esc(actorOf(m.lead).name) + '</span>' : '');
  } else if (S.mode === "thread" && activeThreadDetail?.thread) {
    var th = activeThreadDetail.thread;
    titleHTML = '<span class="ws-title">' + esc(th.title) + '</span><span class="pill-badge mono">' + esc(th.thread_id) + '</span>';
  } else if (S.mode === "new_mission") {
    titleHTML = '<span class="ws-title">' + uiLabel("新建多智能体协作任务书") + '</span><span class="pill-badge accent">' + uiLabel("第 2 步 · 按任务二次编队") + '</span>';
  } else if (S.mode === "agent_hub") {
    titleHTML = '<span class="ws-title">' + uiLabel("本机智能体自动识别与入网总闸") + '</span><span class="pill-badge ok">' + uiLabel("第 1 步 · 开启接入即入网") + '</span>';
  } else if (S.mode === "new_agent") {
    titleHTML = '<span class="ws-title">' + uiLabel("自定义接入其他智能体") + '</span>';
  } else {
    titleHTML = '<span class="ws-title">' + uiLabel("AI Harness 多智能体协作总台") + '</span>';
  }

  var palettes = [
    ["deepseek", uiLabel("深海暗夜")],
    ["obsidian", uiLabel("曜石纯黑")],
    ["porcelain", uiLabel("极简白昼")]
  ].map(function(p) {
    return '<button class="seg-btn ' + (S.palette === p[0] ? "on" : "") + '" data-act="set-palette" data-val="' + p[0] + '">' + p[1] + '</button>';
  }).join("");

  return '<div class="ws-title-group">' + expandBtn + titleHTML + '</div>' +
    '<div class="ws-actions">' +
      '<div class="seg-ctrl palette-seg">' + palettes + '</div>' +
      languageOptions(true) +
      '<button class="btn sm" data-act="open-settings" aria-label="' + uiLabel("设置与运行态") + '">' + IC.settings + '<span>' + uiLabel("设置与运行态") + '</span></button>' +
    '</div>';
}

function renderSubnav() {
  if (S.mode !== "mission" || !activeMissionDetail?.mission) return "";
  var m = activeMissionDetail.mission;
  var msgCnt = (activeMissionDetail.messages || []).length;
  var pCnt = (activeMissionDetail.proposals || []).length;
  var rCnt = (activeMissionDetail.reviews || []).length;
  var tabs = [
    { id: "dialogue", label: uiLabel("智能体对话"), icon: IC.chat, cnt: msgCnt },
    { id: "proposals", label: uiLabel("方案与互评"), icon: IC.sparkles, cnt: pCnt + "/" + rCnt },
    { id: "charter", label: uiLabel("配队与章程"), icon: IC.shield, cnt: m.charter ? uiLabel("已签发") : null },
    { id: "diff", label: uiLabel("代码变更审阅"), icon: IC.diff, cnt: null }
  ];
  return '<div class="subnav-bar"><div class="subnav-inner">' +
    tabs.map(function(tb) {
      return '<button class="subtab ' + (S.missionTab === tb.id ? "on" : "") + '" data-act="set-mission-tab" data-val="' + tb.id + '">' +
        tb.icon + '<span>' + tb.label + '</span>' +
        (tb.cnt !== null ? '<span class="subtab-cnt">' + esc(tb.cnt) + '</span>' : '') +
      '</button>';
    }).join("") +
  '</div></div>';
}

/* ==========================================================================
   Pipeline Stepper & Dialogue View
   ========================================================================== */
function renderPipelineBanner(detail) {
  if (!detail || !detail.mission) return "";
  var m = detail.mission;
  var pref = getMissionPref(m.mission_id);
  var incRev = pref.includeReview !== false;
  var st = m.status;
  var pCnt = (detail.proposals || []).length;
  var rCnt = (detail.reviews || []).length;

  // Map mission status to numeric stage
  var failedPhase = {proposal_failed:"proposal", review_failed:"review", proposing:"proposal", reviewing:"review"}[st];
  if(st==="resolved" || st==="cancelled")
    return '<div class="pipeline-bar"><strong>'+(st==="resolved"?uiLabel("已验收结项"):uiLabel("已取消后续编排"))+'</strong><span>' + uiLabel("记录保留，已接单的宿主仍可能回传。") + '</span></div>';
  const button=(op,text,id="")=>'<button class="btn" data-act="mission-'+op+'" data-val="'+esc(id)+'">'+esc(text)+'</button>';
  const over=(detail.jobs||[]).filter(j=>j.overflow).map(j=>esc(j.agent)+" "+esc(j.overflow)).join("、");
  const cancel=(over?'<span class="pill-badge warn">' + uiLabel("超字数 · ")+over+uiLabel(" · 请人工核对") + '</span>':"")+button("cancel",uiLabel("取消任务"));
  const controls=(detail.jobs||[]).filter(j=>j.phase===failedPhase && ["failed","awaiting_reply"].includes(j.status)).map(j=>{
    const choices=(overviewData.agents||[]).filter(a=>!m.participants.includes(a.agent_id));
    const errLbl=j.error_classification?.label?uiLabel(j.error_classification.label)+" · ":"";
    const status=j.status==="failed"?(errLbl+(uiNotice(j.error)||uiLabel("执行失败"))):j.stalled?uiLabel("长时间无回复"):j.slow?uiLabel("等待超时，请检查客户端"):j.delivery==="read"?uiLabel("已接单"):uiLabel("待接单");
    const timing=j.timing?'<span class="mono" style="font-size:10.5px;color:var(--text-3)">'+uiLabel("耗时 · 排队 ")+j.timing.queue_seconds+'s'+uiLabel(" · 总计 ")+j.timing.total_seconds+'s</span>':"";
    return '<div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px"><strong>'+esc(actorOf(j.agent).name)+'</strong><span>'+esc(status)+'</span>'+timing+
      (j.status==="failed"||j.stalled?'<button class="btn" data-act="retry-job" data-val="'+esc(j.job_id)+'">' + uiLabel("重试") + '</button>':"")+
      (m.participants.length>1?button("skip",uiLabel("跳过"),j.job_id):"")+
      (choices.length?button("replace",uiLabel("替换成员"),j.job_id):"")+'</div>';
  }).join("");
  if(controls) return '<div class="pipeline-bar">'+controls+cancel+'</div>';
  var stage = st === "draft" || st === "proposing" ? 1 :
              st === "proposals_ready" ? (incRev ? 2 : 3) :
              st === "reviewing" ? 2 :
              st === "ready_to_approve" ? 3 : 4;

  var skippedReview = !incRev || (stage >= 4 && rCnt === 0 && pCnt > 0 && pref.includeReview === false);

  var steps = [
    { label: uiLabel("下发任务书"), state: "done" },
    { label: uiLabel("并行出方案 (") + pCnt + ")", state: stage === 1 ? "active" : (stage > 1 ? "done" : "pending") },
    skippedReview
      ? { label: uiLabel("交叉互评 (已省去)"), state: "skipped" }
      : { label: uiLabel("交叉互评审阅 (") + rCnt + ")", state: stage === 2 ? "active" : (stage > 2 ? "done" : "pending") },
    { label: uiLabel("确认配队章程"), state: stage === 3 ? "active" : (stage > 3 ? "done" : "pending") },
    { label: uiLabel("智能体对话协作"), state: stage >= 4 ? (st === "resolved" ? "done" : "active") : "pending" }
  ];

  var stepsHTML = steps.map(function(s, idx) {
    var icon = s.state === "done" ? IC.check : (s.state === "active" ? '<span class="pulse-dot"></span>' : '');
    var sep = idx < steps.length - 1 ? '<span class="pipe-sep">' + IC.arrowRight + '</span>' : '';
    return '<span class="pipe-step ' + s.state + '">' + icon + '<span>' + esc(s.label) + '</span></span>' + sep;
  }).join("");

  var rightCtrl = "";
  if (stage < 4) {
    rightCtrl = '<div style="display:flex;align-items:center;gap:6px">' +
      '<button class="mini-pill ' + (pref.auto ? "on" : "") + '" data-act="toggle-mission-auto" data-val="' + esc(m.mission_id) + '">' +
        (pref.auto ? uiLabel("⚡ 全自动流转: 开") : uiLabel("手动分步确认")) +
      '</button>' +
      '<button class="micro-act" data-act="set-mission-tab" data-val="charter">' + uiLabel("手动调整章程") + '</button>' +
    '</div>';
  } else {
    rightCtrl = '<div style="display:flex;align-items:center;gap:6px">' +
      '<span class="pill-badge ok">' + IC.check + uiLabel(" 章程已生效") + '</span>' +
      (S.missionTab === "dialogue"
        ? '<button class="micro-act" data-act="set-mission-tab" data-val="proposals">' + uiLabel("查看方案归档") + '</button>'
        : '<button class="micro-act" data-act="set-mission-tab" data-val="dialogue">' + uiLabel("进入对话流") + '</button>') +
    '</div>';
  }

  if(st==="executing"){
    const lead=detail.handoff;
    if(detail.receipt_id)rightCtrl+='<span class="pill-badge">' + uiLabel("收到回复 · 请核实结果") + '</span>'+button("resolve",uiLabel("验收结项"));
    else if(lead?.failed)rightCtrl+='<span style="color:var(--warn);overflow-wrap:anywhere">'+esc(uiNotice(lead.error)||uiLabel("主责派单失败"))+'</span>'+button("retry-handoff",uiLabel("重试主责"),lead.message_id);
    else rightCtrl+='<span class="pill-badge">'+(lead?.delivery==="read"?uiLabel("主责已读，等待回执"):uiLabel("等待主责接单"))+'</span>';
  }
  rightCtrl+=cancel;
  return '<div class="pipeline-bar"><div class="pipe-steps">' + stepsHTML + '</div>' + rightCtrl + '</div>';
}

function msgMatches(m) {
  if (S.agentFilter === "guidance" && m.kind !== "guidance") return false;
  if (S.agentFilter !== "all" && S.agentFilter !== "guidance") {
    if (m.sender !== S.agentFilter && m.recipient !== S.agentFilter) return false;
  }
  if (S.searchQuery.trim()) {
    var q = S.searchQuery.trim().toLowerCase();
    var hay = ((m.subject || "") + "\n" + (m.body || "") + "\n" + m.sender + "\n" + m.recipient).toLowerCase();
    if (hay.indexOf(q) < 0) return false;
  }
  return true;
}

function renderDialogueView(messages, bannerHTML, liveStreams) {
  var allMsgs = messages || [];
  var activeStreams = Array.isArray(liveStreams) ? liveStreams : [];
  var seqById = {};
  allMsgs.forEach(function(m) { seqById[m.message_id] = m.seq; });

  var filterDefs = [
    { id: "all", label: uiLabel("全部对话"), dot: null, cnt: allMsgs.length },
    { id: "user", label: uiLabel("指挥官"), dot: "#f59e0b", cnt: allMsgs.filter(function(m) { return m.sender === "user" || m.recipient === "user"; }).length }
  ];
  (overviewData.agents || []).forEach(function(ag) {
    filterDefs.push({
      id: ag.agent_id,
      label: ag.display_name,
      dot: ag.color,
      cnt: allMsgs.filter(function(m) { return m.sender === ag.agent_id || m.recipient === ag.agent_id; }).length
    });
  });
  filterDefs.push({
    id: "guidance",
    label: uiLabel("人工指导"),
    dot: "#38bdf8",
    cnt: allMsgs.filter(function(m) { return m.kind === "guidance"; }).length
  });

  var pillsHTML = filterDefs.map(function(f) {
    var dot = f.dot ? '<span style="width:7px;height:7px;border-radius:50%;background:' + esc(f.dot) + '"></span>' : '';
    return '<button class="fpill ' + (S.agentFilter === f.id ? "on" : "") + '" data-act="set-filter" data-val="' + esc(f.id) + '">' +
      dot + '<span>' + esc(f.label) + '</span><span class="cnt">' + f.cnt + '</span>' +
    '</button>';
  }).join("");

  var rows = [];
  allMsgs.forEach(function(m) {
    if (!msgMatches(m)) return;
    var sender = actorOf(m.sender);
    var rcpt = actorOf(m.recipient);
    var bodyStr = String(m.body || "");
    var lineCnt = bodyStr.split("\n").length;
    var isLong = bodyStr.length > 420 || lineCnt > 12;
    var isCollapsed = isLong && !S.expandAll && !S.expandedMap[m.message_id];

    const delivery={unread:uiLabel("待接单"),claimed:uiLabel("接单中"),read:uiLabel("已读"),failed:uiLabel("执行失败"),replied:uiLabel("已回复"),withdrawn:uiLabel("已撤回")};
    var kindLabel = m.directive_status ? uiLabel("补充指令 · ")+esc(delivery[m.directive_status]||uiLabel("状态未知")) :
                    m.kind === "guidance" ? uiLabel("端内人工指导") :
                    m.kind === "proposal" ? uiLabel("任务提案") :
                    m.kind === "task_request" ? uiLabel("任务分派") :
                    m.kind === "review" ? uiLabel("交叉审计") :
                    m.kind === "handoff" ? uiLabel("章程交接") :
                    m.kind === "status" ? uiLabel("状态同步") :
                    m.kind === "reply" ? uiLabel("执行回复") : esc(m.kind || "message");

    var cardCls = "turn-card" +
      (m.sender === "user" ? " is-user" : "") +
      (m.kind === "guidance" ? " is-guidance" : "") +
      (S.highlightMsgId === m.message_id ? " is-highlighted" : "");

    var refBtn = "";
    if (m.in_reply_to) {
      var refSeq = seqById[m.in_reply_to];
      var refLabel = refSeq ? (uiLabel("回复 #") + String(refSeq).padStart(2, "0")) : ("↩ " + m.in_reply_to.slice(0, 10));
      refBtn = '<button class="reply-jump" data-act="jump-msg" data-val="' + esc(m.in_reply_to) + '">' + IC.reply + '<span>' + esc(refLabel) + '</span></button>';
    }

    var verifyBtn = m.review_status === "verified"
      ? '<span class="micro-act verified">' + IC.check + uiLabel(" 已核验") + '</span>'
      : '<button class="micro-act" data-act="verify-msg" data-val="' + esc(m.message_id) + '">' + IC.check + uiLabel(" 核验") + '</button>';

    rows.push(
      '<div class="turn-row" id="turn-msg-' + esc(m.message_id) + '">' +
        emblemHTML(m.sender) +
        '<div class="' + cardCls + '" style="--turn-color:' + esc(sender.color) + '">' +
          '<div class="turn-hdr">' +
            '<div class="turn-who">' +
              '<span class="sender-name" style="color:' + esc(sender.color) + '">' + esc(sender.name) + '</span>' +
              '<span class="role-chip">' + esc(uiLabel(sender.role)) + '</span>' +
              '<span class="route-arrow">' + IC.arrowRight + '</span>' +
              '<span class="rcpt-pill" style="color:' + esc(rcpt.color) + ';border-color:' + esc(rcpt.color) + '44">@ ' + esc(rcpt.name) + '</span>' +
              '<span class="pill-badge">' + kindLabel + '</span>' +
              refBtn +
            '</div>' +
            '<div class="turn-meta-right">' +
              '<span>#' + String(m.seq).padStart(2, "0") + '</span>' +
              '<span>' + esc(fmtTime(m.created_at)) + '</span>' +
              (m.directive_status==="unread"?'<button class="micro-act" data-act="withdraw-directive" data-val="'+esc(m.message_id)+'">' + uiLabel("撤回") + '</button>':"") + verifyBtn +
              '<button class="micro-act" data-act="copy-raw" data-val="' + encodeURIComponent(bodyStr) + '">' + IC.copy + uiLabel(" 复制") + '</button>' +
            '</div>' +
          '</div>' +
          (m.subject ? '<div class="turn-subject">' + esc(m.subject) + '</div>' : '') +
          '<div class="fold-wrap ' + (isCollapsed ? "collapsed" : "") + '">' +
            '<div class="md-body">' + renderMarkdown(bodyStr) + '</div>' +
          '</div>' +
          (isLong && !S.expandAll ? (
            '<div class="fold-btn-bar"><button class="fold-toggle" data-act="toggle-fold" data-val="' + esc(m.message_id) + '">' +
              (isCollapsed ? (IC.chevDown + uiLabel(" 展开完整对话（共 ") + lineCnt + uiLabel(" 行）")) : (IC.chevUp + uiLabel(" 收起对话长文"))) +
            '</button></div>'
          ) : '') +
          '<div class="turn-foot-hash">' +
            '<span>id=' + esc(m.message_id) + ' · sha256=' + esc((m.input_fingerprint || "").slice(0, 12)) + '… · hop=' + (m.hop_depth ?? 0) + '</span>' +
          '</div>' +
        '</div>' +
      '</div>'
    );
  });

  activeStreams.forEach(function(ls) {
    if (S.agentFilter === "guidance") return;
    if (S.agentFilter !== "all" && ls.agent_id !== S.agentFilter) return;
    var sActor = actorOf(ls.agent_id);
    var sBody = String(ls.body || "");
    var sNote = String(uiNotice(ls.status_note) || uiLabel("正在实时流式同步…"));
    var waiting = ls.phase === "waiting";
    var refChip = "";
    if (ls.in_reply_to && seqById[ls.in_reply_to]) {
      refChip = '<span class="reply-jump">' + IC.reply + '<span>' + uiLabel("回复 #") + String(seqById[ls.in_reply_to]).padStart(2, "0") + '</span></span>';
    }
    rows.push(
      '<div class="turn-row" id="turn-stream-' + esc(ls.agent_id) + '">' +
        emblemHTML(ls.agent_id) +
        '<div class="turn-card' + (waiting ? '' : ' is-streaming') + '" style="--turn-color:' + esc(sActor.color) + '">' +
          '<div class="turn-hdr">' +
            '<div class="turn-who">' +
              '<span class="sender-name" style="color:' + esc(sActor.color) + '">' + esc(sActor.name) + '</span>' +
              (waiting ? '<span class="pill-badge">' + uiLabel("等待原会话") + '</span>' : '<span class="pill-badge ok"><span class="pulse-dot" style="margin-right:5px"></span>' + uiLabel("⚡ 实时流式生成中") + '</span>') +
              refChip +
            '</div>' +
            '<div class="turn-meta-right"><span>' + esc(sNote) + '</span></div>' +
          '</div>' +
          (sBody
            ? '<div class="md-body">' + renderMarkdown(sBody) + '<span class="stream-cursor"></span></div>'
            : waiting ? '' : '<div style="font-size:12.5px;color:var(--text-2);padding:4px 0">' + esc(sNote) + '<span class="stream-cursor"></span></div>') +
        '</div>' +
      '</div>'
    );
  });

  var streamHTML = rows.length
    ? '<div class="dialogue-stream">' + rows.join("") + '</div>'
    : '<div class="empty-box">' + (allMsgs.length ? uiLabel("当前筛选或搜索条件下暂无匹配消息") : uiLabel("暂无对话记录，可在下方指挥舱直接发送指令")) + '</div>';

  return '<div class="container">' +
    (bannerHTML || "") +
    '<div class="chat-controls">' +
      '<div class="filter-pills">' + pillsHTML + '</div>' +
      '<div style="display:flex;align-items:center;gap:8px">' +
        '<div class="search-box">' + IC.search +
          '<input type="text" id="chatSearchInput" data-bind="search" placeholder="' + uiLabel("搜索对话内容或代码...") + '" value="' + esc(S.searchQuery) + '" />' +
        '</div>' +
        '<button class="btn sm" data-act="toggle-expand-all">' + (S.expandAll ? uiLabel("折叠长文") : uiLabel("展开全部")) + '</button>' +
      '</div>' +
    '</div>' +
    streamHTML +
  '</div>';
}

/* ==========================================================================
   Proposals, Charter, Diff & Onboarding Views
   ========================================================================== */
function renderProposalsView(detail) {
  var m = detail.mission;
  var proposals = detail.proposals || [];
  var reviews = detail.reviews || [];
  var jobs = detail.jobs || [];
  var hasRunning = jobs.some(j=>["running","queued","awaiting_reply"].includes(j.status));
  var pref = getMissionPref(m.mission_id);
  var curDisp = pref.dispatchMode || "interactive";

  var propCards = proposals.length ? proposals.map(function(p) {
    var a = actorOf(p.sender);
    var open = !!S.expandedProp[p.message_id];
    var bodyStr = String(p.body || "");
    var isLong = bodyStr.length > 360 || bodyStr.split("\n").length > 10;
    return '<div class="surface-card" style="display:flex;flex-direction:column;gap:10px">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;gap:10px">' +
        '<div style="display:flex;align-items:center;gap:10px">' +
          emblemHTML(p.sender, "sm") +
          '<div><div style="font-weight:650;font-size:13.5px">' + esc(a.name) + '</div>' +
          '<div style="font-size:11px;color:var(--text-3)" class="mono">' + esc(fmtTime(p.created_at)) + ' · ' + esc(p.message_id) + '</div></div>' +
        '</div>' +
        '<span class="pill-badge">' + uiLabel("阶段 1 · 原方案") + '</span>' +
      '</div>' +
      '<div class="fold-wrap ' + (isLong && !open ? "collapsed" : "") + '">' +
        '<div class="md-body">' + renderMarkdown(bodyStr) + '</div>' +
      '</div>' +
      (isLong ? (
        '<div style="margin-top:auto;padding-top:4px">' +
          '<button class="micro-act" data-act="toggle-prop" data-val="' + esc(p.message_id) + '">' +
            (open ? (IC.chevUp + uiLabel(" 收起完整方案")) : (IC.chevDown + uiLabel(" 展开完整原方案"))) +
          '</button>' +
        '</div>'
      ) : '') +
    '</div>';
  }).join("") : '<div class="empty-box">' + uiLabel("等待在线智能体接单并回传独立方案提案…") + '</div>';

  var revCards = reviews.length ? reviews.map(function(r) {
    var a = actorOf(r.sender);
    var open = !!S.expandedProp[r.message_id];
    var bodyStr = String(r.body || "");
    var isLong = bodyStr.length > 360 || bodyStr.split("\n").length > 10;
    return '<div class="surface-card" style="display:flex;flex-direction:column;gap:10px">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px">' +
        '<div style="display:flex;align-items:center;gap:9px">' +
          emblemHTML(r.sender, "sm") +
          '<strong style="font-size:13px">' + esc(a.name) + '</strong>' +
          '<span class="pill-badge">' + uiLabel("阶段 2 · 交叉互评") + '</span>' +
        '</div>' +
        '<span class="mono" style="font-size:11px;color:var(--text-3)">' + esc(fmtTime(r.created_at)) + '</span>' +
      '</div>' +
      '<div class="fold-wrap ' + (isLong && !open ? "collapsed" : "") + '">' +
        '<div class="md-body">' + renderMarkdown(bodyStr) + '</div>' +
      '</div>' +
      (isLong ? (
        '<div><button class="micro-act" data-act="toggle-prop" data-val="' + esc(r.message_id) + '">' +
          (open ? (IC.chevUp + uiLabel(" 收起互评")) : (IC.chevDown + uiLabel(" 展开完整互评意见"))) +
        '</button></div>'
      ) : '') +
    '</div>';
  }).join("") : '<div class="empty-box">' + (pref.includeReview === false ? uiLabel("本任务已设定省去交叉互评环节，方案就绪后直接进入智能体对话") : uiLabel("收集方案后将自动（或可手动点击上方按钮）启动交叉互评")) + '</div>';

  var liveStreams = detail.live_streams || [];
  var livePropCards = (m.status === "proposing" ? liveStreams : []).map(function(ls) {
    var a = actorOf(ls.agent_id);
    var bStr = String(ls.body || "");
    return '<div class="surface-card" style="display:flex;flex-direction:column;gap:10px;border-color:var(--accent-ring)">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;gap:10px">' +
        '<div style="display:flex;align-items:center;gap:10px">' +
          emblemHTML(ls.agent_id, "sm") +
          '<div><div style="font-weight:650;font-size:13.5px">' + esc(a.name) + '</div>' +
          '<div style="font-size:11px;color:var(--accent)" class="mono">' + esc(uiNotice(ls.status_note) || uiLabel("正在流式撰写方案…")) + '</div></div>' +
        '</div>' +
        '<span class="pill-badge ok">' + uiLabel("⚡ 实时流式撰写中") + '</span>' +
      '</div>' +
      '<div class="md-body">' + (bStr ? renderMarkdown(bStr) : '<span style="color:var(--text-3)">' + uiLabel("正在组织方案结构…") + '</span>') + '<span class="stream-cursor"></span></div>' +
    '</div>';
  }).join("");

  var liveRevCards = (m.status === "reviewing" ? liveStreams : []).map(function(ls) {
    var a = actorOf(ls.agent_id);
    var bStr = String(ls.body || "");
    return '<div class="surface-card" style="display:flex;flex-direction:column;gap:10px;border-color:var(--accent-ring)">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px">' +
        '<div style="display:flex;align-items:center;gap:9px">' +
          emblemHTML(ls.agent_id, "sm") +
          '<strong style="font-size:13px">' + esc(a.name) + '</strong>' +
          '<span class="pill-badge ok">' + uiLabel("⚡ 实时流式点评中") + '</span>' +
        '</div>' +
        '<span class="mono" style="font-size:11px;color:var(--accent)">' + esc(uiNotice(ls.status_note) || uiLabel("流式审阅中…")) + '</span>' +
      '</div>' +
      '<div class="md-body">' + (bStr ? renderMarkdown(bStr) : '<span style="color:var(--text-3)">' + uiLabel("正在交叉核对方案…") + '</span>') + '<span class="stream-cursor"></span></div>' +
    '</div>';
  }).join("");

  var propGridBody = (!proposals.length && livePropCards) ? livePropCards : (livePropCards + propCards);
  var revGridBody = (!reviews.length && liveRevCards) ? liveRevCards : (liveRevCards + revCards);

  return '<div class="container">' +
    renderPipelineBanner(detail) +
    '<div class="surface-card">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px">' +
        '<div>' +
          '<div style="font-size:11px;font-family:var(--font-mono);color:var(--text-3)">MISSION BRIEF · ' + esc(m.mission_id) + '</div>' +
          '<div style="font-size:16px;font-weight:650;margin-top:2px">' + esc(m.title) + '</div>' +
        '</div>' +
        '<div style="display:flex;align-items:center;flex-wrap:wrap;gap:8px">' +
          '<div class="seg-ctrl">' +
            '<button class="seg-btn ' + (curDisp === "interactive" ? "on" : "") + '" data-act="set-mission-disp" data-val="interactive">' + uiLabel("端内流式") + '</button>' +
            '<button class="seg-btn ' + (curDisp === "headless" ? "on" : "") + '" data-act="set-mission-disp" data-val="headless">' + uiLabel("后台无头") + '</button>' +
          '</div>' +
          '<button class="btn sm" ' + ((m.status !== "draft" || hasRunning) ? "disabled" : "") + ' data-act="trigger-propose">' + IC.sparkles + '<span>' + uiLabel("征集方案") + '</span></button>' +
          '<button class="btn sm" ' + ((m.status !== "proposals_ready" || hasRunning || !proposals.length || pref.auto) ? "disabled" : "") + ' data-act="trigger-review">' + uiLabel("交叉互评") + '</button>' +
          '<button class="btn primary sm" data-act="set-mission-tab" data-val="dialogue">' + IC.chat + '<span>' + uiLabel("进入智能体对话 (") + (detail.messages || []).length + ')</span></button>' +
        '</div>' +
      '</div>' +
      '<div class="brief-grid">' +
        '<div><div class="brief-col-lbl">' + uiLabel("核心目标 (Goal)") + '</div><div class="brief-col-val">' + esc(m.brief?.goal || "—") + '</div></div>' +
        '<div><div class="brief-col-lbl">' + uiLabel("范围与上下文 (Scope)") + '</div><div class="brief-col-val">' + esc(m.brief?.scope || "—") + '</div></div>' +
        '<div><div class="brief-col-lbl">' + uiLabel("验收标准 (Acceptance)") + '</div><div class="brief-col-val">' + esc(m.brief?.acceptance || "—") + '</div></div>' +
      '</div>' +
    '</div>' +
    '<div>' +
      '<div class="section-title-row"><div class="section-title">' + IC.sparkles + '<span>' + uiLabel("原方案并排归档 (") + proposals.length + ')</span></div></div>' +
      '<div class="grid-2">' + propGridBody + '</div>' +
    '</div>' +
    '<div>' +
      '<div class="section-title-row"><div class="section-title">' + IC.shield + '<span>' + uiLabel("交叉互评点评 (") + reviews.length + ')</span></div></div>' +
      '<div class="grid-2">' + revGridBody + '</div>' +
    '</div>' +
  '</div>';
}

function getCharterDraft(detail) {
  var m = detail.mission;
  var mid = m.mission_id;
  const sig=JSON.stringify([m.participants,m.charter||null]);
  if (S.charterDraftByMission[mid]?.sig !== sig) {
    var ch = m.charter;
    var memberMap = {};
    if (ch && Array.isArray(ch.members)) {
      ch.members.forEach(function(x) { memberMap[x.agent] = x; });
    }
    var requestedLead = m.lead || getMissionPref(mid).lead;
    var lead = ch ? ch.lead : (m.participants.includes(requestedLead) ? requestedLead : m.participants[0]);
    var members = (m.participants || []).map(function(id) {
      var a=agentsById[id] || {agent_id:id,default_role:actorOf(id).role};
      var ex = memberMap[id];
      return {
        agent: a.agent_id,
        on: ch ? !!ex : true,
        role: ex ? ex.role : null,
        defaultRole: a.default_role || "",
        paths: ex ? (ex.allowed_write_paths || []).join("\n") : ""
      };
    });
    S.charterDraftByMission[mid] = {
      sig,
      lead: lead,
      notes: ch?.notes || "",
      members: members
    };
  }
  return S.charterDraftByMission[mid];
}

function canSubmitCharter(m) {
  return m && ["draft","proposals_ready","ready_to_approve","executing"].includes(m.status)
    && (!getMissionPref(m.mission_id).auto || ["draft","executing"].includes(m.status));
}

function renderCharterView(detail) {
  var m = detail.mission;
  var ch = m.charter;
  var draft = getCharterDraft(detail);

  var cards = draft.members.map(function(mem, idx) {
    var a = actorOf(mem.agent);
    var isLead = draft.lead === mem.agent;
    return '<div class="member-card ' + (isLead ? "is-lead" : "") + '">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px">' +
        '<div style="display:flex;align-items:center;gap:10px">' +
          '<input type="checkbox" ' + (mem.on ? "checked" : "") + ' data-act="toggle-charter-mem" data-val="' + idx + '" />' +
          emblemHTML(mem.agent, "sm") +
          '<strong>' + esc(a.name) + '</strong>' +
          (mem.paths.trim() ? '<span class="pill-badge warn">' + uiLabel("可写白名单") + '</span>' : '<span class="pill-badge">' + uiLabel("章程只读") + '</span>') +
        '</div>' +
        '<button class="mini-pill ' + (isLead ? "on" : "") + '" data-act="set-charter-lead" data-val="' + esc(mem.agent) + '">' +
          (isLead ? uiLabel("★ 当前主导 (Lead)") : uiLabel("设为主导 Lead")) +
        '</button>' +
      '</div>' +
      '<div class="form-grid">' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("成员分工职责") + '</span>' +
          '<input type="text" class="modern-input" data-bind="charter-role" data-idx="' + idx + '" value="' + esc(mem.role ?? uiLabel(mem.defaultRole)) + '" />' +
        '</label>' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("允许修改路径（每行一个，留空 = 只读）") + '</span>' +
          '<textarea class="modern-input mono" style="min-height:58px" data-bind="charter-paths" data-idx="' + idx + '" placeholder="' + uiLabel("留空 = read-only") + '">' + esc(mem.paths) + '</textarea>' +
          charterMounts(m,idx) +
        '</label>' +
      '</div>' +
    '</div>';
  }).join("");

  return '<div class="container">' +
    (ch ? (
      '<div class="surface-card" style="border-color:rgba(16,185,129,0.3)">' +
        '<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px">' +
          '<div style="display:flex;align-items:center;gap:8px"><span class="pill-badge ok">' + IC.check + uiLabel(" 章程已生效") + '</span><span class="mono" style="font-size:12px;color:var(--text-2)">Lead: ' + esc(ch.lead) + '</span></div>' +
          '<button class="btn sm" data-act="copy-raw" data-val="' + encodeURIComponent(ch.kickoff_prompt || "") + '">' + IC.copy + '<span>' + uiLabel("一键复制开工指令") + '</span></button>' +
        '</div>' +
        '<div class="code-block" style="margin:0"><pre>' + esc(ch.kickoff_prompt || "") + '</pre></div>' +
      '</div>'
    ) : '') +
    '<div style="display:flex;flex-direction:column;gap:12px">' + cards + '</div>' +
    '<div class="surface-card">' +
      '<label class="field-box"><span class="field-lbl">' + uiLabel("指挥官补充章程说明（可选）") + '</span>' +
        '<input type="text" class="modern-input" data-bind="charter-notes" value="' + esc(draft.notes) + '" placeholder="' + uiLabel("补充全局安全红线或写入约定...") + '" />' +
      '</label>' +
      '<div style="margin-top:14px;display:flex;justify-content:flex-end">' +
        '<button class="btn primary" data-act="submit-charter" '+(canSubmitCharter(m)?"":"disabled")+'>' + IC.shield +
        '<span>' + (canSubmitCharter(m) ? (ch?uiLabel("确认并更新章程"):uiLabel("确认配队并签发章程")) :
          (["resolved","cancelled"].includes(m.status)?uiLabel("任务已结束"):uiLabel("等待当前阶段完成"))) + '</span></button>' +
      '</div>' +
    '</div>' +
  '</div>';
}

function renderDiffView(detail) {
  var m = detail.mission;
  var mid = m.mission_id;
  var candidatePaths = [];
  if (m.brief?.workdir) candidatePaths.push(m.brief.workdir);
  (m.brief?.mounts||[]).forEach(row=>{if(!candidatePaths.includes(row.path))candidatePaths.push(row.path);});
  if (m.charter && Array.isArray(m.charter.members)) {
    m.charter.members.forEach(function(mem) {
      (mem.allowed_write_paths || []).forEach(function(wp) {
        if (wp && candidatePaths.indexOf(wp) < 0) candidatePaths.push(wp);
      });
    });
  }
  if (m.brief?.candidate_write_paths) {
    String(m.brief.candidate_write_paths).split(/\r?\n/).forEach(function(line) {
      var t = line.trim();
      if (t && candidatePaths.indexOf(t) < 0) candidatePaths.push(t);
    });
  }

  var cached = S.diffCacheByMission[mid] || { target: candidatePaths[0] || "", res: null };
  var diffRes = cached.res;

  var quickChips = candidatePaths.map(function(p) {
    return '<button class="mini-pill on" data-act="quick-diff" data-val="' + esc(p) + '">' + esc(p) + '</button>';
  }).join(" ");

  var bodyHTML = "";
  if (!diffRes) {
    bodyHTML = '<div class="empty-box">' + uiLabel("输入或选择 Git 仓库路径后点击「刷新 Git Diff」，即可只读审阅未提交变更并校验章程写入边界") + '</div>';
  } else if (!diffRes.ok) {
    bodyHTML = '<div class="surface-card" style="border-color:rgba(245,158,11,0.35);color:var(--warn)">' + esc(uiNotice(diffRes.error) || uiLabel("无法读取 Git Diff")) + '</div>';
  } else {
    var outBanner = (diffRes.out_of_scope_files && diffRes.out_of_scope_files.length)
      ? '<div class="alert-banner"><div><strong>' + uiLabel("检测到章程授权范围外的文件改动：") + '</strong><div class="mono" style="margin-top:6px">' +
          diffRes.out_of_scope_files.map(esc).join("<br/>") + '</div></div></div>'
      : '';

    var diffLines = String(diffRes.diff_text || "").split("\n").map(function(line) {
      var cls = line.indexOf("@@") === 0 ? "hunk" : (line.charAt(0) === "+" && line.slice(0, 3) !== "+++" ? "add" : (line.charAt(0) === "-" && line.slice(0, 3) !== "---" ? "del" : ""));
      return '<div class="diff-line ' + cls + '">' + esc(line) + '</div>';
    }).join("");

    bodyHTML = outBanner +
      '<div class="surface-card">' +
        '<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px">' +
          '<strong>' + uiLabel("仓库根目录：") + esc(diffRes.repo_root) + '</strong>' +
          '<span class="pill-badge ' + (diffRes.changed_files.length ? "warn" : "ok") + '">' + uiCount(diffRes.changed_files.length, " 个未提交变更", "pending change") + '</span>' +
        '</div>' +
        (diffRes.changed_files.length
          ? '<div class="code-block" style="margin:0 0 10px"><pre>' + esc(diffRes.changed_files.map(function(f) { return f.code + " " + f.file; }).join("\n")) + '</pre></div>'
          : '<div class="mono" style="color:var(--text-3);font-size:12px">' + uiLabel("工作区干净，暂无未提交改动。") + '</div>') +
        (diffRes.diff_stat ? '<div class="mono" style="font-size:11.5px;color:var(--text-2)">' + esc(diffRes.diff_stat) + '</div>' : '') +
      '</div>' +
      (diffRes.diff_text ? '<div class="diff-viewer"><div class="code-hdr"><span>UNIFIED GIT DIFF</span><span>Read-Only Scope Guard</span></div><div class="diff-scroll">' + diffLines + '</div></div>' : '');
  }

  return '<div class="container">' +
    '<div class="surface-card">' +
      '<div style="display:flex;gap:8px;flex-wrap:wrap">' +
        '<input type="text" class="modern-input mono" id="diffPathInput" style="flex:1" data-bind="diff-target" value="' + esc(cached.target) + '" placeholder="' + uiLabel("输入 Git 仓库或工作目录路径") + '" />' +
        '<button class="btn primary" data-act="load-diff">' + IC.refresh + '<span>' + uiLabel("刷新 Git Diff") + '</span></button>' +
      '</div>' +
      (quickChips ? '<div style="margin-top:10px;display:flex;align-items:center;gap:6px;flex-wrap:wrap"><span style="font-size:11.5px;color:var(--text-3)">' + uiLabel("快捷路径：") + '</span>' + quickChips + '</div>' : '') +
    '</div>' +
    bodyHTML +
  '</div>';
}

function renderAgentAutoSync(agent, busy, thread="") {
  var sync = overviewData.agent_auto_sync?.[agent.agent_id];
  let controls = integrationNote(agent,busy) + runtimeRow(agent.agent_id,"",thread);
  if(agent.agent_id==="antigravity" && agent.connected && overviewData.agy_model){
    const agy=overviewData.agy_model;
    const {model,history,dispatch,catalog,catalog_note,trace}=agy;
    const catIds=(catalog||[]).map(x=>x.raw_id||x.model).filter(Boolean);
    const ids=[...new Set([model,...catIds,...history].filter(Boolean))];
    const nameById={};
    (catalog||[]).forEach(x=>{ if(x.raw_id) nameById[x.raw_id]=x.name||x.raw_id; });
    const mismatchHTML=trace?.mismatch?'<span style="color:var(--warn)">'+esc(uiLabel("模型不一致提示")+' · '+(trace.mismatch_note||""))+'</span>':"";
    controls+='<div class="sync-row"><div class="setting-info"><strong>' + uiLabel("派发模型") + '</strong>'+
      '<select class="modern-input" data-agy-model aria-label="' + uiLabel("反重力派发模型") + '">'+
      '<option value="">' + uiLabel("宿主默认") + '</option>'+ids.map(id=>'<option value="'+esc(id)+'" '+(model===id?'selected':'')+'>'+esc(nameById[id]||id)+'</option>').join("")+
      '<option value="*">' + uiLabel("输入其他模型 ID…") + '</option></select>'+
      '<span>' + esc(uiNotice(catalog_note||"")) + (history[0]?(" · "+uiLabel("最近回读 · ")+esc(history[0])):"") + '</span>'+mismatchHTML+'</div>'+
      '<button class="btn" data-act="agy-dispatch" '+(busy?"disabled":"")+'>' + uiLabel("主动派发 · ")+(dispatch?uiLabel("开"):uiLabel("关"))+'</button></div>';
  }
  if (!sync) return controls;
  var status = { on: uiLabel("已开启"), off: uiLabel("已暂停"), partial: uiLabel("部分开启") }[sync.state];
  return controls + '<div class="sync-row">' +
    '<div class="setting-info"><strong>' + uiLabel("自动同步 · ") + status + '</strong><span>' + esc(uiLabel(sync.detail)) + '</span></div>' +
    '<button class="ios-switch ' + (sync.enabled ? "on" : sync.state === "partial" ? "partial" : "") +
    '" type="button" aria-pressed="' + (sync.state === "partial" ? "mixed" : String(sync.enabled)) +
    '" aria-label="' + esc(agent.display_name) + uiLabel(" 自动同步") + '" ' + (busy ? "disabled" : "") +
    ' data-act="toggle-agent-auto-sync" data-val="' + esc(agent.agent_id) + '"></button>' +
  '</div>';
}

function agentSyncListening(agentId) {
  var sync = overviewData.agent_auto_sync?.[agentId];
  if (!sync?.listening) return false;
  var presence = overviewData.presence?.[agentId]?.status;
  return presence === "listening" || presence === "online";
}

function renderAgentHubView() {
  var disc = overviewData.discovered_agents || [];
  var detectedList = disc.filter(function(d) { return d.detected || d.connected; });
  var undetectedList = disc.filter(function(d) { return !d.detected && !d.connected; });
  var activeList = overviewData.agents || [];
  var catalogIds = disc.map(function(d) { return d.agent_id; });
  var customAgents = activeList.filter(function(a) { return catalogIds.indexOf(a.agent_id) < 0; });

  function renderCatalogCard(d) {
    var busy = S.connectingTarget === d.agent_id || S.connectingTarget === "all";
    var sync = overviewData.agent_auto_sync?.[d.agent_id];
    var profStr = (d.connected_profiles && d.connected_profiles.length) ? (" [" + d.connected_profiles.join(", ") + "]") : "";

    var stateBadge = d.connected
      ? '<span class="pill-badge ok">' + uiLabel("● 已挂载") + esc(profStr) + '</span>'
      : (d.detected ? '<span class="pill-badge">' + uiLabel("○ 本机已识别 · 未开启") + '</span>' : '<span class="pill-badge" style="opacity:0.65">' + uiLabel("未在本机探测到") + '</span>');

    var liveBadge = "";
    if (d.connected) {
      var rBadge = readinessBadge(d.agent_id);
      if (rBadge) {
        liveBadge = rBadge;
      } else if (agentSyncListening(d.agent_id)) {
        liveBadge = '<span style="font-size:11px;color:var(--ok)">' + uiLabel("近期监听在线") + '</span>';
      } else if (sync?.listening) {
        liveBadge = '<span style="font-size:11px;color:var(--warn)">' + uiLabel("等待客户端监听") + '</span>';
      } else {
        liveBadge = '<button class="micro-act" data-act="copy-bind" data-val="' + esc(d.agent_id) + '">' + IC.copy + uiLabel(" 复制端内值守指令") + '</button>';
      }
    }

    return '<div class="member-card ' + (d.connected ? "is-lead" : "") + '" style="gap:10px;padding:14px 16px">' +
      '<div style="display:flex;align-items:flex-start;justify-content:space-between;gap:10px">' +
        '<div style="display:flex;align-items:center;gap:10px;min-width:0">' +
          emblemHTML(d.agent_id) +
          '<div style="min-width:0">' +
            '<div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap">' +
              '<strong style="font-size:14px">' + esc(d.display_name) + '</strong>' +
              '<span class="role-chip">' + esc(uiLabel(d.capability_tag) || uiLabel("MCP 协同")) + '</span>' +
            '</div>' +
            '<div class="mono" style="font-size:11px;color:var(--text-3);margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="' + esc(d.detected_path) + '">' +
              esc(d.detected ? (uiLabel("探测源: ") + d.detected_path) : (uiLabel("默认配置: ") + d.target_config)) +
            '</div>' +
          '</div>' +
        '</div>' +
        '<button class="ios-switch ' + (d.connected ? "on" : "") + '" ' + (busy ? "disabled" : "") +
          ' title="' + (d.connected ? uiLabel("关闭接入并退网还原原配置") : uiLabel("开启接入并自动注册入网")) + '"' +
          ' data-act="toggle-integration" data-target="' + esc(d.agent_id) + '" data-connect="' + (d.connected ? "0" : "1") + '"></button>' +
      '</div>' +
      '<div style="font-size:12px;color:var(--text-2)">' + uiLabel("默认职责定位：") + esc(uiLabel(d.default_role) || uiLabel("协作智能体")) + '</div>' +
      '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding-top:4px;border-top:1px solid var(--border-subtle)">' +
        stateBadge +
        (busy ? '<span style="font-size:11.5px;color:var(--accent)">' + uiLabel("正在写入配置…") + '</span>' : liveBadge) +
      '</div>' +
      renderAgentAutoSync(d, busy) +
    '</div>';
  }

  var detGrid = detectedList.length
    ? '<div class="form-grid">' + detectedList.map(renderCatalogCard).join("") + '</div>'
    : '<div class="empty-box">' + uiLabel("暂未在默认路径扫描到常见 Agent 工具，可点击右上角「路径与环境配置」或「+ 自定义节点」手动添加") + '</div>';

  var customSection = customAgents.length ? (
    '<div style="margin-top:18px">' +
      '<div style="font-size:13px;font-weight:650;margin-bottom:10px;color:var(--text-2)">' + uiLabel("自定义已入网智能体 (") + customAgents.length + ')</div>' +
      '<div class="kv-list">' + customAgents.map(function(ca) {
        return '<div class="kv-item">' +
          '<div style="display:flex;align-items:center;gap:9px">' + emblemHTML(ca.agent_id, "sm") +
            '<div><strong>' + esc(ca.display_name) + '</strong> <span class="mono" style="font-size:11px;color:var(--text-3)">(' + esc(ca.agent_id) + ')</span></div>' +
          '</div>' +
          '<div style="display:flex;gap:6px">' +
            '<button class="micro-act" data-act="copy-bind" data-val="' + esc(ca.agent_id) + '">' + IC.copy + uiLabel(" 唤醒词") + '</button>' +
            '<button class="micro-act" style="color:var(--danger)" data-act="remove-agent" data-val="' + esc(ca.agent_id) + '">' + uiLabel("移除退网") + '</button>' +
          '</div>' +
        '</div>';
      }).join("") + '</div>' +
    '</div>'
  ) : '';

  var undetSection = undetectedList.length ? (
    '<div style="margin-top:18px">' +
      '<button class="btn sm" data-act="toggle-undetected">' +
        (S.showUndetectedAgents ? IC.chevUp : IC.chevDown) +
        '<span>' + (S.showUndetectedAgents ? uiLabel("收起本机暂未安装的生态工具") : (uiLabel("查看其他支持自动识别的 Agent 工具 (") + undetectedList.length + ")")) + '</span>' +
      '</button>' +
      (S.showUndetectedAgents ? '<div class="form-grid" style="margin-top:12px;opacity:0.82">' + undetectedList.map(renderCatalogCard).join("") + '</div>' : '') +
    '</div>'
  ) : '';

  return '<div class="container">' +
    '<div class="surface-card" style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:14px">' +
      '<div style="max-width:650px">' +
        '<div style="font-size:16px;font-weight:650">' + uiLabel("第 1 步 · 本机 Agent 自动识别与一键入网") + '</div>' +
        '<div style="font-size:12.5px;color:var(--text-2);margin-top:4px;line-height:1.55">' +
          uiLabel("已自动扫描本机配置特征识别出 ") + '<strong>' + detectedList.length + '</strong>' + uiLabel(" 款 AI 智能体工具，当前已开启入网 ") + '<strong>' + activeList.length + '</strong>' + uiLabel(" 款。") +
          uiLabel("开启右侧开关即无损挂载 ") + '<span class="mono">harness_bridge</span>' + uiLabel(" 并自动加入协同网（关闭即原样还原退网）；随后可在「新建协作任务书」中二次挑选每次任务的参战阵容。") +
        '</div>' +
      '</div>' +
      '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
        '<button class="btn" data-act="open-new-agent">' + uiLabel("+ 自定义节点") + '</button>' +
        '<button class="btn" data-act="toggle-integration" data-target="all" data-connect="1">' + uiLabel("⚡ 一键开启全部已识别") + '</button>' +
        '<button class="btn primary" data-act="open-new-mission">' + IC.send + '<span>' + uiLabel("下一步：新建任务并挑选编队") + '</span></button>' +
      '</div>' +
    '</div>' +
    '<div>' +
      '<div style="display:flex;align-items:center;justify-content:space-between;margin:4px 0 10px">' +
        '<span style="font-size:13px;font-weight:650;color:var(--text-2)">' + uiLabel("本机已自动识别的 Agent 工具 (") + detectedList.length + ')</span>' +
        '<span style="font-size:11.5px;color:var(--text-3)">' + uiLabel("开关开启 = 自动挂载 MCP/插件并入网 · 开关关闭 = 无损卸载并移出候选池") + '</span>' +
      '</div>' +
      detGrid +
      customSection +
      undetSection +
    '</div>' +
  '</div>';
}

function renderNewMissionForm() {
  var nm = S.newMission;
  var ags = overviewData.agents || [];
  var disc = overviewData.discovered_agents || [];
  var detCnt = disc.filter(function(d) { return d.detected; }).length;
  var validIds = ags.map(function(a) { return a.agent_id; });
  if (validIds.length) {
    nm.parts = nm.parts.filter(function(id) { return validIds.indexOf(id) >= 0; });
    if (!nm.parts.length) nm.parts = validIds.slice();
  } else {
    nm.parts = [];
  }
  if (nm.parts.length && nm.parts.indexOf(nm.lead) < 0) {
    nm.lead = nm.parts.indexOf("antigravity") >= 0 ? "antigravity" : nm.parts[0];
  }

  if (!ags.length) {
    return '<div class="container"><div class="surface-card" style="text-align:center;padding:38px 24px">' +
      '<div style="font-size:16px;font-weight:650;margin-bottom:8px">' + uiLabel("尚未开启任何入网智能体") + '</div>' +
      '<div style="font-size:13px;color:var(--text-2);margin-bottom:18px">' + uiLabel("本机已自动识别到 ") + '<strong>' + detCnt + '</strong>' + uiLabel(" 款 AI 智能体工具，请先开启你要接入的智能体开关，再回来挑选本次任务的执行编队。") + '</div>' +
      '<button class="btn primary" data-act="open-agent-hub">' + uiLabel("⚡ 前往「本机智能体接入中心」开启接入") + '</button>' +
    '</div></div>';
  }

  var checks = ags.map(function(a) {
    var on = nm.parts.indexOf(a.agent_id) >= 0;
    var r = overviewData.readiness?.[a.agent_id];
    var sync = overviewData.agent_auto_sync?.[a.agent_id];
    var ready = r ? (r.state === "ready" || r.state === "busy") : agentSyncListening(a.agent_id);
    var dotCol = ready ? "var(--ok)" : (r?.state === "needs_attention" ? "var(--danger)" : "var(--warn)");
    var modeTip = r ? (uiLabel(r.label) + " · " + uiNotice(r.reason)) : (!sync ? uiLabel("手动 MCP 接入") : ready ? uiLabel("监听已启用") : sync.listening ? uiLabel("等待客户端监听") : uiLabel("自动同步已暂停"));
    return '<button class="fpill ' + (on ? "on" : "") + '" data-act="toggle-nm-part" data-val="' + esc(a.agent_id) + '" title="' + esc(modeTip) + '">' +
      '<span style="width:7px;height:7px;border-radius:50%;background:' + dotCol + '"></span>' +
      '<span>' + esc(a.display_name) + (r && !r.can_auto_accept ? (" · " + uiLabel(r.label)) : (!sync ? uiLabel(" (需值守)") : "")) + '</span>' +
    '</button>';
  }).join("");

  var notAutoReady = nm.parts.filter(function(pid) {
    if (nm.dispatch === "headless" && (pid === "codex" || pid === "dsh")) return false;
    var r = overviewData.readiness?.[pid];
    if (r) return !r.can_auto_accept;
    if (overviewData.agent_auto_sync?.[pid]) return !agentSyncListening(pid);
    var pst = overviewData.presence?.[pid]?.status || "offline";
    return pst !== "listening" && pst !== "online";
  });
  var offlineWarnHTML = notAutoReady.length ? (
    '<div style="margin-top:12px;padding:10px 13px;border-radius:10px;background:rgba(245,158,11,0.1);border:1px solid rgba(245,158,11,0.3);font-size:12px;color:var(--warn);line-height:1.55">' +
      '<strong>' + uiLabel("派发前接单检查：") + '</strong>' +
      notAutoReady.map(function(pid) {
        var r = overviewData.readiness?.[pid];
        var label = r ? (uiLabel(r.label) + " — " + uiNotice(r.reason)) : uiLabel("等待客户端监听");
        return '<div><span class="mono">' + esc(actorOf(pid).name) + '</span>: ' + esc(label) + '</div>';
      }).join("") +
      '<div style="margin-top:4px;color:var(--text-2)">' + uiLabel("留言仍会入箱，可前往设置开启主动派发、换成员或由人工领取。") + '</div>' +
    '</div>'
  ) : '';

  var leadPills = nm.parts.map(function(pid) {
    var a = actorOf(pid);
    return '<button class="fpill ' + (nm.lead === pid ? "on" : "") + '" data-act="set-nm-lead" data-val="' + esc(pid) + '">' +
      '<span>' + esc(a.name) + (pid === "antigravity" ? uiLabel(" (推荐)") : "") + '</span>' +
    '</button>';
  }).join("");

  var flowPreview = nm.includeReview
    ? '<span class="pipe-step active">' + uiLabel("1. 下发任务书") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("2. 自动并行出方案") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("3. 自动交叉互评") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("4. 自动确认方案进入对话") + '</span>'
    : '<span class="pipe-step active">' + uiLabel("1. 下发任务书") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("2. 自动并行出方案") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step skipped">' + uiLabel("交叉互评 (已省去)") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("3. 直接定稿进入智能体对话") + '</span>';

  return '<div class="container">' +
    '<div class="surface-card">' +
      '<div style="margin-bottom:16px">' +
        '<div style="font-size:15.5px;font-weight:650">' + uiLabel("下发多智能体全自动协作任务书") + '</div>' +
        '<div style="font-size:12px;color:var(--text-3);margin-top:2px">' + uiLabel("下发后立即征集方案。可选自动互评和只读签发；指定候选写入路径后仍需人工签发。") + '</div>' +
      '</div>' +
      '<div class="form-grid">' +
        '<label class="field-box full"><span class="field-lbl">' + uiLabel("任务标题 *") + '</span>' +
          '<input type="text" class="modern-input" data-bind="nm" data-key="title" value="' + esc(nm.title) + '" placeholder="' + uiLabel("例如：重构核心鉴权模块并做跨模型交叉验证") + '" />' +
        '</label>' +
        '<label class="field-box full"><span class="field-lbl">' + uiLabel("核心目标与约束 *") + '</span>' +
          '<textarea class="modern-input" data-bind="nm" data-key="goal" placeholder="' + uiLabel("描述你想达成的最终目标与边界约束...") + '">' + esc(nm.goal) + '</textarea>' +
        '</label>' +
        '<div class="field-box full"><div><button type="button" class="btn sm" data-act="file-add">' + uiLabel("＋ 添加附件") + '</button> <small>' + uiLabel("可粘贴图片、拖放文件或 ZIP · 最多 6 个，共 12 MiB") + '</small></div><div>' + chips("new") + '</div></div>' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("范围与背景上下文（可选）") + '</span>' +
          '<textarea class="modern-input" style="min-height:62px" data-bind="nm" data-key="scope" placeholder="' + uiLabel("涉及的模块、技术栈或参考路径...") + '">' + esc(nm.scope) + '</textarea>' +
          '<label class="field-lbl" for="missionWorkdir">' + uiLabel("Git 工作区根目录（可选）") + '</label>' +
          '<input id="missionWorkdir" class="modern-input" data-bind="nm" data-key="workdir" value="' + esc(nm.workdir || "") + '" />' +
        '</label>' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("验收标准（可选）") + '</span>' +
          '<textarea class="modern-input" style="min-height:62px" data-bind="nm" data-key="accept" placeholder="' + uiLabel("例如：单测全绿、零后端回归...") + '">' + esc(nm.accept) + '</textarea>' +
        '</label>' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("每份提案与互评字数上限（可选）") + '</span>' +
          '<input type="number" class="modern-input" min="1" max="50000" data-bind="nm" data-key="limit" value="'+esc(nm.limit||"")+'" placeholder="' + uiLabel("超出时保留全文并提示人工确认") + '" />' +
        '</label>' +
        renderMountEditor() +
        '<label class="field-box full"><span class="field-lbl">' + uiLabel("候选允许写入路径（可选，每行一个；留空则全员默认章程只读）") + '</span>' +
          '<textarea class="modern-input mono" rows="2" style="min-height:54px" data-bind="nm" data-key="paths" placeholder="' + uiLabel("每行一个目录，留空只读") + '">' + esc(nm.paths) + '</textarea>' +
        '</label>' +
        '<div class="field-box full">' +
          '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">' +
            '<span class="field-lbl">' + uiLabel("本次任务参战编队（从已开启入网的 ") + ags.length + uiLabel(" 个智能体中二次勾选，已选 ") + nm.parts.length + uiLabel(" 个）") + '</span>' +
            '<button class="micro-act" data-act="open-agent-hub">' + uiLabel("⚡ 增减入网智能体 (本机已识别 ") + detCnt + uiLabel(" 个) →") + '</button>' +
          '</div>' +
          '<div class="filter-pills">' + checks + '</div>' +
          '<div style="display:grid;gap:8px;margin-top:8px">' + ags.filter(a=>nm.parts.includes(a.agent_id)).map(a=>runtimeRow(a.agent_id,a.display_name)).join("") + '</div>' +
        '</div>' +
        '<div class="field-box full"><span class="field-lbl">' + uiLabel("本次任务主导智能体 (Lead · 负责汇总拍板与章程主控)") + '</span><div class="filter-pills">' + leadPills + '</div></div>' +

        '<div class="field-box full" style="margin-top:4px">' +
          '<span class="field-lbl">' + uiLabel("交叉互评审阅环节（可选项开关）") + '</span>' +
          '<div class="opt-toggle-grid">' +
            '<button class="opt-card ' + (nm.includeReview ? "selected" : "") + '" data-act="set-nm-review" data-val="1">' +
              '<span class="opt-radio">' + (nm.includeReview ? IC.check : '') + '</span>' +
              '<div>' +
                '<div style="font-weight:600;font-size:13px;color:var(--text-1)">' + uiLabel("开启自动交叉互评（推荐复杂任务）") + '</div>' +
                '<div style="font-size:11.8px;color:var(--text-3);margin-top:2px">' + uiLabel("各方并行出完方案后，自动交叉审阅纠偏，完毕后自动定稿并进入智能体对话") + '</div>' +
              '</div>' +
            '</button>' +
            '<button class="opt-card ' + (!nm.includeReview ? "selected" : "") + '" data-act="set-nm-review" data-val="0">' +
              '<span class="opt-radio">' + (!nm.includeReview ? IC.check : '') + '</span>' +
              '<div>' +
                '<div style="font-weight:600;font-size:13px;color:var(--text-1)">' + uiLabel("省去互评审阅 · 快速直达对话") + '</div>' +
                '<div style="font-size:11.8px;color:var(--text-3);margin-top:2px">' + uiLabel("各方并行出完方案后跳过互评环节，直接自动确认配队并开启智能体对话协作") + '</div>' +
              '</div>' +
            '</button>' +
          '</div>' +
          '<div style="margin-top:10px;padding:10px 12px;border-radius:10px;background:var(--surface-sunken);border:1px solid var(--border-subtle);display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">' +
            '<div class="pipe-steps">' + flowPreview + '</div>' +
            '<div class="seg-ctrl">' +
              '<button class="seg-btn ' + (nm.dispatch === "interactive" ? "on" : "") + '" data-act="set-nm-dispatch" data-val="interactive">' + uiLabel("端内流式模式") + '</button>' +
              '<button class="seg-btn ' + (nm.dispatch === "headless" ? "on" : "") + '" data-act="set-nm-dispatch" data-val="headless">' + uiLabel("后台无头模式") + '</button>' +
            '</div>' +
          '</div>' +
        '</div>' +
      '</div>' +
      offlineWarnHTML +
      '<div style="margin-top:18px;display:flex;justify-content:flex-end;gap:8px">' +
        (overviewData.missions.length ? '<button class="btn" data-act="cancel-form">' + uiLabel("返回") + '</button>' : '') +
        '<button class="btn" data-act="toggle-nm-auto">' + (nm.manual ? uiLabel("手动分步确认") : uiLabel("全自动流转")) + '</button>' +
        '<button class="btn primary" data-act="submit-new-mission" '+(S.submitting?'disabled':'')+'>' + IC.send + '<span>' + uiLabel("下发任务书") + '</span></button>' +
      '</div>' +
    '</div>' +
  '</div>';
}

function renderNewAgentForm() {
  var na = S.newAgent;
  var res = S.createdAgentResult;
  var createdHTML = "";
  if (res && res.onboarding) {
    var httpLines = [res.onboarding.http_authorization].concat(Object.values(res.onboarding.http_mesh_endpoints || {})).filter(Boolean).join("\n");
    createdHTML = '<div class="surface-card" style="border-color:var(--accent-ring)">' +
      '<div style="font-weight:650;margin-bottom:12px;color:var(--ok)">' + uiLabel("已将 `") + esc(res.agent.display_name) + '` (' + esc(res.agent.agent_id) + uiLabel(") 注册入网，任选以下任一方式上线互通：") + '</div>' +
      '<div class="form-grid">' +
        '<div class="field-box full"><div class="field-lbl">' + uiLabel("方式 1 · MCP 标准客户端配置") + '</div>' +
          '<div class="code-block" style="margin:0"><div class="code-hdr"><span>MCP_CONFIG.JSON</span><button class="micro-act" data-act="copy-raw" data-val="' + encodeURIComponent(res.onboarding.mcp_config_json) + '">' + IC.copy + uiLabel(" 复制") + '</button></div><pre>' + esc(res.onboarding.mcp_config_json) + '</pre></div>' +
        '</div>' +
        '<div class="field-box"><div class="field-lbl">' + uiLabel("方式 2 · 原生流式 HTTP 插件端点") + '</div>' +
          '<div class="code-block" style="margin:0"><div class="code-hdr"><span>HTTP MESH</span><button class="micro-act" data-act="copy-raw" data-val="' + encodeURIComponent(httpLines) + '">' + IC.copy + uiLabel(" 复制") + '</button></div><pre>' + esc(httpLines) + '</pre></div>' +
        '</div>' +
        '<div class="field-box"><div class="field-lbl">' + uiLabel("方式 3 · 命令行零 Token 监听") + '</div>' +
          '<div class="code-block" style="margin:0"><div class="code-hdr"><span>CLI WATCH</span><button class="micro-act" data-act="copy-raw" data-val="' + encodeURIComponent(res.onboarding.cli_watch_cmd) + '">' + IC.copy + uiLabel(" 复制") + '</button></div><pre>' + esc(res.onboarding.cli_watch_cmd) + '</pre></div>' +
        '</div>' +
      '</div>' +
    '</div>';
  }

  return '<div class="container">' +
    '<div class="surface-card">' +
      '<div style="margin-bottom:14px">' +
        '<div style="font-size:15.5px;font-weight:650">' + uiLabel("注册新智能体节点入网") + '</div>' +
        '<div style="font-size:12px;color:var(--text-3);margin-top:2px">' + uiLabel("支持接入 Claude Code、Cursor、Gemini CLI 或任意自定义 Agent 节点") + '</div>' +
      '</div>' +
      '<div class="form-grid">' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("智能体 ID（英文小写 slug）*") + '</span>' +
          '<input type="text" class="modern-input mono" data-bind="na" data-key="id" value="' + esc(na.id) + '" placeholder="claude-code" />' +
        '</label>' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("界面显示名称 *") + '</span>' +
          '<input type="text" class="modern-input" data-bind="na" data-key="name" value="' + esc(na.name) + '" placeholder="Claude Code" />' +
        '</label>' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("节点主题色") + '</span>' +
          '<input type="color" class="modern-input" style="height:38px;padding:4px" data-bind="na" data-key="color" value="' + esc(na.color) + '" />' +
        '</label>' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("接入协议类型") + '</span>' +
          '<select class="modern-input" data-bind="na" data-key="transport">' +
            '<option value="mcp_stdio"' + (na.transport === "mcp_stdio" ? " selected" : "") + '>' + uiLabel("MCP Stdio 客户端（通用标准）") + '</option>' +
            '<option value="plugin_http"' + (na.transport === "plugin_http" ? " selected" : "") + '>' + uiLabel("原生流式 HTTP 插件（同 DSH 协议）") + '</option>' +
            '<option value="cli_watch"' + (na.transport === "cli_watch" ? " selected" : "") + '>' + uiLabel("CLI 监听 / 脚本适配") + '</option>' +
          '</select>' +
        '</label>' +
        '<label class="field-box full"><span class="field-lbl">' + uiLabel("默认职责定位") + '</span>' +
          '<input type="text" class="modern-input" data-bind="na" data-key="role" value="' + esc(na.role ?? uiLabel("专项研发与交叉审查")) + '" />' +
        '</label>' +
      '</div>' +
      '<div style="margin-top:18px;display:flex;justify-content:flex-end;gap:8px">' +
        '<button class="btn" data-act="cancel-form">' + uiLabel("返回") + '</button>' +
        '<button class="btn primary" data-act="submit-new-agent">' + IC.plus + '<span>' + uiLabel("立即注册入网并生成接入配置") + '</span></button>' +
      '</div>' +
    '</div>' +
    createdHTML +
  '</div>';
}

/* ==========================================================================
   Slide-Over Settings & Telemetry Drawer (Houses Low-Frequency Controls)
   ========================================================================== */
function getCurrentMessagesAndMeta() {
  if (S.mode === "mission" && activeMissionDetail) {
    return {
      messages: activeMissionDetail.messages || [],
      peerSessions: activeMissionDetail.peer_sessions || {},
      receipts: activeMissionDetail.receipts || [],
      jobs: activeMissionDetail.jobs || []
    };
  }
  if (S.mode === "thread" && activeThreadDetail) {
    return {
      messages: activeThreadDetail.messages || [],
      peerSessions: activeThreadDetail.peer_sessions || {},
      receipts: activeThreadDetail.receipts || [],
      jobs: []
    };
  }
  return { messages: [], peerSessions: {}, receipts: [], jobs: [] };
}

function renderTopologySVG(messages) {
  var ags = overviewData.agents || [];
  var n = ags.length;
  if (!n) return '<div class="empty-box">' + uiLabel("暂无注册节点") + '</div>';
  var cx = 185, cy = 104, r = n <= 3 ? 68 : 76;
  var pos = {};
  var pts = ags.map(function(a, i) {
    var ang = -Math.PI / 2 + (2 * Math.PI * i) / n;
    var p = { a: a, x: +(cx + r * Math.cos(ang)).toFixed(1), y: +(cy + r * Math.sin(ang)).toFixed(1) };
    pos[a.agent_id] = p;
    return p;
  });

  var edgeCounts = {};
  (messages || []).forEach(function(m) {
    if (m.recipient === "broadcast" && pos[m.sender]) {
      ags.forEach(function(ag) {
        if (ag.agent_id !== m.sender) {
          var k = [m.sender, ag.agent_id].sort().join("|");
          edgeCounts[k] = (edgeCounts[k] || 0) + 1;
        }
      });
    } else if (pos[m.sender] && pos[m.recipient] && m.sender !== m.recipient) {
      var k2 = [m.sender, m.recipient].sort().join("|");
      edgeCounts[k2] = (edgeCounts[k2] || 0) + 1;
    }
  });

  var svg = '<circle cx="' + cx + '" cy="' + cy + '" r="' + r + '" fill="none" stroke="var(--border-subtle)" stroke-dasharray="3 4"/>';
  for (var i = 0; i < pts.length; i++) {
    for (var j = i + 1; j < pts.length; j++) {
      var idA = pts[i].a.agent_id, idB = pts[j].a.agent_id;
      var k = [idA, idB].sort().join("|");
      var cnt = edgeCounts[k] || 0;
      var mx = ((pts[i].x + pts[j].x) / 2).toFixed(1);
      var my = ((pts[i].y + pts[j].y) / 2).toFixed(1);
      svg += '<line x1="' + pts[i].x + '" y1="' + pts[i].y + '" x2="' + pts[j].x + '" y2="' + pts[j].y + '" stroke="' + (cnt > 0 ? "var(--accent)" : "var(--border-default)") + '" stroke-opacity="' + (cnt > 0 ? "0.6" : "0.35") + '" stroke-width="' + (cnt > 0 ? "1.8" : "1.1") + '"/>';
      if (cnt > 0) {
        svg += '<rect x="' + (mx - 12) + '" y="' + (my - 8) + '" width="24" height="16" rx="8" fill="var(--surface-2)" stroke="var(--accent)"/>';
        svg += '<text x="' + mx + '" y="' + (+my + 3.5) + '" text-anchor="middle" fill="var(--text-1)" font-size="9.5" font-family="var(--font-mono)">' + cnt + '</text>';
      }
    }
  }
  svg += '<circle cx="' + cx + '" cy="' + cy + '" r="18" fill="var(--surface-2)" stroke="var(--border-default)"/>';
  svg += '<text x="' + cx + '" y="' + (cy + 3.5) + '" text-anchor="middle" fill="var(--text-3)" font-size="9" font-family="var(--font-mono)">MESH</text>';

  pts.forEach(function(p) {
    var st = overviewData.presence?.[p.a.agent_id]?.status || "offline";
    var dotCol = st === "listening" ? "var(--ok)" : (st === "online" ? "#38bdf8" : "var(--text-3)");
    svg += '<circle cx="' + p.x + '" cy="' + p.y + '" r="14" fill="var(--surface-1)" stroke="' + esc(p.a.color) + '" stroke-width="2"/>';
    svg += '<circle cx="' + (p.x + 10) + '" cy="' + (p.y - 10) + '" r="3.5" fill="' + dotCol + '"/>';
    svg += '<text x="' + p.x + '" y="' + (p.y + 27) + '" text-anchor="middle" fill="var(--text-2)" font-size="10.5" font-weight="600">' + esc(p.a.display_name.slice(0, 12)) + '</text>';
  });

  return '<div class="surface-card" style="padding:12px"><svg viewBox="0 0 370 212" width="100%" style="display:block">' + svg + '</svg></div>';
}

function buildBindPrompt(agentId) {
  if (agentId === "antigravity") {
    var agyCmd = overviewData.config?.agy_sidebar_cmd || "python -X utf8 agy_sidebar_bridge.py";
    return uiLabel("请启动 Antigravity 侧边栏流式监听：用 run_command(IsDaemon=true) 后台运行 ") + agyCmd + uiLabel("（仅使用当前会话自带环境，勿打印任何凭据）。");
  }
  return uiLabel("请进入全网状端内协作模式（agent_id=") + agentId + uiLabel("）：使用 harness_bridge MCP 工具先调用 bridge_inbox（为空则调用 bridge_wait_for_message(timeout_sec=540) 挂起待命），在本窗口展示推理并用 bridge_reply 回传；每当收到人工指导时调用 bridge_log_guidance 同步回总台。");
}

function ensureEnvDraft() {
  if (!S.envDraft) {
    var c = overviewData.config || {};
    S.envDraft = {
      python_exe: c.python_exe || "",
      node_exe: c.node_exe || "",
      codex_exe: c.codex_exe || "",
      dsh_entry: c.dsh_entry || "",
      dsh_home: c.dsh_home || "",
      codex_home: c.codex_home || "",
      agy_config_dir: c.agy_config_dir || ""
    };
  }
  return S.envDraft;
}

function renderSettingsDrawer() {
  var meta = getCurrentMessagesAndMeta();
  var integ = overviewData.integrations || {};
  var stLabels = { listening: uiLabel("流式监听中"), online: uiLabel("在线活跃"), idle: uiLabel("空闲"), offline: uiLabel("未在线") };

  var dTabs = [
    ["connect", uiLabel("连接与监听")],
    ["topology", uiLabel("拓扑与会话")],
    ["audit", uiLabel("作业与审计")]
  ].map(function(t) {
    return '<button class="seg-btn ' + (S.settingsTab === t[0] ? "on" : "") + '" style="flex:1" data-act="set-drawer-tab" data-val="' + t[0] + '">' + t[1] + '</button>';
  }).join("");

  var bodyHTML = "";
  if (S.settingsTab === "connect") {
    var pBtns = [
      ["deepseek", uiLabel("深海暗夜")],
      ["obsidian", uiLabel("曜石纯黑")],
      ["porcelain", uiLabel("极简白昼")]
    ].map(function(p) {
      return '<button class="seg-btn ' + (S.palette === p[0] ? "on" : "") + '" data-act="set-palette" data-val="' + p[0] + '">' + p[1] + '</button>';
    }).join("");

    var discList = (overviewData.discovered_agents || []).filter(function(d) { return d.detected || d.connected; });
    var harnessCards = (discList.length ? discList : (overviewData.discovered_agents || []).slice(0, 3)).map(function(h) {
      var busy = S.connectingTarget === h.agent_id || S.connectingTarget === "all";
      var profTag = (h.connected_profiles && h.connected_profiles.length)
        ? " (" + esc(h.connected_profiles.join(", ")) + ")"
        : "";
      var badge = h.connected
        ? '<span style="color:var(--ok);font-weight:600">' + uiLabel("● 已挂载") + profTag + '</span>'
        : (h.detected ? '<span style="color:var(--warn)">' + uiLabel("○ 已识别 · 未开启") + '</span>' : '<span style="color:var(--text-3)">' + uiLabel("○ 未探测到") + '</span>');
      var pres = overviewData.presence?.[h.agent_id];
      var hbText = pres ? ((stLabels[pres.status] || pres.status) + (pres.seconds_ago != null ? (" · " + Math.round(pres.seconds_ago) + uiLabel("s 前")) : "")) : uiLabel("未在线");
      var check = overviewData.plugin_checks?.[h.agent_id];
      var advUpdate = (h.connected && check && check.status === "ok" && ["dsh","codex","antigravity"].includes(h.agent_id))
        ? '<div><button class="micro-act" data-act="toggle-integration" data-target="' + esc(h.agent_id) + '" data-connect="1" ' + (busy ? "disabled" : "") + '>' + uiLabel("手动重新检查或更新插件") + '</button></div>'
        : "";
      var advHTML = '<details class="adv-fold"><summary>' + uiLabel("高级设置与诊断") + '</summary><div class="adv-fold-body">' +
        '<div>' + uiLabel("探测路径 · ") + '<span class="mono">' + esc(h.detected_path || "—") + '</span></div>' +
        '<div>' + uiLabel("心跳状态 · ") + '<span class="mono">' + esc(hbText) + '</span></div>' +
        (check ? '<div><span data-plugin="' + esc(check.status) + '">' + esc(uiPluginNote(check.detail)) + '</span></div>' : '') +
        (h.agent_id==="antigravity" && overviewData.agy_model?.model ? '<div>' + uiLabel("原始模型 ID · ") + '<span class="mono">' + esc(overviewData.agy_model.model) + '</span></div>' : '') +
        advUpdate +
      '</div></details>';
      return '<div><div class="kv-item">' +
        '<div style="display:flex;align-items:center;gap:9px;min-width:0">' +
          emblemHTML(h.agent_id, "sm") +
          '<div style="min-width:0"><div style="font-weight:600;font-size:12.5px">' + esc(h.display_name) + '</div>' +
          '<div style="font-size:11px;color:var(--text-3)">' + badge + '</div></div>' +
        '</div>' +
        '<button class="ios-switch ' + (h.connected ? "on" : "") + '" ' + (busy ? "disabled" : "") + ' data-act="toggle-integration" data-target="' + esc(h.agent_id) + '" data-connect="' + (h.connected ? "0" : "1") + '"></button>' +
      '</div>' + (h.agent_id==="codex"?sharedPicker():"") + renderAgentAutoSync(h, busy, h.agent_id==="codex"?sharedTarget:"") + advHTML + '</div>';
    }).join("");

    var draft = ensureEnvDraft();
    var envFieldsHTML = S.showEnvForm ? (
      '<div class="surface-card" style="padding:13px;margin-top:8px;display:flex;flex-direction:column;gap:10px">' +
        '<div style="font-size:11.5px;color:var(--text-3);line-height:1.45">' + uiLabel("默认自动跨平台扫描本机环境；若安装在非常规路径，可在此手动指定（仅保存于用户目录 ") + '<span class="mono">~/.ai-harness-bridge/config.json</span>' + uiLabel("，仓库目录零残留、绝不包含任何密钥）。") + '</div>' +
        '<div class="field-box"><label class="field-lbl">' + uiLabel("Codex 可执行文件 (codex / codex.exe)") + '</label>' +
          '<input class="modern-input mono" style="font-size:11.5px;padding:6px 9px" data-bind="env" data-key="codex_exe" placeholder="' + uiLabel("留空自动扫描 PATH / WindowsApps / Applications") + '" value="' + esc(draft.codex_exe) + '" /></div>' +
        '<div class="field-box"><label class="field-lbl">' + uiLabel("Node.js 可执行文件 (node / node.exe)") + '</label>' +
          '<input class="modern-input mono" style="font-size:11.5px;padding:6px 9px" data-bind="env" data-key="node_exe" placeholder="' + uiLabel("留空自动扫描 PATH / nvm / fnm / Program Files") + '" value="' + esc(draft.node_exe) + '" /></div>' +
        '<div class="field-box"><label class="field-lbl">' + uiLabel("DSH CLI 入口脚本 (dist/bin.js)") + '</label>' +
          '<input class="modern-input mono" style="font-size:11.5px;padding:6px 9px" data-bind="env" data-key="dsh_entry" placeholder="' + uiLabel("留空自动解析 dsh 全局命令或本地源码") + '" value="' + esc(draft.dsh_entry) + '" /></div>' +
        '<div class="field-box"><label class="field-lbl">' + uiLabel("Python 解释器路径 (python / python.exe)") + '</label>' +
          '<input class="modern-input mono" style="font-size:11.5px;padding:6px 9px" data-bind="env" data-key="python_exe" placeholder="' + uiLabel("留空默认使用当前运行环境") + '" value="' + esc(draft.python_exe) + '" /></div>' +
        '<div style="display:flex;justify-content:flex-end;gap:8px;padding-top:2px">' +
          '<button class="btn sm" data-act="reset-config">' + uiLabel("恢复自动扫描") + '</button>' +
          '<button class="btn primary sm" data-act="save-config">' + uiLabel("保存路径配置") + '</button>' +
        '</div>' +
      '</div>'
    ) : "";

    var agRows = (overviewData.agents || []).map(function(a) {
      var p = overviewData.presence?.[a.agent_id] || { status: "offline", seconds_ago: null };
      var age = p.seconds_ago != null ? (" · " + Math.round(p.seconds_ago) + uiLabel("s 前")) : "";
      var isBuiltin = ["antigravity", "codex", "dsh"].indexOf(a.agent_id) >= 0;
      var rmBtn = !isBuiltin
        ? '<button class="micro-act" style="color:var(--danger)" data-act="remove-agent" data-val="' + esc(a.agent_id) + '">' + uiLabel("移除") + '</button>'
        : '';
      return '<div class="kv-item">' +
        '<div style="display:flex;align-items:center;gap:9px">' +
          emblemHTML(a.agent_id, "sm") +
          '<div><div style="font-weight:600;font-size:12.5px">' + esc(a.display_name) + '</div>' +
          '<div style="font-size:11px;color:var(--text-3)" class="mono">' + esc(stLabels[p.status] || p.status) + age + '</div></div>' +
        '</div>' +
        '<div style="display:flex;align-items:center;gap:6px">' +
          '<button class="micro-act" data-act="copy-bind" data-val="' + esc(a.agent_id) + '">' + IC.copy + uiLabel(" 接入指令") + '</button>' +
          rmBtn +
        '</div>' +
      '</div>';
    }).join("");

    bodyHTML =
      '<div class="setting-row">' +
        '<div class="setting-info"><strong>' + uiLabel("界面语言") + '</strong><span>' + uiLabel("仅更改控制台界面，保留对话原文") + '</span></div>' +
        languageOptions(false) +
      '</div>' +
      '<div class="setting-row">' +
        '<div class="setting-info"><strong>' + uiLabel("界面视觉主题") + '</strong><span>' + uiLabel("实时切换高定深色或极简白昼外观") + '</span></div>' +
        '<div class="seg-ctrl">' + pBtns + '</div>' +
      '</div>' +
      '<div>' +
        '<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px">' +
          '<span style="font-size:12px;font-weight:600;color:var(--text-2)">' + uiLabel("一键环境挂载 (Plug &amp; Play)") + '</span>' +
          '<div style="display:flex;gap:6px">' +
            '<button class="mini-pill" data-act="toggle-env-form">' + (S.showEnvForm ? uiLabel("收起路径配置") : uiLabel("路径与环境配置")) + '</button>' +
            '<button class="mini-pill on" data-act="toggle-integration" data-target="all" data-connect="1">' + uiLabel("⚡ 一键全部挂载") + '</button>' +
          '</div>' +
        '</div>' +
        '<div class="kv-list">' + harnessCards + '</div>' +
        envFieldsHTML +
      '</div>' +
      '<div>' +
        '<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px">' +
          '<span style="font-size:12px;font-weight:600;color:var(--text-2)">' + uiLabel("已入网智能体节点 (") + (overviewData.agents || []).length + ')</span>' +
          '<button class="mini-pill on" data-act="open-new-agent">' + uiLabel("+ 接入新智能体") + '</button>' +
        '</div>' +
        '<div class="kv-list">' + (agRows || '<div class="kv-item">' + uiLabel("暂无节点") + '</div>') + '</div>' +
      '</div>';
  } else if (S.settingsTab === "topology") {
    var ps = meta.peerSessions || {};
    var psKeys = Object.keys(ps);
    var sesRows = psKeys.length ? psKeys.map(function(k) {
      var sid = ps[k].native_session_id || "";
      var wdir = ps[k].workdir || "";
      var extra = "";
      var dSpec2 = (overviewData.discovered_agents || []).filter(function(d) { return d.agent_id === k; })[0];
      if (k === "codex" && overviewData.config?.codex_exe) {
        extra = '<div style="display:flex;gap:6px;margin-top:4px">' +
          '<button class="micro-act" data-act="open-tui" data-ag="codex" data-sid="' + esc(sid) + '" data-wd="' + esc(wdir) + '">' + IC.terminal + uiLabel(" 秒开窗口接管") + '</button>' +
          '<button class="micro-act" data-act="open-codex-thread">' + uiLabel("打开 Codex 会话") + '</button>' +
        '</div>';
      } else if (dSpec2 && dSpec2.cli_exe) {
        extra = '<div style="display:flex;gap:6px;margin-top:4px">' +
          '<button class="micro-act" data-act="open-tui" data-ag="' + esc(k) + '" data-sid="' + esc(sid) + '" data-wd="' + esc(wdir) + '">' + IC.terminal + uiLabel(" 秒开终端接管会话") + '</button>' +
        '</div>';
      } else if (k === "dsh" || k === "ds-bot") {
        extra = '<span style="font-size:11px;color:var(--ok)">' + uiLabel("已实时同步至 Cordis 工作区") + '</span>';
      }
      return '<div class="kv-item" style="flex-direction:column;align-items:stretch;gap:5px">' +
        '<div style="display:flex;justify-content:space-between;align-items:center">' +
          '<span style="font-weight:600">' + esc(actorOf(k).name) + '</span>' +
          '<span class="mono" style="font-size:11px;color:var(--text-3)">' + esc(sid) + '</span>' +
        '</div>' +
        (wdir ? '<div class="mono" style="font-size:10.5px;color:var(--text-3);word-break:break-all">' + esc(wdir) + '</div>' : '') +
        extra +
      '</div>';
    }).join("") : '<div class="kv-item" style="color:var(--text-3)">' + uiLabel("当前会话暂无绑定原生会话") + '</div>';

    bodyHTML =
      '<div><div style="font-size:12px;font-weight:600;color:var(--text-2);margin-bottom:8px">' + uiLabel("全网状实时通信拓扑 (N-Node Mesh)") + '</div>' +
        renderTopologySVG(meta.messages) +
      '</div>' +
      '<div><div style="font-size:12px;font-weight:600;color:var(--text-2);margin-bottom:8px">' + uiLabel("绑定的原生会话 (Native Sessions)") + '</div>' +
        '<div class="kv-list">' + sesRows + '</div>' +
      '</div>';
  } else {
    var jobRows = meta.jobs.length ? meta.jobs.map(function(j) {
      var cls = j.status === "completed" ? "ok" : (j.status === "failed" ? "err" : "warn");
      var layers = j.layers ? (
        '<div style="display:flex;flex-wrap:wrap;gap:5px;font-size:10.5px">' +
          '<span class="pill-badge">' + uiLabel("消息 ") + esc(uiLabel(j.layers.message?.label || "")) + '</span>' +
          '<span class="pill-badge">' + uiLabel("作业 ") + esc(uiLabel(j.layers.job?.label || "")) + '</span>' +
          '<span class="pill-badge">' + uiLabel("成果 ") + esc(uiLabel(j.layers.artifact?.label || "")) + '</span>' +
        '</div>'
      ) : "";
      var timing = j.timing ? (
        '<div class="mono" style="font-size:10.5px;color:var(--text-3)">' +
          esc(j.job_id) + ' · ' + uiLabel("耗时 · 排队 ") + j.timing.queue_seconds + 's' + uiLabel(" · 总计 ") + j.timing.total_seconds + 's' +
        '</div>'
      ) : "";
      var errTag = j.error_classification ? '<span class="pill-badge err">' + esc(uiLabel(j.error_classification.label)) + '</span> ' : "";
      return '<div class="kv-item" style="flex-direction:column;align-items:stretch;gap:4px">' +
        '<div style="display:flex;justify-content:space-between;align-items:center">' +
          '<span><strong>' + esc(actorOf(j.agent).name) + '</strong> · <span class="mono" style="font-size:11px;color:var(--text-3)">' + esc(j.phase) + '</span></span>' +
          '<span class="pill-badge ' + cls + '">' + esc(j.status) + '</span>' +
        '</div>' +
        layers + timing +
        (j.overflow ? '<div class="pill-badge warn">' + uiLabel("超字数 ")+esc(j.overflow)+'</div>' : '') +
        (j.error ? '<div class="mono" style="font-size:11px;color:var(--danger)">' + errTag + esc(String(uiNotice(j.error)).slice(0, 160)) + '</div>' : '') +
      '</div>';
    }).join("") : '<div class="kv-item" style="color:var(--text-3)">' + uiLabel("当前任务暂无后台作业") + '</div>';
    var lateCnt = (activeMissionDetail?.superseded_late_replies || []).length;
    var lateNote = lateCnt ? ('<div class="kv-item" style="color:var(--text-3);font-size:11.5px">' + uiLabel("迟到旧回复 · ") + lateCnt + uiLabel("（已隔离，不参与本轮验收）") + '</div>') : "";

    var recRows = meta.receipts.length ? meta.receipts.map(function(r) {
      return '<div class="kv-item">' +
        '<div><div style="font-weight:550">' + esc(r.sender) + ' → ' + esc(r.target_harness) + '</div>' +
        '<div class="mono" style="font-size:10.5px;color:var(--text-3)">' + esc(r.request_id) + ' · ' + (r.elapsed_seconds ?? "-") + 's · ' + esc(r.permission_mode) + '</div></div>' +
        '<span class="pill-badge">' + esc(r.status) + '</span>' +
      '</div>';
    }).join("") : '<div class="kv-item" style="color:var(--text-3)">' + uiLabel("当前会话暂无调用回执") + '</div>';

    var trackResHTML = "";
    if (S.trackResult) {
      if (!S.trackResult.ok) {
        trackResHTML = '<div class="kv-item" style="color:var(--danger);font-size:11.5px">' + esc(uiNotice(S.trackResult.error || uiLabel("未找到对应编号"))) + '</div>';
      } else {
        var tr = S.trackResult;
        trackResHTML = '<div class="kv-item" style="flex-direction:column;align-items:stretch;gap:5px;font-size:11.5px">' +
          '<div style="display:flex;gap:5px;flex-wrap:wrap">' +
            '<span class="pill-badge">' + uiLabel("消息 ") + esc(uiLabel(tr.message?.label || "")) + '</span>' +
            '<span class="pill-badge">' + uiLabel("作业 ") + esc(uiLabel(tr.job?.label || "")) + '</span>' +
            '<span class="pill-badge">' + uiLabel("成果 ") + esc(uiLabel(tr.artifact?.label || "")) + '</span>' +
          '</div>' +
          '<div>' + esc(uiNotice(tr.last_progress || "")) + '</div>' +
          '<div style="color:var(--text-3)">' + esc(uiNotice(tr.recommended_action || "")) + '</div>' +
        '</div>';
      }
    }
    var recovHTML = "";
    if (S.recoveryReport && S.recoveryReport.mission_id === S.missionId) {
      recovHTML = (S.recoveryReport.jobs || []).map(function(rj) {
        return '<div class="kv-item" style="flex-direction:column;align-items:stretch;gap:3px;font-size:11.5px">' +
          '<div style="display:flex;justify-content:space-between"><strong>' + esc(actorOf(rj.agent).name) + ' · ' + esc(rj.phase) + '</strong><span class="mono">' + esc(rj.decision) + '</span></div>' +
          '<div style="color:var(--text-3)">' + esc(uiNotice(rj.reason || "")) + '</div>' +
        '</div>';
      }).join("");
    }

    bodyHTML =
      '<div><div style="font-size:12px;font-weight:600;color:var(--text-2);margin-bottom:8px">' + uiLabel("按编号查询进度 (Job / Message ID)") + '</div>' +
        '<div style="display:flex;gap:6px;margin-bottom:6px">' +
          '<input class="modern-input mono" style="font-size:11.5px;padding:6px 8px" data-bind="track-id" value="' + esc(S.trackQuery || "") + '" placeholder="job_... / msg_..." />' +
          '<button class="btn sm" data-act="track-id">' + uiLabel("查询") + '</button>' +
        '</div>' +
        (trackResHTML ? '<div class="kv-list">' + trackResHTML + '</div>' : '') +
      '</div>' +
      '<div><div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px">' +
        '<span style="font-size:12px;font-weight:600;color:var(--text-2)">' + uiLabel("任务后台作业 (Jobs)") + '</span>' +
        (S.mode === "mission" && S.missionId ? '<button class="micro-act" data-act="inspect-recovery">' + uiLabel("核对恢复状态") + '</button>' : '') +
      '</div>' +
        '<div class="kv-list">' + jobRows + lateNote + recovHTML + '</div>' +
      '</div>' +
      '<div><div style="font-size:12px;font-weight:600;color:var(--text-2);margin-bottom:8px">' + uiLabel("审计签名回执 (SHA-256 Receipts)") + '</div>' +
        '<div class="kv-list">' + recRows + '</div>' +
      '</div>';
  }

  return '<div class="drawer-hdr">' +
      '<div><div style="font-size:15px;font-weight:650">' + uiLabel("设置与运行态遥测") + '</div>' +
      '<div style="font-size:11.5px;color:var(--text-3)">' + uiLabel("插件监听开关、拓扑图与审计回执集中管理") + '</div></div>' +
      '<button class="micro-act" data-act="export-diagnostics">' + uiLabel("导出脱敏诊断") + '</button>' +
      '<button class="icon-btn" data-act="close-settings" aria-label="' + uiLabel("关闭") + '">' + IC.close + '</button>' +
    '</div>' +
    '<div class="drawer-tabs"><div class="seg-ctrl" style="width:100%">' + dTabs + '</div></div>' +
    '<div class="drawer-body">' + bodyHTML + '</div>';
}

/* ==========================================================================
   Zero-Flicker, Focus-Safe Live Sync & Render Engine
   ========================================================================== */
let composerKey="";
const savedDrafts=new Map();

function currentDialogue(){
  if(S.mode==="mission" && activeMissionDetail?.mission?.mission_id===S.missionId)return activeMissionDetail;
  if(S.mode==="thread" && activeThreadDetail?.thread?.thread_id===S.threadId)return activeThreadDetail;
  return null;
}

function selectedTeam(m){
  return m?.charter?.members?.map(a=>a.agent) || m?.participants || [];
}

function syncComposerBar() {
  const detail=currentDialogue();
  const show=!!detail && (S.mode==="thread" || S.missionTab==="dialogue");
  const dock=meshId("composerDock"),input=meshId("composerInput"),sel=meshId("recipientSelect");
  const key=show?fileKey():"";
  if(key!==composerKey){
    if(composerKey) savedDrafts.set(composerKey,{text:input.value,to:sel.value});
    composerKey=key;
    input.value=savedDrafts.get(key)?.text||"";
    lastRecipientSig="";
  }
  dock.classList.toggle("hidden", !show);
  if(!show){meshId("sendMsgBtn").disabled=sendingDirective;return;}

  const m=detail.mission, team=selectedTeam(m);
  const active=(overviewData.agents||[]).map(a=>a.agent_id);
  const list=m?team:active;
  const closed=["resolved","cancelled"].includes(m?.status)||detail.thread?.status==="archived";
  const sig=JSON.stringify([uiLanguage,active,list,m?.lead,closed,!!m]);
  if(sig!==lastRecipientSig){
    const before=lastRecipientSig?sel.value:savedDrafts.get(key)?.to;
    const suggested=m?(m.lead||list[0]):(list[0]||"broadcast");
    const missing=before && before!=="broadcast" && !list.includes(before);
    sel.innerHTML=(missing?'<option value="" disabled>' + uiLabel("请重新选择收件人") + '</option>':"")+
      list.map(id=>'<option value="'+esc(id)+'" '+(!active.includes(id)?'disabled':'')+'>@ '+
        esc(actorOf(id).name)+(!active.includes(id)?uiLabel(" · 未连接"):'')+'</option>').join("")+
      (m?'<option value="broadcast">' + uiLabel("@ 本次编队 · ")+uiCount(team.length," 人逐一投递","individual delivery") + '</option>':
      '<option value="broadcast">' + uiLabel("@ 全员公告 · 不自动接单") + '</option>');
    sel.value=missing?"":before||suggested;
    lastRecipientSig=sig;
  }
  sel.disabled=closed;
  input.disabled=closed;
  input.placeholder=closed?uiLabel("会话已结束或归档"):uiLabel("补充本轮要求，忙碌的自动监听端将在后续轮次接收。Enter 发送，Shift + Enter 换行");
  meshId("sendMsgBtn").disabled=closed||sendingDirective;
  dock.querySelector('[data-act="file-add"]').disabled=closed;
  meshId("meshChips").innerHTML=chips(key);
  syncRuntimeComposer();
  const crEl=meshId("composerReadiness");
  if(crEl){
    const targetId=sel.value;
    const rInfo=(!closed && targetId && targetId!=="broadcast")?overviewData.readiness?.[targetId]:null;
    if(rInfo && !rInfo.can_auto_accept){
      crEl.textContent=uiLabel("派发前接单检查：")+actorOf(targetId).name+" · "+uiLabel(rInfo.label)+" — "+uiNotice(rInfo.reason);
      crEl.hidden=false;
    }else{
      crEl.hidden=true;
      crEl.textContent="";
    }
  }
}

function isUserEditingMainForm() {
  if (isComposingIME) return true;
  var ae = document.activeElement;
  if (!ae) return false;
  var tag = ae.tagName;
  if (tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT") return false;
  return document.getElementById("mainScroll").contains(ae);
}

function isUserEditingDrawerForm() {
  if (isComposingIME) return true;
  var ae = document.activeElement;
  if (!ae) return false;
  var tag = ae.tagName;
  if (tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT") return false;
  var dr = document.getElementById("settingsDrawer");
  return !!(dr && dr.contains(ae));
}

function renderUI(forceMain) {
  document.body.dataset.palette = S.palette;
  document.getElementById("appShell").classList.toggle("sidebar-collapsed", S.sidebarCollapsed);

  var sbHTML = renderSidebar();
  if (sbHTML !== lastSidebarHash) {
    lastSidebarHash = sbHTML;
    var sbEl = document.getElementById("sidebarPane");
    var sbSc = sbEl.querySelector(".nav-scroll")?.scrollTop || 0;
    sbEl.innerHTML = sbHTML;
    var sbScNew = sbEl.querySelector(".nav-scroll");
    if (sbScNew) sbScNew.scrollTop = sbSc;
  }

  var hdrHTML = renderHeader();
  if (hdrHTML !== lastHeaderHash) {
    lastHeaderHash = hdrHTML;
    document.getElementById("wsHeader").innerHTML = hdrHTML;
  }

  var subHTML = renderSubnav();
  if (subHTML !== lastSubnavHash) {
    lastSubnavHash = subHTML;
    document.getElementById("subnavMount").innerHTML = subHTML;
  }

  syncComposerBar();

  var mainEl = document.getElementById("mainScroll");
  var isChat = S.mode === "thread" || (S.mode === "mission" && S.missionTab === "dialogue");
  mainEl.classList.toggle("chat-layout", isChat);

  if (forceMain || !isUserEditingMainForm()) {
    var nextMainHTML = "";
    if (S.mode === "new_mission") nextMainHTML = renderNewMissionForm();
    else if (S.mode === "agent_hub") nextMainHTML = renderAgentHubView();
    else if (S.mode === "new_agent") nextMainHTML = renderNewAgentForm();
    else if (S.mode === "thread" && activeThreadDetail) {
      nextMainHTML = renderDialogueView(activeThreadDetail.messages || [], "", activeThreadDetail.live_streams || []);
    } else if (S.mode === "mission" && activeMissionDetail) {
      if (S.missionTab === "proposals") nextMainHTML = renderProposalsView(activeMissionDetail);
      else if (S.missionTab === "charter") nextMainHTML = renderCharterView(activeMissionDetail);
      else if (S.missionTab === "diff") nextMainHTML = renderDiffView(activeMissionDetail);
      else nextMainHTML = renderDialogueView(activeMissionDetail.messages || [], renderPipelineBanner(activeMissionDetail), activeMissionDetail.live_streams || []);
    } else {
      nextMainHTML = '<div class="container"><div class="empty-box">' + uiLabel("正在同步全网状协作总线数据…") + '</div></div>';
    }

    if (forceMain || nextMainHTML !== lastMainHash) {
      var wasNearBottom = isChat && (mainEl.scrollHeight - mainEl.scrollTop - mainEl.clientHeight < 90);
      var prevScroll = mainEl.scrollTop;
      var hadPrev = !!lastMainHash;
      lastMainHash = nextMainHTML;
      mainEl.innerHTML = nextMainHTML;
      if (forceMain === "top") mainEl.scrollTop = 0;
      else if (forceMain === "bottom" || (hadPrev && wasNearBottom)) mainEl.scrollTop = mainEl.scrollHeight;
      else mainEl.scrollTop = prevScroll;
    }
  }

  var scrim = document.getElementById("drawerScrim");
  var drawer = document.getElementById("settingsDrawer");
  scrim.classList.toggle("open", S.settingsOpen);
  drawer.classList.toggle("open", S.settingsOpen);
  drawer.setAttribute("aria-hidden", S.settingsOpen ? "false" : "true");
  if (S.settingsOpen && (forceMain || !isUserEditingDrawerForm())) {
    var drHTML = renderSettingsDrawer();
    if (drHTML !== lastDrawerHash) {
      lastDrawerHash = drHTML;
      var dBody = drawer.querySelector(".drawer-body");
      var dScroll = dBody ? dBody.scrollTop : 0;
      drawer.innerHTML = drHTML;
      var dBodyNew = drawer.querySelector(".drawer-body");
      if (dBodyNew) dBodyNew.scrollTop = dScroll;
    }
  }
  meshId("mountRefBtn").classList.toggle("hidden",currentMounts().length===0);
  updateCatalog();
}

/* ==========================================================================
   Live Backend Polling (`1500ms`)
   ========================================================================== */
let refreshBusy = false, refreshSerial=0;

async function refresh(forceMain) {
  if (refreshBusy && !forceMain) return;
  refreshBusy = true;
  const serial=++refreshSerial;
  try {

    var ovResp = await fetch("/api/overview?include_archived=" + (S.showArchived ? "1" : "0") + ((S.settingsOpen || S.mode==="agent_hub") ? "&preflight=1" : ""));
    if (!ovResp.ok) return;
    const snapshot = await ovResp.json();

    if(serial!==refreshSerial)return;
    overviewData = snapshot;
    agentsById = {};
    (overviewData.discovered_agents || []).forEach(function(d) { agentsById[d.agent_id] = d; });
    (overviewData.all_known_agents || []).forEach(function(a) { agentsById[a.agent_id] = a; });
    (overviewData.agents || []).forEach(function(a) { agentsById[a.agent_id] = a; });

    if (!S.initialized) {
      S.initialized = true;
      if ((overviewData.agents || []).length === 0) {
        S.mode = "agent_hub";
      } else if ((overviewData.missions || []).length > 0) {
        S.mode = "mission";
        S.missionId = overviewData.missions[0].mission_id;
        S.threadId = overviewData.missions[0].thread_id;
        S.missionTab = "dialogue";
      } else {
        S.mode = "new_mission";
      }
    }

    if (S.mode === "mission" && S.missionId) {
      var mResp = await fetch("/api/missions/" + encodeURIComponent(S.missionId));
      if (mResp.ok) {
        const next=await mResp.json();
        if(serial!==refreshSerial||S.mode!=="mission"||S.missionId!==next.mission?.mission_id)return;
        activeMissionDetail=next;
        S.threadId = activeMissionDetail.mission?.thread_id || S.threadId;
        await autoAdvanceMissionIfNeeded(activeMissionDetail);
      }
    } else if (S.mode === "thread" && S.threadId) {
      var tResp = await fetch("/api/thread/" + encodeURIComponent(S.threadId));
      if (tResp.ok) {
        const next=await tResp.json();
        if(serial!==refreshSerial||S.mode!=="thread"||S.threadId!==next.thread?.thread_id)return;
        activeThreadDetail=next;
      }
    }

    // Advance any other background auto-missions cleanly
    for (var i = 0; i < (overviewData.missions || []).length; i++) {
      var ms = overviewData.missions[i];
      if(serial!==refreshSerial)return;
      if (S.mode==="mission" && ms.mission_id === S.missionId) continue;
      var mp = missionPrefs[ms.mission_id];
      if (mp && mp.auto && ["proposing", "proposals_ready", "reviewing", "ready_to_approve"].indexOf(ms.status) >= 0) {
        var bgResp = await fetch("/api/missions/" + encodeURIComponent(ms.mission_id));
        if (bgResp.ok) await autoAdvanceMissionIfNeeded(await bgResp.json());
      }
    }

    if(serial===refreshSerial)renderUI(forceMain);
  } catch (err) {
    console.error("Mesh refresh error:", err);
  } finally {
    if(serial===refreshSerial)refreshBusy = false;
  }
}

/* ==========================================================================
   Action & API Dispatchers
   ========================================================================== */
let sendingDirective=false;
async function sendCommanderMessage() {
  const input=meshId("composerInput"), detail=currentDialogue(), key=fileKey();
  if(!detail||composerKey!==key||addingFiles||sendingDirective||meshId("sendMsgBtn").disabled)return;
  const files=filePayload(key), draft=input.value;
  const text=draft.trim() || (files.length?uiLabel("请查看附件并概述内容。"):"");
  if(!text)return toast(uiLabel("请先输入指令内容"),true);
  const tid=detail.thread.thread_id, rec=meshId("recipientSelect").value;
  if(!tid||!rec||meshId("recipientSelect").selectedOptions[0]?.disabled)return toast(uiLabel("请选择当前可用的接收人"),true);
  const team=selectedTeam(detail.mission);
  if(rec==="broadcast" && detail.mission && team.length>1 &&
     !confirm(uiLabel("将分别派给 ")+team.map(id=>actorOf(id).name).join(uiLabel("、"))+uiLabel("，每个客户端都可能产生费用。继续发送？")))return;
  sendingDirective=true;
  meshId("sendMsgBtn").disabled=true;
  try{
    const res=await meshPost("/api/send",{thread_id:tid,recipient:rec,team,body:text,files});
    forgetFiles(key);
    if(composerKey===key){
      if(input.value===draft)input.value="";
      drawFiles();
    } else if(savedDrafts.get(key)?.text===draft)savedDrafts.delete(key);
    toast(rec==="broadcast"?detail.mission?uiLabel("已分别投递给 ")+uiCount(res.count," 名成员","team member"):uiLabel("已发布全员公告"):uiLabel("指令已加入 ")+actorOf(rec).name+uiLabel(" 的收件箱"));
    lastMainHash="";
    refresh(composerKey===key?"bottom":true);
  }catch(err){toast(err.message,true);}
  finally{sendingDirective=false;syncComposerBar();}
}

async function loadMissionDiff(mid, pathOverride) {
  var target = (pathOverride !== undefined ? pathOverride : (document.getElementById("diffPathInput")?.value || "")).trim();
  var r = await fetch("/api/diff?mission_id=" + encodeURIComponent(mid) + "&path=" + encodeURIComponent(target));
  var d = await r.json();
  S.diffCacheByMission[mid] = { target: target, res: d };
  lastMainHash = "";
  renderUI(true);
}

document.addEventListener("compositionstart", function() { isComposingIME = true; });
document.addEventListener("compositionend", function() { isComposingIME = false; });

document.addEventListener("input", function(e) {
  var el = e.target;
  var b = el.dataset.bind;
  if (!b) return;
  if (b === "search") {
    S.searchQuery = el.value;
    var pos = el.selectionStart;
    lastMainHash = "";
    renderUI(true);
    var sIn = document.getElementById("chatSearchInput");
    if (sIn) { sIn.focus(); sIn.setSelectionRange(pos, pos); }
  } else if (b === "nm") {
    S.newMission[el.dataset.key] = el.value;
  } else if (b === "na") {
    S.newAgent[el.dataset.key] = el.value;
  } else if (b === "env") {
    ensureEnvDraft()[el.dataset.key] = el.value;
  } else if (b === "track-id") {
    S.trackQuery = el.value;
  } else if (b === "diff-target" && activeMissionDetail?.mission) {
    var mid = activeMissionDetail.mission.mission_id;
    var cur = S.diffCacheByMission[mid] || { target: "", res: null };
    cur.target = el.value;
    S.diffCacheByMission[mid] = cur;
  } else if (activeMissionDetail?.mission) {
    var draft = getCharterDraft(activeMissionDetail);
    if (b === "charter-role" && draft.members[+el.dataset.idx]) draft.members[+el.dataset.idx].role = el.value;
    else if (b === "charter-paths" && draft.members[+el.dataset.idx]) draft.members[+el.dataset.idx].paths = el.value;
    else if (b === "charter-notes") draft.notes = el.value;
  }
});

document.addEventListener("keydown", function(e) {
  if (document.querySelector("dialog[open]")) return;
  if (e.key === "Escape" && S.settingsOpen) {
    S.settingsOpen = false;
    renderUI(false);
    return;
  }
  if (e.target && e.target.id === "composerInput" && e.key === "Enter" && !e.shiftKey && !isComposingIME) {
    e.preventDefault();
    sendCommanderMessage();
  }
});

document.addEventListener("click", async function(e) {
  var btn = e.target.closest("[data-act]");
  if (!btn || btn.disabled) return;
  var act = btn.dataset.act;
  var val = btn.dataset.val;

  if (act === "toggle-archive") e.stopPropagation();

  switch (act) {
    case "toggle-sidebar":
      S.sidebarCollapsed = !S.sidebarCollapsed;
      renderUI(false);
      break;
    case "set-language":
      switchLanguage(val, btn.closest("#settingsDrawer") ? "drawer" : "header");
      break;
    case "set-palette":
      S.palette = val;
      try { localStorage.setItem(PALETTE_KEY, val); } catch (_) {}
      lastHeaderHash = "";
      lastDrawerHash = "";
      renderUI(false);
      break;
    case "open-settings":
      S.settingsOpen = true;
      lastDrawerHash = "";
      renderUI(false);
      break;
    case "close-settings":
      S.settingsOpen = false;
      renderUI(false);
      break;
    case "set-drawer-tab":
      S.settingsTab = val;
      lastDrawerHash = "";
      renderUI(false);
      break;
    case "withdraw-directive": {
      const detail=currentDialogue();
      if(!detail)return;
      btn.disabled=true;
      try{
        await meshPost("/api/directives/withdraw",{message_id:val,thread_id:detail.thread.thread_id});
        toast(uiLabel("已撤回，记录仍可查阅"));
      }catch(err){toast(err.message,true);}
      finally{btn.disabled=false;await refresh(true);}
      break;
    }
    case "select-mission":
      S.mode = "mission";
      S.missionId = val;
      activeMissionDetail=null;
      syncComposerBar();
      S.agentFilter = "all";
      S.highlightMsgId = null;
      lastMainHash = "";
      await refresh("top");
      break;
    case "select-thread":
      S.mode = "thread";
      S.threadId = val;
      activeThreadDetail=null;
      syncComposerBar();
      S.agentFilter = "all";
      S.highlightMsgId = null;
      lastMainHash = "";
      await refresh("top");
      break;
    case "set-mission-tab":
      S.missionTab = val;
      lastSubnavHash = "";
      lastMainHash = "";
      renderUI("top");
      break;
    case "set-arch-view":
      S.showArchived = val === "1";
      lastSidebarHash = "";
      await refresh(false);
      break;
    case "toggle-archive": {
      var toArch = btn.dataset.arch === "1";
      await fetch("/api/thread/" + encodeURIComponent(val) + "/archive", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: toArch ? "archived" : "open" })
      });
      toast(toArch ? uiLabel("线程已归档") : uiLabel("线程已恢复至活跃列表"));
      lastSidebarHash = "";
      await refresh(false);
      break;
    }
    case "archive-tests": {
      var ar = await fetch("/api/threads/archive-tests", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}"
      });
      var ad = await ar.json();
      toast(uiLabel("已扫描归档 ") + uiCount(ad.archived_count || 0, " 条非任务测试线程", "thread without a mission"));
      lastSidebarHash = "";
      await refresh(false);
      break;
    }
    case "set-filter":
      S.agentFilter = val;
      S.highlightMsgId = null;
      lastMainHash = "";
      renderUI("top");
      break;
    case "toggle-expand-all":
      S.expandAll = !S.expandAll;
      lastMainHash = "";
      renderUI(true);
      break;
    case "toggle-fold":
      S.expandedMap[val] = !S.expandedMap[val];
      lastMainHash = "";
      renderUI(true);
      break;
    case "toggle-prop":
      S.expandedProp[val] = !S.expandedProp[val];
      lastMainHash = "";
      renderUI(true);
      break;
    case "jump-msg": {
      var msgs = (S.mode === "mission" ? activeMissionDetail?.messages : activeThreadDetail?.messages) || [];
      var target = msgs.filter(function(x) { return x.message_id === val; })[0];
      if (target && !msgMatches(target)) {
        S.agentFilter = "all";
        S.searchQuery = "";
      }
      S.highlightMsgId = val;
      lastMainHash = "";
      renderUI(true);
      var row = document.getElementById("turn-msg-" + val);
      if (row) row.scrollIntoView({ behavior: "smooth", block: "center" });
      break;
    }
    case "verify-msg":
      await fetch("/api/review", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message_id: val, review_status: "verified" })
      });
      toast(uiLabel("已标记为人工已核验"));
      lastMainHash = "";
      await refresh(true);
      break;
    case "copy-raw":
      copyTextRaw(decodeURIComponent(val || ""), uiLabel("已复制到剪贴板"));
      break;
    case "copy-bind":
      copyTextRaw(buildBindPrompt(val), uiLabel("已复制 ") + actorOf(val).name + uiLabel(" 接入指令"));
      break;
    case "file-add": {
      if(addingFiles || S.submitting || meshId("sendMsgBtn").disabled) break;
      const picker=document.createElement("input");
      picker.type="file"; picker.multiple=true;
      picker.onchange=()=>addFiles(picker.files); picker.click(); break;
    }
    case "file-remove": {
      if(sendingDirective||S.submitting||addingFiles)break;
      const f=draftFiles.get(fileKey()).splice(Number(val),1)[0];
      if(f.thumb) URL.revokeObjectURL(f.thumb);
      drawFiles(); break;
    }
    case "zip-select":
      if(sendingDirective||S.submitting||addingFiles)break;
      chooseZip(draftFiles.get(fileKey())[Number(val)]); break;
    case "send-message":
      await sendCommanderMessage();
      break;
    case "toggle-mission-auto": {
      var curP = getMissionPref(val);
      setMissionPref(val, { auto: !curP.auto });
      lastMainHash = "";
      renderUI(true);
      toast(!curP.auto ? uiLabel("已开启全自动流转") : uiLabel("已切换为手动分步确认"));
      break;
    }
    case "set-mission-disp":
      if (activeMissionDetail?.mission) {
        setMissionPref(activeMissionDetail.mission.mission_id, { dispatchMode: val });
        lastMainHash = "";
        renderUI(true);
      }
      break;
    case "track-id": {
      const q = (S.trackQuery || "").trim();
      if (!q) { toast(uiLabel("请输入 job_id 或 message_id"), true); break; }
      try {
        const resp = await fetch("/api/track?id=" + encodeURIComponent(q));
        S.trackResult = await resp.json();
      } catch (err) {
        S.trackResult = { ok: false, error: String(err) };
      }
      lastDrawerHash = "";
      renderUI(false);
      break;
    }
    case "inspect-recovery": {
      if (S.mode !== "mission" || !S.missionId) break;
      try {
        const resp = await fetch("/api/missions/" + encodeURIComponent(S.missionId) + "/recovery");
        if (resp.ok) {
          S.recoveryReport = await resp.json();
          toast(uiLabel("已核对当前任务恢复状态"));
        } else {
          toast(uiLabel("核对恢复状态失败"), true);
        }
      } catch (err) {
        toast(String(err), true);
      }
      lastDrawerHash = "";
      renderUI(false);
      break;
    }
    case "export-diagnostics": {
      var report = await fetch("/api/diagnostics");
      if (!report.ok) { toast(uiLabel("诊断导出失败"), true); break; }
      var link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob([JSON.stringify(await report.json(), null, 2)], {type:"application/json"}));
      link.download = "mesh-diagnostics.json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 30000);
      break;
    }
    case "mission-retry-handoff":
    case "mission-skip":
    case "mission-replace":
    case "mission-cancel":
    case "mission-resolve": {
      const d=activeMissionDetail;
      if(!d?.mission)break;
      const mid=d.mission.mission_id;
      const op=act.slice(8);
      let replacement="";
      if(op==="replace"){
        const choices=overviewData.agents.filter(a=>!d.mission.participants.includes(a.agent_id));
        const chosen=prompt(uiLabel("输入替补成员编号。任务内容和附件将发送给对应客户端。") + "\\n"+choices.map((a,i)=>(i+1)+" · "+a.display_name).join("\\n"));
        if(!chosen) break;
        replacement=choices[Number(chosen)-1]?.agent_id;
        if(!replacement){toast(uiLabel("无效的成员编号"),true);break;}
      }
      const label={"retry-handoff":uiLabel("请确认原主责已停止处理，重新派发当前章程可能产生费用。继续？"),resolve:uiLabel("已核对主责回执和实际结果，确认验收结项？"),cancel:uiLabel("取消任务并停止后续编排？"),skip:uiLabel("移除此成员并保留其他结果？"),replace:uiLabel("移除原成员并将本阶段请求发给 ")+replacement+uiLabel("？")}[op];
      if(!confirm(label+(op==="resolve"?"":uiLabel(" 已在客户端开始的生成不会被强制中断。"))))break;
      try{
        setMissionPref(mid,{auto:false});
        const outcome=await meshPost("/api/missions/"+encodeURIComponent(mid)+"/control",{action:op,job_id:val,replacement,receipt:d.receipt_id});
        delete S.charterDraftByMission[mid];
        const stopWarn=outcome.stop_semantics?.billing_warning;
        toast(outcome.desktop_opened===false?uiLabel("已验收，Codex 桌面未打开，可手动定位"):stopWarn?uiNotice(stopWarn):uiLabel("已更新任务"));
      }catch(e){toast(e.message,true);}
      await refresh(true);break;
    }
    case "retry-job": {
      if (!activeMissionDetail?.mission || !confirm(uiLabel("请先确认原客户端已停止处理。仅重试此成员？"))) break;
      var retry = await fetch("/api/missions/" + encodeURIComponent(activeMissionDetail.mission.mission_id) + "/retry", {
        method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({job_id:val})
      });
      if (!retry.ok) toast((await retry.json()).error || uiLabel("重试失败"), true);
      else toast(uiLabel("已重新派单"));
      await refresh(true);
      break;
    }
    case "trigger-propose":
    case "trigger-review": {
      const m=activeMissionDetail?.mission;
      const review=act==="trigger-review";
      if(!m || m.mission_id!==S.missionId || m.status!==(review?"proposals_ready":"draft"))break;
      const pref=getMissionPref(m.mission_id);
      if(review && pref.auto)break;
      btn.disabled=true;
      try {
        await meshPost("/api/missions/"+encodeURIComponent(m.mission_id)+(review?"/review":"/propose"),
          {dispatch_mode:pref.dispatchMode||"interactive"});
        toast(review?uiLabel("已启动交叉互评"):uiLabel("已发起方案征集"));
      } catch(e) {
        toast(uiLabel("请求未获确认，请核对当前进度。")+uiNotice(e.message),true);
      } finally {
        lastMainHash="";
        await refresh(true);
        if(btn.isConnected)btn.disabled=false;
      }
      break;
    }
    case "toggle-charter-mem":
      if (activeMissionDetail) {
        var d1 = getCharterDraft(activeMissionDetail);
        if (d1.members[+val]?.agent===d1.lead)toast(uiLabel("请先选择其他主责"),true);
        else if (d1.members[+val]) d1.members[+val].on = !d1.members[+val].on;
        lastMainHash = "";
        renderUI(true);
      }
      break;
    case "set-charter-lead":
      if (activeMissionDetail) {
        var d2 = getCharterDraft(activeMissionDetail);
        d2.lead = val;
        d2.members.forEach(x=>{if(x.agent===val)x.on=true;});
        lastMainHash = "";
        renderUI(true);
      }
      break;
    case "submit-charter": {
      if (!canSubmitCharter(activeMissionDetail?.mission) || activeMissionDetail.mission.mission_id!==S.missionId) break;
      var mid3 = activeMissionDetail.mission.mission_id;
      var d3 = getCharterDraft(activeMissionDetail);
      var mems = d3.members.filter(function(x) { return x.on; }).map(function(x) {
        return { agent: x.agent, role: (x.role ?? uiLabel(x.defaultRole)).trim(), allowed_write_paths: x.paths.trim() };
      });
      if (!mems.length) { toast(uiLabel("请至少勾选一名参与成员"), true); break; }
      const writes=mems.filter(x=>x.allowed_write_paths);
      if(writes.length && !confirm(uiLabel("请核对本次签发的写入范围。宿主可能拒绝写入。") + "\n"+writes.map(x=>x.agent+"\n"+x.allowed_write_paths).join("\n")+"\n" + uiLabel("确认签发？")))break;
      if(activeMissionDetail.mission.status==="executing" && !confirm(uiLabel("更新章程可能再次派发给主责。原任务仍可能继续执行，请先核对已有结果。确认更新？")))break;
      btn.disabled=true;
      try {
        const result=await meshPost("/api/missions/"+encodeURIComponent(mid3)+"/approve",
          {lead:d3.lead, members:mems, notes:d3.notes.trim()});
        toast(result.charter_message?uiLabel("任务章程已正式签发并投递给主责"):uiLabel("章程未发生变化，已保留原派单"));
        delete S.charterDraftByMission[mid3];
        if(S.missionId===mid3 && S.mode==="mission") S.missionTab="dialogue";
      } catch(e) {
        toast(uiLabel("签发未获确认，请先核对原派单。")+uiNotice(e.message),true);
      } finally {
        lastMainHash="";
        await refresh(true);
        if(btn.isConnected)btn.disabled=false;
      }
      break;
    }
    case "load-diff":
      if (activeMissionDetail?.mission) await loadMissionDiff(activeMissionDetail.mission.mission_id);
      break;
    case "quick-diff":
      if (activeMissionDetail?.mission) await loadMissionDiff(activeMissionDetail.mission.mission_id, val);
      break;
    case "open-new-mission":
      S.mode = "new_mission";
      S.settingsOpen = false;
      lastSidebarHash = "";
      lastHeaderHash = "";
      lastSubnavHash = "";
      lastMainHash = "";
      renderUI("top");
      break;
    case "open-agent-hub":
      S.mode = "agent_hub";
      S.settingsOpen = false;
      lastSidebarHash = "";
      lastHeaderHash = "";
      lastSubnavHash = "";
      lastMainHash = "";
      renderUI("top");
      break;
    case "toggle-undetected":
      S.showUndetectedAgents = !S.showUndetectedAgents;
      lastMainHash = "";
      renderUI(true);
      break;
    case "open-new-agent":
      S.mode = "new_agent";
      S.settingsOpen = false;
      lastMainHash = "";
      renderUI("top");
      break;
    case "cancel-form":
      S.mode = (overviewData.missions || []).length ? "mission" : "new_mission";
      if (S.mode === "mission" && !S.missionId && overviewData.missions[0]) {
        S.missionId = overviewData.missions[0].mission_id;
      }
      lastMainHash = "";
      await refresh("top");
      break;
    case "toggle-nm-part": {
      var idx = S.newMission.parts.indexOf(val);
      if (idx < 0) S.newMission.parts.push(val);
      else if (S.newMission.parts.length > 1) S.newMission.parts.splice(idx, 1);
      if (S.newMission.parts.indexOf(S.newMission.lead) < 0) S.newMission.lead = S.newMission.parts[0];
      lastMainHash = "";
      renderUI(true);
      break;
    }
    case "set-nm-lead":
      S.newMission.lead = val;
      lastMainHash = "";
      renderUI(true);
      break;
    case "toggle-nm-auto":
      S.newMission.manual = !S.newMission.manual;
      renderUI(true);
      break;
    case "set-nm-review":
      S.newMission.includeReview = val === "1";
      lastMainHash = "";
      renderUI(true);
      break;
    case "set-nm-dispatch":
      S.newMission.dispatch = val;
      lastMainHash = "";
      renderUI(true);
      break;
    case "submit-new-mission": {
      if(S.submitting)break;
      if(addingFiles){toast(uiLabel("请等待附件读取完成"),true);break;}
      const nm=S.newMission;
      if(!nm.title.trim()||!nm.goal.trim()){toast(uiLabel("请填写任务标题与核心目标"),true);break;}
      if(!nm.parts.length || nm.parts.some(id=>!overviewData.agents.some(a=>a.agent_id===id))){
        toast(uiLabel("参与成员已变化，请核对后重新下发"),true);break;
      }
      S.submitting=true;
      btn.disabled=true;
      try{
        const md=await meshPost("/api/missions",{
          title:nm.title.trim(),participants:nm.parts,files:filePayload("new"),
          brief:{goal:nm.goal.trim(),scope:nm.scope.trim(),workdir:(nm.workdir||"").trim(),
                 mounts:draftMounts(),acceptance:nm.accept.trim(),max_reply_chars:nm.limit?Number(nm.limit):null,
                 candidate_write_paths:nm.paths.trim()}
        });
        forgetFiles("new");
        const mid=md.mission.mission_id;
        setMissionPref(mid, {
          auto:!nm.manual,includeReview:nm.includeReview,
          lead:nm.parts.includes(nm.lead)?nm.lead:nm.parts[0],
          dispatchMode:nm.dispatch||"interactive",
          candidatePaths:nm.paths.trim()?"pending":""
        });
        S.newMission={
          title:"",goal:"",scope:"",accept:"",paths:"",workdir:"",
          parts:(overviewData.agents||[]).map(a=>a.agent_id),
          includeReview:nm.includeReview,manual:nm.manual,
          lead:"antigravity",dispatch:"interactive"
        };
        if(S.mode==="new_mission"){
          S.mode="mission";
          S.missionId=mid;
          S.threadId=md.mission.thread_id;
          S.missionTab="dialogue";
          activeMissionDetail=null;
          lastMainHash="";
        }
        try{
          await meshPost("/api/missions/"+encodeURIComponent(mid)+"/propose",{dispatch_mode:nm.dispatch||"interactive"});
          toast(nm.manual?uiLabel("方案征集中，后续步骤请手动确认"):uiLabel("任务书已下发，正在征集方案"));
        }catch(err){
          setMissionPref(mid,{auto:false});
          toast(uiLabel("任务已创建，征集未确认。请核对方案页后重试。")+uiNotice(err.message),true);
          if(S.missionId===mid)S.missionTab="proposals";
        }
        await refresh("top");
      }catch(err){toast(uiLabel("创建任务失败，重试前请核对任务列表。")+uiNotice(err.message),true);}
      finally{S.submitting=false;btn.disabled=false;renderUI(false);}
      break;
    }
    case "submit-new-agent": {
      var na = S.newAgent;
      if (!na.id.trim() || !na.name.trim()) { toast(uiLabel("请填写智能体 ID 与显示名称"), true); break; }
      var agr = await fetch("/api/agents", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          agent_id: na.id.trim(),
          display_name: na.name.trim(),
          color: na.color,
          transport: na.transport,
          default_role: (na.role ?? uiLabel("专项研发与交叉审查")).trim()
        })
      });
      var agd = await agr.json();
      if (!agr.ok) { toast(agd.error || uiLabel("注册智能体失败"), true); break; }
      S.createdAgentResult = agd;
      toast(uiLabel("节点 ") + agd.agent.display_name + uiLabel(" 已注册入网"));
      lastMainHash = "";
      await refresh(true);
      break;
    }
    case "agy-dispatch": {
      const enable=!overviewData.agy_model.dispatch;
      if(enable && !confirm(uiLabel("允许反重力接收待处理任务并在原生客户端运行？可能产生模型费用，执行权限由宿主控制。")))break;
      try{await meshPost("/api/agy-dispatch",{enabled:enable});await refresh(true);}
      catch(e){toast(e.message,true);}
      break;
    }
    case "toggle-agent-auto-sync": {
      var syncState = overviewData.agent_auto_sync?.[val];
      if (!syncState || S.connectingTarget) break;
      var enableSync = !syncState.enabled;
      S.connectingTarget = val;
      renderUI(false);
      try {
        var syncResp = await fetch("/api/agents/auto-sync", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ agent_id: val, enabled: enableSync })
        });
        var syncData = await syncResp.json();
        if (!syncResp.ok) toast(syncData.error || uiLabel("切换自动同步失败"), true);
        else {
          overviewData.agent_auto_sync = syncData.agent_auto_sync;
          toast(actorOf(val).name + (enableSync ? uiLabel(" 已开启自动同步") : uiLabel(" 已暂停自动同步")));
        }
      } catch (err) {
        toast(uiLabel("切换自动同步失败：") + err, true);
      } finally {
        S.connectingTarget = null;
        renderUI(false);
        await refresh(false);
      }
      break;
    }
    case "open-codex-thread": {
      toast(uiLabel("正在打开 Codex 桌面端…"));
      var sr = await fetch("/api/codex/open-desktop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({thread_id: S.threadId || ""})
      });
      if (!sr.ok) toast((await sr.json()).error || uiLabel("打开桌面会话失败"), true);
      else toast(uiLabel("已发送打开 Codex 的请求"));
      break;
    }
    case "open-tui": {
      var agId = btn.dataset.ag || "codex";
      var tr = await fetch("/api/cli/open-tui", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ agent_id: agId, thread_id: S.threadId || "" })
      });
      if (!tr.ok) toast((await tr.json()).error || uiLabel("启动接管终端失败"), true);
      else toast(uiLabel("已弹出 ") + actorOf(agId).name + uiLabel(" 原生交互终端接管窗口"));
      break;
    }
    case "remove-agent": {
      var rar = await fetch("/api/agents/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ agent_id: val })
      });
      var rad = await rar.json();
      if (!rar.ok) toast(rad.error || uiLabel("移除节点失败"), true);
      else {
        S.newMission.parts = S.newMission.parts.filter(function(id) { return id !== val; });
        toast(uiLabel("测试/自定义节点 ") + val + uiLabel(" 已移除"));
        lastDrawerHash = "";
        lastMainHash = "";
        await refresh(true);
      }
      break;
    }
    case "toggle-env-form": {
      S.showEnvForm = !S.showEnvForm;
      if (S.showEnvForm) S.envDraft = null;
      lastDrawerHash = "";
      renderUI(true);
      break;
    }
    case "toggle-integration": {
      if (S.connectingTarget) break;
      var tgt = btn.dataset.target || "all";
      var conn = btn.dataset.connect === "1";
      S.connectingTarget = tgt;
      lastDrawerHash = "";
      renderUI(true);
      try {
        var ir = await fetch("/api/integrations/toggle", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target: tgt, connect: conn })
        });
        var idata = await ir.json();
        if (!ir.ok) toast(idata.error || uiLabel("环境挂载操作失败"), true);
        else if (idata.message) toast(idata.message);
        else toast((tgt === "all" ? uiLabel("全部已探测智能体") : tgt) + (conn ? uiLabel(" 已成功一键挂载") : uiLabel(" 已安全解除挂载")));
      } catch (err) {
        toast(uiLabel("挂载请求异常: ") + err, true);
      } finally {
        S.connectingTarget = null;
        lastDrawerHash = "";
        await refresh(true);
      }
      break;
    }
    case "save-config": {
      var payloadCfg = ensureEnvDraft();
      var cr = await fetch("/api/config/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payloadCfg)
      });
      var cdata = await cr.json();
      if (!cr.ok) toast(cdata.error || uiLabel("保存路径配置失败"), true);
      else {
        S.envDraft = null;
        toast(uiLabel("运行环境路径已保存并重新探测"));
        lastDrawerHash = "";
        await refresh(true);
      }
      break;
    }
    case "reset-config": {
      var rr = await fetch("/api/config/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ python_exe: "", node_exe: "", codex_exe: "", dsh_entry: "", dsh_home: "", codex_home: "", agy_config_dir: "" })
      });
      if (!rr.ok) toast(uiLabel("重置失败"), true);
      else {
        S.envDraft = null;
        toast(uiLabel("已恢复全自动环境探测"));
        lastDrawerHash = "";
        await refresh(true);
      }
      break;
    }
  }
});

async function scheduleNextRefresh() {
  var hasLive = (overviewData.live_stream_count || 0) > 0 ||
    ((activeMissionDetail?.live_streams || []).length > 0) ||
    ((activeThreadDetail?.live_streams || []).length > 0);
  setTimeout(async function() {
    await refresh(false);
    scheduleNextRefresh();
  }, hasLive ? 600 : 1500);
}
refresh("top").then(function() { scheduleNextRefresh(); });
</script>
</body>
</html>
"""


HTML_PAGE = HTML_PAGE.replace("<script>", "<script>" + UI_SCRIPT + WORKSPACE_UI + CONTROLS, 1)

def agy_model_status():
    return agy_model_status_v2(state_dir=STATE_DIR)


def diagnostic_snapshot(bus):
    """Export only fixed labels, numeric counts and runtime versions."""
    import platform
    import sqlite3
    import sys

    with bus._connect() as conn:
        counts = dict(conn.execute("SELECT status, COUNT(*) FROM mission_jobs GROUP BY status"))
        expired = conn.execute("SELECT COUNT(*) FROM delivery_claims WHERE expires_at <= ?", (time.time(),)).fetchone()[0]
        denied = conn.execute("SELECT COUNT(*) FROM mission_jobs WHERE error LIKE '%WinError 5%'").fetchone()[0]
        denied_events = conn.execute("SELECT COUNT(*) FROM messages WHERE kind='status' AND body LIKE '%WinError 5%'").fetchone()[0]
        err_rows = [r[0] for r in conn.execute("SELECT error FROM mission_jobs WHERE error IS NOT NULL AND error != ''").fetchall()]
    error_categories: Dict[str, int] = {}
    for err_txt in err_rows:
        code = classify_error(err_txt)["code"]
        error_categories[code] = error_categories.get(code, 0) + 1
    return {
        "mesh": APP_VERSION, "platform": sys.platform, "os_release": platform.release(),
        "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
        "packaged": bool(getattr(sys, "frozen", False)),
        "plugins": {k: v["status"] for k,v in plugin_preflight(get_config()).items()},
        "jobs": {k: counts.get(k, 0) for k in ("queued","running","awaiting_reply","completed","failed","retried")},
        "expired_claims": expired, "winerror5_jobs": denied, "winerror5_status_events": denied_events,
        "error_categories": error_categories,
    }


class MeshHTTPServer(ThreadingHTTPServer):
    if os.name == "nt":
        allow_reuse_address = False
        allow_reuse_port = False

    def server_bind(self) -> None:
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class BridgeGUIHandler(BaseHTTPRequestHandler):
    bus: BridgeBus
    codex_worker: CodexAppServerBridge
    cli_worker: UniversalCliStreamBridge | None = None
    last_ui_heartbeat: float = 0.0
    browser_token = secrets.token_urlsafe(32)

    def _agent_sync_states(self, discovered: list[Dict[str, Any]], cfg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        states = {}
        for agent in discovered:
            if not agent.get("detected") or not agent.get("connected") or not agent.get("auto_stream"):
                continue
            agent_id = agent["agent_id"]
            enabled = agent_auto_sync_enabled(agent_id, cfg["overrides"])
            if agent_id == "codex":
                listener = self.codex_worker.enabled
                desktop = cfg["codex_open_completed"]
                enabled = listener and desktop
                state = "partial" if listener != desktop else "on" if enabled else "off"
                if state == "partial":
                    detail = "Mesh 回传已启用，桌面同步待开启" if listener else "桌面同步已配置，Mesh 监听待开启"
                else:
                    detail = "任务期间保留会话，验收结项后定位桌面"
            elif agent_id in ("dsh", "ds-bot"):
                blocks = list(_cordis_stream_blocks(agent_id, cfg))
                enabled = enabled and (not blocks or any("disabled: true" not in block for _, _, block, _ in blocks))
                state = "on" if enabled else "off"
                detail = "插件已上报模型目录" if agent_id in mesh_native.live_hosts() else "尚未收到模型目录，更新插件后请重启宿主"
            elif agent_id == "antigravity":
                state = "on" if enabled else "off"
                detail = "同步已绑定会话的回复"
            elif agent_id == "claude-code" and agent.get("transport") == "cli_stream" and self.cli_worker:
                enabled = enabled and self.cli_worker.enabled
                state = "on" if enabled else "off"
                detail = "通过 CLI 自动接单和回传（只读）"
            else:
                continue
            states[agent_id] = {"enabled": enabled, "state": state, "detail": detail,
                                "listening": listener if agent_id == "codex" else enabled}
        return states

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(15)

    def _authorize(self, path: str) -> bool:
        host = self.headers.get("Host", "").lower()
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
        if port == 80:
            hosts.update({"127.0.0.1", "localhost", "[::1]"})
        origin = self.headers.get("Origin")
        if host not in hosts or (origin and origin != f"http://{host}") or self.headers.get("Sec-Fetch-Site") == "cross-site":
            self._send_json({"ok": False, "error": "Request origin rejected"}, status=403)
            return False
        if self.command == "GET" and path in ("/", "/index.html", "/api/health"):
            return True
        agent = re.fullmatch(r"/api/mesh/([a-z0-9][a-z0-9_-]{0,63})/[a-z]+", path)
        agent_id = agent[1] if agent else "dsh" if path.startswith("/api/dsh/") and path.rsplit("/", 1)[-1] in {"poll", "bind", "guidance", "stream", "reply", "claim", "ack", "fail"} else None
        if agent_id:
            expected = f"Bearer {mesh_agent_token(agent_id)}"
            supplied = self.headers.get("Authorization", "")
        else:
            expected = self.browser_token
            supplied = self.headers.get("X-Mesh-Session", "")
        if hmac.compare_digest(supplied.encode(), expected.encode()):
            return True
        self._send_json({"ok": False, "error": "Mesh authentication required"}, status=401)
        return False

    def log_message(self, format: str, *args: Any) -> None:
        return

    def handle_one_request(self) -> None:
        # A host closing an unused pooled connection may reset the socket
        # before sending a request line. Don't hide an in-progress handler error.
        self.raw_requestline = b""
        try:
            super().handle_one_request()
        except (ConnectionResetError, ConnectionAbortedError):
            if self.raw_requestline:
                raise
            self.close_connection = True

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        try:
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            self.close_connection = True

    def _finish_early_response(self) -> None:
        """Let the client receive the status even when a small POST is still arriving."""
        self.close_connection = True
        # Closing with unread bytes can reset the socket on Windows. The response
        # is already on the wire. Discard at most one chunk, without parsing it.
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > 0:
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(0.1)
                self.rfile.read1(min(length, 64 * 1024))
        except (ValueError, OSError):
            pass

    def _read_json(self) -> Any:
        if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
            raise ValueError("Expected application/json")
        length = int(self.headers.get("Content-Length", "0"))
        upload = urlparse(self.path).path in ("/api/zip-preview", "/api/send", "/api/missions")
        if not 0 < length <= (18 * 1024**2 if upload else 1_048_576):
            raise ValueError("Invalid request size")
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Expected a JSON object")
        return payload

    # ---------------- Universal Mesh Handlers (works for dsh, codex, antigravity, or ANY future agent!)
    def _handle_mesh_poll(self, agent_id: str) -> None:
        ag = agent_id.lower().strip()
        if ag not in set(self.bus.registered_agent_ids()):
            self._send_json({"ok": False, "error": "Agent is not registered"}, status=403)
            return
        enabled = agent_auto_sync_enabled(ag)
        self.bus.touch_presence(ag, status="listening" if enabled else "idle", note=f"{ag}-mesh-streaming" if enabled else "auto-sync-paused")
        direct_msgs = self.bus.fetch_inbox(ag, unread_only=True, mark_read=False, limit=25, direct_only=True) if enabled else []
        peer_sessions = {}
        for m in direct_msgs:
            ps = self.bus.get_peer_session(m["thread_id"], ag)
            if ps:
                peer_sessions[m["thread_id"]] = ps
        bindings = {}
        with self.bus._connect() as conn:
            for row in conn.execute("SELECT native_session_id, thread_id FROM peer_sessions WHERE harness = ?", (ag,)):
                bindings[row["native_session_id"]] = row["thread_id"]
        self._send_json({"ok": True, "model_change":mesh_native.cordis_command(ag) if self.headers.get("X-Mesh-Models")!="separate" else None, "agent_id": ag, "messages": direct_msgs, "peer_sessions": peer_sessions, "bindings": bindings})

    def _mesh_message(self, agent_id: str, payload: Dict[str, Any], key: str = "in_reply_to") -> Dict[str, Any]:
        msg = self.bus.get_message(payload.get(key) or "")
        if not msg or msg["recipient"] != agent_id or msg["thread_id"] != payload.get("thread_id"):
            raise ValueError("Message does not belong to this agent and thread")
        return msg

    def _mesh_binding(self, agent_id: str, payload: Dict[str, Any]) -> None:
        binding = self.bus.get_peer_session(payload["thread_id"], agent_id)
        if not binding or binding["native_session_id"] != payload.get("session_id"):
            raise ValueError("Native session does not match the current agent binding")

    def _handle_mesh_delivery(self, agent_id: str, action: str, payload: Dict[str, Any]) -> None:
        msg = self._mesh_message(agent_id, payload, "message_id")
        mid = msg["message_id"]
        if action == "claim":
            claim_id = self.bus.claim_delivery(agent_id, mid) if agent_auto_sync_enabled(agent_id) else None
            self._send_json({"ok": True, "claim_id": claim_id})
            return
        claim_id = str(payload.get("claim_id") or "")
        if action == "fail":
            if not self.bus.fail_delivery(agent_id, mid, claim_id, str(payload.get("error") or "投递失败")):
                self._send_json({"ok": False, "error": "Delivery claim expired or is invalid"}, status=409)
                return
            self._send_json({"ok": True})
            return
        if msg["delivery_status"] == "replied" or (action == "ack" and msg["delivery_status"] == "read"):
            self._send_json({"ok": True})
            return
        if not self.bus.confirm_delivery(agent_id, mid, claim_id, allow_expired=True):
            self._send_json({"ok": False, "error": "Delivery claim expired or is invalid"}, status=409)
            return
        self._send_json({"ok": True})

    def _handle_mesh_bind(self, agent_id: str, payload: Dict[str, Any]) -> None:
        msg = self._mesh_message(agent_id, payload, "message_id")
        if not self.bus.has_delivery_claim(agent_id, msg["message_id"], payload.get("claim_id") or ""):
            raise ValueError("Binding requires a current message claim")
        native_id = payload.get("native_session_id")
        if not isinstance(native_id, str) or not re.fullmatch(r"[\w-]{1,128}", native_id, re.ASCII):
            raise ValueError("Invalid native session ID")
        current = self.bus.get_peer_session(payload["thread_id"], agent_id)
        if current:
            if current["native_session_id"] != native_id:
                raise ValueError("Existing native session binding cannot be replaced implicitly")
            self._send_json({"ok": True})
            return
        self.bus.set_peer_session(
            payload["thread_id"],
            agent_id.lower().strip(),
            payload["native_session_id"],
            str(resolve_safe_workspace_dir("MeshBridge", agent_id)),
        )
        self._send_json({"ok": True})

    def _handle_mesh_guidance(self, agent_id: str, payload: Dict[str, Any]) -> None:
        ag = agent_id.lower().strip()
        self._mesh_binding(ag, payload)
        if not agent_auto_sync_enabled(ag):
            self._send_json({"ok": True, "skipped": True})
            return
        g_msg = self.bus.send_message(
            sender="user",
            recipient=ag,
            kind="guidance",
            subject=f"[{ag} 端内人工指导]",
            body=payload["user_instruction"],
            thread_id=payload["thread_id"],
            authorization_source=f"In-window user guidance inside {ag}",
            allow_duplicate=True,
        )
        self.bus.ack_messages(ag, [g_msg["message_id"]])
        self._send_json({"ok": True, "message": g_msg})

    def _handle_mesh_reply(self, agent_id: str, payload: Dict[str, Any]) -> None:
        with self.bus.transaction():
            result = self._save_mesh_reply(agent_id, payload)
        self._send_json(result)

    def _save_mesh_reply(self, agent_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        ag = agent_id.lower().strip()
        tid = payload["thread_id"]
        in_reply_to = payload.get("in_reply_to")
        self._mesh_binding(ag, payload)
        if payload.get("is_guidance_reply") and not agent_auto_sync_enabled(ag):
            return {"ok": True, "skipped": True}
        parent = self._mesh_message(ag, payload) if in_reply_to else None
        if not parent and not payload.get("is_guidance_reply"):
            raise ValueError("A reply must reference a delivered message")
        if in_reply_to and not payload.get("is_guidance_reply"):
            existing_rep = self.bus.find_reply(in_reply_to)
            if existing_rep and existing_rep.get("sender") == ag:
                self.bus.finish_http_delivery(ag, in_reply_to)
                m = self.bus.get_mission_by_thread(tid)
                if m:
                    collect_phase_messages(self.bus, m)
                return {"ok": True, "message": existing_rep, "deduplicated": True}
            if payload.get("failed"):
                existing_failure = self.bus.find_delivery_failure(in_reply_to, ag)
                if existing_failure:
                    return {"ok": True, "message": existing_failure, "deduplicated": True}
            if parent["delivery_status"] == "unread":
                raise ValueError("Reply requires an acknowledged delivery")
        recipient = parent["sender"] if parent else "user"
        msg = self.bus.send_message(
            sender=ag,
            recipient=recipient,
            kind="status" if payload.get("is_guidance_reply") or payload.get("failed") else "reply",
            in_reply_to=in_reply_to,
            subject=f"[{ag} 执行失败]" if payload.get("failed") else f"[{ag} 已采纳端内指导]" if payload.get("is_guidance_reply") else f"[{ag} 端内流式回复]",
            body=payload["body"],
            thread_id=tid,
            authorization_source=f"Live {ag} mesh streaming reply",
            allow_duplicate=True,
        )
        if in_reply_to:
            self.bus.finish_http_delivery(ag, in_reply_to)
        if payload.get("actual_model"):
            self.bus.record_model_trace(
                ag,
                thread_id=tid,
                actual_model=str(payload.get("actual_model") or ""),
                actual_effort=str(payload.get("actual_effort") or ""),
            )
        m = self.bus.get_mission_by_thread(tid)
        if m:
            collect_phase_messages(self.bus, m)
        return {"ok": True, "message": msg}

    def _handle_mesh_stream(self, agent_id: str, payload: Dict[str, Any]) -> None:
        ag = agent_id.lower().strip()
        self._mesh_binding(ag, payload)
        if payload.get("in_reply_to"):
            self._mesh_message(ag, payload)
        elif not agent_auto_sync_enabled(ag):
            self._send_json({"ok": True, "skipped": True})
            return
        row = self.bus.upsert_live_stream(
            payload["thread_id"],
            ag,
            body=str(payload.get("body") or ""),
            mode=str(payload.get("mode") or "replace"),
            phase=str(payload.get("phase") or "streaming"),
            status_note=str(payload.get("status_note") or f"{ag} 端内正在流式生成…"),
            in_reply_to=payload.get("in_reply_to"),
        )
        self._send_json({"ok": True, "live_stream": row})

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if not self._authorize(path):
            return
        if path == "/api/health":
            from bridge_config import ROOT as install_root
            self._send_json({"ok": True, "service": "ai-harness-mesh", "version": APP_VERSION, "install_root": str(install_root)})
            return

        if path in ("/", "/index.html"):
            BridgeGUIHandler.last_ui_heartbeat = time.time()
            auth_script = ("<script>const meshFetch = window.fetch.bind(window); window.fetch = (url, options = {}) => {"
                           "if (new URL(url, location.href).origin !== location.origin) return meshFetch(url, options);"
                           "const headers = new Headers(options.headers); headers.set('X-Mesh-Session', "
                           + json.dumps(self.browser_token) + "); return meshFetch(url, {...options, headers}); };</script>")
            body = HTML_PAGE.replace("</head>", auth_script + "</head>", 1).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Length", str(len(body)))
            try:
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                self.close_connection = True
            return

        if path == "/api/overview":
            BridgeGUIHandler.last_ui_heartbeat = time.time()
            cfg = get_config()
            qs = parse_qs(parsed.query)
            inc_arch = qs.get("include_archived", ["0"])[0] == "1"
            discovered = discover_all_agents(cfg)
            active_agents = self.bus.sync_catalog_roster(discovered)
            checks = plugin_preflight(cfg) if qs.get("preflight") == ["1"] else {}
            sync_states = self._agent_sync_states(discovered, cfg)
            readiness_map = evaluate_all_readiness(
                self.bus,
                cfg=cfg,
                discovered=discovered,
                plugin_checks=checks or None,
                sync_states=sync_states,
            )
            self._send_json(
                {
                    "bus": self.bus.bus_summary(),
                    "agents": active_agents,
                    "all_known_agents": self.bus.list_agents(include_disabled=True),
                    "discovered_agents": discovered,
                    "agy_model": agy_model_status(),
                    "model_hosts": mesh_native.live_hosts(),
                    "plugin_checks": checks,
                    "readiness": readiness_map,
                    "agent_auto_sync": sync_states,
                    "presence": self.bus.list_presence(),
                    "dsh_plugin": _get_dsh_plugin_status(),
                    "codex_mesh": {"enabled": self.codex_worker.enabled, "open_completed": cfg["codex_open_completed"]},
                    "cli_mesh": {"enabled": bool(self.cli_worker and self.cli_worker.enabled)},
                    "live_stream_count": len(self.bus.list_live_streams()),
                    "integrations": get_integrations_status(cfg),
                    "missions": self.bus.list_missions(limit=50),
                    "threads": self.bus.list_threads(status="archived" if inc_arch else "open", limit=50),
                    "config": {
                        "bridge_root": cfg["bridge_root"],
                        "state_dir": cfg["state_dir"],
                        "console_url": cfg["console_url"],
                        "max_hops": cfg["max_hops"],
                        "python_exe": cfg.get("python_exe") or "",
                        "node_exe": cfg.get("node_exe") or "",
                        "codex_exe": cfg.get("codex_exe") or "",
                        "dsh_entry": cfg.get("dsh_entry") or "",
                        "dsh_home": cfg.get("dsh_home") or "",
                        "codex_home": cfg.get("codex_home") or "",
                        "agy_config_dir": cfg.get("agy_config_dir") or "",
                        "agy_sidebar_cmd": _format_shell_cmd(get_self_invocation("agy-sidebar")),
                    },
                }
            )
            return

        if path == "/api/diff":
            qs = parse_qs(parsed.query)
            target_p = (qs.get("path", [""])[0] or "").strip()
            mid = (qs.get("mission_id", [""])[0] or "").strip()
            self._send_json(_inspect_git_diff(target_p, self.bus, mid))
            return

        if path == "/api/diagnostics":
            self._send_json(diagnostic_snapshot(self.bus))
            return

        if path == "/api/readiness":
            cfg = get_config()
            qs = parse_qs(parsed.query)
            agent_id = (qs.get("agent_id", [""])[0] or "").strip().lower()
            mode = (qs.get("dispatch_mode", ["interactive"])[0] or "interactive").strip().lower()
            req_write = qs.get("requires_write", ["0"])[0] == "1"
            discovered = discover_all_agents(cfg)
            sync_states = self._agent_sync_states(discovered, cfg)
            if agent_id:
                discovered_map = {str(d["agent_id"]).lower(): d for d in discovered if d.get("agent_id")}
                self._send_json({
                    "ok": True,
                    "readiness": evaluate_agent_readiness(
                        self.bus, agent_id, cfg=cfg, discovered_map=discovered_map,
                        sync_states=sync_states, dispatch_mode=mode, requires_write=req_write,
                    ),
                })
            else:
                self._send_json({
                    "ok": True,
                    "readiness": evaluate_all_readiness(
                        self.bus, cfg=cfg, discovered=discovered, sync_states=sync_states,
                        dispatch_mode=mode, requires_write=req_write,
                    ),
                })
            return

        if path == "/api/track":
            qs = parse_qs(parsed.query)
            ident = (qs.get("id", [""])[0] or "").strip()
            try:
                self._send_json(query_tracking_status(self.bus, ident))
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=404)
            return

        if path.startswith("/api/missions/") and path.endswith("/recovery"):
            mid = path.split("/api/missions/", 1)[1].rsplit("/recovery", 1)[0].strip("/")
            try:
                self._send_json(inspect_mission_recovery(self.bus, mid))
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=404)
            return

        if path == "/api/agents":
            self._send_json({"ok": True, "agents": self.bus.list_agents()})
            return

        if path == "/api/dsh/poll":
            self._handle_mesh_poll("dsh")
            return

        if re.fullmatch(r"/api/mesh/[a-z0-9_-]+/modelpoll",path):
            self._send_json({"model_change":mesh_native.cordis_command(path.split("/")[3])})
            return
        if path.startswith("/api/mesh/") and path.endswith("/poll"):
            ag = path.split("/api/mesh/", 1)[1].rsplit("/poll", 1)[0]
            self._handle_mesh_poll(ag)
            return

        if path.startswith("/api/missions/"):
            mid = path.split("/api/missions/", 1)[1].strip("/")
            m = self.bus.get_mission(mid)
            if not m:
                self._send_json({"ok": False, "error": f"Mission '{mid}' not found"}, status=404)
                return
            self._send_json(mesh_directives.annotate(self.bus, collect_phase_messages(self.bus, m)))
            return

        if path.startswith("/api/thread/"):
            tid = path.split("/api/thread/", 1)[1].strip("/")
            qs = parse_qs(parsed.query)
            after_seq = int(qs.get("after_seq", ["0"])[0])
            try:
                data = self.bus.get_thread(tid, after_seq=after_seq)
                data["receipts"] = self.bus.list_receipts(tid)
                data["mission"] = self.bus.get_mission_by_thread(tid)
                mesh_directives.annotate(self.bus, data)
                self._send_json(data)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=404)
            return

        self._send_json({"ok": False, "error": "Not found"}, status=404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if not self._authorize(path):
            self._finish_early_response()
            return
        try:
            payload = self._read_json()
        except (ValueError, OSError) as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=400)
            return

        try:
            if path == "/api/agents":
                ag = self.bus.register_agent(
                    agent_id=payload.get("agent_id", ""),
                    display_name=payload.get("display_name", ""),
                    color=payload.get("color", "#38bdf8"),
                    transport=payload.get("transport", "mcp_stdio"),
                    default_role=payload.get("default_role", "协作智能体"),
                )
                self._send_json({"ok": True, "agent": ag, "onboarding": _build_onboarding_snippets(ag["agent_id"])})
                return

            if path == "/api/agents/delete":
                res = self.bus.unregister_agent(payload.get("agent_id", ""))
                self._send_json({"ok": True, **res})
                return

            if path == "/api/zip-preview":
                self._send_json({"names": mesh_inputs.zip_index(mesh_inputs.decode(payload))})
                return
            if path == "/api/codex/shared-sessions":
                self._send_json(mesh_native.shared_codex())
                return
            if path == "/api/agy-model":
                model = agy_model_id(payload.get("model"))
                if payload.get("previous") != agy_model_status()["model"]:
                    raise ValueError("派发模型已变化，请刷新")
                save_overrides({"agy_dispatch_model":model})
                self.bus.record_model_trace(
                    "antigravity",
                    requested_model=model,
                    next_pending_model=model,
                    verification="dispatch_only",
                )
                self._send_json(agy_model_status())
                return
            if path == "/api/agy-dispatch":
                if type(payload.get("enabled")) is not bool:
                    raise ValueError("请选择主动派发状态")
                if "AI_BRIDGE_ANTIGRAVITY_AUTODISPATCH" in os.environ:
                    raise ValueError("主动派发由环境变量控制")
                save_overrides({"agy_autodispatch":payload["enabled"]})
                self._send_json(agy_model_status())
                return
            if path == "/api/native-models":
                agent = payload["agent"]
                thread = payload.get("thread")
                change = payload.get("change")
                res = mesh_native.sync(self.bus, agent, thread, change)
                scope_tid = thread or ""
                if change:
                    cur = res.get("current") or {}
                    stored_trace = self.bus.record_model_trace(
                        agent,
                        thread_id=scope_tid,
                        requested_model=str(cur.get("model") or ""),
                        requested_effort=str(cur.get("effort") or ""),
                        next_pending_model=str(cur.get("model") or ""),
                        next_pending_effort=str(cur.get("effort") or ""),
                        verification="readback_confirmed",
                    )
                else:
                    stored_trace = self.bus.get_model_trace(agent, scope_tid)
                self._send_json(
                    enrich_native_model_result(
                        agent, thread, res, written=bool(change), stored_trace=stored_trace
                    )
                )
                return
            if path.startswith("/api/missions/") and path.endswith("/verify-delivery"):
                mid = path.split("/api/missions/", 1)[1].rsplit("/verify-delivery", 1)[0].strip("/")
                m = self.bus.get_mission(mid)
                if not m:
                    self._send_json({"ok": False, "error": f"Mission '{mid}' not found"}, status=404)
                    return
                mounts = (m.get("brief") or {}).get("mounts") or []
                if not mounts:
                    raise ValueError("任务未挂载目录，无法执行目录实写核验")
                mount_paths = {str(Path(item["path"]).resolve()).lower(): str(Path(item["path"]).resolve()) for item in mounts if item.get("path")}
                req_ro = payload.get("ro_roots")
                if req_ro is None:
                    ro_roots = [str(Path(item["path"]).resolve()) for item in mounts if item.get("mode") == "RO"]
                else:
                    ro_roots = []
                    for item in req_ro:
                        norm = str(Path(item).resolve())
                        if norm.lower() not in mount_paths:
                            raise ValueError("只读核验目录必须属于本任务已挂载的目录范围")
                        ro_roots.append(norm)
                charter = m.get("charter") or {}
                all_grants = []
                for mem in charter.get("members") or []:
                    all_grants.extend(mem.get("allowed_write_paths") or [])
                req_rw = payload.get("rw_roots")
                rw_candidates = list(dict.fromkeys(all_grants)) if req_rw is None else req_rw
                rw_roots = validate_write_paths(mounts, rw_candidates, grants=all_grants) if rw_candidates else []
                if not rw_roots:
                    raise ValueError("任务章程未授权可写目录，无法执行实写核验")
                server_baseline = charter.get("ro_baseline")
                if server_baseline:
                    effective_ro_snap = {k: {fk: tuple(fv) for fk, fv in v.items()} for k, v in server_baseline.items()}
                    baseline_source = "server_charter_snapshot"
                elif payload.get("ro_snapshots"):
                    effective_ro_snap = payload.get("ro_snapshots")
                    baseline_source = "caller_supplied"
                else:
                    effective_ro_snap = None
                    baseline_source = "none"
                result = verify_write_delivery(
                    ro_roots=ro_roots,
                    rw_roots=rw_roots,
                    expected_files=payload.get("expected_files") or [],
                    ro_snapshots=effective_ro_snap,
                    failure_text=str(payload.get("failure_text") or ""),
                )
                result["ro_baseline_source"] = baseline_source
                self._send_json(result)
                return
            if path == "/api/workspace/validate":
                self._send_json({"mounts": normalize_mounts(payload.get("mounts"))})
                return
            if path == "/api/workspace/pick":
                self._send_json({"path": pick_folder(payload.get("language"))})
                return
            if path == "/api/missions":
                brief = dict(payload.get("brief") or {})
                brief["mounts"] = normalize_mounts(brief.get("mounts"))
                limit = brief.get("max_reply_chars")
                if limit is not None and (type(limit) is not int or not 1 <= limit <= 50000):
                    raise ValueError("回复字数上限须为 1 至 50000 的整数")
                participants = payload.get("participants", self.bus.registered_agent_ids())
                if not isinstance(participants, list) or not participants or not all(isinstance(x, str) and x.strip() for x in participants):
                    raise ValueError("请至少选择一名参与成员")
                participants = [x.strip().lower() for x in participants]
                if len(participants) != len(set(participants)):
                    raise ValueError("参与成员不可重复")
                with mesh_inputs.staged_files(payload.get("files")) as files, self.bus.transaction():
                    brief["attachments"] = files
                    brief["goal"] = mesh_inputs.with_files(brief.get("goal", ""), files)
                    m = self.bus.create_mission(
                        title=payload.get("title", ""),
                        brief=brief,
                        participants=participants,
                    )
                self._send_json({"ok": True, "mission": m})
                return

            if path.startswith("/api/missions/") and path.endswith("/control"):
                mid = path.split("/api/missions/",1)[1].rsplit("/control",1)[0]
                result = mission_control(self.bus,mid,payload.get("action"),payload.get("job_id"),
                                         payload.get("replacement"),payload.get("receipt"))
                if payload.get("action") == "resolve" and get_config()["codex_open_completed"]:
                    session = self.bus.get_peer_session(result["mission"]["thread_id"], "codex")
                    if session and "codex" in mesh_directives.recipients(result["mission"]):
                        try:
                            result["desktop_opened"] = bool(open_thread_in_codex_desktop(session["native_session_id"]))
                        except OSError:
                            result["desktop_opened"] = False
                self._send_json(result)
                return
            if path.startswith("/api/missions/") and path.endswith("/retry"):
                mid = path.split("/api/missions/", 1)[1].rsplit("/retry", 1)[0]
                self._send_json(
                    retry_job(
                        self.bus,
                        mid,
                        payload.get("job_id"),
                        confirm_ambiguous=bool(payload.get("confirm_ambiguous", True)),
                    )
                )
                return

            if path.startswith("/api/missions/") and path.endswith("/propose"):
                mid = path.split("/api/missions/", 1)[1].rsplit("/propose", 1)[0]
                self._send_json(start_proposals(self.bus, mid, dispatch_mode=payload.get("dispatch_mode", "interactive")))
                return

            if path.startswith("/api/missions/") and path.endswith("/review"):
                mid = path.split("/api/missions/", 1)[1].rsplit("/review", 1)[0]
                self._send_json(start_peer_reviews(self.bus, mid, dispatch_mode=payload.get("dispatch_mode", "interactive")))
                return

            if path.startswith("/api/missions/") and path.endswith("/approve"):
                mid = path.split("/api/missions/", 1)[1].rsplit("/approve", 1)[0]
                self._send_json(
                    approve_charter(
                        self.bus, mid,
                        lead=payload.get("lead", ""),
                        members=payload.get("members") or [],
                        notes=payload.get("notes", ""),
                    )
                )
                return

            if path == "/api/threads/archive-tests":
                cnt = self.bus.archive_non_mission_threads()
                self._send_json({"ok": True, "archived_count": cnt})
                return

            if path.startswith("/api/thread/") and path.endswith("/archive"):
                tid = path.split("/api/thread/", 1)[1].rsplit("/archive", 1)[0].strip("/")
                row = self.bus.set_thread_status(tid, payload.get("status", "archived"))
                self._send_json({"ok": True, "thread": row})
                return

            if path == "/api/send":
                self._send_json(mesh_directives.send(self.bus, payload))
                return

            if path == "/api/directives/withdraw":
                self._send_json(mesh_directives.withdraw(self.bus, payload))
                return

            if path == "/api/review":
                self._send_json({"ok": True, "message": self.bus.update_review_status(payload["message_id"], payload["review_status"])})
                return

            if path == "/api/dsh/plugin-toggle":
                enabled = bool(payload.get("enabled", True))
                _set_cordis_plugin_enabled("dsh", enabled, get_config())
                save_agent_auto_sync("dsh", enabled)
                self._send_json({"ok": True, "dsh_plugin": _get_dsh_plugin_status()})
                return

            if path == "/api/agents/auto-sync":
                agent_id = payload.get("agent_id")
                enabled = payload.get("enabled")
                if not isinstance(agent_id, str) or not isinstance(enabled, bool):
                    raise ValueError("需要智能体 ID 和布尔开关值")
                cfg = get_config()
                discovered = discover_all_agents(cfg)
                if agent_id not in self._agent_sync_states(discovered, cfg):
                    raise ValueError("该智能体尚未接入可自动同步的适配器")
                if agent_id == "codex":
                    save_overrides({"codex_open_completed": enabled, "auto_sync_codex": enabled})
                    self.codex_worker.set_enabled(enabled)
                else:
                    if enabled and agent_id in ("dsh", "ds-bot"):
                        blocks = list(_cordis_stream_blocks(agent_id, cfg))
                        if blocks and all("disabled: true" in block for _, _, block, _ in blocks):
                            _set_cordis_plugin_enabled(agent_id, True, cfg)
                    save_agent_auto_sync(agent_id, enabled)
                    if enabled and agent_id == "claude-code" and self.cli_worker and not self.cli_worker.enabled:
                        self.cli_worker.set_enabled(True)
                    if not enabled:
                        self.bus.touch_presence(agent_id, status="idle", note="auto-sync-paused")
                self._send_json({"ok": True, "agent_auto_sync": self._agent_sync_states(discovered, get_config())})
                return

            if path == "/api/codex/mesh-toggle":
                enabled = bool(payload.get("enabled", True))
                save_agent_auto_sync("codex", enabled)
                en = self.codex_worker.set_enabled(enabled)
                self._send_json({"ok": True, "codex_mesh": {"enabled": en}})
                return

            if path == "/api/codex/open-completed":
                enabled = payload.get("enabled")
                if not isinstance(enabled, bool):
                    raise ValueError("enabled 必须是布尔值")
                save_overrides({"codex_open_completed": enabled})
                self._send_json({"ok": True, "open_completed": enabled})
                return

            if path == "/api/integrations/toggle":
                cfg = get_config()
                target = str(payload.get("target") or "all").lower().strip()
                connect = bool(payload.get("connect", True))
                cur_discovered = discover_all_agents(cfg)
                by_id = {d["agent_id"]: d for d in cur_discovered}

                if target == "all":
                    if connect:
                        target_list = [d["agent_id"] for d in cur_discovered if d["detected"]]
                        if not target_list:
                            self._send_json(
                                {
                                    "ok": False,
                                    "error": "未在本机自动探测到已安装的 AI 智能体工具，请先安装对应客户端或使用「+ 自定义节点」。",
                                },
                                status=400,
                            )
                            return
                    else:
                        target_list = [d["agent_id"] for d in cur_discovered if d["connected"]]
                else:
                    if target not in by_id:
                        self._send_json({"ok": False, "error": f"未知智能体标识: {target}"}, status=400)
                        return
                    target_list = [target]

                res: Dict[str, Any] = {}
                hints: list[str] = []
                errors: list[str] = []
                with local_process_lock(STATE_DIR / "setup.lock") as acquired:
                    if not acquired:
                        raise ValueError("另一个挂载或卸载操作正在运行")
                    if connect:
                        res["generated"] = generate_configs()
                    operation = connect_catalog_agent if connect else disconnect_catalog_agent
                    for aid in target_list:
                        r_item = operation(aid, cfg)
                        res[aid] = r_item
                        if r_item.get("error") or (connect and not r_item.get("connected")):
                            errors.append(r_item.get("error") or f"{aid} 接入未生效")
                        elif r_item.get("restart_hint"):
                            hints.append(str(r_item["restart_hint"]))

                self.codex_worker.cfg = get_config()
                refreshed_disc = discover_all_agents(self.codex_worker.cfg)
                active_agents = self.bus.sync_catalog_roster(refreshed_disc)
                updated_status = get_integrations_status(self.codex_worker.cfg)

                if errors:
                    self._send_json(
                        {
                            "ok": False,
                            "error": "；".join(errors),
                            "result": res,
                            "discovered_agents": refreshed_disc,
                            "agents": active_agents,
                            "integrations": updated_status,
                        },
                        status=400,
                    )
                    return

                if connect:
                    mounted = [by_id[a]["display_name"] for a in target_list if res.get(a, {}).get("connected") and a in by_id]
                    msg = f"已开启接入并自动入网：{', '.join(mounted)}"
                    if hints:
                        msg += f"（{hints[0]}）"
                else:
                    unmounted = [by_id[a]["display_name"] for a in target_list if a in by_id]
                    msg = f"已关闭接入并移出活跃候选池：{', '.join(unmounted)}"
                self._send_json(
                    {
                        "ok": True,
                        "message": msg,
                        "result": res,
                        "discovered_agents": refreshed_disc,
                        "agents": active_agents,
                        "integrations": updated_status,
                    }
                )
                return

            if path == "/api/config/save":
                allowed_keys = {
                    "python_exe",
                    "node_exe",
                    "codex_exe",
                    "dsh_entry",
                    "dsh_home",
                    "codex_home",
                    "agy_config_dir",
                    "max_hops",
                }
                clean = {k: v for k, v in payload.items() if k in allowed_keys}
                save_overrides(clean)
                self.codex_worker.request_reconnect()
                self._send_json({"ok": True, "config": get_config(), "integrations": get_integrations_status()})
                return

            if path in ("/api/codex/open-desktop", "/api/codex/refresh-desktop"):
                binding = self.bus.get_peer_session(str(payload.get("thread_id") or ""), "codex")
                sid = binding["native_session_id"] if binding else ""
                if not open_thread_in_codex_desktop(sid):
                    raise RuntimeError("无法打开 Codex 桌面端")
                self._send_json({"ok": True})
                return

            if path == "/api/codex/reconnect":
                self.codex_worker.request_reconnect()
                self._send_json({"ok": True, "pending": True})
                return

            if path in ("/api/codex/open-tui", "/api/cli/open-tui"):
                ag_id = (payload.get("agent_id") or "codex").strip()
                binding = self.bus.get_peer_session(str(payload.get("thread_id") or ""), ag_id)
                if not binding:
                    raise ValueError("当前任务没有此智能体的原生会话绑定")
                self._send_json(open_cli_session_in_terminal(ag_id, binding["native_session_id"], binding["workdir"]))
                return

            if path == "/api/cli/mesh-toggle":
                en = self.cli_worker.set_enabled(bool(payload.get("enabled", True)))
                self._send_json({"ok": True, "cli_mesh": {"enabled": en}})
                return

            if path in ("/api/dsh/claim", "/api/dsh/ack", "/api/dsh/fail"):
                self._handle_mesh_delivery("dsh", path.rsplit("/", 1)[-1], payload)
                return
            # Backwards-compatible `/api/dsh/*` routes
            if path == "/api/dsh/bind":
                self._handle_mesh_bind("dsh", payload); return
            if path == "/api/dsh/guidance":
                self._handle_mesh_guidance("dsh", payload); return
            if path == "/api/dsh/stream":
                self._handle_mesh_stream("dsh", payload); return
            if path == "/api/dsh/reply":
                self._handle_mesh_reply("dsh", payload); return

            # Universal `/api/mesh/<agent_id>/*` routes for ANY agent!
            if path.startswith("/api/mesh/"):
                rest = path.split("/api/mesh/", 1)[1]
                if "/" in rest:
                    ag, action = rest.split("/", 1)
                    if action == "models":
                        if ag not in self.bus.registered_agent_ids():
                            raise ValueError("未注册的智能体")
                        self._send_json(mesh_native.cordis_report(ag,payload)); return
                    if action in ("claim", "ack", "fail"):
                        self._handle_mesh_delivery(ag, action, payload); return
                    if action == "bind":
                        self._handle_mesh_bind(ag, payload); return
                    if action == "guidance":
                        self._handle_mesh_guidance(ag, payload); return
                    if action == "stream":
                        self._handle_mesh_stream(ag, payload); return
                    if action == "reply":
                        self._handle_mesh_reply(ag, payload); return

            self._send_json({"ok": False, "error": "Unknown endpoint"}, status=404)
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=400)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", choices=("127.0.0.1", "localhost"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", default=None)
    args = parser.parse_args()

    bus = BridgeBus(db_path=args.db)
    BridgeGUIHandler.bus = bus
    BridgeGUIHandler.codex_worker = CodexAppServerBridge(db_path=str(bus.db_path))
    BridgeGUIHandler.cli_worker = UniversalCliStreamBridge(db_path=str(bus.db_path))
    server = MeshHTTPServer((args.host, args.port), BridgeGUIHandler)
    print(f"AI Harness Mesh Command Center listening on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        BridgeGUIHandler.codex_worker.shutdown()
        BridgeGUIHandler.cli_worker.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
