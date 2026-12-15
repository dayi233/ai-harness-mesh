"""Small controls embedded in the existing console, no third-party scripts."""
CONTROLS = r"""
const draftFiles = new Map();
let addingFiles = false;
const meshId = id => document.getElementById(id);

async function meshPost(path, payload) {
  const r = await fetch(path, {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload)});
  const out = await r.json();
  if (!r.ok) throw Error(out.error || uiLabel("请求失败"));
  return out;
}

function meshDialog(title, body) {
  const dialog = document.createElement("dialog");
  dialog.className = "surface-card";
  dialog.style.cssText = "margin:auto;width:min(460px,92vw);max-height:86vh;overflow:auto;color:var(--text-1);background:var(--surface-sunken);padding:22px";
  dialog.innerHTML = '<strong>'+esc(title)+'</strong><div style="display:grid;gap:12px;margin-top:16px">'+body+'</div>';
  document.body.append(dialog);
  dialog.onclose = () => dialog.remove();
  dialog.showModal();
  return dialog;
}

let sharedTarget="", sharedSessions=[], sharedMessage="";
function sharedPicker(){
  return '<div style="padding:8px 12px 0;display:flex;flex-wrap:wrap;gap:6px">'+
    '<select class="modern-input" id="sharedTarget" style="flex:1;min-width:150px" aria-label="' + uiLabel("Codex 同步范围") + '">'+
    '<option value="">' + uiLabel("默认设置 · 新会话") + '</option>'+sharedSessions.map(x=>
      '<option value="shared:'+esc(x.id)+'" '+(sharedTarget==="shared:"+x.id?"selected":"")+'>'+esc(x.name)+'</option>').join("")+
    '</select><button type="button" class="micro-act" id="sharedScan">' + uiLabel("连接共享会话") + '</button>'+
    (sharedMessage?'<small style="flex-basis:100%;color:var(--text-3)">'+esc(uiNotice(sharedMessage))+'</small>':'')+'</div>';
}
document.addEventListener("click",async e=>{
  if(e.target.id!=="sharedScan")return;
  e.target.disabled=true;
  try{
    const result=await meshPost("/api/codex/shared-sessions",{});
    sharedSessions=result.sessions;
    if(!sharedSessions.some(x=>"shared:"+x.id===sharedTarget))sharedTarget="";
    sharedMessage=sharedSessions.length?"请选择同一服务中要联动的会话。不会自动追踪前台窗口。":"共享服务中没有已加载会话。";
  }catch(err){sharedMessage=err.message;}
  finally{e.target.disabled=false;renderUI(true);}
});
function readinessBadge(agentId){
  const r=overviewData.readiness?.[agentId];
  if(!r) return "";
  const cls={ready:"ok",busy:"accent",sync_only:"warn",starting:"warn",needs_attention:"err",unknown:""}[r.state]||"";
  return '<span class="pill-badge '+cls+'" data-readiness="'+esc(r.state)+'" title="'+esc(uiNotice(r.reason))+'">'+esc(uiLabel(r.label))+'</span>';
}
function integrationNote(agent,busy){
  const id=agent.agent_id;
  const support={
    codex:uiLabel("原生会话 · 默认或已连接会话"),
    dsh:uiLabel("原生会话 · Web 流式插件"),
    antigravity:uiLabel("原生会话 · 指定派发模型"),
    "claude-code":uiLabel("部分适配 · 只读 CLI"),
    opencode:uiLabel("部分适配 · 默认模型"),
    "ds-bot":uiLabel("待验证 · Cordis 插件")
  }[id] || (overviewData.model_hosts?.includes(id) ? uiLabel("宿主适配器") : uiLabel("MCP · 需客户端收发"));
  const check=overviewData.plugin_checks?.[id];
  const r=overviewData.readiness?.[id];
  const active=agentSyncListening(id);
  const state=overviewData.agent_auto_sync?.[id];
  const live=r ? "" : (agent.connected ? state&&!state.listening?uiLabel("同步已关"):active?uiLabel("近期监听在线"):state?uiLabel("等待监听心跳"):uiLabel("待端内确认") : "");
  // 1.6.0: Hide DSH plugin update button when plugin check is ok; surface repair action when warning/missing/unknown.
  const update=agent.connected && check && check.status!=="ok";
  const hint=check && (check.status!=="ok" || (agent.connected && !r));
  const warnReason=r && r.state!=="ready" && r.state!=="busy" ? r.reason : "";
  const button=update?'<button class="micro-act" data-act="toggle-integration" data-target="'+esc(id)+'" data-connect="1" '+
    (busy?'disabled':'')+'>'+(id==="dsh"?uiLabel("更新 DSH 插件"):id==="codex"?uiLabel("更新 Codex 接入"):uiLabel("更新反重力插件"))+'</button>':"";
  return '<div class="adapter-note" data-adapter="'+esc(id)+'">'+readinessBadge(id)+'<span>'+esc(support)+'</span>'+
    (live?'<span style="color:var(--'+(active?"ok":"text-3")+')">'+esc(live)+'</span>':"")+
    (warnReason?'<span style="flex:1 1 70%;color:var(--'+(r.state==="needs_attention"?"danger":"warn")+')">'+esc(uiNotice(warnReason))+'</span>':"")+
    (hint?'<span data-plugin="'+esc(check.status)+'" style="flex:1 1 70%;color:var(--'+
      (check.status==="ok"?"text-3":"warn")+')">'+esc(uiPluginNote(check.detail))+'</span>':"")+button+'</div>';
}

const nativeViews=new Map();
function nativeKey(agent,thread){return JSON.stringify([agent,thread||""]);}
function runtimeRow(agent,title="",thread=""){
  const live=overviewData?.model_hosts?.includes(agent);
  if(!live && !["codex","claude-code","dsh","ds-bot","opencode"].includes(agent)) return "";
  if(!live && ["claude-code","opencode"].includes(agent)) thread="";
  const key=nativeKey(agent,thread);
  const view=nativeViews.get(key)||{};
  const models=view.models||[], current=view.current||{};
  const chosen=models.find(m=>m.model===current.model);
  const disabled=view.saving || !models.length;
  const choices=(rows,value)=>rows.map(([v,name])=>'<option value="'+esc(v)+'" '+(v===value?'selected':'')+'>'+esc(name)+'</option>').join("");
  const modelOptions=models.map(m=>[m.model,m.name||m.model]);
  if(!chosen) modelOptions.unshift(["",current.model||uiLabel("等待客户端")]);
  const levels=chosen?.levels||[];
  const effortOptions=levels.map(l=>[l,l]);
  if(!levels.includes(current.effort))effortOptions.unshift(["",current.effort||chosen?.defaultEffort||uiLabel("默认")]);
  const scopeTag=view.scope_label?uiLabel(view.scope_label):"";
  const verifyTag=view.verification_label?(" · "+uiLabel(view.verification_label)):"";
  const label=view.dynamic?uiLabel("宿主当前会话"):agent==="opencode"&&!live?uiLabel("用户配置 · 仅列出已声明模型"):thread.startsWith("shared:")?uiLabel("共享会话 · ")+thread.slice(-8):scopeTag?(scopeTag+verifyTag):(thread?uiLabel("当前会话"):uiLabel("客户端默认 · 不代表已打开的输入框"));
  const mismatch=view.trace?.mismatch?'<small style="flex-basis:100%;color:var(--warn)">'+esc(uiLabel("模型不一致提示")+' · '+(view.trace.mismatch_note||""))+'</small>':"";
  const note=view.saving?uiLabel("正在写入并核对…"):view.error||(!models.length?uiLabel("等待客户端目录"):label);
  return '<div class="runtime-row" data-runtime="'+esc(agent)+'" data-thread="'+esc(thread)+'">'+
    (title?'<strong>'+esc(title)+'</strong>':'')+
    '<label>' + uiLabel("模型") + '<select title="'+esc(chosen?.name||current.model||"")+'" data-option="model" '+(disabled?"disabled":"")+'>'+choices(modelOptions,chosen?current.model:"")+'</select></label>'+
    '<label>' + uiLabel("推理强度") + '<select data-option="effort" '+(disabled||!levels.length?"disabled":"")+'>'+
    (levels.length?choices(effortOptions,current.effort||""):'<option>'+esc(current.effort||'—')+'</option>')+'</select></label>'+
    '<small style="flex-basis:100%;overflow-wrap:anywhere">'+esc(uiNotice(note))+'</small>'+mismatch+'</div>';
}
function syncRuntimeComposer(){
  const slot=meshId("runtimeComposer");
  const tid=S.mode==="mission"?activeMissionDetail?.mission?.thread_id:S.threadId;
  const html=runtimeRow(meshId("recipientSelect").value,"",tid||"");
  if(slot._html!==html){slot.innerHTML=html;slot._html=html;}
  slot.hidden=!html;
}
function paintNative(key){
  for(const row of document.querySelectorAll("[data-runtime]")){
    const {runtime,thread}=row.dataset;
    if(nativeKey(runtime,thread)!==key) continue;
    const html=runtimeRow(runtime,row.querySelector("strong")?.textContent||"",thread);
    if(row.parentElement.id==="runtimeComposer")row.parentElement._html=html;
    row.outerHTML=html;
  }
}
async function readNative(agent,thread,change){
  const key=nativeKey(agent,thread);
  const view=nativeViews.get(key)||{};
  if(!change && (view.loading || Date.now()<view.next))return;
  if(view.saving)return;
  nativeViews.set(key,view);
  const revision=view.rev=(view.rev||0)+1;
  view.loading=true;
  if(change){view.saving=true;paintNative(key);}
  const before=JSON.stringify([view.models,view.current,view.error]);
  try{
    const result=await meshPost("/api/native-models",{agent,thread,change});
    if(view.rev!==revision)return;
    Object.assign(view,{host:false,dynamic:false},result,{error:""});
    if(change)toast(uiLabel("已回读确认 · ")+(thread||view.dynamic?uiLabel("当前会话"):uiLabel("客户端默认设置")));
  }catch(e){
    if(view.rev!==revision)return;
    view.error=e.message.slice(0,120);
    if(change)toast(view.error,true);
    if(!change) view.models=[];
  }finally{
    if(view.rev===revision){
      view.loading=false;view.saving=false;
      view.next=Date.now()+(change&&view.error?0:view.error?8000:3000);
      if(change||before!==JSON.stringify([view.models,view.current,view.error]))paintNative(key);
    }
  }
}
document.addEventListener("change",async e=>{
  if(!e.target.matches("[data-agy-model]"))return;
  const previous=overviewData.agy_model.model;
  let model=e.target.value;
  if(model==="*")model=prompt(uiLabel("输入反重力支持的完整模型 ID（包括强度后缀）"),previous);
  if(model===null || model.trim()===previous){e.target.value=previous;return;}
  try{
    const state=await meshPost("/api/agy-model",{previous,model:model.trim()});
    if(state.model!==model.trim())throw Error(uiLabel("派发设置未保存"));
    toast(uiLabel("下次派发生效，实际模型见回执"));
    await refresh(true);
  }catch(err){e.target.value=previous;toast(err.message,true);}
});
function updateCatalog(){
  if(document.hidden)return;
  for(const row of document.querySelectorAll("[data-runtime]")){
    if(row.closest('#settingsDrawer[aria-hidden="true"],.hidden') || !row.getClientRects().length)continue;
    const {runtime,thread}=row.dataset;
    if(overviewData.model_hosts?.includes(runtime)||overviewData.discovered_agents?.some(a=>a.agent_id===runtime && (a.detected||a.connected)))
      readNative(runtime,thread);
  }
}
document.addEventListener("change",e=>{
  if(e.target.id==="sharedTarget"){
    sharedTarget=e.target.value;
    nativeViews.delete(nativeKey("codex",sharedTarget));
    renderUI(true);return;
  }
  if(e.target.id==="recipientSelect"){syncRuntimeComposer();updateCatalog();return;}
  const sel=e.target,row=sel.closest("[data-runtime]");
  if(!row || !sel.dataset.option || !sel.value)return;
  const {runtime,thread}=row.dataset;
  const previous=nativeViews.get(nativeKey(runtime,thread))?.current;
  if(previous)readNative(runtime,thread,{previous,host:!!nativeViews.get(nativeKey(runtime,thread)).host,field:sel.dataset.option,value:sel.value});
});
function fileKey() {
  return S.mode === "new_mission" ? "new" : S.mode === "mission" ? "mission:"+S.missionId : "thread:"+S.threadId;
}
function filePayload(key) {
  return (draftFiles.get(key)||[]).map(({name,data,selected})=>({name,data,selected}));
}
function chips(key) {
  return (draftFiles.get(key)||[]).map((f,i)=>
    '<span class="mini-pill" style="display:inline-flex;gap:6px;align-items:center;max-width:100%">'+
    (f.thumb?'<img height="32" width="40" style="object-fit:contain" src="'+esc(f.thumb)+'">':'')+
    '<span style="overflow:hidden;text-overflow:ellipsis">'+esc(f.name)+'</span>'+
    (f.names?'<button class="micro-act" data-act="zip-select" data-val="'+i+'">'+(f.selected.length?uiLabel("已选 ")+f.selected.length:uiLabel("整包"))+'</button>':'')+
    '<button class="micro-act" aria-label="' + uiLabel("移除附件") + '" data-act="file-remove" data-val="'+i+'">×</button></span>').join("");
}
function drawFiles(){
  if(S.mode==="new_mission") renderUI(true);
  else meshId("meshChips").innerHTML=chips(fileKey());
}
function chooseZip(f){
  const d=meshDialog(f.name,'<small>' + uiLabel("勾选后只解压所选文件。不勾选则传递 ZIP 原文件路径。") + '</small>'+
    '<div style="max-height:45vh;overflow:auto">'+f.names.map((n,i)=>
      '<label style="display:block;overflow-wrap:anywhere"><input type="checkbox" value="'+i+'" '+(f.selected.includes(n)?"checked":"")+'> '+esc(n)+'</label>').join("")+
    '</div><button class="btn primary">' + uiLabel("应用选择") + '</button>');
  d.querySelector("button").onclick=()=>{
    f.selected=Array.from(d.querySelectorAll("input:checked"),x=>f.names[Number(x.value)]);
    d.close();drawFiles();
  };
}
function forgetFiles(key){
  for(const f of draftFiles.get(key)||[]) if(f.thumb) URL.revokeObjectURL(f.thumb);
  draftFiles.delete(key);
}
async function addFiles(list){
  const key=fileKey();
  if(S.submitting || meshId("sendMsgBtn").disabled) return toast(uiLabel("正在发送，请稍候"),true);
  if(addingFiles) return toast(uiLabel("正在读取附件"),true);
  addingFiles=true;
  try {
    const files=draftFiles.get(key)||[];
    for(const file of Array.from(list)){
      if(files.length>=6 || files.reduce((n,x)=>n+x.size,0)+file.size>12582912 || !file.size)
        throw Error(uiLabel("最多 6 个非空附件，合计 12 MiB"));
      if(/\.(rar|7z)$/i.test(file.name)) throw Error(uiLabel("请先转换为 ZIP"));
      const data=await new Promise((resolve,reject)=>{
        const reader=new FileReader();
        reader.onload=()=>resolve(reader.result.split(",")[1]);
        reader.onerror=()=>reject(Error(uiLabel("文件读取失败")));
        reader.readAsDataURL(file);
      });
      const f={name:file.name,size:file.size,data,selected:[]};
      if(/\.zip$/i.test(f.name)) f.names=(await meshPost("/api/zip-preview",{data})).names;
      if(/^image\/(png|jpeg|webp)$/.test(file.type)) f.thumb=URL.createObjectURL(file);
      files.push(f);draftFiles.set(key,files);
      if(key===fileKey()) drawFiles();
    }
    if(key===fileKey() && files.at(-1)?.names) chooseZip(files.at(-1));
  } catch(e){toast(e.message,true);}
  finally {addingFiles=false;}
}
document.addEventListener("paste",e=>{
  if(e.target.closest?.('#composerInput,[data-key="goal"]') && e.clipboardData.files.length){
    e.preventDefault();addFiles(e.clipboardData.files);
  }
});
for(const type of ["dragover","drop"]) document.addEventListener(type,e=>{
  if(!e.dataTransfer.types.includes("Files")) return;
  e.preventDefault();
  if(type==="drop" && !document.querySelector("dialog[open]") &&
      (S.mode==="new_mission" || !meshId("composerDock").classList.contains("hidden"))) addFiles(e.dataTransfer.files);
});
"""

