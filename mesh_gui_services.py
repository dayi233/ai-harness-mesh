"""Modular backend services extracted from bridge_gui.py (Cordis config, Git diff audit, onboarding, config validation)."""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict

from bridge_bus import BridgeBus, _FORBIDDEN_FILE_NAMES, _SECRET_PATTERNS, is_forbidden_credential_path
from bridge_config import (
    ROOT,
    agent_auto_sync_enabled,
    discover_dsh_profiles,
    get_config,
    get_self_invocation,
    is_dsh_ui_profile,
    mesh_agent_token_file,
    safe_which,
)
from setup_bridge import atomic_config_write

_CORDIS_STREAM_MARKERS = ("mesh-v1-cordis-stream", "dsh-harness-bridge-stream")
_ALLOWED_CONFIG_KEYS = frozenset({
    "python_exe",
    "node_exe",
    "codex_exe",
    "dsh_entry",
    "dsh_home",
    "codex_home",
    "agy_config_dir",
    "max_hops",
})


_EXE_NAME_PATTERNS = {
    "python_exe": re.compile(r"^python(?:\d+(?:\.\d+)*)?$", re.IGNORECASE),
    "node_exe": re.compile(r"^node$", re.IGNORECASE),
    "codex_exe": re.compile(r"^codex$", re.IGNORECASE),
}


def validate_config_overrides(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Validate `/api/config/save` overrides strictly so bad input can never brick `get_config()` or run arbitrary binaries."""
    clean: Dict[str, Any] = {}
    for key, val in payload.items():
        if key not in _ALLOWED_CONFIG_KEYS:
            continue
        if key == "max_hops":
            if val is None or (isinstance(val, str) and not val.strip()):
                clean[key] = None
                continue
            if isinstance(val, (bool, float)):
                raise ValueError("max_hops 必须是 1 至 20 之间的整数")
            if isinstance(val, str) and not val.strip().isdigit():
                raise ValueError("max_hops 必须是 1 至 20 之间的整数")
            try:
                hops = int(val)
            except (TypeError, ValueError):
                raise ValueError("max_hops 必须是 1 至 20 之间的整数") from None
            if not 1 <= hops <= 20:
                raise ValueError("max_hops 必须是 1 至 20 之间的整数")
            clean[key] = hops
        else:
            if val is None:
                clean[key] = None
                continue
            if not isinstance(val, str):
                raise ValueError(f"配置项 '{key}' 必须是字符串")
            if len(val) > 1024 or any(ord(c) < 32 for c in val):
                raise ValueError(f"配置项 '{key}' 包含无效字符或长度超限")
            stripped = val.strip()
            if stripped:
                if stripped.startswith("\\\\") or stripped.startswith("//"):
                    raise ValueError(f"配置项 '{key}' 不允许使用网络共享 UNC 路径")
                raw_p = Path(stripped).expanduser()
                if not raw_p.is_absolute() or ".." in raw_p.parts:
                    raise ValueError(f"配置项 '{key}' 必须是无相对跳转的本机绝对路径")
                from bridge_config import is_symlink_or_junction
                if is_symlink_or_junction(raw_p):
                    raise ValueError(f"配置项 '{key}' 不允许指向符号链接或目录联接")
                try:
                    resolved = raw_p.resolve()
                except (OSError, ValueError):
                    raise ValueError(f"配置项 '{key}' 路径格式无效") from None
                if key in _EXE_NAME_PATTERNS:
                    if not resolved.is_file():
                        raise ValueError(f"配置项 '{key}' 指向的可执行文件不存在")
                    stem = resolved.name.lower()
                    for ext in (".exe", ".cmd", ".bat"):
                        if stem.endswith(ext):
                            stem = stem[: -len(ext)]
                            break
                    if not _EXE_NAME_PATTERNS[key].fullmatch(stem):
                        raise ValueError(f"配置项 '{key}' 的文件名不符合受支持的运行时命名规范")
                elif key == "dsh_entry":
                    if not resolved.is_file() or resolved.suffix.lower() != ".js":
                        raise ValueError("dsh_entry 必须指向已存在的 .js 入口文件")
                    if resolved.name.lower() != "bin.js" and "dsh" not in str(resolved).lower():
                        raise ValueError("dsh_entry 必须指向 DSH 入口脚本（bin.js）")
            clean[key] = stripped
    return clean


def cordis_stream_blocks(agent_id: str, cfg: Dict[str, Any]):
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


def set_cordis_plugin_enabled(agent_id: str, enabled: bool, cfg: Dict[str, Any]) -> None:
    target = f"      disabled: {'false' if enabled else 'true'}"
    for patch_file, before, block, after in cordis_stream_blocks(agent_id, cfg):
        updated, count = re.subn(r"(?m)^      disabled:\s*(?:true|false)[ \t]*$", target, block, count=1)
        if not count:
            updated, count = re.subn(r"(?m)^(      name:[^\n]+)$", rf"\1\n{target}", block, count=1)
        if count and updated != block:
            atomic_config_write(patch_file, before + updated + after)


def get_dsh_plugin_status() -> Dict[str, Any]:
    cfg = get_config()
    blocks = list(cordis_stream_blocks("dsh", cfg))
    return {
        "installed": bool(blocks),
        "patch_files": [str(item[0]) for item in blocks],
        "enabled": agent_auto_sync_enabled("dsh", cfg["overrides"]) and any("disabled: true" not in block for _, _, block, _ in blocks),
    }


def inspect_git_diff(target_path: str, bus: BridgeBus, mission_id: str = "") -> Dict[str, Any]:
    raw = (target_path or "").strip()
    if not raw:
        return {"ok": False, "error": "请先输入或选择要审阅的工作区/仓库路径。"}
    if any(ord(c) < 32 for c in raw) or raw.startswith("\\\\") or raw.startswith("//"):
        return {"ok": False, "error": "工作区路径必须为本机路径，不允许使用网络共享 UNC 路径。"}
    mission = bus.get_mission(mission_id) if mission_id else None
    if not mission:
        return {"ok": False, "error": "请从任务内选择已登记的 Git 工作区。"}
    brief = mission.get("brief") or {}
    if brief.get("created_via_mcp_agent"):
        return {"ok": False, "error": "由 MCP 智能体创建的任务不支持直接读取本机 Git 差异，请由人类在控制台新建任务。"}
    candidate_roots = []
    for raw_cand in (brief.get("workdir"), brief.get("scope")):
        if isinstance(raw_cand, str) and raw_cand.strip() and Path(raw_cand.strip()).is_absolute():
            candidate_roots.append(raw_cand.strip())
    for mt in brief.get("mounts") or []:
        if isinstance(mt, dict) and isinstance(mt.get("path"), str) and mt["path"].strip() and Path(mt["path"].strip()).is_absolute():
            candidate_roots.append(mt["path"].strip())
    if not candidate_roots:
        return {"ok": False, "error": "目标必须与任务书登记的 Git 仓库根路径一致。"}
    p = Path(raw).expanduser().resolve()
    if not p.exists():
        return {"ok": False, "error": f"路径不存在：{p}"}
    work_dir = p if p.is_dir() else p.parent
    git_exe = safe_which("git")
    if not git_exe:
        return {"ok": False, "error": "本机未找到受信任的 git 可执行文件。"}
    no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    safe_git_prefix = [
        git_exe,
        "-c", "core.fsmonitor=false",
        "-c", "core.hooksPath=.git/mesh-no-hooks",
        "-c", "protocol.ext.allow=never",
    ]
    safe_git_env = {
        k: v for k, v in os.environ.items()
        if k not in ("ANTIGRAVITY_CSRF_TOKEN", "AI_BRIDGE_UI_TOKEN", "AI_BRIDGE_BROWSER_TOKEN", "AI_BRIDGE_ADMIN_TOKEN")
    }
    safe_git_env.update(
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
        GIT_LFS_SKIP_SMUDGE="1",
        GIT_ALLOW_PROTOCOL="file",
    )

    top = subprocess.run(
        [*safe_git_prefix, "-C", str(work_dir), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=no_win, timeout=5, env=safe_git_env,
    )
    if top.returncode != 0:
        return {"ok": False, "is_git": False, "path": str(work_dir), "error": "该目录不是 Git 仓库（无法生成 git diff）。"}

    repo_root = Path(top.stdout.strip()).resolve()
    allowed_repos = set()
    for cand in candidate_roots:
        try:
            cp = Path(cand).expanduser().resolve()
        except OSError:
            continue
        if not cp.exists():
            continue
        cdir = cp if cp.is_dir() else cp.parent
        ctop = subprocess.run(
            [*safe_git_prefix, "-C", str(cdir), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=no_win, timeout=5, env=safe_git_env,
        )
        if ctop.returncode == 0 and ctop.stdout.strip():
            allowed_repos.add(Path(ctop.stdout.strip()).resolve())
    if repo_root not in allowed_repos:
        return {"ok": False, "error": "目标必须与任务书登记的 Git 仓库根路径一致。"}
    exclusions = [
        *(f":(exclude,glob,icase)**/{name}" for name in sorted(_FORBIDDEN_FILE_NAMES)),
        ":(exclude,glob,icase)**/.env.*",
        ":(exclude,glob,icase)**/*.pem",
        ":(exclude,glob,icase)**/*.key",
        ":(exclude,glob,icase)**/*.p12",
        ":(exclude,glob,icase)**/*.pfx",
        ":(exclude,glob,icase)**/*.token",
    ]
    pathspec = ["--", ".", *exclusions]
    st = subprocess.run(
        [*safe_git_prefix, "-C", str(repo_root), "status", "--porcelain", *pathspec],
        capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=no_win, timeout=8, env=safe_git_env,
    )
    stat = subprocess.run(
        [*safe_git_prefix, "-C", str(repo_root), "diff", "--no-ext-diff", "--no-textconv", "--stat", *pathspec],
        capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=no_win, timeout=8, env=safe_git_env,
    )
    diff = subprocess.run(
        [*safe_git_prefix, "-C", str(repo_root), "diff", "--no-ext-diff", "--no-textconv", *pathspec],
        capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=no_win, timeout=10, env=safe_git_env,
    )

    changed_files = []
    for line in st.stdout.splitlines():
        if len(line) >= 4:
            rel = line[3:].strip().strip('"')
            if " -> " in rel:
                rel = rel.split(" -> ", 1)[1].strip()
            if is_forbidden_credential_path(rel):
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


def format_shell_cmd(argv: list[str]) -> str:
    if os.name == "nt":
        parts = [f'"{x}"' if (" " in x or "\\" in x or "/" in x) else x for x in argv]
        return "& " + " ".join(parts)
    return " ".join(f'"{x}"' if " " in x else x for x in argv)


def build_onboarding_snippets(agent_id: str) -> Dict[str, Any]:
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
            "handshake": f"POST {base_url}/api/mesh/{agent_id}/handshake",
            "poll": f"GET  {base_url}/api/mesh/{agent_id}/poll",
            "claim": f"POST {base_url}/api/mesh/{agent_id}/claim",
            "ack": f"POST {base_url}/api/mesh/{agent_id}/ack",
            "bind": f"POST {base_url}/api/mesh/{agent_id}/bind",
            "guidance": f"POST {base_url}/api/mesh/{agent_id}/guidance",
            "reply": f"POST {base_url}/api/mesh/{agent_id}/reply",
            "cancel_ack": f"POST {base_url}/api/mesh/{agent_id}/cancel-ack",
        },
        "http_authorization": f"agentTokenFile: {mesh_agent_token_file(agent_id).as_posix()} (使用该私有文件中的令牌作为 Bearer)",
        "agent_token_file": mesh_agent_token_file(agent_id).as_posix(),
        "cli_watch_cmd": f'"{(ROOT / cli_script).resolve()}" watch --agent {agent_id} --timeout 300',
    }
