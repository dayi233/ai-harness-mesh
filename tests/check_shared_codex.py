import sys,os,time,subprocess,tempfile,shutil
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from codex_shared import SharedCodex
import mesh_native as n
with tempfile.TemporaryDirectory(dir=os.path.expanduser("~"),prefix="m") as tmp:
 cfg={"codex_home":tmp,"codex_exe":shutil.which('codex.exe')}
 p=subprocess.Popen([cfg['codex_exe'],"app-server","--listen","unix://"],cwd=tmp,env={**os.environ,"CODEX_HOME":tmp},stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
 try:
  time.sleep(1)
  with SharedCodex(cfg) as a,SharedCodex(cfg) as b:
   t=a.rpc("thread/start",{"cwd":tmp,"sandbox":"read-only","approvalPolicy":"never"})["thread"]["id"]
   assert t in b.loaded()
   s=n._codex(b,t,None)
   print("before",s["current"])
   for origin,other in [(a,b),(b,a)]:
    row=next(r for r in s["models"] if r["model"]!=s["current"]["model"] and "low" in r["levels"] and "high" in r["levels"])
    s=n._codex(origin,t,{"previous":s["current"],"field":"model","value":row["model"]})
    print("model",s["current"])
    assert n._codex(other,t,None)["current"]==s["current"]
   for origin,other,val in [(a,b,"low"),(b,a,"high")]:
    s=n._codex(origin,t,{"previous":s["current"],"field":"effort","value":val})
    assert n._codex(other,t,None)["current"]["effort"]==val
    print("confirmed",val)
 finally:
  if p.poll()==None:p.terminate();p.wait()
