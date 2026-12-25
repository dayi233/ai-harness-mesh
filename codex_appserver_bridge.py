"""Official OpenAI Codex `app-server` Live Streaming & Human Guidance Sync Adapter.

Provides DSH-equivalent zero-friction automatic behavior for OpenAI Codex Desktop:
1. Persistent toggleable listener (`enabled` persisted in `.state/codex-listener.json`, ON by default).
2. Creates/resumes official interactive threads (`source="vscode"`) under `~/Documents/Codex/YYYY-MM-DD/<slug>`
   via `codex app-server` (`thread/start`, `thread/name/set`, `thread/resume`, `turn/start`, `thread/unsubscribe`),
   so Codex Desktop can discover the native conversations. Tasks defer automatic opening until acceptance.
3. Watches bound Codex threads via `thread/read` at 0 LLM token cost: whenever the user opens that conversation in
   Codex Desktop to inspect or correct Codex mid-task, both the user's guidance (`kind="guidance"`) and Codex's
   adjusted response (`kind="status"`) are automatically mirrored back to the Command Center (`http://127.0.0.1:8765`).
4. Enforces read-only default sandboxing and Mission Charter `allowed_write_paths` (`writableRoots`), with secret-leak
   protection and `approvalPolicy="never"`.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from bridge_bus import BridgeBus, check_compliance_and_secrets
from mesh_usage import codex_usage, store_usage
from bridge_config import APP_VERSION, CODEX_MCP_NAME, get_config, load_overrides, resolve_safe_workspace_dir
from bridge_missions import collect_phase_messages
from mesh_workspace import validate_write_paths
from mesh_limits import is_quota_error, codex_notice, exhausted_window

BRIDGE_INPUT_PREFIXES = (
    "[来自总控制台 / ",
    "[来自全网状总线",
    "[Cross-Harness Collaboration Request",
)
LOGGER = logging.getLogger(__name__)


class CodexUsageError(RuntimeError):
    """A terminal host limit, formatted without account, prompt or credential data."""


class AppServerConnectionError(RuntimeError):
    pass


class CodexThreadUnavailable(RuntimeError):
    """A bound thread could not be read. Never substitute the user's defaults."""


class CodexWriteUnconfirmed(RuntimeError):
    """A mutating RPC lost its reply and must not be sent a second time."""


class CodexSessionBusyError(RuntimeError):
    """The existing native Codex session currently has another writer."""


def _access_denied(item: Dict[str, Any]) -> bool:
    """Classify failed tools without forwarding tool output, command lines or paths."""
    if item.get("type") not in ("commandExecution", "fileChange"):
        return False
    if item.get("status") in ("declined", "denied"):
        return True
    if item.get("status") != "failed" and not item.get("exitCode"):
        return False
    output = str(item.get("aggregatedOutput") or item.get("error") or "").lower()
    return any(word in output for word in (
        "access denied", "access is denied", "permission denied", "permissiondenied", "unauthorizedaccessexception",
        "read-only file system", "拒绝访问", "访问被拒绝", "没有写入权限",
    )) or ("access to the path" in output and "denied" in output)


def _wrong_tool_cwd(item: Dict[str, Any]) -> bool:
    """A scoped command's explicit pre-write check rejected its actual working folder."""
    if (item.get("type") != "commandExecution"
            or (item.get("status") != "failed" and not item.get("exitCode"))):
        return False
    output = str(item.get("aggregatedOutput") or "")
    return any(line.strip() == "MESH_TOOL_CWD_MISMATCH" for line in output.splitlines())


def _sandbox_failure(item: Dict[str, Any]) -> str:
    """Keep a bounded error code only, never a tool transcript or local path."""
    if (item.get("type") not in ("commandExecution", "fileChange")
            or (item.get("status") != "failed" and not item.get("exitCode"))):
        return ""
    output = str(item.get("aggregatedOutput") or item.get("error") or "")
    if not re.search(r"MXC launcher:\s*backend_error|CreateProcessSecurityEnvironment failed", output, re.I):
        return ""
    match = re.search(r"HRESULT\s*=\s*(0x[0-9A-Fa-f]{8})\b", output)
    return "MXC" + (" " + match[1] if match else "")


def _slugify_folder(text: str, fallback: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", text or "").strip("-").lower()
    return (cleaned[:36] or fallback)[:36]


def _extract_turn_user_text(turn: Dict[str, Any]) -> str:
    parts: List[str] = []
    for item in turn.get("items") or []:
        if not isinstance(item, dict) or item.get("type") != "userMessage":
            continue
        for block in item.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                txt = block["text"].strip()
                if txt:
                    parts.append(txt)
    return "\n".join(parts).strip()


def _extract_turn_agent_text(turn: Dict[str, Any]) -> str:
    final_answers: List[str] = []
    all_messages: List[str] = []
    for item in turn.get("items") or []:
        if not isinstance(item, dict) or item.get("type") != "agentMessage":
            continue
        txt = (item.get("text") or "").strip()
        if not txt:
            continue
        all_messages.append(txt)
        if item.get("phase") == "final_answer":
            final_answers.append(txt)
    if final_answers:
        return final_answers[-1]
    return all_messages[-1] if all_messages else ""


class CodexAppServerClient:
    """Thread-safe JSON-RPC 2.0 stdio client for `codex app-server`."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stdin_lock = threading.Lock()
        self._active_lock = threading.Lock()
        self._id_lock = threading.Lock()
        self._active_turn: Optional[Dict[str, Any]] = None
        self._proc: Optional[subprocess.Popen[str]] = None
        self._next_id = 10
        self._mesh_project_id: Optional[str] = None
        self._output: queue.Queue = queue.Queue()
        self._errors: deque = deque(maxlen=20)
        self._db_path: Optional[str] = None

    @staticmethod
    def _drain_output(stream, output: queue.Queue) -> None:
        try:
            for line in stream:
                output.put(line)
        finally:
            output.put(None)

    @staticmethod
    def _drain_errors(stream, errors: deque) -> None:
        for line in stream:
            errors.append(line[-400:])

    def _read_line(self, proc, deadline: float, operation: str) -> str:
        try:
            line = self._output.get(timeout=max(0, deadline - time.monotonic()))
        except queue.Empty:
            self.close()
            raise AppServerConnectionError(f"Codex app-server 等待 {operation} 回包超时") from None
        if line is None:
            self.close()
            raise AppServerConnectionError(f"Codex app-server 在 {operation} 期间退出")
        return line

    def _write_line(self, proc, payload: Dict[str, Any]) -> None:
        result: queue.Queue = queue.Queue(maxsize=1)
        text = json.dumps(payload, ensure_ascii=False) + "\n"

        def write() -> None:
            try:
                with self._stdin_lock:
                    proc.stdin.write(text)
                    proc.stdin.flush()
            except (OSError, ValueError) as exc:
                result.put(exc)
            else:
                result.put(None)

        threading.Thread(target=write, daemon=True).start()
        try:
            error = result.get(timeout=5)
        except queue.Empty:
            self.close()
            raise AppServerConnectionError("Codex app-server 写入超时") from None
        if error:
            self.close()
            raise AppServerConnectionError("Codex app-server 输入管道已关闭") from error

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=2)
                    except Exception:
                        pass

    def interrupt(self) -> None:
        process = self._proc
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    def cancel_turn(self, mesh_thread_id: str = "") -> Dict[str, Any]:
        """Request Codex app-server to interrupt the active turn on this thread via `turn/interrupt`."""
        with self._active_lock:
            active = self._active_turn
            if (not active or (mesh_thread_id and active["mesh_thread_id"] != mesh_thread_id)
                    or active["proc"].poll() is not None):
                return {
                    "ok": False,
                    "cancelled": False,
                    "agent_id": "codex",
                    "host_confirmed": False,
                    "reason": "当前无正在进行的 Codex 推理",
                }
            active["cancelled"] = True
            proc = active["proc"]
            codex_tid = active["codex_thread_id"]
            turn_id = active["turn_id"]
            done_event = active["done_event"]
        with self._id_lock:
            self._next_id += 1
            req_id = self._next_id
        try:
            self._write_line(proc, {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "turn/interrupt",
                "params": {"threadId": codex_tid, "turnId": turn_id},
            })
        except AppServerConnectionError:
            self.interrupt()
        self._output.put("")
        done_event.wait(timeout=3.5)
        confirmed = bool(active.get("host_confirmed"))
        return {
            "ok": True,
            "cancelled": True,
            "agent_id": "codex",
            "host_confirmed": confirmed,
            "billing_warning": (
                "Codex 宿主已确认中断本轮推理；已消耗的额度或计费仍以服务商为准。"
                if confirmed else
                "已向 Codex 发送中断请求，正在等待宿主收尾；上游计费仍以服务商为准。"
            ),
        }

    def _ensure_started(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc

        cfg = get_config()
        codex_exe = cfg.get("codex_exe")
        if not codex_exe or not Path(codex_exe).is_file():
            raise RuntimeError("Cannot find Codex executable (`codex.exe`); check `setup_bridge.py doctor`.")

        env = os.environ.copy()
        for secret_k in ("ANTIGRAVITY_CSRF_TOKEN", "AI_BRIDGE_UI_TOKEN", "AI_BRIDGE_BROWSER_TOKEN", "AI_BRIDGE_ADMIN_TOKEN"):
            env.pop(secret_k, None)
        env["PYTHONUTF8"] = "1"
        env["CODEX_HOME"] = cfg["codex_home"]
        env["AI_BRIDGE_DB"] = self._db_path or cfg["db_path"]

        # Dynamically disable unrelated third-party MCP servers during headless bridge turns
        # so slow external MCP startups (e.g. desktop-only REPLs or offline tools) never stall turns.
        extra_mcp_disables: List[str] = []
        bridge_mcp_args: List[str] = []
        codex_cfg_toml = Path(cfg["codex_home"]) / "config.toml"
        if codex_cfg_toml.is_file():
            try:
                raw_toml = codex_cfg_toml.read_text(encoding="utf-8", errors="ignore")
                names = re.findall(r"^\s*\[mcp_servers\.([A-Za-z0-9_-]+)\]\s*$", raw_toml, re.MULTILINE)
                active_bridge = CODEX_MCP_NAME if CODEX_MCP_NAME in names else "harness_bridge"
                if active_bridge in names:
                    bridge_mcp_args = ["-c", f"mcp_servers.{active_bridge}.tool_timeout_sec=600"]
                for m in re.finditer(r"^\s*\[mcp_servers\.([A-Za-z0-9_-]+)\]\s*$", raw_toml, flags=re.MULTILINE):
                    srv_name = m.group(1)
                    if srv_name != active_bridge:
                        extra_mcp_disables.extend(["-c", f"mcp_servers.{srv_name}.enabled=false"])
            except OSError:
                pass

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.Popen(
            [
                codex_exe,
                *bridge_mcp_args,
                *extra_mcp_disables,
                "app-server",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=creationflags,
        )
        self._proc = proc
        self._mesh_project_id = None
        self._output = queue.Queue()
        self._errors = deque(maxlen=20)
        threading.Thread(target=self._drain_output, args=(proc.stdout, self._output), daemon=True).start()
        threading.Thread(target=self._drain_errors, args=(proc.stderr, self._errors), daemon=True).start()
        self._rpc_raw(
            proc,
            "initialize",
            {
                "capabilities": {"experimentalApi": True},
                "clientInfo": {
                    "name": "harness_bridge",
                    "title": "AI Harness Mesh Bridge",
                    "version": APP_VERSION,
                },
            },
        )
        self._notify_raw(proc, "initialized", {})
        self._ensure_mesh_project_raw(proc)
        return proc

    def _ensure_mesh_project_raw(self, proc: subprocess.Popen[str]) -> Optional[str]:
        """Ensure a visible Project exists under Codex Desktop's left '项目' sidebar."""
        mesh_root = default_codex_desktop_workdir()
        mesh_root.mkdir(parents=True, exist_ok=True)
        mesh_root_str = str(mesh_root).lower()
        try:
            plist = self._rpc_raw(proc, "project/list", {"limit": 50})
            for proj in plist.get("data") or []:
                if proj.get("name") == "总控制台协同工作区":
                    self._mesh_project_id = proj["id"]
                    return self._mesh_project_id
                for r in proj.get("roots") or []:
                    if str(r.get("path") or "").lower() == mesh_root_str:
                        self._mesh_project_id = proj["id"]
                        return self._mesh_project_id
            created = self._rpc_raw(
                proc,
                "project/import",
                {
                    "idempotencyKey": "ai-harness-mesh-bridge-default-project",
                    "name": "总控制台协同工作区",
                    "roots": [{"path": str(mesh_root)}],
                    "threads": [],
                },
            )
            proj_obj = created.get("project") or {}
            self._mesh_project_id = proj_obj.get("id")
        except Exception:
            pass
        return self._mesh_project_id

    def _notify_raw(self, proc: subprocess.Popen[str], method: str, params: Dict[str, Any]) -> None:
        assert proc.stdin is not None
        self._write_line(proc, {"jsonrpc": "2.0", "method": method, "params": params})

    def _reply_server_request(self, proc: subprocess.Popen[str], req_id: Any, message: str) -> None:
        if proc.stdin is None:
            return
        resp = {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32000, "message": message},
        }
        self._write_line(proc, resp)

    def _rpc_raw(self, proc: subprocess.Popen[str], method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        assert proc.stdin is not None and proc.stdout is not None
        with self._id_lock:
            self._next_id += 1
            req_id = self._next_id
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        self._write_line(proc, payload)

        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            line = self._read_line(proc, deadline, method)
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == req_id and "method" not in msg:
                if "error" in msg:
                    if method == "thread/read":
                        raise CodexThreadUnavailable("Codex 未能读取原会话，请核对绑定或重新打开该会话")
                    if method in ("thread/start", "thread/resume", "turn/start") and is_quota_error(msg["error"]):
                        raise CodexUsageError(codex_notice(msg["error"], False))
                    raise RuntimeError(f"codex app-server RPC error on {method}: {msg['error']}")
                return msg.get("result") or {}
            # Decline unexpected server-to-client interactive prompts cleanly so headless stream never blocks
            if "id" in msg and "method" in msg:
                self._reply_server_request(proc, msg["id"], "Interactive prompt declined under approvalPolicy=never.")
        self.close()
        raise AppServerConnectionError(f"Codex app-server 等待 {method} 回包超时")

    def rpc(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            try:
                proc = self._ensure_started()
                return self._rpc_raw(proc, method, params)
            except (AppServerConnectionError, OSError):
                self.close()
                # Losing the response does not mean the host skipped a write.
                # Only methods known to be read-only may be replayed here.
                if method not in ("thread/read", "thread/loaded/list", "config/read", "model/list"):
                    raise CodexWriteUnconfirmed("Codex 连接已中断，操作结果待核对。请先查看原会话或设置，未自动重试") from None
                proc = self._ensure_started()
                return self._rpc_raw(proc, method, params)

    def _thread_write_rpc(self, proc, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return self._rpc_raw(proc, method, params)
        except RuntimeError as error:
            if any(marker in str(error).lower() for marker in ("active writer", "locked by", "open in another app")):
                raise CodexSessionBusyError("原 Codex 会话正在被另一个客户端占用") from error
            raise

    def execute_turn(
        self,
        *,
        prompt_text: str,
        title: str,
        cwd: Path,
        existing_codex_thread_id: Optional[str] = None,
        permission_mode: str = "read-only",
        writable_roots: Optional[List[str]] = None,
        restrict_to_mounts: bool = False,
        model: Optional[str] = None,
        effort: Optional[str] = None,
        images: Optional[List[str]] = None,
        timeout_sec: int = 240,
        release_for_desktop: bool = False,
        mesh_thread_id: Optional[str] = None,
        on_thread_ready: Optional[Any] = None,
        on_turn_started: Optional[Any] = None,
        on_delta: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Start or resume a Desktop-visible Codex thread, run one turn to completion, then unsubscribe."""
        if permission_mode not in ("read-only", "workspace-write"):
            raise ValueError(f"Disallowed permission_mode '{permission_mode}'.")
        if not (restrict_to_mounts and permission_mode == "workspace-write"):
            try:
                cwd.mkdir(parents=True, exist_ok=True)
            except OSError:
                cwd = default_codex_desktop_workdir()

        sandbox_mode = "workspace-write" if permission_mode == "workspace-write" else "read-only"
        if permission_mode == "workspace-write":
            roots = [str(Path(p).resolve()) for p in (writable_roots or [])]
            if not roots:
                raise ValueError("permission_mode='workspace-write' requires explicit writable_roots.")
            cwd = cwd.resolve()
            root_dirs = [Path(root) for root in roots]
            if any(not root.is_dir() for root in root_dirs) or not any(cwd.is_relative_to(root) for root in root_dirs):
                raise ValueError("Codex 工作目录必须位于获准写入的现有目录中")
            sandbox_policy: Dict[str, Any] = {"type": "workspaceWrite", "writableRoots": roots}
            if restrict_to_mounts:
                if not cwd.is_dir():
                    raise ValueError("挂载任务的写入工作目录已不可用")
                sandbox_policy.update(excludeTmpdirEnvVar=True, excludeSlashTmp=True)
        else:
            sandbox_policy = {"type": "readOnly"}

        # A resumed thread may retain its original project roots. Scope both
        # the thread and this turn to the explicitly signed directories.
        scoped = restrict_to_mounts and permission_mode == "workspace-write"
        overrides = {"cwd": str(cwd), "runtimeWorkspaceRoots": roots} if scoped else {}
        with self._lock:
            proc = self._ensure_started()
            codex_tid: Optional[str] = None
            if existing_codex_thread_id:
                resume_params: Dict[str, Any] = {
                    "threadId": existing_codex_thread_id,
                    "approvalPolicy": "never",
                    "sandbox": sandbox_mode,
                }
                resume_params.update(overrides)
                if model:
                    resume_params["model"] = model
                res = self._thread_write_rpc(proc, "thread/resume", resume_params)
                codex_tid = res["thread"]["id"]
                if codex_tid != existing_codex_thread_id:
                    self._rpc_raw(proc, "thread/unsubscribe", {"threadId": codex_tid})
                    raise RuntimeError("Codex 返回了不同的会话 ID，原会话绑定已保留")
            else:
                start_params: Dict[str, Any] = {
                    "cwd": str(cwd.resolve()),
                    "sandbox": sandbox_mode,
                    "approvalPolicy": "never",
                }
                start_params.update(overrides)
                if self._mesh_project_id and not scoped:
                    start_params["projectId"] = self._mesh_project_id
                if model:
                    start_params["model"] = model
                try:
                    started = self._rpc_raw(proc, "thread/start", start_params)
                except CodexUsageError:
                    raise
                except RuntimeError as exc:
                    # Only the server explicitly rejecting an unknown field proves
                    # that no thread was started. Never replay a lost response.
                    reason = str(exc).lower()
                    if ("projectId" in start_params and "rpc error on thread/start:" in reason
                            and "projectid" in reason
                            and any(s in reason for s in ("unknown field", "unrecognized field",
                                                         "unexpected field", "unsupported field"))):
                        start_params.pop("projectId", None)
                        started = self._rpc_raw(proc, "thread/start", start_params)
                    else:
                        raise
                codex_tid = started["thread"]["id"]
                if title:
                    try:
                        self._rpc_raw(proc, "thread/name/set", {"threadId": codex_tid, "name": title[:80]})
                    except Exception:
                        pass

            acknowledged = res if existing_codex_thread_id else started
            model_source = "session_ack"
            actual_model = str(acknowledged.get("model") or (acknowledged.get("thread") or {}).get("model") or "").strip()
            actual_effort = str(acknowledged.get("reasoningEffort") or (acknowledged.get("thread") or {}).get("reasoningEffort") or "").strip()
            result = None
            try:
                if scoped:
                    actual = acknowledged.get("runtimeWorkspaceRoots")
                    policy = acknowledged.get("sandbox") or {}
                    extra = policy.get("writableRoots", []) if isinstance(policy, dict) else None
                    if (not isinstance(actual, list) or not all(isinstance(p, str) and Path(p).is_absolute() for p in actual)
                            or {Path(p).resolve() for p in actual} != set(root_dirs)
                            or not acknowledged.get("cwd") or Path(acknowledged["cwd"]).resolve() != cwd
                            or not isinstance(extra, list)
                            or any(not isinstance(p, str) or not Path(p).is_absolute()
                                   or not any(Path(p).resolve().is_relative_to(root) for root in root_dirs) for p in extra)
                            or policy.get("type") != "workspaceWrite"):
                        raise ValueError("Codex 未确认章程中的可写工作目录，本轮已停止。请核对客户端版本和权限。")
                turn_params: Dict[str, Any] = {
                    "threadId": codex_tid,
                    "input": [{"type": "text", "text": prompt_text}],
                    "sandboxPolicy": sandbox_policy,
                    "approvalPolicy": "never",
                }
                if model:
                    turn_params["model"] = model
                turn_params.update(overrides)
                if effort:
                    turn_params["effort"] = effort
                for path in images or []:
                    turn_params["input"].append({"type": "localImage", "path": path})
                turn_started = self._thread_write_rpc(proc, "turn/start", turn_params)
                turn_id = turn_started["turn"]["id"]
                active = {
                    "mesh_thread_id": mesh_thread_id or "",
                    "codex_thread_id": codex_tid,
                    "turn_id": turn_id,
                    "proc": proc,
                    "cancelled": False,
                    "host_confirmed": False,
                    "done_event": threading.Event(),
                }
                with self._active_lock:
                    self._active_turn = active
                if callable(on_turn_started):
                    on_turn_started(codex_tid, turn_id)
                if callable(on_thread_ready):
                    on_thread_ready(codex_tid, [])

                deadline = time.monotonic() + max(15, int(timeout_sec))
                final_answers: List[str] = []
                all_agent_texts: List[str] = []
                streaming_buf: List[str] = []
                last_delta_emit = 0.0
                turn_status = "completed"
                turn_error: Optional[str] = None
                reported_error = None
                usage_window = {}
                last_limit = None
                last_usage = None
                access_denied = False
                wrong_tool_cwd = False
                sandbox_failure = ""

                def observe_tools(items):
                    nonlocal access_denied, sandbox_failure, wrong_tool_cwd
                    if not scoped:
                        return
                    for item in items or ():
                        if isinstance(item, dict):
                            access_denied |= _access_denied(item)
                            wrong_tool_cwd |= _wrong_tool_cwd(item)
                            sandbox_failure = sandbox_failure or _sandbox_failure(item)

                assert proc.stdout is not None
                cancel_deadline_set = False
                while time.monotonic() < deadline:
                    if active["cancelled"] and not cancel_deadline_set:
                        deadline = min(deadline, time.monotonic() + 6.0)
                        cancel_deadline_set = True
                    try:
                        line = self._read_line(proc, deadline, "turn/completed")
                    except AppServerConnectionError:
                        if active["cancelled"]:
                            turn_status = "interrupted"
                            turn_error = "用户已中止 Codex 本轮推理（连接已结束；上游计费以服务商为准）"
                            break
                        if not is_quota_error(reported_error):
                            raise
                        turn_status, turn_error = "failed", str(reported_error)
                        break
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        evt = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    if "id" in evt and "method" in evt:
                        self._reply_server_request(
                            proc, evt["id"], "Interactive approval declined under approvalPolicy=never."
                        )
                        continue

                    method = evt.get("method")
                    params = evt.get("params") or {}
                    if params.get("turnId") and params["turnId"] != turn_id:
                        continue
                    if method == "thread/tokenUsage/updated":
                        last_usage = codex_usage(params, codex_tid, turn_id) or last_usage
                    elif method == "account/rateLimits/updated":
                        last_limit = params.get("rateLimits")
                    elif (method == "error" and params.get("threadId") == codex_tid
                          and params.get("turnId") == turn_id and params.get("willRetry") is False):
                        reported_error = params.get("error")
                        if is_quota_error(reported_error):
                            # A terminal usage rejection can be the final event before disconnection.
                            # Allow the following completed/account events but never replay this turn.
                            deadline = min(deadline, time.monotonic()+5)
                    elif method == "item/agentMessage/delta" and params.get("threadId") == codex_tid:
                        d_txt = params.get("delta")
                        if isinstance(d_txt, str) and d_txt:
                            streaming_buf.append(d_txt)
                            now_t = time.time()
                            if callable(on_delta) and (now_t - last_delta_emit >= 0.18 or len(streaming_buf) <= 2):
                                last_delta_emit = now_t
                                try:
                                    on_delta("".join(streaming_buf))
                                except Exception:
                                    pass
                    elif method == "item/completed" and params.get("threadId") == codex_tid:
                        item = params.get("item") or {}
                        observe_tools([item])
                        if item.get("type") == "agentMessage":
                            txt = (item.get("text") or "").strip()
                            if txt:
                                all_agent_texts.append(txt)
                                if callable(on_delta):
                                    try:
                                        on_delta(txt)
                                    except Exception:
                                        pass
                                if item.get("phase") == "final_answer":
                                    final_answers.append(txt)
                    elif method == "turn/completed" and params.get("threadId") == codex_tid:
                        turn_obj = params.get("turn") or {}
                        if turn_obj.get("id") and turn_obj.get("id") != turn_id:
                            continue
                        observe_tools(turn_obj.get("items"))
                        if turn_obj.get("model"):
                            actual_model = str(turn_obj["model"]).strip()
                            model_source = "turn_report"
                            actual_effort = ""  # a session default is not a per-turn effort report
                        if turn_obj.get("reasoningEffort"):
                            actual_effort = str(turn_obj["reasoningEffort"]).strip()
                        turn_status = turn_obj.get("status", "completed")
                        if turn_status == "interrupted":
                            active["host_confirmed"] = True
                        if turn_obj.get("error"):
                            turn_error = json.dumps(turn_obj["error"], ensure_ascii=False)
                        break
                else:
                    if active["cancelled"]:
                        turn_status = "interrupted"
                        turn_error = "用户已请求中止 Codex 本轮推理，并已终止本机进程（上游是否停止计费请核对原会话）"
                        self.interrupt()
                    elif is_quota_error(reported_error):
                        turn_status, turn_error = "failed", str(reported_error)
                    else:
                        try:
                            self._rpc_raw(proc, "turn/interrupt", {"threadId": codex_tid, "turnId": turn_id})
                        except Exception:
                            pass
                        raise TimeoutError(f"Codex turn {turn_id} timed out after {timeout_sec}s.")

                answer = final_answers[-1] if final_answers else (all_agent_texts[-1] if all_agent_texts else "")
                if not answer and not turn_error:
                    # Fallback: read persisted turn items if streaming item notification was elided
                    try:
                        rd = self._rpc_raw(proc, "thread/read", {"threadId": codex_tid, "includeTurns": True})
                        for t in reversed(rd.get("thread", {}).get("turns") or []):
                            if t.get("id") == turn_id:
                                answer = _extract_turn_agent_text(t)
                                if t.get("error"):
                                    turn_error = json.dumps(t["error"], ensure_ascii=False)
                                    turn_status = "failed"
                                observe_tools(t.get("items"))
                                break
                    except Exception:
                        pass

                if (reported_error and (not answer or turn_status != "completed")
                        and (not turn_error or is_quota_error(reported_error))):
                    turn_error = json.dumps(reported_error, ensure_ascii=False)
                    turn_status = "failed"
                if is_quota_error(turn_error):
                    usage_window = exhausted_window(last_limit, actual_model)
                    if not usage_window and self._proc is proc:
                        try:
                            snapshot = self._rpc_raw(proc, "account/rateLimits/read", {})
                            usage_window = exhausted_window(snapshot.get("rateLimits"), actual_model)
                        except (OSError, RuntimeError, TimeoutError, ValueError):
                            pass  # Usage details are optional, never retry the original turn.
                    turn_status = "failed"
                    turn_error = codex_notice(turn_error, True, usage_window)
                result = {
                    "codex_thread_id": codex_tid,
                    "quota_window": usage_window if is_quota_error(turn_error) else {},
                    "usage": last_usage,
                    "turn_id": turn_id,
                    "status": turn_status,
                    "cancelled": bool(active["cancelled"] or turn_status == "interrupted"),
                    "host_confirmed": bool(active["host_confirmed"]),
                    "answer_text": "" if (active["cancelled"] or turn_status == "interrupted") else answer,
                    "access_denied": access_denied,
                    "wrong_tool_cwd": wrong_tool_cwd,
                    "sandbox_failure": sandbox_failure,
                    "error": turn_error,
                    "cwd": str(cwd.resolve()),
                    "desktop_ready": False,
                    "actual_model": actual_model,
                    "model_source": model_source,
                    "actual_effort": actual_effort,
                }
            finally:
                with self._active_lock:
                    cur_active = self._active_turn
                    self._active_turn = None
                if cur_active is not None:
                    cur_active["done_event"].set()
                if self._proc is proc:
                    try:
                        self._rpc_raw(proc, "thread/unsubscribe", {"threadId": codex_tid})
                    except Exception:
                        LOGGER.warning("Codex thread unsubscribe failed", exc_info=True)
                if (release_for_desktop and result
                        and result["status"] == "completed" and result["answer_text"]):
                    # Unsubscribe can leave the writer loaded for a grace period. Reap only Mesh's app-server
                    # while holding its RPC lock so the Desktop can immediately open the completed thread.
                    if self._proc is proc:
                        self.close()
                    result["desktop_ready"] = proc.poll() is not None
            return result


class CodexTurnStateStore:
    """Persists known bridge-injected and already-synced turn IDs per Codex native thread."""

    def __init__(self, state_file: Path) -> None:
        self.state_file = state_file
        self._lock = threading.Lock()
        self._data: Dict[str, Dict[str, Any]] = self._load()

    def _load(self) -> Dict[str, Dict[str, Any]]:
        if not self.state_file.is_file():
            return {}
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def _save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")

    def ensure_thread_entry(self, codex_tid: str, *, initialized: bool = True) -> Dict[str, Any]:
        with self._lock:
            entry = self._data.get(codex_tid)
            if not entry:
                entry = {
                    "initialized": initialized,
                    "last_updated_at": 0,
                    "bridge_turn_ids": [],
                    "guidance_turn_ids": [],
                    "reply_turn_ids": [],
                }
                self._data[codex_tid] = entry
                self._save()
            return entry

    def is_known_thread(self, codex_tid: str) -> bool:
        with self._lock:
            return codex_tid in self._data

    def seed_historical_turns(self, codex_tid: str, turn_ids: List[str], updated_at: int) -> None:
        with self._lock:
            entry = self._data.setdefault(
                codex_tid,
                {
                    "initialized": True,
                    "last_updated_at": updated_at,
                    "bridge_turn_ids": [],
                    "guidance_turn_ids": [],
                    "reply_turn_ids": [],
                },
            )
            entry["initialized"] = True
            entry["last_updated_at"] = updated_at
            for tid in turn_ids:
                if tid not in entry["guidance_turn_ids"]:
                    entry["guidance_turn_ids"].append(tid)
                if tid not in entry["reply_turn_ids"]:
                    entry["reply_turn_ids"].append(tid)
            self._save()

    def register_bridge_turn(self, codex_tid: str, turn_id: str) -> None:
        with self._lock:
            entry = self._data.setdefault(
                codex_tid,
                {
                    "initialized": True,
                    "last_updated_at": 0,
                    "bridge_turn_ids": [],
                    "guidance_turn_ids": [],
                    "reply_turn_ids": [],
                },
            )
            if turn_id not in entry["bridge_turn_ids"]:
                entry["bridge_turn_ids"].append(turn_id)
            if turn_id not in entry["guidance_turn_ids"]:
                entry["guidance_turn_ids"].append(turn_id)
            if turn_id not in entry["reply_turn_ids"]:
                entry["reply_turn_ids"].append(turn_id)
            self._save()

    def snapshot(self, codex_tid: str) -> Dict[str, Any]:
        with self._lock:
            e = self._data.get(codex_tid) or {}
            return {
                "initialized": bool(e.get("initialized")),
                "last_updated_at": int(e.get("last_updated_at") or 0),
                "bridge_turn_ids": set(e.get("bridge_turn_ids") or []),
                "guidance_turn_ids": set(e.get("guidance_turn_ids") or []),
                "reply_turn_ids": set(e.get("reply_turn_ids") or []),
            }

    def mark_guidance_logged(self, codex_tid: str, turn_id: str) -> None:
        with self._lock:
            entry = self._data.setdefault(
                codex_tid,
                {"initialized": True, "last_updated_at": 0, "bridge_turn_ids": [], "guidance_turn_ids": [], "reply_turn_ids": []},
            )
            if turn_id not in entry["guidance_turn_ids"]:
                entry["guidance_turn_ids"].append(turn_id)
            self._save()

    def mark_reply_logged(self, codex_tid: str, turn_id: str) -> None:
        with self._lock:
            entry = self._data.setdefault(
                codex_tid,
                {"initialized": True, "last_updated_at": 0, "bridge_turn_ids": [], "guidance_turn_ids": [], "reply_turn_ids": []},
            )
            if turn_id not in entry["reply_turn_ids"]:
                entry["reply_turn_ids"].append(turn_id)
            self._save()

    def update_timestamp(self, codex_tid: str, updated_at: int) -> None:
        with self._lock:
            if codex_tid in self._data and self._data[codex_tid].get("last_updated_at") != updated_at:
                self._data[codex_tid]["last_updated_at"] = updated_at
                self._save()


def open_thread_in_codex_desktop(codex_tid: str) -> bool:
    """Trigger Codex Desktop's official `codex://threads/<id>` protocol handler so UI updates without manual refresh."""
    if codex_tid and not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", codex_tid):
        return False
    uri = f"codex://threads/{codex_tid}" if codex_tid else "codex://"
    try:
        if os.name == "nt":
            os.startfile(uri)  # type: ignore[attr-defined]
        else:
            import sys
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", uri])
        return True
    except Exception:
        return False


def default_codex_desktop_workdir(thread_id: str = "", title: str = "") -> Path:
    _ = (thread_id, title)
    return resolve_safe_workspace_dir("Codex", "MeshBridge")


_SHARED_CLIENT_LOCK = threading.Lock()
_SHARED_CLIENT: Optional[CodexAppServerClient] = None
_SHARED_TURN_STORE: Optional[CodexTurnStateStore] = None


def get_shared_codex_runtime() -> Tuple[CodexAppServerClient, CodexTurnStateStore]:
    global _SHARED_CLIENT, _SHARED_TURN_STORE
    with _SHARED_CLIENT_LOCK:
        if _SHARED_CLIENT is None:
            _SHARED_CLIENT = CodexAppServerClient()
        if _SHARED_TURN_STORE is None:
            state_dir = Path(get_config()["state_dir"])
            _SHARED_TURN_STORE = CodexTurnStateStore(state_dir / "codex-turn-state.json")
        return _SHARED_CLIENT, _SHARED_TURN_STORE


BUSY_RETRY_SECONDS = 8
BUSY_RETRY_LIMIT = 8


class CodexAppServerBridge:
    """Background auto-streaming & human-guidance sync worker for OpenAI Codex Desktop."""

    def __init__(self, db_path: str, poll_interval_sec: float = 1.5) -> None:
        self.db_path = db_path
        self.poll_interval_sec = max(0.8, float(poll_interval_sec))
        self._busy_retries: Dict[str, int] = {}
        self._settings_path = Path(get_config()["state_dir"]) / "codex-listener.json"
        self._lock = threading.Lock()
        self._enabled = False
        self._reconnect = threading.Event()
        self._thread: Optional[threading.Thread] = None

        # Restore persisted toggle state (defaults to True so Codex works out-of-the-box like DSH!)
        initial_enabled = self._load_enabled_default()
        if initial_enabled:
            self.set_enabled(True)

    def _load_enabled_default(self) -> bool:
        configured = load_overrides().get("auto_sync_codex")
        if isinstance(configured, bool):
            return configured
        if not self._settings_path.is_file():
            self._save_enabled(True)
            return True
        try:
            data = json.loads(self._settings_path.read_text(encoding="utf-8"))
            return bool(data.get("enabled", True))
        except Exception:
            return True

    def _save_enabled(self, flag: bool) -> None:
        try:
            self._settings_path.parent.mkdir(parents=True, exist_ok=True)
            self._settings_path.write_text(
                json.dumps({"enabled": bool(flag), "updated_at": time.time()}, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, flag: bool) -> bool:
        with self._lock:
            self._enabled = bool(flag)
            self._save_enabled(self._enabled)
            if self._enabled and (self._thread is None or not self._thread.is_alive()):
                self._thread = threading.Thread(target=self._loop, name="codex-appserver-bridge", daemon=True)
                self._thread.start()
            elif not self._enabled:
                try:
                    BridgeBus(db_path=self.db_path).touch_presence("codex", status="idle", note="codex-stream-paused")
                except Exception:
                    pass
            return self._enabled

    def shutdown(self) -> None:
        with self._lock:
            self._enabled = False
        if _SHARED_CLIENT is not None:
            _SHARED_CLIENT.interrupt()
            _SHARED_CLIENT.close()

    def request_reconnect(self) -> None:
        self._reconnect.set()

    def cancel_active_turn(self, thread_id: str) -> Dict[str, Any]:
        if _SHARED_CLIENT is None:
            return {
                "ok": False,
                "cancelled": False,
                "agent_id": "codex",
                "host_confirmed": False,
                "reason": "当前无正在进行的 Codex 推理",
            }
        return _SHARED_CLIENT.cancel_turn(thread_id)

    def _resolve_thread_permissions(
        self, bus: BridgeBus, thread_id: str, msg: Dict[str, Any]
    ) -> Tuple[str, List[str], Optional[Path]]:
        """Determine safe sandbox policy (`read-only` default; `workspace-write` only when explicitly granted)."""
        req_writes = [p for p in (msg.get("allowed_write_paths") or []) if p]
        mission = bus.get_mission_by_thread(thread_id)
        if mission and (mission.get("charter") or {}).get("isolation_mode") == "git_worktree":
            from mesh_worktree import resolve_worktree_assignment
            assignment = resolve_worktree_assignment(bus, mission, "codex", msg)
            if assignment:
                return "workspace-write", assignment["roots"], Path(assignment["cwd"])
            return "read-only", [], None
        if mission and mission.get("status") == "executing" and mission.get("charter"):
            charter = mission["charter"]
            members = {m["agent"]: m for m in charter.get("members", [])}
            role = members.get("codex")
            if role:
                granted = [p for p in (role.get("allowed_write_paths") or []) if p]
                if granted and req_writes:
                    sender = str(msg.get("sender") or "").strip().lower()
                    kind = str(msg.get("kind") or "").strip().lower()
                    if sender != "user" and not (sender == str(charter.get("lead") or "").lower() and kind in ("handoff", "task_request")):
                        raise ValueError("仅人类或任务主责可向 Codex 派发写入路径授权")
                    req_writes = validate_write_paths(mission["brief"].get("mounts"), req_writes, grants=granted)
                    granted_dirs = [Path(grant).resolve() for grant in granted]
                    requested_dirs = [Path(item).resolve() for item in req_writes]
                    if any(not root.is_dir() for root in requested_dirs):
                        raise ValueError("Codex 沙箱只接受已存在的授权目录，不能扩大文件级授权")
                    if all(any(root.is_relative_to(grant) for grant in granted_dirs) for root in requested_dirs):
                        return "workspace-write", list(map(str, requested_dirs)), requested_dirs[0]
        if req_writes:
            raise ValueError("请求的写入路径未全部获得批准")
        return "read-only", [], None

    def _dispatch_message(self, bus: BridgeBus, msg: Dict[str, Any], claim_id: Optional[str] = None) -> None:
        client, turn_store = get_shared_codex_runtime()
        client._db_path = self.db_path
        tid = msg["thread_id"]
        check_compliance_and_secrets(payload_text=msg.get("body", ""))

        th_info = bus.get_thread(tid)["thread"]
        raw_title = th_info.get("title") or msg.get("subject") or "协同会话"
        display_title = raw_title if raw_title.startswith("[") else f"[总控制台] {raw_title}"

        stored_ps = bus.get_peer_session(tid, "codex")
        existing_codex_tid = stored_ps["native_session_id"] if stored_ps else None
        perm_mode, write_roots, charter_ws = self._resolve_thread_permissions(bus, tid, msg)
        # An open desktop editor can occupy the writer on a follow-up or signed handoff.
        # Keep the binding through acceptance. The console opens it after resolution.
        mission = bus.get_mission_by_thread(tid)
        handoff = get_config()["codex_open_completed"] and not mission

        if charter_ws:
            cwd = charter_ws.resolve()
            if (mission and (mission.get("charter") or {}).get("isolation_mode") == "git_worktree"
                    and stored_ps and Path(stored_ps.get("workdir") or ".").resolve() != cwd):
                # Don't resume a thread whose tools are still bound to the main checkout.
                existing_codex_tid = None
        elif stored_ps and stored_ps.get("workdir"):
            cwd = Path(stored_ps["workdir"]).resolve()
        else:
            cwd = default_codex_desktop_workdir(tid, raw_title)

        header = (
            f"[来自总控制台 / {msg['sender']} → codex | thread={tid} | msg={msg['message_id']} | kind={msg['kind']}]\n"
            + (f"主题：{msg['subject']}\n" if msg.get("subject") else "")
            + "（本消息由 Mesh 通过 Codex app-server 投递，当前会话已绑定任务。"
            "请直接在本对话中给出完整回复，桥接器会自动将你的最终回复回传总控制台，无需再次调用 bridge_reply；默认只读，严禁泄露凭据。）\n\n"
        )
        if perm_mode == "workspace-write":
            header += "本轮用户手动授权的可写目录仅限下列范围。请遵守宿主实际权限。\n" + "\n".join(write_roots) + "\n"
            header += ("若宿主拒绝访问，请立即停止，不要更改权限。若要求的写入未完成，请用 "
                       "[MESH_WRITE_FAILED] 开头报告。不得将预期内容当作已写入的结果。\n")
        full_prompt = header + (msg.get("body") or "")

        bus.touch_presence("codex", status="online", active_thread_id=tid, note="codex-appserver-streaming")

        def _on_ready(c_tid: str, seeded_turns: Optional[List[str]] = None) -> None:
            turn_store.ensure_thread_entry(c_tid, initialized=True)
            if seeded_turns:
                turn_store.seed_historical_turns(c_tid, seeded_turns, 0)
            bus.set_peer_session(tid, "codex", c_tid, str(cwd))

        def _on_turn(c_tid: str, t_id: str) -> None:
            if claim_id:
                bus.confirm_delivery("codex", msg["message_id"], claim_id)
            turn_store.register_bridge_turn(c_tid, t_id)
            bus.upsert_live_stream(
                tid,
                "codex",
                body="",
                mode="status",
                phase="thinking",
                status_note="Codex AppServer 已接单，正在推演思考…",
                in_reply_to=msg["message_id"],
            )

        def _on_delta(partial_txt: str) -> None:
            bus.upsert_live_stream(
                tid,
                "codex",
                body=partial_txt,
                mode="replace",
                phase="streaming",
                status_note=f"Codex 正在实时流式输出 ({len(partial_txt)} 字)…",
                in_reply_to=msg["message_id"],
            )

        isolated = (perm_mode == "workspace-write" and mission
                    and (mission.get("charter") or {}).get("isolation_mode") == "git_worktree")
        if isolated:
            from mesh_worktree import delivery_preview
            before_write = delivery_preview(bus, tid, "codex", msg)
        try:
            from mesh_inputs import image_paths
            result = client.execute_turn(
                prompt_text=full_prompt,
                images=image_paths(msg.get("evidence", [])) if msg["sender"] == "user" else [],
                title=display_title,
                cwd=cwd,
                existing_codex_thread_id=existing_codex_tid,
                permission_mode=perm_mode,
                writable_roots=write_roots,
                restrict_to_mounts=bool(mission and mission["brief"].get("mounts")),
                timeout_sec=240,
                release_for_desktop=handoff,
                mesh_thread_id=tid,
                on_thread_ready=_on_ready,
                on_turn_started=_on_turn,
                on_delta=_on_delta,
            )
        finally:
            bus.clear_live_stream(tid, "codex")

        store_usage(bus, msg["message_id"], "codex", result.get("usage"))
        if result.get("cancelled") or result.get("status") == "interrupted":
            if result.get("host_confirmed"):
                raise RuntimeError("用户已中止 Codex 本轮推理（宿主已确认中断；上游计费以服务商为准）")
            raise RuntimeError(result.get("error") or "用户已请求中止 Codex 本轮推理（上游计费以服务商为准）")
        if result.get("status") != "completed" or result.get("error"):
            detail = result.get("error") or ""
            if is_quota_error(detail):
                raise CodexUsageError(codex_notice(detail, bool(result.get("turn_id")), result.get("quota_window")))
            if detail:
                try:
                    parsed = json.loads(detail)
                    if isinstance(parsed, dict):
                        detail = parsed.get("message") or detail
                except (ValueError, TypeError):
                    pass
            suffix = f"：{str(detail)[:500]}" if detail else ""
            raise RuntimeError(f"Codex 轮次未完成（{result.get('status') or 'unknown'}）{suffix}")

        # Avoid duplicate reply if Codex also explicitly invoked MCP `bridge_reply(in_reply_to=msg['message_id'])`
        existing_reply = bus.find_reply(msg["message_id"])
        already_replied = bool(existing_reply and existing_reply["sender"] == "codex")

        answer_text = (result.get("answer_text") or "").strip()
        if perm_mode == "workspace-write":
            if result.get("sandbox_failure"):
                raise RuntimeError(f"Codex 隔离环境启动失败（{result['sandbox_failure']}）。请保留只读模式并检查原会话。")
            if result.get("wrong_tool_cwd"):
                raise RuntimeError("Codex 工具工作目录与签发目录不一致。请保留只读模式，核对宿主工具实际启动位置。")
            if result.get("access_denied") or answer_text.startswith("[MESH_WRITE_FAILED]"):
                # A completed model turn can still contain a failed tool call. Never
                # automatically repeat a partially completed write or log its payload.
                reason = "宿主拒绝了工具访问" if result.get("access_denied") else "主责报告写入未完成"
                raise RuntimeError(f"{reason}。请在 Codex 原会话核实已产生的文件和权限，再决定是否重试。")
            if isolated and delivery_preview(bus, tid, "codex", msg) == before_write:
                raise RuntimeError("未发现本轮可核对的工作树变更。请核对原会话与已有文件，勿直接重复派发。")
        if answer_text and not already_replied:
            recipient = msg["sender"] if msg["sender"] != "codex" else "user"
            bus.send_message(
                sender="codex",
                recipient=recipient,
                kind="reply",
                in_reply_to=msg["message_id"],
                subject="[codex 端内流式回复]",
                body=answer_text,
                thread_id=tid,
                authorization_source="Live codex app-server streaming reply",
                hop_depth=min(int(msg.get("hop_depth") or 0) + 1, int(get_config()["max_hops"])),
                allow_duplicate=True,
            )
        elif not already_replied:
            raise RuntimeError("Codex 轮次结束，但没有可回传的回复")

        if result.get("actual_model") or msg.get("message_id"):
            try:
                bus.record_model_trace(
                    "codex",
                    thread_id=tid,
                    actual_model=str(result.get("actual_model") or ""),
                    message_id=msg["message_id"], source=result.get("model_source") or "unreported",
                    actual_effort=str(result.get("actual_effort") or ""),
                )
            except Exception:
                pass
        if handoff and result.get("desktop_ready") and get_config()["codex_open_completed"]:
            if not open_thread_in_codex_desktop(result["codex_thread_id"]):
                LOGGER.warning("Could not open the completed Codex conversation in Desktop")

        mission = bus.get_mission_by_thread(tid)
        if mission:
            collect_phase_messages(bus, mission)

    def _has_recent_duplicate_guidance(self, bus: BridgeBus, thread_id: str, body: str) -> bool:
        cutoff = time.time() - 180.0
        with bus._connect() as conn:
            rows = conn.execute(
                "SELECT body FROM messages WHERE thread_id = ? AND kind = 'guidance' AND recipient = 'codex' AND created_at >= ?",
                (thread_id, cutoff),
            ).fetchall()
        norm = body.strip()
        return any((r["body"] or "").strip() == norm for r in rows)

    def _sync_human_guidance_once(self, bus: BridgeBus) -> None:
        """Inspect bound Codex threads via `thread/read` and mirror any user turns typed inside Codex Desktop."""
        with bus._connect() as conn:
            bindings = [
                (row["native_session_id"], row["thread_id"])
                for row in conn.execute(
                    "SELECT native_session_id, thread_id FROM peer_sessions WHERE harness = 'codex' ORDER BY updated_at DESC LIMIT 25"
                )
            ]
        if not bindings:
            return

        client, turn_store = get_shared_codex_runtime()
        for codex_tid, bridge_tid in bindings:
            if not self._enabled:
                break
            try:
                # Lightweight metadata read first (`includeTurns=False`) to check `updatedAt`
                snap = turn_store.snapshot(codex_tid)
                meta_res = client.rpc("thread/read", {"threadId": codex_tid, "includeTurns": False})
                meta_thread = meta_res.get("thread") or {}
                updated_at = int(meta_thread.get("updatedAt") or 0)

                if snap["initialized"] and updated_at <= snap["last_updated_at"]:
                    # Also double-check if there was a turn whose guidance was logged while `inProgress`
                    # and hasn't had its completed reply logged yet:
                    pending_completion = snap["guidance_turn_ids"] - snap["reply_turn_ids"]
                    if not pending_completion:
                        continue

                full_res = client.rpc("thread/read", {"threadId": codex_tid, "includeTurns": True})
                thread_obj = full_res.get("thread") or {}
                turns = thread_obj.get("turns") or []

                # Legacy session first-sight hydration: mark historical turns as already seen so old history isn't replayed
                if not turn_store.is_known_thread(codex_tid):
                    turn_store.seed_historical_turns(
                        codex_tid,
                        [t["id"] for t in turns if isinstance(t, dict) and t.get("id")],
                        updated_at,
                    )
                    continue

                snap = turn_store.snapshot(codex_tid)
                for turn in turns:
                    if not isinstance(turn, dict):
                        continue
                    turn_id = turn.get("id")
                    if not turn_id or turn_id in snap["bridge_turn_ids"]:
                        continue

                    user_text = _extract_turn_user_text(turn)
                    if not user_text:
                        continue
                    if any(user_text.startswith(pfx) for pfx in BRIDGE_INPUT_PREFIXES):
                        turn_store.register_bridge_turn(codex_tid, turn_id)
                        continue

                    # 1) Mirror user's in-window guidance immediately (even while turn is still `inProgress`!)
                    if turn_id not in snap["guidance_turn_ids"]:
                        if not self._has_recent_duplicate_guidance(bus, bridge_tid, user_text):
                            g_msg = bus.send_message(
                                sender="user",
                                recipient="codex",
                                kind="guidance",
                                subject="[codex 端内人工指导]",
                                body=user_text,
                                thread_id=bridge_tid,
                                authorization_source="In-window user guidance inside Codex Desktop",
                                allow_duplicate=True,
                            )
                            bus.ack_messages("codex", [g_msg["message_id"]])
                        turn_store.mark_guidance_logged(codex_tid, turn_id)
                        snap["guidance_turn_ids"].add(turn_id)

                    # 2) Once Codex finishes answering that user guidance turn, mirror Codex's adjusted response!
                    if turn.get("status") == "completed" and turn_id not in snap["reply_turn_ids"]:
                        agent_text = _extract_turn_agent_text(turn)
                        if agent_text:
                            bus.send_message(
                                sender="codex",
                                recipient="user",
                                kind="status",
                                subject="[codex 已采纳端内指导]",
                                body=agent_text,
                                thread_id=bridge_tid,
                                authorization_source="Live Codex Desktop guidance follow-up reply",
                                allow_duplicate=True,
                            )
                            mission = bus.get_mission_by_thread(bridge_tid)
                            if mission:
                                collect_phase_messages(bus, mission)
                        turn_store.mark_reply_logged(codex_tid, turn_id)
                        snap["reply_turn_ids"].add(turn_id)

                all_done = all(t.get("status") != "inProgress" for t in turns if isinstance(t, dict))
                if all_done:
                    turn_store.update_timestamp(codex_tid, updated_at)
            except AppServerConnectionError:
                LOGGER.warning("Codex guidance synchronization stopped after a connection failure")
                break
            except Exception:
                # Thread may have been archived/deleted in Codex Desktop or app-server restarted; skip quietly
                continue

    def poll_once(self, bus: BridgeBus) -> None:
        bus.touch_presence("codex", status="listening", note="codex-appserver-streaming")
        if not hasattr(self, "_busy_retries"):
            self._busy_retries = {}
        direct = bus.fetch_inbox("codex", unread_only=True, mark_read=False, limit=5, direct_only=True, available_only=True)
        for msg in direct:
            if not self._enabled:
                break
            mid = msg["message_id"]
            claim_id = bus.claim_delivery("codex", mid)
            if not claim_id:
                continue
            deferred = False
            try:
                self._dispatch_message(bus, msg, claim_id)
            except CodexUsageError as exc:
                bus.clear_live_stream(msg["thread_id"], "codex")
                bus.fail_delivery("codex", mid, claim_id, str(exc))
            except CodexSessionBusyError:
                retries = self._busy_retries.get(mid, 0)
                if retries >= BUSY_RETRY_LIMIT:
                    bus.clear_live_stream(msg["thread_id"], "codex")
                    bus.fail_delivery("codex", mid, claim_id,
                                      "原 Codex 会话仍被占用，已停止自动重试。请在桌面端释放该会话后重试，原绑定已保留。")
                else:
                    deferred = bus.defer_delivery("codex", mid, claim_id, retry_after=BUSY_RETRY_SECONDS)
                    if deferred:
                        self._busy_retries[mid] = retries + 1
                        bus.upsert_live_stream(msg["thread_id"], "codex", mode="status", phase="waiting",
                                               status_note=f"原 Codex 会话被占用，等待释放后续接（重试 {retries+1}/{BUSY_RETRY_LIMIT}）。",
                                               in_reply_to=mid)
            except Exception as exc:
                LOGGER.exception("Codex delivery failed for %s", mid)
                bus.fail_delivery("codex", mid, claim_id, f"Codex app-server 执行异常：{exc}")
            finally:
                if not deferred:
                    self._busy_retries.pop(mid, None)
                    bus.release_delivery(mid, claim_id)
        if self._enabled:
            self._sync_human_guidance_once(bus)
            bus.touch_presence("codex", status="listening", note="codex-appserver-streaming")

    def _loop(self) -> None:
        bus = BridgeBus(db_path=self.db_path)
        while True:
            with self._lock:
                if not self._enabled:
                    self._thread = None
                    return
            try:
                if self._reconnect.is_set():
                    self._reconnect.clear()
                    if _SHARED_CLIENT is not None:
                        _SHARED_CLIENT.close()
                self.poll_once(bus)
            except Exception:
                LOGGER.exception("Codex listener polling failed")
            steps = max(1, int(self.poll_interval_sec / 0.25))
            for _ in range(steps):
                if not self._enabled:
                    break
                time.sleep(0.25)
