"""Modular SPA HTML/JS shell extracted from bridge_gui.py (v2.0)."""
from __future__ import annotations

from mesh_collab_ui import COLLAB_UI
from mesh_controls import CONTROLS
from mesh_i18n import UI_SCRIPT
from mesh_ui_styles import UI_STYLES
from mesh_workspace_ui import WORKSPACE_UI
from mesh_worktree_ui import WORKTREE_UI

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>AI Harness · 多智能体全网状协作总控制台</title>
__MESH_UI_STYLES__
</head>
<body data-palette="deepseek">
  <div class="app-shell" id="appShell">
    <aside class="sidebar" id="sidebarPane"></aside>
    <div class="workspace-wrap">
      <div class="workspace">
        <header class="ws-header" id="wsHeader"></header>
        <div id="updateBannerMount"></div>
        <div id="subnavMount"></div>
        <main class="canvas-scroll" id="mainScroll"></main>
        <div class="composer-dock hidden" id="composerDock">
          <div class="composer-capsule">
            <div id="meshChips" style="display:flex;gap:6px;flex-wrap:wrap"></div>
            <div id="composerReadiness" hidden style="margin-bottom:6px;padding:6px 10px;border-radius:8px;background:rgba(245,158,11,0.1);border:1px solid rgba(245,158,11,0.28);font-size:11.5px;color:var(--warn)"></div>
            <textarea class="composer-textarea" id="composerInput" rows="2" placeholder="以指挥官身份向当前会话成员下达指令…（Enter 发送，Shift + Enter 换行）"></textarea>
            <div id="runtimeComposer" hidden></div>
            <div class="composer-footer">
              <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
                <label class="target-select-wrap">
                  <span style="color:var(--text-3)" data-ui-label="发送至">发送至</span>
                  <select id="recipientSelect"></select>
                </label>
                <button class="micro-act hidden" id="quoteTaskBtn" data-act="quote-mission" data-ui-label="引用任务书">引用任务书</button>
                <button class="micro-act hidden" id="mountRefBtn" data-folder="reference" data-ui-label="@ 目录">@ 目录</button>
                <button class="micro-act" data-act="file-add" title="支持图片、PDF、文件、ZIP，合计 12 MiB" data-ui-title="支持图片、PDF、文件、ZIP，合计 12 MiB" data-ui-label="＋ 附件">＋ 附件</button>
              </div>
              <button class="send-pill-btn" data-act="send-message" id="sendMsgBtn"></button>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>

  <div class="drawer-scrim" id="drawerScrim" data-act="close-settings"></div>
  <aside class="settings-drawer" id="settingsDrawer" aria-hidden="true"></aside>
  <div class="toast-pill" id="toastPill"></div>

<script>
const IC = {
  prism: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/></svg>',
  sidebar: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="3"/><line x1="9" y1="3" x2="9" y2="21"/></svg>',
  plus: '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>',
  settings: '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>',
  chat: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
  sparkles: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z"/></svg>',
  shield: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>',
  diff: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M20 4 8.12 15.88"/><circle cx="18" cy="18" r="3"/><path d="M14.47 14.48 20 20"/></svg>',
  search: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>',
  send: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>',
  check: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>',
  copy: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
  archive: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="21 8 21 21 3 21 3 8"/><rect x="1" y="3" width="22" height="5"/><line x1="10" y1="12" x2="14" y2="12"/></svg>',
  restore: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/></svg>',
  clean: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/></svg>',
  arrowRight: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="5" y1="12" x2="19" y2="12"/><polyline points="12 5 19 12 12 19"/></svg>',
  reply: '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 17 4 12 9 7"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/></svg>',
  close: '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
  refresh: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/></svg>',
  terminal: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>',
  update: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5"/><polyline points="5 12 12 5 19 12"/></svg>',
  chevDown: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>',
  chevUp: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><polyline points="18 15 12 9 6 15"/></svg>',
  userGlyph: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>',
  agyGlyph: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3 4 20h4.5l3.5-8 3.5 8H20L12 3z"/><circle cx="12" cy="18" r="1.5"/></svg>',
  dshGlyph: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12c2.5-4 6.5-6 11-6 4 0 7 2 9 6-2 4-5 6-9 6-4.5 0-8.5-2-11-6z"/><circle cx="15" cy="11" r="1.5"/></svg>',
  codexGlyph: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>'
};

applyLanguage();

/* ==========================================================================
   Persistent Preferences & Live Bus State
   ========================================================================== */
const PREF_KEY = "harness_auto_prefs_v1";
const PALETTE_KEY = "harness_ui_palette_v1";

function loadMissionPrefs() {
  try { return JSON.parse(localStorage.getItem(PREF_KEY) || "{}"); }
  catch (_) { return {}; }
}
function saveMissionPrefs(map) {
  try { localStorage.setItem(PREF_KEY, JSON.stringify(map)); }
  catch (_) {}
}

let missionPrefs = loadMissionPrefs();

const S = {
  palette: (function() { try { return localStorage.getItem(PALETTE_KEY) || "deepseek"; } catch (_) { return "deepseek"; } })(),
  sidebarCollapsed: false,
  initialized: false,
  mode: "new_mission",         // "mission" | "thread" | "new_mission" | "new_agent"
  missionId: null,
  threadId: null,
  missionTab: "dialogue",      // "dialogue" | "proposals" | "charter" | "diff"
  showArchived: false,
  agentFilter: "all",
  searchQuery: "",
  expandAll: false,
  expandedMap: {},
  expandedProp: {},
  highlightMsgId: null,
  settingsOpen: false,
  settingsTab: "connect",      // "connect" | "topology" | "audit"
  showEnvForm: false,
  showUndetectedAgents: false,
  connectingTarget: null,
  envDraft: null,
  newMission: {
    title: "", goal: "", scope: "", accept: "", paths: "", workdir: "",
    parts: [],
    workflowMode: "full_team",
    preset: "",
    includeReview: true,
    anonymousReview: false,
    lead: "antigravity",
    dispatch: "interactive"
  },
  newAgent: { id: "", name: "", color: "#f97316", transport: "mcp_stdio", role: null },
  createdAgentResult: null,
  charterDraftByMission: {},
  diffCacheByMission: {},
  trackQuery: "",
  trackResult: null,
  recoveryReport: null,
  updateBannerDismissed: false,
  checkingUpdates: false
};

let overviewData = {
  bus: { total_messages: 0, total_threads: 0 },
  agents: [],
  all_known_agents: [],
  discovered_agents: [],
  agent_auto_sync: {},
  presence: {},
  update_status: null,
  integrations: {},
  missions: [],
  threads: [],
  config: { bridge_root: "", codex_exe: "" }
};
let agentsById = {};
let activeMissionDetail = null;
let activeThreadDetail = null;

let lastSidebarHash = "";
let lastHeaderHash = "";
let lastUpdateBannerHash = null;
let lastSubnavHash = "";
let lastMainHash = "";
let lastDrawerHash = "";
let lastRecipientSig = "";
let isComposingIME = false;
let updateAutoCheckFired = false;

const ESC_MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, function(c) { return ESC_MAP[c]; });
}

function fmtTime(ts) {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleTimeString(uiLanguage, { hour12: false });
}

function actorOf(id) {
  if (id === "user") {
    return { id: "user", name: uiLabel("指挥官 (User)"), role: uiLabel("人类决策总控"), color: "#f59e0b", grad: "linear-gradient(135deg, #f59e0b, #ea580c)", glyph: IC.userGlyph };
  }
  if (id === "broadcast") {
    return { id: "broadcast", name: uiLabel("全员广播"), role: uiLabel("Mesh 全节点"), color: "#38bdf8", grad: "linear-gradient(135deg, #0ea5e9, #38bdf8)", glyph: IC.prism };
  }
  var ag = agentsById[id];
  var c = /^#[0-9a-f]{6}$/i.test(ag?.color || "") ? ag.color : (id === "antigravity" ? "#4d6bfe" : id === "dsh" ? "#10b981" : id === "codex" ? "#8b5cf6" : "#64748b");
  var glyph = id === "antigravity" ? IC.agyGlyph : id === "dsh" ? IC.dshGlyph : id === "codex" ? IC.codexGlyph : IC.prism;
  return {
    id: id,
    name: ag?.display_name || id,
    role: ag?.default_role || uiLabel("协作智能体"),
    color: c,
    grad: "linear-gradient(135deg, " + c + ", " + c + "cc)",
    glyph: glyph
  };
}

function emblemHTML(id, sizeCls) {
  var a = actorOf(id);
  return '<span class="ag-emblem ' + (sizeCls || "") + '" style="background:' + a.grad + '">' + a.glyph + '</span>';
}

function toast(msg, isErr, duration=2500) {
  var el = document.getElementById("toastPill");
  var col = isErr ? "var(--danger)" : "var(--ok)";
  el.innerHTML = '<span style="color:' + col + ';display:inline-flex">' + IC.check + '</span><span>' + esc(uiNotice(msg)) + '</span>';
  el.classList.add("show");
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(function() { el.classList.remove("show"); }, duration);
}

function copyTextRaw(text, label) {
  if (navigator.clipboard) {
    navigator.clipboard.writeText(text).then(function() {
      toast(label || uiLabel("已复制到剪贴板"));
    }).catch(function() { toast(label || uiLabel("已复制")); });
  } else {
    toast(label || uiLabel("已复制"));
  }
}

/* ==========================================================================
   Safe Rich Markdown & Code Block Renderer
   ========================================================================== */
const FENCE = String.fromCharCode(96, 96, 96);

function formatInline(text) {
  var safe = esc(text);
  safe = safe.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  safe = safe.replace(/`([^`]+)`/g, '<code class="ic">$1</code>');
  return safe;
}

function renderTextSegment(seg) {
  var blocks = seg.split(/\n{2,}/).filter(function(b) { return b.trim(); });
  return blocks.map(function(block) {
    var lines = block.split("\n");
    if (lines.length === 1 && /^#{1,4}\s+/.test(lines[0])) {
      return "<h4>" + formatInline(lines[0].replace(/^#{1,4}\s+/, "")) + "</h4>";
    }
    if (lines.every(function(l) { return /^\s*[-*]\s+/.test(l) || !l.trim(); })) {
      var items = lines.filter(function(l) { return l.trim(); }).map(function(l) {
        return "<li>" + formatInline(l.replace(/^\s*[-*]\s+/, "")) + "</li>";
      }).join("");
      return "<ul>" + items + "</ul>";
    }
    return "<p>" + lines.map(function(l) {
      if (/^#{1,4}\s+/.test(l)) return "<strong>" + formatInline(l.replace(/^#{1,4}\s+/, "")) + "</strong>";
      return formatInline(l);
    }).join("<br/>") + "</p>";
  }).join("");
}

function renderMarkdown(raw) {
  var src = String(raw || "");
  var parts = [];
  var idx = 0;
  while (true) {
    var open = src.indexOf(FENCE, idx);
    if (open < 0) { parts.push({ type: "text", content: src.slice(idx) }); break; }
    if (open > idx) parts.push({ type: "text", content: src.slice(idx, open) });
    var close = src.indexOf(FENCE, open + 3);
    if (close < 0) { parts.push({ type: "text", content: src.slice(open) }); break; }
    var inside = src.slice(open + 3, close);
    var firstNl = inside.indexOf("\n");
    var lang = "code";
    var codeBody = inside;
    if (firstNl >= 0) {
      var maybeLang = inside.slice(0, firstNl).trim();
      if (/^[a-zA-Z0-9_+-]{1,18}$/.test(maybeLang)) lang = maybeLang;
      codeBody = inside.slice(firstNl + 1);
    }
    codeBody = codeBody.replace(/^\n+|\n+$/g, "");
    parts.push({ type: "code", lang: lang.toUpperCase(), content: codeBody });
    idx = close + 3;
  }

  return parts.map(function(p) {
    if (p.type === "code") {
      var enc = encodeURIComponent(p.content);
      return '<div class="code-block">' +
        '<div class="code-hdr"><span>' + esc(p.lang) + '</span>' +
        '<button class="micro-act" data-act="copy-raw" data-val="' + enc + '">' + IC.copy + uiLabel(" 复制代码") + '</button></div>' +
        '<pre>' + esc(p.content) + '</pre></div>';
    }
    return renderTextSegment(p.content);
  }).join("");
}

/* ==========================================================================
   Frontend Automated Mission Pipeline Coordinator (Zero Backend Modification)
   ========================================================================== */
function getMissionPref(mid) {
  return missionPrefs[mid] || { auto: false, includeReview: true, lead: "antigravity", dispatchMode: "interactive", candidatePaths: "" };
}

function setMissionPref(mid, patch) {
  var cur = getMissionPref(mid);
  missionPrefs[mid] = Object.assign({}, cur, patch);
  saveMissionPrefs(missionPrefs);
}

// Only the backend worker advances persisted missions. An older browser tab
// must not resume a paused policy or start another review from local storage.

/* ==========================================================================
   Sidebar, Header & Sub-Navigation Renderers
   ========================================================================== */
const MISSION_STATUS_MAP = {
  draft: ["草稿", ""],
  proposing: ["自动出方案中", "accent"],
  proposal_failed: ["方案失败", "warn"],
  review_failed: ["互评失败", "warn"],
  proposals_ready: ["方案已就绪", "ok"],
  reviewing: ["交叉互评中", "warn"],
  ready_to_approve: ["待定稿签发", "accent"],
  executing: ["对话执行中", "ok"],
  cancelled: ["已取消", ""],
  resolved: ["已结项", ""]
};

function renderSidebar() {
  var mList = overviewData.missions || [];
  var mItems = mList.length ? mList.map(function(ms) {
    var active = S.mode === "mission" && S.missionId === ms.mission_id;
    var stInfo = MISSION_STATUS_MAP[ms.status] || [ms.status, ""];
    var dotCls = ms.status === "executing" ? "executing" : (ms.status === "resolved" ? "resolved" : "reviewing");
    var subLead = ms.lead ? ("Lead " + actorOf(ms.lead).name) : ms.mission_id;
    return '<button class="nav-item ' + (active ? "active" : "") + '" data-act="select-mission" data-val="' + esc(ms.mission_id) + '">' +
      '<span class="status-dot ' + dotCls + '"></span>' +
      '<span class="nav-item-body">' +
        '<span class="nav-item-title">' + esc(ms.title) + '</span>' +
        '<span class="nav-item-sub">' + esc(uiLabel(stInfo[0])) + ' · ' + esc(subLead) + '</span>' +
      '</span>' +
    '</button>';
  }).join("") : '<div class="empty-box" style="padding:16px 10px;font-size:12px">' + uiLabel("暂无协作任务书") + '</div>';

  var tList = overviewData.threads || [];
  var tItems = tList.length ? tList.map(function(t) {
    var active = S.mode === "thread" && S.threadId === t.thread_id;
    var isArch = t.status === "archived";
    return '<div class="nav-item ' + (active ? "active" : "") + '" data-act="select-thread" data-val="' + esc(t.thread_id) + '" style="cursor:pointer">' +
      '<span style="color:var(--text-3);display:inline-flex">' + IC.chat + '</span>' +
      '<span class="nav-item-body">' +
        '<span class="nav-item-title">' + esc(t.title) + '</span>' +
        '<span class="nav-item-sub">' + esc(t.thread_id) + ' · ' + uiCount(t.message_count || 0, " 条消息", "message") + '</span>' +
      '</span>' +
      '<button class="hover-act" title="' + (isArch ? uiLabel("恢复至活跃列表") : uiLabel("归档隐藏")) + '" data-act="toggle-archive" data-val="' + esc(t.thread_id) + '" data-arch="' + (isArch ? "0" : "1") + '">' +
        (isArch ? IC.restore : IC.archive) +
      '</button>' +
    '</div>';
  }).join("") : '<div class="empty-box" style="padding:16px 10px;font-size:12px">' + (S.showArchived ? uiLabel("暂无已归档线程") : uiLabel("暂无活跃线程")) + '</div>';

  var ags = overviewData.agents || [];
  var disc = overviewData.discovered_agents || [];
  var detCnt = disc.filter(function(d) { return d.detected; }).length;
  var onlineCnt = ags.filter(function(a) {
    if (overviewData.agent_auto_sync?.[a.agent_id]) return agentSyncListening(a.agent_id);
    var st = overviewData.presence?.[a.agent_id]?.status || "offline";
    return st === "listening" || st === "online";
  }).length;
  var dots = ags.map(function(a) { return '<i style="background:' + esc(a.color || "#4d6bfe") + '"></i>'; }).join("");

  return '<div class="brand-row">' +
      '<div class="brand-id">' +
        '<span class="brand-mark">' + IC.prism + '</span>' +
        '<div class="brand-text"><strong>AI Harness</strong><span>Mesh Console</span></div>' +
      '</div>' +
      '<button class="icon-btn" title="' + uiLabel("收起侧边栏") + '" data-act="toggle-sidebar">' + IC.sidebar + '</button>' +
    '</div>' +
    '<button class="new-mission-cta" data-act="open-new-mission">' + IC.plus + '<span>' + uiLabel("新建协作任务书") + '</span></button>' +
    '<button class="nav-item ' + (S.mode === "agent_hub" ? "active" : "") + '" style="margin:6px 0 2px;border:1px solid var(--border-default)" data-act="open-agent-hub">' +
      '<span style="color:var(--accent);display:inline-flex">' + IC.sparkles + '</span>' +
      '<span class="nav-item-body">' +
        '<span class="nav-item-title">' + uiLabel("本机智能体接入中心") + '</span>' +
        '<span class="nav-item-sub">' + uiLabel("已入网 ") + ags.length + uiLabel(" / 本机已识别 ") + detCnt + '</span>' +
      '</span>' +
    '</button>' +
    '<div class="nav-scroll">' +
      '<div class="nav-group">' +
        '<div class="nav-group-hdr"><span>' + uiLabel("任务中心 (MISSIONS)") + '</span><span class="mono">' + mList.length + '</span></div>' +
        mItems +
      '</div>' +
      '<div class="nav-group">' +
        '<div class="nav-group-hdr">' +
          '<span>' + uiLabel("网状线程 (") + tList.length + ')</span>' +
          '<div class="nav-group-actions">' +
            '<button class="mini-pill ' + (!S.showArchived ? "on" : "") + '" data-act="set-arch-view" data-val="0">' + uiLabel("活跃") + '</button>' +
            '<button class="mini-pill ' + (S.showArchived ? "on" : "") + '" data-act="set-arch-view" data-val="1">' + uiLabel("已归档") + '</button>' +
            '<button class="icon-btn" style="width:22px;height:22px" title="' + uiLabel("一键归档非任务测试线程") + '" data-act="archive-tests">' + IC.clean + '</button>' +
          '</div>' +
        '</div>' +
        tItems +
      '</div>' +
    '</div>' +
    '<div class="sidebar-footer">' +
      '<button class="mesh-pill" data-act="open-settings">' +
        '<span class="avatar-stack">' + dots + '</span>' +
        '<span>' + onlineCnt + '/' + ags.length + uiLabel(" 节点在线 · 总消息 ") + (overviewData.bus?.total_messages || 0) + '</span>' +
      '</button>' +
      '<button class="icon-btn" style="width:34px;height:34px;border:1px solid var(--border-subtle);background:var(--surface-1)" title="' + uiLabel("设置与运行态") + '" data-act="open-settings">' +
        IC.settings +
      '</button>' +
    '</div>';
}

function renderHeader() {
  var expandBtn = S.sidebarCollapsed
    ? '<button class="icon-btn" title="' + uiLabel("展开侧边栏") + '" data-act="toggle-sidebar">' + IC.sidebar + '</button>'
    : '';

  var titleHTML = "";
  if (S.mode === "mission" && activeMissionDetail?.mission) {
    var m = activeMissionDetail.mission;
    var stInfo = MISSION_STATUS_MAP[m.status] || [m.status, ""];
    titleHTML = '<span class="ws-title">' + esc(m.title) + '</span>' +
      '<span class="pill-badge ' + stInfo[1] + '">' + esc(uiLabel(stInfo[0])) + '</span>' +
      (m.lead ? '<span class="pill-badge accent">Lead · ' + esc(actorOf(m.lead).name) + '</span>' : '');
  } else if (S.mode === "thread" && activeThreadDetail?.thread) {
    var th = activeThreadDetail.thread;
    titleHTML = '<span class="ws-title">' + esc(th.title) + '</span><span class="pill-badge mono">' + esc(th.thread_id) + '</span>';
  } else if (S.mode === "new_mission") {
    titleHTML = '<span class="ws-title">' + uiLabel("新建多智能体协作任务书") + '</span><span class="pill-badge accent">' + uiLabel("第 2 步 · 按任务二次编队") + '</span>';
  } else if (S.mode === "agent_hub") {
    titleHTML = '<span class="ws-title">' + uiLabel("本机智能体自动识别与入网总闸") + '</span><span class="pill-badge ok">' + uiLabel("第 1 步 · 开启接入即入网") + '</span>';
  } else if (S.mode === "new_agent") {
    titleHTML = '<span class="ws-title">' + uiLabel("自定义接入其他智能体") + '</span>';
  } else {
    titleHTML = '<span class="ws-title">' + uiLabel("AI Harness 多智能体协作总台") + '</span>';
  }

  var palettes = [
    ["deepseek", uiLabel("深海暗夜")],
    ["obsidian", uiLabel("曜石纯黑")],
    ["porcelain", uiLabel("极简白昼")]
  ].map(function(p) {
    return '<button class="seg-btn ' + (S.palette === p[0] ? "on" : "") + '" data-act="set-palette" data-val="' + p[0] + '">' + p[1] + '</button>';
  }).join("");

  var upd = overviewData.update_status;
  var updState = upd?.install_state?.state || "idle";
  var updPct = Number(upd?.install_state?.percent || 0);
  var quickUpdateBtn = "";
  if (upd && upd.show_quick_button && upd.latest_version) {
    if (upd.restart_ready) {
      quickUpdateBtn = '<button class="btn sm update-quick-btn is-ready" data-act="open-update-dialog" data-update-quick="1" data-update-ready="1" aria-label="' +
        esc(uiLabel("重启以更新 v") + (upd.staged_version || upd.latest_version)) + '">' + IC.refresh + '<span>' +
        uiLabel("重启以更新 v") + esc(upd.staged_version || upd.latest_version) + '</span></button>';
    } else if (updState === "downloading" || updState === "verifying") {
      quickUpdateBtn = '<button class="btn sm update-quick-btn" data-act="open-update-dialog" data-update-quick="1">' +
        IC.update + '<span>' + uiLabel("下载更新 ") + updPct + '%</span></button>';
    } else {
      quickUpdateBtn = '<button class="btn sm update-quick-btn" data-act="open-update-dialog" data-update-quick="1" aria-label="' +
        esc(uiLabel("发现新版本 v") + upd.latest_version) + '">' + IC.update + '<span>' +
        uiLabel("更新 v") + esc(upd.latest_version) + '</span></button>';
    }
  }

  return '<div class="ws-title-group">' + expandBtn + titleHTML + '</div>' +
    '<div class="ws-actions">' +
      quickUpdateBtn +
      '<div class="seg-ctrl palette-seg">' + palettes + '</div>' +
      languageOptions(true) +
      '<button class="btn sm" data-act="open-settings" aria-label="' + uiLabel("设置与运行态") + '">' + IC.settings + '<span>' + uiLabel("设置与运行态") + '</span></button>' +
    '</div>';
}

function safeGitHubHref(url) {
  var u = String(url || "").trim();
  if (!u || /[\\\s%]/.test(u)) return "";
  try {
    var parsed = new URL(u);
    if (parsed.origin !== "https://github.com" || parsed.search || parsed.hash) return "";
    if (!/^\/dayi233\/ai-harness-mesh\/releases\/(?:tag\/v?\d{1,5}\.\d{1,5}\.\d{1,5}|download\/v?\d{1,5}\.\d{1,5}\.\d{1,5}\/[A-Za-z0-9._-]+|latest)$/i.test(parsed.pathname)) return "";
    return parsed.href;
  } catch (_) {
    return "";
  }
}

function fmtDateShort(ts) {
  if (!ts) return "";
  try {
    return new Date(ts * 1000).toLocaleDateString(uiLanguage);
  } catch (_) {
    return "";
  }
}

function renderUpdateBanner() {
  var upd = overviewData.update_status;
  if (!upd || !upd.show_banner || !upd.latest_version || S.updateBannerDismissed) return "";
  var ist = upd.install_state || {};
  var isBusy = ist.state === "downloading" || ist.state === "verifying";
  var leftBadge = upd.restart_ready
    ? '<span class="pill-badge ok">' + IC.check + '<span>v' + esc(upd.staged_version || upd.latest_version) + uiLabel(" 已就绪（签名已验）") + '</span></span>'
    : '<span class="pill-badge ok">' + IC.update + '<span>' + uiLabel("发现新版本 v") + esc(upd.latest_version) + '</span></span>';
  var leftSub = isBusy
    ? '<span style="color:var(--accent)">' + esc(ist.message || uiLabel("下载与校验中…")) + ' (' + Number(ist.percent || 0) + '%)</span>'
    : '<span style="color:var(--text-2)">' + uiLabel("当前 v") + esc(upd.current_version || "") + '</span>';
  var primaryAction = upd.restart_ready
    ? '<button class="btn primary sm" data-act="apply-staged-update">' + IC.refresh + '<span>' + uiLabel("立即重启并更新") + '</span></button>' +
      '<button class="btn sm" data-act="open-update-dialog">' + uiLabel("查看详情") + '</button>'
    : (upd.can_stage_now
        ? '<button class="btn primary sm" data-act="stage-update" ' + (isBusy ? "disabled" : "") + '>' + IC.update + '<span>' + (isBusy ? (uiLabel("下载更新 ") + Number(ist.percent || 0) + '%') : uiLabel("一键下载更新")) + '</span></button>' +
          '<button class="btn sm" data-act="open-update-dialog">' + uiLabel("查看详情") + '</button>'
        : '<button class="btn primary sm" data-act="open-update-dialog">' + uiLabel("查看并更新") + '</button>');

  return '<div class="update-banner" data-update-banner="1" role="status">' +
    '<div class="update-banner-left">' + leftBadge + leftSub + '</div>' +
    '<div class="update-banner-actions">' +
      primaryAction +
      '<button class="btn sm" data-act="update-snooze" data-val="30">' + uiLabel("30 天不提醒") + '</button>' +
      '<button class="btn sm" data-act="update-notify-mode" data-val="button_only">' + uiLabel("长期关闭推送") + '</button>' +
      '<button class="icon-btn" title="' + uiLabel("本次关闭") + '" aria-label="' + uiLabel("本次关闭") + '" data-act="dismiss-update-banner">' + IC.close + '</button>' +
    '</div>' +
  '</div>';
}

function openUpdateDialog() {
  var upd = overviewData.update_status;
  if (!upd || !upd.update_available || !upd.latest_version) {
    toast(uiLabel("当前版本已是最新，暂无可用更新"));
    return;
  }
  var ist = upd.install_state || {};
  var isBusy = ist.state === "downloading" || ist.state === "verifying";
  var targetVer = upd.staged_version || upd.latest_version;
  var relUrl = safeGitHubHref(upd.release_url);
  var zipUrl = safeGitHubHref(upd.windows_zip_url);
  var shaUrl = safeGitHubHref(upd.sha256_url);
  var pubStr = upd.published_at ? String(upd.published_at).slice(0, 10) : "";
  var notesHTML = upd.release_notes
    ? '<div><div class="field-lbl" style="margin-bottom:5px">' + uiLabel("更新说明") + '</div><div class="update-notes-box">' + esc(upd.release_notes) + '</div></div>'
    : '';
  var progressHTML = isBusy
    ? '<div style="display:flex;flex-direction:column;gap:6px"><div style="font-size:12px;color:var(--accent)">' +
        esc(ist.message || uiLabel("下载与校验中…")) + ' · ' + Number(ist.percent || 0) + '%</div>' +
        '<div class="update-progress-track"><div class="update-progress-fill" style="width:' + Math.min(100, Number(ist.percent || 0)) + '%"></div></div></div>'
    : (ist.state === "error" && ist.error
        ? '<div style="font-size:12px;color:var(--danger)">' + uiLabel("上次校验失败：") + esc(uiNotice(ist.error)) + '</div>'
        : '');

  var hotActionHTML = "";
  var policyHint = uiLabel("更新完全由您自主决定，客户端不会自动下载或覆盖本机程序。替换前建议保留本机数据目录并核对 SHA256SUMS.txt。");
  if (upd.restart_ready) {
    hotActionHTML = '<div style="display:flex;flex-wrap:wrap;gap:8px">' +
      '<button type="button" class="btn primary sm" data-upd-action="apply">' + IC.refresh + '<span>' + uiLabel("立即重启并更新至 v") + esc(targetVer) + '</span></button>' +
    '</div>';
    policyHint = uiLabel("已通过官方 Ed25519 签名与 SHA-256 校验，点击重启后将自动备份数据库、替换程序并重新启动。");
  } else if (upd.can_stage_now) {
    hotActionHTML = '<div style="display:flex;flex-wrap:wrap;gap:8px">' +
      '<button type="button" class="btn primary sm" data-upd-action="stage" ' + (isBusy ? "disabled" : "") + '>' + IC.update + '<span>' +
        (isBusy ? (uiLabel("下载更新 ") + Number(ist.percent || 0) + '%') : uiLabel("下载并校验更新（重启生效）")) +
      '</span></button>' +
    '</div>';
    policyHint = uiLabel("下载过程将自动校验官方 Ed25519 签名与 SHA-256，校验通过后仅在您点击「重启」时才切换版本，不会中断当前操作。");
  } else if (!upd.can_hot_update) {
    policyHint = uiLabel("当前为源码运行模式，可前往发布页下载或通过 git pull 更新；Windows 独立打包版支持一键下载并重启热更。");
  }

  var dlRow = '<div style="display:flex;flex-wrap:wrap;gap:8px">' +
    (relUrl ? '<a class="btn ' + (hotActionHTML ? "" : "primary ") + 'sm" href="' + esc(relUrl) + '" target="_blank" rel="noopener noreferrer">' + IC.update + '<span>' + uiLabel("前往官方发布页下载") + '</span></a>' : '') +
    (zipUrl ? '<a class="btn sm" href="' + esc(zipUrl) + '" target="_blank" rel="noopener noreferrer">' + uiLabel("下载 Windows 压缩包") + '</a>' : '') +
    (shaUrl ? '<a class="btn sm" href="' + esc(shaUrl) + '" target="_blank" rel="noopener noreferrer">' + uiLabel("下载 SHA256SUMS.txt") + '</a>' : '') +
  '</div>';
  var body =
    '<div class="kv-list">' +
      '<div class="kv-item"><span>' + uiLabel("当前版本") + '</span><span class="mono">v' + esc(upd.current_version || "") + '</span></div>' +
      '<div class="kv-item"><span>' + uiLabel("最新版本") + '</span><span class="mono" style="color:var(--ok);font-weight:650">v' + esc(targetVer) + '</span></div>' +
      (pubStr ? '<div class="kv-item"><span>' + uiLabel("发布日期") + '</span><span class="mono">' + esc(pubStr) + '</span></div>' : '') +
    '</div>' +
    progressHTML +
    notesHTML +
    hotActionHTML +
    dlRow +
    '<div style="font-size:11.5px;color:var(--text-3);line-height:1.5">' + policyHint + '</div>' +
    '<div>' +
      '<div class="field-lbl" style="margin-bottom:6px">' + uiLabel("提醒控制") + '</div>' +
      '<div style="display:flex;flex-wrap:wrap;gap:6px">' +
        '<button type="button" class="mini-pill" data-upd-pref="snooze" data-days="30">' + uiLabel("暂缓 30 天") + '</button>' +
        '<button type="button" class="mini-pill" data-upd-pref="snooze" data-days="90">' + uiLabel("暂缓 90 天") + '</button>' +
        '<button type="button" class="mini-pill" data-upd-pref="snooze" data-days="365">' + uiLabel("暂缓 1 年") + '</button>' +
        '<button type="button" class="mini-pill" data-upd-pref="mode" data-mode="button_only">' + uiLabel("仅保留快捷按钮") + '</button>' +
        '<button type="button" class="mini-pill" data-upd-pref="mode" data-mode="off">' + uiLabel("长期关闭自动检查") + '</button>' +
        '<button type="button" class="mini-pill" data-upd-pref="skip" data-ver="' + esc(targetVer) + '">' + uiLabel("跳过此版本") + '</button>' +
      '</div>' +
    '</div>' +
    '<div style="display:flex;justify-content:flex-end"><button type="button" class="btn sm" data-upd-close="1">' + uiLabel("关闭") + '</button></div>';

  var dlg = meshDialog(uiLabel("软件版本更新") + " · v" + targetVer, body);
  dlg.addEventListener("click", async function(ev) {
    var closeBtn = ev.target.closest("[data-upd-close]");
    if (closeBtn) { dlg.close(); return; }
    var actBtn = ev.target.closest("[data-upd-action]");
    if (actBtn) {
      actBtn.disabled = true;
      var aKind = actBtn.dataset.updAction;
      if (aKind === "stage") {
        await triggerStageUpdate();
        dlg.close();
      } else if (aKind === "apply") {
        var ok = await triggerApplyUpdate();
        if (ok) dlg.close();
        else actBtn.disabled = false;
      }
      return;
    }
    var pBtn = ev.target.closest("[data-upd-pref]");
    if (!pBtn) return;
    pBtn.disabled = true;
    try {
      var kind = pBtn.dataset.updPref;
      if (kind === "snooze") {
        await applyUpdatePreference({ snooze_days: Number(pBtn.dataset.days || 30) }, uiLabel("已设置暂缓提醒 ") + pBtn.dataset.days + uiLabel(" 天（顶部快捷更新按钮仍可使用）"));
      } else if (kind === "mode") {
        var mVal = pBtn.dataset.mode;
        await applyUpdatePreference({ notify_mode: mVal }, mVal === "off" ? uiLabel("已长期关闭自动更新检查，可在设置中随时手动检查") : uiLabel("已暂停更新推送提醒（有新版本时仍可在顶部快捷更新）"));
      } else if (kind === "skip") {
        var ver = pBtn.dataset.ver;
        await applyUpdatePreference({ skip_version: ver }, uiLabel("已跳过版本 v") + ver + uiLabel("，出现更新的版本时会再次提示"));
      }
      dlg.close();
    } catch (err) {
      toast(uiNotice(err.message), true);
      pBtn.disabled = false;
    }
  });
}

async function triggerStageUpdate() {
  try {
    var res = await meshPost("/api/updates/stage", {});
    if (res.update_status) overviewData.update_status = res.update_status;
    lastHeaderHash = "";
    lastUpdateBannerHash = null;
    lastDrawerHash = "";
    renderUI(false);
    toast(uiLabel("已开始在后台下载并校验更新包，完成后顶栏将提示重启生效"));
  } catch (err) {
    toast(uiNotice(err.message || uiLabel("启动更新失败")), true);
  }
}

async function triggerApplyUpdate() {
  var upd = overviewData.update_status;
  var targetVer = upd?.staged_version || upd?.latest_version || "";
  if (!confirm(uiLabel("确认立即重启应用并切换至 v") + targetVer + uiLabel("？系统将自动备份本地数据库并替换程序文件，随后自动重新启动。"))) {
    return false;
  }
  try {
    await meshPost("/api/updates/apply", {});
    toast(uiLabel("正在退出当前实例并切换至新版，稍后将自动重新打开…"), false, 8000);
    return true;
  } catch (err) {
    toast(uiNotice(err.message || uiLabel("重启更新失败")), true);
    return false;
  }
}

async function applyUpdatePreference(payload, okMsg) {
  var res = await meshPost("/api/updates/preferences", payload);
  if (res.update_status) overviewData.update_status = res.update_status;
  lastHeaderHash = "";
  lastUpdateBannerHash = null;
  lastDrawerHash = "";
  renderUI(false);
  if (okMsg) toast(okMsg);
}

async function triggerUpdateCheck(force) {
  if (S.checkingUpdates) return;
  S.checkingUpdates = true;
  lastDrawerHash = "";
  if (force) renderUI(false);
  try {
    var res = await meshPost("/api/updates/check", { force: !!force });
    if (res.update_status) overviewData.update_status = res.update_status;
    if (force) {
      if (!res.ok) {
        toast(uiNotice(res.error || uiLabel("检查更新失败")), true);
      } else if (res.update_status?.update_available) {
        S.updateBannerDismissed = false;
        toast(uiLabel("发现新版本，可点击顶部快捷按钮或此处查看"));
      } else {
        toast(uiLabel("已检查：当前已是最新版本"));
      }
    }
  } catch (err) {
    if (force) toast(uiNotice(err.message || uiLabel("检查更新失败")), true);
  } finally {
    S.checkingUpdates = false;
    lastHeaderHash = "";
    lastUpdateBannerHash = null;
    lastDrawerHash = "";
    renderUI(false);
  }
}

function renderSubnav() {
  if (S.mode !== "mission" || !activeMissionDetail?.mission) return "";
  var m = activeMissionDetail.mission;
  var msgCnt = (activeMissionDetail.messages || []).length;
  var pCnt = (activeMissionDetail.proposals || []).length;
  var rCnt = (activeMissionDetail.reviews || []).length;
  var unvCnt = (activeMissionDetail.claims_summary?.needs_verification || []).length;
  var tabs = [
    { id: "dialogue", label: uiLabel("智能体对话"), icon: IC.chat, cnt: msgCnt },
    { id: "proposals", label: uiLabel("方案与互评"), icon: IC.sparkles, cnt: pCnt + "/" + rCnt },
    { id: "claims", label: uiLabel("证据与分结论"), icon: IC.check, cnt: unvCnt || null },
    { id: "charter", label: uiLabel("配队与章程"), icon: IC.shield, cnt: m.charter ? uiLabel("已签发") : null },
    { id: "diff", label: uiLabel("代码变更审阅"), icon: IC.diff, cnt: null }
  ];
  return '<div class="subnav-bar"><div class="subnav-inner">' +
    tabs.map(function(tb) {
      return '<button class="subtab ' + (S.missionTab === tb.id ? "on" : "") + '" data-act="set-mission-tab" data-val="' + tb.id + '">' +
        tb.icon + '<span>' + tb.label + '</span>' +
        (tb.cnt !== null ? '<span class="subtab-cnt">' + esc(tb.cnt) + '</span>' : '') +
      '</button>';
    }).join("") +
  '</div></div>';
}

/* ==========================================================================
   Pipeline Stepper & Dialogue View
   ========================================================================== */
function renderPipelineBanner(detail) {
  if (!detail || !detail.mission) return "";
  var m = detail.mission;
  var pol = getEffectivePolicy(detail);
  var pref = Object.assign({}, getMissionPref(m.mission_id), {
    auto: pol.auto_advance,
    includeReview: pol.include_review,
    dispatchMode: pol.dispatch_mode
  });
  var incRev = pref.includeReview !== false;
  var st = m.status;
  var pCnt = (detail.proposals || []).length;
  var rCnt = (detail.reviews || []).length;

  // Map mission status to numeric stage
  var failedPhase = {proposal_failed:"proposal", review_failed:"review", proposing:"proposal", reviewing:"review"}[st];
  if(st==="resolved" || st==="cancelled")
    return '<div class="pipeline-bar"><strong>'+(st==="resolved"?uiLabel("已验收结项"):uiLabel("已取消后续编排"))+'</strong><span>' + uiLabel("记录保留，已接单的宿主仍可能回传。") + '</span></div>';
  const button=(op,text,id="")=>'<button class="btn" data-act="mission-'+op+'" data-val="'+esc(id)+'">'+esc(text)+'</button>';
  const over=(detail.jobs||[]).filter(j=>j.overflow).map(j=>esc(j.agent)+" "+esc(j.overflow)).join("、");
  const cancel=(over?'<span class="pill-badge warn">' + uiLabel("超字数 · ")+over+uiLabel(" · 请人工核对") + '</span>':"")+button("cancel",uiLabel("取消任务"));
  const controls=(detail.jobs||[]).filter(j=>(j.phase===failedPhase || (failedPhase==="proposal" && (String(j.phase||"").startsWith("stage:") || j.phase==="master_decompose" || j.phase==="master_synthesis"))) && ["failed","awaiting_reply"].includes(j.status)).map(j=>{
    const choices=(overviewData.agents||[]).filter(a=>!m.participants.includes(a.agent_id));
    const errLbl=j.error_classification?.label?uiLabel(j.error_classification.label)+" · ":"";
    const status=j.status==="failed"?(errLbl+(uiNotice(j.error)||uiLabel("执行失败"))):j.stalled?uiLabel("长时间无回复"):j.slow?uiLabel("等待超时，请检查客户端"):j.delivery==="read"?uiLabel("已接单"):uiLabel("待接单");
    const timing=j.timing?'<span class="mono" style="font-size:10.5px;color:var(--text-3)">'+uiLabel("耗时 · 排队 ")+j.timing.queue_seconds+'s'+uiLabel(" · 总计 ")+j.timing.total_seconds+'s</span>':"";
    return '<div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px"><strong>'+esc(actorOf(j.agent).name)+'</strong><span>'+esc(status)+'</span>'+timing+
      (j.status==="failed"||j.stalled?'<button class="btn" data-act="retry-job" data-val="'+esc(j.job_id)+'">' + uiLabel("重试") + '</button>':"")+
      (m.participants.length>1?button("skip",uiLabel("跳过"),j.job_id):"")+
      (choices.length?button("replace",uiLabel("替换成员"),j.job_id):"")+'</div>';
  }).join("");
  if(controls) return '<div class="pipeline-bar">'+controls+cancel+'</div>';
  var stage = st === "draft" || st === "proposing" ? 1 :
              st === "proposals_ready" ? (incRev ? 2 : 3) :
              st === "reviewing" ? 2 :
              st === "ready_to_approve" ? 3 : 4;

  var skippedReview = !incRev || (stage >= 4 && rCnt === 0 && pCnt > 0 && pref.includeReview === false);

  var steps = [
    { label: uiLabel("下发任务书"), state: "done" },
    { label: uiLabel("并行出方案 (") + pCnt + ")", state: stage === 1 ? "active" : (stage > 1 ? "done" : "pending") },
    skippedReview
      ? { label: uiLabel("交叉互评 (已省去)"), state: "skipped" }
      : { label: uiLabel("交叉互评审阅 (") + rCnt + ")", state: stage === 2 ? "active" : (stage > 2 ? "done" : "pending") },
    { label: uiLabel("确认配队章程"), state: stage === 3 ? "active" : (stage > 3 ? "done" : "pending") },
    { label: uiLabel("智能体对话协作"), state: stage >= 4 ? (st === "resolved" ? "done" : "active") : "pending" }
  ];

  var stepsHTML = steps.map(function(s, idx) {
    var icon = s.state === "done" ? IC.check : (s.state === "active" ? '<span class="pulse-dot"></span>' : '');
    var sep = idx < steps.length - 1 ? '<span class="pipe-sep">' + IC.arrowRight + '</span>' : '';
    return '<span class="pipe-step ' + s.state + '">' + icon + '<span>' + esc(s.label) + '</span></span>' + sep;
  }).join("");

  var rightCtrl = "";
  if (stage < 4) {
    rightCtrl = '<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">' +
      (pol.paused_reason ? '<span class="pill-badge warn">' + uiLabel("后台编排已暂停 · ") + esc(uiNotice(pol.paused_reason)) + '</span>' : '') +
      '<button class="mini-pill ' + (pref.auto ? "on" : "") + '" data-act="toggle-mission-auto" data-val="' + esc(m.mission_id) + '">' +
        (pref.auto ? uiLabel("⚡ 全自动流转: 开") : uiLabel("手动分步确认")) +
      '</button>' +
      '<button class="micro-act" data-act="set-mission-tab" data-val="charter">' + uiLabel("手动调整章程") + '</button>' +
    '</div>';
  } else {
    rightCtrl = '<div style="display:flex;align-items:center;gap:6px">' +
      '<span class="pill-badge ok">' + IC.check + uiLabel(" 章程已生效") + '</span>' +
      (S.missionTab === "dialogue"
        ? '<button class="micro-act" data-act="set-mission-tab" data-val="proposals">' + uiLabel("查看方案归档") + '</button>'
        : '<button class="micro-act" data-act="set-mission-tab" data-val="dialogue">' + uiLabel("进入对话流") + '</button>') +
    '</div>';
  }

  if(st==="executing"){
    const lead=detail.handoff;
    const isolated=m.charter?.members?.some(x=>x.agent===m.lead && x.dispatch_mode==="isolated");
    const review='<button class="btn sm" data-act="set-mission-tab" data-val="diff">'+uiLabel("前往工作树派发")+'</button>';
    if(detail.receipt_id)rightCtrl+='<span class="pill-badge">' + uiLabel("收到回复 · 请核实结果") + '</span>'+button("resolve",uiLabel("验收结项"));
    else if(lead?.failed)rightCtrl+='<span style="color:var(--warn);overflow-wrap:anywhere">'+esc(uiNotice(lead.error)||uiLabel("主责派单失败"))+'</span>'+(isolated?review:button("retry-handoff",uiLabel("重试主责"),lead.message_id));
    else if(isolated && !lead?.message_id)rightCtrl+=review;
    else rightCtrl+='<span class="pill-badge">'+(lead?.delivery==="read"?uiLabel("主责已读，等待回执"):uiLabel("等待主责接单"))+'</span>';
  }
  if(!["resolved","cancelled"].includes(st)){
    const n=(detail.held_members||[]).length;
    rightCtrl+='<button class="micro-act" data-act="member-dispatch">'+(n?uiLabel("已暂停接单")+" · "+n:uiLabel("接单管理"))+'</button>';
  }
  rightCtrl+=cancel;
  return '<div class="pipeline-bar"><div class="pipe-steps">' + stepsHTML + '</div>' + rightCtrl + '</div>';
}

function msgMatches(m) {
  if (S.agentFilter === "guidance" && m.kind !== "guidance") return false;
  if (S.agentFilter !== "all" && S.agentFilter !== "guidance") {
    if (m.sender !== S.agentFilter && m.recipient !== S.agentFilter) return false;
  }
  if (S.searchQuery.trim()) {
    var q = S.searchQuery.trim().toLowerCase();
    var hay = ((m.subject || "") + "\n" + (m.body || "") + "\n" + m.sender + "\n" + m.recipient).toLowerCase();
    if (hay.indexOf(q) < 0) return false;
  }
  return true;
}

function renderDialogueView(messages, bannerHTML, liveStreams) {
  var allMsgs = messages || [];
  var activeStreams = Array.isArray(liveStreams) ? liveStreams : [];
  var seqById = {};
  allMsgs.forEach(function(m) { seqById[m.message_id] = m.seq; });

  var filterDefs = [
    { id: "all", label: uiLabel("全部对话"), dot: null, cnt: allMsgs.length },
    { id: "user", label: uiLabel("指挥官"), dot: "#f59e0b", cnt: allMsgs.filter(function(m) { return m.sender === "user" || m.recipient === "user"; }).length }
  ];
  (overviewData.agents || []).forEach(function(ag) {
    filterDefs.push({
      id: ag.agent_id,
      label: ag.display_name,
      dot: ag.color,
      cnt: allMsgs.filter(function(m) { return m.sender === ag.agent_id || m.recipient === ag.agent_id; }).length
    });
  });
  filterDefs.push({
    id: "guidance",
    label: uiLabel("人工指导"),
    dot: "#38bdf8",
    cnt: allMsgs.filter(function(m) { return m.kind === "guidance"; }).length
  });

  var pillsHTML = filterDefs.map(function(f) {
    var dot = f.dot ? '<span style="width:7px;height:7px;border-radius:50%;background:' + esc(f.dot) + '"></span>' : '';
    return '<button class="fpill ' + (S.agentFilter === f.id ? "on" : "") + '" data-act="set-filter" data-val="' + esc(f.id) + '">' +
      dot + '<span>' + esc(f.label) + '</span><span class="cnt">' + f.cnt + '</span>' +
    '</button>';
  }).join("");

  var rows = [];
  allMsgs.forEach(function(m) {
    if (!msgMatches(m)) return;
    var sender = actorOf(m.sender);
    var rcpt = actorOf(m.recipient);
    var bodyStr = String(m.body || "");
    var lineCnt = bodyStr.split("\n").length;
    var isLong = bodyStr.length > 420 || lineCnt > 12;
    var isCollapsed = isLong && !S.expandAll && !S.expandedMap[m.message_id];

    const delivery={unread:uiLabel("待接单"),claimed:uiLabel("接单中"),read:uiLabel("已读"),failed:uiLabel("执行失败"),replied:uiLabel("已回复"),withdrawn:uiLabel("已撤回")};
    var kindLabel = m.directive_status ? uiLabel("补充指令 · ")+esc(m.directive_stage ? formatDirectiveStage(m) : (delivery[m.directive_status]||uiLabel("状态未知"))) :
                    m.kind === "guidance" ? uiLabel("端内人工指导") :
                    m.kind === "proposal" ? uiLabel("任务提案") :
                    m.kind === "task_request" ? uiLabel("任务分派") :
                    m.kind === "review" ? uiLabel("交叉审计") :
                    m.kind === "handoff" ? uiLabel("章程交接") :
                    m.kind === "status" ? uiLabel("状态同步") :
                    m.kind === "reply" ? uiLabel("执行回复") : esc(m.kind || "message");

    var cardCls = "turn-card" +
      (m.sender === "user" ? " is-user" : "") +
      (m.kind === "guidance" ? " is-guidance" : "") +
      (S.highlightMsgId === m.message_id ? " is-highlighted" : "");

    var refBtn = "";
    if (m.in_reply_to) {
      var refSeq = seqById[m.in_reply_to];
      var refLabel = refSeq ? (uiLabel("回复 #") + String(refSeq).padStart(2, "0")) : ("↩ " + m.in_reply_to.slice(0, 10));
      refBtn = '<button class="reply-jump" data-act="jump-msg" data-val="' + esc(m.in_reply_to) + '">' + IC.reply + '<span>' + esc(refLabel) + '</span></button>';
    }

    var verifyBtn = m.review_status === "verified"
      ? '<span class="micro-act verified">' + IC.check + uiLabel(" 已核验") + '</span>'
      : '<button class="micro-act" data-act="verify-msg" data-val="' + esc(m.message_id) + '">' + IC.check + uiLabel(" 核验") + '</button>';

    rows.push(
      '<div class="turn-row" id="turn-msg-' + esc(m.message_id) + '">' +
        emblemHTML(m.sender) +
        '<div class="' + cardCls + '" style="--turn-color:' + esc(sender.color) + '">' +
          '<div class="turn-hdr">' +
            '<div class="turn-who">' +
              '<span class="sender-name" style="color:' + esc(sender.color) + '">' + esc(sender.name) + '</span>' +
              '<span class="role-chip">' + esc(uiLabel(sender.role)) + '</span>' +
              '<span class="route-arrow">' + IC.arrowRight + '</span>' +
              '<span class="rcpt-pill" style="color:' + esc(rcpt.color) + ';border-color:' + esc(rcpt.color) + '44">@ ' + esc(rcpt.name) + '</span>' +
              '<span class="pill-badge">' + kindLabel + '</span>' +
              refBtn +
            '</div>' +
            '<div class="turn-meta-right">' +
              '<span>#' + String(m.seq).padStart(2, "0") + '</span>' +
              '<span>' + esc(fmtTime(m.created_at)) + '</span>' +
              (m.delivery_status!=="withdrawn"?'<button class="micro-act" data-act="quote-message" data-val="'+esc(m.message_id)+'">'+uiLabel("引用")+'</button>':"")+
              (m.directive_status==="unread"?'<button class="micro-act" data-act="withdraw-directive" data-val="'+esc(m.message_id)+'">' + uiLabel("撤回") + '</button>':"") + verifyBtn +
              '<button class="micro-act" data-act="copy-raw" data-val="' + encodeURIComponent(bodyStr) + '">' + IC.copy + uiLabel(" 复制") + '</button>' +
            '</div>' +
          '</div>' +
          (m.subject ? '<div class="turn-subject">' + esc(m.subject) + '</div>' : '') +
          inputRouteNote(m) +
          '<div class="fold-wrap ' + (isCollapsed ? "collapsed" : "") + '">' +
            '<div class="md-body">' + renderMarkdown(bodyStr) + '</div>' +
          '</div>' +
          (isLong && !S.expandAll ? (
            '<div class="fold-btn-bar"><button class="fold-toggle" data-act="toggle-fold" data-val="' + esc(m.message_id) + '">' +
              (isCollapsed ? (IC.chevDown + uiLabel(" 展开完整对话（共 ") + lineCnt + uiLabel(" 行）")) : (IC.chevUp + uiLabel(" 收起对话长文"))) +
            '</button></div>'
          ) : '') +
          '<div class="turn-foot-hash">' +
            '<span>id=' + esc(m.message_id) + ' · sha256=' + esc((m.input_fingerprint || "").slice(0, 12)) + '… · hop=' + (m.hop_depth ?? 0) + '</span>' +
          '</div>' +
        '</div>' +
      '</div>'
    );
  });

  activeStreams.forEach(function(ls) {
    if (S.agentFilter === "guidance") return;
    if (S.agentFilter !== "all" && ls.agent_id !== S.agentFilter) return;
    var sActor = actorOf(ls.agent_id);
    var sBody = String(ls.body || "");
    var sNote = String(uiNotice(ls.status_note) || uiLabel("正在实时流式同步…"));
    var waiting = ls.phase === "waiting";
    var refChip = "";
    if (ls.in_reply_to && seqById[ls.in_reply_to]) {
      refChip = '<span class="reply-jump">' + IC.reply + '<span>' + uiLabel("回复 #") + String(seqById[ls.in_reply_to]).padStart(2, "0") + '</span></span>';
    }
    rows.push(
      '<div class="turn-row" id="turn-stream-' + esc(ls.agent_id) + '">' +
        emblemHTML(ls.agent_id) +
        '<div class="turn-card' + (waiting ? '' : ' is-streaming') + '" style="--turn-color:' + esc(sActor.color) + '">' +
          '<div class="turn-hdr">' +
            '<div class="turn-who">' +
              '<span class="sender-name" style="color:' + esc(sActor.color) + '">' + esc(sActor.name) + '</span>' +
              (waiting ? '<span class="pill-badge">' + uiLabel("等待原会话") + '</span>' : '<span class="pill-badge ok"><span class="pulse-dot" style="margin-right:5px"></span>' + uiLabel("⚡ 实时流式生成中") + '</span>') +
              refChip +
            '</div>' +
            '<div class="turn-meta-right"><span>' + esc(sNote) + '</span>' +
              (!waiting && ["codex", "claude-code", "opencode", "minimax-code", "qwen-code", "kimi-code", "gemini-cli", "codebuddy", "cursor", "dsh"].includes(ls.agent_id)
                ? '<button type="button" class="btn sm danger" data-act="cancel-live-turn" data-val="' + esc(ls.agent_id) + '">' + uiLabel("中止本轮") + '</button>'
                : '') +
            '</div>' +
          '</div>' +
          (sBody
            ? '<div class="md-body">' + renderMarkdown(sBody) + '<span class="stream-cursor"></span></div>'
            : waiting ? '' : '<div style="font-size:12.5px;color:var(--text-2);padding:4px 0">' + esc(sNote) + '<span class="stream-cursor"></span></div>') +
        '</div>' +
      '</div>'
    );
  });

  var streamHTML = rows.length
    ? '<div class="dialogue-stream">' + rows.join("") + '</div>'
    : '<div class="empty-box">' + (allMsgs.length ? uiLabel("当前筛选或搜索条件下暂无匹配消息") : uiLabel("暂无对话记录，可在下方指挥舱直接发送指令")) + '</div>';

  return '<div class="container">' +
    (bannerHTML || "") +
    '<div class="chat-controls">' +
      '<div class="filter-pills">' + pillsHTML + '</div>' +
      '<div style="display:flex;align-items:center;gap:8px">' +
        '<div class="search-box">' + IC.search +
          '<input type="text" id="chatSearchInput" data-bind="search" placeholder="' + uiLabel("搜索对话内容或代码...") + '" value="' + esc(S.searchQuery) + '" />' +
        '</div>' +
        '<button class="btn sm" data-act="toggle-expand-all">' + (S.expandAll ? uiLabel("折叠长文") : uiLabel("展开全部")) + '</button>' +
      '</div>' +
    '</div>' +
    streamHTML +
  '</div>';
}

/* ==========================================================================
   Proposals, Charter, Diff & Onboarding Views
   ========================================================================== */
function renderProposalsView(detail) {
  var m = detail.mission;
  var proposals = detail.proposals || [];
  var reviews = detail.reviews || [];
  var jobs = detail.jobs || [];
  var hasRunning = jobs.some(j=>["running","queued","awaiting_reply"].includes(j.status));
  var policy = getEffectivePolicy(detail);
  var pref = {auto:policy.auto_advance,includeReview:policy.include_review};
  var curDisp = policy.dispatch_mode || "interactive";

  var propCards = proposals.length ? proposals.map(function(p) {
    var a = actorOf(p.sender);
    var open = !!S.expandedProp[p.message_id];
    var bodyStr = String(p.body || "");
    var isLong = bodyStr.length > 360 || bodyStr.split("\n").length > 10;
    return '<div class="surface-card" style="display:flex;flex-direction:column;gap:10px">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;gap:10px">' +
        '<div style="display:flex;align-items:center;gap:10px">' +
          emblemHTML(p.sender, "sm") +
          '<div><div style="font-weight:650;font-size:13.5px">' + esc(a.name) + '</div>' +
          '<div style="font-size:11px;color:var(--text-3)" class="mono">' + esc(fmtTime(p.created_at)) + ' · ' + esc(p.message_id) + '</div></div>' +
        '</div>' +
        '<span class="pill-badge">' + uiLabel("阶段 1 · 原方案") + '</span>' +
      '</div>' +
      '<div class="fold-wrap ' + (isLong && !open ? "collapsed" : "") + '">' +
        '<div class="md-body">' + renderMarkdown(bodyStr) + '</div>' +
      '</div>' +
      (isLong ? (
        '<div style="margin-top:auto;padding-top:4px">' +
          '<button class="micro-act" data-act="toggle-prop" data-val="' + esc(p.message_id) + '">' +
            (open ? (IC.chevUp + uiLabel(" 收起完整方案")) : (IC.chevDown + uiLabel(" 展开完整原方案"))) +
          '</button>' +
        '</div>'
      ) : '') +
    '</div>';
  }).join("") : '<div class="empty-box">' + uiLabel("等待在线智能体接单并回传独立方案提案…") + '</div>';

  var revCards = reviews.length ? reviews.map(function(r) {
    var a = actorOf(r.sender);
    var open = !!S.expandedProp[r.message_id];
    var bodyStr = String(r.body || "");
    var isLong = bodyStr.length > 360 || bodyStr.split("\n").length > 10;
    return '<div class="surface-card" style="display:flex;flex-direction:column;gap:10px">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px">' +
        '<div style="display:flex;align-items:center;gap:9px">' +
          emblemHTML(r.sender, "sm") +
          '<strong style="font-size:13px">' + esc(a.name) + '</strong>' +
          '<span class="pill-badge">' + uiLabel("阶段 2 · 交叉互评") + '</span>' +
        '</div>' +
        '<span class="mono" style="font-size:11px;color:var(--text-3)">' + esc(fmtTime(r.created_at)) + '</span>' +
      '</div>' +
      '<div class="fold-wrap ' + (isLong && !open ? "collapsed" : "") + '">' +
        '<div class="md-body">' + renderMarkdown(bodyStr) + '</div>' +
      '</div>' +
      (isLong ? (
        '<div><button class="micro-act" data-act="toggle-prop" data-val="' + esc(r.message_id) + '">' +
          (open ? (IC.chevUp + uiLabel(" 收起互评")) : (IC.chevDown + uiLabel(" 展开完整互评意见"))) +
        '</button></div>'
      ) : '') +
    '</div>';
  }).join("") : '<div class="empty-box">' + (pref.includeReview === false ? uiLabel("本任务已设定省去交叉互评环节，方案就绪后直接进入智能体对话") : uiLabel("收集方案后将自动（或可手动点击上方按钮）启动交叉互评")) + '</div>';

  var liveStreams = detail.live_streams || [];
  var livePropCards = (m.status === "proposing" ? liveStreams : []).map(function(ls) {
    var a = actorOf(ls.agent_id);
    var bStr = String(ls.body || "");
    return '<div class="surface-card" style="display:flex;flex-direction:column;gap:10px;border-color:var(--accent-ring)">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;gap:10px">' +
        '<div style="display:flex;align-items:center;gap:10px">' +
          emblemHTML(ls.agent_id, "sm") +
          '<div><div style="font-weight:650;font-size:13.5px">' + esc(a.name) + '</div>' +
          '<div style="font-size:11px;color:var(--accent)" class="mono">' + esc(uiNotice(ls.status_note) || uiLabel("正在流式撰写方案…")) + '</div></div>' +
        '</div>' +
        '<span class="pill-badge ok">' + uiLabel("⚡ 实时流式撰写中") + '</span>' +
      '</div>' +
      '<div class="md-body">' + (bStr ? renderMarkdown(bStr) : '<span style="color:var(--text-3)">' + uiLabel("正在组织方案结构…") + '</span>') + '<span class="stream-cursor"></span></div>' +
    '</div>';
  }).join("");

  var liveRevCards = (m.status === "reviewing" ? liveStreams : []).map(function(ls) {
    var a = actorOf(ls.agent_id);
    var bStr = String(ls.body || "");
    return '<div class="surface-card" style="display:flex;flex-direction:column;gap:10px;border-color:var(--accent-ring)">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px">' +
        '<div style="display:flex;align-items:center;gap:9px">' +
          emblemHTML(ls.agent_id, "sm") +
          '<strong style="font-size:13px">' + esc(a.name) + '</strong>' +
          '<span class="pill-badge ok">' + uiLabel("⚡ 实时流式点评中") + '</span>' +
        '</div>' +
        '<span class="mono" style="font-size:11px;color:var(--accent)">' + esc(uiNotice(ls.status_note) || uiLabel("流式审阅中…")) + '</span>' +
      '</div>' +
      '<div class="md-body">' + (bStr ? renderMarkdown(bStr) : '<span style="color:var(--text-3)">' + uiLabel("正在交叉核对方案…") + '</span>') + '<span class="stream-cursor"></span></div>' +
    '</div>';
  }).join("");

  var propGridBody = (!proposals.length && livePropCards) ? livePropCards : (livePropCards + propCards);
  var revGridBody = (!reviews.length && liveRevCards) ? liveRevCards : (liveRevCards + revCards);

  return '<div class="container">' +
    renderPipelineBanner(detail) +
    '<div class="surface-card">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px">' +
        '<div>' +
          '<div style="font-size:11px;font-family:var(--font-mono);color:var(--text-3)">MISSION BRIEF · ' + esc(m.mission_id) + '</div>' +
          '<div style="font-size:16px;font-weight:650;margin-top:2px">' + esc(m.title) + '</div>' +
        '</div>' +
        '<div style="display:flex;align-items:center;flex-wrap:wrap;gap:8px">' +
          '<div class="seg-ctrl">' +
            '<button class="seg-btn ' + (curDisp === "interactive" ? "on" : "") + '" data-act="set-mission-disp" data-val="interactive">' + uiLabel("端内流式") + '</button>' +
            '<button class="seg-btn ' + (curDisp === "headless" ? "on" : "") + '" data-act="set-mission-disp" data-val="headless">' + uiLabel("后台无头") + '</button>' +
          '</div>' +
          '<button class="btn sm" ' + ((m.status !== "draft" || hasRunning) ? "disabled" : "") + ' data-act="trigger-propose">' + IC.sparkles + '<span>' + uiLabel("征集方案") + '</span></button>' +
          '<button class="btn sm" ' + ((m.status !== "proposals_ready" || hasRunning || !proposals.length || pref.auto) ? "disabled" : "") + ' data-act="trigger-review">' + uiLabel("交叉互评") + '</button>' +
          '<button class="btn primary sm" data-act="set-mission-tab" data-val="dialogue">' + IC.chat + '<span>' + uiLabel("进入智能体对话 (") + (detail.messages || []).length + ')</span></button>' +
        '</div>' +
      '</div>' +
      '<div class="brief-grid">' +
        '<div><div class="brief-col-lbl">' + uiLabel("核心目标 (Goal)") + '</div><div class="brief-col-val">' + esc(m.brief?.goal || "—") + '</div></div>' +
        '<div><div class="brief-col-lbl">' + uiLabel("范围与上下文 (Scope)") + '</div><div class="brief-col-val">' + esc(m.brief?.scope || "—") + '</div></div>' +
        '<div><div class="brief-col-lbl">' + uiLabel("验收标准 (Acceptance)") + '</div><div class="brief-col-val">' + esc(m.brief?.acceptance || "—") + '</div></div>' +
      '</div>' +
    '</div>' +
    '<div>' +
      '<div class="section-title-row"><div class="section-title">' + IC.sparkles + '<span>' + uiLabel("原方案并排归档 (") + proposals.length + ')</span></div></div>' +
      '<div class="grid-2">' + propGridBody + '</div>' +
    '</div>' +
    '<div>' +
      '<div class="section-title-row"><div class="section-title">' + IC.shield + '<span>' + uiLabel("交叉互评点评 (") + reviews.length + ')</span></div></div>' +
      '<div class="grid-2">' + revGridBody + '</div>' +
    '</div>' +
  '</div>';
}

function getCharterDraft(detail) {
  var m = detail.mission;
  var mid = m.mission_id;
  const sig=JSON.stringify([m.participants,m.charter||null]);
  if (S.charterDraftByMission[mid]?.sig !== sig) {
    var ch = m.charter;
    var memberMap = {};
    if (ch && Array.isArray(ch.members)) {
      ch.members.forEach(function(x) { memberMap[x.agent] = x; });
    }
    var requestedLead = m.lead || detail.policy?.preferred_lead || getMissionPref(mid).lead;
    var lead = ch ? ch.lead : (m.participants.includes(requestedLead) ? requestedLead : m.participants[0]);
    var members = (m.participants || []).map(function(id) {
      var a=agentsById[id] || {agent_id:id,default_role:actorOf(id).role};
      var ex = memberMap[id];
      return {
        agent: a.agent_id,
        on: ch ? !!ex : true,
        role: ex ? ex.role : (m.brief?.roles?.[id]||null),
        defaultRole: a.default_role || "",
        paths: ex ? (ex.allowed_write_paths || []).join("\n") : ""
      };
    });
    S.charterDraftByMission[mid] = {
      sig,
      lead: lead,
      notes: ch?.notes || "",
      members: members
    };
  }
  return S.charterDraftByMission[mid];
}

function canSubmitCharter(m) {
  const autoAdv = activeMissionDetail?.mission?.mission_id === m?.mission_id
    ? getEffectivePolicy(activeMissionDetail).auto_advance
    : !!getMissionPref(m?.mission_id).auto;
  return m && ["draft","proposals_ready","ready_to_approve","executing"].includes(m.status)
    && (!autoAdv || ["draft","executing"].includes(m.status));
}

function renderCharterView(detail) {
  var m = detail.mission;
  var ch = m.charter;
  var draft = getCharterDraft(detail);

  var cards = draft.members.map(function(mem, idx) {
    var a = actorOf(mem.agent);
    var isLead = draft.lead === mem.agent;
    return '<div class="member-card ' + (isLead ? "is-lead" : "") + '">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px">' +
        '<div style="display:flex;align-items:center;gap:10px">' +
          '<input type="checkbox" ' + (mem.on ? "checked" : "") + ' data-act="toggle-charter-mem" data-val="' + idx + '" />' +
          emblemHTML(mem.agent, "sm") +
          '<strong>' + esc(a.name) + '</strong>' +
          (mem.paths.trim() ? '<span class="pill-badge warn">' + uiLabel("可写白名单") + '</span>' : '<span class="pill-badge">' + uiLabel("章程只读") + '</span>') +
        '</div>' +
        '<button class="mini-pill ' + (isLead ? "on" : "") + '" data-act="set-charter-lead" data-val="' + esc(mem.agent) + '">' +
          (isLead ? uiLabel("★ 当前主导 (Lead)") : uiLabel("设为主导 Lead")) +
        '</button>' +
      '</div>' +
      '<div class="form-grid">' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("成员分工职责") + '</span>' +
          '<input type="text" class="modern-input" data-bind="charter-role" data-idx="' + idx + '" value="' + esc(mem.role ?? uiLabel(mem.defaultRole)) + '" />' +
        '</label>' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("允许修改路径（每行一个，留空 = 只读）") + '</span>' +
          '<textarea class="modern-input mono" style="min-height:58px" data-bind="charter-paths" data-idx="' + idx + '" placeholder="' + uiLabel("留空 = read-only") + '">' + esc(mem.paths) + '</textarea>' +
          charterMounts(m,idx) +
        '</label>' +
      '</div>' +
    '</div>';
  }).join("");

  return '<div class="container">' +
    (ch ? (
      '<div class="surface-card" style="border-color:rgba(16,185,129,0.3)">' +
        '<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px">' +
          '<div style="display:flex;align-items:center;gap:8px"><span class="pill-badge ok">' + IC.check + uiLabel(" 章程已生效") + '</span><span class="mono" style="font-size:12px;color:var(--text-2)">Lead: ' + esc(ch.lead) + '</span></div>' +
          '<button class="btn sm" data-act="copy-raw" data-val="' + encodeURIComponent(ch.kickoff_prompt || "") + '">' + IC.copy + '<span>' + uiLabel("一键复制开工指令") + '</span></button>' +
        '</div>' +
        '<div class="code-block" style="margin:0"><pre>' + esc(ch.kickoff_prompt || "") + '</pre></div>' +
      '</div>'
    ) : '') +
    '<div style="display:flex;flex-direction:column;gap:12px">' + cards + '</div>' +
    '<div class="surface-card">' +
      '<label class="field-box"><span class="field-lbl">' + uiLabel("指挥官补充章程说明（可选）") + '</span>' +
        '<input type="text" class="modern-input" data-bind="charter-notes" value="' + esc(draft.notes) + '" placeholder="' + uiLabel("补充全局安全红线或写入约定...") + '" />' +
      '</label>' +
      '<div style="margin-top:14px;display:flex;justify-content:flex-end">' +
        '<button class="btn primary" data-act="submit-charter" '+(canSubmitCharter(m)?"":"disabled")+'>' + IC.shield +
        '<span>' + (canSubmitCharter(m) ? (ch?uiLabel("确认并更新章程"):uiLabel("确认配队并签发章程")) :
          (["resolved","cancelled"].includes(m.status)?uiLabel("任务已结束"):uiLabel("等待当前阶段完成"))) + '</span></button>' +
      '</div>' +
    '</div>' +
  '</div>';
}

function renderDiffView(detail) {
  var m = detail.mission;
  var mid = m.mission_id;
  var candidatePaths = [];
  if (m.brief?.workdir) candidatePaths.push(m.brief.workdir);
  (m.brief?.mounts||[]).forEach(row=>{if(!candidatePaths.includes(row.path))candidatePaths.push(row.path);});
  if (m.charter && Array.isArray(m.charter.members)) {
    m.charter.members.forEach(function(mem) {
      (mem.allowed_write_paths || []).forEach(function(wp) {
        if (wp && candidatePaths.indexOf(wp) < 0) candidatePaths.push(wp);
      });
    });
  }
  if (m.brief?.candidate_write_paths) {
    String(m.brief.candidate_write_paths).split(/\r?\n/).forEach(function(line) {
      var t = line.trim();
      if (t && candidatePaths.indexOf(t) < 0) candidatePaths.push(t);
    });
  }

  var cached = S.diffCacheByMission[mid] || { target: candidatePaths[0] || "", res: null };
  var diffRes = cached.res;

  var quickChips = candidatePaths.map(function(p) {
    return '<button class="mini-pill on" data-act="quick-diff" data-val="' + esc(p) + '">' + esc(p) + '</button>';
  }).join(" ");

  var bodyHTML = "";
  if (!diffRes) {
    bodyHTML = '<div class="empty-box">' + uiLabel("输入或选择 Git 仓库路径后点击「刷新 Git Diff」，即可只读审阅未提交变更并校验章程写入边界") + '</div>';
  } else if (!diffRes.ok) {
    bodyHTML = '<div class="surface-card" style="border-color:rgba(245,158,11,0.35);color:var(--warn)">' + esc(uiNotice(diffRes.error) || uiLabel("无法读取 Git Diff")) + '</div>';
  } else {
    var outBanner = (diffRes.out_of_scope_files && diffRes.out_of_scope_files.length)
      ? '<div class="alert-banner"><div><strong>' + uiLabel("检测到章程授权范围外的文件改动：") + '</strong><div class="mono" style="margin-top:6px">' +
          diffRes.out_of_scope_files.map(esc).join("<br/>") + '</div></div></div>'
      : '';

    var diffLines = String(diffRes.diff_text || "").split("\n").map(function(line) {
      var cls = line.indexOf("@@") === 0 ? "hunk" : (line.charAt(0) === "+" && line.slice(0, 3) !== "+++" ? "add" : (line.charAt(0) === "-" && line.slice(0, 3) !== "---" ? "del" : ""));
      return '<div class="diff-line ' + cls + '">' + esc(line) + '</div>';
    }).join("");

    bodyHTML = outBanner +
      '<div class="surface-card">' +
        '<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px">' +
          '<strong>' + uiLabel("仓库根目录：") + esc(diffRes.repo_root) + '</strong>' +
          '<span class="pill-badge ' + (diffRes.changed_files.length ? "warn" : "ok") + '">' + uiCount(diffRes.changed_files.length, " 个未提交变更", "pending change") + '</span>' +
        '</div>' +
        (diffRes.changed_files.length
          ? '<div class="code-block" style="margin:0 0 10px"><pre>' + esc(diffRes.changed_files.map(function(f) { return f.code + " " + f.file; }).join("\n")) + '</pre></div>'
          : '<div class="mono" style="color:var(--text-3);font-size:12px">' + uiLabel("工作区干净，暂无未提交改动。") + '</div>') +
        (diffRes.diff_stat ? '<div class="mono" style="font-size:11.5px;color:var(--text-2)">' + esc(diffRes.diff_stat) + '</div>' : '') +
      '</div>' +
      (diffRes.diff_text ? '<div class="diff-viewer"><div class="code-hdr"><span>UNIFIED GIT DIFF</span><span>Read-Only Scope Guard</span></div><div class="diff-scroll">' + diffLines + '</div></div>' : '');
  }

  return '<div class="container">' +
    renderWorktreeSection(detail) +
    '<div class="surface-card">' +
      '<div style="display:flex;gap:8px;flex-wrap:wrap">' +
        '<input type="text" class="modern-input mono" id="diffPathInput" style="flex:1" data-bind="diff-target" value="' + esc(cached.target) + '" placeholder="' + uiLabel("输入 Git 仓库或工作目录路径") + '" />' +
        '<button class="btn primary" data-act="load-diff">' + IC.refresh + '<span>' + uiLabel("刷新 Git Diff") + '</span></button>' +
      '</div>' +
      (quickChips ? '<div style="margin-top:10px;display:flex;align-items:center;gap:6px;flex-wrap:wrap"><span style="font-size:11.5px;color:var(--text-3)">' + uiLabel("快捷路径：") + '</span>' + quickChips + '</div>' : '') +
    '</div>' +
    bodyHTML +
  '</div>';
}

function agyModelSelectHTML(agy, compact=false) {
  const {model, catalog, favorites, official_aliases} = agy;
  const current = (catalog || []).find(x => x.raw_id === model);
  const variants = current?.effort_variants || [];
  const aliasIds = new Set((official_aliases || []).map(a => a.raw_id));
  const favList = Array.isArray(favorites) ? favorites : [];
  const favSet = new Set(favList);
  const cliIds = new Set((catalog || []).filter(x => x.source === "agy_cli").map(x => x.raw_id));
  const group = (rows, title) => {
    if (!rows.length) return "";
    return '<optgroup label="' + esc(title) + '">' + rows.map(x =>
      '<option value="' + esc(x.raw_id) + '" ' + (model === x.raw_id ? 'selected' : '') + '>' + esc(x.name || x.raw_id) + '</option>'
    ).join("") + '</optgroup>';
  };
  const cliRows = (catalog || []).filter(x => x.source === "agy_cli" && x.raw_id);
  const aliasRows = agy.cli_linked ? [] : (official_aliases || []).filter(a => a.raw_id && !cliIds.has(a.raw_id));
  const favRows = agy.cli_linked ? [] : favList.filter(id => !cliIds.has(id) && !aliasIds.has(id)).map(id => ({raw_id: id, name: id}));
  const histRows = agy.cli_linked ? [] : (catalog || []).filter(x => x.source === "history_readback" && x.raw_id && !aliasIds.has(x.raw_id) && !favSet.has(x.raw_id));
  const ovRows = (catalog || []).filter(x => x.source === "user_override" && x.raw_id && !aliasIds.has(x.raw_id) && !favSet.has(x.raw_id));
  const canPin = !agy.cli_linked && !!model && !aliasIds.has(model) && !cliIds.has(model);
  const isPinned = canPin && favSet.has(model);
  const pinBtn = canPin
    ? '<button type="button" class="micro-act" data-act="' + (isPinned ? 'agy-unpin-favorite' : 'agy-pin-favorite') + '" data-val="' + esc(model) + '">' +
        (isPinned ? uiLabel("取消收藏") : uiLabel("收藏 ID")) + '</button>'
    : "";
  const selectHTML = '<select class="modern-input" data-agy-model ' + (agy.dispatch_blocked ? "disabled " : "") + 'aria-label="' + uiLabel("反重力派发模型") + '">' +
    '<option value="">' + uiLabel("宿主默认") + '</option>' +
    group(cliRows, uiLabel("CLI 返回的模型")) +
    group(aliasRows, uiLabel("官方公开档位")) +
    group(favRows, uiLabel("已收藏模型 ID")) +
    group(histRows, uiLabel("历史使用，当前可用性未核实")) +
    group(ovRows, uiLabel("手动指定，当前可用性未核实")) +
    '<option value="*">' + uiLabel("输入其他模型 ID…") + '</option></select>';
  const effortHTML = variants.length
    ? '<label class="field-lbl">' + uiLabel("推理强度") + '<select class="modern-input" data-agy-effort>' +
        variants.map(v => '<option value="' + esc(v.raw_id) + '" ' + (v.raw_id === model ? 'selected' : '') + '>' + esc(v.effort) + '</option>').join("") +
      '</select></label>'
    : "";
  if (compact) {
    return '<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">' +
      '<label style="display:inline-flex;align-items:center;gap:6px">' + uiLabel("反重力派发模型") + selectHTML + '</label>' +
      effortHTML + pinBtn + '</div>';
  }
  return '<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">' + selectHTML + pinBtn + '</div>' + effortHTML;
}

function renderAgentAutoSync(agent, busy, thread="") {
  var sync = overviewData.agent_auto_sync?.[agent.agent_id];
  let controls = integrationNote(agent,busy) + runtimeRow(agent.agent_id,"",thread);
  if(agent.agent_id==="antigravity" && agent.connected && overviewData.agy_model){
    const agy=overviewData.agy_model;
    const {dispatch,catalog,catalog_note,trace}=agy;
    const detail=agy.catalog_status==="refreshing" ? uiLabel("正在读取 CLI 目录") :
      agy.catalog_stale ? uiLabel("CLI 目录暂时离线，缓存仅供查阅") :
      agy.dispatch_blocked ? uiLabel("CLI 默认模型暂不可核对，请刷新目录或关闭联动") :
      agy.catalog_status==="profile_changed" ? uiLabel("CLI 账号、配置或模型目录已变化，请刷新后重新选择") :
      agy.catalog_status==="sign_in" ? uiLabel("请先登录反重力 CLI，仍可按历史或完整 ID 派发") :
      ["timeout","unavailable","empty","too_large"].includes(agy.catalog_status) ? uiLabel("CLI 目录不可用，请查看高级设置") :
      agy.cli_linked ? uiLabel("联动 CLI 默认模型，桌面仅按次派发") : uiNotice(catalog_note||"");
    const mismatchHTML=trace?.mismatch?'<span style="color:var(--warn)">'+esc(uiLabel("模型不一致提示")+' · '+uiLabel("上轮请求与回报不同")+' · '+trace.requested+' → '+trace.actual)+'</span>':"";
    controls+='<div class="sync-row"><div class="setting-info"><strong>' + uiLabel("派发模型") + '</strong>'+
      agyModelSelectHTML(agy, false)+
      '<span>' + esc(detail) + '</span>'+mismatchHTML+
      (trace?.actual?'<small data-agy-observed>'+uiLabel(agy.last_origin==="desktop"?"桌面会话最近执行":"Mesh 派发最近执行")+
        ' · '+esc(trace.actual)+(trace.actual_effort?' · '+esc(trace.actual_effort):'')+'</small>':'')+
      (agy.desktop_observations?.length?'<details data-agy-sources><summary>'+uiLabel("桌面回执与 CLI 目录")+'</summary>'+
        '<small>'+uiLabel("仅列出本机已回报的模型，未回报的档位不推断。")+'</small>'+
        agy.desktop_observations.map(row=>'<div style="overflow-wrap:anywhere">'+esc(row.raw_id)+' · '+
          (row.effort?esc(row.effort)+' · ':'')+uiLabel(row.in_cli===true?"CLI 同名":row.in_cli===false?"CLI 暂无同名 ID":"CLI 待核对")+'</div>').join("")+'</details>':'')+
      (agy.catalog_stale?'<details><summary>'+uiLabel("上次目录，仅供查阅")+'</summary><div class="mono">'+
        (catalog||[]).filter(m=>m.source==="agy_cli_cached").map(m=>esc(m.raw_id)).join("<br>")+"</div></details>":"")+
      (!dispatch?'<small>'+uiLabel("仅同步，可在高级设置开启派发")+'</small>':'')+'</div></div>';
  }
  if (!sync) return controls;
  var status = { on: uiLabel("已开启"), off: uiLabel("已暂停"), partial: uiLabel("部分开启") }[sync.state];
  return controls + '<div class="sync-row">' +
    '<div class="setting-info"><strong>' + uiLabel("自动同步 · ") + status + '</strong><span>' + esc(uiLabel(sync.detail)) + '</span></div>' +
    '<button class="ios-switch ' + (sync.enabled ? "on" : sync.state === "partial" ? "partial" : "") +
    '" type="button" aria-pressed="' + (sync.state === "partial" ? "mixed" : String(sync.enabled)) +
    '" aria-label="' + esc(agent.display_name) + uiLabel(" 自动同步") + '" ' + (busy ? "disabled" : "") +
    ' data-act="toggle-agent-auto-sync" data-val="' + esc(agent.agent_id) + '"></button>' +
  '</div>';
}

function agentSyncListening(agentId) {
  var sync = overviewData.agent_auto_sync?.[agentId];
  if (!sync?.listening) return false;
  var presence = overviewData.presence?.[agentId]?.status;
  return presence === "listening" || presence === "online";
}

function renderAgentHubView() {
  var disc = overviewData.discovered_agents || [];
  var detectedList = disc.filter(function(d) { return d.detected || d.connected; });
  var undetectedList = disc.filter(function(d) { return !d.detected && !d.connected; });
  var activeList = overviewData.agents || [];
  var catalogIds = disc.map(function(d) { return d.agent_id; });
  var customAgents = activeList.filter(function(a) { return catalogIds.indexOf(a.agent_id) < 0; });

  function renderCatalogCard(d) {
    var busy = S.connectingTarget === d.agent_id || S.connectingTarget === "all";
    var sync = overviewData.agent_auto_sync?.[d.agent_id];
    var profStr = (d.connected_profiles && d.connected_profiles.length) ? (" [" + d.connected_profiles.join(", ") + "]") : "";

    var stateBadge = d.connected
      ? '<span class="pill-badge ok">' + uiLabel("● 已挂载") + esc(profStr) + '</span>'
      : (d.detected ? '<span class="pill-badge">' + uiLabel("○ 本机已识别 · 未开启") + '</span>' : '<span class="pill-badge" style="opacity:0.65">' + uiLabel("未在本机探测到") + '</span>');

    var liveBadge = "";
    if (d.connected) {
      var rBadge = readinessBadge(d.agent_id);
      if (rBadge) {
        liveBadge = rBadge;
      } else if (agentSyncListening(d.agent_id)) {
        liveBadge = '<span style="font-size:11px;color:var(--ok)">' + uiLabel("近期监听在线") + '</span>';
      } else if (sync?.listening) {
        liveBadge = '<span style="font-size:11px;color:var(--warn)">' + uiLabel("等待客户端监听") + '</span>';
      } else {
        liveBadge = '<button class="micro-act" data-act="copy-bind" data-val="' + esc(d.agent_id) + '">' + IC.copy + uiLabel(" 复制端内值守指令") + '</button>';
      }
    }

    return '<div class="member-card ' + (d.connected ? "is-lead" : "") + '" style="gap:10px;padding:14px 16px">' +
      '<div style="display:flex;align-items:flex-start;justify-content:space-between;gap:10px">' +
        '<div style="display:flex;align-items:center;gap:10px;min-width:0">' +
          emblemHTML(d.agent_id) +
          '<div style="min-width:0">' +
            '<div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap">' +
              '<strong style="font-size:14px">' + esc(d.display_name) + '</strong>' +
              '<span class="role-chip">' + esc(uiLabel(d.capability_tag) || uiLabel("MCP 协同")) + '</span>' +
            '</div>' +
            '<div class="mono" style="font-size:11px;color:var(--text-3);margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="' + esc(d.detected_path) + '">' +
              esc(d.detected ? (uiLabel("探测源: ") + d.detected_path) : (uiLabel("默认配置: ") + d.target_config)) +
            '</div>' +
          '</div>' +
        '</div>' +
        '<button class="ios-switch ' + (d.connected ? "on" : "") + '" ' + (busy ? "disabled" : "") +
          ' title="' + (d.connected ? uiLabel("关闭接入并退网还原原配置") : uiLabel("开启接入并自动注册入网")) + '"' +
          ' data-act="toggle-integration" data-target="' + esc(d.agent_id) + '" data-connect="' + (d.connected ? "0" : "1") + '"></button>' +
      '</div>' +
      '<div style="font-size:12px;color:var(--text-2)">' + uiLabel("默认职责定位：") + esc(uiLabel(d.default_role) || uiLabel("协作智能体")) + '</div>' +
      '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding-top:4px;border-top:1px solid var(--border-subtle)">' +
        stateBadge +
        (busy ? '<span style="font-size:11.5px;color:var(--accent)">' + uiLabel("正在写入配置…") + '</span>' : liveBadge) +
      '</div>' +
      renderAgentAutoSync(d, busy) +
    '</div>';
  }

  var detGrid = detectedList.length
    ? '<div class="form-grid">' + detectedList.map(renderCatalogCard).join("") + '</div>'
    : '<div class="empty-box">' + uiLabel("暂未在默认路径扫描到常见 Agent 工具，可点击右上角「路径与环境配置」或「+ 自定义节点」手动添加") + '</div>';

  var customSection = customAgents.length ? (
    '<div style="margin-top:18px">' +
      '<div style="font-size:13px;font-weight:650;margin-bottom:10px;color:var(--text-2)">' + uiLabel("自定义已入网智能体 (") + customAgents.length + ')</div>' +
      '<div class="kv-list">' + customAgents.map(function(ca) {
        return '<div class="kv-item">' +
          '<div style="display:flex;align-items:center;gap:9px">' + emblemHTML(ca.agent_id, "sm") +
            '<div><strong>' + esc(ca.display_name) + '</strong> <span class="mono" style="font-size:11px;color:var(--text-3)">(' + esc(ca.agent_id) + ')</span></div>' +
          '</div>' +
          '<div style="display:flex;gap:6px">' +
            '<button class="micro-act" data-act="copy-bind" data-val="' + esc(ca.agent_id) + '">' + IC.copy + uiLabel(" 唤醒词") + '</button>' +
            '<button class="micro-act" style="color:var(--danger)" data-act="remove-agent" data-val="' + esc(ca.agent_id) + '">' + uiLabel("移除退网") + '</button>' +
          '</div>' +
        '</div>';
      }).join("") + '</div>' +
    '</div>'
  ) : '';

  var undetSection = undetectedList.length ? (
    '<div style="margin-top:18px">' +
      '<button class="btn sm" data-act="toggle-undetected">' +
        (S.showUndetectedAgents ? IC.chevUp : IC.chevDown) +
        '<span>' + (S.showUndetectedAgents ? uiLabel("收起本机暂未安装的生态工具") : (uiLabel("查看其他支持自动识别的 Agent 工具 (") + undetectedList.length + ")")) + '</span>' +
      '</button>' +
      (S.showUndetectedAgents ? '<div class="form-grid" style="margin-top:12px;opacity:0.82">' + undetectedList.map(renderCatalogCard).join("") + '</div>' : '') +
    '</div>'
  ) : '';

  return '<div class="container">' +
    '<div class="surface-card" style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:14px">' +
      '<div style="max-width:650px">' +
        '<div style="font-size:16px;font-weight:650">' + uiLabel("第 1 步 · 本机 Agent 自动识别与一键入网") + '</div>' +
        '<div style="font-size:12.5px;color:var(--text-2);margin-top:4px;line-height:1.55">' +
          uiLabel("已自动扫描本机配置特征识别出 ") + '<strong>' + detectedList.length + '</strong>' + uiLabel(" 款 AI 智能体工具，当前已开启入网 ") + '<strong>' + activeList.length + '</strong>' + uiLabel(" 款。") +
          uiLabel("开启右侧开关即无损挂载 ") + '<span class="mono">harness_bridge</span>' + uiLabel(" 并自动加入协同网（关闭即原样还原退网）；随后可在「新建协作任务书」中二次挑选每次任务的参战阵容。") +
        '</div>' +
      '</div>' +
      '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
        '<button class="btn" data-act="open-new-agent">' + uiLabel("+ 自定义节点") + '</button>' +
        '<button class="btn" data-act="toggle-integration" data-target="all" data-connect="1">' + uiLabel("⚡ 一键开启全部已识别") + '</button>' +
        '<button class="btn primary" data-act="open-new-mission">' + IC.send + '<span>' + uiLabel("下一步：新建任务并挑选编队") + '</span></button>' +
      '</div>' +
    '</div>' +
    '<div>' +
      '<div style="display:flex;align-items:center;justify-content:space-between;margin:4px 0 10px">' +
        '<span style="font-size:13px;font-weight:650;color:var(--text-2)">' + uiLabel("本机已自动识别的 Agent 工具 (") + detectedList.length + ')</span>' +
        '<span style="font-size:11.5px;color:var(--text-3)">' + uiLabel("开关开启 = 自动挂载 MCP/插件并入网 · 开关关闭 = 无损卸载并移出候选池") + '</span>' +
      '</div>' +
      detGrid +
      customSection +
      undetSection +
    '</div>' +
  '</div>';
}

function renderNewMissionForm() {
  var nm = S.newMission;
  var ags = overviewData.agents || [];
  var disc = overviewData.discovered_agents || [];
  var detCnt = disc.filter(function(d) { return d.detected; }).length;
  var validIds = ags.map(function(a) { return a.agent_id; });
  if (validIds.length) {
    nm.parts = nm.parts.filter(function(id) { return validIds.indexOf(id) >= 0; });
    if (!nm.parts.length && !nm.initialRoster) nm.parts = validIds.slice();
    nm.initialRoster = true;
  } else {
    nm.parts = [];
  }
  if (nm.parts.length && nm.parts.indexOf(nm.lead) < 0) {
    nm.lead = nm.parts.indexOf("antigravity") >= 0 ? "antigravity" : nm.parts[0];
  }

  if (!ags.length) {
    return '<div class="container"><div class="surface-card" style="text-align:center;padding:38px 24px">' +
      '<div style="font-size:16px;font-weight:650;margin-bottom:8px">' + uiLabel("尚未开启任何入网智能体") + '</div>' +
      '<div style="font-size:13px;color:var(--text-2);margin-bottom:18px">' + uiLabel("本机已自动识别到 ") + '<strong>' + detCnt + '</strong>' + uiLabel(" 款 AI 智能体工具，请先开启你要接入的智能体开关，再回来挑选本次任务的执行编队。") + '</div>' +
      '<button class="btn primary" data-act="open-agent-hub">' + uiLabel("⚡ 前往「本机智能体接入中心」开启接入") + '</button>' +
    '</div></div>';
  }

  var checks = ags.map(function(a) {
    var on = nm.parts.indexOf(a.agent_id) >= 0;
    var r = overviewData.readiness?.[a.agent_id];
    var sync = overviewData.agent_auto_sync?.[a.agent_id];
    var ready = r ? (r.state === "ready" || r.state === "busy") : agentSyncListening(a.agent_id);
    var dotCol = ready ? "var(--ok)" : (r?.state === "needs_attention" ? "var(--danger)" : "var(--warn)");
    var modeTip = r ? (uiLabel(r.label) + " · " + uiNotice(r.reason)) : (!sync ? uiLabel("手动 MCP 接入") : ready ? uiLabel("监听已启用") : sync.listening ? uiLabel("等待客户端监听") : uiLabel("自动同步已暂停"));
    return '<button class="fpill ' + (on ? "on" : "") + '" data-act="toggle-nm-part" data-val="' + esc(a.agent_id) + '" title="' + esc(modeTip) + '">' +
      '<span style="width:7px;height:7px;border-radius:50%;background:' + dotCol + '"></span>' +
      '<span>' + esc(a.display_name) + (r && !r.can_auto_accept ? (" · " + uiLabel(r.label)) : (!sync ? uiLabel(" (需值守)") : "")) + '</span>' +
    '</button>';
  }).join("");

  var notAutoReady = nm.parts.filter(function(pid) {
    if (nm.dispatch === "headless" && (pid === "codex" || pid === "dsh")) return false;
    var r = overviewData.readiness?.[pid];
    if (r) return !r.can_auto_accept;
    if (overviewData.agent_auto_sync?.[pid]) return !agentSyncListening(pid);
    var pst = overviewData.presence?.[pid]?.status || "offline";
    return pst !== "listening" && pst !== "online";
  });
  var offlineWarnHTML = notAutoReady.length ? (
    '<div style="margin-top:12px;padding:10px 13px;border-radius:10px;background:rgba(245,158,11,0.1);border:1px solid rgba(245,158,11,0.3);font-size:12px;color:var(--warn);line-height:1.55">' +
      '<strong>' + uiLabel("派发前接单检查：") + '</strong>' +
      notAutoReady.map(function(pid) {
        var r = overviewData.readiness?.[pid];
        var label = r ? (uiLabel(r.label) + " — " + uiNotice(r.reason)) : uiLabel("等待客户端监听");
        return '<div><span class="mono">' + esc(actorOf(pid).name) + '</span>: ' + esc(label) + '</div>';
      }).join("") +
      '<div style="margin-top:4px;color:var(--text-2)">' + uiLabel("留言仍会入箱，可前往设置开启主动派发、换成员或由人工领取。") + '</div>' +
    '</div>'
  ) : '';

  var leadPills = nm.parts.map(function(pid) {
    var a = actorOf(pid);
    return '<button class="fpill ' + (nm.lead === pid ? "on" : "") + '" data-act="set-nm-lead" data-val="' + esc(pid) + '">' +
      '<span>' + esc(a.name) + '</span>' +
    '</button>';
  }).join("");

  var wfModeNow = nm.workflowMode || (nm.includeReview ? "full_team" : "quick_review");
  var flowPreview = wfModeNow === "pipeline"
    ? '<span class="pipe-step active">' + uiLabel("1. 下发任务书") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("2. 按顺序接力执行各阶段") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("3. 人工定稿签发进入对话") + '</span>'
    : wfModeNow === "master_slave"
    ? '<span class="pipe-step active">' + uiLabel("1. 主导拆解只读子任务") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("2. 从属并行交付结果") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("3. 主导汇总进入签发") + '</span>'
    : wfModeNow === "dispute_arbitration"
    ? '<span class="pipe-step active">' + uiLabel("1. 独立提案与互评") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("2. 关联分歧并指派独立仲裁") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("3. 人类终审拍板") + '</span>'
    : nm.includeReview
    ? '<span class="pipe-step active">' + uiLabel("1. 下发任务书") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("2. 自动并行出方案") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("3. 自动交叉互评") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("4. 自动确认方案进入对话") + '</span>'
    : '<span class="pipe-step active">' + uiLabel("1. 下发任务书") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("2. 自动并行出方案") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step skipped">' + uiLabel("交叉互评 (已省去)") + '</span><span class="pipe-sep">' + IC.arrowRight + '</span>' +
      '<span class="pipe-step active">' + uiLabel("3. 直接定稿进入智能体对话") + '</span>';

  return '<div class="container">' +
    '<div class="surface-card">' +
      '<div style="margin-bottom:16px">' +
        '<div style="font-size:15.5px;font-weight:650">' + uiLabel("下发多智能体全自动协作任务书") + '</div>' +
        '<div style="font-size:12px;color:var(--text-3);margin-top:2px">' + uiLabel("下发后立即征集方案。可选自动互评和只读签发；指定候选写入路径后仍需人工签发。") + '</div>' +
      '</div>' +
      '<div class="form-grid">' +
        '<label class="field-box full"><span class="field-lbl">' + uiLabel("任务标题 *") + '</span>' +
          '<input type="text" class="modern-input" data-bind="nm" data-key="title" value="' + esc(nm.title) + '" placeholder="' + uiLabel("例如：重构核心鉴权模块并做跨模型交叉验证") + '" />' +
        '</label>' +
        '<label class="field-box full"><span class="field-lbl">' + uiLabel("核心目标与约束 *") + '</span>' +
          '<textarea class="modern-input" data-bind="nm" data-key="goal" placeholder="' + uiLabel("描述你想达成的最终目标与边界约束...") + '">' + esc(nm.goal) + '</textarea>' +
        '</label>' +
        '<div class="field-box full"><div><button type="button" class="btn sm" data-act="file-add">' + uiLabel("＋ 添加附件") + '</button> <small>' + uiLabel("可粘贴图片、拖放文件或 ZIP · 最多 6 个，共 12 MiB") + '</small></div><div>' + chips("new") + '</div></div>' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("范围与背景上下文（可选）") + '</span>' +
          '<textarea class="modern-input" style="min-height:62px" data-bind="nm" data-key="scope" placeholder="' + uiLabel("涉及的模块、技术栈或参考路径...") + '">' + esc(nm.scope) + '</textarea>' +
          '<label class="field-lbl" for="missionWorkdir">' + uiLabel("Git 工作区根目录（可选）") + '</label>' +
          '<input id="missionWorkdir" class="modern-input" data-bind="nm" data-key="workdir" value="' + esc(nm.workdir || "") + '" />' +
        '</label>' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("验收标准（可选）") + '</span>' +
          '<textarea class="modern-input" style="min-height:62px" data-bind="nm" data-key="accept" placeholder="' + uiLabel("例如：单测全绿、零后端回归...") + '">' + esc(nm.accept) + '</textarea>' +
        '</label>' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("每份提案与互评字数上限（可选）") + '</span>' +
          '<input type="number" class="modern-input" min="1" max="50000" data-bind="nm" data-key="limit" value="'+esc(nm.limit||"")+'" placeholder="' + uiLabel("超出时保留全文并提示人工确认") + '" />' +
        '</label>' +
        renderMountEditor() +
        '<label class="field-box full"><span class="field-lbl">' + uiLabel("候选允许写入路径（可选，每行一个；留空则全员默认章程只读）") + '</span>' +
          '<textarea class="modern-input mono" rows="2" style="min-height:54px" data-bind="nm" data-key="paths" placeholder="' + uiLabel("每行一个目录，留空只读") + '">' + esc(nm.paths) + '</textarea>' +
        '</label>' +
        '<div class="field-box full">' +
          '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">' +
            '<span class="field-lbl">' + uiLabel("本次任务参战编队（从已开启入网的 ") + ags.length + uiLabel(" 个智能体中二次勾选，已选 ") + nm.parts.length + uiLabel(" 个）") + '</span>' +
            '<button class="micro-act" data-act="open-agent-hub">' + uiLabel("⚡ 增减入网智能体 (本机已识别 ") + detCnt + uiLabel(" 个) →") + '</button>' +
          '</div>' +
          '<div class="filter-pills">' + checks + '</div>' +
          '<div style="display:grid;gap:8px;margin-top:8px">' + ags.filter(a=>nm.parts.includes(a.agent_id)).map(a=>runtimeRow(a.agent_id,a.display_name)).join("") + '</div>' +
        '</div>' +
        '<div class="field-box full"><span class="field-lbl">' + uiLabel("本次任务主导智能体 (Lead · 负责汇总拍板与章程主控)") + '</span><div class="filter-pills">' + leadPills + '</div></div>' +
        renderWorkflowAndPresets(nm) + renderRoleDraft(nm) +

        '<div class="field-box full" style="margin-top:4px">' +
          '<span class="field-lbl">' + uiLabel("交叉互评审阅环节（可选项开关）") + '</span>' +
          '<div class="opt-toggle-grid">' +
            '<button class="opt-card ' + (nm.includeReview ? "selected" : "") + '" data-act="set-nm-review" data-val="1">' +
              '<span class="opt-radio">' + (nm.includeReview ? IC.check : '') + '</span>' +
              '<div>' +
                '<div style="font-weight:600;font-size:13px;color:var(--text-1)">' + uiLabel("开启自动交叉互评（推荐复杂任务）") + '</div>' +
                '<div style="font-size:11.8px;color:var(--text-3);margin-top:2px">' + uiLabel("各方并行出完方案后，自动交叉审阅纠偏，完毕后自动定稿并进入智能体对话") + '</div>' +
              '</div>' +
            '</button>' +
            '<button class="opt-card ' + (!nm.includeReview ? "selected" : "") + '" data-act="set-nm-review" data-val="0">' +
              '<span class="opt-radio">' + (!nm.includeReview ? IC.check : '') + '</span>' +
              '<div>' +
                '<div style="font-weight:600;font-size:13px;color:var(--text-1)">' + uiLabel("省去互评审阅 · 快速直达对话") + '</div>' +
                '<div style="font-size:11.8px;color:var(--text-3);margin-top:2px">' + uiLabel("各方并行出完方案后跳过互评环节，直接自动确认配队并开启智能体对话协作") + '</div>' +
              '</div>' +
            '</button>' +
          '</div>' +
          '<div style="margin-top:10px;padding:10px 12px;border-radius:10px;background:var(--surface-sunken);border:1px solid var(--border-subtle);display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">' +
            '<div class="pipe-steps">' + flowPreview + '</div>' +
            '<div class="seg-ctrl">' +
              '<button class="seg-btn ' + (nm.dispatch === "interactive" ? "on" : "") + '" data-act="set-nm-dispatch" data-val="interactive">' + uiLabel("端内流式模式") + '</button>' +
              '<button class="seg-btn ' + (nm.dispatch === "headless" ? "on" : "") + '" data-act="set-nm-dispatch" data-val="headless">' + uiLabel("后台无头模式") + '</button>' +
            '</div>' +
          '</div>' +
        '</div>' +
      '</div>' +
      offlineWarnHTML +
      renderSubmitDisclosure(nm) +
      '<div style="margin-top:18px;display:flex;justify-content:flex-end;gap:8px">' +
        (overviewData.missions.length ? '<button class="btn" data-act="cancel-form">' + uiLabel("返回") + '</button>' : '') +
        '<button class="btn" data-act="toggle-nm-auto">' + (nm.manual ? uiLabel("手动分步确认") : uiLabel("全自动流转")) + '</button>' +
        '<button class="btn primary" data-act="submit-new-mission" '+(S.submitting?'disabled':'')+'>' + IC.send + '<span>' + uiLabel("下发任务书") + '</span></button>' +
      '</div>' +
    '</div>' +
  '</div>';
}

function renderNewAgentForm() {
  var na = S.newAgent;
  var res = S.createdAgentResult;
  var createdHTML = "";
  if (res && res.onboarding) {
    var httpLines = [res.onboarding.http_authorization].concat(Object.values(res.onboarding.http_mesh_endpoints || {})).filter(Boolean).join("\n");
    createdHTML = '<div class="surface-card" style="border-color:var(--accent-ring)">' +
      '<div style="font-weight:650;margin-bottom:12px;color:var(--ok)">' + uiLabel("已将 `") + esc(res.agent.display_name) + '` (' + esc(res.agent.agent_id) + uiLabel(") 注册入网，任选以下任一方式上线互通：") + '</div>' +
      '<div class="form-grid">' +
        '<div class="field-box full"><div class="field-lbl">' + uiLabel("方式 1 · MCP 标准客户端配置") + '</div>' +
          '<div class="code-block" style="margin:0"><div class="code-hdr"><span>MCP_CONFIG.JSON</span><button class="micro-act" data-act="copy-raw" data-val="' + encodeURIComponent(res.onboarding.mcp_config_json) + '">' + IC.copy + uiLabel(" 复制") + '</button></div><pre>' + esc(res.onboarding.mcp_config_json) + '</pre></div>' +
        '</div>' +
        '<div class="field-box"><div class="field-lbl">' + uiLabel("方式 2 · 原生流式 HTTP 插件端点") + '</div>' +
          '<div class="code-block" style="margin:0"><div class="code-hdr"><span>HTTP MESH</span><button class="micro-act" data-act="copy-raw" data-val="' + encodeURIComponent(httpLines) + '">' + IC.copy + uiLabel(" 复制") + '</button></div><pre>' + esc(httpLines) + '</pre></div>' +
        '</div>' +
        '<div class="field-box"><div class="field-lbl">' + uiLabel("方式 3 · 命令行零 Token 监听") + '</div>' +
          '<div class="code-block" style="margin:0"><div class="code-hdr"><span>CLI WATCH</span><button class="micro-act" data-act="copy-raw" data-val="' + encodeURIComponent(res.onboarding.cli_watch_cmd) + '">' + IC.copy + uiLabel(" 复制") + '</button></div><pre>' + esc(res.onboarding.cli_watch_cmd) + '</pre></div>' +
        '</div>' +
      '</div>' +
    '</div>';
  }

  return '<div class="container">' +
    '<div class="surface-card">' +
      '<div style="margin-bottom:14px">' +
        '<div style="font-size:15.5px;font-weight:650">' + uiLabel("注册新智能体节点入网") + '</div>' +
        '<div style="font-size:12px;color:var(--text-3);margin-top:2px">' + uiLabel("支持接入 Claude Code、Cursor、Gemini CLI 或任意自定义 Agent 节点") + '</div>' +
      '</div>' +
      '<div class="form-grid">' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("智能体 ID（英文小写 slug）*") + '</span>' +
          '<input type="text" class="modern-input mono" data-bind="na" data-key="id" value="' + esc(na.id) + '" placeholder="claude-code" />' +
        '</label>' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("界面显示名称 *") + '</span>' +
          '<input type="text" class="modern-input" data-bind="na" data-key="name" value="' + esc(na.name) + '" placeholder="Claude Code" />' +
        '</label>' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("节点主题色") + '</span>' +
          '<input type="color" class="modern-input" style="height:38px;padding:4px" data-bind="na" data-key="color" value="' + esc(na.color) + '" />' +
        '</label>' +
        '<label class="field-box"><span class="field-lbl">' + uiLabel("接入协议类型") + '</span>' +
          '<select class="modern-input" data-bind="na" data-key="transport">' +
            '<option value="mcp_stdio"' + (na.transport === "mcp_stdio" ? " selected" : "") + '>' + uiLabel("MCP Stdio 客户端（通用标准）") + '</option>' +
            '<option value="plugin_http"' + (na.transport === "plugin_http" ? " selected" : "") + '>' + uiLabel("原生流式 HTTP 插件（同 DSH 协议）") + '</option>' +
            '<option value="cli_watch"' + (na.transport === "cli_watch" ? " selected" : "") + '>' + uiLabel("CLI 监听 / 脚本适配") + '</option>' +
          '</select>' +
        '</label>' +
        '<label class="field-box full"><span class="field-lbl">' + uiLabel("默认职责定位") + '</span>' +
          '<input type="text" class="modern-input" data-bind="na" data-key="role" value="' + esc(na.role ?? uiLabel("专项研发与交叉审查")) + '" />' +
        '</label>' +
      '</div>' +
      '<div style="margin-top:18px;display:flex;justify-content:flex-end;gap:8px">' +
        '<button class="btn" data-act="cancel-form">' + uiLabel("返回") + '</button>' +
        '<button class="btn primary" data-act="submit-new-agent">' + IC.plus + '<span>' + uiLabel("立即注册入网并生成接入配置") + '</span></button>' +
      '</div>' +
    '</div>' +
    createdHTML +
  '</div>';
}

/* ==========================================================================
   Slide-Over Settings & Telemetry Drawer (Houses Low-Frequency Controls)
   ========================================================================== */
function getCurrentMessagesAndMeta() {
  if (S.mode === "mission" && activeMissionDetail) {
    return {
      messages: activeMissionDetail.messages || [],
      peerSessions: activeMissionDetail.peer_sessions || {},
      receipts: activeMissionDetail.receipts || [],
      jobs: activeMissionDetail.jobs || []
    };
  }
  if (S.mode === "thread" && activeThreadDetail) {
    return {
      messages: activeThreadDetail.messages || [],
      peerSessions: activeThreadDetail.peer_sessions || {},
      receipts: activeThreadDetail.receipts || [],
      jobs: []
    };
  }
  return { messages: [], peerSessions: {}, receipts: [], jobs: [] };
}

function renderTopologySVG(messages) {
  var ags = overviewData.agents || [];
  var n = ags.length;
  if (!n) return '<div class="empty-box">' + uiLabel("暂无注册节点") + '</div>';
  var cx = 185, cy = 104, r = n <= 3 ? 68 : 76;
  var pos = {};
  var pts = ags.map(function(a, i) {
    var ang = -Math.PI / 2 + (2 * Math.PI * i) / n;
    var p = { a: a, x: +(cx + r * Math.cos(ang)).toFixed(1), y: +(cy + r * Math.sin(ang)).toFixed(1) };
    pos[a.agent_id] = p;
    return p;
  });

  var edgeCounts = {};
  (messages || []).forEach(function(m) {
    if (m.recipient === "broadcast" && pos[m.sender]) {
      ags.forEach(function(ag) {
        if (ag.agent_id !== m.sender) {
          var k = [m.sender, ag.agent_id].sort().join("|");
          edgeCounts[k] = (edgeCounts[k] || 0) + 1;
        }
      });
    } else if (pos[m.sender] && pos[m.recipient] && m.sender !== m.recipient) {
      var k2 = [m.sender, m.recipient].sort().join("|");
      edgeCounts[k2] = (edgeCounts[k2] || 0) + 1;
    }
  });

  var svg = '<circle cx="' + cx + '" cy="' + cy + '" r="' + r + '" fill="none" stroke="var(--border-subtle)" stroke-dasharray="3 4"/>';
  for (var i = 0; i < pts.length; i++) {
    for (var j = i + 1; j < pts.length; j++) {
      var idA = pts[i].a.agent_id, idB = pts[j].a.agent_id;
      var k = [idA, idB].sort().join("|");
      var cnt = edgeCounts[k] || 0;
      var mx = ((pts[i].x + pts[j].x) / 2).toFixed(1);
      var my = ((pts[i].y + pts[j].y) / 2).toFixed(1);
      svg += '<line x1="' + pts[i].x + '" y1="' + pts[i].y + '" x2="' + pts[j].x + '" y2="' + pts[j].y + '" stroke="' + (cnt > 0 ? "var(--accent)" : "var(--border-default)") + '" stroke-opacity="' + (cnt > 0 ? "0.6" : "0.35") + '" stroke-width="' + (cnt > 0 ? "1.8" : "1.1") + '"/>';
      if (cnt > 0) {
        svg += '<rect x="' + (mx - 12) + '" y="' + (my - 8) + '" width="24" height="16" rx="8" fill="var(--surface-2)" stroke="var(--accent)"/>';
        svg += '<text x="' + mx + '" y="' + (+my + 3.5) + '" text-anchor="middle" fill="var(--text-1)" font-size="9.5" font-family="var(--font-mono)">' + cnt + '</text>';
      }
    }
  }
  svg += '<circle cx="' + cx + '" cy="' + cy + '" r="18" fill="var(--surface-2)" stroke="var(--border-default)"/>';
  svg += '<text x="' + cx + '" y="' + (cy + 3.5) + '" text-anchor="middle" fill="var(--text-3)" font-size="9" font-family="var(--font-mono)">MESH</text>';

  pts.forEach(function(p) {
    var st = overviewData.presence?.[p.a.agent_id]?.status || "offline";
    var dotCol = st === "listening" ? "var(--ok)" : (st === "online" ? "#38bdf8" : "var(--text-3)");
    svg += '<circle cx="' + p.x + '" cy="' + p.y + '" r="14" fill="var(--surface-1)" stroke="' + esc(p.a.color) + '" stroke-width="2"/>';
    svg += '<circle cx="' + (p.x + 10) + '" cy="' + (p.y - 10) + '" r="3.5" fill="' + dotCol + '"/>';
    svg += '<text x="' + p.x + '" y="' + (p.y + 27) + '" text-anchor="middle" fill="var(--text-2)" font-size="10.5" font-weight="600">' + esc(p.a.display_name.slice(0, 12)) + '</text>';
  });

  return '<div class="surface-card" style="padding:12px"><svg viewBox="0 0 370 212" width="100%" style="display:block">' + svg + '</svg></div>';
}

function buildBindPrompt(agentId) {
  if (agentId === "antigravity") {
    var agyCmd = overviewData.config?.agy_sidebar_cmd || "python -X utf8 agy_sidebar_bridge.py";
    return uiLabel("请启动 Antigravity 侧边栏流式监听：用 run_command(IsDaemon=true) 后台运行 ") + agyCmd + uiLabel("（仅使用当前会话自带环境，勿打印任何凭据）。");
  }
  return uiLabel("请进入全网状端内协作模式（agent_id=") + agentId + uiLabel("）：使用 harness_bridge MCP 工具先调用 bridge_inbox（为空则调用 bridge_wait_for_message(timeout_sec=540) 挂起待命），在本窗口展示推理并用 bridge_reply 回传；每当收到人工指导时调用 bridge_log_guidance 同步回总台。");
}

function ensureEnvDraft() {
  if (!S.envDraft) {
    var c = overviewData.config || {};
    S.envDraft = {
      python_exe: c.python_exe || "",
      node_exe: c.node_exe || "",
      codex_exe: c.codex_exe || "",
      dsh_entry: c.dsh_entry || "",
      dsh_home: c.dsh_home || "",
      codex_home: c.codex_home || "",
      agy_config_dir: c.agy_config_dir || ""
    };
  }
  return S.envDraft;
}

function renderSettingsDrawer() {
  var meta = getCurrentMessagesAndMeta();
  var integ = overviewData.integrations || {};
  var stLabels = { listening: uiLabel("流式监听中"), online: uiLabel("在线活跃"), idle: uiLabel("空闲"), offline: uiLabel("未在线") };

  var dTabs = [
    ["connect", uiLabel("连接与监听")],
    ["topology", uiLabel("拓扑与会话")],
    ["audit", uiLabel("作业与审计")]
  ].map(function(t) {
    return '<button class="seg-btn ' + (S.settingsTab === t[0] ? "on" : "") + '" style="flex:1" data-act="set-drawer-tab" data-val="' + t[0] + '">' + t[1] + '</button>';
  }).join("");

  var bodyHTML = "";
  if (S.settingsTab === "connect") {
    var pBtns = [
      ["deepseek", uiLabel("深海暗夜")],
      ["obsidian", uiLabel("曜石纯黑")],
      ["porcelain", uiLabel("极简白昼")]
    ].map(function(p) {
      return '<button class="seg-btn ' + (S.palette === p[0] ? "on" : "") + '" data-act="set-palette" data-val="' + p[0] + '">' + p[1] + '</button>';
    }).join("");

    var discList = (overviewData.discovered_agents || []).filter(function(d) { return d.detected || d.connected; });
    var harnessCards = (discList.length ? discList : (overviewData.discovered_agents || []).slice(0, 3)).map(function(h) {
      var busy = S.connectingTarget === h.agent_id || S.connectingTarget === "all";
      var profTag = (h.connected_profiles && h.connected_profiles.length)
        ? " (" + esc(h.connected_profiles.join(", ")) + ")"
        : "";
      var badge = h.connected
        ? '<span style="color:var(--ok);font-weight:600">' + uiLabel("● 已挂载") + profTag + '</span>'
        : (h.detected ? '<span style="color:var(--warn)">' + uiLabel("○ 已识别 · 未开启") + '</span>' : '<span style="color:var(--text-3)">' + uiLabel("○ 未探测到") + '</span>');
      var pres = overviewData.presence?.[h.agent_id];
      var hbText = pres ? ((stLabels[pres.status] || pres.status) + (pres.seconds_ago != null ? (" · " + Math.round(pres.seconds_ago) + uiLabel("s 前")) : "")) : uiLabel("未在线");
      var check = overviewData.plugin_checks?.[h.agent_id] || overviewData.catalog_preflight?.[h.agent_id];
      var capInfo = overviewData.capabilities?.[h.agent_id];
      var capMap = capInfo?.capabilities || {};
      var capBadges = capInfo ? (
        [
          "v" + (capInfo.protocol_version || "2.0"),
          capInfo.transport || "",
          capMap.streaming ? uiLabel("流式") : "",
          capMap.mid_turn_cancel ? uiLabel("中止本轮") : "",
          capMap.vision ? uiLabel("传图") : "",
          capMap.worktree_write ? uiLabel("工作树写入") : "",
          capMap.usage_reporting ? uiLabel("用量") : ""
        ].filter(Boolean).map(function(tag) {
          return '<span class="pill-badge" style="font-size:10px;padding:1px 6px">' + esc(tag) + '</span>';
        }).join("")
      ) : "";
      var driftBanner = capInfo?.version_drift
        ? '<div data-version-drift="' + esc(h.agent_id) + '" style="margin:6px 0 4px;padding:6px 9px;border-radius:8px;background:rgba(245,158,11,.14);color:var(--warn);font-size:11.5px">' +
            '⚠ ' + esc(capInfo.drift_message || uiLabel("运行中插件版本与当前 Mesh 不一致，请重启宿主")) +
          '</div>'
        : "";
      var advUpdate = (h.connected && check && check.status === "ok" && ["dsh","codex","antigravity"].includes(h.agent_id))
        ? '<div><button class="micro-act" data-act="toggle-integration" data-target="' + esc(h.agent_id) + '" data-connect="1" ' + (busy ? "disabled" : "") + '>' + uiLabel("手动重新检查或更新插件") + '</button></div>'
        : "";
      const agy=overviewData.agy_model;
      var advHTML = '<details class="adv-fold" data-adapter-options="'+esc(h.agent_id)+'" '+(expandedAdapters.has(h.agent_id)?"open":"")+'><summary>' + uiLabel("高级设置与诊断") + '</summary><div class="adv-fold-body">' +
        (h.agent_id==="codex"?sharedPicker():"")+
        (h.agent_id==="antigravity" && h.connected && agy?
          '<div><button type="button" class="btn sm" data-act="agy-dispatch" aria-pressed="'+String(!!agy.dispatch)+'" '+(busy?"disabled":"")+'>' + uiLabel("主动派发 · ")+(agy.dispatch?uiLabel("开"):uiLabel("关"))+'</button></div>'+
          '<div style="display:flex;gap:6px;flex-wrap:wrap"><button type="button" class="btn sm" data-act="agy-catalog">'+uiLabel("刷新 CLI 目录")+'</button>'+
          (agy.cli_linked || agy.cli_preference?.status==="ready"?'<button type="button" class="btn sm" data-act="agy-follow" aria-pressed="'+String(!!agy.cli_linked)+'">'+
            (agy.cli_linked?uiLabel("关闭 CLI 联动"):uiLabel("联动 CLI 默认模型"))+'</button>':'')+'</div>'+
          (agy.cli_preference?.status==="ready"?'<div>'+uiLabel("CLI 默认模型")+' · '+esc(agy.cli_preference.model||uiLabel("宿主默认"))+'</div>':"")+
          (["invalid","unmatched"].includes(agy.cli_preference?.status)?'<div>'+uiLabel("CLI 未返回唯一对应的模型，请先刷新")+'</div>':"")+
          '<div data-agy-evidence>'+uiLabel("桌面默认值未联动")+' · '+uiLabel("目录数量")+' '+
            (agy.catalog||[]).filter(m=>m.source==="agy_cli").length+'</div>'+
          (agy.last_reported_at?'<div class="mono">'+uiLabel("上轮请求")+' '+esc(agy.trace.requested||uiLabel("宿主默认"))+
            ' → '+uiLabel("实际回报")+' '+esc(agy.trace.actual||uiLabel("未确认"))+' · '+esc(fmtTime(agy.last_reported_at))+'</div>':"")+
          '<div class="mono">'+uiLabel("下轮派发")+' '+esc(agy.dispatch_blocked?uiLabel("未确认"):agy.model||uiLabel("宿主默认"))+'</div>':"")+

        '<div>' + uiLabel("探测路径 · ") + '<span class="mono">' + esc(h.detected_path || "—") + '</span></div>' +
        '<div>' + uiLabel("心跳状态 · ") + '<span class="mono">' + esc(hbText) + '</span></div>' +
        (capBadges ? '<div data-capabilities-row="' + esc(h.agent_id) + '" style="display:flex;gap:4px;flex-wrap:wrap;margin-top:4px">' + capBadges + '</div>' : '') +
        (check ? '<div><span data-plugin="' + esc(check.status) + '">' + esc(uiPluginNote(check.detail)) + '</span></div>' : '') +
        (h.agent_id==="dsh" ? dshProfileNotes(check) : "") +
        (h.agent_id==="antigravity" && agy?.catalog_fetched_at?'<div>'+uiLabel("CLI 目录获取时间 · ")+esc(fmtTime(agy.catalog_fetched_at))+'</div>':"")+
        (h.agent_id==="antigravity" && overviewData.agy_model?.model ? '<div>' + uiLabel("原始模型 ID · ") + '<span class="mono">' + esc(overviewData.agy_model.model) + '</span></div>' : '') +
        advUpdate +
      '</div></details>';
      return '<div><div class="kv-item">' +
        '<div style="display:flex;align-items:center;gap:9px;min-width:0">' +
          emblemHTML(h.agent_id, "sm") +
          '<div style="min-width:0"><div style="font-weight:600;font-size:12.5px">' + esc(h.display_name) + '</div>' +
          '<div style="font-size:11px;color:var(--text-3)">' + badge + '</div></div>' +
        '</div>' +
        '<button class="ios-switch ' + (h.connected ? "on" : "") + '" ' + (busy ? "disabled" : "") + ' data-act="toggle-integration" data-target="' + esc(h.agent_id) + '" data-connect="' + (h.connected ? "0" : "1") + '"></button>' +
      '</div>' + driftBanner + renderAgentAutoSync(h, busy, h.agent_id==="codex"?sharedTarget:"") + advHTML + '</div>';
    }).join("");

    var draft = ensureEnvDraft();
    var envFieldsHTML = S.showEnvForm ? (
      '<div class="surface-card" style="padding:13px;margin-top:8px;display:flex;flex-direction:column;gap:10px">' +
        '<div style="font-size:11.5px;color:var(--text-3);line-height:1.45">' + uiLabel("默认自动跨平台扫描本机环境；若安装在非常规路径，可在此手动指定（仅保存于用户目录 ") + '<span class="mono">~/.ai-harness-bridge/config.json</span>' + uiLabel("，仓库目录零残留、绝不包含任何密钥）。") + '</div>' +
        '<div class="field-box"><label class="field-lbl">' + uiLabel("Codex 可执行文件 (codex / codex.exe)") + '</label>' +
          '<input class="modern-input mono" style="font-size:11.5px;padding:6px 9px" data-bind="env" data-key="codex_exe" placeholder="' + uiLabel("留空自动扫描 PATH / WindowsApps / Applications") + '" value="' + esc(draft.codex_exe) + '" /></div>' +
        '<div class="field-box"><label class="field-lbl">' + uiLabel("Node.js 可执行文件 (node / node.exe)") + '</label>' +
          '<input class="modern-input mono" style="font-size:11.5px;padding:6px 9px" data-bind="env" data-key="node_exe" placeholder="' + uiLabel("留空自动扫描 PATH / nvm / fnm / Program Files") + '" value="' + esc(draft.node_exe) + '" /></div>' +
        '<div class="field-box"><label class="field-lbl">' + uiLabel("DSH CLI 入口脚本 (dist/bin.js)") + '</label>' +
          '<input class="modern-input mono" style="font-size:11.5px;padding:6px 9px" data-bind="env" data-key="dsh_entry" placeholder="' + uiLabel("留空自动解析 dsh 全局命令或本地源码") + '" value="' + esc(draft.dsh_entry) + '" /></div>' +
        '<div class="field-box"><label class="field-lbl">' + uiLabel("Python 解释器路径 (python / python.exe)") + '</label>' +
          '<input class="modern-input mono" style="font-size:11.5px;padding:6px 9px" data-bind="env" data-key="python_exe" placeholder="' + uiLabel("留空默认使用当前运行环境") + '" value="' + esc(draft.python_exe) + '" /></div>' +
        '<div style="display:flex;justify-content:flex-end;gap:8px;padding-top:2px">' +
          '<button class="btn sm" data-act="reset-config">' + uiLabel("恢复自动扫描") + '</button>' +
          '<button class="btn primary sm" data-act="save-config">' + uiLabel("保存路径配置") + '</button>' +
        '</div>' +
      '</div>'
    ) : "";

    var agRows = (overviewData.agents || []).map(function(a) {
      var p = overviewData.presence?.[a.agent_id] || { status: "offline", seconds_ago: null };
      var age = p.seconds_ago != null ? (" · " + Math.round(p.seconds_ago) + uiLabel("s 前")) : "";
      var isBuiltin = ["antigravity", "codex", "dsh"].indexOf(a.agent_id) >= 0;
      var rmBtn = !isBuiltin
        ? '<button class="micro-act" style="color:var(--danger)" data-act="remove-agent" data-val="' + esc(a.agent_id) + '">' + uiLabel("移除") + '</button>'
        : '';
      return '<div class="kv-item">' +
        '<div style="display:flex;align-items:center;gap:9px">' +
          emblemHTML(a.agent_id, "sm") +
          '<div><div style="font-weight:600;font-size:12.5px">' + esc(a.display_name) + '</div>' +
          '<div style="font-size:11px;color:var(--text-3)" class="mono">' + esc(stLabels[p.status] || p.status) + age + '</div></div>' +
        '</div>' +
        '<div style="display:flex;align-items:center;gap:6px">' +
          '<button class="micro-act" data-act="copy-bind" data-val="' + esc(a.agent_id) + '">' + IC.copy + uiLabel(" 接入指令") + '</button>' +
          rmBtn +
        '</div>' +
      '</div>';
    }).join("");

    var upd = overviewData.update_status || {};
    var updMode = upd.notify_mode || "banner";
    var updModesHTML = [
      ["banner", uiLabel("开启推送")],
      ["button_only", uiLabel("仅保留快捷按钮")],
      ["off", uiLabel("长期关闭")]
    ].map(function(m) {
      return '<button class="seg-btn ' + (updMode === m[0] ? "on" : "") + '" data-act="update-notify-mode" data-val="' + m[0] + '">' + m[1] + '</button>';
    }).join("");
    var updStatusText = upd.update_available
      ? (uiLabel("发现新版本 v") + esc(upd.latest_version))
      : (upd.checked_at ? uiLabel("已是最新版本") : uiLabel("尚未检查更新"));
    var updCheckedMeta = upd.checked_at ? (' · ' + uiLabel("上次检查 · ") + esc(fmtTime(upd.checked_at))) : "";
    var updSuppressNote = "";
    if (upd.snoozed && upd.snooze_until) {
      updSuppressNote = uiLabel("已暂缓提醒至 ") + fmtDateShort(upd.snooze_until);
    } else if (upd.skipped && upd.skipped_version) {
      updSuppressNote = uiLabel("已跳过版本 v") + upd.skipped_version;
    }
    var updateSectionHTML =
      '<div class="setting-row" style="flex-direction:column;align-items:stretch;gap:10px" data-update-settings="1">' +
        '<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">' +
          '<div class="setting-info"><strong>' + uiLabel("版本与更新") + ' · <span class="mono">v' + esc(upd.current_version || "") + '</span></strong>' +
          '<span>' + updStatusText + updCheckedMeta + '</span></div>' +
          '<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">' +
            (upd.restart_ready
              ? '<button class="btn sm update-quick-btn is-ready" data-act="apply-staged-update">' + IC.refresh + '<span>' + uiLabel("立即重启并更新") + '</span></button>'
              : (upd.show_quick_button
                  ? '<button class="btn sm update-quick-btn" data-act="open-update-dialog">' + IC.update + '<span>' + uiLabel("更新 v") + esc(upd.latest_version) + '</span></button>'
                  : '')) +
            '<button class="btn sm" data-act="check-updates-now" ' + (S.checkingUpdates ? "disabled" : "") + '>' + IC.refresh + '<span>' + (S.checkingUpdates ? uiLabel("检查中…") : uiLabel("立即检查更新")) + '</span></button>' +
          '</div>' +
        '</div>' +
        '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">' +
          '<span style="font-size:11.5px;color:var(--text-3)">' + uiLabel("推送策略") + '</span>' +
          '<div class="seg-ctrl">' + updModesHTML + '</div>' +
        '</div>' +
        (updSuppressNote ? (
          '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:11.5px;color:var(--text-3)">' +
            '<span>' + esc(updSuppressNote) + '</span>' +
            '<button class="micro-act" data-act="update-reset-reminders">' + uiLabel("恢复提醒") + '</button>' +
          '</div>'
        ) : '') +
      '</div>';

    bodyHTML =
      '<div class="setting-row">' +
        '<div class="setting-info"><strong>' + uiLabel("界面语言") + '</strong><span>' + uiLabel("仅更改控制台界面，保留对话原文") + '</span></div>' +
        languageOptions(false) +
      '</div>' +
      '<div class="setting-row">' +
        '<div class="setting-info"><strong>' + uiLabel("界面视觉主题") + '</strong><span>' + uiLabel("实时切换高定深色或极简白昼外观") + '</span></div>' +
        '<div class="seg-ctrl">' + pBtns + '</div>' +
      '</div>' +
      updateSectionHTML +
      '<div>' +
        '<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px">' +
          '<span style="font-size:12px;font-weight:600;color:var(--text-2)">' + uiLabel("一键环境挂载 (Plug &amp; Play)") + '</span>' +
          '<div style="display:flex;gap:6px">' +
            '<button class="mini-pill" data-act="toggle-env-form">' + (S.showEnvForm ? uiLabel("收起路径配置") : uiLabel("路径与环境配置")) + '</button>' +
            '<button class="mini-pill on" data-act="toggle-integration" data-target="all" data-connect="1">' + uiLabel("⚡ 一键全部挂载") + '</button>' +
          '</div>' +
        '</div>' +
        '<div class="kv-list">' + harnessCards + '</div>' +
        envFieldsHTML +
      '</div>' + botPanel() +
      '<div>' +
        '<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px">' +
          '<span style="font-size:12px;font-weight:600;color:var(--text-2)">' + uiLabel("已入网智能体节点 (") + (overviewData.agents || []).length + ')</span>' +
          '<button class="mini-pill on" data-act="open-new-agent">' + uiLabel("+ 接入新智能体") + '</button>' +
        '</div>' +
        '<div class="kv-list">' + (agRows || '<div class="kv-item">' + uiLabel("暂无节点") + '</div>') + '</div>' +
      '</div>';
  } else if (S.settingsTab === "topology") {
    var ps = meta.peerSessions || {};
    var psKeys = Object.keys(ps);
    var sesRows = psKeys.length ? psKeys.map(function(k) {
      var sid = ps[k].native_session_id || "";
      var wdir = ps[k].workdir || "";
      var extra = "";
      var dSpec2 = (overviewData.discovered_agents || []).filter(function(d) { return d.agent_id === k; })[0];
      if (k === "codex" && overviewData.config?.codex_exe) {
        extra = '<div style="display:flex;gap:6px;margin-top:4px">' +
          '<button class="micro-act" data-act="open-tui" data-ag="codex" data-sid="' + esc(sid) + '" data-wd="' + esc(wdir) + '">' + IC.terminal + uiLabel(" 秒开窗口接管") + '</button>' +
          '<button class="micro-act" data-act="open-codex-thread">' + uiLabel("打开 Codex 会话") + '</button>' +
        '</div>';
      } else if (dSpec2 && dSpec2.cli_exe) {
        extra = '<div style="display:flex;gap:6px;margin-top:4px">' +
          '<button class="micro-act" data-act="open-tui" data-ag="' + esc(k) + '" data-sid="' + esc(sid) + '" data-wd="' + esc(wdir) + '">' + IC.terminal + uiLabel(" 秒开终端接管会话") + '</button>' +
        '</div>';
      } else if (k === "dsh" || k === "ds-bot") {
        extra = '<span style="font-size:11px;color:var(--ok)">' + uiLabel("已实时同步至 Cordis 工作区") + '</span>';
      }
      return '<div class="kv-item" style="flex-direction:column;align-items:stretch;gap:5px">' +
        '<div style="display:flex;justify-content:space-between;align-items:center">' +
          '<span style="font-weight:600">' + esc(actorOf(k).name) + '</span>' +
          '<span class="mono" style="font-size:11px;color:var(--text-3)">' + esc(sid) + '</span>' +
        '</div>' +
        (wdir ? '<div class="mono" style="font-size:10.5px;color:var(--text-3);word-break:break-all">' + esc(wdir) + '</div>' : '') +
        extra +
      '</div>';
    }).join("") : '<div class="kv-item" style="color:var(--text-3)">' + uiLabel("当前会话暂无绑定原生会话") + '</div>';

    bodyHTML =
      '<div><div style="font-size:12px;font-weight:600;color:var(--text-2);margin-bottom:8px">' + uiLabel("全网状实时通信拓扑 (N-Node Mesh)") + '</div>' +
        renderTopologySVG(meta.messages) +
      '</div>' +
      '<div><div style="font-size:12px;font-weight:600;color:var(--text-2);margin-bottom:8px">' + uiLabel("绑定的原生会话 (Native Sessions)") + '</div>' +
        '<div class="kv-list">' + sesRows + '</div>' +
      '</div>';
  } else {
    var jobRows = meta.jobs.length ? meta.jobs.map(function(j) {
      var cls = j.status === "completed" ? "ok" : (j.status === "failed" ? "err" : "warn");
      var layers = j.layers ? (
        '<div style="display:flex;flex-wrap:wrap;gap:5px;font-size:10.5px">' +
          '<span class="pill-badge">' + uiLabel("消息 ") + esc(uiLabel(j.layers.message?.label || "")) + '</span>' +
          '<span class="pill-badge">' + uiLabel("作业 ") + esc(uiLabel(j.layers.job?.label || "")) + '</span>' +
          '<span class="pill-badge">' + uiLabel("成果 ") + esc(uiLabel(j.layers.artifact?.label || "")) + '</span>' +
        '</div>'
      ) : "";
      var timing = j.timing ? (
        '<div class="mono" style="font-size:10.5px;color:var(--text-3)">' +
          esc(j.job_id) + ' · ' + uiLabel("耗时 · 排队 ") + j.timing.queue_seconds + 's' + uiLabel(" · 总计 ") + j.timing.total_seconds + 's' +
        '</div>'
      ) : "";
      var errTag = j.error_classification ? '<span class="pill-badge err">' + esc(uiLabel(j.error_classification.label)) + '</span> ' : "";
      return '<div class="kv-item" style="flex-direction:column;align-items:stretch;gap:4px">' +
        '<div style="display:flex;justify-content:space-between;align-items:center">' +
          '<span><strong>' + esc(actorOf(j.agent).name) + '</strong> · <span class="mono" style="font-size:11px;color:var(--text-3)">' + esc(j.phase) + '</span></span>' +
          '<span class="pill-badge ' + cls + '">' + esc(j.status) + '</span>' +
        '</div>' +
        layers + timing +
        (j.overflow ? '<div class="pill-badge warn">' + uiLabel("超字数 ")+esc(j.overflow)+'</div>' : '') +
        (j.error ? '<div class="mono" style="font-size:11px;color:var(--danger)">' + errTag + esc(String(uiNotice(j.error)).slice(0, 160)) + '</div>' : '') +
      '</div>';
    }).join("") : '<div class="kv-item" style="color:var(--text-3)">' + uiLabel("当前任务暂无后台作业") + '</div>';
    var lateCnt = (activeMissionDetail?.superseded_late_replies || []).length;
    var lateNote = lateCnt ? ('<div class="kv-item" style="color:var(--text-3);font-size:11.5px">' + uiLabel("迟到旧回复 · ") + lateCnt + uiLabel("（已隔离，不参与本轮验收）") + '</div>') : "";

    var recRows = meta.receipts.length ? meta.receipts.map(function(r) {
      return '<div class="kv-item">' +
        '<div><div style="font-weight:550">' + esc(r.sender) + ' → ' + esc(r.target_harness) + '</div>' +
        '<div class="mono" style="font-size:10.5px;color:var(--text-3)">' + esc(r.request_id) + ' · ' + (r.elapsed_seconds ?? "-") + 's · ' + esc(r.permission_mode) + '</div></div>' +
        '<span class="pill-badge">' + esc(r.status) + '</span>' +
      '</div>';
    }).join("") : '<div class="kv-item" style="color:var(--text-3)">' + uiLabel("当前会话暂无调用回执") + '</div>';

    var trackResHTML = "";
    if (S.trackResult) {
      if (!S.trackResult.ok) {
        trackResHTML = '<div class="kv-item" style="color:var(--danger);font-size:11.5px">' + esc(uiNotice(S.trackResult.error || uiLabel("未找到对应编号"))) + '</div>';
      } else {
        var tr = S.trackResult;
        trackResHTML = '<div class="kv-item" style="flex-direction:column;align-items:stretch;gap:5px;font-size:11.5px">' +
          '<div style="display:flex;gap:5px;flex-wrap:wrap">' +
            '<span class="pill-badge">' + uiLabel("消息 ") + esc(uiLabel(tr.message?.label || "")) + '</span>' +
            '<span class="pill-badge">' + uiLabel("作业 ") + esc(uiLabel(tr.job?.label || "")) + '</span>' +
            '<span class="pill-badge">' + uiLabel("成果 ") + esc(uiLabel(tr.artifact?.label || "")) + '</span>' +
          '</div>' +
          '<div>' + esc(uiNotice(tr.last_progress || "")) + '</div>' +
          '<div style="color:var(--text-3)">' + esc(uiNotice(tr.recommended_action || "")) + '</div>' +
        '</div>';
      }
    }
    var recovHTML = "";
    if (S.recoveryReport && S.recoveryReport.mission_id === S.missionId) {
      recovHTML = (S.recoveryReport.jobs || []).map(function(rj) {
        return '<div class="kv-item" style="flex-direction:column;align-items:stretch;gap:3px;font-size:11.5px">' +
          '<div style="display:flex;justify-content:space-between"><strong>' + esc(actorOf(rj.agent).name) + ' · ' + esc(rj.phase) + '</strong><span class="mono">' + esc(rj.decision) + '</span></div>' +
          '<div style="color:var(--text-3)">' + esc(uiNotice(rj.reason || "")) + '</div>' +
        '</div>';
      }).join("");
    }

    bodyHTML =
      '<div><div style="font-size:12px;font-weight:600;color:var(--text-2);margin-bottom:8px">' + uiLabel("按编号查询进度 (Job / Message ID)") + '</div>' +
        '<div style="display:flex;gap:6px;margin-bottom:6px">' +
          '<input class="modern-input mono" style="font-size:11.5px;padding:6px 8px" data-bind="track-id" value="' + esc(S.trackQuery || "") + '" placeholder="job_... / msg_..." />' +
          '<button class="btn sm" data-act="track-id">' + uiLabel("查询") + '</button>' +
        '</div>' +
        (trackResHTML ? '<div class="kv-list">' + trackResHTML + '</div>' : '') +
      '</div>' +
      '<div><div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px">' +
        '<span style="font-size:12px;font-weight:600;color:var(--text-2)">' + uiLabel("任务后台作业 (Jobs)") + '</span>' +
        (S.mode === "mission" && S.missionId ? '<button class="micro-act" data-act="inspect-recovery">' + uiLabel("核对恢复状态") + '</button>' : '') +
      '</div>' +
        '<div class="kv-list">' + jobRows + lateNote + recovHTML + '</div>' +
      '</div>' +
      '<div><div style="font-size:12px;font-weight:600;color:var(--text-2);margin-bottom:8px">' + uiLabel("审计签名回执 (SHA-256 Receipts)") + '</div>' +
        '<div class="kv-list">' + recRows + '</div>' +
      '</div>';
  }

  return '<div class="drawer-hdr">' +
      '<div><div style="font-size:15px;font-weight:650">' + uiLabel("设置与运行态遥测") + '</div>' +
      '<div style="font-size:11.5px;color:var(--text-3)">' + uiLabel("插件监听开关、拓扑图与审计回执集中管理") + '</div></div>' +
      '<label style="display:inline-flex;align-items:center;gap:4px;font-size:11px;color:var(--text-3);cursor:pointer"><input type="checkbox" id="diagIncludeLogs"><span>' + uiLabel("包含脱敏日志") + '</span></label>' +
      '<button class="micro-act" data-act="export-diagnostics">' + uiLabel("导出脱敏诊断") + '</button>' +
      '<button class="micro-act" data-act="export-diagnostics-bundle">' + uiLabel("导出脱敏诊断包 (.zip)") + '</button>' +
      '<button class="icon-btn" data-act="close-settings" aria-label="' + uiLabel("关闭") + '">' + IC.close + '</button>' +
    '</div>' +
    '<div class="drawer-tabs"><div class="seg-ctrl" style="width:100%">' + dTabs + '</div></div>' +
    '<div class="drawer-body">' + bodyHTML + '</div>';
}

/* ==========================================================================
   Zero-Flicker, Focus-Safe Live Sync & Render Engine
   ========================================================================== */
let composerKey="";
const savedDrafts=new Map();

function currentDialogue(){
  if(S.mode==="mission" && activeMissionDetail?.mission?.mission_id===S.missionId)return activeMissionDetail;
  if(S.mode==="thread" && activeThreadDetail?.thread?.thread_id===S.threadId)return activeThreadDetail;
  return null;
}

function selectedTeam(m){
  return m?.charter?.members?.map(a=>a.agent) || m?.participants || [];
}

function syncComposerBar() {
  const detail=currentDialogue();
  const show=!!detail && (S.mode==="thread" || S.missionTab==="dialogue");
  const dock=meshId("composerDock"),input=meshId("composerInput"),sel=meshId("recipientSelect");
  const key=show?fileKey():"";
  if(key!==composerKey){
    if(composerKey) savedDrafts.set(composerKey,{text:input.value,to:sel.value});
    composerKey=key;
    input.value=savedDrafts.get(key)?.text||"";
    lastRecipientSig="";
  }
  dock.classList.toggle("hidden", !show);
  if(!show){meshId("sendMsgBtn").disabled=sendingDirective;return;}

  const m=detail.mission, team=selectedTeam(m);
  const isBot=!!detail.thread?.metadata?.ds_bot_chat;
  const disconnected=isBot&&overviewData.bot_chat?.thread_id!==detail.thread.thread_id;
  const active=isBot?["ds-bot"]:(overviewData.agents||[]).map(a=>a.agent_id);
  const list=m?team:active;
  const closed=disconnected||["resolved","cancelled"].includes(m?.status)||detail.thread?.status==="archived";
  const sig=JSON.stringify([uiLanguage,active,list,m?.lead,closed,!!m,isBot]);
  if(sig!==lastRecipientSig){
    const before=lastRecipientSig?sel.value:savedDrafts.get(key)?.to;
    const suggested=m?(m.lead||list[0]):(list[0]||"broadcast");
    const canSelect=!!m&&team.length>1;
    const missing=before && before!=="broadcast" && !(canSelect&&before==="selected") && !list.includes(before);
    sel.innerHTML=(missing?'<option value="" disabled>' + uiLabel("请重新选择收件人") + '</option>':"")+
      list.map(id=>'<option value="'+esc(id)+'" '+(!active.includes(id)?'disabled':'')+'>@ '+
        esc(actorOf(id).name)+(!active.includes(id)?uiLabel(" · 未连接"):'')+'</option>').join("")+
      (canSelect?'<option value="selected">'+uiLabel("@ 指定成员 · 发送前勾选")+'</option>':"")+
      (isBot?"":m?'<option value="broadcast">' + uiLabel("@ 本次编队 · ")+uiCount(team.length," 人逐一投递","individual delivery") + '</option>':
      '<option value="broadcast">' + uiLabel("@ 全员公告 · 不自动接单") + '</option>');
    sel.value=missing?"":before||suggested;
    lastRecipientSig=sig;
  }
  sel.disabled=closed;
  input.disabled=closed;
  input.placeholder=disconnected?uiLabel("请重新连接原 DS Bot 对话"):closed?uiLabel("会话已结束或归档"):uiLabel("补充本轮要求，忙碌的自动监听端将在后续轮次接收。Enter 发送，Shift + Enter 换行");
  meshId("sendMsgBtn").disabled=closed||sendingDirective;
  dock.querySelector('[data-act="file-add"]').disabled=closed||isBot;
  meshId("quoteTaskBtn").classList.toggle("hidden",!m||closed);
  sel.onchange=()=>syncComposerBar();
  meshId("meshChips").innerHTML=chips(key);
  syncRuntimeComposer();
  const crEl=meshId("composerReadiness");
  if(crEl){
    const targetId=sel.value;
    const rInfo=(!isBot && !closed && targetId && targetId!=="broadcast")?overviewData.readiness?.[targetId]:null;
    const held=(detail.held_members||[]).filter(a=>a===targetId||targetId==="broadcast");
    if(held.length){
      crEl.textContent=held.map(a=>actorOf(a).name).join(", ")+" · "+uiLabel("已暂停接单，补充指令将排队，可撤回");
      crEl.hidden=false;
    }else if(rInfo && !rInfo.can_auto_accept){
      crEl.textContent=uiLabel("派发前接单检查：")+actorOf(targetId).name+" · "+uiLabel(rInfo.label)+" — "+uiNotice(rInfo.reason);
      crEl.hidden=false;
    }else{
      crEl.hidden=true;
      crEl.textContent="";
    }
  }
}

function isUserEditingMainForm() {
  if (isComposingIME) return true;
  var ae = document.activeElement;
  if (!ae) return false;
  var tag = ae.tagName;
  if (tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT") return false;
  return document.getElementById("mainScroll").contains(ae);
}

function isUserEditingDrawerForm() {
  if (isComposingIME) return true;
  var ae = document.activeElement;
  if (!ae) return false;
  var tag = ae.tagName;
  if (tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT") return false;
  var dr = document.getElementById("settingsDrawer");
  return !!(dr && dr.contains(ae));
}

function renderUI(forceMain) {
  document.body.dataset.palette = S.palette;
  document.getElementById("appShell").classList.toggle("sidebar-collapsed", S.sidebarCollapsed);

  var sbHTML = renderSidebar();
  if (sbHTML !== lastSidebarHash) {
    lastSidebarHash = sbHTML;
    var sbEl = document.getElementById("sidebarPane");
    var sbSc = sbEl.querySelector(".nav-scroll")?.scrollTop || 0;
    sbEl.innerHTML = sbHTML;
    var sbScNew = sbEl.querySelector(".nav-scroll");
    if (sbScNew) sbScNew.scrollTop = sbSc;
  }

  var hdrHTML = renderHeader();
  if (hdrHTML !== lastHeaderHash) {
    lastHeaderHash = hdrHTML;
    document.getElementById("wsHeader").innerHTML = hdrHTML;
  }

  var updBannerHTML = renderUpdateBanner();
  if (updBannerHTML !== lastUpdateBannerHash) {
    lastUpdateBannerHash = updBannerHTML;
    document.getElementById("updateBannerMount").innerHTML = updBannerHTML;
  }

  var subHTML = renderSubnav();
  if (subHTML !== lastSubnavHash) {
    lastSubnavHash = subHTML;
    document.getElementById("subnavMount").innerHTML = subHTML;
  }

  syncComposerBar();

  var mainEl = document.getElementById("mainScroll");
  var isChat = S.mode === "thread" || (S.mode === "mission" && S.missionTab === "dialogue");
  mainEl.classList.toggle("chat-layout", isChat);

  if (forceMain || !isUserEditingMainForm()) {
    var nextMainHTML = "";
    if (S.mode === "new_mission") nextMainHTML = renderNewMissionForm();
    else if (S.mode === "agent_hub") nextMainHTML = renderAgentHubView();
    else if (S.mode === "new_agent") nextMainHTML = renderNewAgentForm();
    else if (S.mode === "thread" && activeThreadDetail) {
      nextMainHTML = renderDialogueView(activeThreadDetail.messages || [], "", activeThreadDetail.live_streams || []);
    } else if (S.mode === "mission" && activeMissionDetail) {
      if (S.missionTab === "proposals") nextMainHTML = renderProposalsView(activeMissionDetail);
      else if (S.missionTab === "claims") nextMainHTML = renderEvidenceView(activeMissionDetail);
      else if (S.missionTab === "charter") nextMainHTML = renderCharterView(activeMissionDetail);
      else if (S.missionTab === "diff") nextMainHTML = renderDiffView(activeMissionDetail);
      else nextMainHTML = renderDialogueView(activeMissionDetail.messages || [], renderPipelineBanner(activeMissionDetail), activeMissionDetail.live_streams || []);
    } else {
      nextMainHTML = '<div class="container"><div class="empty-box">' + uiLabel("正在同步全网状协作总线数据…") + '</div></div>';
    }

    if (forceMain || nextMainHTML !== lastMainHash) {
      var wasNearBottom = isChat && (mainEl.scrollHeight - mainEl.scrollTop - mainEl.clientHeight < 90);
      var prevScroll = mainEl.scrollTop;
      var hadPrev = !!lastMainHash;
      lastMainHash = nextMainHTML;
      mainEl.innerHTML = nextMainHTML;
      if (forceMain === "top") mainEl.scrollTop = 0;
      else if (forceMain === "bottom" || (hadPrev && wasNearBottom)) mainEl.scrollTop = mainEl.scrollHeight;
      else mainEl.scrollTop = prevScroll;
    }
  }

  var scrim = document.getElementById("drawerScrim");
  var drawer = document.getElementById("settingsDrawer");
  scrim.classList.toggle("open", S.settingsOpen);
  drawer.classList.toggle("open", S.settingsOpen);
  drawer.setAttribute("aria-hidden", S.settingsOpen ? "false" : "true");
  if (S.settingsOpen && (forceMain || !isUserEditingDrawerForm())) {
    var drHTML = renderSettingsDrawer();
    if (drHTML !== lastDrawerHash) {
      lastDrawerHash = drHTML;
      var dBody = drawer.querySelector(".drawer-body");
      var dScroll = dBody ? dBody.scrollTop : 0;
      drawer.innerHTML = drHTML;
      var dBodyNew = drawer.querySelector(".drawer-body");
      if (dBodyNew) dBodyNew.scrollTop = dScroll;
    }
  }
  meshId("mountRefBtn").classList.toggle("hidden",currentMounts().length===0);
  updateCatalog();
}

/* ==========================================================================
   Live Backend Polling (`1500ms`)
   ========================================================================== */
let refreshBusy = false, refreshSerial=0;

async function refresh(forceMain) {
  if (refreshBusy && !forceMain) return;
  refreshBusy = true;
  const serial=++refreshSerial;
  try {

    var ovResp = await fetch("/api/overview?include_archived=" + (S.showArchived ? "1" : "0") + ((S.settingsOpen || S.mode==="agent_hub") ? "&preflight=1" : ""));
    if (!ovResp.ok) return;
    const snapshot = await ovResp.json();

    if(serial!==refreshSerial)return;
    overviewData = snapshot;
    agentsById = {};
    (overviewData.discovered_agents || []).forEach(function(d) { agentsById[d.agent_id] = d; });
    (overviewData.all_known_agents || []).forEach(function(a) { agentsById[a.agent_id] = a; });
    (overviewData.agents || []).forEach(function(a) { agentsById[a.agent_id] = a; });

    if (!S.initialized) {
      S.initialized = true;
      if ((overviewData.agents || []).length === 0) {
        S.mode = "agent_hub";
      } else if ((overviewData.missions || []).length > 0) {
        S.mode = "mission";
        S.missionId = overviewData.missions[0].mission_id;
        S.threadId = overviewData.missions[0].thread_id;
        S.missionTab = "dialogue";
      } else {
        S.mode = "new_mission";
      }
    }

    if (S.mode === "mission" && S.missionId) {
      var mResp = await fetch("/api/missions/" + encodeURIComponent(S.missionId));
      if (mResp.ok) {
        const next=await mResp.json();
        if(serial!==refreshSerial||S.mode!=="mission"||S.missionId!==next.mission?.mission_id)return;
        activeMissionDetail=next;
        S.threadId = activeMissionDetail.mission?.thread_id || S.threadId;
        if (S.missionTab === "claims") await fetchMissionEvidenceData(S.missionId);
        if (S.missionTab === "diff") await fetchMissionWorktrees(S.missionId, true, true);
      }
    } else if (S.mode === "thread" && S.threadId) {
      var tResp = await fetch("/api/thread/" + encodeURIComponent(S.threadId));
      if (tResp.ok) {
        const next=await tResp.json();
        if(serial!==refreshSerial||S.mode!=="thread"||S.threadId!==next.thread?.thread_id)return;
        activeThreadDetail=next;
      }
    }

    if(serial===refreshSerial)renderUI(forceMain);
  } catch (err) {
    console.error("Mesh refresh error:", err);
  } finally {
    if(serial===refreshSerial)refreshBusy = false;
  }
}

/* ==========================================================================
   Action & API Dispatchers
   ========================================================================== */
let sendingDirective=false;
async function sendCommanderMessage() {
  const input=meshId("composerInput"), detail=currentDialogue(), key=fileKey();
  if(!detail||composerKey!==key||addingFiles||sendingDirective||meshId("sendMsgBtn").disabled)return;
  const files=filePayload(key), draft=input.value;
  const text=draft.trim() || (files.length?uiLabel("请查看附件并概述内容。"):"");
  if(!text)return toast(uiLabel("请先输入指令内容"),true);
  const tid=detail.thread.thread_id, rec=meshId("recipientSelect").value;
  if(!tid||!rec||meshId("recipientSelect").selectedOptions[0]?.disabled)return toast(uiLabel("请选择当前可用的接收人"),true);
  const team=selectedTeam(detail.mission);
  if(rec==="broadcast" && detail.mission && team.length>1 &&
     !confirm(uiLabel("将分别派给 ")+team.map(id=>actorOf(id).name).join(uiLabel("、"))+uiLabel("，每个客户端都可能产生费用。继续发送？")))return;
  sendingDirective=true;
  meshId("sendMsgBtn").disabled=true;
  try{
    const recipients=rec==="selected"?await chooseGuidanceRecipients(team,detail.held_members||[],key):undefined;
    if(rec==="selected"&&(!recipients?.length||composerKey!==key||input.value!==draft))return;
    const res=await meshPost("/api/send",{thread_id:tid,recipient:rec,recipients,team,body:text,files,reference:draftRefs.get(key)?.reference});
    forgetFiles(key);
    if(composerKey===key){
      if(input.value===draft)input.value="";
      drawFiles();
    } else if(savedDrafts.get(key)?.text===draft)savedDrafts.delete(key);
    toast(["broadcast","selected"].includes(rec)?detail.mission?uiLabel("已分别投递给 ")+uiCount(res.count," 名成员","team member"):uiLabel("已发布全员公告"):uiLabel("指令已加入 ")+actorOf(rec).name+uiLabel(" 的收件箱"));
    lastMainHash="";
    refresh(composerKey===key?"bottom":true);
  }catch(err){toast(err.message,true);}
  finally{sendingDirective=false;syncComposerBar();}
}

async function loadMissionDiff(mid, pathOverride) {
  var target = (pathOverride !== undefined ? pathOverride : (document.getElementById("diffPathInput")?.value || "")).trim();
  var r = await fetch("/api/diff?mission_id=" + encodeURIComponent(mid) + "&path=" + encodeURIComponent(target));
  var d = await r.json();
  S.diffCacheByMission[mid] = { target: target, res: d };
  lastMainHash = "";
  renderUI(true);
}

document.addEventListener("compositionstart", function() { isComposingIME = true; });
document.addEventListener("compositionend", function() { isComposingIME = false; });

document.addEventListener("input", function(e) {
  var el = e.target;
  var b = el.dataset.bind;
  if (!b) return;
  if (b === "search") {
    S.searchQuery = el.value;
    var pos = el.selectionStart;
    lastMainHash = "";
    renderUI(true);
    var sIn = document.getElementById("chatSearchInput");
    if (sIn) { sIn.focus(); sIn.setSelectionRange(pos, pos); }
  } else if (b === "nm-effort") {
    const row=S.newMission.effortAdvice?.[el.dataset.member];
    if(row && Object.hasOwn(row.stages, el.dataset.phase) && (!el.value||row.options.includes(el.value)))
      row.stages[el.dataset.phase]=el.value;
  } else if (b === "nm-role") {
    const nm=S.newMission;
    if(nm.roles&&nm.parts.includes(el.dataset.member))nm.roles[el.dataset.member]=el.value;
  } else if (b === "nm") {
    S.newMission[el.dataset.key] = el.value;
  } else if (b === "na") {
    S.newAgent[el.dataset.key] = el.value;
  } else if (b === "env") {
    ensureEnvDraft()[el.dataset.key] = el.value;
  } else if (b === "track-id") {
    S.trackQuery = el.value;
  } else if (b === "claim-src") {
    collabCache.draftClaim.source_message_id = el.value;
  } else if (b === "claim-ver") {
    collabCache.draftClaim.verification_method = el.value;
  } else if (b === "claim-text") {
    collabCache.draftClaim.claim_text = el.value;
  } else if (b === "ledger-cat") {
    collabCache.draftLedger.category = el.value;
  } else if (b === "ledger-src") {
    collabCache.draftLedger.source_message_id = el.value;
  } else if (b === "ledger-sum") {
    collabCache.draftLedger.summary = el.value;
  } else if (b === "wt-delivery-path" && activeMissionDetail?.mission) {
    wtCache.deliveryPaths[activeMissionDetail.mission.mission_id] = el.value;
  } else if (b === "wt-test-cmd") {
    wtCache.testCmd = el.value;
  } else if (b === "diff-target" && activeMissionDetail?.mission) {
    var mid = activeMissionDetail.mission.mission_id;
    var cur = S.diffCacheByMission[mid] || { target: "", res: null };
    cur.target = el.value;
    S.diffCacheByMission[mid] = cur;
  } else if (activeMissionDetail?.mission) {
    var draft = getCharterDraft(activeMissionDetail);
    if (b === "charter-role" && draft.members[+el.dataset.idx]) draft.members[+el.dataset.idx].role = el.value;
    else if (b === "charter-paths" && draft.members[+el.dataset.idx]) draft.members[+el.dataset.idx].paths = el.value;
    else if (b === "charter-notes") draft.notes = el.value;
  }
});

document.addEventListener("keydown", function(e) {
  if (document.querySelector("dialog[open]")) return;
  if (e.key === "Escape" && S.settingsOpen) {
    S.settingsOpen = false;
    renderUI(false);
    return;
  }
  if (e.target && e.target.id === "composerInput" && e.key === "Enter" && !e.shiftKey && !isComposingIME) {
    e.preventDefault();
    sendCommanderMessage();
  }
});

document.addEventListener("click", async function(e) {
  var btn = e.target.closest("[data-act]");
  if (!btn || btn.disabled) return;
  var act = btn.dataset.act;
  var val = btn.dataset.val;

  if (act === "toggle-archive") e.stopPropagation();
  if (await handleCollabAction(act, btn, val)) return;
  if (await handleWorktreeAction(act, btn, val)) return;

  switch (act) {
    case "toggle-sidebar":
      S.sidebarCollapsed = !S.sidebarCollapsed;
      renderUI(false);
      break;
    case "set-language":
      switchLanguage(val, btn.closest("#settingsDrawer") ? "drawer" : "header");
      break;
    case "set-palette":
      S.palette = val;
      try { localStorage.setItem(PALETTE_KEY, val); } catch (_) {}
      lastHeaderHash = "";
      lastDrawerHash = "";
      renderUI(false);
      break;
    case "open-settings":
      S.settingsOpen = true;
      lastDrawerHash = "";
      renderUI(false);
      break;
    case "open-update-dialog":
      openUpdateDialog();
      break;
    case "stage-update":
      await triggerStageUpdate();
      break;
    case "apply-staged-update":
      await triggerApplyUpdate();
      break;
    case "dismiss-update-banner":
      S.updateBannerDismissed = true;
      lastUpdateBannerHash = null;
      renderUI(false);
      break;
    case "check-updates-now":
      await triggerUpdateCheck(true);
      break;
    case "update-snooze":
      try {
        var sDays = Number(val || 30);
        await applyUpdatePreference({ snooze_days: sDays }, uiLabel("已设置暂缓提醒 ") + sDays + uiLabel(" 天（顶部快捷更新按钮仍可使用）"));
      } catch (err) { toast(uiNotice(err.message), true); }
      break;
    case "update-notify-mode":
      try {
        var msgMode = val === "off"
          ? uiLabel("已长期关闭自动更新检查，可在设置中随时手动检查")
          : val === "button_only"
            ? uiLabel("已暂停更新推送提醒（有新版本时仍可在顶部快捷更新）")
            : uiLabel("已恢复更新推送提醒");
        await applyUpdatePreference({ notify_mode: val }, msgMode);
      } catch (err) { toast(uiNotice(err.message), true); }
      break;
    case "update-reset-reminders":
      try {
        S.updateBannerDismissed = false;
        await applyUpdatePreference({ reset_reminders: true }, uiLabel("已恢复更新推送提醒"));
      } catch (err) { toast(uiNotice(err.message), true); }
      break;
    case "bot-connect": botConnect();break;
    case "bot-open": await botOpen(overviewData.bot_chat);break;
    case "bot-drop":
      try{await meshPost("/api/ds-bot/chat",{action:"disconnect"});lastDrawerHash="";await refresh(true);}
      catch(err){toast(uiNotice(err.message),true);}
      break;
    case "close-settings":
      S.settingsOpen = false;
      renderUI(false);
      break;
    case "set-drawer-tab":
      S.settingsTab = val;
      lastDrawerHash = "";
      renderUI(false);
      break;
    case "member-dispatch": memberDispatchDialog(activeMissionDetail);break;
    case "withdraw-directive": {
      const detail=currentDialogue();
      if(!detail)return;
      btn.disabled=true;
      try{
        await meshPost("/api/directives/withdraw",{message_id:val,thread_id:detail.thread.thread_id});
        toast(uiLabel("已撤回，记录仍可查阅"));
      }catch(err){toast(err.message,true);}
      finally{btn.disabled=false;await refresh(true);}
      break;
    }
    case "select-mission":
      S.mode = "mission";
      S.missionId = val;
      activeMissionDetail=null;
      syncComposerBar();
      S.agentFilter = "all";
      S.highlightMsgId = null;
      lastMainHash = "";
      await refresh("top");
      break;
    case "select-thread":
      S.mode = "thread";
      S.threadId = val;
      activeThreadDetail=null;
      syncComposerBar();
      S.agentFilter = "all";
      S.highlightMsgId = null;
      lastMainHash = "";
      await refresh("top");
      break;
    case "set-mission-tab":
      S.missionTab = val;
      if (val === "claims" && S.missionId) await fetchMissionEvidenceData(S.missionId);
      if (val === "diff" && S.missionId) await fetchMissionWorktrees(S.missionId, true);
      lastSubnavHash = "";
      lastMainHash = "";
      renderUI("top");
      break;
    case "set-arch-view":
      S.showArchived = val === "1";
      lastSidebarHash = "";
      await refresh(false);
      break;
    case "toggle-archive": {
      var toArch = btn.dataset.arch === "1";
      try {
        await meshPost("/api/thread/" + encodeURIComponent(val) + "/archive", { status: toArch ? "archived" : "open" });
        toast(toArch ? uiLabel("线程已归档") : uiLabel("线程已恢复至活跃列表"));
      } catch (err) { toast(uiNotice(err.message), true); }
      lastSidebarHash = "";
      await refresh(false);
      break;
    }
    case "archive-tests": {
      try {
        var ad = await meshPost("/api/threads/archive-tests", {});
        toast(uiLabel("已扫描归档 ") + uiCount(ad.archived_count || 0, " 条非任务测试线程", "thread without a mission"));
      } catch (err) { toast(uiNotice(err.message), true); }
      lastSidebarHash = "";
      await refresh(false);
      break;
    }
    case "set-filter":
      S.agentFilter = val;
      S.highlightMsgId = null;
      lastMainHash = "";
      renderUI("top");
      break;
    case "toggle-expand-all":
      S.expandAll = !S.expandAll;
      lastMainHash = "";
      renderUI(true);
      break;
    case "toggle-fold":
      S.expandedMap[val] = !S.expandedMap[val];
      lastMainHash = "";
      renderUI(true);
      break;
    case "toggle-prop":
      S.expandedProp[val] = !S.expandedProp[val];
      lastMainHash = "";
      renderUI(true);
      break;
    case "jump-msg": {
      var msgs = (S.mode === "mission" ? activeMissionDetail?.messages : activeThreadDetail?.messages) || [];
      var target = msgs.filter(function(x) { return x.message_id === val; })[0];
      if (target && !msgMatches(target)) {
        S.agentFilter = "all";
        S.searchQuery = "";
      }
      S.highlightMsgId = val;
      lastMainHash = "";
      renderUI(true);
      var row = document.getElementById("turn-msg-" + val);
      if (row) row.scrollIntoView({ behavior: "smooth", block: "center" });
      break;
    }
    case "verify-msg":
      try {
        await meshPost("/api/review", { message_id: val, review_status: "verified" });
        toast(uiLabel("已标记为人工已核验"));
      } catch (err) { toast(uiNotice(err.message), true); }
      lastMainHash = "";
      await refresh(true);
      break;
    case "copy-raw":
      copyTextRaw(decodeURIComponent(val || ""), uiLabel("已复制到剪贴板"));
      break;
    case "copy-bind":
      copyTextRaw(buildBindPrompt(val), uiLabel("已复制 ") + actorOf(val).name + uiLabel(" 接入指令"));
      break;
    case "file-add": {
      if(addingFiles || S.submitting || meshId("sendMsgBtn").disabled) break;
      const picker=document.createElement("input");
      picker.type="file"; picker.multiple=true;
      picker.onchange=()=>addFiles(picker.files); picker.click(); break;
    }
    case "file-vision":
    case "file-inline":
    case "quote-mission":
    case "quote-message":
    case "drop-ref":
      await attachMaterial(act,val); break;
    case "file-remove": {
      if(sendingDirective||S.submitting||addingFiles)break;
      const f=draftFiles.get(fileKey()).splice(Number(val),1)[0];
      if(f.thumb) URL.revokeObjectURL(f.thumb);
      drawFiles(); break;
    }
    case "zip-select":
      if(sendingDirective||S.submitting||addingFiles)break;
      chooseZip(draftFiles.get(fileKey())[Number(val)]); break;
    case "send-message":
      await sendCommanderMessage();
      break;
    case "toggle-mission-auto": {
      var polCur = activeMissionDetail?.mission?.mission_id === val ? getEffectivePolicy(activeMissionDetail) : { auto_advance: !!getMissionPref(val).auto };
      var nextAuto = !polCur.auto_advance;
      try {
        await meshPost("/api/missions/" + encodeURIComponent(val) + "/policy", { auto_advance: nextAuto, paused_reason: "" });
        setMissionPref(val, { auto: nextAuto });
      } catch (err) { toast(uiNotice(err.message),true); break; }
      lastMainHash = "";
      await refresh(true);
      toast(nextAuto ? uiLabel("后台自动流转已开启（关闭页面后仍按安全边界推进，遇写权限自动暂停）") : uiLabel("后台自动流转已暂停"));
      break;
    }
    case "set-mission-disp":
      if (activeMissionDetail?.mission) {
        var dmMid = activeMissionDetail.mission.mission_id;
        try {
          await meshPost("/api/missions/" + encodeURIComponent(dmMid) + "/policy", { dispatch_mode: val });
          setMissionPref(dmMid, { dispatchMode: val });
        } catch (err) { toast(uiNotice(err.message),true); break; }
        lastMainHash = "";
        await refresh(true);
      }
      break;
    case "track-id": {
      const q = (S.trackQuery || "").trim();
      if (!q) { toast(uiLabel("请输入 job_id 或 message_id"), true); break; }
      try {
        const resp = await fetch("/api/track?id=" + encodeURIComponent(q));
        S.trackResult = await resp.json();
      } catch (err) {
        S.trackResult = { ok: false, error: String(err) };
      }
      lastDrawerHash = "";
      renderUI(false);
      break;
    }
    case "inspect-recovery": {
      if (S.mode !== "mission" || !S.missionId) break;
      try {
        const resp = await fetch("/api/missions/" + encodeURIComponent(S.missionId) + "/recovery");
        if (resp.ok) {
          S.recoveryReport = await resp.json();
          toast(uiLabel("已核对当前任务恢复状态"));
        } else {
          toast(uiLabel("核对恢复状态失败"), true);
        }
      } catch (err) {
        toast(String(err), true);
      }
      lastDrawerHash = "";
      renderUI(false);
      break;
    }
    case "export-diagnostics": {
      var incLogs = !!document.getElementById("diagIncludeLogs")?.checked;
      if (incLogs && !confirm(uiLabel("已勾选包含脱敏日志尾部，分享前请人工复核内容。继续导出？"))) break;
      var report = await fetch("/api/diagnostics" + (incLogs ? "?include_logs=1" : ""));
      if (!report.ok) { toast(uiLabel("诊断导出失败"), true); break; }
      var link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob([JSON.stringify(await report.json(), null, 2)], {type:"application/json"}));
      link.download = "mesh-diagnostics.json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 30000);
      break;
    }
    case "export-diagnostics-bundle": {
      var incLogsZip = !!document.getElementById("diagIncludeLogs")?.checked;
      if (incLogsZip && !confirm(uiLabel("已勾选包含脱敏日志尾部，分享前请人工复核内容。继续导出？"))) break;
      var zipResp = await fetch("/api/diagnostics/bundle" + (incLogsZip ? "?include_logs=1" : ""));
      if (!zipResp.ok) { toast(uiLabel("诊断导出失败"), true); break; }
      var zipLink = document.createElement("a");
      zipLink.href = URL.createObjectURL(await zipResp.blob());
      zipLink.download = "mesh-diagnostics-bundle.zip";
      zipLink.click();
      setTimeout(() => URL.revokeObjectURL(zipLink.href), 30000);
      break;
    }
    case "cancel-live-turn": await cancelLiveTurn(val, btn); break;
    case "mission-retry-handoff":
    case "mission-skip":
    case "mission-replace":
    case "mission-cancel":
    case "mission-resolve": {
      const d=activeMissionDetail;
      if(!d?.mission)break;
      const mid=d.mission.mission_id;
      const op=act.slice(8);
      let replacement="";
      if(op==="replace"){
        const choices=overviewData.agents.filter(a=>!d.mission.participants.includes(a.agent_id));
        const chosen=prompt(uiLabel("输入替补成员编号。任务内容和附件将发送给对应客户端。") + "\n"+choices.map((a,i)=>(i+1)+" · "+a.display_name).join("\n"));
        if(!chosen) break;
        replacement=choices[Number(chosen)-1]?.agent_id;
        if(!replacement){toast(uiLabel("无效的成员编号"),true);break;}
      }
      const label={"retry-handoff":uiLabel("请确认原主责已停止处理，重新派发当前章程可能产生费用。继续？"),resolve:uiLabel("已核对主责回执和实际结果，确认验收结项？"),cancel:uiLabel("取消任务并停止后续编排？"),skip:uiLabel("移除此成员并保留其他结果？"),replace:uiLabel("移除原成员并将本阶段请求发给 ")+replacement+uiLabel("？")}[op];
      if(!confirm(label+(op==="resolve"?"":uiLabel(" 已在客户端开始的生成不会被强制中断。"))))break;
      try{
        setMissionPref(mid,{auto:false});
        try { await meshPost("/api/missions/"+encodeURIComponent(mid)+"/policy",{auto_advance:false}); } catch(_){}
        const outcome=await meshPost("/api/missions/"+encodeURIComponent(mid)+"/control",{action:op,job_id:val,replacement,receipt:d.receipt_id});
        delete S.charterDraftByMission[mid];
        const stopWarn=outcome.stop_semantics?.billing_warning;
        toast(outcome.desktop_opened===false?uiLabel("已验收，Codex 桌面未打开，可手动定位"):stopWarn?uiNotice(stopWarn):uiLabel("已更新任务"));
      }catch(e){toast(e.message,true);}
      await refresh(true);break;
    }
    case "retry-job": {
      if (!activeMissionDetail?.mission || !confirm(uiLabel("请先确认原客户端已停止处理。仅重试此成员？"))) break;
      try {
        await meshPost("/api/missions/" + encodeURIComponent(activeMissionDetail.mission.mission_id) + "/retry",
                       {job_id:val,confirm_ambiguous:true});
        toast(uiLabel("已重新派单"));
      } catch(e) { toast(uiNotice(e.message)||uiLabel("重试失败"), true); }
      await refresh(true);
      break;
    }
    case "trigger-propose":
    case "trigger-review": {
      const m=activeMissionDetail?.mission;
      const review=act==="trigger-review";
      if(!m || m.mission_id!==S.missionId || m.status!==(review?"proposals_ready":"draft"))break;
      const pref=getEffectivePolicy(activeMissionDetail);
      if(review && pref.auto_advance)break;
      btn.disabled=true;
      try {
        await meshPost("/api/missions/"+encodeURIComponent(m.mission_id)+(review?"/review":"/propose"),
          {dispatch_mode:pref.dispatch_mode||"interactive"});
        toast(review?uiLabel("已启动交叉互评"):uiLabel("已发起方案征集"));
      } catch(e) {
        toast(uiLabel("请求未获确认，请核对当前进度。")+uiNotice(e.message),true);
      } finally {
        lastMainHash="";
        await refresh(true);
        if(btn.isConnected)btn.disabled=false;
      }
      break;
    }
    case "toggle-charter-mem":
      if (activeMissionDetail) {
        var d1 = getCharterDraft(activeMissionDetail);
        if (d1.members[+val]?.agent===d1.lead)toast(uiLabel("请先选择其他主责"),true);
        else if (d1.members[+val]) d1.members[+val].on = !d1.members[+val].on;
        lastMainHash = "";
        renderUI(true);
      }
      break;
    case "set-charter-lead":
      if (activeMissionDetail) {
        var d2 = getCharterDraft(activeMissionDetail);
        d2.lead = val;
        d2.members.forEach(x=>{if(x.agent===val)x.on=true;});
        lastMainHash = "";
        renderUI(true);
      }
      break;
    case "submit-charter": {
      if (!canSubmitCharter(activeMissionDetail?.mission) || activeMissionDetail.mission.mission_id!==S.missionId) break;
      var mid3 = activeMissionDetail.mission.mission_id;
      var d3 = getCharterDraft(activeMissionDetail);
      var mems = d3.members.filter(function(x) { return x.on; }).map(function(x) {
        return { agent: x.agent, role: (x.role ?? uiLabel(x.defaultRole)).trim(), allowed_write_paths: x.paths.trim() };
      });
      if (!mems.length) { toast(uiLabel("请至少勾选一名参与成员"), true); break; }
      const writes=mems.filter(x=>x.allowed_write_paths);
      if(writes.length && !confirm(uiLabel("请核对本次签发的写入范围。宿主可能拒绝写入。") + "\n"+writes.map(x=>x.agent+"\n"+x.allowed_write_paths).join("\n")+"\n" + uiLabel("确认签发？")))break;
      if(activeMissionDetail.mission.status==="executing" && !confirm(uiLabel("更新章程可能再次派发给主责。原任务仍可能继续执行，请先核对已有结果。确认更新？")))break;
      btn.disabled=true;
      try {
        const result=await meshPost("/api/missions/"+encodeURIComponent(mid3)+"/approve",
          {lead:d3.lead, members:mems, notes:d3.notes.trim()});
        const isolated=result.mission?.charter?.isolation_mode==="git_worktree";
        if (isolated) toast(uiLabel("请为可写成员创建工作树，再确认派发"));
        else if(result.mission?.charter?.fallback_writer)toast(uiLabel("仅以下成员获写入授权") + " · " + result.mission.charter.fallback_writer);
        else toast(result.charter_message?uiLabel("任务章程已正式签发并投递给主责"):uiLabel("章程未发生变化，已保留原派单"));
        delete S.charterDraftByMission[mid3];
        if(S.missionId===mid3 && S.mode==="mission") {
          S.missionTab=isolated?"diff":"dialogue";
          if(isolated) await fetchMissionWorktrees(mid3,true);
        }
      } catch(e) {
        toast(uiLabel("签发未获确认，请先核对原派单。")+uiNotice(e.message),true);
      } finally {
        lastMainHash="";
        await refresh(true);
        if(btn.isConnected)btn.disabled=false;
      }
      break;
    }
    case "load-diff":
      if (activeMissionDetail?.mission) await loadMissionDiff(activeMissionDetail.mission.mission_id);
      break;
    case "quick-diff":
      if (activeMissionDetail?.mission) await loadMissionDiff(activeMissionDetail.mission.mission_id, val);
      break;
    case "open-new-mission":
      S.mode = "new_mission";
      S.settingsOpen = false;
      lastSidebarHash = "";
      lastHeaderHash = "";
      lastSubnavHash = "";
      lastMainHash = "";
      renderUI("top");
      break;
    case "open-agent-hub":
      S.mode = "agent_hub";
      S.settingsOpen = false;
      lastSidebarHash = "";
      lastHeaderHash = "";
      lastSubnavHash = "";
      lastMainHash = "";
      renderUI("top");
      break;
    case "toggle-undetected":
      S.showUndetectedAgents = !S.showUndetectedAgents;
      lastMainHash = "";
      renderUI(true);
      break;
    case "open-new-agent":
      S.mode = "new_agent";
      S.settingsOpen = false;
      lastMainHash = "";
      renderUI("top");
      break;
    case "cancel-form":
      S.mode = (overviewData.missions || []).length ? "mission" : "new_mission";
      if (S.mode === "mission" && !S.missionId && overviewData.missions[0]) {
        S.missionId = overviewData.missions[0].mission_id;
      }
      lastMainHash = "";
      await refresh("top");
      break;
    case "toggle-nm-part": {
      var idx = S.newMission.parts.indexOf(val);
      if(S.newMission.workflowMode==="single")S.newMission.parts=[val];
      else if (idx < 0) S.newMission.parts.push(val);
      else if (S.newMission.parts.length > 1) S.newMission.parts.splice(idx, 1);
      if (S.newMission.parts.indexOf(S.newMission.lead) < 0) S.newMission.lead = S.newMission.parts[0];
      lastMainHash = "";
      renderUI(true);
      break;
    }
    case "set-nm-lead":
      S.newMission.lead = val;
      lastMainHash = "";
      renderUI(true);
      break;
    case "toggle-nm-auto":
      S.newMission.manual = !S.newMission.manual;
      renderUI(true);
      break;
    case "set-nm-review":
      S.newMission.includeReview = val === "1";
      if (S.newMission.includeReview && ["single", "quick_review"].includes(S.newMission.workflowMode)) {
        S.newMission.workflowMode = "full_team";
      } else if (!S.newMission.includeReview && S.newMission.workflowMode === "full_team") {
        S.newMission.workflowMode = S.newMission.parts.length === 1 ? "single" : "quick_review";
      }
      lastMainHash = "";
      renderUI(true);
      break;
    case "set-nm-dispatch":
      S.newMission.dispatch = val;
      lastMainHash = "";
      renderUI(true);
      break;
    case "submit-new-mission": {
      if(S.submitting)break;
      if(addingFiles){toast(uiLabel("请等待附件读取完成"),true);break;}
      const nm=S.newMission;
      if(!nm.title.trim()||!nm.goal.trim()){toast(uiLabel("请填写任务标题与核心目标"),true);break;}
      if(!nm.parts.length || nm.parts.some(id=>!overviewData.agents.some(a=>a.agent_id===id))){
        toast(uiLabel("参与成员已变化，请核对后重新下发"),true);break;
      }
      S.submitting=true;
      btn.disabled=true;
      try{
        const wfMode = nm.workflowMode || (nm.includeReview ? "full_team" : "quick_review");
        const chosenLead = nm.parts.includes(nm.lead)?nm.lead:nm.parts[0];
        const md=await meshPost("/api/missions",{
          title:nm.title.trim(),participants:nm.parts,files:filePayload("new"),
          brief:{goal:nm.goal.trim(),scope:nm.scope.trim(),roles:suggestedRoles(nm),workdir:(nm.workdir||"").trim(),
                 stage_advice:stageAdvice(nm),mounts:draftMounts(),acceptance:nm.accept.trim(),max_reply_chars:nm.limit?Number(nm.limit):null,
                 candidate_write_paths:nm.paths.trim()},
          policy:{workflow_mode:wfMode,preset:nm.preset||"",auto_advance:!nm.manual,
                  include_review:!!nm.includeReview,anonymous_review:!!nm.anonymousReview,
                  preferred_lead:chosenLead,dispatch_mode:nm.dispatch||"interactive"}
        });
        forgetFiles("new");
        const mid=md.mission.mission_id;
        setMissionPref(mid, {
          auto:!nm.manual,includeReview:nm.includeReview,
          lead:chosenLead,
          dispatchMode:nm.dispatch||"interactive",
          candidatePaths:nm.paths.trim()?"pending":""
        });
        const defaultNextParts = wfMode === "single"
          ? [chosenLead]
          : (overviewData.agents||[]).map(a=>a.agent_id);
        S.newMission={
          title:"",goal:"",scope:"",accept:"",paths:"",workdir:"",
          parts:defaultNextParts,
          workflowMode:wfMode,preset:nm.preset||"",
          includeReview:nm.includeReview,anonymousReview:!!nm.anonymousReview,manual:nm.manual,
          lead:chosenLead,dispatch:"interactive"
        };
        if(S.mode==="new_mission"){
          S.mode="mission";
          S.missionId=mid;
          S.threadId=md.mission.thread_id;
          S.missionTab="dialogue";
          activeMissionDetail=null;
          lastMainHash="";
        }
        try{
          await meshPost("/api/missions/"+encodeURIComponent(mid)+"/propose",{dispatch_mode:nm.dispatch||"interactive"});
          toast(nm.manual?uiLabel("方案征集中，后续步骤请手动确认"):uiLabel("任务书已下发，正在征集方案"));
        }catch(err){
          setMissionPref(mid,{auto:false});
          try { await meshPost("/api/missions/"+encodeURIComponent(mid)+"/policy",{auto_advance:false}); } catch(_){}
          toast(uiLabel("任务已创建，征集未确认。请核对方案页后重试。")+uiNotice(err.message),true);
          if(S.missionId===mid)S.missionTab="proposals";
        }
        await refresh("top");
      }catch(err){toast(uiLabel("创建任务失败，重试前请核对任务列表。")+uiNotice(err.message),true);}
      finally{S.submitting=false;btn.disabled=false;renderUI(false);}
      break;
    }
    case "submit-new-agent": {
      var na = S.newAgent;
      if (!na.id.trim() || !na.name.trim()) { toast(uiLabel("请填写智能体 ID 与显示名称"), true); break; }
      var agr = await fetch("/api/agents", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          agent_id: na.id.trim(),
          display_name: na.name.trim(),
          color: na.color,
          transport: na.transport,
          default_role: (na.role ?? uiLabel("专项研发与交叉审查")).trim()
        })
      });
      var agd = await agr.json();
      if (!agr.ok) { toast(agd.error || uiLabel("注册智能体失败"), true); break; }
      S.createdAgentResult = agd;
      toast(uiLabel("节点 ") + agd.agent.display_name + uiLabel(" 已注册入网"));
      lastMainHash = "";
      await refresh(true);
      break;
    }
    case "agy-pin-favorite":
    case "agy-unpin-favorite": {
      if (!val) break;
      try {
        const body = act === "agy-pin-favorite" ? { pin_favorite: val } : { unpin_favorite: val };
        await meshPost("/api/agy-model", body);
        toast(act === "agy-pin-favorite" ? uiLabel("已收藏常用模型 ID") : uiLabel("已取消收藏模型 ID"));
        await refresh(true);
      } catch (e) { toast(uiNotice(e.message), true); }
      break;
    }
    case "agy-catalog":
    case "agy-follow": {
      const cur=overviewData.agy_model;
      try{
        if(act==="agy-follow"){
          if(!cur.cli_linked && !confirm(uiLabel("跟随反重力 CLI 的默认模型？之后在此选模型也会改写 CLI 的默认选择。桌面默认值保持不变。")))break;
          await meshPost("/api/agy-model",{previous:cur.model,linked:!!cur.cli_linked,follow_cli:!cur.cli_linked,catalog_revision:cur.catalog_revision});
        }else{
          const result=await meshPost("/api/agy-catalog",{});
          toast(result.catalog_status==="not_installed"?uiLabel("未找到独立的反重力 CLI"):result.catalog_status==="ok"?uiLabel("已刷新 CLI 目录"):uiLabel("CLI 目录不可用，请查看高级设置"));
        }
        await refresh(true);
      }catch(e){toast(e.message,true);await refresh(true);}
      break;
    }
    case "agy-dispatch": {
      const enable=!overviewData.agy_model.dispatch;
      if(enable && !confirm(uiLabel("允许反重力接收待处理任务并在原生客户端运行？可能产生模型费用，执行权限由宿主控制。")))break;
      try{await meshPost("/api/agy-dispatch",{enabled:enable});await refresh(true);}
      catch(e){toast(e.message,true);}
      break;
    }
    case "toggle-agent-auto-sync": {
      var syncState = overviewData.agent_auto_sync?.[val];
      if (!syncState || S.connectingTarget) break;
      var enableSync = !syncState.enabled;
      S.connectingTarget = val;
      renderUI(false);
      try {
        var syncResp = await fetch("/api/agents/auto-sync", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ agent_id: val, enabled: enableSync })
        });
        var syncData = await syncResp.json();
        if (!syncResp.ok) toast(syncData.error || uiLabel("切换自动同步失败"), true);
        else {
          overviewData.agent_auto_sync = syncData.agent_auto_sync;
          toast(actorOf(val).name + (enableSync ? uiLabel(" 已开启自动同步") : uiLabel(" 已暂停自动同步")));
        }
      } catch (err) {
        toast(uiLabel("切换自动同步失败：") + err, true);
      } finally {
        S.connectingTarget = null;
        renderUI(false);
        await refresh(false);
      }
      break;
    }
    case "open-codex-thread": {
      toast(uiLabel("正在打开 Codex 桌面端…"));
      var sr = await fetch("/api/codex/open-desktop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({thread_id: S.threadId || ""})
      });
      if (!sr.ok) toast((await sr.json()).error || uiLabel("打开桌面会话失败"), true);
      else toast(uiLabel("已发送打开 Codex 的请求"));
      break;
    }
    case "open-tui": {
      var agId = btn.dataset.ag || "codex";
      var tr = await fetch("/api/cli/open-tui", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ agent_id: agId, thread_id: S.threadId || "" })
      });
      if (!tr.ok) toast((await tr.json()).error || uiLabel("启动接管终端失败"), true);
      else toast(uiLabel("已弹出 ") + actorOf(agId).name + uiLabel(" 原生交互终端接管窗口"));
      break;
    }
    case "remove-agent": {
      var rar = await fetch("/api/agents/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ agent_id: val })
      });
      var rad = await rar.json();
      if (!rar.ok) toast(rad.error || uiLabel("移除节点失败"), true);
      else {
        S.newMission.parts = S.newMission.parts.filter(function(id) { return id !== val; });
        toast(uiLabel("测试/自定义节点 ") + val + uiLabel(" 已移除"));
        lastDrawerHash = "";
        lastMainHash = "";
        await refresh(true);
      }
      break;
    }
    case "toggle-env-form": {
      S.showEnvForm = !S.showEnvForm;
      if (S.showEnvForm) S.envDraft = null;
      lastDrawerHash = "";
      renderUI(true);
      break;
    }
    case "toggle-integration": {
      if (S.connectingTarget) break;
      var tgt = btn.dataset.target || "all";
      var conn = btn.dataset.connect === "1";
      S.connectingTarget = tgt;
      lastDrawerHash = "";
      renderUI(true);
      try {
        var ir = await fetch("/api/integrations/toggle", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target: tgt, connect: conn })
        });
        var idata = await ir.json();
        const preserved = Object.entries(idata.result || {}).filter(([,v])=>v?.skill_warning)
          .map(([id,v])=>id+" · "+uiNotice(v.skill_warning));
        if (preserved.length) {
          const summary = ir.ok ? idata.message : (idata.error || uiLabel("环境挂载操作失败"));
          toast([uiNotice(summary), ...preserved].join(" · "), !ir.ok, 7500);
        }
        else if (!ir.ok) toast(idata.error || uiLabel("环境挂载操作失败"), true);
        else if (idata.message) toast(idata.message);
        else toast((tgt === "all" ? uiLabel("全部已探测智能体") : tgt) + (conn ? uiLabel(" 已成功一键挂载") : uiLabel(" 已安全解除挂载")));
      } catch (err) {
        toast(uiLabel("挂载请求异常: ") + err, true);
      } finally {
        S.connectingTarget = null;
        lastDrawerHash = "";
        await refresh(true);
      }
      break;
    }
    case "save-config": {
      var payloadCfg = ensureEnvDraft();
      var cr = await fetch("/api/config/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payloadCfg)
      });
      var cdata = await cr.json();
      if (!cr.ok) toast(cdata.error || uiLabel("保存路径配置失败"), true);
      else {
        S.envDraft = null;
        toast(uiLabel("运行环境路径已保存并重新探测"));
        lastDrawerHash = "";
        await refresh(true);
      }
      break;
    }
    case "reset-config": {
      var rr = await fetch("/api/config/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ python_exe: "", node_exe: "", codex_exe: "", dsh_entry: "", dsh_home: "", codex_home: "", agy_config_dir: "" })
      });
      if (!rr.ok) toast(uiLabel("重置失败"), true);
      else {
        S.envDraft = null;
        toast(uiLabel("已恢复全自动环境探测"));
        lastDrawerHash = "";
        await refresh(true);
      }
      break;
    }
  }
});

async function scheduleNextRefresh() {
  var hasLive = (overviewData.live_stream_count || 0) > 0 ||
    ((activeMissionDetail?.live_streams || []).length > 0) ||
    ((activeThreadDetail?.live_streams || []).length > 0);
  setTimeout(async function() {
    await refresh(false);
    scheduleNextRefresh();
  }, hasLive ? 600 : 1500);
}
refresh("top").then(function() {
  scheduleNextRefresh();
  if (!updateAutoCheckFired && overviewData.update_status?.should_auto_check) {
    updateAutoCheckFired = true;
    setTimeout(function() {
      if (overviewData.update_status?.should_auto_check) triggerUpdateCheck(false);
    }, 2000);
  }
});
</script>
</body>
</html>
"""


HTML_PAGE = HTML_PAGE.replace("__MESH_UI_STYLES__", UI_STYLES, 1).replace(
    "<script>", "<script>" + UI_SCRIPT + WORKSPACE_UI + CONTROLS + COLLAB_UI + WORKTREE_UI, 1
)
