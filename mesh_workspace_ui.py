"""Mission folder picker and compact workspace controls for the existing desktop UI."""
import sys
import threading

_picker = threading.Lock()


def pick_folder(language=None):
    """Open a local picker only on user action. Pasting a path also works without Tk."""
    if sys.platform != "win32":
        raise ValueError("当前系统请粘贴已有目录的绝对路径")
    if not _picker.acquire(blocking=False):
        raise ValueError("已有目录选择窗口，请先完成选择")
    try:
        import tkinter as tk
        from tkinter import filedialog
        window = tk.Tk()
        try:
            window.withdraw()
            window.attributes("-topmost", True)
            return filedialog.askdirectory(title="Choose a working folder for this mission" if language == "en" else "选择本次任务的工作目录", mustexist=True, parent=window) or ""
        finally:
            window.destroy()
    except Exception as error:
        raise ValueError("无法启动系统选择器，请粘贴已有目录的绝对路径") from error
    finally:
        _picker.release()


WORKSPACE_UI = r"""
function draftMounts(){
  return S.newMission.mounts || (S.newMission.mounts=[]);
}
function renderMountEditor(){
  const rows=draftMounts();
  const hasWrite=rows.some(r=>r.mode==="RW");
  return '<div class="field-box full"><div style="display:flex;flex-wrap:wrap;align-items:center;gap:9px">'+
    '<button type="button" class="btn sm" data-folder="add">' + uiLabel("＋ 挂载目录") + '</button>'+
    '<small>' + uiLabel("仅本任务 · ")+(rows.length?uiCount(rows.length," 个目录","folder"):uiLabel("默认只读"))+
    (hasWrite?uiLabel(" · RW 需手动签发"):'')+'</small></div>'+
    rows.map((r,i)=>'<div class="kv-item" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">'+
       '<span class="mono" style="flex:1 1 180px;overflow-wrap:anywhere">'+esc(r.path)+'</span>'+
       '<button type="button" class="mini-pill '+(r.mode==="RW"?"on":"")+'" data-folder="mode" data-i="'+i+
       '" aria-label="' + uiLabel("切换目录权限 ")+esc(r.path)+'">'+(r.mode==="RO"?uiLabel("RO 只读"):uiLabel("RW 候选"))+'</button>'+
       '<button class="micro-act" data-folder="goal" data-i="'+i+'">' + uiLabel("@ 引用") + '</button>'+
       '<button class="micro-act" data-folder="remove" data-i="'+i+'">' + uiLabel("移除") + '</button></div>').join("")+
       (rows.length?'<small>' + uiLabel("目录路径将随任务发给成员。RW 只作为候选，在章程中分别授权；宿主实际读写能力由客户端决定。") + '</small>':'')+'</div>';
}
function mountRef(el,row){
  if(!el||!row)return;
  const ref='@"'+row.path+'" ';
  el.focus();
  el.setRangeText(ref,el.selectionStart??el.value.length,el.selectionEnd??el.value.length,"end");
  el.dispatchEvent(new Event("input",{bubbles:true}));
}
function currentMounts(){
  const m=activeMissionDetail?.mission;
  return S.mode==="mission"&&m?.mission_id===S.missionId ? m.brief?.mounts||[] : [];
}
function showMountRefs(){
  const rows=currentMounts(),mid=S.missionId;
  if(!rows.length)return;
  const d=meshDialog(uiLabel("引用本任务目录"),rows.map((r,i)=>
    '<button class="btn" style="height:auto;text-align:left;white-space:normal;overflow-wrap:anywhere" data-ref="'+i+'">'+esc(r.mode+" · "+r.path)+'</button>'
    ).join("")+'<button class="micro-act" data-close>' + uiLabel("关闭") + '</button>');
  d.onclick=e=>{
    const b=e.target.closest("button"); if(!b)return;
    d.close();
    if(b.dataset.ref!==undefined && S.missionId===mid && S.mode==='mission')mountRef(meshId("composerInput"),rows[Number(b.dataset.ref)]);
  };
}
function editMount(){
  const d=meshDialog(uiLabel("挂载本机目录"),
    '<label for="mountPath">' + uiLabel("已有目录的绝对路径") + '</label><input class="modern-input" id="mountPath" autocomplete="off" placeholder="' + uiLabel("粘贴完整路径，或点击浏览") + '">'+
    '<small>' + uiLabel("仅添加路径引用，不上传文件。首次加入为 RO 只读，切换为 RW 后仍需手动授权。目录不能重叠。") + '</small>'+
    '<span role="alert" style="color:var(--danger);overflow-wrap:anywhere"></span>'+
    '<div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn" data-browse>' + uiLabel("浏览…") + '</button><button class="btn" data-close>' + uiLabel("取消") + '</button><button class="btn primary" data-add>' + uiLabel("添加只读目录") + '</button></div>');
  const input=d.querySelector("input"),warning=d.querySelector("[role=alert]"),add=d.querySelector("[data-add]");
  const browse=d.querySelector("[data-browse]");
  d.querySelector("[data-close]").onclick=()=>d.close();
  browse.onclick=async()=>{
    browse.disabled=true; warning.textContent="";
    try{
      const res=await meshPost("/api/workspace/pick",{language:uiLanguage});
      if(res.path)input.value=res.path;
    }catch(err){warning.textContent=uiNotice(err.message);}
    finally{browse.disabled=false;}
  };
  input.onkeydown=e=>{if(e.key==="Enter"&&!e.isComposing){e.preventDefault();add.click();}};
  add.onclick=async()=>{
    const path=input.value.trim().replace(/^"(.*)"$/,"$1");
    if(!path){warning.textContent=uiLabel("请输入一个目录");return;}
    add.disabled=true;warning.textContent="";
    const draft=S.newMission;
    try{
      const result=await meshPost("/api/workspace/validate",{mounts:[...draftMounts(),{path,mode:"RO"}]});
      if(d.open && draft===S.newMission){
        draft.mounts=result.mounts;
        d.close();renderUI(true);
      }
    }catch(err){warning.textContent=uiNotice(err.message);}
    finally{add.disabled=false;}
  };
  input.focus();
}
function charterMounts(m,idx){
  const rows=(m.brief?.mounts||[]).filter(x=>x.mode==="RW");
  if(!rows.length)return "";
  return '<div style="display:flex;flex-wrap:wrap;gap:5px">'+rows.map((r,i)=>
    '<button type="button" class="mini-pill" style="overflow-wrap:anywhere;white-space:normal" data-folder="grant" data-member="'+idx+'" data-i="'+i+'">＋ '+esc(r.path)+'</button>').join("")+'</div>';
}
document.addEventListener("click",e=>{
  const b=e.target.closest("[data-folder]"); if(!b)return;
  const op=b.dataset.folder,i=Number(b.dataset.i);
  if(op==="reference")return showMountRefs();
  if(op==="grant"){
    const row=currentMounts().filter(x=>x.mode==="RW")[i];
    const mem=getCharterDraft(activeMissionDetail).members[Number(b.dataset.member)];
    if(!row||!mem)return;
    mem.paths=[...new Set([...mem.paths.split(/\r?\n/).map(x=>x.trim()).filter(Boolean),row.path])].join("\n");
    renderUI(true);return;
  }
  if(S.mode!=="new_mission")return;
  if(op==="add")return editMount();
  const rows=draftMounts(),row=rows[i];
  if(!row)return;
  if(op==="goal")return mountRef(document.querySelector('[data-bind="nm"][data-key="goal"]'),row);
  if(op==="mode")row.mode=row.mode==="RO"?"RW":"RO";
  if(op==="remove"){
    const ref='@"'+row.path+'"';
    for(const key of ["goal","scope","accept"])S.newMission[key]=(S.newMission[key]||"").split(ref).join("");
    rows.splice(i,1);
  }
  renderUI(true);
});
"""
