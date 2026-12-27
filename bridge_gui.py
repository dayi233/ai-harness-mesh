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
import hashlib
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
import mesh_dsbot
import mesh_native
from mesh_workspace import normalize_mounts, validate_write_paths
from mesh_workspace_ui import pick_folder
from mesh_preflight import catalog_preflight, plugin_preflight
from mesh_readiness import evaluate_agent_readiness, evaluate_all_readiness, query_tracking_status
from mesh_recovery import classify_error, inspect_mission_recovery, verify_write_delivery
from mesh_models_v2 import agy_model_status_v2, enrich_native_model_result, save_agy_selection
from mesh_capabilities import ADAPTER_PROTOCOL_VERSION, build_capability_matrix, negotiate_protocol_version, sanitize_capabilities
from mesh_diagnostics import build_diagnostic_bundle_bytes, build_redacted_diagnostics
import mesh_updates
from mesh_gui_services import (
    build_onboarding_snippets as _build_onboarding_snippets,
    cordis_stream_blocks as _cordis_stream_blocks,
    format_shell_cmd as _format_shell_cmd,
    get_dsh_plugin_status as _get_dsh_plugin_status,
    inspect_git_diff as _inspect_git_diff,
    set_cordis_plugin_enabled as _set_cordis_plugin_enabled,
    validate_config_overrides,
)
from mesh_workflows_v2 import (
    create_pipeline_stages,
    create_subtask,
    dispatch_dispute_arbitration,
    list_pipeline_stages,
    list_subtasks,
    reconcile_and_advance_master_slave,
    reconcile_and_advance_pipeline,
    resolve_preset_policy,
    structured_error,
    update_subtask,
)
from mesh_orchestrator import suggest_team, MissionOrchestratorWorker, build_mission_progress_report, compute_mission_metrics
from mesh_advice import remember_default, recent_defaults
from mesh_worktree import (
    adopt_worktree,
    discard_worktree,
    dispatch_member_worktree,
    resolve_worktree_assignment,
    list_mission_worktrees,
    provision_member_worktree,
    rollback_worktree,
    run_worktree_tests,
)
from mesh_evidence import (
    add_ledger_entry,
    build_disagreement_summary,
    create_claim,
    list_claims,
    list_ledger_entries,
    update_claim_status,
)
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict
from urllib.parse import parse_qs, unquote, urlparse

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
    clear_ui_session_token,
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
    write_ui_session_token,
)
from bridge_missions import (
    approve_charter,
    collect_phase_messages,
    recover_background_jobs,
    start_peer_reviews,
    start_proposals,
    retry_job, mission_control,
)
from codex_appserver_bridge import CodexAppServerBridge, open_thread_in_codex_desktop
from cli_stream_bridge import ALL_CLI_STREAM_AGENTS, UniversalCliStreamBridge, open_cli_session_in_terminal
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


# Modular backend service helpers live in `mesh_gui_services.py` and are re-exported above.


from mesh_gui_page import HTML_PAGE  # noqa: E402,F401

def agy_model_status():
    return agy_model_status_v2(state_dir=STATE_DIR, background=True)


def diagnostic_snapshot(bus, *, include_logs: bool = False):
    """Export only fixed labels, numeric counts, redacted preflight/capabilities, and runtime versions."""
    orch = (
        BridgeGUIHandler.orchestrator_worker.health_snapshot()
        if getattr(BridgeGUIHandler, "orchestrator_worker", None)
        else None
    )
    return build_redacted_diagnostics(bus, orchestrator_health=orch, include_logs=include_logs)


class MeshHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    max_concurrent_requests = 48

    if os.name == "nt":
        allow_reuse_address = False
        allow_reuse_port = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._conn_semaphore = threading.BoundedSemaphore(self.max_concurrent_requests)
        super().__init__(*args, **kwargs)

    def server_bind(self) -> None:
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._conn_semaphore.acquire(blocking=False):
            body = b'{"ok":false,"error":"too_many_requests"}'
            try:
                request.settimeout(0.5)
                try:
                    request.recv(4096)
                except OSError:
                    pass
                request.sendall(
                    (
                        f"HTTP/1.1 503 Service Unavailable\r\n"
                        f"Content-Type: application/json\r\n"
                        f"Content-Length: {len(body)}\r\n"
                        f"Connection: close\r\n\r\n"
                    ).encode("ascii")
                    + body
                )
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._conn_semaphore.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._conn_semaphore.release()


class BridgeGUIHandler(BaseHTTPRequestHandler):
    bus: BridgeBus
    codex_worker: CodexAppServerBridge
    cli_worker: UniversalCliStreamBridge | None = None
    last_ui_heartbeat: float = 0.0
    browser_token = secrets.token_urlsafe(32)
    restart_requested = threading.Event()
    _session_lock = threading.Lock()
    _bootstrap_codes: Dict[str, Dict[str, Any]] = {}
    _sessions: Dict[str, Dict[str, Any]] = {}
    SESSION_IDLE_TIMEOUT_SEC = 14400.0
    SESSION_MAX_LIFETIME_SEC = 86400.0

    @classmethod
    def issue_bootstrap_code(cls, *, ttl_sec: float = 120.0, from_disk: bool = False) -> str:
        """Issue a short-lived, single-use bootstrap code distinct from long-lived credentials (B1)."""
        code = f"boot_{secrets.token_urlsafe(24)}"
        code_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
        now = time.time()
        with cls._session_lock:
            expired = [k for k, v in cls._bootstrap_codes.items() if v["expires_at"] <= now]
            for k in expired:
                cls._bootstrap_codes.pop(k, None)
            while len(cls._bootstrap_codes) >= 64:
                oldest = next(iter(cls._bootstrap_codes))
                cls._bootstrap_codes.pop(oldest, None)
            cls._bootstrap_codes[code_hash] = {
                "expires_at": now + max(5.0, float(ttl_sec)),
                "from_disk": bool(from_disk),
            }
        return code

    @classmethod
    def reset_sessions(cls) -> None:
        """Invalidate all bootstrap codes and active per-window sessions (B1)."""
        with cls._session_lock:
            cls._bootstrap_codes.clear()
            cls._sessions.clear()

    @classmethod
    def _redeem_bootstrap_code(
        cls,
        code: str,
        *,
        state_dir: Optional[Path] = None,
    ) -> Optional[Tuple[str, str]]:
        if not code:
            return None
        now = time.time()
        code_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
        matched = False
        from_disk = False
        with cls._session_lock:
            entry = cls._bootstrap_codes.pop(code_hash, None)
            if entry is not None:
                if entry["expires_at"] >= now:
                    matched = True
                    from_disk = bool(entry.get("from_disk"))
        if from_disk:
            clear_ui_session_token(state_dir=state_dir)
        if not matched and not hmac.compare_digest(code.encode("utf-8"), cls.browser_token.encode("utf-8")):
            return None
        cookie_id = secrets.token_urlsafe(32)
        page_csrf = secrets.token_urlsafe(32)
        cookie_hash = hashlib.sha256(cookie_id.encode("utf-8")).hexdigest()
        with cls._session_lock:
            cls._prune_sessions_locked(now)
            while len(cls._sessions) >= 64:
                oldest = min(cls._sessions.items(), key=lambda kv: kv[1]["last_seen"])[0]
                cls._sessions.pop(oldest, None)
            cls._sessions[cookie_hash] = {
                "csrf": page_csrf,
                "created_at": now,
                "last_seen": now,
            }
        return cookie_id, page_csrf

    @classmethod
    def _prune_sessions_locked(cls, now: float) -> None:
        dead = [
            k
            for k, v in cls._sessions.items()
            if (now - v["created_at"]) > cls.SESSION_MAX_LIFETIME_SEC
            or (now - v["last_seen"]) > cls.SESSION_IDLE_TIMEOUT_SEC
        ]
        for k in dead:
            cls._sessions.pop(k, None)

    def _cookie_session_id(self) -> str:
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return ""
        jar = SimpleCookie()
        try:
            jar.load(raw_cookie)
        except Exception:
            return ""
        morsel = jar.get("mesh_ui_session")
        return str(morsel.value or "") if morsel else ""

    def _get_valid_window_session(self) -> Optional[Tuple[str, Dict[str, Any]]]:
        cookie_id = self._cookie_session_id()
        if not cookie_id:
            return None
        cookie_hash = hashlib.sha256(cookie_id.encode("utf-8")).hexdigest()
        now = time.time()
        with self._session_lock:
            self._prune_sessions_locked(now)
            sess = self._sessions.get(cookie_hash)
            if not sess:
                return None
            sess["last_seen"] = now
            return cookie_hash, dict(sess)

    def _revoke_current_session(self) -> None:
        cookie_id = self._cookie_session_id()
        if not cookie_id:
            return
        cookie_hash = hashlib.sha256(cookie_id.encode("utf-8")).hexdigest()
        with self._session_lock:
            self._sessions.pop(cookie_hash, None)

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
            elif agent_id in ALL_CLI_STREAM_AGENTS and agent.get("transport") == "cli_stream" and self.cli_worker:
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

    def _has_valid_ui_session(self) -> Optional[Dict[str, Any]]:
        sess = self._get_valid_window_session()
        if sess is not None:
            return sess[1]
        hdr = self.headers.get("X-Mesh-Session", "")
        if hdr and hmac.compare_digest(hdr.encode("utf-8"), self.browser_token.encode("utf-8")):
            return {"csrf": self.browser_token}
        return None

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
        agent = re.fullmatch(r"/api/mesh/([a-z0-9][a-z0-9_-]{0,63})/[a-z-]+", path)
        agent_id = agent[1] if agent else "dsh" if path.startswith("/api/dsh/") and path.rsplit("/", 1)[-1] in {"poll", "bind", "guidance", "stream", "reply", "claim", "ack", "fail"} else None
        if agent_id:
            expected = f"Bearer {mesh_agent_token(agent_id)}"
            supplied = self.headers.get("Authorization", "")
            if not hmac.compare_digest(supplied.encode(), expected.encode()):
                self._send_json({"ok": False, "error": "Mesh authentication required"}, status=401)
                return False
            if not self.bus.is_agent_enabled(agent_id):
                self._send_json({"ok": False, "error": "Agent is disabled or revoked"}, status=403)
                return False
            return True
        supplied = self.headers.get("X-Mesh-Session", "")
        if not supplied:
            self._send_json({"ok": False, "error": "Mesh authentication required"}, status=401)
            return False
        sess = self._get_valid_window_session()
        if sess is not None and hmac.compare_digest(supplied.encode(), sess[1]["csrf"].encode()):
            return True
        if hmac.compare_digest(supplied.encode(), self.browser_token.encode()):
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
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Mesh-Protocol", ADAPTER_PROTOCOL_VERSION)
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
        upload = urlparse(self.path).path in ("/api/zip-preview", "/api/text-preview", "/api/send", "/api/missions")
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
            if m.get("allowed_write_paths") and ag == "dsh":
                mission = self.bus.get_mission_by_thread(m["thread_id"])
                if (mission or {}).get("charter", {}) and mission["charter"].get("isolation_mode") == "git_worktree":
                    try:
                        if self.headers.get("X-Mesh-Worktree") != "1":
                            raise ValueError("请更新 DSH 工作树插件并重启宿主")
                        m["worktree_assignment"] = resolve_worktree_assignment(self.bus, mission, ag, m)
                    except ValueError as exc:
                        # One stale checkout must not prevent unrelated threads
                        # from reaching DSH, or fall back to its default folder.
                        claim = self.bus.claim_delivery(ag, m["message_id"])
                        if claim:
                            self.bus.fail_delivery(ag, m["message_id"], claim, str(exc))
                        m["_skip_delivery"] = True
                        continue
            ps = self.bus.get_peer_session(m["thread_id"], ag)
            if ps:
                peer_sessions[m["thread_id"]] = ps
        direct_msgs = [m for m in direct_msgs if not m.get("_skip_delivery")]
        bindings = {}
        with self.bus._connect() as conn:
            for row in conn.execute("SELECT native_session_id, thread_id FROM peer_sessions WHERE harness = ?", (ag,)):
                bindings[row["native_session_id"]] = row["thread_id"]
        cancel_reqs = self.bus.poll_cancel_requests(ag) if hasattr(self.bus, "poll_cancel_requests") else []
        self._send_json({
            "ok": True,
            "protocol_version": ADAPTER_PROTOCOL_VERSION,
            "model_change": mesh_native.cordis_command(ag) if self.headers.get("X-Mesh-Models") != "separate" else None,
            "agent_id": ag,
            "messages": direct_msgs,
            "cancel_requests": cancel_reqs,
            "peer_sessions": peer_sessions,
            "bindings": bindings,
        })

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
            m = self.bus.get_mission_by_thread(msg["thread_id"])
            if m:
                collect_phase_messages(self.bus, m)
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
        if agent_id == "dsh" and msg.get("allowed_write_paths"):
            mission = self.bus.get_mission_by_thread(payload["thread_id"])
            assignment = resolve_worktree_assignment(self.bus, mission, agent_id, msg)
            if assignment:
                raw_vcwd = str(payload.get("verified_cwd") or ".").strip()
                if any(ord(c) < 32 for c in raw_vcwd) or raw_vcwd.startswith("\\\\") or raw_vcwd.startswith("//"):
                    raise ValueError("DSH 工作目录路径无效")
                if (payload.get("worktree_id") != assignment["worktree_id"] or
                        Path(raw_vcwd).resolve() != Path(assignment["cwd"])):
                    raise ValueError("DSH 未确认隔离工作目录")
                if current and current["native_session_id"] == native_id and current["workdir"] != assignment["cwd"]:
                    raise ValueError("DSH 原会话仍绑定其他目录")
                self.bus.set_peer_session(payload["thread_id"], agent_id, native_id, assignment["cwd"])
                self._send_json({"ok": True})
                return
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
            if hasattr(self.bus, "expire_cancel_requests"):
                self.bus.expire_cancel_requests(tid, ag)
        if in_reply_to and not payload.get("failed") and (payload.get("actual_model") or ag == "dsh"):
            self.bus.record_model_trace(
                ag,
                thread_id=tid,
                message_id=in_reply_to, source="session_selection" if ag == "dsh" else "host_reply",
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
        try:
            self._handle_get()
        except ValueError as exc:
            self._send_json(structured_error(exc, status_code=400), status=400)
        except Exception as exc:
            self._send_json(structured_error(exc, status_code=500), status=500)

    def _handle_get(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if not self._authorize(path):
            return
        if path == "/api/health":
            import hashlib
            from bridge_config import ROOT as install_root
            root_hash = hashlib.sha256(str(install_root.resolve()).encode("utf-8")).hexdigest()
            self._send_json({
                "ok": True,
                "service": "ai-harness-mesh",
                "version": APP_VERSION,
                "protocol_version": ADAPTER_PROTOCOL_VERSION,
                "install_root_sha256": root_hash,
            })
            return

        if path in ("/", "/index.html"):
            BridgeGUIHandler.last_ui_heartbeat = time.time()
            qs = parse_qs(parsed.query)
            boot = (qs.get("bootstrap", [""])[0] or "").strip()
            if boot:
                redeemed = self._redeem_bootstrap_code(boot, state_dir=STATE_DIR)
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", "/")
                if redeemed:
                    cookie_id, _page_csrf = redeemed
                    self.send_header(
                        "Set-Cookie",
                        f"mesh_ui_session={cookie_id}; HttpOnly; SameSite=Strict; Path=/",
                    )
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            nonce = secrets.token_urlsafe(16)
            valid_sess = self._has_valid_ui_session()
            if valid_sess:
                auth_script = (
                    f'<script nonce="{nonce}">const meshFetch = window.fetch.bind(window); window.fetch = (url, options = {{}}) => {{'
                    "if (new URL(url, location.href).origin !== location.origin) return meshFetch(url, options);"
                    "const headers = new Headers(options.headers); headers.set('X-Mesh-Session', "
                    + json.dumps(valid_sess["csrf"]) + "); return meshFetch(url, {...options, headers}); };</script>"
                )
                page = HTML_PAGE.replace("<script>", f'<script nonce="{nonce}">').replace("</head>", auth_script + "</head>", 1)
            else:
                # Never expose session credentials to unauthenticated loopback HTTP clients!
                page = (
                    "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
                    "<title>AI Harness Mesh · 本地会话解锁</title>"
                    "<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}"
                    ".card{background:#1e293b;border:1px solid #334155;border-radius:12px;padding:24px;max-width:460px;width:90%}"
                    "input{width:100%;box-sizing:border-box;padding:10px;border-radius:8px;border:1px solid #475569;background:#0f172a;color:#f8fafc;margin:12px 0}"
                    "button{padding:10px 16px;border-radius:8px;border:0;background:#3b82f6;color:#fff;font-weight:600;cursor:pointer}</style></head>"
                    "<body><div class=\"card\"><h3>AI Harness Mesh 本地安全认证</h3>"
                    "<p>请通过 <code>AI-Harness-Mesh</code> 启动器打开控制台，或粘贴本机 <code>~/.ai-harness-bridge/ui-session.token</code> 中的一次性解锁码。</p>"
                    "<form id=\"unlockForm\"><input id=\"tok\" type=\"password\" placeholder=\"粘贴一次性解锁码 (ui-session.token)\" required>"
                    "<button type=\"submit\">解锁控制台</button></form></div>"
                    f"<script nonce=\"{nonce}\">document.getElementById('unlockForm').addEventListener('submit',function(e){{"
                    "e.preventDefault();var t=document.getElementById('tok').value.trim();"
                    "if(t)location.replace('/?bootstrap='+encodeURIComponent(t));});</script></body></html>"
                )
            body = page.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                f"default-src 'self'; script-src 'self' 'nonce-{nonce}'; script-src-elem 'self' 'nonce-{nonce}'; "
                "script-src-attr 'none'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
            )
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
            handshakes = self.bus.list_adapter_handshakes() if hasattr(self.bus, "list_adapter_handshakes") else {}
            checks = plugin_preflight(cfg) if qs.get("preflight") == ["1"] else {}
            all_pf = catalog_preflight(cfg, discovered=discovered, handshakes=handshakes) if qs.get("preflight") == ["1"] else {}
            sync_states = self._agent_sync_states(discovered, cfg)
            readiness_map = evaluate_all_readiness(
                self.bus,
                cfg=cfg,
                discovered=discovered,
                plugin_checks=checks or None,
                sync_states=sync_states,
            )
            cap_ids = sorted(
                {str(a["agent_id"]).lower() for a in active_agents}
                | {str(d["agent_id"]).lower() for d in discovered if d.get("agent_id")}
            )
            self._send_json(
                {
                    "bus": self.bus.bus_summary(),
                    "agents": active_agents,
                    "all_known_agents": self.bus.list_agents(include_disabled=True),
                    "discovered_agents": discovered,
                    "agy_model": agy_model_status(),
                    "model_hosts": mesh_native.live_hosts(),
                    "image_adapters": list(mesh_inputs.IMAGE_ADAPTERS),
                    "bot_chat": mesh_dsbot.view(),
                    "bot_port": mesh_dsbot.endpoint_hint(cfg),
                    "plugin_checks": checks,
                    "catalog_preflight": all_pf,
                    "readiness": readiness_map,
                    "capabilities": build_capability_matrix(cap_ids, handshakes),
                    "agent_auto_sync": sync_states,
                    "presence": self.bus.list_presence(),
                    "dsh_plugin": _get_dsh_plugin_status(),
                    "codex_mesh": {"enabled": self.codex_worker.enabled, "open_completed": cfg["codex_open_completed"]},
                    "cli_mesh": {"enabled": bool(self.cli_worker and self.cli_worker.enabled)},
                    "orchestrator_running": bool(
                        getattr(self, "orchestrator_worker", None)
                        and self.orchestrator_worker.is_healthy()
                    ),
                    "orchestrator_health": (
                        self.orchestrator_worker.health_snapshot()
                        if getattr(self, "orchestrator_worker", None)
                        else {"running": False, "thread_alive": False, "consecutive_errors": 0, "last_error": ""}
                    ),
                    "live_stream_count": len(self.bus.list_live_streams()),
                    "update_status": mesh_updates.get_update_status(overrides=cfg["overrides"]),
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
            qs = parse_qs(parsed.query)
            inc_logs = qs.get("include_logs", ["0"])[0] == "1"
            self._send_json(diagnostic_snapshot(self.bus, include_logs=inc_logs))
            return

        if path == "/api/diagnostics/bundle":
            qs = parse_qs(parsed.query)
            inc_logs = qs.get("include_logs", ["0"])[0] == "1"
            orch = (
                self.orchestrator_worker.health_snapshot()
                if getattr(self, "orchestrator_worker", None)
                else None
            )
            raw_zip, _meta = build_diagnostic_bundle_bytes(
                self.bus, orchestrator_health=orch, include_logs=inc_logs
            )
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="mesh-diagnostics-v{APP_VERSION}.zip"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(raw_zip)))
            try:
                self.end_headers()
                self.wfile.write(raw_zip)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                self.close_connection = True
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

        if path.startswith("/api/missions/") and path.endswith("/progress"):
            mid = path.split("/api/missions/", 1)[1].rsplit("/progress", 1)[0].strip("/")
            try:
                self._send_json(build_mission_progress_report(self.bus, mid))
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=404)
            return

        if path.startswith("/api/missions/") and path.endswith("/metrics"):
            mid = path.split("/api/missions/", 1)[1].rsplit("/metrics", 1)[0].strip("/")
            try:
                self._send_json(compute_mission_metrics(self.bus, mid))
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=404)
            return

        if path.startswith("/api/missions/") and path.endswith("/ledger"):
            mid = path.split("/api/missions/", 1)[1].rsplit("/ledger", 1)[0].strip("/")
            try:
                self._send_json({"ok": True, "mission_id": mid, "entries": list_ledger_entries(self.bus, mid)})
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=404)
            return

        if path.startswith("/api/missions/") and path.endswith("/claims"):
            mid = path.split("/api/missions/", 1)[1].rsplit("/claims", 1)[0].strip("/")
            qs = parse_qs(parsed.query)
            src = (qs.get("source_message_id", [""])[0] or "").strip() or None
            try:
                self._send_json({
                    "ok": True,
                    "mission_id": mid,
                    "claims": list_claims(self.bus, mid, source_message_id=src),
                    "summary": build_disagreement_summary(self.bus, mid),
                })
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=404)
            return

        if path.startswith("/api/missions/") and path.endswith("/worktrees"):
            mid = path.split("/api/missions/", 1)[1].rsplit("/worktrees", 1)[0].strip("/")
            qs = parse_qs(parsed.query)
            inc_diff = qs.get("diff", ["0"])[0] == "1"
            try:
                self._send_json(list_mission_worktrees(self.bus, mid, include_diff=inc_diff,
                                                       check_main=qs.get("check_main") == ["1"]))
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=404)
            return

        if path.startswith("/api/missions/") and path.endswith("/stages"):
            mid = unquote(path.split("/api/missions/", 1)[1].rsplit("/stages", 1)[0].strip("/"))
            try:
                self._send_json({"ok": True, "mission_id": mid, "stages": list_pipeline_stages(self.bus, mid)})
            except ValueError as exc:
                self._send_json(structured_error(exc, status_code=404), status=404)
            return

        if path.startswith("/api/missions/") and path.endswith("/subtasks"):
            mid = unquote(path.split("/api/missions/", 1)[1].rsplit("/subtasks", 1)[0].strip("/"))
            try:
                self._send_json(list_subtasks(self.bus, mid))
            except ValueError as exc:
                self._send_json(structured_error(exc, status_code=404), status=404)
            return

        if path == "/api/agents":
            self._send_json({"ok": True, "agents": self.bus.list_agents()})
            return

        if path == "/api/dsh/poll":
            self._handle_mesh_poll("dsh")
            return

        if re.fullmatch(r"/api/mesh/[a-z0-9_-]+/modelpoll", path):
            ag = path.split("/")[3]
            if ag not in set(self.bus.registered_agent_ids()):
                self._send_json({"ok": False, "error": "Agent is not registered"}, status=403)
                return
            self._send_json({"model_change": mesh_native.cordis_command(ag)})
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
            tid = unquote(path.split("/api/thread/", 1)[1].strip("/"))
            qs = parse_qs(parsed.query)
            try:
                after_seq = int(qs.get("after_seq", ["0"])[0])
            except ValueError:
                self._send_json(structured_error("after_seq must be an integer", status_code=400), status=400)
                return
            try:
                data = self.bus.get_thread(tid, after_seq=after_seq)
                data["receipts"] = self.bus.list_receipts(tid)
                data["mission"] = self.bus.get_mission_by_thread(tid)
                mesh_directives.annotate(self.bus, data)
                self._send_json(data)
            except Exception as exc:
                self._send_json(structured_error(exc, status_code=404), status=404)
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
            if path == "/api/ds-bot/chat":
                if not self.cli_worker or not self.cli_worker.enabled:
                    if payload.get("action") == "connect":
                        raise ValueError("请先启用本机自动监听")
                self._send_json(mesh_dsbot.manage(self.bus,payload))
                return
            if path == "/api/agents":
                req_aid = str(payload.get("agent_id") or "").strip().lower()
                if req_aid in set(self.bus.registered_agent_ids()):
                    raise ValueError(f"智能体 '{req_aid}' 已注册，请勿重复覆盖")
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

            if path == "/api/agents/enable":
                aid = str(payload.get("agent_id") or "").strip().lower()
                if not aid or not self.bus.get_agent(aid):
                    raise ValueError("未知智能体标识")
                if type(payload.get("enabled")) is not bool:
                    raise ValueError("enabled 必须是布尔值")
                self.bus.set_agent_enabled(aid, payload["enabled"], manual=True)
                self._send_json({"ok": True, "agent_id": aid, "enabled": payload["enabled"], "agents": self.bus.list_agents()})
                return

            if path == "/api/session/revoke":
                self._revoke_current_session()
                body = json.dumps({"ok": True, "revoked": True}, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Set-Cookie", "mesh_ui_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/api/reference/preview":
                self._send_json(mesh_directives.reference_preview(self.bus, payload))
                return
            if path == "/api/text-preview":
                self._send_json(mesh_inputs.preview_text(payload))
                return
            if path == "/api/zip-preview":
                self._send_json({"names": mesh_inputs.zip_index(mesh_inputs.decode(payload))})
                return
            if path == "/api/codex/shared-sessions":
                self._send_json(mesh_native.shared_codex())
                return
            if path == "/api/agy-catalog":
                self._send_json(agy_model_status_v2(state_dir=STATE_DIR, force_catalog=True))
                return
            if path == "/api/agy-model":
                state = save_agy_selection(payload)
                model = state["model"]
                self.bus.record_model_trace("antigravity", requested_model=model,
                                            next_pending_model=model, verification="dispatch_only")
                self._send_json(state)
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
                if not isinstance(agent, str) or (thread is not None and not isinstance(thread, str)):
                    raise ValueError("无效的客户端或会话")
                if change is not None and (not isinstance(change, dict) or not change):
                    raise ValueError("模型选择格式错误")
                if not thread:
                    remember_default(self.bus, agent, None)
                try:
                    res = mesh_native.sync(self.bus, agent, thread, change)
                except mesh_native.ModelUnavailable as exc:
                    if change is not None:
                        raise
                    self._send_json({"ok": True, "available": False, "reason": str(exc), "models": [],
                                     "current": None, "last_turn": self.bus.latest_model_turn(agent, thread or "")})
                    return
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
                view = enrich_native_model_result(
                    agent, thread, res, written=bool(change), stored_trace=stored_trace
                )
                view["last_turn"] = self.bus.latest_model_turn(agent, scope_tid)
                view["available"] = True
                if not thread:
                    remember_default(self.bus, agent, view)
                self._send_json(view)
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
                mount_paths = {str(Path(item["path"]).resolve()) for item in mounts
                               if item.get("mode") == "RO" and item.get("path")}
                req_ro = payload.get("ro_roots")
                if req_ro is not None:
                    if not isinstance(req_ro, list) or any(
                        not isinstance(item, str) or any(ord(c) < 32 for c in item) or item.strip().startswith(("\\\\", "//"))
                        for item in req_ro
                    ):
                        raise ValueError("只读目录列表包含非法路径")
                    if {str(Path(item).resolve()) for item in req_ro} != mount_paths:
                        raise ValueError("实写核验必须覆盖本任务全部只读挂载目录")
                ro_roots = sorted(mount_paths)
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
            if path == "/api/team/suggest":
                cfg = get_config()
                discovered = discover_all_agents(cfg)
                ready = evaluate_all_readiness(self.bus,cfg=cfg,discovered=discovered,
                    sync_states=self._agent_sync_states(discovered,cfg),
                    dispatch_mode="headless" if payload.get("dispatch")=="headless" else "interactive")
                if "antigravity" in (payload.get("participants") or []):
                    remember_default(self.bus, "antigravity", agy_model_status())
                self._send_json(suggest_team(payload,ready,defaults=recent_defaults(self.bus)))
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
                pol_in = payload.get("policy") if isinstance(payload.get("policy"), dict) else {}
                resolved_pol = resolve_preset_policy(
                    preset=str(pol_in.get("preset") or ""),
                    workflow_mode=pol_in.get("workflow_mode"),
                    include_review=pol_in.get("include_review") if "include_review" in pol_in else None,
                    anonymous_review=pol_in.get("anonymous_review") if "anonymous_review" in pol_in else None,
                    max_reply_chars=brief.get("max_reply_chars"),
                )
                if resolved_pol["max_reply_chars"] is not None:
                    brief["max_reply_chars"] = resolved_pol["max_reply_chars"]
                with mesh_inputs.staged_files(payload.get("files")) as files, self.bus.transaction():
                    brief["attachments"] = files
                    brief["goal"] = mesh_inputs.with_files(brief.get("goal", ""), files)
                    m = self.bus.create_mission(
                        title=payload.get("title", ""),
                        brief=brief,
                        participants=participants,
                    )
                    pol = self.bus.save_mission_policy(
                        m["mission_id"],
                        workflow_mode=resolved_pol["workflow_mode"],
                        preset=resolved_pol["preset"],
                        auto_advance=pol_in.get("auto_advance") if "auto_advance" in pol_in else None,
                        include_review=resolved_pol["include_review"],
                        anonymous_review=resolved_pol["anonymous_review"],
                        preferred_lead=pol_in.get("preferred_lead"),
                        dispatch_mode=pol_in.get("dispatch_mode"),
                    )
                self._send_json({"ok": True, "mission": m, "policy": pol})
                return

            if path.startswith("/api/missions/") and path.endswith("/policy"):
                mid = path.split("/api/missions/", 1)[1].rsplit("/policy", 1)[0].strip("/")
                m_cur = self.bus.get_mission(mid)
                if not m_cur:
                    raise ValueError(f"Mission '{mid}' not found.")
                existing_pol = self.bus.get_mission_policy(mid)
                preset_changed = "preset" in payload and bool(payload.get("preset"))
                wf_changed = "workflow_mode" in payload and payload.get("workflow_mode") is not None
                preset_val = payload.get("preset") if "preset" in payload else ("" if wf_changed else existing_pol.get("preset", ""))
                wf_val = payload.get("workflow_mode") if "workflow_mode" in payload else (
                    None if preset_changed else existing_pol.get("workflow_mode")
                )
                inc_val = payload.get("include_review") if "include_review" in payload else (
                    None if (preset_changed or wf_changed) else existing_pol.get("include_review")
                )
                anon_val = payload.get("anonymous_review") if "anonymous_review" in payload else (
                    None if preset_changed else existing_pol.get("anonymous_review")
                )
                resolved_pol = resolve_preset_policy(
                    preset=str(preset_val or ""),
                    workflow_mode=wf_val,
                    include_review=inc_val,
                    anonymous_review=anon_val,
                )
                if m_cur["status"] != "draft" and resolved_pol["workflow_mode"] != existing_pol.get("workflow_mode"):
                    raise ValueError("任务已启动，不可中途切换工作流模式")
                pol = self.bus.save_mission_policy(
                    mid,
                    workflow_mode=resolved_pol["workflow_mode"],
                    preset=resolved_pol["preset"],
                    auto_advance=payload.get("auto_advance") if "auto_advance" in payload else None,
                    include_review=resolved_pol["include_review"],
                    anonymous_review=resolved_pol["anonymous_review"],
                    preferred_lead=payload.get("preferred_lead"),
                    dispatch_mode=payload.get("dispatch_mode"),
                    paused_reason=payload.get("paused_reason") if "paused_reason" in payload else None,
                )
                self._send_json({"ok": True, "policy": pol})
                return

            if path.startswith("/api/missions/") and path.endswith("/ledger"):
                mid = path.split("/api/missions/", 1)[1].rsplit("/ledger", 1)[0].strip("/")
                entry = add_ledger_entry(
                    self.bus,
                    mid,
                    category=str(payload.get("category") or ""),
                    summary=str(payload.get("summary") or ""),
                    author="user",
                    source_message_id=payload.get("source_message_id") or None,
                    claim_pair=payload.get("claim_pair"),
                    verification_method=payload.get("verification_method",""),
                )
                self._send_json({"ok": True, "entry": entry})
                return

            if path.startswith("/api/missions/") and path.endswith("/claims"):
                mid = path.split("/api/missions/", 1)[1].rsplit("/claims", 1)[0].strip("/")
                claim = create_claim(
                    self.bus,
                    mid,
                    source_message_id=str(payload.get("source_message_id") or ""),
                    claim_text=str(payload.get("claim_text") or ""),
                    status=str(payload.get("status") or "pending"),
                    rationale=str(payload.get("rationale") or ""),
                    verification_method=str(payload.get("verification_method") or ""),
                    reviewed_by="user",
                )
                self._send_json({"ok": True, "claim": claim})
                return

            if re.fullmatch(r"/api/missions/[^/]+/claims/[^/]+", path):
                parts_p = path.strip("/").split("/")
                mid, cid = parts_p[2], parts_p[4]
                claim = update_claim_status(
                    self.bus,
                    mid,
                    cid,
                    status=str(payload.get("status") or ""),
                    rationale=payload.get("rationale"),
                    verification_method=payload.get("verification_method"),
                    reviewed_by="user",
                    expected_updated_at=payload.get("expected_updated_at"),
                )
                self._send_json({"ok": True, "claim": claim})
                return

            if path.startswith("/api/missions/") and path.endswith("/worktrees"):
                mid = path.split("/api/missions/", 1)[1].rsplit("/worktrees", 1)[0].strip("/")
                wt = provision_member_worktree(self.bus, mid, str(payload.get("agent_id") or ""), actor="user")
                self._send_json({"ok": True, "worktree": wt})
                return

            if path.startswith("/api/missions/") and path.endswith("/worktrees/test"):
                mid = path.split("/api/missions/", 1)[1].rsplit("/worktrees/test", 1)[0].strip("/")
                res = run_worktree_tests(
                    self.bus,
                    mid,
                    command=str(payload.get("command") or ""),
                    target=str(payload.get("target") or "main"),
                    actor="user",
                    timeout_sec=int(payload.get("timeout_sec") or 120),
                )
                self._send_json(res)
                return

            if re.fullmatch(r"/api/missions/[^/]+/worktrees/[^/]+/(adopt|rollback|discard|dispatch)", path):
                parts_p = path.strip("/").split("/")
                mid, ag_id, wt_act = parts_p[2], parts_p[4], parts_p[5]
                if wt_act == "dispatch":
                    self._send_json(dispatch_member_worktree(
                        self.bus, mid, ag_id, actor="user", worktree_id=str(payload.get("worktree_id") or ""),
                        previous_message_id=str(payload.get("previous_message_id") or "")))
                elif wt_act == "adopt":
                    self._send_json(adopt_worktree(self.bus, mid, ag_id, actor="user",
                                                  preview_id=str(payload.get("preview_id") or "")))
                elif wt_act == "rollback":
                    self._send_json(rollback_worktree(self.bus, mid, ag_id, actor="user"))
                else:
                    self._send_json(
                        discard_worktree(
                            self.bus, mid, ag_id, final_status=str(payload.get("status") or "rejected"), actor="user"
                        )
                    )
                return

            if path.startswith("/api/missions/") and path.endswith("/cleanup-attachments"):
                mid = path.split("/api/missions/", 1)[1].rsplit("/cleanup-attachments", 1)[0].strip("/")
                self._send_json(mesh_inputs.cleanup_mission_attachments(self.bus, mid, payload.get("keep_days",0)))
                return

            if path.startswith("/api/missions/") and path.endswith("/request-acceptance"):
                mid = path.split("/api/missions/", 1)[1].rsplit("/request-acceptance", 1)[0].strip("/")
                m = self.bus.get_mission(mid)
                if not m or m["status"] in ("cancelled", "resolved"):
                    raise ValueError("任务不存在或已经结束")
                summary = str(payload.get("summary") or "").strip()
                if not summary:
                    raise ValueError("提请验收摘要不能为空")
                msg = self.bus.send_message(
                    sender="user",
                    recipient="broadcast",
                    kind="status",
                    subject=f"[提请人工验收] {m['title']}",
                    body=summary,
                    thread_id=m["thread_id"],
                    authorization_source="User acceptance request",
                    allow_duplicate=True,
                )
                self._send_json({"ok": True, "acceptance_requested": True, "human_action_required": True, "message": msg})
                return

            if path.startswith("/api/missions/") and path.endswith("/stages"):
                mid = unquote(path.split("/api/missions/", 1)[1].rsplit("/stages", 1)[0].strip("/"))
                stages = create_pipeline_stages(self.bus, mid, payload.get("stages") or [], actor="user")
                self._send_json({"ok": True, "mission_id": mid, "stages": stages})
                return

            if path.startswith("/api/missions/") and path.endswith("/stages/advance"):
                mid = unquote(path.split("/api/missions/", 1)[1].rsplit("/stages/advance", 1)[0].strip("/"))
                res = reconcile_and_advance_pipeline(
                    self.bus, mid, actor="user", queue_if_sync_only=payload.get("queue_if_sync_only") is True
                )
                self._send_json(res, status=409 if res.get("queue_confirmation") else 200)
                return

            if path.startswith("/api/missions/") and path.endswith("/master-slave/advance"):
                mid = unquote(path.split("/api/missions/", 1)[1].rsplit("/master-slave/advance", 1)[0].strip("/"))
                res = reconcile_and_advance_master_slave(
                    self.bus, mid, actor="user", queue_if_sync_only=payload.get("queue_if_sync_only") is True
                )
                self._send_json(res, status=409 if res.get("queue_confirmation") else 200)
                return

            if path.startswith("/api/missions/") and path.endswith("/subtasks"):
                mid = unquote(path.split("/api/missions/", 1)[1].rsplit("/subtasks", 1)[0].strip("/"))
                res = create_subtask(
                    self.bus,
                    mid,
                    title=str(payload.get("title") or ""),
                    description=str(payload.get("description") or ""),
                    assignee=str(payload.get("assignee") or ""),
                    parent_subtask_id=payload.get("parent_subtask_id"),
                    created_by="user",
                    dispatch=bool(payload.get("dispatch", False)),
                    queue_if_sync_only=payload.get("queue_if_sync_only") is True,
                )
                self._send_json(res, status=409 if res.get("queue_confirmation") else 200)
                return

            if re.fullmatch(r"/api/missions/[^/]+/subtasks/[^/]+", path):
                parts_p = [unquote(x) for x in path.strip("/").split("/")]
                mid, sub_id = parts_p[2], parts_p[4]
                res = update_subtask(
                    self.bus,
                    mid,
                    sub_id,
                    status=payload.get("status"),
                    result_summary=payload.get("result_summary"),
                    actor="user",
                )
                self._send_json(res)
                return

            if re.fullmatch(r"/api/missions/[^/]+/disputes/[^/]+/arbitrate", path):
                parts_p = [unquote(x) for x in path.strip("/").split("/")]
                mid, entry_id = parts_p[2], parts_p[4]
                res = dispatch_dispute_arbitration(
                    self.bus,
                    mid,
                    entry_id,
                    arbitrator=str(payload.get("arbitrator") or ""),
                    actor="user",
                    queue_if_sync_only=payload.get("queue_if_sync_only") is True,
                )
                self._send_json(res, status=409 if res.get("queue_confirmation") else 200)
                return

            if path.startswith("/api/missions/") and path.endswith("/member-dispatch"):
                self._send_json(mesh_directives.member_dispatch(self.bus,path.split("/")[3],payload))
                return
            if path.startswith("/api/missions/") and path.endswith("/control"):
                mid = path.split("/api/missions/",1)[1].rsplit("/control",1)[0]
                result = mission_control(self.bus,mid,payload.get("action"),payload.get("job_id"),
                                         payload.get("replacement"),payload.get("receipt"),
                                         queue_if_sync_only=payload.get("queue_if_sync_only") is True)
                if result.get("queue_confirmation"):
                    self._send_json(result, status=409)
                    return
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
                result = retry_job(self.bus, mid, payload.get("job_id"),
                                   confirm_ambiguous=payload.get("confirm_ambiguous") is True,
                                   queue_if_sync_only=payload.get("queue_if_sync_only") is True)
                self._send_json(result, status=409 if result.get("queue_confirmation") else 200)
                return

            if path.startswith("/api/missions/") and path.endswith("/propose"):
                mid = path.split("/api/missions/", 1)[1].rsplit("/propose", 1)[0]
                result = start_proposals(self.bus, mid, dispatch_mode=payload.get("dispatch_mode", "interactive"),
                                        queue_if_sync_only=payload.get("queue_if_sync_only") is True)
                self._send_json(result, status=409 if result.get("queue_confirmation") else 200)
                return

            if path.startswith("/api/missions/") and path.endswith("/review"):
                mid = path.split("/api/missions/", 1)[1].rsplit("/review", 1)[0]
                result = start_peer_reviews(self.bus, mid, dispatch_mode=payload.get("dispatch_mode", "interactive"),
                                        queue_if_sync_only=payload.get("queue_if_sync_only") is True)
                self._send_json(result, status=409 if result.get("queue_confirmation") else 200)
                return

            if path.startswith("/api/missions/") and path.endswith("/approve"):
                mid = path.split("/api/missions/", 1)[1].rsplit("/approve", 1)[0]
                result = approve_charter(
                    self.bus, mid, lead=payload.get("lead", ""),
                    members=payload.get("members") or [], notes=payload.get("notes", ""),
                    queue_if_sync_only=payload.get("queue_if_sync_only") is True,
                )
                self._send_json(result, status=409 if result.get("queue_confirmation") else 200)
                return

            if path == "/api/threads/archive-tests":
                cnt = self.bus.archive_non_mission_threads()
                self._send_json({"ok": True, "archived_count": cnt})
                return

            if path.startswith("/api/thread/") and path.endswith("/cancel-turn"):
                tid = path.split("/api/thread/", 1)[1].rsplit("/cancel-turn", 1)[0].strip("/")
                res, code = mesh_directives.cancel_active_turn(self.bus, tid, payload.get("agent_id"), self.codex_worker, self.cli_worker)
                self._send_json(res, status=code)
                return

            if path.startswith("/api/thread/") and path.endswith("/archive"):
                tid = path.split("/api/thread/", 1)[1].rsplit("/archive", 1)[0].strip("/")
                row = self.bus.set_thread_status(tid, payload.get("status", "archived"))
                self._send_json({"ok": True, "thread": row})
                return

            if path == "/api/send":
                tid = payload.get("thread_id")
                if tid and self.bus.is_bot_chat(tid):
                    if (mesh_dsbot.view() or {}).get("thread_id") != tid:
                        raise ValueError("请重新连接原 DS Bot 对话")
                    if payload.get("files"):
                        raise ValueError("DS Bot 专用对话目前支持文字，请移除附件")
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
                    if enabled and agent_id in ALL_CLI_STREAM_AGENTS and self.cli_worker and not self.cli_worker.enabled:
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
                if not connect:
                    for aid in target_list:
                        r_item = res.get(aid) or {}
                        if not r_item.get("error") and not r_item.get("connected"):
                            self.bus.set_agent_enabled(aid, False, manual=False)
                connected_targets = {
                    a
                    for a in target_list
                    if not (res.get(a) or {}).get("error") and (res.get(a) or {}).get("connected")
                }
                active_agents = self.bus.sync_catalog_roster(
                    refreshed_disc,
                    enable_connected=bool(connect and connected_targets),
                    enable_agents=connected_targets if connect else (),
                )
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
                clean = validate_config_overrides(payload)
                save_overrides(clean)
                self.codex_worker.request_reconnect()
                self._send_json({"ok": True, "config": get_config(), "integrations": get_integrations_status()})
                return

            if path == "/api/updates/check":
                res = mesh_updates.check_for_updates(force=bool(payload.get("force")))
                self._send_json(res)
                return

            if path == "/api/updates/preferences":
                res = mesh_updates.save_update_preferences(payload)
                self._send_json(res)
                return

            if path == "/api/updates/stage":
                res = mesh_updates.start_stage_update_async()
                self._send_json(res)
                return

            if path == "/api/updates/apply":
                srv = self.server

                def _trigger_shutdown() -> None:
                    BridgeGUIHandler.restart_requested.set()
                    threading.Timer(0.45, srv.shutdown).start()

                res = mesh_updates.apply_staged_update(
                    db_path=self.bus.db_path,
                    on_restart_requested=_trigger_shutdown,
                )
                self._send_json(res)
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
                    if action == "handshake":
                        if ag not in self.bus.registered_agent_ids():
                            raise ValueError("未注册的智能体")
                        neg = negotiate_protocol_version(payload.get("protocol_version") or self.headers.get("X-Mesh-Protocol"))
                        if not neg.get("compatible"):
                            self._send_json(
                                {
                                    "ok": False,
                                    "code": "incompatible_protocol",
                                    "error": neg.get("warning") or "Unsupported adapter protocol version",
                                    "server_version": APP_VERSION,
                                    **neg,
                                },
                                status=400,
                            )
                            return
                        caps = sanitize_capabilities(payload.get("capabilities"))
                        hs = self.bus.record_adapter_handshake(
                            ag,
                            protocol_version=neg["protocol_version"],
                            adapter_version=str(payload.get("adapter_version") or self.headers.get("X-Mesh-Adapter-Version") or ""),
                            runtime_plugin_version=str(payload.get("runtime_plugin_version") or payload.get("adapter_version") or ""),
                            transport=str(payload.get("transport") or ""),
                            capabilities=caps,
                        )
                        self._send_json({"ok": True, "server_version": APP_VERSION, **neg, "handshake": hs})
                        return
                    if action == "cancel-ack":
                        if ag not in self.bus.registered_agent_ids():
                            raise ValueError("未注册的智能体")
                        ack = self.bus.ack_cancel_request(
                            ag,
                            str(payload.get("cancel_id") or ""),
                            status=str(payload.get("status") or "failed"),
                            detail=str(payload.get("detail") or ""),
                        )
                        if not ack:
                            self._send_json({"ok": False, "error": "Unknown cancel_id"}, status=404)
                            return
                        self._send_json({"ok": True, "cancel": ack})
                        return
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
            self._send_json(structured_error(exc, status_code=400), status=400)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", choices=("127.0.0.1", "localhost"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", default=None)
    args = parser.parse_args()

    bus = BridgeBus(db_path=args.db)
    with local_process_lock(bus.db_path.with_suffix(".instance.lock")) as acquired:
        if not acquired:
            print("已有 Mesh 实例使用该协作数据库，无法重复启动。", file=sys.stderr)
            return 2
        try:
            server = MeshHTTPServer((args.host, args.port), BridgeGUIHandler)
        except OSError as exc:
            print(f"Mesh 无法监听端口 {args.port}：{exc}", file=sys.stderr)
            return 2
        recover_background_jobs(bus)
        BridgeGUIHandler.bus = bus
        BridgeGUIHandler.codex_worker = CodexAppServerBridge(db_path=str(bus.db_path))
        BridgeGUIHandler.cli_worker = UniversalCliStreamBridge(db_path=str(bus.db_path))
        BridgeGUIHandler.orchestrator_worker = MissionOrchestratorWorker(db_path=str(bus.db_path))
        BridgeGUIHandler.orchestrator_worker.start()
        disk_code = BridgeGUIHandler.issue_bootstrap_code(ttl_sec=600.0, from_disk=True)
        write_ui_session_token(disk_code, state_dir=STATE_DIR)
        if hasattr(sys.stdout, "isatty") and sys.stdout.isatty():
            tty_code = BridgeGUIHandler.issue_bootstrap_code(ttl_sec=300.0)
            print(f"AI Harness Mesh Command Center listening on http://{args.host}:{args.port}/?bootstrap={tty_code}", flush=True)
        else:
            print(f"AI Harness Mesh Command Center listening on http://{args.host}:{args.port} (one-time unlock code written to ~/.ai-harness-bridge/ui-session.token)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            BridgeGUIHandler.reset_sessions()
            clear_ui_session_token(state_dir=STATE_DIR)
            BridgeGUIHandler.orchestrator_worker.shutdown()
            BridgeGUIHandler.codex_worker.shutdown()
            BridgeGUIHandler.cli_worker.shutdown()
            server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
