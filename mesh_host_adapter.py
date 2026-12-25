"""Local host integration (Protocol v2.0). Run tick from one worker per registered agent."""
import json
import os
from pathlib import Path
import re
import uuid
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler


class _LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ModelAdapter:
    """snapshot returns models,current,sessions. apply(sid,previous,target) must compare before writing."""
    def __init__(self, agent, port, token, snapshot, apply, *, outbox_path=None, adapter_version="2.0.0"):
        if not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", agent):
            raise ValueError("invalid agent")
        port_int = int(port)
        if not 1 <= port_int <= 65535:
            raise ValueError("invalid port")
        self.agent = agent
        self.adapter_version = str(adapter_version or "2.0.0")
        self.base = f"http://127.0.0.1:{port_int}/api/mesh/{agent}/"
        self.headers = {
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "X-Mesh-Models": "separate",
            "X-Mesh-Protocol": "2.0",
            "X-Mesh-Adapter-Version": self.adapter_version,
        }
        self.snapshot = snapshot
        self.apply = apply
        self.client = build_opener(ProxyHandler({}), _LocalOnly())
        self._outbox_path = Path(outbox_path) if outbox_path else None
        self._reply = self._load_outbox()

    @staticmethod
    def _is_link(p: Path) -> bool:
        from bridge_config import is_symlink_or_junction
        return is_symlink_or_junction(p)

    def _load_outbox(self):
        if not self._outbox_path:
            return None
        if self._is_link(self._outbox_path) or self._is_link(self._outbox_path.parent):
            raise ValueError("outbox path must not be a symlink or junction")
        if not self._outbox_path.is_file():
            return None
        try:
            data = json.loads(self._outbox_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _save_outbox(self, payload):
        self._reply = payload
        if not self._outbox_path:
            return
        if self._is_link(self._outbox_path) or self._is_link(self._outbox_path.parent):
            raise ValueError("outbox path must not be a symlink or junction")
        if payload is None:
            try:
                self._outbox_path.unlink(missing_ok=True)
            except OSError:
                pass
            return
        self._outbox_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._outbox_path.with_name(f".{self._outbox_path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, ensure_ascii=False))
            os.replace(tmp, self._outbox_path)
        finally:
            tmp.unlink(missing_ok=True)

    def request(self, path, data=None):
        body = None if data is None else json.dumps(data).encode()
        req = Request(self.base + path, body, self.headers)
        with self.client.open(req, timeout=4) as response:
            raw = response.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise ValueError("Mesh HTTP response exceeded size limit")
            return json.loads(raw.decode("utf-8"))

    def handshake(self, *, capabilities=None, transport="host_adapter"):
        """Declare Protocol v2.0 capabilities and runtime version to the Mesh server."""
        return self.request("handshake", {
            "protocol_version": "2.0",
            "adapter_version": self.adapter_version,
            "runtime_plugin_version": self.adapter_version,
            "transport": transport,
            "capabilities": capabilities or {
                "auto_pickup": True,
                "session_resume": True,
                "streaming": True,
                "mid_turn_cancel": True,
                "model_read": True,
                "model_write": True,
                "guidance_sync": True,
            },
        })

    def tick(self):
        state=self.snapshot()
        self.request("models",state)
        command=self.request("modelpoll").get("model_change")
        if not command:
            return False
        sid=command["sid"]
        old=state["sessions"].get(sid) if sid else state.get("current")
        try:
            if old==command["previous"]:
                self.apply(sid,old,command["target"])
        finally:
            self.request("models",{**self.snapshot(),"ack":command["id"]})
        return True


    @classmethod
    def from_acp(cls, agent, port, token, session):
        """One explicitly selected ACP session per agent. Forward config notifications to session."""
        def snapshot():
            result=session.sync()
            return {**result,"dynamic":True,"sessions":{session.sid:result["current"]}}

        def apply(sid,previous,target):
            if sid and sid!=session.sid:
                return
            field="model" if previous["model"]!=target["model"] else "effort"
            session.sync({"previous":previous,"field":field,"value":target[field]})
        return cls(agent,port,token,snapshot,apply)

    def deliver(self, open_session, respond, *, on_cancel=None):
        """Opt-in conversation transport. respond(sid,message,emit) returns final text.

        Note: `on_cancel` is invoked when `poll` returns pending cancel requests between turns;
        hosts that require true mid-turn abort while `respond()` is blocking should run a
        separate cancel-polling thread calling `poll` / `cancel-ack`.
        """
        if getattr(self, "_reply", None):
            self.request("reply", self._reply)
            self._save_outbox(None)
            return True
        inbox = self.request("poll")
        for creq in inbox.get("cancel_requests") or []:
            cid = creq.get("cancel_id")
            if not cid:
                continue
            if callable(on_cancel):
                try:
                    ok = bool(on_cancel(creq.get("thread_id")))
                    self.request("cancel-ack", {
                        "cancel_id": cid,
                        "status": "confirmed" if ok else "failed",
                        "detail": "Host aborted active turn" if ok else "No active turn in host",
                    })
                except Exception as exc:
                    self.request("cancel-ack", {"cancel_id": cid, "status": "failed", "detail": str(exc)[:200]})
            else:
                self.request("cancel-ack", {"cancel_id": cid, "status": "unsupported", "detail": "No cancel callback"})
        for msg in inbox["messages"]:
            tid = msg["thread_id"]
            base = {"thread_id": tid, "message_id": msg["message_id"]}
            claim = self.request("claim", base)["claim_id"]
            if not claim:
                continue
            base["claim_id"] = claim
            try:
                binding = inbox["peer_sessions"].get(tid)
                sid = binding["native_session_id"] if binding else open_session(msg)
                self.request("bind", {**base, "native_session_id": sid})
            except Exception:
                self.request("fail", {**base, "error": "Host session unavailable"})
                raise
            try:
                self.request("ack", base)
            except Exception:
                try:
                    self.request("fail", {**base, "error": "Delivery acknowledgement failed"})
                except Exception:
                    pass
                raise
            ref = {"thread_id": tid, "session_id": sid, "in_reply_to": msg["message_id"]}
            def emit(text):
                self.request("stream", {**ref, "body": text, "mode": "replace"})
            try:
                body = respond(sid, msg, emit)
                if not isinstance(body, str) or not body.strip():
                    raise ValueError("Empty host reply")
                self._save_outbox({**ref, "body": body})
            except Exception:
                self._save_outbox({**ref, "body": "Host generation failed", "failed": True})
                raise
            finally:
                if self._reply is not None:
                    self.request("reply", self._reply)
                    self._save_outbox(None)
            return True
        return False

    def guidance(self, thread, sid, text):
        return self.request("guidance",{"thread_id":thread,"session_id":sid,"user_instruction":text})
