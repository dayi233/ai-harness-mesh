"""Start a real DSH Web host against a local fake provider in a disposable profile."""
import sys,os,threading,tempfile,subprocess,time,json,shutil
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
sys.path.insert(0,str(Path.cwd()))
home=Path.home()
packages=home/'.dsh/profiles/node_modules'
node=shutil.which("node")
Path("build").mkdir(exist_ok=True)
scratch=tempfile.TemporaryDirectory(prefix='mesh-real-',dir='build')
tmp=Path(scratch.name).resolve()
web=tmp/'profiles/web'
web.mkdir(parents=True)
os.environ.update(AI_BRIDGE_STATE_DIR=str(tmp/'state'),DSH_HOME=str(tmp),AI_BRIDGE_DB=str(tmp/'test.db'),AI_BRIDGE_WORKSPACE_DIR=str(tmp/"ws"))
import bridge_gui as g,setup_bridge,mesh_native
from bridge_bus import BridgeBus
from bridge_missions import start_proposals,start_peer_reviews,collect_phase_messages
bus=BridgeBus(db_path=str(tmp/'test.db'))
g.BridgeGUIHandler.bus=bus
server=g.MeshHTTPServer(('127.0.0.1',0),g.BridgeGUIHandler)
os.environ["AI_BRIDGE_PORT"]=str(server.server_port)
threading.Thread(target=server.serve_forever,daemon=True).start()
observed=[]
requests=[]
class Model(BaseHTTPRequestHandler):
 def handle_one_request(self):
  # Node can open speculative connections and close them on host shutdown.
  self.raw_requestline=b""
  try:super().handle_one_request()
  except (ConnectionResetError,ConnectionAbortedError):
   if self.raw_requestline:raise
   self.close_connection=True
 def log_message(self,*a):pass
 def do_POST(self):
  req=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
  title=any("Generate the session title" in str(m.get("content")) for m in req.get("messages",[]))
  observed.append(req.get("model"))
  effort=req.get("reasoning_effort") or (req.get("reasoning") or {}).get("effort")
  if not title:
   requests.append((req.get("model"),effort))
  print("local provider", "title" if title else "turn", req.get("model"), "effort", effort, flush=True)
  self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
  for delta,reason in [({"role":"assistant","content":"Mesh test "},None),({"content":"accepted"},None),({},"stop")]:
   obj={"id":"chatcmpl-test","object":"chat.completion.chunk","created":int(time.time()),"model":req.get("model"),"choices":[{"index":0,"delta":delta,"finish_reason":reason}]}
   self.wfile.write(("data: "+json.dumps(obj)+"\n\n").encode())
  self.wfile.write(b'data: [DONE]\n\n')
mock=ThreadingHTTPServer(('127.0.0.1',0),Model)
threading.Thread(target=mock.serve_forever,daemon=True).start()
(web/'cordis.yml').write_text("[]\n")
(web/'package.json').write_text(json.dumps({"name":"dsh-profile-web","private":True,"dsh":{"profile":{"bundles":["@deepseek-ai/dsh-base","@deepseek-ai/dsh-web-app"],"patchReload":"live"}}}))
(web/'cordis.patch.yml').write_text(f"""- id: agent-default-model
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
        baseURL: http://127.0.0.1:{mock.server_port}/v1
        models:
          - id: mesh-test
            reasoningEfforts:
              low: low
              high: high
          - id: mesh-second
            reasoningEfforts:
              low: low
              high: high
""")
print(tmp.name,flush=True)
print('mounted',setup_bridge.install_dsh_integration()['connected'],flush=True)
entry=packages/'@deepseek-ai/dsh/lib/bin.js'
env={k:v for k,v in os.environ.items() if not any(w in k.upper() for w in ('KEY','TOKEN','SECRET','PROXY','CREDENTIAL','PASSWORD'))}
env.update(MESH_LOCAL_TEST='placeholder',USERPROFILE=str(tmp),HOME=str(tmp),APPDATA=str(tmp/'roaming'),LOCALAPPDATA=str(tmp/'local'))
cmd=[node,str(entry),'web','--no-open','--port','0']
cwd=tmp
if "dev" in sys.argv:
 cmd=[node,'--import','tsx/esm','apps/cli/src/bin.ts','web','--no-open','--port','0']
 cwd=os.environ["MESH_DSH_DEV_ROOT"]
p=subprocess.Popen(cmd,cwd=cwd,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
def drain():
 with (tmp/'run.log').open("wb") as f:
  for l in p.stdout:
   f.write(l);f.flush()
log_thread=threading.Thread(target=drain,daemon=True)
log_thread.start()
def wait(check,timeout=90):
 t=time.monotonic()
 while p.poll() is None and time.monotonic()-t<timeout:
  if check():return True
  time.sleep(.3)
 return False
started = time.monotonic()
try:
 if not wait(lambda:'dsh' in mesh_native._hosts):
  print('no model report, exit=',p.poll(),'presence',len(bus.list_presence()))
  sys.exit(1)
 state=mesh_native._cordis('dsh',None,None)
 print("connected",state["current"],len(state["models"]),"startup_seconds",round(time.monotonic()-started,2),flush=True)
 assert 'mesh-local' in state['current']['model']
 from bridge_config import save_agent_auto_sync
 save_agent_auto_sync("dsh",False)
 m=bus.create_mission(title="offline",brief={"goal":"reply with test only","workdir":str(tmp)},participants=["dsh"])
 for start,ready in [(start_proposals,"proposals_ready"),(start_peer_reviews,"ready_to_approve")]:
  start(bus,m["mission_id"])
  if start==start_proposals:
   time.sleep(2.5)
   assert bus.list_jobs(m["mission_id"])[0]["status"]=="awaiting_reply" and not bus.get_peer_session(m["thread_id"],"dsh")
   print("paused OK",flush=True)
   save_agent_auto_sync("dsh",True)
  ok=wait(lambda:collect_phase_messages(bus,m)["mission"]["status"]==ready,18)
  print(ready,ok,[j["status"] for j in bus.list_jobs(m["mission_id"])],flush=True)
  assert ok
  sid=bus.get_peer_session(m["thread_id"],"dsh")["native_session_id"]
  if start==start_proposals:
   assert observed and set(observed)=={"mesh-test"}
   first_count=len(observed)
   first_sid=sid
   assert wait(lambda:mesh_native._hosts["dsh"][1].get("sessions",{}).get(sid),8)
   live=mesh_native._cordis("dsh",sid,None)
   second=next(r["model"] for r in live["models"] if "mesh-second" in r["model"])
   live=mesh_native._cordis("dsh",sid,{"field":"model","value":second,"previous":live["current"]})
   print("session change",mesh_native._cordis("dsh",sid,{"field":"effort","value":"high","previous":live["current"]})["current"],flush=True)
 assert sid==first_sid and set(observed[first_count:])=={"mesh-second"},observed
 print("same session confirmed",flush=True)
 state=mesh_native._cordis("dsh",None,{"field":"model","value":second,"previous":state["current"]})
 current=mesh_native._cordis("dsh",None,{"field":"effort","value":"high","previous":state["current"]})["current"]
 print("default change",current, flush=True)
 assert current=={"model":second,"effort":"high"}
 fresh=bus.create_mission(title="new default",brief={"goal":"reply test only","workdir":str(tmp)},participants=["dsh"])
 start_proposals(bus,fresh["mission_id"])
 assert wait(lambda:collect_phase_messages(bus,fresh)["mission"]["status"]=="proposals_ready",36)
 assert bus.get_peer_session(fresh["thread_id"],"dsh")["native_session_id"]!=first_sid
 assert requests==[("mesh-test","low"),("mesh-second","high"),("mesh-second","high")],requests
 print("new session uses the updated default",flush=True)
finally:
 if p.poll() is None:p.terminate();p.wait(timeout=6)
 server.shutdown();mock.shutdown()
 server.server_close();mock.server_close()
 log_thread.join(timeout=5)
 scratch.cleanup()
