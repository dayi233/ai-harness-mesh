import threading
import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import bridge_gui as gui
import mesh_native as native
from mesh_host_adapter import ModelAdapter
from bridge_bus import BridgeBus
from setup_bridge import _remove_legacy_mcp


class Hosts(unittest.TestCase):
    def test_upgrade(self):
        block=("- insert:\n    - id: mcp-harness-bridge\n      name: '@deepseek-ai/dsh-mcp-client'\n"
               "      config:\n        serverName: harness_bridge\n# --- END ai-harness-bridge ---\n")
        self.assertEqual(_remove_legacy_mcp("prefix\n"+block+"suffix"),"prefix\nsuffix")
        ambiguous=block.replace("# ---","    - id: other\n# ---")
        self.assertEqual(_remove_legacy_mcp(ambiguous),ambiguous)

    def test_hosts(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(native,"_hosts",{}), patch.object(
                gui,"mesh_agent_token",lambda a:"test-"+a):
            bus=BridgeBus(db_path=str(Path(tmp)/"bus.db"))
            class Handler(gui.BridgeGUIHandler):
                pass
            Handler.bus=bus
            with gui.MeshHTTPServer(("127.0.0.1",0),Handler) as server, ThreadPoolExecutor() as pool:
                threading.Thread(target=server.serve_forever,daemon=True).start()
                try:
                    for aid in "antigravity codex dsh claude-code cursor opencode ds-bot vscode codebuddy codebuddy-pro gemini-cli windsurf cline roo-code trae zed kimi-code qwen-code".split():
                        if aid not in bus.registered_agent_ids():
                            bus.register_agent(agent_id=aid,display_name=aid)
                        state={"current":{"model":"one","effort":"low"},"sessions":{},
                               "models":[{"model":m,"levels":["low","high"]} for m in ("one","two")]}
                        def apply(sid,old,target):
                            self.assertEqual(state["current"],old)
                            state["current"]=target
                        host=ModelAdapter(aid,server.server_port,"test-"+aid,lambda:state,apply)
                        host.tick()
                        for key,value in (("model","two"),("effort","high")):
                            prev=native.sync(bus,aid,None)["current"]
                            future=pool.submit(native.sync,bus,aid,None,dict(previous=prev,field=key,value=value))
                            for _ in range(15):
                                if host.tick():break
                            self.assertEqual(future.result()["current"][key],value)
                        state["current"]={"model":"one","effort":"low"}
                        host.tick()
                        self.assertEqual(native.sync(bus,aid,None)["current"],state["current"])
                        with self.assertRaises(ValueError):
                            native.sync(bus,aid,None,dict(previous=prev,field="model",value="one"))
                        with patch.object(gui,"agent_auto_sync_enabled",return_value=True), patch.object(
                                gui,"resolve_safe_workspace_dir",return_value=tmp):
                            msg=bus.send_message(sender="user",recipient=aid,kind="handoff",
                                subject="simulate "+aid,body="Calculate 2+3 for "+aid,authorization_source="offline test")
                            def respond(sid,message,emit):
                                emit("2+3")
                                return "5"
                            self.assertTrue(host.deliver(lambda m:"native-"+aid,respond))
                            self.assertEqual(bus.find_reply(msg["message_id"])["body"],"5")
                            host.guidance(msg["thread_id"],"native-"+aid,"Check result for "+aid)
                            self.assertFalse(host.deliver(None,None))
                    self.assertEqual(len(native.live_hosts()),18)
                finally:
                    server.shutdown()
