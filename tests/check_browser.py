"""Check real Codex selectors and console controls in a disposable browser profile."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        proc.wait(timeout=8)


def run(home):
    exe = shutil.which("codex.exe")
    if not exe:
        raise RuntimeError("Install Codex and add codex.exe to PATH for the browser check.")
    os.environ.update(
        AI_BRIDGE_STATE_DIR=str(home), AI_BRIDGE_DB=str(home/"ui.db"),
        AI_BRIDGE_WORKSPACE_DIR=str(home/"work"), CODEX_HOME=str(home),
        AGY_CONFIG_DIR=str(home/"agy"), DSH_HOME=str(home/"dsh"),
    )
    import bridge_gui as gui
    import bridge_config
    import codex_appserver_bridge as ca
    from bridge_bus import BridgeBus
    from mesh_inputs import codex_models
    from codex_shared import SharedCodex

    (ROOT/"build").mkdir(exist_ok=True)
    (home/"agy/plugins/ai-harness-bridge").mkdir(parents=True)
    project = home / "my project 目录"
    project.mkdir()
    (home/"config.toml").write_text('model = "host-demo"\nmodel_reasoning_effort = "medium"', encoding="utf-8")
    (home/"agy-turn-state.json").write_text(json.dumps({"test":{"last_model":"mock-id-medium"}}))
    cfg = dict(gui.get_config(), codex_exe=exe)
    bus = BridgeBus(db_path=str(home/"ui.db"))
    gui.BridgeGUIHandler.bus = bus
    gui.BridgeGUIHandler.codex_worker = SimpleNamespace(enabled=False)
    catalog = gui.discover_all_agents(cfg)
    for agent in catalog:
        agent["connected"] = agent["detected"] = agent["agent_id"] in ("codex","antigravity")
    sample = home/"sample.zip"
    with zipfile.ZipFile(sample, "w") as z:
        z.writestr("demo/readme.md", "read me")
        z.writestr("other.txt", "other")

    with ExitStack() as stack:
        # CLI catalog and account in this browser test are fixtures. Real signed-out
        # detection runs separately. Never point a write test at the daily profile.
        import mesh_models_v2 as models, mesh_agy_preferences as prefs
        path = home/"fixture-agy.json"
        path.write_text('{"model":"Demo Low","unrelated":3}', encoding="utf8")
        cli = models.discover_agy_cli_models(runner=lambda _: (0,"demo-test-low\tDemo Low\ndemo-test-high\tDemo High"))
        stack.enter_context(patch.object(prefs,"settings_path",return_value=path))
        stack.enter_context(patch.object(models,"discover_agy_cli_models",return_value=cli))
        real_readiness=gui.evaluate_all_readiness
        def readiness(*args,**kw):
            result=real_readiness(*args,**kw)
            if "dispatch_mode" in kw and "codex" in result:
                # Deterministic suggestion without activating any native worker.
                result["codex"].update(state="ready",can_auto_accept=True)
            return result
        stack.enter_context(patch.object(gui,"evaluate_all_readiness",side_effect=readiness))
        for module in (bridge_config, gui, ca):
            stack.enter_context(patch.object(module, "get_config", return_value=cfg))
        stack.enter_context(patch.object(gui, "discover_all_agents", return_value=catalog))
        stack.enter_context(patch.object(gui, "get_integrations_status", return_value={}))
        client, _ = ca.get_shared_codex_runtime()
        stack.callback(client.close)
        compatible = [r["model"] for r in codex_models(client)
                      if {"low","medium","high"}.issubset(r["levels"])]
        if not compatible:
            raise RuntimeError("The installed Codex catalog has no model with low, medium and high.")
        model = compatible[0]
        host = subprocess.Popen([exe,"app-server","--listen","unix://"], cwd=home,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        stack.callback(stop, host)
        for _ in range(100):
            if host.poll() is not None:
                raise RuntimeError("Shared Codex app-server exited during startup.")
            if (home/"app-server-control/app-server-control.sock").exists():
                break
            time.sleep(.1)
        peer = stack.enter_context(SharedCodex(cfg))
        sid = peer.rpc("thread/start",{"model":model, "cwd":str(home), "sandbox":"read-only",
                                        "approvalPolicy":"never"})["thread"]["id"]
        peer.rpc("thread/settings/update",{"threadId":sid, "effort":"low"})
        server = stack.enter_context(gui.MeshHTTPServer(("127.0.0.1",0), gui.BridgeGUIHandler))
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        stack.callback(worker.join, 3)
        stack.callback(server.shutdown)
        env = {**os.environ, "MESH_BOOTSTRAP_TOKEN": gui.BridgeGUIHandler.browser_token}
        subprocess.run(["node","tests/shared_browser.cjs",str(server.server_port),str(sample),model],
                       check=True, timeout=110, cwd=ROOT, env=env)
        session = peer.rpc("thread/read",{"threadId":sid,"includeTurns":False})["thread"]
        assert session["reasoningEffort"]=="medium" and session["model"]==model
        defaults = client.rpc("config/read", {"includeLayers":False})["config"]
        assert defaults["model_reasoning_effort"]=="high" and defaults["model"]==model
        missions = bus.list_missions()
        assert len(missions)==1
        mission = missions[0]
        brief = bus.get_mission(mission["mission_id"])["brief"]
        assert len(brief["attachments"])==1
        assert brief["mounts"]==[{"path":str(project.resolve()),"mode":"RW"}] and '@"' in brief["goal"]
        messages = bus.get_thread(mission["thread_id"])["messages"]
        matched = [m for m in messages if m["evidence"] and m["evidence"][0]["kind"]=="selected"]
        assert len(matched)==1 and matched[0]["delivery_status"]=="withdrawn"


if __name__=="__main__":
    # A short home path keeps the host's local IPC socket within its path limit.
    with tempfile.TemporaryDirectory(dir=Path.home(), prefix="m") as folder:
        run(Path(folder).resolve())
