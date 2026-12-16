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
  claimsByMission: {},
  ledgerByMission: {},
  metricsByMission: {},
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
    next_turn: uiLabel("下一轮生效"),
    claimed: uiLabel("已接收"),
    read_in_progress: uiLabel("已读处理中"),
    replied: uiLabel("已回复"),
    failed: uiLabel("执行失败"),
    withdrawn: uiLabel("已撤回")
  };
  return map[m.directive_stage] || uiLabel("状态未知");
}

function renderWorkflowAndPresets(nm) {
  const wf = nm.workflowMode || (nm.includeReview ? "full_team" : "quick_review");
  const wfBtns = [
    ["single", uiLabel("单智能体")],
    ["quick_review", uiLabel("快速复核")],
    ["full_team", uiLabel("完整编队")]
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
    '<div class="preset-row">' + presetBtns + '</div>' +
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
    const [cResp, lResp, mResp] = await Promise.all([
      fetch("/api/missions/" + encodeURIComponent(mid) + "/claims"),
      fetch("/api/missions/" + encodeURIComponent(mid) + "/ledger"),
      fetch("/api/missions/" + encodeURIComponent(mid) + "/metrics")
    ]);
    if (cResp.ok) collabCache.claimsByMission[mid] = await cResp.json();
    if (lResp.ok) collabCache.ledgerByMission[mid] = (await lResp.json()).entries || [];
    if (mResp.ok) collabCache.metricsByMission[mid] = await mResp.json();
  } catch (_) {}
}

function renderEvidenceView(detail) {
  const m = detail.mission;
  const mid = m.mission_id;
  const claimsPack = collabCache.claimsByMission[mid] || { claims: [], summary: detail.claims_summary || { counts: {}, needs_verification: [] } };
  const claims = claimsPack.claims || [];
  const summary = claimsPack.summary || detail.claims_summary || { counts: {}, needs_verification: [] };
  const ledger = collabCache.ledgerByMission[mid] || [];
  const metrics = collabCache.metricsByMission[mid];
  const messages = detail.messages || [];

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
    '<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">' +
      '<strong>' + uiLabel("任务观测指标（只统计本机可观测事实）") + '</strong>' +
      '<button type="button" class="btn sm" data-act="cleanup-mission-attachments">' + IC.clean + '<span>' + uiLabel("清理本任务本地暂存附件") + '</span></button>' +
    '</div>' +
    '<div class="metrics-grid">' +
      '<div class="metric-tile"><div class="metric-lbl">' + uiLabel("总作业数") + '</div><div class="metric-val">' + esc(metrics ? metrics.total_jobs : (detail.jobs || []).length) + '</div></div>' +
      '<div class="metric-tile"><div class="metric-lbl">' + uiLabel("重试次数") + '</div><div class="metric-val">' + esc(metrics ? metrics.retry_count : 0) + '</div></div>' +
      '<div class="metric-tile"><div class="metric-lbl">' + uiLabel("人工补充") + '</div><div class="metric-val">' + esc(metrics ? metrics.human_followup_count : 0) + '</div></div>' +
      '<div class="metric-tile"><div class="metric-lbl">' + uiLabel("已证实/采纳") + '</div><div class="metric-val">' + esc(metrics ? metrics.verified_findings_count : ((summary.counts?.verified || 0) + (summary.counts?.adopted || 0))) + '</div></div>' +
      '<div class="metric-tile"><div class="metric-lbl">' + uiLabel("排队/执行耗时") + '</div><div class="metric-val">' + esc(metrics ? (metrics.queue_seconds_total + "s / " + metrics.execution_seconds_total + "s") : "—") + '</div></div>' +
      '<div class="metric-tile"><div class="metric-lbl">' + uiLabel("Token / 费用") + '</div><div class="metric-val" style="font-size:12px;color:var(--text-3)">' + uiLabel("未知（宿主未上报）") + '</div></div>' +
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
      '<div class="claim-actions">' + btns + '</div>' +
    '</div>';
  }).join("") : '<div class="empty-box">' + uiLabel("暂无分结论记录，可从上方选择任意回复消息拆分单条结论独立核查") + '</div>';

  const claimsCard = '<div class="surface-card" style="display:flex;flex-direction:column;gap:12px">' +
    '<strong>' + uiLabel("按分结论拆解与审核（多数票不等于已证实）") + '</strong>' +
    unverifiedBanner +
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

  return '<div class="container">' +
    renderPipelineBanner(detail) +
    metricsCard +
    claimsCard +
    ledgerCard +
  '</div>';
}

async function handleCollabAction(act, btn, val) {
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
    } else if (val === "quick_review") {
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
    const src = collabCache.draftClaim.source_message_id;
    const txt = (collabCache.draftClaim.claim_text || "").trim();
    if (!src || !txt) { toast(uiLabel("请先选择关联消息并填写结论正文"), true); return true; }
    try {
      await meshPost("/api/missions/" + encodeURIComponent(mid) + "/claims", {
        source_message_id: src,
        claim_text: txt,
        verification_method: (collabCache.draftClaim.verification_method || "").trim()
      });
      collabCache.draftClaim.claim_text = "";
      collabCache.draftClaim.verification_method = "";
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
    const sum = (collabCache.draftLedger.summary || "").trim();
    if (!sum) { toast(uiLabel("请先填写记录摘要"), true); return true; }
    try {
      await meshPost("/api/missions/" + encodeURIComponent(mid) + "/ledger", {
        category: collabCache.draftLedger.category || "decision",
        summary: sum,
        source_message_id: collabCache.draftLedger.source_message_id || null
      });
      collabCache.draftLedger.summary = "";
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
    if (!confirm(uiLabel("确认清理本任务的本地暂存附件目录？仅删除本任务独享的附件副本，不会影响对话记录或原目录文件。"))) return true;
    try {
      const res = await meshPost("/api/missions/" + encodeURIComponent(mid) + "/cleanup-attachments", {});
      toast(uiLabel("已清理附件（移除 ") + (res.removed_bundles || 0) + uiLabel(" 组）"));
      lastMainHash = "";
      await refresh(true);
    } catch (err) { toast(err.message || uiLabel("清理附件失败"), true); }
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
