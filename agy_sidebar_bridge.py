"""Universal Antigravity Background Sidecar & Sidebar Streaming Bridge (`agy_sidebar_bridge.py`).

Works out-of-the-box across Antigravity 2.0 App, Antigravity IDE, and manual daemon mode:
1. Auto-launched by Antigravity's native Plugin Sidecar Supervisor (`sidecars/mesh-listener/sidecar.json`)
   whenever Antigravity is open, binding `127.0.0.1:$ANTIGRAVITY_SIDECAR_WEB_PORT` for health checks.
2. Creates conversations on Round 1 via `ConversationService/CreateConversation` (respecting the user's
   explicit Mesh model ID when configured), and pushes Round 2+ follow-ups directly into the SAME conversation
   via official `agentapi send-message --as-user` for 100% single-session KV-cache continuity.
3. Automatically extracts completed assistant replies AND in-window human guidance from Antigravity's
   local `transcript_full.jsonl` / `transcript.jsonl` once `runState` reaches `RUN_STATE_IDLE` — so replies
   always return to the Command Center even if lazy MCP tools (`bridge_reply`) are not invoked.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True

from bridge_bus import BridgeBus
from bridge_config import agy_dispatch_enabled, agy_model_id, load_overrides, STATE_DIR, agent_auto_sync_enabled, local_process_lock
from bridge_missions import collect_phase_messages

BRIDGE_PROMPT_PREFIX = "[来自全网状总控制台 /"


def _start_sidecar_health_server_if_needed() -> Optional[ThreadingHTTPServer]:
    port_raw = os.environ.get("ANTIGRAVITY_SIDECAR_WEB_PORT", "").strip()
    if not port_raw or not port_raw.isdigit() or int(port_raw) <= 0:
        return None
    port = int(port_raw)

    class _SidecarHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            body = json.dumps({"ok": True, "sidecar": "ai-harness-bridge", "agent": "antigravity"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", port), _SidecarHandler)
    t = threading.Thread(target=srv.serve_forever, name="agy-sidecar-http", daemon=True)
    t.start()
    return srv


def _call_conversation_service(method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not ls_addr or not csrf:
        raise RuntimeError(
            "ANTIGRAVITY_LS_ADDRESS / ANTIGRAVITY_CSRF_TOKEN not present in process environment. "
            "Restart Antigravity so the plugin sidecar starts automatically, or launch from an Antigravity session."
        )
    url = f"http://{ls_addr}/product.v1.ConversationService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _resolve_agentapi_invocation() -> Optional[List[str]]:
    exe_env = os.environ.get("ANTIGRAVITY_AGENTAPI_EXE", "").strip()
    if exe_env and Path(exe_env).is_file():
        return [exe_env, "agentapi"]

    home = Path.home()
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        candidates = [
            Path(local_app) / "Programs" / "antigravity" / "resources" / "bin" / "language_server.exe",
            Path(local_app) / "Programs" / "antigravity-ide" / "resources" / "bin" / "language_server.exe",
        ]
        for c in candidates:
            if c.is_file():
                return [str(c), "agentapi"]
        for bat in (
            home / ".gemini" / "antigravity" / "bin" / "agentapi.bat",
            home / ".gemini" / "antigravity-ide" / "bin" / "agentapi.bat",
        ):
            if bat.is_file():
                try:
                    txt = bat.read_text(encoding="utf-8", errors="ignore")
                    for part in txt.split('"'):
                        if part.lower().endswith("language_server.exe") and Path(part).is_file():
                            return [part, "agentapi"]
                except OSError:
                    pass
    else:
        mac_linux = [
            Path("/Applications/Antigravity.app/Contents/Resources/bin/language_server"),
            Path("/usr/local/bin/agentapi"),
            home / ".gemini" / "antigravity" / "bin" / "agentapi",
            home / ".gemini" / "antigravity-ide" / "bin" / "agentapi",
        ]
        for c in mac_linux:
            if c.is_file():
                return [str(c), "agentapi"] if c.name.startswith("language_server") else [str(c)]

    which_api = shutil.which("agentapi")
    if which_api and Path(which_api).is_file() and not which_api.lower().endswith(".bat"):
        return [which_api]
    return None


def _find_transcript_file(conv_id: str) -> Optional[Path]:
    home = Path.home()
    roots: List[Path] = []
    env_brain = os.environ.get("ANTIGRAVITY_BRAIN_DIR", "").strip()
    if env_brain:
        roots.append(Path(env_brain))
    agy_dir = os.environ.get("ANTIGRAVITY_DIR", "").strip()
    if agy_dir:
        roots.append(Path(agy_dir) / "brain")
    roots.extend(
        [
            home / ".gemini" / "antigravity" / "brain",
            home / ".gemini" / "antigravity-ide" / "brain",
            home / ".gemini" / "antigravity-cli" / "brain",
        ]
    )
    for r in roots:
        logs_dir = r / conv_id / ".system_generated" / "logs"
        for fname in ("transcript_full.jsonl", "transcript.jsonl"):
            f = logs_dir / fname
            if f.is_file():
                return f
    return None


def _read_transcript_steps(conv_id: str) -> List[Dict[str, Any]]:
    tfile = _find_transcript_file(conv_id)
    if tfile is None:
        return []
    steps: List[Dict[str, Any]] = []
    try:
        with open(tfile, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    item = json.loads(line)
                    if isinstance(item, dict) and isinstance(item.get("step_index", 0), int):
                        # Keep only fields used for attribution, progress or a fixed error label.
                        keys = ("step_index", "source", "type", "status", "model",
                                "content", "error", "message", "code")
                        step = {key: item[key] for key in keys if key in item}
                        step["tool_calls"] = bool(item.get("tool_calls"))
                        steps.append(step)
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return steps


def _max_step_index(conv_id: str) -> int:
    steps = _read_transcript_steps(conv_id)
    if not steps:
        return -1
    return max(int(s.get("step_index") or 0) for s in steps)


def _get_conversation_run_state(conv_id: str) -> Optional[str]:
    try:
        res = _call_conversation_service("GetConversation", {"conversationId": conv_id})
        conv = res if "id" in res else (res.get("conversation") or {})
        if (conv.get("annotations") or {}).get("archived"):
            return None
        return str((conv.get("state") or {}).get("runState") or "")
    except Exception:
        return None


class AgyTurnStateStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: Dict[str, Dict[str, Any]] = self._load()
        self.idle_snapshots = {}  # process-local only, keyed by transcript mtime and size

    def _load(self) -> Dict[str, Dict[str, Any]]:
        if not self.path.is_file():
            return {}
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass


def _build_prompt_text(bus: BridgeBus, msg: Dict[str, Any], is_followup_in_same_conv: bool) -> Tuple[str, str]:
    tid = msg["thread_id"]
    th_data = bus.get_thread(tid)
    th_info = th_data["thread"]
    raw_title = th_info.get("title") or msg.get("subject") or "协同会话"
    conv_title = raw_title if raw_title.startswith("[") else f"[总控制台] {raw_title}"

    history_block = ""
    if not is_followup_in_same_conv:
        prior_msgs = [m for m in (th_data.get("messages") or [])
                      if m["seq"] < msg.get("seq", 0)
                      and m["delivery_status"] != "withdrawn"
                      and (m["sender"] == "antigravity" or m["recipient"] == "broadcast"
                           or (m["recipient"] == "antigravity" and m["delivery_status"] in ("read", "replied")))][-6:]
        if prior_msgs:
            lines = [
                f"- #{m['seq']} {m['sender']}→{m['recipient']} ({m['kind']}): {(m.get('body') or '')[:300]}"
                for m in prior_msgs
            ]
            history_block = "--- 该线程近期历史上下文 ---\n" + "\n".join(lines) + "\n\n"

    prompt_text = (
        f"{BRIDGE_PROMPT_PREFIX} {msg['sender']} → antigravity | thread={tid} | msg={msg['message_id']} | kind={msg['kind']}]\n"
        + (f"主题：{msg['subject']}\n" if msg.get("subject") else "")
        + "（本消息由 Antigravity 侧边栏流式桥接器自动投递；请保持默认只读、严禁泄露凭据。直接在本窗口输出你的完整分析/回复即可，桥接器会在本轮结束时自动回传总控制台；若需提前显式回传也可调用 `bridge_reply`。）\n\n"
        + history_block
        + "--- 当前请求正文 ---\n"
        + (msg.get("body") or "")
    )
    return conv_title, prompt_text


def _dispatch_to_sidebar(
    bus: BridgeBus,
    store: AgyTurnStateStore,
    msg: Dict[str, Any],
    *,
    model: Optional[str] = None,
) -> str:
    tid = msg["thread_id"]
    ps = bus.get_peer_session(tid, "antigravity")
    existing_conv_id = (ps.get("native_session_id") or "").strip() if ps else ""

    # 1. Try continuing the existing conversation via official `agentapi send-message --as-user`
    if existing_conv_id and _get_conversation_run_state(existing_conv_id) is not None:
        agentapi_inv = _resolve_agentapi_invocation()
        if agentapi_inv:
            conv_title, prompt_text = _build_prompt_text(bus, msg, is_followup_in_same_conv=True)
            baseline = _max_step_index(existing_conv_id)
            cmd = [*agentapi_inv, "send-message", "--as-user"]
            if model:
                cmd.append(f"--model={model}")
            cmd.extend([existing_conv_id, prompt_text])
            no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            r = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=os.environ.copy(),
                creationflags=no_win,
                timeout=20,
            )
            if r.returncode == 0:
                bus.set_peer_session(tid, "antigravity", existing_conv_id, "")
                entry = store.data.setdefault(
                    existing_conv_id,
                    {"thread_id": tid, "synced_user_steps": [], "synced_reply_steps": []},
                )
                entry["thread_id"] = tid
                entry["requested_model"] = model
                entry["pending_msg_id"] = msg["message_id"]
                entry.pop("idle_since", None)
                entry["baseline_step"] = baseline
                entry["dispatched_at"] = time.time()
                store.save()
                return existing_conv_id

            raise RuntimeError("Antigravity 会话续写失败，保留原会话；请检查宿主状态。")

    if existing_conv_id:
        raise RuntimeError("原会话不可用，未自动创建其他会话。请核对反重力状态。")

    # 2. Create a new conversation via `ConversationService/CreateConversation`
    conv_title, prompt_text = _build_prompt_text(bus, msg, is_followup_in_same_conv=False)
    base_body: Dict[str, Any] = {
        "title": conv_title[:80],
        "tags": ["harness-bridge", tid],
        "prompt": [{"text": prompt_text}],
    }
    proj_id = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
    if proj_id:
        base_body["projectId"] = proj_id

    if model:
        base_body["model"] = model
    res = _call_conversation_service("CreateConversation", base_body)

    conv = res.get("conversation") or {}
    conv_id = conv.get("id") or ""
    if not conv_id:
        raise RuntimeError("Antigravity 未返回会话 ID，请检查客户端。")
    if conv_id:
        bus.set_peer_session(tid, "antigravity", conv_id, "")
        store.data[conv_id] = {
            "thread_id": tid,
            "pending_msg_id": msg["message_id"],
            "requested_model": model,
            "baseline_step": -1,
            "dispatched_at": time.time(),
            "synced_user_steps": [],
            "synced_reply_steps": [],
        }
        store.save()
    return conv_id


IDLE_REPLY_GRACE = 60


def _final_response(step):
    return (step.get("type") == "PLANNER_RESPONSE"
            and step.get("status") in (None, "", "DONE", "COMPLETED", "SUCCESS", "FINISHED")
            and bool(str(step.get("content") or "").strip()) and not step.get("tool_calls"))


def _host_error(step):
    return step.get("type") in ("ERROR", "ERROR_MESSAGE", "MODEL_ERROR", "PLANNER_ERROR") or (
        step.get("type") == "PLANNER_RESPONSE" and step.get("status") in ("ERROR", "FAILED", "CANCELLED")
    )


def _turn_error(steps, run_state):
    """Only classify explicit host error records. Never relay raw provider text."""
    for step in reversed(steps):
        kind = step.get("type")
        if kind == "USER_INPUT":
            break
        if _host_error(step):
            detail = str([step.get(k) for k in ("error", "message", "content", "code")]).lower()
            if any(x in detail for x in ("quota", "额度", "配额")):
                return "Antigravity 报告额度限制，请检查当前模型的可用额度，再重试该成员。"
            if any(x in detail for x in ("429", "rate_limit", "rate limit", "resource_exhausted")):
                return "Antigravity 报告请求受限，请稍后再试。"
            if "unexpected eof" in detail or "timeout" in detail:
                return "Antigravity 连接中断或超时，请核对原会话，再决定是否重试。"
            return "Antigravity 返回错误或取消状态，请在原会话核对后重试。"
        if _final_response(step):
            break
    if run_state in ("RUN_STATE_ERROR", "RUN_STATE_FAILED", "RUN_STATE_CANCELLED"):
        return "Antigravity 返回失败或取消状态，请核对原会话。"
    return ""


def _finish_error(bus, entry, steps, reason):
    mid, tid = entry["pending_msg_id"], entry["thread_id"]
    with bus.transaction():
        if not bus.find_reply(mid) and not bus.find_delivery_failure(mid, "antigravity"):
            parent = bus.get_message(mid)
            sender = parent["sender"] if parent else "user"
            bus.send_message(
                sender="antigravity", recipient=sender if sender != "antigravity" else "user",
                kind="status", in_reply_to=mid, thread_id=tid, subject="[antigravity 会话失败]",
                body=reason, authorization_source="Antigravity sidebar status", allow_duplicate=True,
            )
        bus.clear_live_stream(tid, "antigravity")
        mission = bus.get_mission_by_thread(tid)
        if mission:
            collect_phase_messages(bus, mission)
    entry["pending_msg_id"] = None
    entry.pop("idle_since", None)
    if steps:
        entry["baseline_step"] = max(int(s.get("step_index") or 0) for s in steps)


def _sync_conversations_once(bus: BridgeBus, store: AgyTurnStateStore, *, pending_only: bool = False) -> None:
    if not store.data:
        return
    dirty = False
    # Prioritize active deliveries. Idle, unchanged transcripts only need occasional checks.
    entries = sorted(((key, value) for key, value in list(store.data.items()) if isinstance(value, dict)),
                     key=lambda pair: not pair[1].get("pending_msg_id"))
    for conv_id, entry in entries:
        tid = entry.get("thread_id")
        pending_msg_id: Optional[str] = entry.get("pending_msg_id")
        if not tid or (pending_only and not pending_msg_id):
            continue
        snapshots = getattr(store, "idle_snapshots", {})
        stamp = None
        if not pending_msg_id:
            try:
                transcript = _find_transcript_file(conv_id)
                if transcript:
                    meta = transcript.stat()
                    stamp = (str(transcript), meta.st_mtime_ns, meta.st_size)
            except OSError:
                pass
            previous = snapshots.get(conv_id)
            if stamp and previous and previous[0] == stamp and previous[1] > time.monotonic():
                continue
        snapshots.pop(conv_id, None)
        run_state = _get_conversation_run_state(conv_id)
        if run_state != "RUN_STATE_IDLE" and entry.pop("idle_since", None) is not None:
            dirty = True
        if run_state is None:
            if pending_msg_id and time.time()-entry.get("dispatched_at", time.time()) >= 30:
                bus.upsert_live_stream(tid, "antigravity", body="", mode="replace", phase="thinking",
                                       status_note="暂时无法确认反重力会话状态，保留原请求并等待恢复。",
                                       in_reply_to=pending_msg_id)
            continue

        steps = _read_transcript_steps(conv_id)
        baseline = int(entry.get("baseline_step", -1))
        if pending_msg_id:
            fresh = [s for s in steps if int(s.get("step_index") or 0) > baseline]
            if bus.find_reply(pending_msg_id) or bus.find_delivery_failure(pending_msg_id, "antigravity"):
                entry["pending_msg_id"] = None
                bus.clear_live_stream(tid, "antigravity")
                dirty = True
                continue
            if run_state in ("RUN_STATE_IDLE", "RUN_STATE_ERROR", "RUN_STATE_FAILED", "RUN_STATE_CANCELLED"):
                reason = _turn_error(fresh, run_state)
                if not reason and not any(_final_response(s) for s in fresh):
                    now = time.time()
                    if "idle_since" not in entry or entry["idle_since"] > now:
                        entry["idle_since"] = now
                        dirty = True
                    if now - entry["idle_since"] >= IDLE_REPLY_GRACE:
                        reason = "Antigravity 已空闲 60 秒，未收到本轮最终回复。请查看原窗口的错误或额度提示，确认后再重试。"
                if reason:
                    _finish_error(bus, entry, steps, reason)
                    dirty = True
                    continue
        if not steps:
            continue
        synced_users: List[int] = entry.setdefault("synced_user_steps", [])
        synced_replies: List[int] = entry.setdefault("synced_reply_steps", [])

        # 1. Sync manual in-window user guidance typed directly inside Antigravity UI
        pending_guidance = False
        last_user_guidance_step = -1
        for st in () if pending_only else steps:
            sidx = int(st.get("step_index") or 0)
            src = str(st.get("source") or "")
            stype = str(st.get("type") or "")
            if stype == "USER_INPUT" and "USER" in src:
                txt = str(st.get("content") or "").strip()
                if not txt:
                    continue
                if txt.removeprefix("<USER_REQUEST>").lstrip().startswith(BRIDGE_PROMPT_PREFIX):
                    if sidx not in synced_users:
                        synced_users.append(sidx)
                        dirty = True
                    continue
                if sidx not in synced_users:
                    synced_users.append(sidx)
                    dirty = True
                    g_msg = bus.send_message(
                        sender="user",
                        recipient="antigravity",
                        kind="guidance",
                        subject="[antigravity 端内人工指导]",
                        body=txt,
                        thread_id=tid,
                        authorization_source="In-window user guidance inside Antigravity",
                        allow_duplicate=True,
                    )
                    bus.ack_messages("antigravity", [g_msg["message_id"]])
                    pending_guidance = True
                    last_user_guidance_step = sidx
                else:
                    last_user_guidance_step = max(last_user_guidance_step, sidx)

        # 2. While conversation is actively running, mirror live streaming preview to Command Center
        if run_state != "RUN_STATE_IDLE":
            if pending_msg_id:
                # Failed attempts sometimes contain plausible but incomplete text.
                # Show the retry state until a later attempt emits fresh output.
                preview_txt = ""
                notice = "Antigravity 正在侧边栏思考与执行工具…"
                for step in reversed(fresh):
                    if _host_error(step):
                        notice = "反重力本轮发生过错误，宿主仍在运行。正在等待最终回复，请勿重复派单。"
                        break
                    if step.get("type") == "USER_INPUT":
                        break
                    if step.get("type") == "PLANNER_RESPONSE" and step.get("content"):
                        preview_txt = str(step["content"]).strip()
                        break
                bus.upsert_live_stream(
                    tid,
                    "antigravity",
                    body=preview_txt,
                    mode="replace",
                    phase="streaming" if preview_txt else "thinking",
                    status_note=(
                        f"Antigravity 正在侧边栏流式生成 ({len(preview_txt)} 字)…"
                        if preview_txt
                        else notice
                    ),
                    in_reply_to=pending_msg_id,
                )
            continue

        if pending_msg_id:
            if bus.find_reply(pending_msg_id) is not None:
                entry["pending_msg_id"] = None
                entry["baseline_step"] = max(int(s.get("step_index") or 0) for s in steps)
                dirty = True
            else:
                # Find completed PLANNER_RESPONSE steps after `baseline` with visible text
                candidates = [
                    st
                    for st in steps
                    if int(st.get("step_index") or 0) > baseline
                    and _final_response(st)
                ]
                if candidates:
                    chosen = candidates[-1]
                    c_step = int(chosen.get("step_index") or 0)
                    reply_body = str(chosen.get("content") or "").strip()
                    if reply_body:
                        parent = bus.get_message(pending_msg_id)
                        actual = chosen.get("model")
                        try:
                            actual = agy_model_id(actual)
                        except ValueError:
                            actual = ""
                        entry["last_model"] = actual
                        requested = entry.get("requested_model") or ""
                        bus.record_model_trace(
                            "antigravity",
                            thread_id=tid,
                            requested_model=requested,
                            actual_model=actual,
                            next_pending_model=load_overrides().get("agy_dispatch_model") or "",
                            verification="dispatch_only",
                        )
                        label = actual or "宿主未报告模型"
                        if requested and actual and actual != requested:
                            label += f" · 与请求 {requested} 不同"
                        rcpt = parent["sender"] if (parent and parent["sender"] != "antigravity") else "user"
                        bus.send_message(
                            sender="antigravity",
                            recipient=rcpt,
                            kind="reply",
                            in_reply_to=pending_msg_id,
                            subject=f"[antigravity 端内流式回复] {label}",
                            body=reply_body,
                            thread_id=tid,
                            authorization_source="Antigravity sidebar transcript auto-sync",
                            allow_duplicate=True,
                        )
                        m = bus.get_mission_by_thread(tid)
                        if m:
                            collect_phase_messages(bus, m)
                        synced_replies.append(c_step)
                        entry["pending_msg_id"] = None
                        entry["baseline_step"] = max(int(s.get("step_index") or 0) for s in steps)
                        dirty = True
        elif pending_guidance or last_user_guidance_step >= 0:
            # Mirror Antigravity's adjusted answer after human in-window guidance
            after_g = [
                st
                for st in steps
                if int(st.get("step_index") or 0) > last_user_guidance_step
                and _final_response(st)
                and int(st.get("step_index") or 0) not in synced_replies
            ]
            if after_g:
                chosen_g = after_g[-1]
                g_step = int(chosen_g.get("step_index") or 0)
                synced_replies.append(g_step)
                bus.send_message(
                    sender="antigravity",
                    recipient="user",
                    kind="status",
                    subject="[antigravity 已采纳端内指导]",
                    body=str(chosen_g.get("content") or "").strip(),
                    thread_id=tid,
                    authorization_source="Antigravity in-window guidance response sync",
                    allow_duplicate=True,
                )
                dirty = True

        if stamp and not pending_msg_id and run_state == "RUN_STATE_IDLE":
            snapshots[conv_id] = (stamp, time.monotonic() + 45)
    if dirty:
        store.save()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=None)
    parser.add_argument("--model", default=None, help="Optional Antigravity model ID or tier.")
    parser.add_argument("--poll-interval", type=float, default=1.5)
    parser.add_argument("--test-list", action="store_true", help="Verify ConversationService connectivity and exit.")
    args = parser.parse_args()

    _start_sidecar_health_server_if_needed()

    if args.test_list:
        res = _call_conversation_service("ListConversations", {"pageSize": 3})
        print(json.dumps({"ok": True, "count": len(res.get("conversations") or [])}, ensure_ascii=False))
        return 0

    _call_conversation_service("ListConversations", {"pageSize": 1})

    bus = BridgeBus(db_path=args.db)
    with local_process_lock(STATE_DIR / "agy-listener.lock") as owns_listener:
        if not owns_listener:
            print("An Antigravity sidecar already owns this Mesh installation.", flush=True)
            return 0
        return _poll_sidecar(bus, args)


def _poll_sidecar(bus: BridgeBus, args: argparse.Namespace) -> int:
    store = AgyTurnStateStore(STATE_DIR / "agy-turn-state.json")
    print("Antigravity Universal Sidecar & Sidebar Streaming Bridge listening...", flush=True)

    while True:
        try:
            enabled = agent_auto_sync_enabled("antigravity")
            bus.touch_presence(
                "antigravity", status="listening" if enabled else "idle",
                note="agy-sidecar-streaming" if enabled else "auto-sync-paused",
            )
            _sync_conversations_once(bus, store, pending_only=not enabled)

            # Native Antigravity can accept a user message, but exposes no per-turn sandbox selector here.
            direct = []
            if enabled and agy_dispatch_enabled():
                direct = bus.fetch_inbox("antigravity", unread_only=True, mark_read=False, limit=10, direct_only=True)
            for msg in direct:
                if not agent_auto_sync_enabled("antigravity"):
                    break
                # If this thread's conversation is currently mid-turn, wait until it reaches IDLE before injecting next round
                ps = bus.get_peer_session(msg["thread_id"], "antigravity")
                if ps and ps.get("native_session_id"):
                    if store.data.get(ps["native_session_id"], {}).get("pending_msg_id"):
                        continue
                    cur_rs = _get_conversation_run_state(ps["native_session_id"])
                    if cur_rs == "RUN_STATE_RUNNING":
                        continue

                mid = msg["message_id"]
                claim_id = bus.claim_delivery("antigravity", mid)
                if not claim_id:
                    continue
                bus.touch_presence(
                    "antigravity",
                    status="online",
                    active_thread_id=msg["thread_id"],
                    note="agy-sidecar-dispatching",
                )
                try:
                    bus.upsert_live_stream(
                        msg["thread_id"],
                        "antigravity",
                        body="",
                        mode="status",
                        phase="thinking",
                        status_note="Antigravity 已接单，正在唤醒侧边栏会话…",
                        in_reply_to=msg["message_id"],
                    )
                    target = agy_model_id(args.model or load_overrides().get("agy_dispatch_model"))
                    conv_id = _dispatch_to_sidebar(bus, store, msg, model=target or None)
                    bus.confirm_delivery("antigravity", mid, claim_id)
                    print(f"[dispatched] {msg['message_id']} -> conversation {conv_id}", flush=True)
                except Exception as exc:
                    bus.clear_live_stream(msg["thread_id"], "antigravity")
                    bus.send_message(
                        sender="antigravity",
                        recipient=msg["sender"] if msg["sender"] != "antigravity" else "user",
                        kind="status",
                        in_reply_to=msg["message_id"],
                        subject="[antigravity 侧边栏派发异常]",
                        body=f"侧边栏会话投递失败：{exc}",
                        thread_id=msg["thread_id"],
                        authorization_source="Antigravity sidebar bridge error handler",
                        allow_duplicate=True,
                    )
                    bus.confirm_delivery("antigravity", mid, claim_id)
                finally:
                    bus.release_delivery(mid, claim_id)
        except Exception:
            pass
        time.sleep(max(0.8, args.poll_interval))


if __name__ == "__main__":
    sys.exit(main())
