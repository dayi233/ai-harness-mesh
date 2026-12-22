"""Start a real DSH Web host against a local fake provider in a disposable profile."""
import sys,os,threading,tempfile,subprocess,time,json,shutil
from contextlib import ExitStack
from unittest.mock import patch
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
sys.path.insert(0,str(Path.cwd()))
home=Path.home()
packages=Path(os.environ.get('QA_DSH_MODULES',home/'.dsh/profiles/node_modules'))
node=shutil.which("node")
Path("build").mkdir(exist_ok=True)
scratch=tempfile.TemporaryDirectory(prefix='mesh-real-',dir='build')
tmp=Path(scratch.name).resolve()
web=tmp/'profiles/web'
web.mkdir(parents=True)
team = "--team" in sys.argv
if team:
 if not (os.environ.get("CODEX_EXE") or shutil.which("codex.exe" if os.name=="nt" else "codex")):
  raise RuntimeError("--team requires Codex")
 for name in list(os.environ):
  if name.upper().startswith(("OPENAI_", "AZURE_OPENAI_", "CODEX_")) and name!="CODEX_EXE":
   del os.environ[name]
 os.environ.update(CODEX_HOME=str(tmp/"codex"),NO_PROXY="127.0.0.1,localhost")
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
write_probe={}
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
   if getattr(self.server,"observe",None):
    self.server.observe(req.get("messages",[]))
  print("local provider", "title" if title else "turn", req.get("model"), "effort", effort, flush=True)
  self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
  chunks=[({"role":"assistant","content":"Mesh test "},None),({"content":"accepted"},None),({},"stop")]
  if not title and write_probe.get("folder") and not write_probe.get("sent"):
   tools=[t["function"]["name"] for t in req.get("tools",[]) if "function" in t]
   editor = next((n for n in ("write", "str_replace_editor") if n in tools), None)
   print("worktree editor",editor,flush=True)
   write_probe["sent"]=True
   if editor:
    filename=str(write_probe["folder"]/write_probe.get("marker","mesh-dsh-ok.txt"))
    args=({"file_path":filename,"content":"DSH OK\n"} if editor=="write"
          else {"command":"create","path":filename,"file_text":"DSH OK\n"})
    call={"index":0,"id":"call_mesh_fixture","type":"function","function":{"name":editor,"arguments":json.dumps(args)}}
    chunks=[({"role":"assistant","tool_calls":[call]},None),({},"tool_calls")]
  for delta,reason in chunks:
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
p=subprocess.Popen(cmd,cwd=cwd,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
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
extras = ExitStack()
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
 if "--worktree" in sys.argv or team:
  from bridge_missions import approve_charter, mission_control
  from mesh_recovery import snapshot_directory, verify_write_delivery
  from mesh_worktree import provision_member_worktree,dispatch_member_worktree,list_mission_worktrees,adopt_worktree,rollback_worktree
  repo = tmp/"git repo"
  area = repo/"member"
  area.mkdir(parents=True)
  (area/"base.txt").write_text("baseline\n",encoding="utf-8")
  for args in (["init"],["add","."],["-c","user.name=Mesh QA","-c","user.email=test@example.invalid","-c","commit.gpgsign=false","commit","-m","baseline"]):
   subprocess.run(["git","-C",str(repo),*args],capture_output=True,check=True,timeout=25)
  ro = tmp/"reference"
  ro.mkdir()
  (ro/"keep.txt").write_text("read only", encoding="utf-8")
  before = snapshot_directory(ro)
  if team:
   from check_codex_worktree import start_local_client
   import codex_appserver_bridge as cb
   profile = tmp/"codex"
   profile.mkdir(exist_ok=True)
   local = start_local_client(extras, profile)
   with patch.object(cb.CodexAppServerBridge,"_load_enabled_default",return_value=False):
    listener = cb.CodexAppServerBridge(str(bus.db_path))
   listener._enabled = True
   extras.callback(listener.shutdown)
  m=bus.create_mission(title="Local worktree",brief={"goal":"Review the fixture. Write the marker only after separate authorization.",
      "workdir":str(repo),"mounts":[{"path":str(repo),"mode":"RW"},{"path":str(ro),"mode":"RO"}]},
      participants=["dsh","codex"] if team else ["dsh"])
  mid,tid=m["mission_id"],m["thread_id"]
  start_proposals(bus,mid)
  if team:
   listener.poll_once(bus)
  assert wait(lambda:collect_phase_messages(bus,m)["mission"]["status"]=="proposals_ready",36)
  initial_sid=bus.get_peer_session(tid,"dsh")["native_session_id"]
  members=[{"agent":"dsh","role":"Write marker","allowed_write_paths":[str(area)]}]
  if team:
   codex_sid=bus.get_peer_session(tid,"codex")["native_session_id"]
   start_peer_reviews(bus,mid)
   listener.poll_once(bus)
   assert wait(lambda:collect_phase_messages(bus,m)["mission"]["status"]=="ready_to_approve",36)
   assert len(bus.list_jobs(mid))==4 and all(j["status"]=="completed" for j in bus.list_jobs(mid))
   assert bus.get_peer_session(tid,"codex")["native_session_id"]==codex_sid
   assert bus.get_peer_session(tid,"dsh")["native_session_id"]==initial_sid
   assert local.calls==2
   members.append({"agent":"codex","role":"Review only","allowed_write_paths":[]})
   print("Real Codex and DSH Web proposal and review on two original sessions PASS",flush=True)
  approve_charter(bus,mid,lead="dsh",members=members)
  wt=provision_member_worktree(bus,mid,"dsh")
  assert not bus.fetch_inbox("dsh",thread_id=tid,direct_only=True)
  folder=Path(wt["worktree_path"])/"member"
  write_probe["folder"]=folder
  sent=dispatch_member_worktree(bus,mid,"dsh",worktree_id=wt["worktree_id"])
  rid=sent["message_id"]
  assert wait(lambda:bus.find_reply(rid) or bus.find_delivery_failure(rid,"dsh"),55), "No worktree response"
  failure=bus.find_delivery_failure(rid,"dsh")
  assert not failure,(failure or {}).get("body")
  ps=bus.get_peer_session(tid,"dsh")
  assert ps["native_session_id"]!=initial_sid and Path(ps["workdir"])==folder
  marker="mesh-dsh-ok.txt"
  assert not (area/marker).exists()
  assert (folder/marker).is_file() and (folder/marker).read_text().strip()=="DSH OK", "Host did not create the expected file"
  preview=list_mission_worktrees(bus,mid,include_diff=True)["worktrees"][0]
  assert preview["can_adopt"],preview["out_of_scope_files"]
  assert adopt_worktree(bus,mid,"dsh",preview_id=preview["preview_id"])["ok"]
  assert (area/marker).read_text().strip()=="DSH OK"
  assert verify_write_delivery(ro_roots=[ro],rw_roots=[area],ro_snapshots={str(ro.resolve()):before},
       expected_files=[{"path":str(area/marker),"contains":"DSH OK"}])["ok"]
  if team:
   detail = collect_phase_messages(bus,bus.get_mission(mid))
   assert detail["receipt_id"] and detail["mission"]["status"]=="executing"
   result = mission_control(bus,mid,"resolve",receipt=detail["receipt_id"])
   assert result["mission"]["status"]=="resolved" and local.calls==2
   print("Final receipt, disk verification, human resolution and read-only check PASS",flush=True)
  assert rollback_worktree(bus,mid,"dsh")["ok"] and not (area/marker).exists()
  print("DSH isolated write, explicit adoption and rollback PASS",flush=True)
  if team:
   from mesh_orchestrator import compute_mission_metrics, tick_orchestrator
   write_probe.clear()
   sessions=set()
   for mode,parts,count in (("single",["dsh"],2),("quick_review",["dsh","codex"],3),
                            ("full_team",["dsh","codex"],5)):
    fixture="STM32 · 对照串口日志复核采样周期。10 ms 和 20 ms 两种说法冲突，只列证据和验证步骤，禁止写入。"
    roles={"dsh":"核对串口日志与时间戳","codex":"独立复核证据与反例"}
    t0=time.monotonic()
    prior=(len(requests),local.calls)
    sample=bus.create_mission(title="STM32 timing",participants=parts,
       brief={"goal":fixture,"scope":"Synthetic log: t=0,10,20,30 ms",
              "roles":{k:roles[k] for k in parts},"workdir":str(repo)})
    cmdid,ctid=sample["mission_id"],sample["thread_id"]
    bus.save_mission_policy(cmdid,workflow_mode=mode,auto_advance=True,include_review=mode=="full_team",preferred_lead="dsh")
    start_proposals(bus,cmdid)
    def phase_ready(expected):
     if "codex" in parts:listener.poll_once(bus)
     assert wait(lambda:collect_phase_messages(bus,bus.get_mission(cmdid))["mission"]["status"]==expected,60)
    phase_ready("proposals_ready")
    if mode=="full_team":
     assert tick_orchestrator(bus,mission_id=cmdid)[0]["action"]=="started_review"
     phase_ready("ready_to_approve")
    assert tick_orchestrator(bus,mission_id=cmdid)[0]["action"]=="approved_charter"
    def receipt():
     return collect_phase_messages(bus,bus.get_mission(cmdid))["receipt_id"]
    assert wait(receipt,50),"Missing explicit handoff reply"
    info=compute_mission_metrics(bus,cmdid)
    assert info["total_jobs"]==info["phase_requests"]==count-1 and info["handoffs"]==1
    assert info["estimated_cost"]==info["token_usage"]=="unknown"
    assert tick_orchestrator(bus,mission_id=cmdid)==[] and bus.get_mission(cmdid)["status"]=="executing"
    for participant in parts:
     session=bus.get_peer_session(ctid,participant)["native_session_id"]
     assert session and session not in sessions
     sessions.add(session)
    sent=len(requests)-prior[0]+local.calls-prior[1]
    assert sent==count,(mode,sent,count)
    assert mission_control(bus,cmdid,"resolve",receipt=receipt())["mission"]["status"]=="resolved"
    print("WORKFLOW",json.dumps({"mode":mode,"agents":parts,"phase_requests":info["phase_requests"],
      "handoffs":info["handoffs"],"local_model_calls":sent,"seconds":round(time.monotonic()-t0,2),
      "cost":info["estimated_cost"],"tokens":info["token_usage"]}),flush=True)
   from mesh_directives import member_dispatch, send, withdraw, annotate
   import base64, io, zipfile
   inbox={"codex":[],"dsh":[]}
   started_turn,release=threading.Event(),threading.Event()
   def observe_delivery(a,inputs):
    prompt=json.dumps(inputs)
    inbox[a].append(dict(initial="JOINT_FIRST_123" in prompt, image="iVBOR" in prompt,
       path="fixture-source.png" in prompt, excerpt="UART_LOG_23" in prompt,
       selected="2-selected" in prompt, removed="SHOULD_NOT_BE_SENT" in prompt,
       again="JOINT_SECOND_456" in prompt))
    if a=="dsh" and len(inbox[a])==1:
     started_turn.set()
     assert release.wait(30)
   mock.observe=lambda rows:observe_delivery("dsh",rows)
   local.observe=lambda rows:observe_delivery("codex",rows)
   both=["codex","dsh"]
   test=bus.create_mission(title="Team delivery",participants=both,brief={"goal":"Read only","workdir":str(repo)})
   cid,ctid=test["mission_id"],test["thread_id"]
   def hold(member, paused):
    ans=member_dispatch(bus,cid,dict(member=member,paused=paused,team=both,previous=bus.held_members(ctid)))
    assert ans["scope"]=="future_pickups" and not ans["native_pause_confirmed"]
    return ans
   def replies(packet):
    listener.poll_once(bus)
    return all(bus.find_reply(row["message_id"]) for row in packet["deliveries"])
   archive=io.BytesIO()
   with zipfile.ZipFile(archive,"w") as z:
    z.writestr("one.txt","only the selected entry")
    z.writestr("two.txt","exclude")
   files=[dict(name="fixture-source.png",data="iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAKklEQVR4nO3NQQkAAAgEsLN/MbtYwhQ+hMH+y3SdikAgEAgEAoFAIPgSLB/90FskLWttAAAAAElFTkSuQmCC"),
          dict(name="timing.log",inline=True,data=base64.b64encode(b"UART_LOG_23").decode()),
          dict(name="input.zip",selected=["one.txt"],data=base64.b64encode(archive.getvalue()).decode())]
   group=dict(recipient="broadcast",team=both,thread_id=ctid)
   assert set(hold("*",True)["changed"])==set(both)
   initial=send(bus,dict(group,body="JOINT_FIRST_123",files=files))
   assert initial["count"]==2 and all(not bus.fetch_inbox(a,thread_id=ctid,direct_only=True,available_only=True) for a in both)
   assert hold("dsh",False)["held_members"]==["codex"]
   assert started_turn.wait(30)
   try:
    hold("*",True)
    cancelled=send(bus,dict(recipient="selected",recipients=["dsh"],team=both,thread_id=ctid,body="SHOULD_NOT_BE_SENT"))
    assert withdraw(bus,dict(thread_id=ctid,message_id=cancelled["message"]["message_id"]))["ok"]
    second=send(bus,dict(group,body="JOINT_SECOND_456"))
    assert not inbox["codex"] and not replies(initial)
   finally:release.set()
   assert wait(lambda:bus.find_reply(initial["deliveries"][1]["message_id"]),30)
   assert len(inbox["dsh"])==1
   assert hold(["codex"],False)["changed"]==["codex"]
   assert wait(lambda:replies(initial),45)
   assert not bus.find_reply(second["deliveries"][1]["message_id"])
   initial_ids={a:bus.get_peer_session(ctid,a)["native_session_id"] for a in both}
   assert hold("*",False)["changed"]==["dsh"]
   assert not hold("*",False)["changed"]
   assert wait(lambda:replies(second),50)
   detail=annotate(bus,bus.get_thread(ctid))
   assert sum(m.get("directive_stage")=="replied" for m in detail["messages"])==4
   for a,rows in inbox.items():
    assert len(rows)==2 and not any(r["removed"] for r in rows),(a,rows)
    first=rows[0]
    assert first["initial"] and first["path"] and first["excerpt"] and first["selected"],(a,rows)
    assert first["image"]==(a=="codex") and not first["again"] and rows[1]["again"],(a,rows)
    assert bus.get_peer_session(ctid,a)["native_session_id"]==initial_ids[a]
   print("PASS Codex + DSH Web: mixed image/path, ZIP selection, log, queued guidance, hold one/all, withdraw and resume once",flush=True)
   assert not subprocess.check_output(["git","-C",str(repo),"status","--porcelain"])
   assert snapshot_directory(ro)==before
   if "--duo" in sys.argv:
    from parallel_clients import run
    run(bus,tmp,ro,before,listener,local,mock,write_probe,wait)
finally:
 extras.close()
 if p.poll() is None:p.terminate();p.wait(timeout=6)
 server.shutdown();mock.shutdown()
 server.server_close();mock.server_close()
 log_thread.join(timeout=5)
 # Windows may release the last SQLite WAL/SHM handle just after host shutdown.
 # Retry only the same TemporaryDirectory, never silence a persistent failure.
 for delay in (0.1,0.3,0.8,1.5,None):
  try:
   scratch.cleanup()
   break
  except OSError as exc:
   if delay is None or getattr(exc,"winerror",None) not in (5,32,145):raise
   time.sleep(delay)
