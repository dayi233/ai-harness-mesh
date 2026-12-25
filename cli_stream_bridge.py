"""Universal Real-Time CLI Streaming Bridge (`cli_stream_bridge.py`).

Provides zero-touch background auto-wakeup, live token/chunk streaming into `BridgeBus.live_streams`,
multi-turn native session continuity (`--session-id` / `--resume` / `--session`), Charter write-scope
enforcement, and 1-click terminal takeover (`open_cli_session_in_terminal`) for all CLI-capable agents:

- `claude-code` (`claude` — official Anthropic Claude Code CLI `--output-format stream-json --include-partial-messages`)
- `opencode` (`opencode` — OpenCode CLI `run --format json`)
- `gemini-cli` (`gemini` — Google Gemini CLI `--output-format stream-json`)
- `qwen-code` (`qwen` — Qwen Code CLI `--output-format stream-json`)
- `cursor` (`cursor-agent` — Cursor Official Headless/Agent CLI `--output-format stream-json`)
- `kimi-code` (`kimi` — Moonshot Kimi Code CLI `--print --output-format stream-json`)
- `codebuddy` (`codebuddy` — CodeBuddy CLI `-p --output-format stream-json`)
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

sys.dont_write_bytecode = True

from bridge_bus import BridgeBus
from mesh_usage import HostUsage, store_usage
from bridge_config import agent_auto_sync_enabled, get_config, resolve_safe_workspace_dir, safe_which, system_exe

_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}$")
_MAX_STREAM_CHARS = 200_000
_MAX_STDERR_BYTES = 65_536
_MAX_STDOUT_LINE_BYTES = 262_144
_SCRUBBED_CHILD_ENV_KEYS = (
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
    "ANTIGRAVITY_CSRF_TOKEN",
    "AI_BRIDGE_UI_TOKEN",
    "AI_BRIDGE_BROWSER_TOKEN",
    "AI_BRIDGE_ADMIN_TOKEN",
)


def _sanitize_session_id(raw: Any) -> Optional[str]:
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if _SAFE_SESSION_ID_RE.fullmatch(s):
        return s
    return None

# Catalog agents capable of direct CLI NDJSON/stdout streaming when their CLI binary is present
CLI_STREAM_BINARIES: Dict[str, Tuple[str, ...]] = {
    "claude-code": ("claude",),
    "opencode": ("opencode",),
    "minimax-code": ("mcode",),
    "gemini-cli": ("gemini",),
    "qwen-code": ("qwen",),
    "cursor": ("cursor-agent",),
    "kimi-code": ("kimi",),
    "codebuddy": ("codebuddy", "cbc"),
}
OPT_IN_CLI_STREAM_AGENTS: Tuple[str, ...] = (
    "opencode",
    "minimax-code",
    "qwen-code",
    "kimi-code",
    "gemini-cli",
    "codebuddy",
    "cursor",
)
ALL_CLI_STREAM_AGENTS: Tuple[str, ...] = ("claude-code", *OPT_IN_CLI_STREAM_AGENTS)


def _candidate_bin_dirs() -> List[Path]:
    home = Path.home()
    dirs: List[Path] = [
        home / ".local" / "bin",
        home / ".opencode" / "bin",
        home / ".minimax-code" / "bin",
        home / ".minimax-code",
        home / ".bun" / "bin",
        home / ".cargo" / "bin",
        home / "go" / "bin",
        home / ".claude" / "local",
    ]
    if os.name == "nt":
        roam = os.environ.get("APPDATA", "")
        local = os.environ.get("LOCALAPPDATA", "")
        if roam:
            dirs.append(Path(roam) / "npm")
        if local:
            dirs.extend(
                [
                    Path(local) / "Programs" / "claude-code",
                    Path(local) / "Programs" / "opencode",
                    Path(local) / "cursor-agent",
                    Path(local) / "Microsoft" / "WinGet" / "Links",
                ]
            )
    else:
        dirs.extend([Path("/opt/homebrew/bin"), Path("/usr/local/bin")])
    return dirs


def find_agent_cli(agent_id: str, cfg: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Locate the official CLI executable for `agent_id` across PATH and standard user install dirs."""
    aid = (agent_id or "").lower().strip()
    effective_cfg = cfg or get_config()
    override_key = f"{aid.replace('-', '_')}_exe"
    ov = effective_cfg.get(override_key)
    if ov and Path(ov).is_file():
        return str(Path(ov).resolve())

    bin_names = CLI_STREAM_BINARIES.get(aid)
    if not bin_names:
        return None

    exts = (".exe", ".cmd", ".bat", "") if os.name == "nt" else ("",)
    for bname in bin_names:
        hit = safe_which(bname)
        if hit and Path(hit).is_file():
            return str(Path(hit).resolve())
        for d in _candidate_bin_dirs():
            if not d.is_dir():
                continue
            for ext in exts:
                cand = d / f"{bname}{ext}"
                if cand.is_file():
                    return str(cand.resolve())
    return None


def build_takeover_argv(agent_id: str, cli_exe: str, session_id: str) -> List[str]:
    aid = (agent_id or "").lower().strip()
    if aid == "opencode":
        return [cli_exe, "-s", session_id]
    if aid in ("kimi-code", "minimax-code"):
        return [cli_exe, "--session", session_id]
    return [cli_exe, "--resume", session_id]


def open_cli_session_in_terminal(agent_id: str, session_id: str, workdir: str = "") -> Dict[str, Any]:
    """Pop open an interactive OS terminal resuming `session_id` in `agent_id`'s native CLI TUI."""
    aid = (agent_id or "").lower().strip()
    if aid == "codex":
        cli_exe = get_config().get("codex_exe")
    else:
        cli_exe = find_agent_cli(aid)
    if not cli_exe or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", session_id):
        raise RuntimeError(f"未找到 `{aid}` 的可执行 CLI 或有效的 session_id。")

    if workdir:
        try:
            Path(workdir).mkdir(parents=True, exist_ok=True)
            wdir = workdir
        except OSError:
            wdir = str(resolve_safe_workspace_dir("MeshBridge", aid))
    else:
        wdir = str(resolve_safe_workspace_dir("MeshBridge", aid))

    argv = [cli_exe, "resume", session_id] if aid == "codex" else build_takeover_argv(aid, cli_exe, session_id)

    if os.name == "nt":
        if Path(cli_exe).suffix.lower() in (".cmd", ".bat"):
            raise ValueError("请配置原生 CLI 可执行文件以接管会话")
        new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        subprocess.Popen(
            argv,
            cwd=wdir,
            creationflags=new_console,
        )
    elif sys.platform == "darwin":
        command = f"cd {shlex.quote(wdir)} && {shlex.join(argv)}"
        osa = 'on run argv\ntell application "Terminal" to do script (item 1 of argv)\nend run'
        subprocess.Popen(["osascript", "-e", osa, command])
    else:
        for term in ("x-terminal-emulator", "gnome-terminal", "konsole", "xterm"):
            if safe_which(term):
                flag = "--" if term == "gnome-terminal" else "-e"
                subprocess.Popen([term, flag, *argv], cwd=wdir)
                break
        else:
            raise RuntimeError("未找到可用的终端")
    return {"ok": True, "agent_id": aid, "session_id": session_id, "workdir": wdir}


class StreamAccumulator:
    """Normalizes heterogeneous NDJSON `stream-json` events across Claude, OpenCode, Gemini, Qwen, Cursor, Kimi."""

    def __init__(self, initial_session_id: Optional[str] = None, *, agent_id: str = "") -> None:
        self.usage = HostUsage(agent_id)
        self.session_id: Optional[str] = _sanitize_session_id(initial_session_id)
        self.partial_text: str = ""
        self.final_result: Optional[str] = None
        self.phase: str = "thinking"
        self.status_note: str = "已唤醒 CLI 引擎，正在建立流式会话…"
        self.error_text: Optional[str] = None
        self._saw_delta: bool = False
        self._plain_lines: List[str] = []
        self._plain_chars: int = 0

    def _append_partial(self, chunk: str) -> None:
        if not chunk or len(self.partial_text) >= _MAX_STREAM_CHARS:
            return
        remaining = _MAX_STREAM_CHARS - len(self.partial_text)
        self.partial_text += chunk[:remaining]

    def _set_partial(self, text: str) -> None:
        self.partial_text = text[:_MAX_STREAM_CHARS]

    def feed_line(self, raw_line: str) -> bool:
        """Feed one stdout line. Returns True if visible state changed."""
        stripped = raw_line.strip()
        if not stripped:
            return False

        if not stripped.startswith("{"):
            if self._plain_chars < _MAX_STREAM_CHARS:
                clean_line = raw_line.rstrip("\r\n")[: _MAX_STREAM_CHARS - self._plain_chars]
                self._plain_lines.append(clean_line)
                self._plain_chars += len(clean_line) + 1
                self._set_partial("\n".join(self._plain_lines).strip())
            self.phase = "streaming"
            self.status_note = f"正在实时流式输出 ({len(self.partial_text)} 字)…"
            return True

        try:
            evt = json.loads(stripped)
        except json.JSONDecodeError:
            if self._plain_chars < _MAX_STREAM_CHARS:
                clean_line = raw_line.rstrip("\r\n")[: _MAX_STREAM_CHARS - self._plain_chars]
                self._plain_lines.append(clean_line)
                self._plain_chars += len(clean_line) + 1
                self._set_partial("\n".join(self._plain_lines).strip())
            self.phase = "streaming"
            return True

        if not isinstance(evt, dict):
            return False
        self.usage.feed(evt)

        # 1. Capture native session ID across schemas (`session_id`, `sessionId`, `sessionID`, `chatId`, `thread_id`)
        for skey in ("session_id", "sessionId", "sessionID", "chat_id", "chatId", "thread_id"):
            clean_sid = _sanitize_session_id(evt.get(skey))
            if clean_sid:
                self.session_id = clean_sid

        etype = str(evt.get("type") or "")

        # 2. Claude Code / Cursor `--include-partial-messages` token delta (`stream_event`)
        if etype == "stream_event":
            inner = evt.get("event") or {}
            itype = inner.get("type")
            if itype == "content_block_delta":
                delta = inner.get("delta") or {}
                dtype = delta.get("type")
                if dtype == "text_delta" and isinstance(delta.get("text"), str):
                    self._saw_delta = True
                    self._append_partial(delta["text"])
                    self.phase = "streaming"
                    self.status_note = f"正在实时流式生成 ({len(self.partial_text)} 字)…"
                    return True
                if dtype == "thinking_delta":
                    self.phase = "thinking"
                    self.status_note = "正在深度推演思考 (Thinking)…"
                    return True
            elif itype == "content_block_start":
                cblock = inner.get("content_block") or {}
                if cblock.get("type") == "tool_use":
                    tname = cblock.get("name") or "tool"
                    self.phase = "tool_use"
                    self.status_note = f"正在调用工具 `{tname}`…"
                    return True
            return False

        # 3. OpenCode `run --format json` events (`type == "text"`, `part.text`)
        if etype == "text":
            part = evt.get("part")
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                txt = part["text"]
                self._saw_delta = True
                self._append_partial(txt)
                self.phase = "streaming"
                self.status_note = f"正在实时流式生成 ({len(self.partial_text)} 字)…"
                return True
            if isinstance(evt.get("text"), str):
                self._saw_delta = True
                self._append_partial(evt["text"])
                self.phase = "streaming"
                self.status_note = f"正在实时流式生成 ({len(self.partial_text)} 字)…"
                return True

        if etype == "tool_use":
            part = evt.get("part") or {}
            tname = part.get("tool") or evt.get("name") or "tool"
            self.phase = "tool_use"
            self.status_note = f"正在调用工具 `{tname}`…"
            return True

        # 4. Gemini CLI / Qwen Code / Kimi Code 2.x (`{"type": "message", "role": "assistant", "content": "..."}` or bare `{"role": "assistant", "content": "..."}`)
        if etype == "message" or (not etype and evt.get("role") == "assistant"):
            role = evt.get("role")
            content = evt.get("content")
            if role == "assistant" and isinstance(content, str):
                if evt.get("delta"):
                    self._saw_delta = True
                    self._append_partial(content)
                elif not self._saw_delta or len(content) >= len(self.partial_text):
                    self._set_partial(content)
                self.phase = "streaming"
                self.status_note = f"正在实时流式生成 ({len(self.partial_text)} 字)…"
                return True
            if role == "assistant" and isinstance(content, list):
                texts = [
                    str(b.get("text") or "")
                    for b in content
                    if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
                ]
                joined = "".join(texts).strip()
                if joined and (not self._saw_delta or len(joined) >= len(self.partial_text)):
                    self._set_partial(joined)
                    self.phase = "streaming"
                    self.status_note = f"正在实时流式生成 ({len(self.partial_text)} 字)…"
                    return True

        # 5. Claude Code / Cursor full `assistant` message snapshot
        if etype == "assistant":
            msg_obj = evt.get("message") if isinstance(evt.get("message"), dict) else evt
            blocks = msg_obj.get("content")
            if isinstance(blocks, list):
                texts: List[str] = []
                tool_names: List[str] = []
                for b in blocks:
                    if isinstance(b, dict):
                        if b.get("type") == "text" and isinstance(b.get("text"), str):
                            texts.append(b["text"])
                        elif b.get("type") == "tool_use" and b.get("name"):
                            tool_names.append(str(b["name"]))
                joined = "".join(texts).strip()
                if joined and (not self._saw_delta or len(joined) >= len(self.partial_text)):
                    self.partial_text = joined
                    self.phase = "streaming"
                    self.status_note = f"正在流式同步输出 ({len(self.partial_text)} 字)…"
                    return True
                if tool_names:
                    self.phase = "tool_use"
                    self.status_note = f"正在执行工具 `{tool_names[-1]}`…"
                    return True
            elif isinstance(blocks, str) and blocks.strip():
                if not self._saw_delta or len(blocks) >= len(self.partial_text):
                    self.partial_text = blocks
                    self.phase = "streaming"
                    return True

        # 6. MiniMax Code `mcode exec --output-format stream-json` events
        # (`item.started`/`item.updated`/`item.completed`, `turn.failed`, `exec.completed`)
        if etype in ("item.started", "item.updated", "item.completed"):
            item = evt.get("item")
            if isinstance(item, dict):
                itype = str(item.get("type") or "")
                if itype == "reasoning":
                    self.phase = "thinking"
                    self.status_note = "正在深度推演思考 (Thinking)…"
                    return True
                if itype == "agent_message":
                    delta_txt = item.get("contentDelta")
                    if isinstance(delta_txt, str) and delta_txt:
                        self._saw_delta = True
                        self._append_partial(delta_txt)
                        self.phase = "streaming"
                        self.status_note = f"正在实时流式生成 ({len(self.partial_text)} 字)…"
                        return True
                    full_txt = item.get("content")
                    if isinstance(full_txt, str) and full_txt:
                        if not self._saw_delta or len(full_txt) >= len(self.partial_text):
                            self._set_partial(full_txt)
                        self.phase = "streaming"
                        self.status_note = f"正在流式同步输出 ({len(self.partial_text)} 字)…"
                        return True
                if itype == "tool_call":
                    tc = item.get("toolCall") if isinstance(item.get("toolCall"), dict) else {}
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                    tname = tc.get("name") or fn.get("name") or "tool"
                    self.phase = "tool_use"
                    self.status_note = f"正在调用工具 `{tname}`…"
                    return True
            return False

        if etype == "turn.failed":
            err = evt.get("error") or evt.get("message") or "MiniMax Code turn failed"
            if isinstance(err, dict):
                self.error_text = str(err.get("message") or json.dumps(err, ensure_ascii=False))
            else:
                self.error_text = str(err)
            return True

        if etype == "exec.completed":
            res_obj = evt.get("result") if isinstance(evt.get("result"), dict) else {}
            clean_rsid = _sanitize_session_id(res_obj.get("sessionId") or res_obj.get("session_id"))
            if clean_rsid:
                self.session_id = clean_rsid
            status = str(res_obj.get("status") or "")
            out_txt = res_obj.get("output")
            if status == "succeeded" and isinstance(out_txt, str) and out_txt.strip():
                self.final_result = out_txt.strip()[:_MAX_STREAM_CHARS]
                self._set_partial(self.final_result)
            if (status and status != "succeeded") or res_obj.get("error"):
                err = res_obj.get("error") or f"CLI exited with status={status}"
                if isinstance(err, dict):
                    self.error_text = str(err.get("message") or json.dumps(err, ensure_ascii=False))
                else:
                    self.error_text = str(err)
            return True

        # 7. Terminal `result` / `final` / `error` events
        if etype in ("result", "final"):
            res_txt = evt.get("result") or evt.get("text") or evt.get("response")
            if isinstance(res_txt, str) and res_txt.strip():
                self.final_result = res_txt.strip()
                self.partial_text = self.final_result
            if evt.get("is_error") or evt.get("status") == "error":
                err = evt.get("error") or evt.get("result") or "CLI returned error"
                self.error_text = json.dumps(err, ensure_ascii=False) if isinstance(err, dict) else str(err)
            return True

        if etype == "error":
            err = evt.get("error") or evt.get("message") or evt
            self.error_text = json.dumps(err, ensure_ascii=False) if isinstance(err, dict) else str(err)
            return True

        return False

    def best_answer(self) -> str:
        return (self.final_result or self.partial_text or "").strip()


def _wrap_windows_cmd_shim(argv: List[str]) -> List[str]:
    if os.name == "nt" and argv and argv[0].lower().endswith((".cmd", ".bat")):
        cmd_exe = system_exe("cmd.exe")
        if not cmd_exe:
            raise FileNotFoundError("未找到系统 cmd.exe，无法运行命令脚本")
        return [cmd_exe, "/d", "/c", *argv]
    return argv


def build_cli_stream_command(
    agent_id: str,
    cli_exe: str,
    *,
    existing_session_id: Optional[str],
    permission_mode: str,
    writable_roots: List[str],
) -> Tuple[List[str], Optional[str]]:
    """Build `(argv, preassigned_session_id)` expecting the prompt on UTF-8 `stdin`."""
    aid = (agent_id or "").lower().strip()
    if existing_session_id is not None:
        safe_sid = _sanitize_session_id(existing_session_id)
        if not safe_sid:
            raise ValueError("无效的原生会话 ID")
        existing_session_id = safe_sid
    is_write = permission_mode == "workspace-write" and bool(writable_roots)
    add_dir_flags: List[str] = []
    if is_write:
        for wp in writable_roots:
            p = Path(wp).resolve()
            target_dir = p if p.is_dir() else p.parent
            add_dir_flags.extend(["--add-dir", str(target_dir)])

    if aid == "claude-code":
        perm_flag = "acceptEdits" if is_write else "plan"
        read_only_tools = [] if is_write else ["--tools", "Read,Glob,Grep", "--strict-mcp-config"]
        if existing_session_id:
            argv = [
                cli_exe,
                "-p",
                "--verbose",
                "--output-format",
                "stream-json",
                "--include-partial-messages",
                "--permission-mode",
                perm_flag,
                *read_only_tools,
                "--resume",
                existing_session_id,
                *add_dir_flags,
            ]
            return _wrap_windows_cmd_shim(argv), existing_session_id
        fresh_uuid = str(uuid.uuid4())
        argv = [
            cli_exe,
            "-p",
            "--verbose",
            "--output-format",
            "stream-json",
            "--include-partial-messages",
            "--permission-mode",
            perm_flag,
            *read_only_tools,
            "--session-id",
            fresh_uuid,
            *add_dir_flags,
        ]
        return _wrap_windows_cmd_shim(argv), fresh_uuid

    if aid == "opencode":
        argv = [cli_exe, "run", "--format", "json"]
        if existing_session_id:
            argv.extend(["--session", existing_session_id])
        return _wrap_windows_cmd_shim(argv), existing_session_id

    if aid == "minimax-code":
        argv = [cli_exe, "exec", "--input", "-", "--output-format", "stream-json", "--permission", "smart"]
        if existing_session_id:
            argv.extend(["--session", existing_session_id])
        return _wrap_windows_cmd_shim(argv), existing_session_id

    if aid == "qwen-code":
        argv = [
            cli_exe,
            "--approval-mode",
            "plan",
            "--output-format",
            "stream-json",
            "--include-partial-messages",
        ]
        if existing_session_id:
            argv.extend(["--resume", existing_session_id, "-p", " "])
            return _wrap_windows_cmd_shim(argv), existing_session_id
        fresh_uuid = str(uuid.uuid4())
        argv.extend(["--session-id", fresh_uuid, "-p", " "])
        return _wrap_windows_cmd_shim(argv), fresh_uuid

    if aid == "gemini-cli":
        argv = [
            cli_exe,
            "--approval-mode",
            "plan",
            "--output-format",
            "stream-json",
        ]
        if existing_session_id:
            argv.extend(["--resume", existing_session_id, "-p", " "])
            return _wrap_windows_cmd_shim(argv), existing_session_id
        fresh_uuid = str(uuid.uuid4())
        argv.extend(["--session-id", fresh_uuid, "-p", " "])
        return _wrap_windows_cmd_shim(argv), fresh_uuid

    if aid == "cursor":
        argv = [
            cli_exe,
            "-p",
            "--output-format",
            "stream-json",
            "--stream-partial-output",
            "--mode=ask",
        ]
        if existing_session_id:
            argv.extend(["--resume", existing_session_id])
        return _wrap_windows_cmd_shim(argv), existing_session_id

    if aid == "kimi-code":
        # Kimi Code 2.x uses `-p --stdin --output-format stream-json` without `-y`/`--auto` (read-only).
        argv = [cli_exe, "-p", "--stdin", "--output-format", "stream-json"]
        if existing_session_id:
            argv.extend(["--session", existing_session_id])
        return _wrap_windows_cmd_shim(argv), existing_session_id

    if aid == "codebuddy":
        argv = [
            cli_exe,
            "-p",
            "--verbose",
            "--output-format",
            "stream-json",
            "--include-partial-messages",
            "--permission-mode",
            "plan",
            "--tools",
            "Read,Glob,Grep",
            "--strict-mcp-config",
        ]
        if existing_session_id:
            argv.extend(["--resume", existing_session_id])
            return _wrap_windows_cmd_shim(argv), existing_session_id
        fresh_uuid = str(uuid.uuid4())
        argv.extend(["--session-id", fresh_uuid])
        return _wrap_windows_cmd_shim(argv), fresh_uuid

    raise ValueError(f"Agent '{agent_id}' is not registered in CLI_STREAM_BINARIES.")


def execute_cli_streaming_turn(
    *,
    agent_id: str,
    cli_exe: str,
    prompt_text: str,
    cwd: Path,
    attachments: Optional[List[Dict[str, Any]]] = None,
    existing_session_id: Optional[str] = None,
    permission_mode: str = "read-only",
    writable_roots: Optional[List[str]] = None,
    timeout_sec: int = 300,
    hop_depth: int = 1,
    thread_id: str = "",
    db_path: str = "",
    on_progress: Optional[Callable[[StreamAccumulator], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Execute one non-interactive streaming CLI turn and emit real-time incremental updates."""
    try:
        cwd.mkdir(parents=True, exist_ok=True)
    except OSError:
        cwd = resolve_safe_workspace_dir("MeshBridge", agent_id)

    argv, pre_sid = build_cli_stream_command(
        agent_id,
        cli_exe,
        existing_session_id=existing_session_id,
        permission_mode=permission_mode,
        writable_roots=writable_roots or [],
    )

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["AI_BRIDGE_HOP_DEPTH"] = str(hop_depth)
    if thread_id:
        env["AI_BRIDGE_THREAD_ID"] = thread_id
    if db_path:
        env["AI_BRIDGE_DB"] = db_path
    # Prevent nested-session rejection and strip sensitive Mesh/host tokens from third-party CLI child env
    for secret_key in _SCRUBBED_CHILD_ENV_KEYS:
        env.pop(secret_key, None)
    if agent_id == "opencode":
        import mesh_opencode
        if permission_mode != "read-only":
            raise ValueError("OpenCode 自动接单仅支持只读")
        has_images = any(isinstance(f,dict) and f.get("kind")=="image" for f in attachments or [])
        extra, overrides = mesh_opencode.read_only_turn(cli_exe, images=has_images)
        argv.extend(extra)
        env.update(overrides)
    if agent_id in OPT_IN_CLI_STREAM_AGENTS and agent_id != "opencode" and permission_mode != "read-only":
        raise ValueError(f"{agent_id} 自动接单仅支持只读")

    from mesh_inputs import stream_request
    flags, request = stream_request(agent_id, prompt_text, attachments or [])
    argv.extend(flags)
    if os.name == "nt" and cli_exe.lower().endswith((".cmd", ".bat")):
        if any(re.search(r'[\x00-\x1f&|<>^%!"();`]', part) for part in argv[3:]):
            raise ValueError("请使用原生可执行文件或不含命令行特殊符号的路径与模型名")
    no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    acc = StreamAccumulator(initial_session_id=pre_sid, agent_id=agent_id)
    if on_progress:
        on_progress(acc)

    popen_kwargs: Dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "cwd": str(cwd),
        "env": env,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = no_win | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(argv, **popen_kwargs)
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

    def _terminate_tree() -> None:
        if proc.poll() is not None:
            return
        if os.name == "nt":
            try:
                from bridge_config import system_exe
                tk_exe = system_exe("taskkill.exe")
                if tk_exe:
                    subprocess.run(
                        [tk_exe, "/F", "/T", "/PID", str(proc.pid)],
                        capture_output=True,
                        creationflags=no_win,
                        timeout=5,
                    )
                    return
            except Exception:
                pass
        else:
            try:
                import signal
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                return
            except Exception:
                pass
        try:
            proc.terminate()
        except Exception:
            pass

    # Image input may exceed both pipe buffers. Start draining and the timeout
    # watchdog before writing, even when the child never reads its stdin.
    def _feed_input():
        try:
            with proc.stdin:
                proc.stdin.write(request)
        except OSError:
            pass

    stderr_chunks: List[str] = []

    def _drain_stderr() -> None:
        try:
            total = 0
            while True:
                chunk = proc.stderr.read(4096)
                if not chunk:
                    break
                if total < _MAX_STDERR_BYTES:
                    keep = chunk[: _MAX_STDERR_BYTES - total]
                    stderr_chunks.append(keep.decode("utf-8", errors="replace"))
                    total += len(keep)
        except Exception:
            pass

    err_thread = threading.Thread(target=_drain_stderr, daemon=True)
    err_thread.start()

    started = time.time()
    last_emit = 0.0
    timed_out = False
    cancelled = False

    def _watchdog() -> None:
        nonlocal timed_out, cancelled
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                _terminate_tree()
                try:
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                return
            if time.time() - started > timeout_sec:
                timed_out = True
                _terminate_tree()
                return
            if cancel_event is not None:
                cancel_event.wait(0.2)
            else:
                time.sleep(0.5)

    wd_thread = threading.Thread(target=_watchdog, daemon=True)
    wd_thread.start()
    writer = threading.Thread(target=_feed_input, daemon=True)
    writer.start()

    try:
        while True:
            raw_bytes = proc.stdout.readline(_MAX_STDOUT_LINE_BYTES)
            if not raw_bytes:
                break
            if not raw_bytes.endswith(b"\n") and len(raw_bytes) >= _MAX_STDOUT_LINE_BYTES:
                # Drain remainder of an oversized line without buffering unbounded memory
                while True:
                    extra = proc.stdout.readline(_MAX_STDOUT_LINE_BYTES)
                    if not extra or extra.endswith(b"\n"):
                        break
            line = raw_bytes.decode("utf-8", errors="replace")
            if agent_id in ALL_CLI_STREAM_AGENTS and not line.lstrip().startswith("{"):
                continue
            changed = acc.feed_line(line)
            now = time.time()
            if changed and on_progress and (now - last_emit >= 0.18 or len(acc.partial_text) <= 40):
                last_emit = now
                on_progress(acc)

        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _terminate_tree()
            proc.wait(timeout=3)
        err_thread.join(timeout=2)
        writer.join(timeout=2)
        wd_thread.join(timeout=1)
    finally:
        if proc.poll() is None:
            _terminate_tree()
            try:
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if pipe and not pipe.closed:
                    pipe.close()
            except OSError:
                pass
    if on_progress:
        on_progress(acc)

    stderr_text = "".join(stderr_chunks).strip()
    if cancelled:
        return {
            "session_id": existing_session_id or acc.session_id,
            "answer_text": "",
            "usage": acc.usage.result(),
            "returncode": proc.returncode,
            "cancelled": True,
            "host_confirmed": True,
            "error": f"用户已中止 {agent_id} 本轮推理（本机子进程已终止；上游计费以服务商为准）",
            "cwd": str(cwd),
        }
    if timed_out:
        raise TimeoutError(f"{agent_id} CLI 流式响应超时（>{timeout_sec}s）。")

    # Never start another billable turn silently when resuming failed.
    # A missing or different session requires an explicit user decision.
    if existing_session_id and (proc.returncode or acc.session_id != existing_session_id):
        if "image could not be decoded" in str(acc.error_text).lower():
            acc.error_text = "客户端无法解码图片，请重新导出后重试"
        elif not proc.returncode or not acc.error_text:
            acc.error_text = "续接原生会话失败，请核对原会话或手动新建会话"
        acc.session_id = existing_session_id

    return {
        "session_id": acc.session_id,
        "answer_text": acc.best_answer(),
        "usage": acc.usage.result(),
        "returncode": proc.returncode,
        "error": acc.error_text or (stderr_text[-1200:] if proc.returncode != 0 else None),
        "cwd": str(cwd),
    }


class UniversalCliStreamBridge:
    """Background daemon inside Command Center that auto-dispatches & live-streams all enabled CLI agents."""

    def __init__(self, db_path: str, poll_interval_sec: float = 1.2) -> None:
        self.db_path = db_path
        self.poll_interval_sec = poll_interval_sec
        self._enabled = True
        self._inflight_msg_ids: Set[str] = set()
        self._agent_locks: Dict[str, threading.Lock] = {}
        self._active_cancels: Dict[Tuple[str, str], Tuple[threading.Event, threading.Event]] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="universal-cli-stream-bridge", daemon=True)
        self._thread.start()

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, flag: bool) -> bool:
        self._enabled = bool(flag)
        return self._enabled

    def shutdown(self) -> None:
        self._enabled = False
        self._stop.set()
        with self._lock:
            cancels = list(self._active_cancels.values())
        for ev, _ in cancels:
            ev.set()
        if threading.current_thread() is not self._thread:
            self._thread.join(timeout=2)

    def cancel_active_turn(self, agent_id: str, thread_id: str) -> Dict[str, Any]:
        key = (agent_id.strip().lower(), thread_id)
        with self._lock:
            pair = self._active_cancels.get(key)
        if not pair:
            return {
                "ok": False,
                "cancelled": False,
                "agent_id": key[0],
                "host_confirmed": False,
                "reason": f"当前无正在进行的 {key[0]} 推理",
            }
        cancel_ev, done_ev = pair
        cancel_ev.set()
        stopped = done_ev.wait(timeout=3.5)
        return {
            "ok": True,
            "cancelled": True,
            "agent_id": key[0],
            "host_confirmed": stopped,
            "billing_warning": (
                "已终止本机 CLI 子进程；已发往模型服务商的请求仍可能产生计费。"
                if stopped else
                "已发送终止信号，进程正在退出；上游计费仍以服务商为准。"
            ),
        }

    def _lock_for(self, agent_id: str, thread_id: str) -> threading.Lock:
        key = f"{agent_id}:{thread_id}"
        with self._lock:
            lk = self._agent_locks.get(key)
            if lk is None:
                lk = threading.Lock()
                self._agent_locks[key] = lk
            return lk

    def active_cli_agents(self, bus: BridgeBus, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
        """Return `{agent_id: cli_exe}` for all enabled Mesh agents that have a detected CLI streamer."""
        eff_cfg = cfg or get_config()
        out: Dict[str, str] = {}
        for aid in bus.registered_agent_ids():
            if aid in ALL_CLI_STREAM_AGENTS and agent_auto_sync_enabled(aid, eff_cfg.get("overrides")):
                exe = find_agent_cli(aid, eff_cfg)
                if exe and aid == "opencode":
                    import mesh_opencode
                    if not mesh_opencode.major(exe) or mesh_opencode.external_config():
                        continue
                    try:
                        mesh_opencode.checked_view()
                    except (OSError, ValueError):
                        continue
                if exe:
                    out[aid] = exe
        return out

    def _resolve_charter_permissions(self, bus: BridgeBus, agent_id: str, msg: Dict[str, Any]) -> Tuple[str, List[str], Path]:
        tid = msg["thread_id"]
        perm_mode = "read-only"
        write_roots: List[str] = []
        mission = bus.get_mission_by_thread(tid)
        workdir_str = ""
        if mission:
            workdir_str = str((mission.get("brief") or {}).get("workdir") or "").strip()
            if (mission.get("charter") or {}).get("isolation_mode") == "git_worktree":
                # This transport does not confirm per-turn write boundaries.
                return "read-only", [], resolve_safe_workspace_dir("MeshBridge", agent_id)
            if mission.get("status") == "executing" and mission.get("charter"):
                for mem in mission["charter"].get("members") or []:
                    if mem.get("agent") == agent_id and mem.get("allowed_write_paths"):
                        perm_mode = "workspace-write"
                        write_roots = list(mem["allowed_write_paths"])
                        break
        ps = bus.get_peer_session(tid, agent_id)
        if ps and ps.get("workdir") and Path(ps["workdir"]).is_dir():
            cwd = Path(ps["workdir"])
        elif workdir_str and Path(workdir_str).is_dir():
            cwd = Path(workdir_str)
        elif write_roots:
            first_wp = Path(write_roots[0]).resolve()
            cwd = first_wp if first_wp.is_dir() else first_wp.parent
        else:
            cwd = resolve_safe_workspace_dir("MeshBridge", agent_id)
        return perm_mode, write_roots, cwd

    def _run_message_turn(self, agent_id: str, cli_exe: str, msg: Dict[str, Any], claim_id: str) -> None:
        from bridge_missions import collect_phase_messages

        tid = msg["thread_id"]
        mid = msg["message_id"]
        turn_lock = self._lock_for(agent_id, tid)
        with turn_lock:
            bus = BridgeBus(db_path=self.db_path)
            try:
                perm_mode, write_roots, cwd = self._resolve_charter_permissions(bus, agent_id, msg)
                ps = bus.get_peer_session(tid, agent_id)
                existing_sid = ps["native_session_id"] if ps else None

                header = (
                    f"[来自总控制台 / {msg['sender']} → {agent_id} | thread={tid} | msg={mid} | kind={msg['kind']}]\n"
                    + (f"主题：{msg['subject']}\n" if msg.get("subject") else "")
                    + f"（当前沙箱权限：{perm_mode}；你的输出正在实时流式同步至总控制台，请直接输出完整分析/回复，无需额外调用 bridge_reply；严禁读取或输出任何密钥凭据。）\n\n"
                )
                full_prompt = header + (msg.get("body") or "")
                bound_sid_holder: List[Optional[str]] = [existing_sid]

                def _on_prog(acc: StreamAccumulator) -> None:
                    if not existing_sid and acc.session_id and acc.session_id != bound_sid_holder[0]:
                        bound_sid_holder[0] = acc.session_id
                        bus.set_peer_session(tid, agent_id, acc.session_id, str(cwd))
                    bus.upsert_live_stream(
                        tid,
                        agent_id,
                        body=acc.partial_text,
                        mode="replace",
                        phase=acc.phase,
                        status_note=acc.status_note,
                        in_reply_to=mid,
                    )

                hop = min(int(msg.get("hop_depth") or 0) + 1, int(get_config()["max_hops"]))
                if agent_id not in ALL_CLI_STREAM_AGENTS or perm_mode != "read-only":
                    raise ValueError("此 CLI 适配器无法验证所需权限，请在原生客户端手动接管")
                # Mark delivery confirmed BEFORE starting the billable CLI turn so restart never double-dispatches
                # and queue_seconds vs execution_seconds timing stays accurate.
                bus.confirm_delivery(agent_id, mid, claim_id)
                cancel_ev = threading.Event()
                done_ev = threading.Event()
                with self._lock:
                    self._active_cancels[(agent_id, tid)] = (cancel_ev, done_ev)
                try:
                    res = execute_cli_streaming_turn(
                        agent_id=agent_id,
                        cli_exe=cli_exe,
                        prompt_text=full_prompt,
                        attachments=msg.get("evidence", []) if msg["sender"] == "user" else [],
                        cwd=cwd,
                        existing_session_id=existing_sid,
                        permission_mode=perm_mode,
                        writable_roots=write_roots,
                        timeout_sec=300,
                        hop_depth=hop,
                        thread_id=tid,
                        db_path=self.db_path,
                        on_progress=_on_prog,
                        cancel_event=cancel_ev,
                    )
                finally:
                    with self._lock:
                        self._active_cancels.pop((agent_id, tid), None)
                    done_ev.set()

                store_usage(bus, mid, agent_id, res.get("usage"))
                final_sid = res.get("session_id") or bound_sid_holder[0]
                if final_sid and not res.get("error") and res.get("returncode") == 0:
                    bus.set_peer_session(tid, agent_id, final_sid, str(cwd))

                failed_already = False
                # Deduplicate in case the CLI agent ALSO called MCP `bridge_reply` during its turn
                existing_rep = bus.find_reply(mid)
                if not (existing_rep and existing_rep.get("sender") == agent_id):
                    ans = (res.get("answer_text") or "").strip()
                    rcpt = msg["sender"] if msg["sender"] != agent_id else "user"
                    if ans and res.get("returncode") == 0 and not res.get("error"):
                        bus.send_message(
                            sender=agent_id,
                            recipient=rcpt,
                            kind="reply",
                            in_reply_to=mid,
                            subject=f"[{agent_id} 实时流式回复]",
                            body=ans,
                            thread_id=tid,
                            authorization_source=f"Live {agent_id} CLI stream bridge reply",
                            hop_depth=hop,
                            allow_duplicate=True,
                        )
                    else:
                        bus.fail_delivery(agent_id, mid, claim_id, res.get("error") or "CLI 轮次未返回结果")
                        failed_already = True
                bus.clear_live_stream(tid, agent_id)
                mission = bus.get_mission_by_thread(tid)
                if mission:
                    collect_phase_messages(bus, mission)
            except Exception as exc:
                failed_already = True
                bus.clear_live_stream(tid, agent_id)
                bus.fail_delivery(agent_id, mid, claim_id, f"CLI 流式桥接执行失败：{exc}")
            finally:
                if not locals().get("failed_already"):
                    bus.confirm_delivery(agent_id, mid, claim_id)
                bus.release_delivery(mid, claim_id)
                with self._lock:
                    self._inflight_msg_ids.discard(mid)

    def poll_once(self, bus: BridgeBus) -> None:
        import mesh_dsbot
        mesh_dsbot.poll(bus)
        cli_map = self.active_cli_agents(bus)
        for aid, cli_exe in cli_map.items():
            bus.touch_presence(aid, status="listening", note=f"cli-stream:{Path(cli_exe).name}")
            direct = bus.fetch_inbox(aid, unread_only=True, mark_read=False, limit=6, direct_only=True)
            for msg in direct:
                if not self.enabled or not agent_auto_sync_enabled(aid):
                    break
                mid = msg["message_id"]
                with self._lock:
                    if mid in self._inflight_msg_ids:
                        continue
                    claim_id = bus.claim_delivery(aid, mid)
                    if not claim_id:
                        continue
                    self._inflight_msg_ids.add(mid)
                t = threading.Thread(
                    target=self._run_message_turn,
                    args=(aid, cli_exe, msg, claim_id),
                    name=f"cli-stream-{aid}-{mid[-6:]}",
                    daemon=True,
                )
                t.start()

    def _loop(self) -> None:
        bus = BridgeBus(db_path=self.db_path)
        while not self._stop.is_set():
            if self._enabled:
                try:
                    self.poll_once(bus)
                except Exception:
                    pass
            self._stop.wait(self.poll_interval_sec)
