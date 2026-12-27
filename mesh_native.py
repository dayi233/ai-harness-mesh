"""Native model selectors. All writes require a fresh selection and a host readback."""
import json
import os
import subprocess
import re
import threading
import time
import uuid
from pathlib import Path

from bridge_config import build_minimal_child_env, local_process_lock
from mesh_inputs import codex_models

_locks = {a: threading.Lock() for a in ("codex","claude-code","dsh","ds-bot")}
_cache = {}
_hosts = {}
_pending = {}
_gate = threading.Lock()


class ModelUnavailable(ValueError):
    """A normal read-side waiting state. Setting changes must still fail."""


def _catalog(agent, fetch):
    stamp, models = _cache.get(agent, (0, []))
    if not models or time.monotonic()-stamp > 60:
        models = fetch()
        _cache[agent] = time.monotonic(), models
    return models


def _claude_models():
    from cli_stream_bridge import find_agent_cli
    exe = find_agent_cli("claude-code")
    if not exe or not str(exe).lower().endswith(".exe") and os.name == "nt":
        raise ValueError("未找到可直接调用的 Claude Code CLI")
    claude_env = build_minimal_child_env("client", agent_id="claude-code")
    info = subprocess.run([str(exe),"--version"], stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=6, cwd=str(Path.home()), creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),
                            env=claude_env)
    match = re.search(rb"(\d+)\.(\d+)\.(\d+)", info.stdout)
    per_model = bool(match and tuple(map(int,match.groups())) >= (2,1,251))
    request = {"type":"control_request","request_id":"mesh-init","request":{"subtype":"initialize"}}
    result = subprocess.run([str(exe),"-p","--input-format","stream-json","--output-format","stream-json",
        "--verbose","--strict-mcp-config","--tools","","--no-session-persistence"],
        input=json.dumps(request)+"\n", capture_output=True, text=True, encoding="utf8", timeout=12,
        cwd=str(Path.home()), creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),
        env=build_minimal_child_env("client", agent_id="claude-code", extra={"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC":"1"}))
    for line in result.stdout.splitlines():
        if not line.startswith("{"):
            continue
        response = json.loads(line).get("response") or {}
        if response.get("request_id") != "mesh-init":
            continue
        return [{"model":m["value"],"resolved":m.get("resolvedModel"),"name":m.get("displayName") or m["value"],
                 "levels":[level for level in (m.get("supportedEffortLevels") or []) if level in ("low","medium","high","xhigh")],
                 "perModel":per_model,"default":m["value"]=="default"}
                for m in response["response"]["models"]]
    raise ValueError("Claude Code 未返回模型目录")


def _selection(models, current, change):
    if change.get("previous") != current:
        raise ValueError("客户端设置已更改，已请求刷新，请重新选择")
    key = change.get("field")
    if key not in ("model","effort"):
        raise ValueError("未知设置项")
    target = {**current,key:change.get("value")}
    row = next((m for m in models if m["model"] == target["model"]),None)
    if not row:
        raise ValueError("请选择客户端列出的模型")
    levels = row["levels"]
    if key == "model" and target["effort"] not in levels:
        target["effort"] = row.get("defaultEffort") or ""
    if target["effort"] and target["effort"] not in levels:
        raise ValueError("此模型不支持所选强度")
    return target


def _codex(client, sid, change, *, still_bound=None):
    from codex_appserver_bridge import AppServerConnectionError, CodexThreadUnavailable
    models = _catalog("codex-shared" if getattr(client,"shared_transport",False) else "codex",lambda:codex_models(client))
    default = next((m["model"] for m in models if m.get("default")), "")
    def read():
        if sid:
            try:
                response = client.rpc("thread/read", {"threadId":sid,"includeTurns":False})
            except (CodexThreadUnavailable, AppServerConnectionError, ValueError, OSError):
                raise ModelUnavailable("Codex 未能读取原会话，请核对绑定或重新打开该会话") from None
            thread = response.get("thread") if isinstance(response, dict) else None
            if not isinstance(thread, dict) or thread.get("id") != sid:
                raise ModelUnavailable("Codex 返回的会话与绑定不一致，已保留原绑定")
            return {"model":thread.get("model") or "", "effort":thread.get("reasoningEffort") or ""}, {}
        response = client.rpc("config/read",{"includeLayers":True})
        config = response["config"]
        return {"model":config.get("model") or default,"effort":config.get("model_reasoning_effort") or ""},response
    current, response = read()
    if change:
        target = _selection(models,current,change)
        if sid:
            if still_bound is not None and not still_bound():
                raise ModelUnavailable("原生会话绑定已改变，请刷新后重新选择")
            client.rpc("thread/settings/update", {"threadId":sid,**target,"effort":target["effort"] or None})
        else:
            layer = next((x for x in response.get("layers") or [] if x["name"]["type"]=="user"),{})
            if not layer.get("version"):
                raise ValueError("无法确认 Codex 用户配置版本，未写入")
            prefix = ""
            profile = response["config"].get("profile")
            if profile:
                if not profile.replace("-","").replace("_","").isalnum():
                    raise ValueError("当前 Codex 配置档不支持自动写入")
                prefix = "profiles."+profile+"."
            edits = [{"keyPath":prefix+k,"value":target[f] or None,"mergeStrategy":"replace"}
                     for f,k in (("model","model"),("effort","model_reasoning_effort"))
                     if target[f]!=current[f]]
            if edits:
                client.rpc("config/batchWrite",{"edits":edits,"expectedVersion":layer["version"]})
        try:
            current,_ = read()
        except (ModelUnavailable, CodexThreadUnavailable, AppServerConnectionError, OSError):
            raise ValueError("Codex 设置已提交，回读未确认。请先在客户端核对，未自动重试") from None
        if current != target:
            raise ValueError("Codex 回读与选择不一致，请核对配置层或当前会话")
    return {"models":models,"current":current,"scope":"session" if sid else "default"}


def _claude(change):
    import mesh_jsonc
    path = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home()/".claude")/"settings.json"
    models = _catalog(("claude-code",str(path)), _claude_models)

    def fields(data, model):
        selected = next((m for m in models if m["model"] == model), {})
        key = (selected.get("resolved") or model).removesuffix("[1m]")
        rows = data.get("modelSettings", {})
        if not isinstance(rows, dict):
            raise ValueError("Claude 模型配置格式无效")
        if key not in rows and model in rows:
            key = model
        row = rows.get(key, {})
        if not isinstance(row, dict):
            raise ValueError("Claude 模型配置格式无效")
        # Current Claude versions ignore user-level effortLevel for these families.
        match = re.search(r"claude-(opus|sonnet|haiku|fable)-(\d+)(?:-(\d{1,2})\b)?", key)
        per_model = selected.get("perModel", False)
        ignores_global = bool(per_model and match and (int(match[2]), int(match[3] or 0)) >=
                              ((5, 2) if match[1] == "fable" else (5, 5)))
        inherited = "" if ignores_global else data.get("effortLevel") or ""
        if inherited not in selected.get("levels", []):
            inherited = ""
        if per_model or (key in rows and "perModel" not in selected):
            return ["modelSettings",key,"effortLevel"], row.get("effortLevel") or inherited
        return ["effortLevel"], inherited

    def read(data):
        model = os.environ.get("ANTHROPIC_MODEL") or data.get("model") or "default"
        if not isinstance(model, str):
            raise ValueError("Claude 模型配置格式无效")
        effort = os.environ.get("CLAUDE_CODE_EFFORT_LEVEL") or fields(data,model)[1]
        return {"model":model, "effort":effort}

    current = read(mesh_jsonc.parse(mesh_jsonc.read_bytes(path)))
    if change:
        if os.environ.get("ANTHROPIC_MODEL") or os.environ.get("CLAUDE_CODE_EFFORT_LEVEL"):
            raise ValueError("Claude 环境变量优先，未改写用户配置")
        with local_process_lock(path.with_name(".mesh-model.lock")) as locked:
            if not locked:
                raise ValueError("Claude 配置暂不可写")
            before = mesh_jsonc.read_bytes(path)
            data = mesh_jsonc.parse(before)
            target = _selection(models, read(data), change)
            if change["field"] == "model":
                keys = ["model"]
                value = target["model"] if target["model"] != "default" else mesh_jsonc.DELETE
            else:
                keys, _ = fields(data, target["model"])
                value = target["effort"] or mesh_jsonc.DELETE
            updated = mesh_jsonc.edit(before, keys, value)
            expected = read(mesh_jsonc.parse(updated))
            mesh_jsonc.replace(path, before, updated)
            current = read(mesh_jsonc.parse(mesh_jsonc.read_bytes(path)))
            if current != expected:
                raise ValueError("Claude 回读不一致，请核对用户设置")
    return {"models":models,"current":current,"scope":"default"}


def cordis_report(agent, data):
    models = data.get("models")
    sessions = data.get("sessions", {})
    def valid(value):
        return isinstance(value, str) and len(value) <= 1024
    def selection(value):
        return isinstance(value,dict) and valid(value.get("model")) and valid(value.get("effort"))
    if not isinstance(models,list) or len(models)>4096 or not isinstance(sessions,dict):
        raise ValueError("模型目录格式错误")
    for row in models:
        if (not isinstance(row,dict) or not valid(row.get("model")) or not row["model"]
                or not valid(row.get("name","")) or not valid(row.get("defaultEffort",""))
                or not isinstance(row.get("levels"),list) or not all(map(valid,row["levels"]))):
            raise ValueError("模型或强度格式错误")
    if ((data.get("current") is not None and not selection(data["current"]))
            or not all(map(selection,sessions.values()))):
        raise ValueError("模型选择格式错误")
    with _gate:
        _hosts[agent]=(time.monotonic(),data)
        pending=_pending.get(agent)
        if pending and data.get("ack")==pending["id"]:
            pending["done"].set()
        return {"ok":True}


def live_hosts():
    with _gate:
        return [a for a,(stamp,data) in _hosts.items() if time.monotonic()-stamp<=25 and data.get("models")]


def cordis_command(agent):
    with _gate:
        item=_pending.get(agent)
        if item and not item["sent"] and not item["done"].is_set():
            item["sent"]=True
            return {k:item[k] for k in ("id","sid","target","previous")}
    return None


def _cordis(agent,sid,change):
    def read():
        stamp,data=_hosts.get(agent,(0,{}))
        if time.monotonic()-stamp>25 or not data.get("models"):
            raise ModelUnavailable("等待宿主上报模型目录，请确认插件已升级并重启客户端")
        current=data.get("sessions",{}).get(sid) if sid else data.get("current")
        if not current:
            raise ModelUnavailable("请先在客户端打开绑定会话")
        return {"models":data["models"],"current":current,"dynamic":data.get("dynamic") is True,"scope":"session" if sid else "default"}
    result=read()
    if change:
        target=_selection(result["models"],result["current"],change)
        pending={"id":uuid.uuid4().hex,"done":threading.Event(),"sid":sid,"target":target,
                 "sent":False,"previous":result["current"]}
        with _gate:
            _pending[agent]=pending
        try:
            if not pending["done"].wait(10):
                raise ValueError("尚未收到宿主回执，请核对客户端")
            result=read()
            if result["current"]!=target and not (result.get("dynamic") and change["field"]=="model" and result["current"]["model"]==target["model"]):
                raise ValueError("宿主未确认设置，可能是只读配置或会话忙碌")
        finally:
            with _gate:
                _pending.pop(agent,None)
    return result


def shared_codex(thread=None, change=None):
    from bridge_config import get_config
    from codex_shared import SharedCodex
    try:
        with SharedCodex(get_config()) as client:
            loaded = client.loaded()
            if thread is None:
                sessions = []
                for sid in loaded:
                    try:
                        item = client.rpc("thread/read",{"threadId":sid,"includeTurns":False})["thread"]
                    except ValueError:
                        continue
                    sessions.append({"id":sid,"name":(item.get("name") or "未命名会话")[:48] + " · " + sid[-8:]})
                return {"sessions":sessions}
            if thread not in loaded:
                raise ValueError("所选会话已卸载，请重新选择。不会修改默认值。")
            return _codex(client,thread,change)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("共享服务无法连接，未确认会话状态") from exc


def sync(bus, agent, thread, change=None):
    if agent=="codex" and isinstance(thread,str) and thread.startswith("shared:"):
        return shared_codex(thread[7:], change)
    host=agent in live_hosts()
    if change and change.get("host",host)!=host:
        raise ValueError("宿主连接已改变，请刷新后重试")
    if agent not in _locks and agent!="opencode" and not host:
        raise ValueError("客户端未提供模型控制接口")
    with _gate:
        lock=_locks.setdefault(agent,threading.Lock())
    if agent not in ("codex","claude-code","dsh","ds-bot","opencode") and agent not in live_hosts():
        raise ValueError("宿主已离线")
    if agent=="opencode" and not host:
        if thread:
            raise ValueError("OpenCode 仅支持用户默认模型")
        import mesh_opencode
        with lock:
            return mesh_opencode.sync(change)
    binding=bus.get_peer_session(thread,agent) if thread and (host or agent!="claude-code") else None
    sid=binding["native_session_id"] if binding else None
    if thread and (host or agent!="claude-code") and not sid:
        raise ModelUnavailable("尚未绑定原生会话，请在设置页选择默认值")
    with lock:
        if host:
            return {**_cordis(agent,sid,change),"host":True}
        if agent=="codex":
            from codex_appserver_bridge import get_shared_codex_runtime
            client,_=get_shared_codex_runtime()
            if not client._lock.acquire(blocking=False):
                raise ModelUnavailable("Codex 正忙，空闲后自动刷新")
            try:
                def still_bound():
                    return (bus.get_peer_session(thread, agent) or {}).get("native_session_id") == sid
                return _codex(client,sid,change,still_bound=still_bound)
            finally:
                client._lock.release()
        if agent=="claude-code":
            return _claude(change)
        return _cordis(agent,sid,change)
