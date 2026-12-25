"""Explicitly linked DS Bot chat. Uses only the local, user-enabled External API.

Each link is one native bot + one chat. Never infer a target from an inbox, start a
background task or change tool permissions. Credentials exist only in this process.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

from mesh_directives import ORIGIN

_ERROR = "DS Bot 本机接口不可用，请核对端口和授权"
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,180}")


def _is_safe_local_dir(raw: str) -> bool:
    if not raw or any(ord(c) < 32 for c in raw) or raw.startswith("\\\\") or raw.startswith("//"):
        return False
    p = Path(raw).expanduser()
    return p.is_absolute() and ".." not in p.parts


def _is_link(p: Path) -> bool:
    from bridge_config import is_symlink_or_junction
    return is_symlink_or_junction(p)


def endpoint_hint(cfg):
    """Only read the public port hint. Never scan data, settings, chat or credential files."""
    home = Path.home()
    env_cfg = (os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME") or "").strip()
    cfg_base = Path(env_cfg) if _is_safe_local_dir(env_cfg) else (home / ".config")
    locations = cfg_base / "DS Bot" / "locations.json"
    if sys.platform == "darwin":
        locations = home / "Library/Application Support/DS Bot/locations.json"
    roots = [home / ".ds-bot" / "bot", Path(cfg["dsh_home"]) / "bot"]
    ds_bot_env = os.environ.get("DS_BOT_HOME", "").strip()
    if _is_safe_local_dir(ds_bot_env):
        explicit = Path(ds_bot_env)
        roots = [explicit, explicit / "bot", *roots]
    try:
        if (locations.is_file() and not _is_link(locations) and not _is_link(locations.parent)
                and locations.stat().st_size <= 8192):
            folder = Path(json.loads(locations.read_text("utf-8-sig"))["dataDir"])
            if folder.is_absolute() and not str(folder).startswith("\\\\") and not str(folder).startswith("//"):
                roots.append(folder / "bot")
    except (OSError, KeyError, ValueError, TypeError):
        pass
    for root in roots:
        try:
            path = root / "api-endpoint.json"
            if not path.is_file() or _is_link(path) or _is_link(root) or path.stat().st_size > 8192:
                continue
            url = urlsplit(json.loads(path.read_text("utf-8-sig"))["baseUrl"])
            if (url.scheme == "http" and url.hostname == "127.0.0.1" and url.port and
                    url.netloc == f"127.0.0.1:{url.port}" and url.path in ("","/") and not url.query and not url.fragment):
                return url.port
        except (OSError, KeyError, ValueError, TypeError, AttributeError):
            continue
    return None


class Client:
    def __init__(self, port, token):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("请输入 DS Bot 本机接口端口")
        if not isinstance(token,str) or not re.fullmatch(r"dsb_live_[A-Za-z0-9_-]{20,160}",token):
            raise ValueError("请输入 DS Bot 本机接口令牌")
        self.port = port
        self._token = token

    def call(self, path, *, body=None, request_id=None):
        # Direct loopback only. No proxy, redirects, URL credentials or raw errors.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
        headers = {"Authorization":"Bearer "+self._token,"Content-Type":"application/json"}
        if request_id:
            headers["Idempotency-Key"] = request_id
        try:
            conn.request("GET" if body is None else "POST", "/v1/"+path, headers=headers,
                         body=None if body is None else json.dumps(body).encode())
            with conn.getresponse() as response:
                if response.status in (401,403):
                    raise ValueError("DS Bot 授权不足或已过期，请重新连接")
                if response.status == 429:
                    raise ValueError("DS Bot 请求受限，请稍后再试")
                if response.status not in (200,201,202):
                    raise ValueError(_ERROR)
                data = json.loads(response.read(2_000_001))
                if not isinstance(data,dict):
                    raise ValueError(_ERROR)
                return data
        except (http.client.HTTPException,OSError,json.JSONDecodeError,UnicodeError):
            raise ValueError(_ERROR) from None
        finally:
            conn.close()

    def bots(self):
        rows = self.call("bots").get("bots")
        if not isinstance(rows,list):
            raise ValueError(_ERROR)
        return [{"id":r["id"],"name":str(r.get("name") or r["id"])[:64],
                 "busy":bool(r.get("busy")), "session":r["sessionId"]}
                for r in rows if isinstance(r,dict) and not r.get("private")
                and _ID.fullmatch(str(r.get("id") or "")) and _ID.fullmatch(str(r.get("sessionId") or ""))]


class Chat:
    def __init__(self, bus, client, bot):
        self.client = client
        self.bot = bot
        self.bus_path = str(bus.db_path)
        self.busy = threading.Lock()
        with bus.transaction() as conn:
            prior = conn.execute("""SELECT t.thread_id, t.metadata_json FROM peer_sessions s JOIN threads t
                                ON s.thread_id=t.thread_id WHERE s.harness='ds-bot'
                                AND s.native_session_id=? AND t.status='open'""",(bot["session"],)).fetchall()
            tid = next((r["thread_id"] for r in prior
                        if json.loads(r["metadata_json"]).get("ds_bot_chat") == bot["id"]), None)
            self.tid = bus.ensure_thread(thread_id=tid,title="DS Bot · "+bot["name"],created_by="user",
                                         metadata={"ds_bot_chat":bot["id"]})["thread_id"]
            bus.set_peer_session(self.tid,"ds-bot",bot["session"])

    def view(self):
        return {"thread_id":self.tid, "name":self.bot["name"], "busy":self.busy.locked()}

    def run(self,bus,msg,claim):
        mid = msg["message_id"]
        try:
            if (msg["thread_id"] != self.tid or msg["sender"] != "user" or
                    msg["authorization_source"] != ORIGIN or msg["kind"] != "question"):
                raise ValueError("DS Bot 只接收专用对话中的用户消息")
            current = next((r for r in self.client.bots() if r["id"] == self.bot["id"]),None)
            if not current or current["session"] != self.bot["session"]:
                raise ValueError("DS Bot 会话已变更，请重新连接")
            if current["busy"]:
                bus.defer_delivery("ds-bot",mid,claim,retry_after=4)
                claim = None
                return
            if not bus.has_delivery_claim("ds-bot",mid,claim):
                return
            run = self.client.call("bots/"+quote(self.bot["id"],safe="")+"/messages",
                                   body={"text":msg["body"],"wait":0},request_id=mid)
            rid = run.get("runId")
            if not isinstance(rid,str) or not _ID.fullmatch(rid):
                raise ValueError(_ERROR)
            bus.confirm_delivery("ds-bot",mid,claim)
            deadline = time.monotonic()+240
            while run.get("status") in ("queued","pending","accepted","starting","running","waiting_human"):
                if time.monotonic() >= deadline:
                    raise ValueError("DS Bot 等待超时，请在原会话核对结果")
                note = "DS Bot 等待端内确认" if run["status"] == "waiting_human" else "DS Bot 已接单"
                bus.upsert_live_stream(self.tid,"ds-bot",mode="status",phase="waiting",
                                       status_note=note,in_reply_to=mid)
                time.sleep(0.65)
                run = self.client.call("runs/"+quote(rid,safe=""))
                if run.get("runId") != rid:
                    raise ValueError("DS Bot 回执与请求不匹配")
            if run.get("sessionId") != self.bot["session"]:
                raise ValueError("DS Bot 会话已变更，请重新连接")
            output = run.get("output") or {}
            text = output.get("text") if isinstance(output,dict) else None
            if run.get("status") != "completed" or not isinstance(text,str) or not text.strip() or output.get("truncated"):
                raise ValueError("DS Bot 未返回完整回复，请在原会话核对结果")
            with bus.transaction():
                if not bus.find_reply(mid):
                    bus.send_message(sender="ds-bot",recipient="user",kind="reply",in_reply_to=mid,
                                     body=text,thread_id=self.tid,subject="[DS Bot]",allow_duplicate=True)
        except Exception as exc:
            bus.fail_delivery("ds-bot", mid, claim, str(exc) if isinstance(exc,ValueError) else _ERROR)
        finally:
            try:
                bus.clear_live_stream(self.tid, "ds-bot")
                if claim:
                    bus.release_delivery(mid,claim)
            finally:
                self.busy.release()


_lock = threading.RLock()
_chat = None


def view():
    with _lock:
        return _chat.view() if _chat else None


def disconnect():
    global _chat
    with _lock:
        if _chat and _chat.busy.locked():
            raise ValueError("DS Bot 正在回复，请完成后断开")
        _chat = None


def manage(bus, payload):
    global _chat
    action = payload.get("action")
    if action == "disconnect":
        disconnect()
        return {"ok":True}
    client = Client(payload.get("port"),payload.get("token"))
    bots = client.bots()
    if action == "list":
        return {"ok":True,"bots":[{"id":r["id"],"name":r["name"]} for r in bots]}
    bot = next((r for r in bots if r["id"] == payload.get("bot")),None)
    if action != "connect" or not bot or payload.get("accept_host_permissions") is not True:
        raise ValueError("请确认所选 Bot 和宿主权限")
    with _lock:
        if _chat:
            raise ValueError("请先断开当前 DS Bot 对话")
        _chat = Chat(bus,client,bot)
        return {"ok":True,"chat":_chat.view()}


def poll(bus):
    with _lock:
        chat = _chat
        if not chat or chat.bus_path != str(bus.db_path) or not chat.busy.acquire(blocking=False):
            return
        try:
            inbox = bus.fetch_inbox("ds-bot",thread_id=chat.tid,limit=1,direct_only=True,bot_chat=True)
            if inbox:
                msg = inbox[0]
                claim = bus.claim_delivery("ds-bot",msg["message_id"])
                if claim:
                    threading.Thread(target=chat.run,args=(bus,msg,claim),daemon=True).start()
                    return
        except Exception:
            chat.busy.release()
            raise
        chat.busy.release()
