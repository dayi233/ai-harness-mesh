"""Small controls embedded in the existing console, no third-party scripts."""
CONTROLS = r"""
const draftFiles = new Map();
let addingFiles = false;
const meshId = id => document.getElementById(id);

async function meshPost(path, payload) {
  const r = await fetch(path, {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload)});
  let out = {};
  try { out = await r.json(); } catch (_) { out = { ok: false, error: "HTTP " + r.status }; }
  if (r.status===409 && out.queue_confirmation && !payload.queue_if_sync_only) {
    const promptMsg = out.error ? (uiNotice(out.error) + "\n" + uiLabel("仍要入箱等待人工领取吗？")) : uiLabel("反重力仅同步，无法主动接单。仍要入箱等待人工领取吗？");
    if (confirm(promptMsg)) {
      return meshPost(path,{...payload,queue_if_sync_only:true});
    }
  }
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

function botPanel() {
  const link=overviewData.bot_chat;
  return '<div class="setting-row"><div class="setting-info"><strong>'+uiLabel("DS Bot 专用对话")+'</strong><span>'+
    (link?esc(link.name):uiLabel("连接本机外部 API，沿用所选 Bot 的原有对话"))+'</span></div>'+
    (link?'<button class="mini-pill" data-act="bot-open">'+uiLabel("进入对话")+'</button>'+
      '<button class="mini-pill" data-act="bot-drop" '+(link.busy?"disabled":"")+'>'+uiLabel("断开")+'</button>':
      '<button class="mini-pill" data-act="bot-connect">'+uiLabel("连接 Bot")+'</button>')+'</div>';
}
async function botOpen(link) {
  S.settingsOpen=false;S.mode="thread";S.threadId=link.thread_id;S.agentFilter="all";
  S.highlightMsgId=null;lastMainHash="";lastDrawerHash="";activeThreadDetail=null;syncComposerBar();
  await refresh("bottom");
}
function botConnect() {
  const dialog=meshDialog(uiLabel("连接本机 DS Bot"),
    '<p>'+uiLabel("先在 DS Bot 开启本机外部 API。令牌仅需读取与消息权限，只在本次连接中使用。")+'</p>'+
    '<label>'+uiLabel("本机端口")+' · 127.0.0.1<input id="botPort" class="modern-input" type="number" min="1" max="65535" value="'+esc(overviewData.bot_port||17830)+'"></label>'+
    '<label>'+uiLabel("临时令牌")+'<input id="botKey" class="modern-input" type="password" autocomplete="off"></label>'+
    '<select id="botChoice" class="modern-input" hidden aria-label="'+uiLabel("选择 Bot")+'"></select>'+
    '<label id="botWarning" hidden><input id="botConsent" type="checkbox"> '+uiLabel("确认使用该 Bot 的现有对话及工具权限。只发送本窗口内的新文字消息。")+'</label>'+
    '<div style="display:flex;gap:8px"><button id="botBack" class="mini-pill">'+uiLabel("取消")+'</button>'+
    '<button id="botNext" class="mini-pill on">'+uiLabel("读取可用 Bot")+'</button></div>'+
    '<div id="botErr" role="alert" style="color:var(--danger)"></div>');
  const port=meshId("botPort"), secret=meshId("botKey"), select=meshId("botChoice"), next=meshId("botNext"), accept=meshId("botConsent");
  const reset=()=>{select.hidden=true;meshId("botWarning").hidden=true;accept.checked=false;next.textContent=uiLabel("读取可用 Bot");};
  port.oninput=reset;secret.oninput=reset;
  select.onchange=()=>{accept.checked=false;};
  meshId("botBack").onclick=()=>dialog.close();
  dialog.addEventListener("close",()=>{secret.value="";});
  next.onclick=async()=>{
    const listing=select.hidden;
    next.disabled=port.disabled=secret.disabled=select.disabled=true;
    meshId("botErr").textContent="";
    try{
      const data=await meshPost("/api/ds-bot/chat",{action:listing?"list":"connect",port:Number(port.value),
        token:secret.value.trim(),bot:select.value,accept_host_permissions:accept.checked});
      if(listing){
        if(!data.bots.length)throw Error(uiLabel("没有已授权的公开 Bot"));
        select.replaceChildren(...data.bots.map(b=>new Option(b.name+" · "+b.id.slice(-6),b.id)));
        select.hidden=false;meshId("botWarning").hidden=false;next.textContent=uiLabel("连接 Bot");
      }else{
        secret.value="";dialog.close();await botOpen(data.chat);
      }
    }catch(err){if(dialog.open)meshId("botErr").textContent=uiNotice(err.message);}
    finally{next.disabled=port.disabled=secret.disabled=select.disabled=false;}
  };
}

let sharedTarget="", sharedSessions=[], sharedMessage="";
const sharedTabKey="mesh.explicitCodexSession";
try {
  const saved=sessionStorage.getItem(sharedTabKey);
  // Only restore an explicitly selected ID, within this tab. The backend checks
  // that the session is still loaded before allowing any read or write.
  if (saved && /^shared:[\w-]{1,120}$/.test(saved)) sharedTarget=saved;
} catch (_) {}
const expandedAdapters = new Set();
document.addEventListener("toggle", e=>{
  const item=e.target;
  if (!item.isConnected || !item.matches("details[data-adapter-options]")) return;
  const key=item.dataset.adapterOptions;
  if(item.open) expandedAdapters.add(key);
  else expandedAdapters.delete(key);
},true);
function sharedPicker(){
  return '<div style="padding:8px 12px 0;display:flex;flex-wrap:wrap;gap:6px">'+
    '<select class="modern-input" id="sharedTarget" style="flex:1;min-width:150px" aria-label="' + uiLabel("Codex 同步范围") + '">'+
    '<option value="">' + uiLabel("默认设置 · 新会话") + '</option>'+
    (sharedTarget && !sharedSessions.some(x=>"shared:"+x.id===sharedTarget)?
      '<option selected value="'+esc(sharedTarget)+'">'+uiLabel("共享会话 · ")+esc(sharedTarget.slice(-8))+'</option>':"")+
    sharedSessions.map(x=>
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
    if(sharedTarget && !sharedSessions.some(x=>"shared:"+x.id===sharedTarget)){
      const key=nativeKey("codex",sharedTarget);
      nativeViews.delete(key);
      sharedMessage=uiLabel("原共享会话已不可用，请选择会话或明确切回默认设置");
    } else sharedMessage=sharedSessions.length?"请选择同一服务中要联动的会话。不会自动追踪前台窗口。":"共享服务中没有已加载会话。";
  }catch(err){sharedMessage=err.message;}
  finally{e.target.disabled=false;renderUI(true);}
});
function readinessBadge(agentId){
  const r=overviewData.readiness?.[agentId];
  if(!r) return "";
  const cls={ready:"ok",busy:"accent",sync_only:"warn",starting:"warn",needs_attention:"err",unknown:""}[r.state]||"";
  return '<span class="pill-badge '+cls+'" data-readiness="'+esc(r.state)+'" title="'+esc(uiNotice(r.reason))+'">'+esc(uiLabel(r.label))+'</span>';
}
function dshProfileNotes(check){
  if(!Array.isArray(check?.profiles))return "";
  const labels={ok:"配置匹配",unlinked:"未核实",warning:"需要处理",unknown:"无法读取"};
  const summary=check.profiles.map(row=>{
    const name=row.profile==="custom"?uiLabel("自定义配置档"):row.profile;
    return name+" · "+uiLabel(labels[row.status]||"未核实")+(row.detail?" ("+uiLabel(row.detail)+")":"");
  });
  return '<div data-dsh-profiles style="color:var(--text-3);overflow-wrap:anywhere">'+esc(summary.join(" / "))+'</div>';
}
function integrationNote(agent,busy){
  const id=agent.agent_id;
  const support={
    codex:uiLabel("原生会话 · 默认或已连接会话"),
    dsh:uiLabel("原生会话 · Web 流式插件"),
    antigravity:uiLabel("原生会话 · 指定派发模型"),
    "claude-code":uiLabel("部分适配 · 只读 CLI"),
    opencode:uiLabel("部分适配 · 默认模型与只读 CLI"),
    "ds-bot":uiLabel("部分适配 · Cordis 文字会话")
  }[id] || (overviewData.model_hosts?.includes(id) ? uiLabel("宿主适配器") : uiLabel("MCP · 需客户端收发"));
  const check=overviewData.plugin_checks?.[id];
  const r=overviewData.readiness?.[id];
  const active=agentSyncListening(id);
  const state=overviewData.agent_auto_sync?.[id];
  const mcp=r?.telemetry?.mcp;
  const recent=seconds=>Number.isFinite(seconds)&&seconds>=0&&seconds<=180;
  const contact=recent(mcp?.tools_listed_seconds_ago)?uiLabel("近期已读取 MCP 工具"):recent(mcp?.initialized_seconds_ago)?uiLabel("近期已发起 MCP 握手"):
    id==="claude-code"?uiLabel("未见近期 MCP 握手，可在项目目录运行 claude mcp list 核对目录信任和服务状态。只读接单单独判断。"):
    id==="gemini-cli"?uiLabel("未见近期 MCP 握手。可在项目目录运行 gemini mcp list 核对目录信任和服务状态。"):"";
  const live=r ? "" : (agent.connected ? state&&!state.listening?uiLabel("同步已关"):active?uiLabel("近期监听在线"):state?uiLabel("等待监听心跳"):uiLabel("待端内确认") : "");
  // 1.6.0: Hide DSH plugin update button when plugin check is ok; surface repair action when warning/missing/unknown.
  const update=agent.connected && check && check.status!=="ok";
  const hint=check && (check.status!=="ok" || (agent.connected && !r));
  const warnReason=r && r.state!=="ready" && r.state!=="busy" ? r.reason : "";
  const button=update?'<button class="micro-act" data-act="toggle-integration" data-target="'+esc(id)+'" data-connect="1" '+
    (busy?'disabled':'')+'>'+(id==="dsh"?uiLabel("更新 DSH 插件"):id==="codex"?uiLabel("更新 Codex 接入"):uiLabel("更新反重力插件"))+'</button>':"";
  return '<div class="adapter-note" data-adapter="'+esc(id)+'">'+readinessBadge(id)+'<span>'+esc(support)+'</span>'+
    (contact&&agent.connected?'<span>'+esc(contact)+'</span>':"")+
    (live?'<span style="color:var(--'+(active?"ok":"text-3")+')">'+esc(live)+'</span>':"")+
    (warnReason?'<span style="flex:1 1 70%;color:var(--'+(r.state==="needs_attention"?"danger":"warn")+')">'+esc(uiNotice(warnReason))+'</span>':"")+
    (hint?'<span data-plugin="'+esc(check.status)+'" style="flex:1 1 70%;color:var(--'+
      (check.status==="ok"?"text-3":"warn")+')">'+esc(uiPluginNote(check.detail))+'</span>':"")+button+'</div>';
}

const nativeViews=new Map();
function nativeKey(agent,thread){return JSON.stringify([agent,thread||""]);}
function runtimeRow(agent,title="",thread="",includeAgy=false){
  if(includeAgy && agent==="antigravity" && overviewData?.agy_model){
    const agy=overviewData.agy_model;
    const scopeLine=agy.cli_linked
      ? uiLabel("联动 CLI 默认模型，桌面仅按次派发")
      : (uiLabel("仅本次及后续派发指定") + " · " + uiLabel("桌面默认值未联动"));
    const traceLine=agy.trace?.actual
      ? '<small style="flex-basis:100%;overflow-wrap:anywhere">' + uiLabel(agy.last_origin==="desktop"?"桌面会话最近执行":"Mesh 派发最近执行") + ' · ' + esc(agy.trace.actual) + (agy.trace.actual_effort ? ' · ' + esc(agy.trace.actual_effort) : '') + '</small>'
      : "";
    return '<div class="runtime-row" data-agy-composer="1">' +
      agyModelSelectHTML(agy, true) +
      '<small style="flex-basis:100%;overflow-wrap:anywhere">' + esc(scopeLine) + '</small>' +
      traceLine +
    '</div>';
  }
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
  if(view.effort_scope==="dispatch"||!levels.includes(current.effort))effortOptions.unshift(["",view.effort_scope==="dispatch"?uiLabel("默认"):current.effort||chosen?.defaultEffort||uiLabel("默认")]);
  if(view.variant_missing)effortOptions.unshift(["!invalid",uiLabel("强度已失效")]);
  const scopeTag=view.scope_label?uiLabel(view.scope_label):"";
  const verifyTag=view.verification_label?(" · "+uiLabel(view.verification_label)):"";
  const label=view.dynamic?uiLabel("宿主当前会话"):agent==="opencode"&&!live?(view.variant_missing?uiLabel("派发强度已失效，请重新选择"):uiLabel("用户默认模型 · 强度仅用于 Mesh 派发")):thread.startsWith("shared:")?uiLabel("共享会话 · ")+thread.slice(-8):scopeTag?(scopeTag+verifyTag):(thread?uiLabel("当前会话"):uiLabel("客户端默认 · 不代表已打开的输入框"));
  const trace=view.trace||{}, previous=view.last_turn;
  const source=previous?({
    session_ack:uiLabel("上次会话确认"),session_selection:uiLabel("上次会话选项"),
    turn_report:uiLabel("上轮执行回报"),host_reply:uiLabel("上轮宿主回报")
  }[previous.source]||uiLabel("上轮未回报")):"";
  const readback=previous?'<small style="flex-basis:100%;overflow-wrap:anywhere">'+esc([source,previous.actual_model,previous.actual_effort].filter(Boolean).join(" · "))+'</small>':"";
  const reasons=[];
  if(trace.execution_mismatch) reasons.push(uiLabel("宿主回报与该轮所选模型或推理强度不一致"));
  if(trace.host_drift) reasons.push(uiLabel("下轮宿主设置与此前选择不一致"));
  const mismatch=trace.mismatch?'<small style="flex-basis:100%;color:var(--warn)">'+esc(uiLabel("模型不一致提示")+' · '+reasons.join(' · '))+'</small>':"";
  const note=view.saving?uiLabel("正在写入并核对…"):view.error||(!models.length?uiLabel("等待客户端目录"):label);
  return '<div class="runtime-row" data-runtime="'+esc(agent)+'" data-thread="'+esc(thread)+'">'+
    (title?'<strong>'+esc(title)+'</strong>':'')+
    '<label>' + uiLabel("模型") + '<select title="'+esc(chosen?.name||current.model||"")+'" data-option="model" '+(disabled?"disabled":"")+'>'+choices(modelOptions,chosen?current.model:"")+'</select></label>'+
    '<label>' + uiLabel("推理强度") + '<select data-option="effort" '+(disabled||(!view.variant_missing&&!levels.length)?"disabled":"")+'>'+
    (levels.length||view.variant_missing?choices(effortOptions,view.variant_missing?"!invalid":current.effort||""):'<option>'+esc(current.effort||'—')+'</option>')+'</select></label>'+
    '<small style="flex-basis:100%;overflow-wrap:anywhere">'+esc(uiNotice(note))+'</small>'+readback+mismatch+'</div>';
}
function syncRuntimeComposer(){
  const slot=meshId("runtimeComposer");
  const tid=S.mode==="mission"?activeMissionDetail?.mission?.thread_id:S.threadId;
  const html=currentDialogue()?.thread?.metadata?.ds_bot_chat?"":runtimeRow(meshId("recipientSelect").value,"",tid||"",true);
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
  const before=JSON.stringify([view.models,view.current,view.error,view.trace,view.last_turn]);
  try{
    const result=await meshPost("/api/native-models",{agent,thread,change});
    if(view.rev!==revision)return;
    Object.assign(view,{host:false,dynamic:false,trace:null,variant_missing:false,scope_label:"",
      verification_label:"",effort_scope:"",reason:""},result,{error:result.available===false?result.reason:""});
    if(change)toast(uiLabel("已回读确认 · ")+(thread||view.dynamic?uiLabel("当前会话"):uiLabel("客户端默认设置")));
  }catch(e){
    if(view.rev!==revision)return;
    view.error=e.message.slice(0,120);
    if(change)toast(view.error,true);
    // Do not leave settings from the previous session selectable after a
    // disconnect, a rejected update or a failed readback.
    Object.assign(view,{models:[],current:null,trace:null,variant_missing:false,host:false,dynamic:false});
  }finally{
    if(view.rev===revision){
      view.loading=false;view.saving=false;
      view.next=Date.now()+(change&&view.error?0:view.error?8000:3000);
      if(change||before!==JSON.stringify([view.models,view.current,view.error,view.trace,view.last_turn]))paintNative(key);
    }
  }
}
document.addEventListener("change",async e=>{
  if(!e.target.matches("[data-agy-model],[data-agy-effort]"))return;
  const previous=overviewData.agy_model.model;
  let model=e.target.value;
  if(model==="*")model=prompt(uiLabel("输入反重力支持的完整模型 ID（包括强度后缀）"),previous);
  if(model===null || model.trim()===previous){e.target.value=previous;return;}
  try{
    const state=await meshPost("/api/agy-model",{previous,linked:!!overviewData.agy_model.cli_linked,
      catalog_revision:overviewData.agy_model.catalog_revision,model:model.trim()});
    if(state.model!==model.trim())throw Error(uiLabel("派发设置未保存"));
    toast(uiLabel(state.cli_setting_written?"已回读 CLI 设置，实际模型见下轮回执":"下次派发生效，实际模型见回执"));
    await refresh(true);
  }catch(err){e.target.value=previous;toast(err.message,true);await refresh(true);}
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
    sharedMessage="";
    try {
      if(sharedTarget) sessionStorage.setItem(sharedTabKey,sharedTarget);
      else sessionStorage.removeItem(sharedTabKey);
    } catch (_) {}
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
const draftRefs=new Map();
const canEmbed=f=>/\.(txt|md|mdx|log|rst|csv|tsv|json|jsonl|toml|ya?ml|xml|html|css|sql|pyi?|[jt]sx?|vue|go|java|cs|rs|rb|swift|sh|ps1|c|cpp|cc|hpp|h|s|ino|lean|diff|patch|tex|ini|conf|properties|kt|dart|lua|r|php|m|v|sv|asm)$/i.test(f.name);
function previewMaterial(title,text,action,accept){
  const d=meshDialog(title,
    '<div class="muted">'+uiLabel("正文会进入会话记录并发给接收方。请先检查隐私、凭据和无关指令。清理附件不删除记录。")+'</div>'+
    '<pre style="max-height:36vh;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;user-select:text">'+esc(text)+'</pre>'+
    '<div style="display:flex;gap:8px"><button class="btn primary" data-confirm-ref>'+action+'</button>'+
    '<button class="btn" data-close-ref>'+uiLabel("取消")+'</button></div>');
  d.querySelector("[data-close-ref]").onclick=()=>d.close();
  d.querySelector("[data-confirm-ref]").onclick=()=>{d.close();accept();};
}
async function attachMaterial(action,val){
  if(sendingDirective||S.submitting||addingFiles)return;
  const key=fileKey(),files=draftFiles.get(key)||[];
  try{
    if(action==="file-vision"){
      const f=files[Number(val)];
      if(f){f.pathOnly=!f.pathOnly;drawFiles();}
      return;
    }
    if(action==="file-inline"){
      const f=files[Number(val)];
      if(!f)return;
      if(f.inline){f.inline=false;delete f.excerpt;delete f.textBytes;drawFiles();return;}
      let pages;
      if(/\.pdf$/i.test(f.name)){
        pages=prompt(uiLabel("选择 PDF 文字页，最多 12 页，如 1-3,5。扫描件不支持文字提取。"),"1");
        if(pages===null)return;
        pages=pages.replace(/\s/g,"").replace(/，/g,",");
      }
      const data=await meshPost("/api/text-preview",{name:f.name,data:f.data,pages});
      if(key!==fileKey()||!files.includes(f))return;
      if(files.reduce((n,x)=>n+(x.inline?(x.textBytes||x.size):0),0)+data.bytes>32768)
        throw Error(uiLabel("随正文发送的文本合计限 32 KiB，请先摘录"));
      previewMaterial(f.name,data.text,uiLabel(data.excerpt?"只发送提取文字":"随正文发送"),()=>{
        if(key===fileKey()&&files.includes(f)){
          f.inline=true;f.textBytes=data.bytes;f.excerpt=data.excerpt;drawFiles();
        }
      });
      return;
    }
    if(action==="drop-ref"){draftRefs.delete(key);drawFiles();return;}
    const d=currentDialogue();
    if(!d?.thread||meshId("composerInput").disabled)return;
    const reference=action==="quote-mission"?{kind:"mission",id:d.mission?.mission_id}:{kind:"message",id:val};
    const data=await meshPost("/api/reference/preview",{thread_id:d.thread.thread_id,reference});
    if(key!==fileKey())return;
    previewMaterial(data.label,data.text,uiLabel("引用到输入框"),()=>{
      if(key===fileKey()){
        draftRefs.set(key,data);
        drawFiles();meshId("composerInput").focus();
      }
    });
  }catch(err){toast(uiNotice(err.message),true);}
}
function inputRouteNote(m){
  if(!m.input_modes?.length||m.delivery_status==="withdrawn")return "";
  const names={inline:uiLabel("已附正文"),native_image:uiLabel("原生接单时尝试传图，需模型支持"),
    selected_path:uiLabel("ZIP 选读目录路径"),path:uiLabel("只传路径")};
  const items=m.input_modes.map(k=>names[k]).filter(Boolean);
  if(m.input_modes.some(k=>k==="path"||k==="selected_path"))items.push(uiLabel("路径不代表文件已读"));
  if(overviewData.readiness?.[m.recipient]?.manual_pickup_required && m.delivery_status==="unread")
    items.push(uiLabel("需端内手动领取，可复制正文接续"));
  return '<small data-input-route style="display:block;overflow-wrap:anywhere;color:var(--text-3)">'+esc(items.join(" · "))+'</small>';
}
function fileDeliveryNote(key,files,selected=null){
  if(!files.length)return "";
  const recipient=meshId("recipientSelect")?.value;
  const detail=key==="new"?null:currentDialogue();
  const team=selected||(key==="new"?(S.newMission?.parts||[]):["broadcast","selected"].includes(recipient)?(detail?.mission?selectedTeam(detail.mission):[]):[recipient]);
  const isImage=f=>!!f.thumb||/\.(png|jpe?g|webp)$/i.test(f.name);
  const image=files.some(f=>!f.pathOnly&&isImage(f));
  const selectedZip=files.some(f=>f.selected?.length&&/\.zip$/i.test(f.name));
  const path=files.some(f=>f.pathOnly||(!f.inline&&!isImage(f)&&!f.selected?.length));
  const inline=files.some(f=>f.inline);
  const groups=team.filter(Boolean);
  return (groups.length?groups:[""]).map(id=>{
    const notes=[];
    const bot=!!detail?.thread?.metadata?.ds_bot_chat;
    if(bot)notes.push(uiLabel("DS Bot 专用对话目前支持文字，请移除附件"));
    else{
      if(inline)notes.push(uiLabel("已选正文将保留在对话中"));
      if(selectedZip)notes.push(uiLabel("ZIP 选读目录路径"));
      const direct=!!overviewData.image_adapters?.includes(id);
      if(image&&direct){
        const tid=detail?.thread?.thread_id||"";
        const v=nativeViews.get(nativeKey(id,tid));
        const accepts=v&&!v.error&&!v.loading&&Date.now()<v.next?
          v.models?.find(row=>row.model===v.current?.model)?.vision:null;
        notes.push(accepts===true?uiLabel("模型声明支持图片，原生接单时直接传图"):
          accepts===false?uiLabel("当前模型未列出图片输入，请选只传路径或切换模型"):
          uiLabel("原生接单时尝试传图，需模型支持"));
      }
      if(path||(image&&!direct))notes.push(uiLabel("未附正文的文件仅传本机路径，需宿主有权读取"));
      if(overviewData.readiness?.[id]?.manual_pickup_required)notes.push(uiLabel("需端内手动领取，可复制正文接续"));
    }
    return '<small data-input-plan="'+esc(id)+'" style="display:block;width:100%;color:var(--text-3);overflow-wrap:anywhere">'+
      (id?'<b>'+esc(actorOf(id).name)+'</b> · ':"")+esc(notes.join(" · "))+'</small>';
  }).join("");
}
async function cancelLiveTurn(val, btn) {
  const detail = currentDialogue();
  const tid = detail?.thread?.thread_id || detail?.mission?.thread_id;
  if (!tid || !val) return;
  if (!confirm(uiLabel("中止该成员正在进行的本轮推理？已发往模型服务商的请求仍可能产生计费。"))) return;
  btn.disabled = true;
  try {
    const res = await meshPost("/api/thread/" + encodeURIComponent(tid) + "/cancel-turn", { agent_id: val });
    toast(uiNotice(res.billing_warning || res.reason || uiLabel("已发送中止请求")), !res.ok);
  } catch (e) {
    toast(uiNotice(e.message) || uiLabel("中止失败"), true);
  } finally {
    lastMainHash = "";
    await refresh(true);
    if (btn.isConnected) btn.disabled = false;
  }
}
function fileKey() {
  return S.mode === "new_mission" ? "new" : S.mode === "mission" ? "mission:"+S.missionId : "thread:"+S.threadId;
}
function filePayload(key) {
  return (draftFiles.get(key)||[]).map(({name,data,selected,inline,pathOnly,excerpt})=>
    (inline&&excerpt)?excerpt:{name,data,selected,inline:!!inline,pathOnly:!!pathOnly});
}
function chips(key) {
  const files=draftFiles.get(key)||[],ref=draftRefs.get(key);
  const quote=ref?'<button class="mini-pill" data-act="drop-ref" title="'+esc(uiLabel("移除引用"))+'">'+uiLabel("引用")+' · '+esc(ref.label)+' ×</button>':"";
  return quote+files.map((f,i)=>
    '<span class="mini-pill" style="display:inline-flex;gap:6px;align-items:center;max-width:100%">'+
    (f.thumb?'<img height="32" width="40" style="object-fit:contain" src="'+esc(f.thumb)+'">':'')+
    '<span style="overflow:hidden;text-overflow:ellipsis">'+esc(f.name)+'</span>'+
    (/\.(png|jpe?g|webp)$/i.test(f.name)?'<button class="micro-act" data-act="file-vision" aria-pressed="'+(!f.pathOnly)+'" data-val="'+i+'">'+(f.pathOnly?uiLabel("只传路径"):uiLabel("尝试传图"))+'</button>':'')+
    (canEmbed(f)||/\.(pdf|docx)$/i.test(f.name)?'<button class="micro-act" data-act="file-inline" data-val="'+i+'">'+(f.inline?uiLabel("已附正文 · 取消"):uiLabel("预览并附正文"))+'</button>':'')+
    (f.names?'<button class="micro-act" data-act="zip-select" data-val="'+i+'">'+(f.selected.length?uiLabel("已选 ")+f.selected.length:uiLabel("整包"))+'</button>':'')+
    '<button class="micro-act" aria-label="' + uiLabel("移除附件") + '" data-act="file-remove" data-val="'+i+'">×</button></span>').join("")+fileDeliveryNote(key,files);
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
  draftRefs.delete(key);
}
async function addFiles(list){
  const key=fileKey();
  if(key!=="new"&&currentDialogue()?.thread?.metadata?.ds_bot_chat)return toast(uiLabel("DS Bot 专用对话目前支持文字，请移除附件"),true);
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

