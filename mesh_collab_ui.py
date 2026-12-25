"""Modular frontend JS for v1.7.0 workflow depth, presets, evidence/claims, shared ledger, metrics, and attachment cleanup."""
from __future__ import annotations

COLLAB_UI = r"""
/* ==========================================================================
   v1.7.0 Collaboration Depth, Presets, Evidence/Claims, Ledger & Metrics
   ========================================================================== */
const MISSION_PRESET_DEFS = {
  quick_review: { label: "快速复核预设", workflow_mode: "quick_review", includeReview: false, anonymousReview: false, limit: "2000" },
  deep_review:  { label: "深度审查预设", workflow_mode: "full_team",    includeReview: true,  anonymousReview: true,  limit: "" },
  cost_saving:  { label: "节省额度预设", workflow_mode: "quick_review", includeReview: false, anonymousReview: false, limit: "1200" }
};

const CLAIM_STATUS_DEFS = [
  ["pending", "待验证", ""],
  ["verified", "已证实", "ok"],
  ["adopted", "已采纳", "accent"],
  ["rejected", "已驳回", "err"],
  ["unreproducible", "暂不可复现", "warn"]
];

const LEDGER_CAT_DEFS = [
  ["decision", "已决事项"],
  ["disagreement", "分歧点"],
  ["requirement_change", "需求变更"],
  ["assignment", "分工"],
  ["evidence", "证据"],
  ["next_step", "后续步骤"]
];

const collabCache = {
  drafts: new Map(),
  claimsByMission: {},
  ledgerByMission: {},
  metricsByMission: {},
  stagesByMission: {},
  subtasksByMission: {},
  draftClaim: { source_message_id: "", claim_text: "", verification_method: "" },
  draftLedger: { category: "decision", summary: "", source_message_id: "" }
};

function getEffectivePolicy(detail) {
  const m = detail?.mission;
  if (!m) return { workflow_mode: "full_team", preset: "", auto_advance: false, include_review: true, anonymous_review: false, preferred_lead: "antigravity", dispatch_mode: "interactive", paused_reason: "" };
  const p = detail.policy;
  if (p && typeof p === "object") {
    return {
      workflow_mode: p.workflow_mode || "full_team",
      preset: p.preset || "",
      auto_advance: !!p.auto_advance,
      include_review: p.include_review !== false,
      anonymous_review: !!p.anonymous_review,
      preferred_lead: p.preferred_lead || m.lead || "antigravity",
      dispatch_mode: p.dispatch_mode || "interactive",
      paused_reason: p.paused_reason || ""
    };
  }
  const legacy = getMissionPref(m.mission_id);
  return {
    workflow_mode: legacy.includeReview === false ? "quick_review" : "full_team",
    preset: "",
    auto_advance: !!legacy.auto,
    include_review: legacy.includeReview !== false,
    anonymous_review: false,
    preferred_lead: legacy.lead || m.lead || "antigravity",
    dispatch_mode: legacy.dispatchMode || "interactive",
    paused_reason: ""
  };
}

function formatDirectiveStage(m) {
  const map = {
    queued: uiLabel("已排队"),
    held: uiLabel("暂停中 · 可撤回"),
    next_turn: uiLabel("等待后续轮次"),
    claimed: uiLabel("已接收"),
    read_in_progress: uiLabel("已读处理中"),
    replied: uiLabel("已回复"),
    failed: uiLabel("执行失败"),
    withdrawn: uiLabel("已撤回")
  };
  const reports={
    applied_current:uiLabel("成员回报 · 本轮已采用"),
    deferred:uiLabel("成员回报 · 留待后续轮次"),
    not_applied:uiLabel("成员回报 · 未采用")
  };
  return reports[m.directive_effect] || (m.directive_stage==="replied"?
    uiLabel("已回复 · 是否采用未确认"):map[m.directive_stage] || uiLabel("状态未知"));
}

function chooseGuidanceRecipients(team,held,key) {
  return new Promise(resolve=>{
    const dlg=meshDialog(uiLabel("选择接收成员"),
      team.map(id=>'<label class="setting-row"><input type="checkbox" data-select-peer value="'+esc(id)+'">'+
        '<strong>'+esc(actorOf(id).name)+'</strong><small>'+esc(held.includes(id)?uiLabel("已暂停接单"):
        uiLabel(overviewData.readiness?.[id]?.label||"状态未知"))+'</small></label>').join("")+
      '<div data-peer-files></div><p>'+uiLabel("只投递给勾选成员，每个客户端都可能产生费用。")+'</p>'+
      '<div><button class="mini-pill" data-peer-cancel>'+uiLabel("取消")+'</button> '+
      '<button class="mini-pill" data-peer-send disabled>'+uiLabel("确认发送")+'</button></div>');
    const selected=()=>Array.from(dlg.querySelectorAll("[data-select-peer]:checked"),el=>el.value);
    const send=dlg.querySelector("[data-peer-send]");
    dlg.onchange=()=>{
      const peers=selected();
      send.disabled=!peers.length;
      dlg.querySelector("[data-peer-files]").innerHTML=peers.length?fileDeliveryNote(key,filePayload(key),peers):"";
    };
    dlg.querySelector("[data-peer-cancel]").onclick=()=>dlg.close();
    send.onclick=()=>dlg.close("send");
    dlg.addEventListener("close",()=>resolve(dlg.returnValue==="send"?selected():null),{once:true});
  });
}

function memberDispatchDialog(detail) {
  if(!detail?.mission)return;
  const m=detail.mission, team=selectedTeam(m), previous=detail.held_members||[];
  const button=(id,paused)=>'<button class="mini-pill" data-hold-member="'+esc(id)+'" data-paused="'+String(paused)+'">'+
    (paused?uiLabel("暂停接单"):uiLabel("恢复接单"))+'</button>';
  const dlg=meshDialog(uiLabel("接单管理"),
    '<p>'+uiLabel("仅暂停本任务的后续接单。已开始的推理继续运行，排队的补充指令可撤回。")+'</p>'+
    '<div class="setting-row"><strong>'+uiLabel("本次编队")+'</strong>'+
    (previous.length<team.length?button("*",true):"")+(previous.length?button("*",false):"")+'</div>'+
    team.map(id=>'<div class="setting-row"><label><input type="checkbox" data-hold-pick value="'+esc(id)+'"> '+esc(actorOf(id).name)+'</label>'+
      (previous.includes(id)?'<span class="pill-badge warn">'+uiLabel("已暂停接单")+'</span>':"")+
      button(id,!previous.includes(id))+'</div>').join("")+
    '<div><button class="mini-pill" data-hold-member="selected" data-paused="true" disabled>'+uiLabel("暂停勾选成员")+'</button> '+
    '<button class="mini-pill" data-hold-member="selected" data-paused="false" disabled>'+uiLabel("恢复勾选成员")+'</button></div>'+
    '<button class="mini-pill" data-dispatch-close>'+uiLabel("关闭")+'</button>');
  const picked=()=>Array.from(dlg.querySelectorAll("[data-hold-pick]:checked"),el=>el.value);
  dlg.onchange=()=>dlg.querySelectorAll('[data-hold-member="selected"]').forEach(b=>b.disabled=!picked().length);
  dlg.querySelector("[data-dispatch-close]").onclick=()=>dlg.close();
  for(const b of dlg.querySelectorAll("[data-hold-member]"))b.onclick=async()=>{
    for(const t of dlg.querySelectorAll("button"))t.disabled=true;
    try{
      const res=await meshPost("/api/missions/"+encodeURIComponent(m.mission_id)+"/member-dispatch",
        {team,previous,member:b.dataset.holdMember==="selected"?picked():b.dataset.holdMember,paused:b.dataset.paused==="true"});
      if(activeMissionDetail?.mission?.mission_id===m.mission_id)activeMissionDetail.held_members=res.held_members;
      toast((b.dataset.paused==="true"?uiLabel("已暂停接单"):uiLabel("已恢复接单"))+" · "+res.changed.length);
    }catch(err){toast(uiNotice(err.message),true);}
    finally{lastMainHash="";await refresh(true);dlg.close();}
  };
}

function suggestedRoles(nm){
  return Object.fromEntries(nm.parts.filter(a=>typeof nm.roles?.[a]==="string"&&nm.roles[a].trim()).map(a=>[a,nm.roles[a].trim()]));
}
function effortPhase(key) {
  return ({proposal:uiLabel("提案"),review:uiLabel("互评"),handoff:uiLabel("主责汇总")})[key]||"";
}
function stageAdvice(nm) {
  const rows=[];
  for (const a of nm.parts) {
    const plan=nm.effortAdvice?.[a];
    if(!plan) continue;
    const valid=Object.entries(plan.stages).filter(([key,value])=>plan.options.includes(value) &&
      (key!=="review" || (nm.includeReview && nm.workflowMode==="full_team")) &&
      (key!=="handoff" || a===(nm.parts.includes(nm.lead)?nm.lead:nm.parts[0])));
    if(valid.length) rows.push([a,Object.fromEntries(valid)]);
  }
  return Object.fromEntries(rows);
}
function stageChoices(nm,a){
  const p=nm.effortAdvice?.[a];
  if(!p?.options.length)return "";
  const fields=Object.entries(p.stages).filter(([k])=>
      (k!=="review" || (nm.includeReview && nm.workflowMode==="full_team")) &&
      (k!=="handoff" || a===(nm.parts.includes(nm.lead)?nm.lead:nm.parts[0]))).map(([k,current])=>
    '<label class="field-lbl">'+effortPhase(k)+'<select class="modern-input" data-bind="nm-effort" data-member="'+esc(a)+
    '" data-phase="'+esc(k)+'"><option value="">'+uiLabel("沿用当前设置")+'</option>'+
    p.options.map(v=>'<option value="'+esc(v)+'" '+(v===current?'selected':'')+'>'+esc(v)+'</option>').join("")+
    '</select></label>').join("");
  return '<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:6px 0 12px"><small>'+
    uiLabel("强度建议")+'</small>'+fields+'</div>';
}
function renderRoleDraft(nm){
  if(!nm.roles)return "";
  return '<div class="field-box full"><span class="field-lbl">'+uiLabel("建议分工，可编辑。文件权限需另行签发。")+'</span>'+
    nm.parts.map(a=>'<label style="display:flex;gap:8px;align-items:center;margin-top:6px"><span style="min-width:88px">'+
    esc(actorOf(a).name)+'</span><input class="modern-input" maxlength="120" data-bind="nm-role" data-member="'+esc(a)+
    '" value="'+esc(Object.hasOwn(nm.roles,a)?nm.roles[a]:"")+'"></label>'+stageChoices(nm,a)).join("")+
    (nm.parts.some(a=>nm.effortAdvice?.[a]?.options?.length)?'<small>'+uiLabel("只记录在任务书中，实际强度须在客户端确认。")+'</small>':"")+'</div>';
}
async function previewTeam(){
  const nm=S.newMission;
  const draft=()=>JSON.stringify({participants:nm.parts,lead:nm.lead,dispatch:nm.dispatch,preset:nm.preset,
    description:[nm.title,nm.goal,nm.scope,nm.accept].join("\n"),
    write:!!nm.paths?.trim()||draftMounts().some(m=>m.mode==="RW"),
    image:(draftFiles.get("new")||[]).some(f=>!f.pathOnly&&/\.(png|jpe?g|webp)$/i.test(f.name))});
  const signature=draft();
  try{
    const plan=await meshPost("/api/team/suggest",JSON.parse(signature));
    if(nm!==S.newMission||S.mode!=="new_mission"||S.submitting)return;
    const mode=({single:uiLabel("单智能体"),quick_review:uiLabel("快速复核"),full_team:uiLabel("完整编队")})[plan.workflow_mode];
    const d=meshDialog(uiLabel("分工建议"),
      (plan.participants.length?'<strong>'+mode+' · '+uiLabel("提案与互评请求数")+' '+plan.phase_requests+' · '+uiLabel("主责交接")+' '+plan.handoffs+'</strong>':
        '<strong>'+uiLabel("暂无可自动接单的成员，可保留原选择并安排人工接单。")+'</strong>')+
      plan.participants.map(a=>{
        const p=plan.effort_advice?.[a];
        const advice=Object.entries(p?.stages||{}).filter(([,v])=>v).map(([k,v])=>effortPhase(k)+" "+esc(v)).join(" · ");
        return '<div><b>'+esc(actorOf(a).name)+'</b> · '+esc(uiLabel(plan.roles[a]))+
          (p?'<br><small>'+(advice?advice+' · ':"")+esc(uiLabel(p.reason))+'</small>':"")+'</div>';
      }).join("")+
      (plan.excluded.length?'<small>'+uiLabel("需手动确认接单")+' · '+esc(plan.excluded.map(a=>actorOf(a).name).join(", "))+'</small>':"")+
      plan.warnings.map(w=>'<small style="color:var(--warn)">'+esc(uiLabel(w))+'</small>').join("")+
      '<small>'+uiLabel("按已选成员的接单状态和任务需求估算，不含重试、工具调用和执行阶段。用量及费用未知。")+'</small>'+
      '<div style="display:flex;gap:8px;flex-wrap:wrap">'+(plan.participants.length?
      '<button class="btn primary" data-apply-team>'+uiLabel("应用到草稿")+'</button>':"")+
      '<button class="btn" data-close-team>'+uiLabel("保留原选择")+'</button></div>');
    d.querySelector("[data-close-team]").onclick=()=>d.close();
    const button=d.querySelector("[data-apply-team]");
    if(button)button.onclick=()=>{
      d.close();
      if(nm!==S.newMission||S.mode!=="new_mission"||signature!==draft()||S.submitting)
        return toast(uiLabel("草稿已变化，请重新查看建议"),true);
      Object.assign(nm,{parts:plan.participants,lead:plan.lead,workflowMode:plan.workflow_mode,
        includeReview:plan.workflow_mode==="full_team",anonymousReview:!!nm.anonymousReview&&plan.workflow_mode==="full_team",
        effortAdvice:plan.effort_advice,roles:Object.fromEntries(plan.participants.map(a=>[a,uiLabel(plan.roles[a])]))});
      lastMainHash="";renderUI(true);
    };
  }catch(err){toast(uiNotice(err.message),true);}
}
function renderWorkflowAndPresets(nm) {
  const wf = nm.workflowMode || (nm.includeReview ? "full_team" : "quick_review");
  const wfBtns = [
    ["single", uiLabel("单智能体")],
    ["quick_review", uiLabel("快速复核")],
    ["full_team", uiLabel("完整编队")],
    ["pipeline", uiLabel("流水线编排")],
    ["master_slave", uiLabel("主从分工")],
    ["dispute_arbitration", uiLabel("争议仲裁")]
  ].map(function(item) {
    return '<button type="button" class="seg-btn ' + (wf === item[0] ? "on" : "") + '" data-act="set-nm-workflow" data-val="' + item[0] + '">' + esc(item[1]) + '</button>';
  }).join("");

  const presetBtns = Object.keys(MISSION_PRESET_DEFS).map(function(k) {
    const def = MISSION_PRESET_DEFS[k];
    return '<button type="button" class="mini-pill ' + (nm.preset === k ? "on" : "") + '" data-act="apply-nm-preset" data-val="' + k + '">' + esc(uiLabel(def.label)) + '</button>';
  }).join("");

  const anonToggle = (wf === "full_team" && nm.includeReview) ? (
    '<div style="margin-top:8px;display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 11px;border-radius:9px;background:var(--surface-sunken);border:1px solid var(--border-subtle)">' +
      '<span style="font-size:12px;color:var(--text-2)">' + uiLabel("开启匿名交叉互评（互评提示中隐藏方案作者，以方案 A/B/C 展示；总线保留真实来源）") + '</span>' +
      '<button type="button" class="mini-pill ' + (nm.anonymousReview ? "on" : "") + '" data-act="toggle-nm-anon">' +
        (nm.anonymousReview ? uiLabel("匿名互评: 开") : uiLabel("匿名互评: 关")) +
      '</button>' +
    '</div>'
  ) : "";

  return '<div class="field-box full">' +
    '<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">' +
      '<span class="field-lbl">' + uiLabel("协作深度与快捷预设") + '</span>' +
      '<div class="seg-ctrl">' + wfBtns + '</div>' +
    '</div>' +
    '<div class="preset-row">' + presetBtns + '<button type="button" class="mini-pill" data-act="suggest-team">'+uiLabel("分工建议")+'</button></div>' +
    anonToggle +
  '</div>';
}

function renderSubmitDisclosure(nm) {
  const names = (nm.parts || []).map(function(id) { return actorOf(id).name; });
  const mounts = typeof draftMounts === "function" ? draftMounts() : [];
  const files = typeof draftFiles !== "undefined" ? (draftFiles.get("new") || []) : [];
  const mText = mounts.length ? mounts.map(function(x) { return "[" + x.mode + "] " + x.path; }).join(" ; ") : uiLabel("无");
  const fText = files.length ? files.map(function(f) { return f.name; }).join(", ") : uiLabel("无");
  return '<div class="disclosure-box">' +
    '<strong>' + uiLabel("发送前数据范围与收件披露：") + '</strong>' +
    '<div>' + uiLabel("接收成员：") + '<span class="mono">' + esc(names.join(", ") || uiLabel("无")) + '</span></div>' +
    '<div>' + uiLabel("挂载目录：") + '<span class="mono">' + esc(mText) + '</span></div>' +
    '<div>' + uiLabel("本地附件：") + '<span class="mono">' + esc(fText) + '</span></div>' +
  '</div>';
}

async function fetchMissionEvidenceData(mid) {
  if (!mid) return;
  try {
    const [cResp, lResp, mResp, sResp, tResp] = await Promise.all([
      fetch("/api/missions/" + encodeURIComponent(mid) + "/claims"),
      fetch("/api/missions/" + encodeURIComponent(mid) + "/ledger"),
      fetch("/api/missions/" + encodeURIComponent(mid) + "/metrics"),
      fetch("/api/missions/" + encodeURIComponent(mid) + "/stages"),
      fetch("/api/missions/" + encodeURIComponent(mid) + "/subtasks")
    ]);
    if (cResp.ok) collabCache.claimsByMission[mid] = await cResp.json();
    if (lResp.ok) collabCache.ledgerByMission[mid] = (await lResp.json()).entries || [];
    if (mResp.ok) collabCache.metricsByMission[mid] = await mResp.json();
    if (sResp.ok) collabCache.stagesByMission[mid] = (await sResp.json()).stages || [];
    if (tResp.ok) collabCache.subtasksByMission[mid] = await tResp.json();
  } catch (_) {}
}

function formatUsage(metrics) {
  const u = metrics?.usage;
  if (!u?.requests || !(u.token_reports || u.cost_reports || u.last_request_reports))
    return uiLabel("未知（宿主未上报）");
  const field = (value, count) => !count ? uiLabel("未知") :
    count === u.requests ? value : value + " (" + count + "/" + u.requests + " " + uiLabel("请求已上报") + ")";
  const parts = [field(u.tokens_reported, u.token_reports), field("USD "+u.usd_reported, u.cost_reports)];
  let text = parts.join(" / ");
  if (u.last_request_reports) text += " · " + uiLabel("仅末次调用，未计入总量") +
    " " + u.last_request_tokens + " Token (" + u.last_request_reports + "/" + u.requests + ")";
  return text;
}

// Comparison is read-only. Fetch the selected missions' metrics only, never their
// messages, claims or ledger. Discard all selections when the dialog closes.
function comparisonTable(runs) {
  const modes = {
    single: uiLabel("单智能体"),
    quick_review: uiLabel("快速复核"),
    full_team: uiLabel("完整编队"),
    pipeline: uiLabel("流水线编排"),
    master_slave: uiLabel("主从分工"),
    dispute_arbitration: uiLabel("争议仲裁")
  };
  const number = (value, unit="") => Number.isFinite(value) ? value+unit : "—";
  const seconds = v => number(v, "s");
  const rows = [
    [uiLabel("协作模式"), m => modes[m.workflow_mode] || "—"],
    [uiLabel("任务状态"), m => uiLabel(MISSION_STATUS_MAP[m.status]?.[0] || "状态未知")],
    [uiLabel("任务历时（含等待）"), m => seconds(m.elapsed_seconds)],
    [uiLabel("各作业累计排队 / 执行"), m => seconds(m.queue_seconds_total)+" / "+seconds(m.execution_seconds_total)],
    [uiLabel("提案与互评请求数")+" / "+uiLabel("主责交接"), m => number(m.phase_requests)+" / "+number(m.handoffs)],
    [uiLabel("重试次数"), m => number(m.retry_count)],
    [uiLabel("人工补充次数 / 消息数"), m => number(m.human_followup_batches)+" / "+number(m.human_followup_count)],
    [uiLabel("已证实/采纳"), m => number(m.verified_findings_count)],
    [uiLabel("人工核验通过"), m => number(m.human_verified_findings_count)],
    [uiLabel("待核验 / 已驳回 / 暂不可复现"), m => ["pending","rejected","unreproducible"]
        .map(s=>number(m.claims_by_status?.[s])).join(" / ")],
    [uiLabel("Token / 费用"), formatUsage]
  ];
  return '<table class="comparison-table" aria-label="'+esc(uiLabel("对比任务"))+'"><thead><tr><td></td>'+
    runs.map(({mission,metrics},i)=>'<th scope="col">'+(i===0?'<small>'+uiLabel("当前任务")+'</small>':"")+
      esc(mission.title)+'<small>'+esc(mission.mission_id)+'</small>'+
      (metrics?"":'<small role="alert">'+uiLabel("指标暂不可用")+'</small>')+'</th>').join("")+
    '</tr></thead><tbody>'+rows.map(([label,read])=>'<tr><th scope="row">'+esc(label)+'</th>'+
      runs.map(({metrics})=>'<td>'+(metrics?esc(read(metrics)):"—")+'</td>').join("")+'</tr>').join("")+
    '</tbody></table>';
}

function compareMissions(current) {
  if (!current) return;
  const others = (overviewData.missions || []).filter(m=>m.mission_id!==current.mission_id);
  const options = '<option value="">'+uiLabel("未选择")+'</option>'+others.map(m=>
    '<option value="'+esc(m.mission_id)+'">'+esc(m.title)+' · '+esc(m.mission_id)+'</option>').join("");
  const dialog = meshDialog(uiLabel("对比任务"),
    '<small>'+uiLabel("选择同题任务，最多再选两项。这里只读取指标，不会把其他任务的答案发给成员。")+'</small>'+
    '<div class="comparison-pickers">'+[1,2].map(n=>'<label>'+uiLabel("对照任务")+' '+n+
      '<select class="modern-input" data-compare="'+n+'">'+options+'</select></label>').join("")+'</div>'+
    '<div data-comparison aria-live="polite" style="min-width:0;overflow:auto"></div>'+
    '<small>'+uiLabel("运行中任务显示截至读取时的历时。并行作业的累计用时可能超过任务历时。")+'</small>'+
    '<div style="display:flex;gap:8px;justify-content:flex-end"><button class="btn sm" data-refresh-comparison>'+
      uiLabel("刷新指标")+'</button><button class="btn sm" data-close-comparison>'+uiLabel("关闭")+'</button></div>');
  dialog.style.width = "min(850px,94vw)";
  dialog.setAttribute("aria-label",uiLabel("对比任务"));
  const picks = Array.from(dialog.querySelectorAll("[data-compare]"));
  const result = dialog.querySelector("[data-comparison]");
  let pending;
  async function load() {
    const selected = new Set(picks.map(s=>s.value).filter(Boolean));
    for (const s of picks) {
      for (const o of s.options) o.disabled = !o.selected && selected.has(o.value);
    }
    const list = [current, ...Array.from(selected,id=>others.find(m=>m.mission_id===id)).filter(Boolean)];
    pending?.abort();
    const controller = pending = new AbortController();
    result.textContent = uiLabel("正在读取指标…");
    const timer = setTimeout(()=>controller.abort(),15000);
    const runs = await Promise.all(list.map(async mission=>{
      try {
        const r = await fetch("/api/missions/"+encodeURIComponent(mission.mission_id)+"/metrics",
                              {signal:controller.signal,cache:"no-store"});
        if (r.ok) {
          const metrics = await r.json();
          if (metrics.mission_id === mission.mission_id) return {mission,metrics};
        }
      } catch (_) {}
      return {mission,metrics:null};
    }));
    clearTimeout(timer);
    if (dialog.open && controller===pending) result.innerHTML = comparisonTable(runs);
  }
  dialog.addEventListener("close",()=>pending?.abort(),{once:true});
  dialog.querySelector("[data-close-comparison]").onclick = ()=>dialog.close();
  dialog.querySelector("[data-refresh-comparison]").onclick = load;
  dialog.onchange = load;
  load();
}

function selectEvidenceDraft(mid) {
  if(!collabCache.drafts.has(mid))collabCache.drafts.set(mid,{
    draftClaim:{source_message_id:"",claim_text:"",verification_method:""},
    draftLedger:{category:"decision",summary:"",source_message_id:""}
  });
  Object.assign(collabCache,collabCache.drafts.get(mid));
}

function editEvidence(mid, claimId) {
  const claims=collabCache.claimsByMission[mid]?.claims||[];
  const c=claims.find(r=>r.claim_id===claimId);
  if(claimId&&!c || !claimId&&claims.length<2) return;
  const item=(idx)=>'<label class="field-lbl">'+uiLabel("结论")+' '+(idx+1)+
    '<select data-pair class="modern-input">'+claims.map((row,i)=>
      '<option value="'+esc(row.claim_id)+'" '+(i===idx?'selected':'')+'>'+esc(actorOf(row.author_agent).name)+
      ' · '+esc(row.claim_text.slice(0,180))+'</option>').join("")+'</select></label>';
  const dlg=meshDialog(uiLabel(c?"补充核验依据":"关联争议双方"),
    (c?'<strong>'+esc(c.claim_text)+'</strong>':item(0)+item(1))+
    '<label class="field-lbl">'+(c?uiLabel("核验理由"):uiLabel("分歧点"))+
    '<textarea data-rationale class="modern-input" maxlength="2000">'+esc(c?.rationale||"")+'</textarea></label>'+
    '<label class="field-lbl">'+uiLabel("最小验证步骤")+
    '<textarea data-method class="modern-input" maxlength="2000">'+esc(c?.verification_method||"")+'</textarea></label>'+
    '<div><button class="btn primary" data-save-evidence>'+uiLabel("保存依据")+'</button> '+
    '<button class="btn" data-cancel-evidence>'+uiLabel("取消")+'</button></div>');
  dlg.querySelector("[data-cancel-evidence]").onclick=()=>dlg.close();
  const save=dlg.querySelector("[data-save-evidence]");
  save.onclick=async()=>{
    if(activeMissionDetail?.mission?.mission_id!==mid){dlg.close();return;}
    const verification_method=dlg.querySelector("[data-method]").value.trim();
    const rationale=dlg.querySelector("[data-rationale]").value.trim();
    const claim_pair=Array.from(dlg.querySelectorAll("[data-pair]"),el=>el.value);
    if(!c&&(!verification_method||!rationale||new Set(claim_pair).size!==2))
      return toast(uiLabel("请选择两条不同结论，填写分歧点和最小验证步骤"),true);
    save.disabled=true;
    try{
      await meshPost("/api/missions/"+encodeURIComponent(mid)+(c?"/claims/"+encodeURIComponent(c.claim_id):"/ledger"),
        c?{rationale,verification_method,expected_updated_at:c.updated_at}:
        {category:"disagreement",claim_pair,summary:rationale,verification_method});
      dlg.close();
      await fetchMissionEvidenceData(mid);
      lastMainHash="";await refresh(true);
    }catch(e){toast(uiNotice(e.message),true);save.disabled=false;}
  };
}

function renderEvidenceView(detail) {
  const m = detail.mission;
  const mid = m.mission_id;
  selectEvidenceDraft(mid);
  const claimsPack = collabCache.claimsByMission[mid] || { claims: [], summary: detail.claims_summary || { counts: {}, needs_verification: [] } };
  const claims = claimsPack.claims || [];
  const summary = claimsPack.summary || detail.claims_summary || { counts: {}, needs_verification: [] };
  const ledger = collabCache.ledgerByMission[mid] || [];
  const metrics = collabCache.metricsByMission[mid];
  const messages = detail.messages || [];
  const original=(c)=>{
    const msg=messages.find(x=>x.message_id===c.source_message_id);
    return msg?'<details><summary>'+uiLabel("查看原文")+' · '+esc(c.source_message_id)+'</summary>'+
      '<div style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:14em;overflow:auto">'+esc(msg.body)+'</div></details>':"";
  };
  const disputes=(summary.disagreements||[]).filter(e=>e.positions?.length===2).map(e=>
    '<section class="disclosure-box" data-dispute><strong>'+esc(e.summary)+'</strong>'+
    '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(210px,100%),1fr));gap:12px;margin:8px 0">'+
    e.positions.map(p=>'<div style="min-width:0;overflow-wrap:anywhere"><b>'+esc(actorOf(p.author_agent).name)+'</b> · '+
      esc(uiLabel(p.status_label))+'<div>'+esc(p.claim_text)+'</div>'+
      (p.rationale?'<small>'+esc(p.rationale)+'</small>':"")+original(p)+'</div>').join("")+
    '</div><div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">'+
    '<span><b>'+uiLabel("最小验证步骤")+'</b> · '+esc(e.verification_method)+'</span>'+
    (!["resolved","cancelled"].includes(m.status)?'<button type="button" class="mini-pill" data-act="arbitrate-dispute" data-val="'+esc(e.entry_id)+'">'+uiLabel("指派独立仲裁")+'</button>':"")+
    '</div></section>').join("");

  const msgOptions = '<option value="">—</option>' + messages.map(function(msg) {
    const preview = String(msg.subject || msg.body || "").replace(/\s+/g, " ").slice(0, 42);
    return '<option value="' + esc(msg.message_id) + '"' + (collabCache.draftClaim.source_message_id === msg.message_id ? " selected" : "") + '>#' +
      String(msg.seq).padStart(2, "0") + " " + esc(actorOf(msg.sender).name) + " · " + esc(preview) + '</option>';
  }).join("");

  const ledgerMsgOptions = '<option value="">—</option>' + messages.map(function(msg) {
    const preview = String(msg.subject || msg.body || "").replace(/\s+/g, " ").slice(0, 42);
    return '<option value="' + esc(msg.message_id) + '"' + (collabCache.draftLedger.source_message_id === msg.message_id ? " selected" : "") + '>#' +
      String(msg.seq).padStart(2, "0") + " " + esc(actorOf(msg.sender).name) + " · " + esc(preview) + '</option>';
  }).join("");

  const catOptions = LEDGER_CAT_DEFS.map(function(item) {
    return '<option value="' + item[0] + '"' + (collabCache.draftLedger.category === item[0] ? " selected" : "") + '>' + esc(uiLabel(item[1])) + '</option>';
  }).join("");

  const metricsCard = '<div class="surface-card">' +
    (Object.keys(m.brief?.stage_advice||{}).length?'<details><summary>'+uiLabel("强度建议")+'</summary><small>'+
      uiLabel("只记录在任务书中，实际强度须在客户端确认。")+'</small>'+
      Object.entries(m.brief.stage_advice).map(([a,phases])=>'<div>'+esc(actorOf(a).name)+" · "+
        Object.entries(phases).map(([k,v])=>effortPhase(k)+" "+esc(v)).join(" · ")+'</div>').join("")+'</details>':"")+
    '<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">' +
      '<strong>' + uiLabel("任务观测指标（只统计本机可观测事实）") + '</strong>' +
      '<button type="button" class="btn sm" data-act="compare-missions">' + uiLabel("对比任务") + '</button>' +
      '<button type="button" class="btn sm" data-act="cleanup-mission-attachments">' + IC.clean + '<span>' + uiLabel("清理本任务本地暂存附件") + '</span></button>' +
    '</div>' +
    '<div class="metrics-grid">' +
      '<div class="metric-tile"><div class="metric-lbl">' + uiLabel("提案与互评请求数") + ' / '+uiLabel("主责交接")+'</div><div class="metric-val">' + esc(metrics ? metrics.phase_requests+" / "+metrics.handoffs : "—") + '</div></div>' +
      '<div class="metric-tile"><div class="metric-lbl">' + uiLabel("总作业数") + '</div><div class="metric-val">' + esc(metrics ? metrics.total_jobs : (detail.jobs || []).length) + '</div></div>' +
      '<div class="metric-tile"><div class="metric-lbl">' + uiLabel("重试次数") + '</div><div class="metric-val">' + esc(metrics ? metrics.retry_count : 0) + '</div></div>' +
      '<div class="metric-tile"><div class="metric-lbl">' + uiLabel("人工补充次数 / 消息数") + '</div><div class="metric-val">' + esc(metrics ? (metrics.human_followup_batches ?? "—") + " / " + metrics.human_followup_count : "—") + '</div></div>' +
      '<div class="metric-tile"><div class="metric-lbl">' + uiLabel("已证实/采纳") + '</div><div class="metric-val">' + esc(metrics ? metrics.verified_findings_count : ((summary.counts?.verified || 0) + (summary.counts?.adopted || 0))) + '</div></div>' +
      '<div class="metric-tile"><div class="metric-lbl">' + uiLabel("任务历时（含等待）") + '</div><div class="metric-val">' + esc(metrics?.elapsed_seconds != null ? metrics.elapsed_seconds + "s" : "—") + '</div></div>' +
      '<div class="metric-tile"><div class="metric-lbl">' + uiLabel("各作业累计排队 / 执行") + '</div><div class="metric-val">' + esc(metrics ? (metrics.queue_seconds_total + "s / " + metrics.execution_seconds_total + "s") : "—") + '</div></div>' +
      '<div class="metric-tile"><div class="metric-lbl">' + uiLabel("Token / 费用") + '</div><div class="metric-val" style="font-size:12px;color:var(--text-3)">' + esc(formatUsage(metrics)) + '</div></div>' +
    '</div>' +
  '</div>';

  const unverifiedCnt = (summary.needs_verification || []).length;
  const unverifiedBanner = unverifiedCnt ? (
    '<div class="disclosure-box" style="border-color:rgba(245,158,11,0.35);color:var(--warn)">' +
      '<strong>' + uiLabel("未验证结论提醒 · ") + unverifiedCnt + uiLabel(" 条结论待核查（多数票不可替代实测）") + '</strong>' +
    '</div>'
  ) : "";

  const claimRows = claims.length ? claims.map(function(c) {
    const def = CLAIM_STATUS_DEFS.find(function(x) { return x[0] === c.status; }) || ["pending", "待验证", ""];
    const btns = CLAIM_STATUS_DEFS.map(function(st) {
      return '<button type="button" class="mini-pill ' + (c.status === st[0] ? "on" : "") + '" data-act="update-claim" data-val="' + esc(c.claim_id) + '" data-status="' + st[0] + '">' + esc(uiLabel(st[1])) + '</button>';
    }).join("");
    return '<div class="claim-item">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px">' +
        '<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">' +
          '<span class="pill-badge ' + def[2] + '">' + esc(uiLabel(def[1])) + '</span>' +
          '<strong style="font-size:12.5px">' + esc(actorOf(c.author_agent).name) + '</strong>' +
          '<span class="mono" style="font-size:10.5px;color:var(--text-3)">' + uiLabel("来源消息 ") + esc(c.source_message_id) + '</span>' +
        '</div>' +
        '<span class="mono" style="font-size:10.5px;color:var(--text-3)">' + esc(c.claim_id) + '</span>' +
      '</div>' +
      '<div style="font-size:13px;color:var(--text-1)">' + esc(c.claim_text) + '</div>' +
      '<div style="font-size:11.5px;color:var(--text-3)">' + uiLabel("验证方法：") + esc(c.verification_method || uiLabel("（待补充最小验证步骤）")) + '</div>' +
      (c.rationale?'<div>'+uiLabel("核验理由")+' · '+esc(c.rationale)+'</div>':"")+original(c)+
      '<div class="claim-actions">' + btns + '<button class="mini-pill" data-act="edit-evidence" data-val="'+esc(c.claim_id)+'">'+uiLabel("补充核验依据")+'</button></div>' +
    '</div>';
  }).join("") : '<div class="empty-box">' + uiLabel("暂无分结论记录，可从上方选择任意回复消息拆分单条结论独立核查") + '</div>';

  const claimsCard = '<div class="surface-card" style="display:flex;flex-direction:column;gap:12px">' +
    '<strong>' + uiLabel("按分结论拆解与审核（多数票不等于已证实）") + '</strong>' +
    unverifiedBanner +
    (claims.length>1?'<button class="btn sm" data-act="link-claims">'+uiLabel("关联争议双方")+'</button>':"")+
    disputes +
    '<div class="form-grid">' +
      '<label class="field-box"><span class="field-lbl">' + uiLabel("关联消息") + '</span>' +
        '<select class="modern-input" data-bind="claim-src">' + msgOptions + '</select>' +
      '</label>' +
      '<label class="field-box"><span class="field-lbl">' + uiLabel("最小验证步骤（可选）") + '</span>' +
        '<input type="text" class="modern-input" data-bind="claim-ver" value="' + esc(collabCache.draftClaim.verification_method) + '" placeholder="' + uiLabel("例如：运行单测或核对指定文件行号...") + '" />' +
      '</label>' +
      '<label class="field-box full"><span class="field-lbl">' + uiLabel("结论正文 *") + '</span>' +
        '<div style="display:flex;gap:8px">' +
          '<input type="text" class="modern-input" style="flex:1" data-bind="claim-text" value="' + esc(collabCache.draftClaim.claim_text) + '" placeholder="' + uiLabel("输入要独立核查的单个结论...") + '" />' +
          '<button type="button" class="btn primary sm" data-act="add-claim">' + IC.plus + '<span>' + uiLabel("新增分结论") + '</span></button>' +
        '</div>' +
      '</label>' +
    '</div>' +
    '<div style="display:flex;flex-direction:column;gap:8px">' + claimRows + '</div>' +
  '</div>';

  const ledgerRows = ledger.length ? ledger.map(function(e) {
    return '<div class="ledger-item">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap">' +
        '<div style="display:flex;align-items:center;gap:6px">' +
          '<span class="pill-badge">' + esc(uiLabel(e.category_label || e.category)) + '</span>' +
          '<strong style="font-size:12px">' + esc(actorOf(e.author).name) + '</strong>' +
          (e.source_message_id ? '<span class="mono" style="font-size:10.5px;color:var(--text-3)">' + esc(e.source_message_id) + '</span>' : '') +
        '</div>' +
        '<span class="mono" style="font-size:10.5px;color:var(--text-3)">' + esc(fmtTime(e.created_at)) + '</span>' +
      '</div>' +
      '<div style="font-size:12.8px;color:var(--text-1)">' + esc(e.summary) + '</div>' +
    '</div>';
  }).join("") : '<div class="empty-box">' + uiLabel("暂无共享任务记录") + '</div>';

  const ledgerCard = '<div class="surface-card" style="display:flex;flex-direction:column;gap:12px">' +
    '<strong>' + uiLabel("共享任务记录（替补接棒与决策溯源）") + '</strong>' +
    '<div class="form-grid">' +
      '<label class="field-box"><span class="field-lbl">' + uiLabel("记录分类") + '</span>' +
        '<select class="modern-input" data-bind="ledger-cat">' + catOptions + '</select>' +
      '</label>' +
      '<label class="field-box"><span class="field-lbl">' + uiLabel("关联消息") + '</span>' +
        '<select class="modern-input" data-bind="ledger-src">' + ledgerMsgOptions + '</select>' +
      '</label>' +
      '<div class="field-box full" style="display:flex;flex-direction:row;gap:8px">' +
        '<input type="text" class="modern-input" style="flex:1" data-bind="ledger-sum" value="' + esc(collabCache.draftLedger.summary) + '" placeholder="' + uiLabel("记录关键决策、分歧或需求变更，替补成员将自动获得本任务记录...") + '" />' +
        '<button type="button" class="btn primary sm" data-act="add-ledger">' + IC.plus + '<span>' + uiLabel("新增记录") + '</span></button>' +
      '</div>' +
    '</div>' +
    '<div style="display:flex;flex-direction:column;gap:8px">' + ledgerRows + '</div>' +
  '</div>';

  const stagesList = collabCache.stagesByMission[mid] || [];
  const subPack = collabCache.subtasksByMission[mid] || { subtasks: [], counts: {} };
  const subtasksList = subPack.subtasks || [];
  const curWfMode = getEffectivePolicy(detail).workflow_mode;
  const wfCard = (stagesList.length || subtasksList.length || ["pipeline","master_slave","dispute_arbitration"].includes(curWfMode)) ? (
    '<div class="surface-card" data-v2-wf-card style="display:flex;flex-direction:column;gap:10px">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">' +
        '<strong>' + uiLabel("v2.0 编排阶段与子任务") + '</strong>' +
        '<div style="display:flex;gap:6px;flex-wrap:wrap">' +
          (!["resolved","cancelled"].includes(m.status) && curWfMode === "pipeline" ? '<button type="button" class="btn sm" data-act="edit-pipeline-stages">' + uiLabel("配置流水线阶段") + '</button>' : '') +
          (!["resolved","cancelled"].includes(m.status) && curWfMode === "pipeline" ? '<button type="button" class="btn sm" data-act="advance-pipeline">' + uiLabel("推进流水线阶段") + '</button>' : '') +
          (!["resolved","cancelled"].includes(m.status) && curWfMode === "master_slave" ? '<button type="button" class="btn sm" data-act="advance-master-slave">' + uiLabel("推进主从流程") + '</button>' : '') +
          (!["resolved","cancelled"].includes(m.status) ? '<button type="button" class="btn sm" data-act="create-subtask">' + uiLabel("新建只读子任务") + '</button>' : '') +
        '</div>' +
      '</div>' +
      (stagesList.length ? '<div style="display:flex;flex-direction:column;gap:6px">' + stagesList.map(function(s) {
        return '<div class="ledger-item" data-stage-row="' + esc(s.stage_id) + '"><div style="display:flex;justify-content:space-between;gap:8px"><strong>#' + esc(s.stage_order) + ' ' + esc(s.name) + '</strong><span class="pill-badge">' + esc(s.stage_type) + ' · ' + esc(s.status) + '</span></div>' +
          '<small>' + esc((s.participants || []).map(a => actorOf(a).name).join(", ")) + '</small>' +
          (s.output_summary ? '<div style="font-size:12px;white-space:pre-wrap">' + esc(s.output_summary.slice(0, 300)) + '</div>' : '') + '</div>';
      }).join("") + '</div>' : '') +
      (subtasksList.length ? '<div style="display:flex;flex-direction:column;gap:6px">' + subtasksList.map(function(st) {
        var subActs = (!["resolved","cancelled"].includes(m.status) && ["pending","dispatched"].includes(st.status))
          ? '<div style="display:flex;gap:6px;margin-top:4px">' +
              '<button type="button" class="micro-act" data-act="complete-subtask" data-val="' + esc(st.subtask_id) + '">' + uiLabel("标记完成") + '</button>' +
              '<button type="button" class="micro-act" style="color:var(--danger)" data-act="cancel-subtask" data-val="' + esc(st.subtask_id) + '">' + uiLabel("取消子任务") + '</button>' +
            '</div>'
          : '';
        return '<div class="ledger-item" data-subtask-row="' + esc(st.subtask_id) + '"><div style="display:flex;justify-content:space-between;gap:8px"><strong>' + esc(st.title) + '</strong><span class="pill-badge">' + esc(actorOf(st.assignee).name) + ' · ' + esc(st.status) + '</span></div>' +
          (st.result_summary ? '<div style="font-size:12px;white-space:pre-wrap">' + esc(st.result_summary.slice(0, 300)) + '</div>' : '') + subActs + '</div>';
      }).join("") + '</div>' : '') +
    '</div>'
  ) : "";

  return '<div class="container">' +
    renderPipelineBanner(detail) +
    metricsCard +
    wfCard +
    claimsCard +
    ledgerCard +
  '</div>';
}

async function handleCollabAction(act, btn, val) {
  if(act==="link-claims"||act==="edit-evidence"){
    const mid=activeMissionDetail?.mission?.mission_id;
    if(mid)editEvidence(mid,act==="edit-evidence"?val:"");
    return true;
  }
  if (act === "compare-missions") {
    compareMissions(activeMissionDetail?.mission);
    return true;
  }
  if (act === "suggest-team") {
    if(!S.submitting&&!btn.disabled){
      btn.disabled=true;
      try{await previewTeam();}finally{btn.disabled=false;}
    }
    return true;
  }
  if (act === "edit-pipeline-stages") {
    const m = activeMissionDetail?.mission;
    if (!m) return true;
    const team = m.participants || [];
    const existing = (collabCache.stagesByMission[m.mission_id] || []).filter(s => s.stage_type !== "arbitration");
    const initStages = existing.length ? existing.map(s => ({
      name: s.name, stage_type: s.stage_type, participants: s.participants || team, prompt_template: s.prompt_template || ""
    })) : [
      { name: "独立分析", stage_type: "proposal", participants: team, prompt_template: "" },
      { name: "交叉核验", stage_type: "verify", participants: team, prompt_template: "" },
      { name: "主责汇总", stage_type: "synthesis", participants: [team[0]].filter(Boolean), prompt_template: "" }
    ];
    const rowHtml = (st, idx) =>
      '<div data-stg-item style="border:1px solid var(--border);border-radius:8px;padding:8px;display:flex;flex-direction:column;gap:6px">' +
        '<div style="display:flex;gap:6px;align-items:center">' +
          '<input data-stg-name class="modern-input" style="flex:1" maxlength="120" value="' + esc(st.name) + '" placeholder="' + uiLabel("阶段名称") + '" />' +
          '<select data-stg-type class="modern-input" style="width:130px">' +
            ["proposal","review","verify","synthesis","custom"].map(t => '<option value="' + t + '" ' + (st.stage_type === t ? "selected" : "") + '>' + t + '</option>').join("") +
          '</select>' +
          '<button type="button" class="micro-act" data-stg-del>×</button>' +
        '</div>' +
        '<div style="display:flex;gap:8px;flex-wrap:wrap">' +
          team.map(a => '<label style="font-size:12px"><input type="checkbox" data-stg-member value="' + esc(a) + '" ' + ((st.participants || []).includes(a) ? "checked" : "") + '> ' + esc(actorOf(a).name) + '</label>').join("") +
        '</div>' +
        '<input data-stg-prompt class="modern-input" value="' + esc(st.prompt_template || "") + '" placeholder="' + uiLabel("阶段补充要求（只读，可选）") + '" />' +
      '</div>';
    const dlg = meshDialog(uiLabel("配置流水线阶段"),
      '<div id="stgEditorList" style="display:flex;flex-direction:column;gap:8px;max-height:50vh;overflow:auto">' +
        initStages.map(rowHtml).join("") +
      '</div>' +
      '<div style="display:flex;justify-content:space-between;gap:8px;margin-top:8px">' +
        '<button type="button" class="btn sm" data-stg-add>+ ' + uiLabel("新增阶段") + '</button>' +
        '<div style="display:flex;gap:8px">' +
          '<button type="button" class="btn sm" data-stg-cancel>' + uiLabel("取消") + '</button>' +
          '<button type="button" class="btn primary sm" data-stg-save>' + uiLabel("保存流水线阶段") + '</button>' +
        '</div>' +
      '</div>');
    const bindDel = () => dlg.querySelectorAll("[data-stg-del]").forEach(b => {
      b.onclick = () => { if (dlg.querySelectorAll("[data-stg-item]").length > 1) b.closest("[data-stg-item]").remove(); };
    });
    bindDel();
    dlg.querySelector("[data-stg-add]").onclick = () => {
      const box = dlg.querySelector("#stgEditorList");
      if (box.querySelectorAll("[data-stg-item]").length >= 12) return;
      box.insertAdjacentHTML("beforeend", rowHtml({ name: "自定义阶段", stage_type: "custom", participants: team, prompt_template: "" }, box.children.length));
      bindDel();
    };
    dlg.querySelector("[data-stg-cancel]").onclick = () => dlg.close();
    dlg.querySelector("[data-stg-save]").onclick = async () => {
      const items = [...dlg.querySelectorAll("[data-stg-item]")].map((row, idx) => ({
        name: row.querySelector("[data-stg-name]").value.trim() || ("阶段 " + (idx + 1)),
        stage_type: row.querySelector("[data-stg-type]").value,
        participants: [...row.querySelectorAll("[data-stg-member]:checked")].map(cb => cb.value),
        prompt_template: row.querySelector("[data-stg-prompt]").value.trim()
      }));
      if (!items.length || items.some(it => !it.participants.length)) {
        toast(uiLabel("每个阶段至少需要选择一名成员"), true);
        return;
      }
      dlg.close();
      try {
        await meshPost("/api/missions/" + encodeURIComponent(m.mission_id) + "/stages", { stages: items });
        toast(uiLabel("已保存自定义流水线阶段"));
        await fetchMissionEvidenceData(m.mission_id);
        lastMainHash = "";
        await refresh(true);
      } catch (err) { toast(uiNotice(err.message), true); }
    };
    return true;
  }
  if (act === "advance-master-slave") {
    const mid = activeMissionDetail?.mission?.mission_id;
    if (!mid) return true;
    try {
      const res = await meshPost("/api/missions/" + encodeURIComponent(mid) + "/master-slave/advance", {});
      if (res.ok === false) {
        toast(uiNotice(res.error || "主从流程推进受阻，请检查成员状态"), true);
      } else {
        toast(uiLabel("主从流程状态已更新：") + (res.action || "ok"));
      }
      await fetchMissionEvidenceData(mid);
      lastMainHash = "";
      await refresh(true);
    } catch (err) { toast(uiNotice(err.message), true); }
    return true;
  }
  if (act === "complete-subtask" || act === "cancel-subtask") {
    const mid = activeMissionDetail?.mission?.mission_id;
    if (!mid || !val) return true;
    const nextStatus = act === "complete-subtask" ? "completed" : "cancelled";
    try {
      await meshPost("/api/missions/" + encodeURIComponent(mid) + "/subtasks/" + encodeURIComponent(val), { status: nextStatus });
      toast(nextStatus === "completed" ? uiLabel("子任务已标记完成") : uiLabel("子任务已取消"));
      await fetchMissionEvidenceData(mid);
      lastMainHash = "";
      await refresh(true);
    } catch (err) { toast(uiNotice(err.message), true); }
    return true;
  }
  if (act === "advance-pipeline") {
    const mid = activeMissionDetail?.mission?.mission_id;
    if (!mid) return true;
    try {
      const res = await meshPost("/api/missions/" + encodeURIComponent(mid) + "/stages/advance", {});
      if (res.ok === false) {
        toast(uiNotice(res.error || "流水线阶段执行失败，已暂停自动流转"), true);
      } else {
        toast(uiLabel("流水线状态已更新：") + (res.action || "ok"));
      }
      await fetchMissionEvidenceData(mid);
      lastMainHash = "";
      await refresh(true);
    } catch (err) { toast(uiNotice(err.message), true); }
    return true;
  }
  if (act === "create-subtask") {
    const m = activeMissionDetail?.mission;
    if (!m) return true;
    const team = m.participants || [];
    const dlg = meshDialog(uiLabel("新建只读子任务"),
      '<label class="field-box"><span class="field-lbl">' + uiLabel("子任务标题") + '</span><input id="subTitle" class="modern-input" maxlength="120"></label>' +
      '<label class="field-box"><span class="field-lbl">' + uiLabel("执行成员") + '</span><select id="subAssignee" class="modern-input">' +
        team.map(a => '<option value="' + esc(a) + '">' + esc(actorOf(a).name) + '</option>').join("") + '</select></label>' +
      '<label class="field-box"><span class="field-lbl">' + uiLabel("任务说明（只读）") + '</span><textarea id="subDesc" class="modern-input" rows="3"></textarea></label>' +
      '<div style="display:flex;gap:8px;justify-content:flex-end"><button class="btn sm" data-sub-cancel>' + uiLabel("取消") + '</button>' +
      '<button class="btn primary sm" data-sub-go>' + uiLabel("创建并派发") + '</button></div>');
    dlg.querySelector("[data-sub-cancel]").onclick = () => dlg.close();
    dlg.querySelector("[data-sub-go]").onclick = async () => {
      const title = meshId("subTitle").value.trim();
      const assignee = meshId("subAssignee").value;
      const description = meshId("subDesc").value.trim();
      if (!title) { toast(uiLabel("子任务标题不能为空"), true); return; }
      dlg.close();
      try {
        await meshPost("/api/missions/" + encodeURIComponent(m.mission_id) + "/subtasks", { title, assignee, description, dispatch: true });
        toast(uiLabel("只读子任务已派发"));
        await fetchMissionEvidenceData(m.mission_id);
        lastMainHash = "";
        await refresh(true);
      } catch (err) { toast(uiNotice(err.message), true); }
    };
    return true;
  }
  if (act === "arbitrate-dispute") {
    const m = activeMissionDetail?.mission;
    if (!m || !val) return true;
    const team = m.participants || [];
    const dlg = meshDialog(uiLabel("指派独立仲裁"),
      '<p>' + uiLabel("选择一名参与成员对该分歧执行只读核验仲裁，最终结论仍由人类确认。") + '</p>' +
      '<select id="arbSelect" class="modern-input">' +
        team.map(a => '<option value="' + esc(a) + '">' + esc(actorOf(a).name) + '</option>').join("") + '</select>' +
      '<div style="display:flex;gap:8px;justify-content:flex-end"><button class="btn sm" data-arb-cancel>' + uiLabel("取消") + '</button>' +
      '<button class="btn primary sm" data-arb-go>' + uiLabel("确认派发仲裁") + '</button></div>');
    dlg.querySelector("[data-arb-cancel]").onclick = () => dlg.close();
    dlg.querySelector("[data-arb-go]").onclick = async () => {
      const arbitrator = meshId("arbSelect").value;
      dlg.close();
      try {
        await meshPost("/api/missions/" + encodeURIComponent(m.mission_id) + "/disputes/" + encodeURIComponent(val) + "/arbitrate", { arbitrator });
        toast(uiLabel("已派发独立争议仲裁"));
        await fetchMissionEvidenceData(m.mission_id);
        lastMainHash = "";
        await refresh(true);
      } catch (err) { toast(uiNotice(err.message), true); }
    };
    return true;
  }
  if (act === "set-nm-workflow") {
    const nm = S.newMission;
    nm.workflowMode = val;
    nm.preset = "";
    if (val === "single") {
      nm.includeReview = false;
      nm.anonymousReview = false;
      const keep = nm.parts.includes(nm.lead) ? nm.lead : (nm.parts[0] || (overviewData.agents[0]?.agent_id || ""));
      if (keep) {
        nm.parts = [keep];
        nm.lead = keep;
      }
      toast(uiLabel("单智能体模式仅保留当前主导成员"));
    } else if (["quick_review", "pipeline", "master_slave"].includes(val)) {
      nm.includeReview = false;
      nm.anonymousReview = false;
    } else {
      nm.includeReview = true;
    }
    lastMainHash = "";
    renderUI(true);
    return true;
  }
  if (act === "apply-nm-preset") {
    const def = MISSION_PRESET_DEFS[val];
    if (!def) return true;
    const nm = S.newMission;
    nm.preset = val;
    nm.workflowMode = def.workflow_mode;
    nm.includeReview = def.includeReview;
    nm.anonymousReview = def.anonymousReview;
    nm.limit = def.limit;
    toast(uiLabel("已应用预设：") + uiLabel(def.label));
    lastMainHash = "";
    renderUI(true);
    return true;
  }
  if (act === "toggle-nm-anon") {
    S.newMission.anonymousReview = !S.newMission.anonymousReview;
    lastMainHash = "";
    renderUI(true);
    return true;
  }
  if (act === "add-claim") {
    const mid = activeMissionDetail?.mission?.mission_id;
    if (!mid) return true;
    const draft=collabCache.draftClaim;
    const src = draft.source_message_id;
    const txt = (collabCache.draftClaim.claim_text || "").trim();
    if (!src || !txt) { toast(uiLabel("请先选择关联消息并填写结论正文"), true); return true; }
    try {
      await meshPost("/api/missions/" + encodeURIComponent(mid) + "/claims", {
        source_message_id: src,
        claim_text: txt,
        verification_method: (collabCache.draftClaim.verification_method || "").trim()
      });
      draft.claim_text = "";
      draft.verification_method = "";
      toast(uiLabel("分结论已创建"));
      await fetchMissionEvidenceData(mid);
      lastMainHash = "";
      await refresh(true);
    } catch (err) { toast(err.message || uiLabel("创建分结论失败"), true); }
    return true;
  }
  if (act === "update-claim") {
    const mid = activeMissionDetail?.mission?.mission_id;
    const nextStatus = btn.dataset.status;
    if (!mid || !val || !nextStatus) return true;
    try {
      await meshPost("/api/missions/" + encodeURIComponent(mid) + "/claims/" + encodeURIComponent(val), { status: nextStatus });
      toast(uiLabel("结论状态已更新"));
      await fetchMissionEvidenceData(mid);
      lastMainHash = "";
      await refresh(true);
    } catch (err) { toast(err.message || uiLabel("更新结论状态失败"), true); }
    return true;
  }
  if (act === "add-ledger") {
    const mid = activeMissionDetail?.mission?.mission_id;
    if (!mid) return true;
    const draft=collabCache.draftLedger;
    const sum = (draft.summary || "").trim();
    if (!sum) { toast(uiLabel("请先填写记录摘要"), true); return true; }
    try {
      await meshPost("/api/missions/" + encodeURIComponent(mid) + "/ledger", {
        category: collabCache.draftLedger.category || "decision",
        summary: sum,
        source_message_id: collabCache.draftLedger.source_message_id || null
      });
      draft.summary = "";
      toast(uiLabel("共享任务记录已保存"));
      await fetchMissionEvidenceData(mid);
      lastMainHash = "";
      await refresh(true);
    } catch (err) { toast(err.message || uiLabel("保存任务记录失败"), true); }
    return true;
  }
  if (act === "cleanup-mission-attachments") {
    const mid = activeMissionDetail?.mission?.mission_id;
    if (!mid) return true;
    const d=meshDialog(uiLabel("清理本任务本地暂存附件"),'<p>'+uiLabel("保留待处理、共享及所选时段内的附件。清理只影响本机暂存副本，正文与原始文件保留。")+'</p>'+
      '<select id="retainFiles" class="modern-input">'+[[7,uiLabel("保留最近 7 天")],[30,uiLabel("保留最近 30 天")],[1,uiLabel("保留最近 24 小时")],[0,uiLabel("清理所有可移除的副本")]].map(([days,text])=>'<option value="'+days+'">'+text+'</option>').join("")+'</select>'+
      '<div><button type="button" class="btn" data-back>'+uiLabel("取消")+'</button> <button type="button" class="btn primary" data-clean>'+uiLabel("确认清理")+'</button></div>');
    d.querySelector("[data-back]").onclick=()=>d.close();
    d.querySelector("[data-clean]").onclick=async()=>{
      const days=Number(d.querySelector("#retainFiles").value);
      d.close();
      try {
        const res=await meshPost("/api/missions/"+encodeURIComponent(mid)+"/cleanup-attachments",{keep_days:days});
        toast(uiLabel("已移除 / 保留 / 清理失败（组）")+" "+[res.removed_bundles,res.retained+res.skipped_shared,res.failed].join(" / "),!!res.failed);
        lastMainHash="";await refresh(true);
      } catch(err) {toast(uiNotice(err.message)||uiLabel("清理附件失败"),true);}
    };
    return true;
  }
  return false;
}
document.addEventListener("change", function(e) {
  const b = e.target?.dataset?.bind;
  if (b === "claim-src") collabCache.draftClaim.source_message_id = e.target.value;
  else if (b === "ledger-cat") collabCache.draftLedger.category = e.target.value;
  else if (b === "ledger-src") collabCache.draftLedger.source_message_id = e.target.value;
});
"""
