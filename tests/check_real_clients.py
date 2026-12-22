"""Offline integration checks against installed CLI binaries and a loopback inference fixture.

Run separately from the unit suite. Only disposable homes are used. No credentials, user
settings, or prompts are copied from the invoking shell. A login prompt is not a pass.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
import uuid


class LocalModel(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.reply({"object":"list","data":[{"id":"mesh-test","object":"model","owned_by":"local"}]})

    def reply(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        if self.path.split("?")[0].endswith("count_tokens"):
            return self.reply({"input_tokens":12})
        model = data.get("model")
        prompt = json.dumps(data.get("messages"))
        keys = sorted(t.get("name") or t.get("function",{}).get("name","") for t in data.get("tools") or [])
        record = {"model":model, "tools":keys, "first":"MESHFIRST" in prompt, "again":"MESHAGAIN" in prompt,
                  "fail":"MESHFAIL" in prompt and "MESHRECOVER" not in prompt, "recover":"MESHRECOVER" in prompt,
                  "prior":"FIRST_OK" in prompt, "effort":(data.get("output_config") or {}).get("effort") or data.get("reasoning_effort") or (data.get("reasoning") or {}).get("effort")}
        record["image"] = any(
            isinstance(part,dict) and part.get("type") in ("image","image_url","input_image")
            and "iVBOR" in json.dumps(part)
            for item in data.get("messages",[]) if item.get("role")=="user"
            for part in (item.get("content") or []))
        self.server.calls.append(record)
        record.update(path_only="example-ref.png" in prompt, selected="2-selected" in prompt,
                      pasted="FIXTURE_LOG_219" in prompt, withdrawn="NEVER_DELIVER_THIS" in prompt)
        if record["fail"]:
            err = ({"type":"error","error":{"type":"invalid_request_error","message":"Simulated local model failure"}}
                   if "/messages" in self.path else
                   {"error":{"type":"invalid_request_error","message":"Simulated local model failure"}})
            body = json.dumps(err).encode()
            self.send_response(400)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if (getattr(self.server,"hold_first",None) and record["first"] and not record["again"]
                and not record["prior"] and record["tools"]):
            self.server.hold_first.set()
            assert self.server.release_first.wait(25)
        message = "RECOVER_OK" if record["recover"] else ("SECOND_OK" if record["again"] else "FIRST_OK")
        row = {"id":"msg_mesh","role":"assistant","model":model,"type":"message",
               "content":[],"stop_reason":None,"stop_sequence":None,"usage":{"input_tokens":12,"output_tokens":0}}
        base = {"id":"chatcmpl-mesh","object":"chat.completion.chunk","model":model,"created":int(time.time())}
        anthropic = "/messages" in self.path
        if not data.get("stream"):
            if anthropic:
                return self.reply(dict(row,content=[{"type":"text","text":message}],stop_reason="end_turn"))
            return self.reply(dict(base,object="chat.completion",choices=[{"index":0,"message":{"role":"assistant","content":message},"finish_reason":"stop"}]))
        self.send_response(200)
        self.send_header("Content-Type","text/event-stream")
        self.send_header("Cache-Control","no-cache")
        self.end_headers()

        def emit(event=None, **params):
            if event:
                params["type"]=event
                self.wfile.write(f"event: {event}\n".encode())
            self.wfile.write(("data: "+json.dumps(params)+"\n\n").encode())
            self.wfile.flush()

        if anthropic:
            emit("message_start",message=row)
            emit("content_block_start",index=0,content_block={"type":"text","text":""})
            for part in (message[:-2],message[-2:]):
                emit("content_block_delta",index=0,delta={"type":"text_delta","text":part})
            emit("content_block_stop",index=0)
            emit("message_delta",delta={"stop_reason":"end_turn","stop_sequence":None},usage={"output_tokens":3})
            emit("message_stop")
        else:
            for delta, stop in (({"role":"assistant"},None),({"content":message[:-2]},None),({"content":message[-2:]},None),({},"stop")):
                emit(**base,choices=[{"index":0,"delta":delta,"finish_reason":stop}])
            self.wfile.write(b"data: [DONE]\n\n")


def local_provider(url):
    return {"model":"mesh-local/mesh-test", "provider":{"mesh-local":{"npm":"@ai-sdk/openai-compatible","name":"Mesh local",
        "options":{"baseURL":url+"/v1","apiKey":"local-only"},"models":{"mesh-test":{"name":"Mesh test","variants":{"low":{"reasoningEffort":"low"},"high":{"reasoningEffort":"high"}}},"mesh-other":{"name":"Mesh other"}}}},
        "enabled_providers":["mesh-local"], "permission":{"*":"deny"}}


def environment(root, exe):
    allowed = ("SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC", "SYSTEMDRIVE", "OS", "PROGRAMFILES",
               "PROGRAMFILES(X86)", "PROGRAMDATA", "COMMONPROGRAMFILES", "PROCESSOR_ARCHITECTURE",
               "NUMBER_OF_PROCESSORS", "PSMODULEPATH", "LANG", "LC_ALL", "PATH")
    env = {k:v for k,v in os.environ.items() if k.upper() in allowed}
    for var, name in dict(HOME="home",USERPROFILE="home",APPDATA="home/AppData/Roaming",
                          LOCALAPPDATA="home/AppData/Local",XDG_CONFIG_HOME="home/.config",
                          XDG_CACHE_HOME="home/.cache",XDG_DATA_HOME="home/.local/share",
                          XDG_STATE_HOME="home/.local/state",TMP="tmp",TEMP="tmp",TMPDIR="tmp",
                          CLAUDE_CONFIG_DIR="home/.claude",AI_BRIDGE_STATE_DIR="state",
                          AI_BRIDGE_WORKSPACE_DIR="workspace",AGY_CONFIG_DIR="home/.gemini/antigravity").items():
        folder = root/name
        folder.mkdir(parents=True,exist_ok=True)
        env[var] = str(folder)
    env.update(AI_BRIDGE_DB=str(root/"state/bridge.db"), AI_BRIDGE_PYTHON=sys.executable,
               GIT_CONFIG_GLOBAL=str(root/"home/.gitconfig"),GIT_CONFIG_NOSYSTEM="1",
               GIT_TERMINAL_PROMPT="0", NO_COLOR="1", NO_PROXY="127.0.0.1,localhost",
               PYTHONUTF8="1", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               OPENCODE_DISABLE_AUTOUPDATE="true", OPENCODE_DISABLE_MODELS_FETCH="true",
               OPENCODE_DISABLE_DEFAULT_PLUGINS="true", OPENCODE_DISABLE_CLAUDE_CODE="true",
               OPENCODE_DISABLE_LSP_DOWNLOAD="true", npm_config_offline="true",
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_TELEMETRY="1",
               DISABLE_AUTOUPDATER="1", ANTIGRAVITY_CLI_DISABLE_AUTO_UPDATE="1")
    env["PATH"] = str(exe.parent) + os.pathsep + os.environ["PATH"]
    git = shutil.which("git")
    if os.name == "nt" and git:
        bash = Path(git).parent.parent/"bin/bash.exe"
        if bash.is_file():
            env["CLAUDE_CODE_GIT_BASH_PATH"] = str(bash)
    return env


def opencode_profile(version, url):
    data = local_provider(url)
    data["model"] = "mesh-local/mesh-other"
    # An unqualified wildcard denial is insufficient when V1 merges named grants.
    data["permission"] = {"*":"allow","bash":"allow","edit":"allow"}
    if version == 2:
        data["providers"] = data.pop("provider")
        data.pop("enabled_providers")
        data.pop("permission")
        data["permissions"] = [{"action":"shell","resource":"*","effect":"allow"}]
        item = data["providers"]["mesh-local"]
        item.pop("npm")
        item.pop("options")
        item.update(package="@opencode/ai/providers/openai-compatible",env=["MESH_DUMMY_KEY"],
                    settings={"baseURL":url+"/v1"})
        item["models"]["mesh-test"]["variants"] = [{"id":v,"body":{"reasoning_effort":v}} for v in ("high","low")]
    else:
        data["provider"]["mesh-local"]["models"]["mesh-test"].update(
            attachment=True,modalities={"input":["text","image"],"output":["text"]})
    return data


def check_node_client(cli, exe, root):
    """Probe native CLIs, not automatic Mesh delivery. Only use the loopback model."""
    import agent_discovery as discovery
    from bridge_bus import BridgeBus

    aid = {"gemini":"gemini-cli", "qwen":"qwen-code", "kimi":"kimi-code"}[cli]
    if exe.suffix.lower() in (".js", ".cjs", ".mjs"):
        node = shutil.which("node")
        if not node:
            raise RuntimeError("Node.js is required for JavaScript CLI entries")
        command = [node, str(exe)]
        bins = next((p/".bin" for p in exe.parents if p.name == "node_modules" and (p/".bin").is_dir()), None)
        if bins:
            os.environ["PATH"] = str(bins) + os.pathsep + os.environ["PATH"]
    elif exe.suffix.lower() in (".cmd", ".bat", ".ps1"):
        raise ValueError("Use the Node.js entry script or native executable, not a shell wrapper.")
    else:
        command = [str(exe)]
    os.environ.update(CI="true", TERM="dumb", FORCE_COLOR="0", DO_NOT_TRACK="1",
                      NO_UPDATE_NOTIFIER="1", QWEN_CODE_DISABLE_TELEMETRY="true",
                      GEMINI_CLI_NO_RELAUNCH="true", GEMINI_CLI_DISABLE_TELEMETRY="true",
                      GEMINI_CLI_HOME=str(root/"gemini-home"), KIMI_CODE_HOME=str(root/"kimi-home"),
                      GIT_CEILING_DIRECTORIES=str(root))

    def run(*args):
        result = subprocess.run([*command,*args], stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=90, creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        if result.returncode:
            raise RuntimeError(f"{cli} {args[0]} exited with {result.returncode}")
        # Gemini CLI writes even successful MCP listings to stderr.
        output = result.stdout + result.stderr if args[:2] == ("mcp","list") else result.stdout
        return output.decode("utf-8", "replace")

    version = re.search(r"\d+\.\d+\.\d+",run("--version"))
    assert version
    print(cli, version[0], flush=True)
    spec = discovery.get_catalog_spec(aid)
    assert spec["detected"] and not spec["connected"]
    bus = BridgeBus(db_path=os.environ["AI_BRIDGE_DB"])
    bus.register_agent(agent_id=aid,display_name=aid,transport="mcp_stdio")
    server = ThreadingHTTPServer(("127.0.0.1",0),LocalModel)
    server.calls = []
    threading.Thread(target=server.serve_forever,daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/v1"
    os.environ.update(OPENAI_API_KEY="local-only", OPENAI_BASE_URL=url)
    try:
        result = discovery.connect_catalog_agent(aid)
        assert result["connected"] and discovery.get_catalog_spec(aid)["connected"]
        path = Path(result["config_file"])
        assert path.resolve().is_relative_to(root)
        if cli in ("qwen", "gemini"):
            listing = run("mcp","list")
            assert "harness_bridge" in listing
            if cli == "gemini":
                if "untrusted" in listing.lower() and "disabled" in listing.lower():
                    assert not bus.list_presence()[aid].get("mcp",{})
                    print("BLOCKED by folder trust. Service listed. No trust settings changed.", flush=True)
                    return 3
                assert "initialized_seconds_ago" in bus.list_presence()[aid].get("mcp",{})
                print("PASS registration and handshake only. No model request.")
                return 0
            assert "initialized_seconds_ago" in bus.list_presence()[aid].get("mcp",{})
        else:
            config = path.parent / "config.toml"
            config.write_text('default_model="meshlocal"\n[providers.loop]\ntype="openai"\n'
                              f'base_url="{url}"\napi_key="local-only"\n[models.meshlocal]\n'
                              'provider="loop"\nmodel="mesh-local"\nmax_context_size=128000\n',encoding="utf-8")
            run("doctor")
        sid = str(uuid.uuid4()) if cli == "qwen" else None
        for again in (False,True):
            prompt = "MESHAGAIN" if again else "MESHFIRST"
            before = len(server.calls)
            if cli == "qwen":
                data = run("--auth-type","openai","--openai-base-url",url,"--openai-api-key","local-only",
                           "--model","mesh-local","--approval-mode","plan","--output-format","stream-json",
                           "--include-partial-messages","--resume" if again else "--session-id",sid,"-p",prompt)
            else:
                resume = ["--session",sid] if again else []
                data = run(*resume,"-p",prompt,"-m","meshlocal","--output-format","stream-json")
            rows = [json.loads(line) for line in data.splitlines() if line.lstrip().startswith("{")]
            ids = {r["session_id"] for r in rows if r.get("session_id")}
            assert len(ids) == 1 and (not sid or ids == {sid}), "Session changed during resume"
            sid = next(iter(ids))
            expected = "SECOND_OK" if again else "FIRST_OK"
            assert any(r.get("result")==expected or (r.get("role")=="assistant" and r.get("content")==expected)
                       for r in rows), "Missing answer"
            hits = [r for r in server.calls[before:] if r["model"]=="mesh-local" and r["first"]
                    and r["again"]==again and r["prior"]==again]
            assert hits, "Loopback provider did not see the expected conversation"
        activity = bus.list_presence()[aid].get("mcp",{})
        assert {"initialized_seconds_ago","tools_listed_seconds_ago"} <= activity.keys()
        print("PASS native two-turn resume, loopback context, MCP initialize and tools/list. "
              "Automatic Mesh pickup not tested.", flush=True)
        return 0
    finally:
        server.shutdown()
        server.server_close()
        assert not discovery.disconnect_catalog_agent(aid)["connected"]
        assert not discovery.get_catalog_spec(aid)["connected"]
        print("PASS disconnected", flush=True)


def check(cli, exe, root):
    if cli in ("gemini","qwen","kimi"):
        return check_node_client(cli,exe,root)
    import agent_discovery as discovery
    import mesh_native
    import mesh_opencode
    from bridge_config import save_agent_auto_sync
    from bridge_bus import BridgeBus
    from cli_stream_bridge import UniversalCliStreamBridge, find_agent_cli

    def invoke(*args):
        return subprocess.run([str(exe),*args], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=60, creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))

    ver = invoke("--version")
    assert ver.returncode == 0
    number = re.search(rb"\d+\.\d+\.\d+",ver.stdout + ver.stderr)
    print(cli, number[0].decode() if number else "version unknown",flush=True)
    if cli == "agy":
        from mesh_models_v2 import discover_agy_cli_models
        state = discover_agy_cli_models(force=True, overrides={"agy_cli_exe":str(exe)})
        print("catalog",state["status"],len(state["models"]))
        if state["status"] == "sign_in":
            assert not state["models"] and not state["available"]
            return 3
        assert state["available"] and state["models"]
        return 0

    aid = "claude-code" if cli == "claude" else "opencode"
    assert Path(find_agent_cli(aid)).resolve() == exe
    server = ThreadingHTTPServer(("127.0.0.1",0),LocalModel)
    server.calls = []
    threading.Thread(target=server.serve_forever,daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    os.environ.update(ANTHROPIC_API_KEY="local-only",ANTHROPIC_BASE_URL=url,MESH_DUMMY_KEY="local-only")
    bus = BridgeBus(db_path=os.environ["AI_BRIDGE_DB"])
    worker = None
    try:
        if cli == "claude":
            path = Path(os.environ["CLAUDE_CONFIG_DIR"])/"settings.json"
            path.write_text(json.dumps({"model":"default","effortLevel":"low","language":"English"}))
            model = "sonnet"
        else:
            major = mesh_opencode.major(str(exe))
            assert major in (1,2)
            path = mesh_opencode.config_path().with_suffix(".jsonc")
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text("// preserved\n"+json.dumps(opencode_profile(major,url)),encoding="utf8")
            model = "mesh-local/mesh-test"
        state = mesh_native.sync(bus,aid,None)
        def select(field,value):
            nonlocal state
            state = mesh_native.sync(bus,aid,None,{"previous":state["current"],"field":field,"value":value})
            assert state["current"][field] == value
        select("model",model)
        select("effort","high")
        assert mesh_native.sync(bus,aid,None)["current"] == {"model":model,"effort":"high"}
        assert discovery.connect_catalog_agent(aid)["connected"]
        assert discovery.get_catalog_spec(aid)["connected"]
        if cli == "claude":
            reply = invoke("mcp","get","harness_bridge")
            assert reply.returncode == 0 and b"harness_bridge" in reply.stdout
        else:
            flags = ["--standalone"] if major == 2 else []
            reply = invoke("mcp","list",*flags)
            assert reply.returncode == 0
            if major == 2:
                assert b"harness_bridge" in invoke("debug","config",*flags).stdout
            else:
                assert b"harness_bridge" in reply.stdout and b"connected" in reply.stdout
        print("mount visible to client, service listed:",b"harness_bridge" in reply.stdout,flush=True)
        bus.register_agent(agent_id=aid,display_name=aid,transport="cli_stream")
        save_agent_auto_sync(aid,False)
        worker = UniversalCliStreamBridge(str(bus.db_path),poll_interval_sec=0.2)
        assert aid not in worker.active_cli_agents(bus)
        save_agent_auto_sync(aid,True)
        assert aid in worker.active_cli_agents(bus)
        import mesh_inputs
        encoded = "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAKklEQVR4nO3NQQkAAAgEsLN/MbtYwhQ+hMH+y3SdikAgEAgEAoFAIPgSLB/90FskLWttAAAAAElFTkSuQmCC"
        from mesh_directives import member_dispatch, send, withdraw, annotate
        import base64, io, zipfile
        bundle = io.BytesIO()
        with zipfile.ZipFile(bundle,"w") as z:
            z.writestr("yes.md","keep this file")
            z.writestr("no.md","not selected")
        files = [dict(name="example-ref.png",data=encoded,pathOnly=True),
                 dict(name="example.log",data=base64.b64encode(b"FIXTURE_LOG_219").decode(),inline=True),
                 dict(name="choice.zip",data=base64.b64encode(bundle.getvalue()).decode(),selected=["yes.md"])]
        mission = bus.create_mission(title="CLI pickup",brief={"goal":"Check guidance"},
                                     participants=[aid,"dsh"])
        tid=mission["thread_id"]
        sid=None
        server.hold_first, server.release_first = threading.Event(),threading.Event()
        def hold(paused,member):
            r = member_dispatch(bus,mission["mission_id"],dict(team=mission["participants"],
                member=member,paused=paused,previous=bus.held_members(tid)))
            assert not r["native_pause_confirmed"] and not r["already_running_stopped"]
            return r
        first=send(bus,dict(thread_id=tid,recipient=aid,body="MESHFIRST",files=files))
        assert first["deliveries"][0]["input_modes"]==["path","inline","selected_path"]
        selected = Path(first["message"]["evidence"][2]["path"])
        assert [p.name for p in selected.iterdir()]==["yes.md"]
        assert server.hold_first.wait(75), "No live request to guide"
        try:
            assert hold(True,aid)["changed"]==[aid]
            remove=send(bus,dict(thread_id=tid,recipient=aid,body="NEVER_DELIVER_THIS"))["message"]
            assert withdraw(bus,dict(thread_id=tid,message_id=remove["message_id"]))["ok"]
            second=send(bus,dict(thread_id=tid,recipient="selected",team=mission["participants"],
                        recipients=[aid],body="MESHAGAIN",files=[dict(name="样图 1.png",data=encoded)]))
            assert second["deliveries"][0]["input_modes"]==["native_image"]
            history=annotate(bus,bus.get_thread(tid))
            assert next(m for m in history["messages"] if m["message_id"]==second["message"]["message_id"])["directive_stage"]=="held"
            assert not bus.fetch_inbox("dsh",thread_id=tid,direct_only=True)
        finally:
            server.release_first.set()
        for again in (False,True):
            if again:
                select("effort","low")
                assert not any(r["again"] for r in server.calls)
                assert hold(False,[aid])["changed"]==[aid]
                assert not hold(False,[aid])["changed"]
            msg=(second if again else first)["message"]
            until = time.monotonic()+90
            while not (answer:=bus.find_reply(msg["message_id"])) and time.monotonic()<until:
                if bus.find_delivery_failure(msg["message_id"],aid):
                    raise AssertionError("Client reported non-success")
                time.sleep(0.15)
            assert answer and answer["body"] == ("SECOND_OK" if again else "FIRST_OK"), "Missing or incorrect streamed reply"
            new_sid = bus.get_peer_session(tid,aid)["native_session_id"]
            assert new_sid and (not again or sid == new_sid)
            sid = new_sid
            rows = [r for r in server.calls if r["first"] and r["again"] == again and r["tools"]]
            assert rows and any(r["prior"] == again for r in rows), "No evidence of the expected context"
            for row in rows:
                assert row["effort"] == ("low" if again else "high"), "Wrong effort at provider"
                assert ("sonnet" in row["model"]) if cli == "claude" else row["model"] == "mesh-test"
                assert set(x.lower() for x in row["tools"]) <= {"read","glob","grep","deferredtoolplaceholder"}
            assert any(row["image"] == again for row in rows), "Missing native PNG image at provider"
            if not again:
                assert any(r["selected"] and r["path_only"] and r["pasted"] and not r["image"] for r in rows)
            from mesh_usage import usage_for_mission
            with bus._connect() as con:
                usage = usage_for_mission(con,tid)
            assert usage["requests"] == 2
            assert usage["token_reports"] <= usage["requests"]
            print("host telemetry", {k:v for k,v in usage.items() if k!="by_agent"},flush=True)
            print("provider confirmed", "native image" if again else "plain text", "resume/low" if again else "new/high", "read-only tool list",flush=True)
        assert not bus.list_live_streams()
        assert not any(r["withdrawn"] for r in server.calls)
        assert not bus.find_reply(remove["message_id"])
        assert len([r for r in server.calls if r["again"] and r["tools"]])==1
        assert not bus.fetch_inbox(aid,thread_id=tid,direct_only=True,available_only=True)
        print("PASS in-flight guidance, scoped hold, withdraw, idempotent resume, path-only image, inline log and selected ZIP directory",flush=True)
        failed = send(bus,dict(thread_id=tid,recipient=aid,body="MESHFAIL"))["message"]
        until = time.monotonic()+90
        while not (bus.find_delivery_failure(failed["message_id"],aid) or bus.find_reply(failed["message_id"])) and time.monotonic()<until:
            time.sleep(0.15)
        assert bus.find_delivery_failure(failed["message_id"],aid) and not bus.find_reply(failed["message_id"]), "Expected clean delivery failure on HTTP 400"
        assert not bus.list_live_streams()
        assert bus.get_peer_session(tid,aid)["native_session_id"] == sid
        recovered = send(bus,dict(thread_id=tid,recipient=aid,body="MESHRECOVER"))["message"]
        until = time.monotonic()+90
        while not (rec_ans:=bus.find_reply(recovered["message_id"])) and time.monotonic()<until:
            if bus.find_delivery_failure(recovered["message_id"],aid):
                raise AssertionError("Recovery turn failed unexpectedly")
            time.sleep(0.15)
        assert rec_ans and rec_ans["body"] == "RECOVER_OK", "Missing recovery reply"
        assert bus.get_peer_session(tid,aid)["native_session_id"] == sid
        assert not bus.list_live_streams()
        print("PASS exception recovery on HTTP 400 and same-session continuation",flush=True)
        contact = bus.list_presence()[aid].get("mcp", {})
        print("MCP requests recorded",sorted(contact),flush=True)
        if cli == "opencode":
            assert "initialized_seconds_ago" in contact
            assert path.read_text(encoding="utf8").startswith("// preserved")
        else:
            assert json.loads(path.read_text(encoding="utf8"))["language"] == "English"
            # A read-only Claude turn deliberately uses --strict-mcp-config.
            # Test the registered server separately, without granting it to that turn.
            with bus.transaction() as conn:
                conn.execute("DELETE FROM mcp_activity WHERE agent_id=?", (aid,))
            probe = invoke("mcp", "list")
            contact = bus.list_presence()[aid].get("mcp", {})
            print("Standalone MCP check", probe.returncode, "listed:", b"harness_bridge" in probe.stdout,
                  "observed:", sorted(contact), flush=True)
            assert probe.returncode == 0 and b"harness_bridge" in probe.stdout
            entry = next(line for line in probe.stdout.splitlines() if b"harness_bridge" in line)
            if b"folder not trusted" in entry.lower() and b"not checked" in entry.lower():
                assert not contact
                print("MCP BLOCKED by folder trust. No project approval was changed.", flush=True)
            else:
                assert "initialized_seconds_ago" in contact
        assert not discovery.disconnect_catalog_agent(aid)["connected"]
        assert not discovery.get_catalog_spec(aid)["connected"]
        assert "harness_bridge" not in path.read_text(encoding="utf8")
        print("PASS real client, local model, two turns, changed effort, resume and disconnect")
        return 0
    finally:
        if worker:
            worker.shutdown()
        server.shutdown()
        server.server_close()
        # Some Windows clients release the current-directory handle shortly after exit.
        if os.name == "nt":
            time.sleep(2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--client",choices=("claude","opencode","agy","qwen","kimi","gemini"),required=True)
    parser.add_argument("--exe",type=Path,required=True)
    args = parser.parse_args()
    exe = args.exe.resolve(strict=True)
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    original = Path.cwd()
    scratch=tempfile.TemporaryDirectory(prefix="mesh-cli-")
    try:
        root = Path(scratch.name).resolve()
        with patch.dict(os.environ,environment(root,exe),clear=True):
            os.chdir(root/"workspace")
            try:
                return check(args.client,exe,root)
            finally:
                os.chdir(original)
    finally:
        # On Windows agy's short-lived updater can hold update.lock after the CLI exits.
        for delay in (0.2,0.5,1,2,3,5,8,13,None):
            try:
                scratch.cleanup()
                break
            except OSError as exc:
                if delay is None or getattr(exc,"winerror",None) not in (5,32,145):
                    raise
                time.sleep(delay)


if __name__ == "__main__":
    sys.exit(main())
