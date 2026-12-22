"""Modular frontend UI for v1.8.0 isolated Git worktrees, conflict matrix, selective adoption, rollback, and unified tests."""
from __future__ import annotations

WORKTREE_UI = r"""
/* ==========================================================================
   v1.8.0 Controlled Parallel Development (Git Worktrees & Selective Merge)
   ========================================================================== */
const wtCache = {
  byMission: {},
  fetchedAt: {},
  generation: {},
  deliveryPaths: {},
  testCmd: "python -m unittest",
  lastTest: null
};

async function fetchMissionWorktrees(mid, includeDiff, background=false) {
  if (!mid || (background && Date.now()-(wtCache.fetchedAt[mid]||0)<6000)) return;
  const seq=wtCache.generation[mid]=(wtCache.generation[mid]||0)+1;
  const check=wtCache.lastTest?.mission_id===mid && wtCache.lastTest.target==="main" && wtCache.lastTest.preview_id;
  try {
    const resp = await fetch("/api/missions/" + encodeURIComponent(mid) + "/worktrees?diff=" + (includeDiff ? "1" : "0") + (check?"&check_main=1":""));
    const pack=await resp.json();
    if (seq!==wtCache.generation[mid]) return;
    if (!resp.ok || !pack.ok) throw Error(pack.error||uiLabel("工作树状态读取失败"));
    wtCache.byMission[mid]=pack;
    wtCache.fetchedAt[mid]=Date.now();
  } catch (error) {
    if (seq!==wtCache.generation[mid]) return;
    wtCache.byMission[mid]={error:uiNotice(error.message||uiLabel("工作树状态读取失败"))};
    wtCache.fetchedAt[mid]=Date.now();
  }
}

function deliveryForm(mid) {
  return '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">' +
    '<input class="modern-input mono" data-bind="wt-delivery-path" style="min-width:180px;flex:1" placeholder="'+uiLabel("主目录内待核验文件的完整路径")+'" value="'+esc(wtCache.deliveryPaths[mid]||"")+'">' +
    '<button type="button" class="btn sm" data-act="wt-verify">'+uiLabel("核验交付文件")+'</button>' +
    '<small style="flex-basis:100%">'+uiLabel("检查指定文件是否非空，并比对签发时的只读目录快照。文件内容仍需人工审阅。")+'</small></div>';
}

function renderWorktreeSection(detail) {
  const m = detail?.mission;
  if (!m) return "";
  const mid = m.mission_id;
  const pack = wtCache.byMission[mid];
  const iso = pack?.isolation;
  const wts = pack?.worktrees || [];
  const conflicts = pack?.conflicts || { overlapping_files: {}, conflicting_pairs: [], has_line_conflict: false, clean_parallel: true };

  const charteredWriters = (m.charter?.members || []).filter(function(mem) {
    return (mem.allowed_write_paths || []).length > 0;
  });

  const isoBadge = !iso
    ? '<span class="pill-badge">' + uiLabel("点击刷新工作树状态") + '</span>'
    : iso.isolation_mode === "git_worktree"
      ? '<span class="pill-badge ok">' + uiLabel("Git 隔离工作树可用") + '</span>'
      : '<span class="pill-badge warn">' + uiLabel("单一写入者回退模式") + '</span>';

  const overlapWarn = (iso?.ownership_overlaps || []).length ? (
    '<div class="disclosure-box" style="border-color:rgba(245,158,11,0.35);color:var(--warn)">' +
      '<strong>' + uiLabel("章程写入范围重叠提醒：") + '</strong>' +
      iso.ownership_overlaps.map(function(o) {
        return '<div class="mono">' + esc(o.agents.join(" / ")) + " · " + esc(o.paths.join(", ")) + '</div>';
      }).join("") +
    '</div>'
  ) : "";

  const conflictBanner = (conflicts.conflicting_pairs || []).length ? (
    '<div class="alert-banner"><div><strong>' +
      (conflicts.has_line_conflict ? uiLabel("检测到多成员行级合并冲突：") : uiLabel("检测到多成员修改同一文件（暂未冲突，请顺序核验）：")) +
    '</strong>' +
    conflicts.conflicting_pairs.map(function(p) {
      return '<div class="mono" style="margin-top:4px">' + esc(p.agents.join(" <-> ")) + " · " + esc(p.shared_files.join(", ")) +
        (p.line_conflict ? (" [" + uiLabel("行级冲突") + "]") : "") + '</div>';
    }).join("") +
    '</div></div>'
  ) : "";

  const provisionBtns = charteredWriters.length ? charteredWriters.map(function(mem) {
    if (iso?.isolation_mode !== "git_worktree" || ["cancelled","resolved"].includes(m.status) ||
        wts.some(w => w.agent_id===mem.agent && ["active","adopted","rolled_back"].includes(w.status))) return "";
    return '<button type="button" class="btn sm" data-act="wt-provision" data-val="' + esc(mem.agent) + '">' +
      IC.plus + '<span>' + uiLabel("新建工作树 · ") + esc(actorOf(mem.agent).name) + '</span></button>';
  }).join("") : '<span style="font-size:12px;color:var(--text-3)">' + uiLabel("当前章程暂无获授权可写成员（默认全员只读）") + '</span>';

  const wtCards = wts.length ? wts.map(function(wt) {
    const stCls = wt.status === "adopted" ? "ok" : (wt.status === "active" ? "accent" : (wt.status === "rolled_back" ? "warn" : ""));
    const stLbl = {
      active: uiLabel("开发中"),
      adopted: uiLabel("已采纳"),
      rejected: uiLabel("已拒绝"),
      abandoned: uiLabel("已退出丢弃"),
      rolled_back: uiLabel("已回退")
    }[wt.status] || wt.status;
    const dispatchLabel = {
      queued:uiLabel("已派发，等待接单"), running:uiLabel("成员正在执行"),
      pending_confirmation:uiLabel("等待宿主确认"), replied:uiLabel("成员已回复，请核对差异"),
      failed:uiLabel("隔离派发失败，请核对时间线")
    }[wt.dispatch_state] || "";
    const writeNotice = ({
      scope_unconfirmed:uiLabel("客户端未确认工作目录，已在发送前停止"),
      tool_cwd_mismatch:uiLabel("工具实际工作目录与签发范围不一致，请保留只读模式"),
      tool_denied:uiLabel("宿主工具拒绝访问。先核对文件，不要扩大权限"),
      sandbox_unavailable:uiLabel("Codex 隔离环境启动失败，请保留只读模式并检查原会话"),
      write_unverified:uiLabel("本轮没有可核对的变更，请检查原会话和已有文件"),
      reported_incomplete:uiLabel("成员报告写入未完成，请先检查已有文件")
    })[wt.write_failure_kind] || (wt.experimental_write ? uiLabel("Windows Codex 写入仍属实验功能，建议优先只读复核") : "");
    const filesTxt = wt.applied_files?.length ? wt.applied_files.join("\n") : (wt.changed_files || []).length
      ? wt.changed_files.map(function(f) { return f.code + " " + f.file; }).join("\n")
      : uiLabel("暂无文件改动");
    const oosBanner = (wt.out_of_scope_files || []).length
      ? '<div style="color:var(--danger);font-size:11.5px">' + uiLabel("越界修改（禁止采纳）：") + esc(wt.out_of_scope_files.join(", ")) + '</div>'
      : "";
    const testBadge = wt.test_status === "passed"
      ? '<span class="pill-badge ok">' + uiLabel("成员测试通过") + '</span>'
      : wt.test_status === "failed"
        ? '<span class="pill-badge err">' + uiLabel("成员测试失败") + '</span>'
        : wt.test_status === "stale"
          ? '<span class="pill-badge warn">' + uiLabel("改动已变化，请重新测试") + '</span>' : "";
    return '<div class="claim-item">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">' +
        '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
          '<strong>' + esc(actorOf(wt.agent_id).name) + '</strong>' +
          '<span class="pill-badge ' + stCls + '">' + esc(stLbl) + '</span>' +
          testBadge +
          '<span class="mono" style="font-size:10.5px;color:var(--text-3)">' + esc(wt.branch_name) + '</span>' +
        '</div>' +
        '<div style="display:flex;gap:6px;flex-wrap:wrap">' +
          (wt.can_dispatch ? '<button type="button" class="btn sm" data-act="wt-dispatch" data-val="' + esc(wt.agent_id) + '" data-id="' + esc(wt.worktree_id) + '">' + uiLabel("派发到工作树") + '</button>' : '') +
          (wt.can_adopt ? '<button type="button" class="btn primary sm" data-act="wt-adopt" data-preview="' + esc(wt.preview_id) + '" data-val="' + esc(wt.agent_id) + '">' + uiLabel("采纳合并") + '</button>' : '') +
          (wt.status === "active" && wt.allowed_paths?.length && !["queued","running","pending_confirmation"].includes(wt.dispatch_state) ? '<button type="button" class="btn sm" data-act="wt-test" data-val="' + esc(wt.agent_id) + '">' + uiLabel("运行成员测试") + '</button>' : '') +
          (["active","rolled_back"].includes(wt.status) ? '<button type="button" class="btn sm" data-act="wt-reject" data-val="' + esc(wt.agent_id) + '">' + uiLabel("拒绝清理") + '</button>' : '') +
          (wt.status === "active" ? '<button type="button" class="btn sm" data-act="wt-abandon" data-val="' + esc(wt.agent_id) + '">' + uiLabel("标记退出") + '</button>' : '') +
          (wt.can_rollback ? '<button type="button" class="btn sm" data-act="wt-rollback" data-val="' + esc(wt.agent_id) + '">' + uiLabel("安全回退") + '</button>' : '') +
        '</div>' +
      '</div>' +
      '<div class="mono" style="font-size:11px;color:var(--text-3);word-break:break-all">' + esc(wt.worktree_path) + '</div>' +
      (dispatchLabel ? '<small>' + esc(dispatchLabel) + '</small>' : '') +
      (wt.dispatch_error ? '<small>' + esc(uiNotice(wt.dispatch_error)) + '</small>' : '') +
      (writeNotice && wt.status==="active" && wt.allowed_paths?.length ?
        '<div><small style="color:var(--warn)">'+esc(writeNotice)+'</small> '+
        (wt.can_dispatch?'<button class="micro-act" data-act="wt-draft-readonly" data-id="'+esc(wt.worktree_id)+'" data-val="'+esc(wt.agent_id)+'">'+uiLabel("准备只读章程")+'</button>':'')+'</div>':'') +
      (wt.status === "active" && !["codex","dsh"].includes(wt.agent_id) ? '<small>' + uiLabel("该客户端仅支持人工编辑和差异审阅") + '</small>' : '') +
      oosBanner +
      (wt.user_overlap?.length ? '<small>' + uiLabel("主目录存在未提交修改") + ' · ' + esc(wt.user_overlap.join(", ")) + '</small>' : '') +
      (wt.diff_truncated ? '<small>' + uiLabel("差异已截断，请在工作树中核对完整内容") + '</small>' : '') +
      (wt.forbidden_files?.length || wt.symlink_files?.length ? '<small>' + uiLabel("存在不能采纳的文件，请先检查工作树") + '</small>' : '') +
      '<div class="code-block" style="margin:0"><pre>' + esc(filesTxt) + '</pre></div>' +
      (wt.diff_text ? '<div class="code-block" style="margin:0"><div class="code-hdr"><span>WORKTREE DIFF</span><span>' + esc(wt.agent_id) + '</span></div><pre>' + esc(wt.diff_text) + '</pre></div>' : '') +
    '</div>';
  }).join("") : '<div class="empty-box">' + uiLabel("尚未为成员创建隔离工作树。签发带写入范围的章程后可在此按成员隔离开发、预览差异与选择性合并。") + '</div>';

  const lastTestHTML = wtCache.lastTest && wtCache.lastTest.mission_id === mid &&
    (wtCache.lastTest.target === "main" ? (!wtCache.lastTest.preview_id || wtCache.lastTest.preview_id===pack?.main_preview_id) :
      wts.some(w => w.agent_id===wtCache.lastTest.target && w.preview_id===wtCache.lastTest.preview_id)) ? (
    '<div class="code-block" style="margin-top:8px">' +
      '<div class="code-hdr"><span>' + esc(wtCache.lastTest.target === "main" ? uiLabel("主工作区统一测试") : wtCache.lastTest.target) + '</span>' +
      '<span>' + (wtCache.lastTest.passed ? uiLabel("测试通过") : uiLabel("测试失败")) + ' (' + esc(wtCache.lastTest.elapsed_seconds) + 's)</span></div>' +
      '<pre>' + esc(wtCache.lastTest.output || "") + '</pre>' +
    '</div>'
  ) : "";

  return '<div class="surface-card" style="display:flex;flex-direction:column;gap:12px">' +
    '<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">' +
      '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
        '<strong>' + uiLabel("可控并行开发 · 隔离工作树与选择性合并") + '</strong>' +
        isoBadge +
      '</div>' +
      '<button type="button" class="btn sm" data-act="wt-refresh">' + IC.refresh + '<span>' + uiLabel("刷新工作树与冲突") + '</span></button>' +
    '</div>' +
    (pack?.error?'<div role="alert" style="color:var(--warn)">'+esc(pack.error)+'</div>':'')+
    (iso?.reason ? '<div style="font-size:12px;color:var(--text-2)">' + esc(uiNotice(iso.reason)) + '</div>' : '') +
    overlapWarn +
    conflictBanner +
    '<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">' + provisionBtns + '</div>' +
    '<div style="display:flex;flex-direction:column;gap:8px">' + wtCards + '</div>' +
    '<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;padding-top:6px;border-top:1px solid var(--border-subtle)">' +
      '<input type="text" class="modern-input mono" style="flex:1;min-width:220px" data-bind="wt-test-cmd" value="' + esc(wtCache.testCmd) + '" placeholder="python -m unittest" />' +
      '<button type="button" class="btn primary sm" data-act="wt-test" data-val="main">' + uiLabel("合并后运行统一测试") + '</button>' +
    '</div>' +
    lastTestHTML +
    (charteredWriters.length && m.brief?.mounts?.length ? deliveryForm(mid) : "") +
  '</div>';
}

async function handleWorktreeAction(act, btn, val) {
  const mid = activeMissionDetail?.mission?.mission_id;
  if (!mid) return false;
  if (act === "wt-verify") {
    const path=(wtCache.deliveryPaths[mid]||"").trim();
    if (!path) { toast(uiLabel("请填写待核验文件的完整路径"),true); return true; }
    btn.disabled=true;
    try {
      const result=await meshPost("/api/missions/"+encodeURIComponent(mid)+"/verify-delivery",{expected_files:[path]});
      const cause=result.incomplete_reason || result.overlap_errors?.[0] || result.files?.[0]?.reason;
      const detail=result.ok?uiLabel("文件非空，只读目录检查通过"):(cause?uiNotice(cause):uiLabel("只读目录有变化，请核对"));
      toast(detail,!result.ok);
    } catch (error) { toast(uiNotice(error.message),true); }
    finally { if(btn.isConnected)btn.disabled=false; }
    return true;
  }
  if (act === "wt-refresh") {
    await fetchMissionWorktrees(mid, true);
    lastMainHash = "";
    renderUI(true);
    return true;
  }
  if (act === "wt-provision") {
    try {
      await meshPost("/api/missions/" + encodeURIComponent(mid) + "/worktrees", { agent_id: val });
      toast(uiLabel("已创建隔离工作树"));
      await fetchMissionWorktrees(mid, true);
      lastMainHash = "";
      await refresh(true);
    } catch (err) { toast(err.message || uiLabel("创建工作树失败"), true); }
    return true;
  }
  if (act === "wt-draft-readonly") {
    const wt=wtCache.byMission[mid]?.worktrees?.find(w=>w.agent_id===val && w.worktree_id===btn.dataset.id);
    if(!wt?.can_dispatch || activeMissionDetail?.mission?.mission_id!==mid)return true;
    const member=getCharterDraft(activeMissionDetail).members.find(x=>x.agent===val);
    if(!member || !confirm(uiLabel("仅清空这名成员草稿中的写入范围？未重新签发前，原章程和已有文件保持不变。")))return true;
    member.paths="";
    S.missionTab="charter";
    lastMainHash="";
    renderUI(true);
    toast(uiLabel("请核对分工，再确认更新章程"));
    return true;
  }
  if (act === "wt-dispatch") {
    const wt = wtCache.byMission[mid]?.worktrees?.find(w => w.agent_id===val && w.worktree_id===btn.dataset.id);
    if (!wt || !wt.can_dispatch) { toast(uiLabel("请刷新工作树状态"),true); return true; }
    const label=actorOf(val).name+(wt.experimental_write?"\n"+uiLabel("Windows Codex 写入仍属实验功能，建议优先只读复核"):"");
    if (!confirm(label + "\n" + uiLabel("仅授权下列工作树目录。将调用客户端，可能新建会话并消耗额度。确认派发？") +
        "\n" + wt.dispatch_roots.join("\n"))) return true;
    btn.disabled=true;
    try {
      await meshPost("/api/missions/" + encodeURIComponent(mid) + "/worktrees/" + encodeURIComponent(val) + "/dispatch",
        {worktree_id:wt.worktree_id,previous_message_id:wt.dispatch_message_id||""});
      toast(uiLabel("已派发，等待接单"));
      await fetchMissionWorktrees(mid, true);
      lastMainHash = "";
      await refresh(true);
    } catch (err) {
      toast(uiNotice(err.message),true);
    } finally { if (btn.isConnected) btn.disabled=false; }
    return true;
  }
  if (act === "wt-adopt") {
    if (!confirm(uiLabel("确认采纳该成员的授权修改至主工作区？如主工作区存在重叠未提交改动将自动阻止。"))) return true;
    try {
      const res = await meshPost("/api/missions/" + encodeURIComponent(mid) + "/worktrees/" + encodeURIComponent(val) + "/adopt", {preview_id:btn.dataset.preview});
      wtCache.lastTest = null;
      if (res.conflict) toast(res.error || uiLabel("检测到合并冲突"), true);
      else toast(uiLabel("已采纳合并，建议运行统一测试"));
      await fetchMissionWorktrees(mid, true);
      lastMainHash = "";
      await refresh(true);
    } catch (err) { toast(err.message || uiLabel("采纳合并失败"), true); }
    return true;
  }
  if (act === "wt-rollback") {
    if (!confirm(uiLabel("确认安全回退该成员先前采纳的补丁？"))) return true;
    try {
      await meshPost("/api/missions/" + encodeURIComponent(mid) + "/worktrees/" + encodeURIComponent(val) + "/rollback", {});
      wtCache.lastTest = null;
      toast(uiLabel("已安全回退成员补丁"));
      await fetchMissionWorktrees(mid, true);
      lastMainHash = "";
      await refresh(true);
    } catch (err) { toast(err.message || uiLabel("回退失败"), true); }
    return true;
  }
  if (act === "wt-reject" || act === "wt-abandon") {
    const mode = act === "wt-reject" ? "rejected" : "abandoned";
    if (!confirm(uiLabel("确认清理该成员的隔离工作树？未采纳修改将不会进入主工作区。"))) return true;
    try {
      await meshPost("/api/missions/" + encodeURIComponent(mid) + "/worktrees/" + encodeURIComponent(val) + "/discard", { status: mode });
      toast(uiLabel("已清理工作树"));
      await fetchMissionWorktrees(mid, true);
      lastMainHash = "";
      await refresh(true);
    } catch (err) { toast(err.message || uiLabel("清理工作树失败"), true); }
    return true;
  }
  if (act === "wt-test") {
    const cmd = (wtCache.testCmd || "").trim();
    if (!cmd) { toast(uiLabel("请输入测试命令"), true); return true; }
    if (!confirm(uiLabel("此操作将在本机运行项目中的代码。请确认你信任该项目和测试命令。") + "\n" + (val||"main") + " · " + cmd)) return true;
    btn.disabled=true;
    try {
      const res = await meshPost("/api/missions/" + encodeURIComponent(mid) + "/worktrees/test", { target: val || "main", command: cmd });
      wtCache.lastTest = res;
      toast(res.passed ? uiLabel("测试通过") : uiLabel("测试失败"), !res.passed);
      await fetchMissionWorktrees(mid, true);
      lastMainHash = "";
      await refresh(true);
    } catch (err) { toast(err.message || uiLabel("测试执行失败"), true); }
    finally { if(btn.isConnected)btn.disabled=false; }
    return true;
  }
  return false;
}
"""
