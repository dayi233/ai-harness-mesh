"""Start a disposable DS Bot team on DSH Web with a local model and ephemeral test credentials."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
from unittest.mock import patch
from check_real_clients import environment, LocalModel, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def exercise(bus, port, credential, server):
    import mesh_dsbot as bot
    import mesh_directives
    from bridge_config import get_config

    params = {"port":port,"token":credential}
    opts = bot.manage(bus,dict(params,action="list"))
    assert len(opts["bots"]) == 1 and credential not in json.dumps(opts)
    target = opts["bots"][0]["id"]
    bind = dict(params,action="connect",bot=target,accept_host_permissions=True)
    try:
        bot.manage(bus,dict(bind,bot="missing"))
    except ValueError:
        assert bot.view() is None
    else:
        raise AssertionError("Must not silently choose a different target")
    info = bot.manage(bus,bind)
    tid = info["chat"]["thread_id"]
    assert credential not in json.dumps(info)
    assert bot.endpoint_hint(get_config()) == port
    sid = bus.get_peer_session(tid,"ds-bot")["native_session_id"]
    try:
        for i, prompt in enumerate(("MESHFIRST","MESHAGAIN")):
            if i:
                bot.disconnect()
                assert bot.view() is None
                assert bot.manage(bus,bind)["chat"]["thread_id"] == tid
            msg = mesh_directives.send(bus,{"recipient":"ds-bot","thread_id":tid,"body":prompt})["message"]
            mid = msg["message_id"]
            assert not bus.fetch_inbox("ds-bot",thread_id=tid,direct_only=True)
            assert not bus.fetch_inbox("dsh",thread_id=tid,direct_only=True)
            until = time.monotonic()+55
            while time.monotonic()<until:
                bot.poll(bus)
                time.sleep(0.15)
                if (bus.find_reply(mid) or bus.find_delivery_failure(mid,"ds-bot")) and not bot.view()["busy"]:
                    break
            answer = bus.find_reply(mid)
            assert answer and answer["body"] == ("FIRST_OK","SECOND_OK")[i]
            assert bus.get_peer_session(tid,"ds-bot")["native_session_id"] == sid
            assert credential not in json.dumps(bus.get_thread(tid))
        assert any(r["first"] and r["again"] and r["prior"] for r in server.calls)
        try:
            mesh_directives.send(bus,{"recipient":"ds-bot","thread_id":tid,"body":"with file",
                                      "files":[{"name":"note.txt","data":"aGVsbG8="}]})
        except ValueError as exc:
            assert "文字" in str(exc)
        else:
            raise AssertionError("DS Bot dedicated chat must reject file attachments")
        fail_msg = mesh_directives.send(bus,{"recipient":"ds-bot","thread_id":tid,"body":"MESHFAIL"})["message"]
        fmid = fail_msg["message_id"]
        until = time.monotonic()+55
        while time.monotonic()<until:
            bot.poll(bus)
            time.sleep(0.15)
            if (bus.find_delivery_failure(fmid,"ds-bot") or bus.find_reply(fmid)) and not bot.view()["busy"]:
                break
        assert not bot.view()["busy"]
        assert bus.find_delivery_failure(fmid,"ds-bot") and not bus.find_reply(fmid), "Expected DS Bot delivery failure on HTTP 400"
        rec_msg = mesh_directives.send(bus,{"recipient":"ds-bot","thread_id":tid,"body":"MESHRECOVER"})["message"]
        rmid = rec_msg["message_id"]
        until = time.monotonic()+55
        while time.monotonic()<until:
            bot.poll(bus)
            time.sleep(0.15)
            if (bus.find_reply(rmid) or bus.find_delivery_failure(rmid,"ds-bot")) and not bot.view()["busy"]:
                break
        rec_answer = bus.find_reply(rmid)
        assert rec_answer and rec_answer["body"] == "RECOVER_OK"
        assert bus.get_peer_session(tid,"ds-bot")["native_session_id"] == sid
        assert not bus.list_live_streams()
    finally:
        bot.disconnect()
    print("PASS two native DS Bot replies, same chat after reconnect, attachment guard, HTTP 400 exception recovery, no cross-pickup or token in transcript")


def run(work, packages, node):
    from bridge_bus import BridgeBus
    from mesh_dsbot import Client
    home = Path(os.environ["DSH_HOME"])
    web = home/"profiles/web"
    web.mkdir(parents=True)
    test = web/"test-bot.mjs"
    fixture = (ROOT/"tests/ds_bot_fixture.mjs").read_text(encoding="utf8")
    test.write_text(fixture.replace("BOT_ENTRY",(packages/"ds-bot/src/host/entry.js").as_uri())
                    .replace("BOT_HOST",(packages/"ds-bot/index.js").as_uri()),encoding="utf8")
    srv = ThreadingHTTPServer(("127.0.0.1",0),LocalModel)
    srv.calls = []
    threading.Thread(target=srv.serve_forever,daemon=True).start()
    os.environ.update(MESH_LOCAL_TEST="local-only", DS_BOT_TELEMETRY_DISABLED="1",DO_NOT_TRACK="1",
                      CI="true", DSH_HOME=str(home))
    (web/"cordis.yml").write_text("[]\n")
    (web/"package.json").write_text(json.dumps({"name":"dsh-profile-web","private":True,"dsh":{"profile":{
        "bundles":["@deepseek-ai/dsh-base","@deepseek-ai/dsh-web-app"],"patchReload":"live"}}}))
    (web/"cordis.patch.yml").write_text(f"""- id: agent-default-model
  config:
    provider: mesh-local
    model: mesh-test
    reasoningEffort: low
- id: llm-pi-ai
  config:
    providers:
      mesh-local:
        api: openai-completions
        apiKeyEnv: MESH_LOCAL_TEST
        baseURL: http://127.0.0.1:{srv.server_port}/v1
        models:
          - id: mesh-test
            reasoningEfforts:
              low: low
              high: high
- insert:
    - id: bot
      name: {json.dumps(test.as_posix())}
      config:
        mainName: MeshTest
""",encoding="utf8")
    cmd = [node,packages/"@deepseek-ai/dsh/lib/bin.js","web","--no-open","--port","0"]
    auth = home/"fixture.tmp"
    with (work/"host.log").open("wb") as log:
        proc = subprocess.Popen(cmd,cwd=home,stdout=log,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,
                                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        try:
            deadline = time.monotonic()+165
            while not auth.exists() and time.monotonic()<deadline and proc.poll() is None:
                time.sleep(0.25)
            assert auth.is_file(),"DS Bot did not initialize. Check the test dependencies and Node version."
            endpoint, token = json.loads(auth.read_text(encoding="utf8"))
            auth.unlink()
            url = urlsplit(endpoint)
            assert url.hostname == "127.0.0.1"
            health = Client(url.port,token).call("health")
            print("DS Bot",health["pluginVersion"],"local team ready",flush=True)
            exercise(BridgeBus(os.environ["AI_BRIDGE_DB"]),url.port,token,srv)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            auth.unlink(missing_ok=True)
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    packages = Path(os.environ["QA_DS_BOT_MODULES"]).resolve(strict=True)
    node = Path(shutil.which("node")).resolve()
    with tempfile.TemporaryDirectory(prefix="mesh-bot-") as tmp:
        work = Path(tmp)
        env = environment(work,node)
        env["DSH_HOME"] = str(work/"home/.dsh")
        with patch.dict(os.environ,env,clear=True):
            run(work,packages,node)
