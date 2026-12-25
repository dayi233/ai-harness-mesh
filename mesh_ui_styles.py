"""CSS stylesheet extracted from bridge_gui.py for modular maintainability."""
from __future__ import annotations

UI_STYLES = r"""<style>
  :root,
  body[data-palette="deepseek"] {
    --frame-bg: #07090e;
    --sidebar-bg: #0a0d14;
    --canvas-bg: #0f121a;
    --canvas-glow: radial-gradient(920px 320px at 50% -110px, rgba(77, 107, 254, 0.13), rgba(14, 165, 233, 0.03) 48%, transparent 75%);
    --surface-1: #141824;
    --surface-2: #1a2030;
    --surface-3: #22293d;
    --surface-sunken: #0a0d14;
    --code-bg: #090c12;
    --header-glass: rgba(15, 18, 26, 0.82);
    --composer-glass: rgba(20, 24, 36, 0.92);
    --drawer-glass: rgba(14, 17, 26, 0.96);

    --border-subtle: rgba(255, 255, 255, 0.065);
    --border-default: rgba(255, 255, 255, 0.105);
    --border-strong: rgba(255, 255, 255, 0.18);
    --inner-hi: inset 0 1px 0 rgba(255, 255, 255, 0.05);

    --text-1: #f1f5f9;
    --text-2: #94a3b8;
    --text-3: #64748b;

    --accent: #4d6bfe;
    --accent-hover: #637dff;
    --accent-soft: rgba(77, 107, 254, 0.14);
    --accent-ring: rgba(77, 107, 254, 0.28);
    --on-accent: #ffffff;

    --ok: #10b981;
    --ok-soft: rgba(16, 185, 129, 0.13);
    --warn: #f59e0b;
    --warn-soft: rgba(245, 158, 11, 0.12);
    --danger: #ef4444;
    --danger-soft: rgba(239, 68, 68, 0.12);

    --shadow-canvas: 0 12px 40px rgba(0, 0, 0, 0.45);
    --shadow-card: 0 2px 8px rgba(0, 0, 0, 0.22);
    --shadow-float: 0 14px 44px rgba(0, 0, 0, 0.48), 0 2px 10px rgba(0, 0, 0, 0.28);
  }

  body[data-palette="obsidian"] {
    --frame-bg: #060608;
    --sidebar-bg: #09090b;
    --canvas-bg: #0e0e11;
    --canvas-glow: radial-gradient(860px 280px at 50% -110px, rgba(99, 102, 241, 0.10), transparent 72%);
    --surface-1: #141418;
    --surface-2: #1b1b21;
    --surface-3: #24242c;
    --surface-sunken: #09090b;
    --code-bg: #08080a;
    --header-glass: rgba(14, 14, 17, 0.84);
    --composer-glass: rgba(20, 20, 24, 0.94);
    --drawer-glass: rgba(13, 13, 16, 0.97);

    --border-subtle: rgba(255, 255, 255, 0.06);
    --border-default: rgba(255, 255, 255, 0.10);
    --border-strong: rgba(255, 255, 255, 0.17);
    --inner-hi: inset 0 1px 0 rgba(255, 255, 255, 0.045);

    --text-1: #f4f4f5;
    --text-2: #a1a1aa;
    --text-3: #71717a;

    --accent: #5e6ad2;
    --accent-hover: #707ce0;
    --accent-soft: rgba(94, 106, 210, 0.15);
    --accent-ring: rgba(94, 106, 210, 0.30);
    --on-accent: #ffffff;
  }

  body[data-palette="porcelain"] {
    --frame-bg: #eef0f4;
    --sidebar-bg: #f3f5f8;
    --canvas-bg: #ffffff;
    --canvas-glow: radial-gradient(900px 300px at 50% -120px, rgba(77, 107, 254, 0.065), transparent 72%);
    --surface-1: #ffffff;
    --surface-2: #f8fafc;
    --surface-3: #f1f5f9;
    --surface-sunken: #f1f4f9;
    --code-bg: #f6f8fb;
    --header-glass: rgba(255, 255, 255, 0.86);
    --composer-glass: rgba(255, 255, 255, 0.95);
    --drawer-glass: rgba(255, 255, 255, 0.97);

    --border-subtle: rgba(15, 23, 42, 0.065);
    --border-default: rgba(15, 23, 42, 0.105);
    --border-strong: rgba(15, 23, 42, 0.18);
    --inner-hi: inset 0 1px 0 rgba(255, 255, 255, 0.8);

    --text-1: #0f172a;
    --text-2: #475569;
    --text-3: #94a3b8;

    --accent: #4d6bfe;
    --accent-hover: #3b58eb;
    --accent-soft: rgba(77, 107, 254, 0.10);
    --accent-ring: rgba(77, 107, 254, 0.22);
    --on-accent: #ffffff;

    --ok: #059669;
    --ok-soft: rgba(5, 150, 105, 0.10);
    --warn: #d97706;
    --warn-soft: rgba(217, 119, 6, 0.10);
    --danger: #dc2626;
    --danger-soft: rgba(220, 38, 38, 0.09);

    --shadow-canvas: 0 4px 24px rgba(15, 23, 42, 0.06);
    --shadow-card: 0 1px 3px rgba(15, 23, 42, 0.04), 0 1px 2px rgba(15, 23, 42, 0.02);
    --shadow-float: 0 12px 36px rgba(15, 23, 42, 0.10), 0 2px 8px rgba(15, 23, 42, 0.05);
  }

  :root {
    --font-sans: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    --font-mono: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --radius-xs: 6px;
    --radius-sm: 8px;
    --radius-md: 12px;
    --radius-lg: 16px;
  }

  *, *::before, *::after { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; padding: 0; overflow: hidden; }
  body {
    font-family: var(--font-sans);
    font-size: 13.5px;
    line-height: 1.55;
    background: var(--frame-bg);
    color: var(--text-1);
    -webkit-font-smoothing: antialiased;
    text-rendering: optimizeLegibility;
    transition: background 0.2s ease, color 0.2s ease;
  }

  ::-webkit-scrollbar { width: 6px; height: 6px; }
  ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-thumb { background: var(--border-default); border-radius: 999px; }
  ::-webkit-scrollbar-thumb:hover { background: var(--border-strong); }

  button, input, select, textarea { font: inherit; color: inherit; }
  button { cursor: pointer; background: none; border: none; padding: 0; }
  button:disabled { opacity: 0.45; cursor: not-allowed; }
  :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .mono { font-family: var(--font-mono); }

  /* App Shell */
  .app-shell {
    display: grid;
    grid-template-columns: 268px minmax(0, 1fr);
    height: 100vh;
    width: 100vw;
    transition: grid-template-columns 0.22s cubic-bezier(0.16, 1, 0.3, 1);
  }
  .app-shell.sidebar-collapsed { grid-template-columns: 0px minmax(0, 1fr); }

  /* Sidebar */
  .sidebar {
    background: var(--sidebar-bg);
    display: flex;
    flex-direction: column;
    min-width: 0;
    overflow: hidden;
    padding: 14px 12px 12px;
    user-select: none;
  }
  .app-shell.sidebar-collapsed .sidebar { padding-left: 0; padding-right: 0; opacity: 0; pointer-events: none; }

  .brand-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 2px 6px 12px;
    gap: 8px;
  }
  .brand-id { display: flex; align-items: center; gap: 9px; min-width: 0; }
  .brand-mark {
    width: 28px;
    height: 28px;
    border-radius: 8px;
    background: linear-gradient(135deg, var(--accent), #2dd4bf);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: #fff;
    box-shadow: 0 2px 10px var(--accent-ring), inset 0 1px 0 rgba(255,255,255,0.3);
    flex-shrink: 0;
  }
  .brand-text { display: flex; flex-direction: column; line-height: 1.15; }
  .brand-text strong { font-size: 14px; font-weight: 650; letter-spacing: -0.015em; }
  .brand-text span { font-size: 10.5px; color: var(--text-3); font-family: var(--font-mono); }

  .icon-btn {
    width: 28px;
    height: 28px;
    border-radius: var(--radius-sm);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: var(--text-2);
    transition: background 0.14s, color 0.14s;
    flex-shrink: 0;
  }
  .icon-btn:hover { background: var(--surface-2); color: var(--text-1); }

  .new-mission-cta {
    width: 100%;
    height: 36px;
    border-radius: 10px;
    background: var(--accent);
    color: var(--on-accent);
    font-size: 13px;
    font-weight: 550;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 7px;
    box-shadow: 0 2px 10px var(--accent-ring), inset 0 1px 0 rgba(255,255,255,0.22);
    transition: background 0.15s, transform 0.12s;
    margin-bottom: 14px;
    flex-shrink: 0;
  }
  .new-mission-cta:hover { background: var(--accent-hover); }
  .new-mission-cta:active { transform: translateY(1px); }

  .nav-scroll {
    flex: 1;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 16px;
    padding-right: 2px;
  }
  .nav-group { display: flex; flex-direction: column; gap: 3px; }
  .nav-group-hdr {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 8px 4px;
    font-size: 11px;
    font-weight: 600;
    color: var(--text-3);
    letter-spacing: 0.02em;
  }
  .nav-group-actions { display: flex; align-items: center; gap: 4px; }

  .mini-pill {
    font-size: 10.5px;
    padding: 2px 7px;
    border-radius: 999px;
    color: var(--text-3);
    border: 1px solid transparent;
    transition: all 0.14s;
  }
  .mini-pill:hover { color: var(--text-1); background: var(--surface-2); }
  .mini-pill.on {
    color: var(--accent);
    background: var(--accent-soft);
    border-color: var(--accent-ring);
    font-weight: 550;
  }

  .nav-item {
    display: flex;
    align-items: center;
    gap: 9px;
    width: 100%;
    padding: 8px 9px;
    border-radius: 9px;
    text-align: left;
    color: var(--text-2);
    border: 1px solid transparent;
    transition: background 0.13s, color 0.13s, border-color 0.13s;
    position: relative;
  }
  .nav-item:hover { background: var(--surface-1); color: var(--text-1); }
  .nav-item.active {
    background: var(--surface-2);
    color: var(--text-1);
    border-color: var(--border-subtle);
    box-shadow: var(--shadow-card), var(--inner-hi);
  }
  .nav-item.active::before {
    content: "";
    position: absolute;
    left: -1px;
    top: 8px;
    bottom: 8px;
    width: 3px;
    border-radius: 999px;
    background: var(--accent);
  }

  .status-dot { width: 7px; height: 7px; border-radius: 50%; flex-shrink: 0; }
  .status-dot.executing { background: var(--ok); box-shadow: 0 0 0 3px var(--ok-soft); }
  .status-dot.reviewing { background: var(--warn); box-shadow: 0 0 0 3px var(--warn-soft); }
  .status-dot.resolved { background: var(--text-3); opacity: 0.65; }

  .nav-item-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
  .nav-item-title { font-size: 12.8px; font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .nav-item.active .nav-item-title { font-weight: 600; }
  .nav-item-sub { font-size: 10.5px; color: var(--text-3); font-family: var(--font-mono); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .nav-count {
    font-family: var(--font-mono);
    font-size: 10.5px;
    color: var(--text-3);
    background: var(--surface-1);
    border: 1px solid var(--border-subtle);
    padding: 1px 6px;
    border-radius: 999px;
    flex-shrink: 0;
  }
  .nav-item .hover-act {
    opacity: 0;
    width: 22px;
    height: 22px;
    border-radius: 6px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: var(--text-3);
    transition: opacity 0.14s, background 0.14s, color 0.14s;
  }
  .nav-item:hover .hover-act { opacity: 1; }
  .nav-item .hover-act:hover { background: var(--surface-3); color: var(--text-1); }

  .sidebar-footer {
    margin-top: 10px;
    padding-top: 10px;
    border-top: 1px solid var(--border-subtle);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
  }
  .mesh-pill {
    flex: 1;
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 7px 10px;
    border-radius: 9px;
    background: var(--surface-1);
    border: 1px solid var(--border-subtle);
    font-size: 12px;
    color: var(--text-2);
    transition: border-color 0.15s, color 0.15s;
  }
  .mesh-pill:hover { border-color: var(--border-default); color: var(--text-1); }
  .avatar-stack { display: flex; align-items: center; }
  .avatar-stack i {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    border: 1.5px solid var(--surface-1);
    margin-left: -2px;
    display: inline-block;
  }
  .avatar-stack i:first-child { margin-left: 0; }

  /* Workspace Canvas */
  .workspace-wrap { padding: 8px 8px 8px 0; min-width: 0; height: 100vh; display: flex; }
  .app-shell.sidebar-collapsed .workspace-wrap { padding-left: 8px; }
  .workspace {
    flex: 1;
    background-color: var(--canvas-bg);
    background-image: var(--canvas-glow);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-lg);
    box-shadow: var(--shadow-canvas);
    display: flex;
    flex-direction: column;
    min-width: 0;
    overflow: hidden;
    position: relative;
  }

  .ws-header {
    height: 56px;
    padding: 0 20px;
    border-bottom: 1px solid var(--border-subtle);
    background: var(--header-glass);
    backdrop-filter: blur(16px);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    flex-shrink: 0;
    z-index: 5;
  }
  .ws-title-group { display: flex; align-items: center; gap: 10px; min-width: 0; }
  .ws-title { font-size: 14.5px; font-weight: 600; letter-spacing: -0.01em; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .ws-actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }

  .seg-ctrl {
    display: inline-flex;
    align-items: center;
    background: var(--surface-sunken);
    border: 1px solid var(--border-subtle);
    border-radius: 9px;
    padding: 2px;
    gap: 2px;
  }
  .seg-btn { padding: 4px 10px; border-radius: 7px; font-size: 11.5px; font-weight: 500; color: var(--text-2); transition: all 0.14s; white-space: nowrap; }
  .seg-btn:hover { color: var(--text-1); }
  .seg-btn.on { background: var(--surface-2); color: var(--text-1); box-shadow: var(--shadow-card), var(--inner-hi); }

  .btn {
    height: 32px;
    padding: 0 12px;
    border-radius: var(--radius-sm);
    font-size: 12.5px;
    font-weight: 500;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    background: var(--surface-1);
    border: 1px solid var(--border-default);
    color: var(--text-1);
    box-shadow: var(--inner-hi);
    transition: all 0.14s;
    white-space: nowrap;
  }
  .btn:hover:not(:disabled) { background: var(--surface-2); border-color: var(--border-strong); }
  .btn.sm { height: 27px; padding: 0 9px; font-size: 11.5px; border-radius: 7px; }
  .btn.primary {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--on-accent);
    box-shadow: 0 2px 8px var(--accent-ring), inset 0 1px 0 rgba(255,255,255,0.22);
  }
  .btn.primary:hover:not(:disabled) { background: var(--accent-hover); border-color: var(--accent-hover); }
  .btn.subtle { background: var(--accent-soft); border-color: var(--accent-ring); color: var(--accent); }
  .btn.subtle:hover:not(:disabled) { background: var(--accent-ring); }

  .pill-badge {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    font-size: 11px;
    font-weight: 550;
    padding: 2px 8px;
    border-radius: 999px;
    border: 1px solid var(--border-subtle);
    background: var(--surface-1);
    color: var(--text-2);
    white-space: nowrap;
  }
  .pill-badge.ok { color: var(--ok); background: var(--ok-soft); border-color: rgba(16,185,129,0.25); }
  .pill-badge.warn { color: var(--warn); background: var(--warn-soft); border-color: rgba(245,158,11,0.25); }
  .pill-badge.accent { color: var(--accent); background: var(--accent-soft); border-color: var(--accent-ring); }
  .pill-badge.err { color: var(--danger); background: var(--danger-soft); border-color: rgba(239,68,68,0.28); }

  /* Auto-Pipeline Stepper & Option Cards */
  @keyframes pulseGlow {
    0%, 100% { opacity: 1; transform: scale(1); }
    50% { opacity: 0.45; transform: scale(0.86); }
  }
  .pipeline-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 12px;
    padding: 11px 16px;
    background: var(--surface-1);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-md);
    box-shadow: var(--shadow-card), var(--inner-hi);
  }
  .pipe-steps { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
  .pipe-step {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 11.8px;
    font-weight: 500;
    color: var(--text-3);
    background: var(--surface-sunken);
    border: 1px solid var(--border-subtle);
    transition: all 0.2s ease;
  }
  .pipe-step.done { color: var(--ok); background: var(--ok-soft); border-color: rgba(16, 185, 129, 0.24); }
  .pipe-step.active {
    color: var(--accent);
    background: var(--accent-soft);
    border-color: var(--accent-ring);
    font-weight: 600;
    box-shadow: 0 0 0 3px rgba(77, 107, 254, 0.08);
  }
  .pipe-step.active .pulse-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--accent); animation: pulseGlow 1.2s infinite; }
  .pipe-step.skipped { opacity: 0.55; text-decoration: line-through; border-style: dashed; }
  .pipe-sep { color: var(--text-3); opacity: 0.45; display: inline-flex; align-items: center; }

  .opt-toggle-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
  .opt-card {
    text-align: left;
    padding: 12px 14px;
    border-radius: 11px;
    background: var(--surface-sunken);
    border: 1px solid var(--border-default);
    display: flex;
    align-items: flex-start;
    gap: 10px;
    transition: all 0.15s ease;
  }
  .opt-card:hover { border-color: var(--border-strong); background: var(--surface-2); }
  .opt-card.selected { background: var(--accent-soft); border-color: var(--accent); box-shadow: 0 0 0 2px rgba(77, 107, 254, 0.12); }
  .opt-radio {
    width: 16px;
    height: 16px;
    border-radius: 50%;
    border: 1.5px solid var(--text-3);
    margin-top: 2px;
    flex-shrink: 0;
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }
  .opt-card.selected .opt-radio { border-color: var(--accent); background: var(--accent); color: #fff; }

  .subnav-bar { border-bottom: 1px solid var(--border-subtle); padding: 0 24px; background: rgba(128, 128, 128, 0.015); flex-shrink: 0; }
  .subnav-inner { max-width: 1020px; margin: 0 auto; display: flex; align-items: center; gap: 4px; overflow-x: auto; }
  .subtab {
    padding: 11px 14px;
    font-size: 13px;
    font-weight: 500;
    color: var(--text-2);
    border-bottom: 2px solid transparent;
    display: inline-flex;
    align-items: center;
    gap: 7px;
    transition: color 0.14s, border-color 0.14s;
    white-space: nowrap;
  }
  .subtab:hover { color: var(--text-1); }
  .subtab.on { color: var(--text-1); font-weight: 600; border-bottom-color: var(--accent); }
  .subtab-cnt { font-family: var(--font-mono); font-size: 10.5px; padding: 1px 6px; border-radius: 999px; background: var(--surface-2); color: var(--text-2); }
  .subtab.on .subtab-cnt { background: var(--accent-soft); color: var(--accent); }

  .canvas-scroll { flex: 1; overflow-y: auto; padding: 24px 28px 36px; }
  .canvas-scroll.chat-layout { padding-bottom: 14px; }
  .container { max-width: 1020px; margin: 0 auto; display: flex; flex-direction: column; gap: 18px; }

  .surface-card {
    background: var(--surface-1);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-md);
    padding: 18px 20px;
    box-shadow: var(--shadow-card), var(--inner-hi);
  }
  .brief-grid {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 14px;
    margin-top: 14px;
    padding-top: 14px;
    border-top: 1px solid var(--border-subtle);
  }
  .brief-col-lbl { font-size: 11px; font-weight: 600; color: var(--text-3); margin-bottom: 4px; text-transform: uppercase; letter-spacing: 0.04em; }
  .brief-col-val { font-size: 13px; color: var(--text-2); line-height: 1.55; white-space: pre-wrap; word-break: break-word; }

  .section-title-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 10px; }
  .section-title { font-size: 13px; font-weight: 600; color: var(--text-2); display: flex; align-items: center; gap: 7px; }
  .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 14px; }

  /* Agent Emblems & Dialogue Stream */
  .ag-emblem {
    width: 34px;
    height: 34px;
    border-radius: 10px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    position: relative;
    box-shadow: 0 2px 8px rgba(0,0,0,0.2), inset 0 1px 0 rgba(255,255,255,0.28);
    color: #ffffff;
  }
  .ag-emblem.sm { width: 24px; height: 24px; border-radius: 7px; }

  .chat-controls {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 10px;
    padding: 10px 12px;
    background: var(--surface-1);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-md);
    box-shadow: var(--shadow-card);
  }
  .filter-pills { display: flex; align-items: center; flex-wrap: wrap; gap: 5px; }
  .fpill {
    height: 28px;
    padding: 0 10px;
    border-radius: 8px;
    font-size: 12px;
    font-weight: 500;
    color: var(--text-2);
    display: inline-flex;
    align-items: center;
    gap: 6px;
    border: 1px solid transparent;
    transition: all 0.14s;
  }
  .fpill:hover { background: var(--surface-2); color: var(--text-1); }
  .fpill.on { background: var(--accent-soft); color: var(--accent); border-color: var(--accent-ring); font-weight: 600; }
  .fpill .cnt { font-family: var(--font-mono); font-size: 10.5px; opacity: 0.78; }

  .search-box {
    display: flex;
    align-items: center;
    gap: 6px;
    background: var(--surface-sunken);
    border: 1px solid var(--border-subtle);
    border-radius: 8px;
    padding: 0 9px;
    height: 28px;
    min-width: 185px;
    transition: border-color 0.14s;
  }
  .search-box:focus-within { border-color: var(--accent); }
  .search-box input { background: transparent; border: 0; outline: none; font-size: 12px; width: 100%; }

  .dialogue-stream { display: flex; flex-direction: column; gap: 16px; position: relative; }
  .turn-row { display: grid; grid-template-columns: 36px minmax(0, 1fr); gap: 13px; align-items: flex-start; position: relative; }
  .turn-row:not(:last-child)::after {
    content: "";
    position: absolute;
    left: 17px;
    top: 40px;
    bottom: -14px;
    width: 1px;
    background: var(--border-subtle);
  }

  .turn-card {
    background: var(--surface-1);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-md);
    padding: 14px 18px;
    box-shadow: var(--shadow-card), var(--inner-hi);
    transition: border-color 0.18s, box-shadow 0.18s;
    position: relative;
    overflow: hidden;
  }
  .turn-card::before {
    content: "";
    position: absolute;
    left: 0;
    top: 0;
    bottom: 0;
    width: 3px;
    background: var(--turn-color, var(--accent));
    opacity: 0.88;
  }
  .turn-card.is-user {
    background: linear-gradient(135deg, rgba(245, 158, 11, 0.08), var(--surface-1) 55%);
    border-color: rgba(245, 158, 11, 0.25);
  }
  .turn-card.is-guidance {
    background: linear-gradient(135deg, rgba(77, 107, 254, 0.09), var(--surface-1) 58%);
    border-color: rgba(77, 107, 254, 0.28);
  }
  .turn-card.is-highlighted { border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-ring), var(--shadow-card); }
  .turn-card.is-streaming {
    border-color: var(--accent-ring);
    background: linear-gradient(135deg, rgba(77, 107, 254, 0.08), var(--surface-1) 60%);
    box-shadow: 0 0 0 1px var(--accent-soft), var(--shadow-card);
  }
  @keyframes streamBlink { 0%, 48% { opacity: 1; } 52%, 100% { opacity: 0.18; } }
  .stream-cursor {
    display: inline-block;
    width: 7px;
    height: 14px;
    margin-left: 3px;
    vertical-align: text-bottom;
    border-radius: 2px;
    background: var(--accent);
    animation: streamBlink 0.9s infinite;
  }

  .turn-hdr { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; margin-bottom: 8px; }
  .turn-who { display: flex; align-items: center; flex-wrap: wrap; gap: 7px; }
  .sender-name { font-weight: 650; font-size: 13.5px; letter-spacing: -0.01em; }
  .role-chip { font-size: 10.5px; padding: 1px 6px; border-radius: 5px; background: var(--surface-2); color: var(--text-2); border: 1px solid var(--border-subtle); }
  .route-arrow { color: var(--text-3); display: inline-flex; align-items: center; }
  .rcpt-pill { font-size: 11px; font-weight: 550; padding: 1px 8px; border-radius: 999px; border: 1px solid var(--border-default); background: var(--surface-2); }
  .reply-jump { font-size: 11px; font-family: var(--font-mono); color: var(--accent); background: var(--accent-soft); padding: 1px 7px; border-radius: 6px; display: inline-flex; align-items: center; gap: 4px; transition: background 0.14s; }
  .reply-jump:hover { background: var(--accent-ring); }

  .turn-meta-right { display: flex; align-items: center; flex-wrap: wrap; gap: 7px; font-size: 11px; color: var(--text-3); font-family: var(--font-mono); }
  .micro-act {
    font-family: var(--font-sans);
    font-size: 11px;
    padding: 2px 7px;
    border-radius: 6px;
    color: var(--text-2);
    border: 1px solid var(--border-subtle);
    background: var(--surface-2);
    display: inline-flex;
    align-items: center;
    gap: 4px;
    transition: all 0.13s;
  }
  .micro-act:hover { color: var(--text-1); border-color: var(--border-strong); }
  .micro-act.verified { color: var(--ok); background: var(--ok-soft); border-color: rgba(16, 185, 129, 0.25); cursor: default; }

  .turn-subject { font-size: 13.5px; font-weight: 600; color: var(--text-1); margin-bottom: 7px; }
  .turn-foot-hash { margin-top: 9px; padding-top: 7px; border-top: 1px dashed var(--border-subtle); font-family: var(--font-mono); font-size: 10.5px; color: var(--text-3); display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px; }

  .md-body { font-size: 13.2px; line-height: 1.68; color: var(--text-2); overflow-wrap: anywhere; }
  .md-body p { margin: 0 0 9px; }
  .md-body p:last-child { margin-bottom: 0; }
  .md-body h4 { margin: 12px 0 6px; font-size: 13px; font-weight: 650; color: var(--text-1); }
  .md-body ul { margin: 4px 0 10px; padding-left: 18px; }
  .md-body li { margin: 3px 0; }
  .md-body strong { color: var(--text-1); font-weight: 600; }
  .md-body code.ic { font-family: var(--font-mono); font-size: 11.8px; padding: 1.5px 5.5px; border-radius: 5px; background: var(--surface-2); border: 1px solid var(--border-subtle); color: var(--text-1); }

  .code-block { margin: 10px 0; border-radius: 10px; border: 1px solid var(--border-default); background: var(--code-bg); overflow: hidden; }
  .code-hdr { display: flex; align-items: center; justify-content: space-between; padding: 6px 12px; background: var(--surface-2); border-bottom: 1px solid var(--border-subtle); font-family: var(--font-mono); font-size: 10.5px; color: var(--text-3); }
  .code-block pre { margin: 0; padding: 12px 14px; overflow-x: auto; font-family: var(--font-mono); font-size: 11.8px; line-height: 1.58; color: var(--text-1); white-space: pre-wrap; word-break: break-word; }

  .fold-wrap { position: relative; }
  .fold-wrap.collapsed { max-height: 210px; overflow: hidden; }
  .fold-wrap.collapsed::after {
    content: "";
    position: absolute;
    left: 0;
    right: 0;
    bottom: 0;
    height: 70px;
    background: linear-gradient(180deg, transparent, var(--surface-1) 90%);
    pointer-events: none;
  }
  .fold-btn-bar { margin-top: 8px; display: flex; align-items: center; }
  .fold-toggle {
    font-size: 11.8px;
    font-weight: 550;
    color: var(--accent);
    background: var(--accent-soft);
    border: 1px solid var(--accent-ring);
    padding: 4px 11px;
    border-radius: 999px;
    display: inline-flex;
    align-items: center;
    gap: 5px;
    transition: background 0.14s;
  }
  .fold-toggle:hover { background: var(--accent-ring); }

  /* Persistent Floating Composer Dock (Immune to Polling Re-Renders) */
  .composer-dock { padding: 8px 28px 16px; flex-shrink: 0; z-index: 6; }
  .composer-dock.hidden { display: none; }
  .composer-capsule {
    max-width: 1020px;
    margin: 0 auto;
    background: var(--composer-glass);
    backdrop-filter: blur(20px);
    border: 1px solid var(--border-default);
    border-radius: 16px;
    padding: 11px 13px 9px 15px;
    box-shadow: var(--shadow-float), var(--inner-hi);
    transition: border-color 0.16s, box-shadow 0.16s;
  }
  .composer-capsule:focus-within { border-color: var(--accent); box-shadow: var(--shadow-float), 0 0 0 3px var(--accent-soft); }
  .composer-textarea { width: 100%; border: 0; outline: none; background: transparent; resize: none; min-height: 40px; max-height: 140px; font-size: 13.5px; line-height: 1.5; color: var(--text-1); }
  .composer-textarea::placeholder { color: var(--text-3); }
  .composer-footer { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-top: 6px; padding-top: 6px; border-top: 1px solid var(--border-subtle); }
  .target-select-wrap { display: inline-flex; align-items: center; gap: 6px; background: var(--surface-2); border: 1px solid var(--border-subtle); border-radius: 999px; padding: 3px 10px; font-size: 12px; color: var(--text-2); }
  .target-select-wrap select { background: transparent; border: 0; outline: none; font-weight: 550; color: var(--text-1); cursor: pointer; }
  .target-select-wrap select option { background: var(--surface-1); color: var(--text-1); }
  .send-pill-btn { height: 32px; padding: 0 14px; border-radius: 999px; background: var(--accent); color: var(--on-accent); font-size: 12.5px; font-weight: 600; display: inline-flex; align-items: center; gap: 6px; box-shadow: 0 2px 10px var(--accent-ring); transition: background 0.14s; }
  .send-pill-btn:hover { background: var(--accent-hover); }

  /* Forms & Diff */
  .form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
  .field-box { display: flex; flex-direction: column; gap: 6px; }
  .field-box.full { grid-column: 1 / -1; }
  .field-lbl { font-size: 12px; font-weight: 550; color: var(--text-2); }
  .modern-input { background: var(--surface-sunken); border: 1px solid var(--border-default); border-radius: 9px; padding: 8px 11px; font-size: 13px; color: var(--text-1); width: 100%; transition: border-color 0.15s, box-shadow 0.15s; }
  .modern-input:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft); }
  textarea.modern-input { min-height: 74px; resize: vertical; line-height: 1.55; }

  .member-card { background: var(--surface-1); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: 15px 18px; display: flex; flex-direction: column; gap: 12px; transition: border-color 0.15s; }
  .member-card.is-lead { border-color: var(--accent-ring); box-shadow: 0 0 0 1px var(--accent-soft); }

  .diff-viewer { border-radius: var(--radius-md); border: 1px solid var(--border-default); background: var(--code-bg); overflow: hidden; font-family: var(--font-mono); font-size: 12px; max-height: 540px; display: flex; flex-direction: column; }
  .diff-scroll { overflow: auto; flex: 1; }
  .diff-line { padding: 2px 14px; white-space: pre; line-height: 1.58; color: var(--text-2); }
  .diff-line.add { background: var(--ok-soft); color: var(--ok); }
  .diff-line.del { background: var(--danger-soft); color: var(--danger); }
  .diff-line.hunk { color: var(--accent); background: var(--accent-soft); font-weight: 600; }

  .alert-banner { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 12px 16px; border-radius: var(--radius-md); background: var(--danger-soft); border: 1px solid rgba(239, 68, 68, 0.35); color: var(--danger); font-size: 13px; }

  /* Slide-Over Frosted Settings Drawer */
  .drawer-scrim { position: fixed; inset: 0; background: rgba(5, 7, 12, 0.52); backdrop-filter: blur(4px); opacity: 0; pointer-events: none; transition: opacity 0.2s ease; z-index: 40; }
  .drawer-scrim.open { opacity: 1; pointer-events: auto; }
  .settings-drawer {
    position: fixed;
    top: 10px;
    right: 10px;
    bottom: 10px;
    width: 440px;
    max-width: calc(100vw - 20px);
    background: var(--drawer-glass);
    backdrop-filter: blur(24px);
    border: 1px solid var(--border-default);
    border-radius: var(--radius-lg);
    box-shadow: var(--shadow-float);
    transform: translateX(calc(100% + 20px));
    transition: transform 0.24s cubic-bezier(0.16, 1, 0.3, 1);
    z-index: 41;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  .settings-drawer.open { transform: translateX(0); }
  .drawer-hdr { padding: 16px 20px 12px; border-bottom: 1px solid var(--border-subtle); display: flex; align-items: center; justify-content: space-between; }
  .drawer-tabs { display: flex; gap: 4px; padding: 10px 20px; border-bottom: 1px solid var(--border-subtle); background: rgba(128, 128, 128, 0.02); }
  .drawer-body { flex: 1; overflow-y: auto; padding: 18px 20px; display: flex; flex-direction: column; gap: 16px; }

  .setting-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 14px; border-radius: 11px; background: var(--surface-1); border: 1px solid var(--border-subtle); }
  .setting-info strong { display: block; font-size: 13px; font-weight: 600; }
  .setting-info span { font-size: 11.5px; color: var(--text-3); }

  .ios-switch { width: 38px; height: 21px; border-radius: 999px; background: var(--surface-3); border: 1px solid var(--border-default); position: relative; transition: background 0.18s, border-color 0.18s; flex-shrink: 0; }
  .ios-switch::after { content: ""; position: absolute; top: 2px; left: 2px; width: 15px; height: 15px; border-radius: 50%; background: #fff; box-shadow: 0 1px 3px rgba(0,0,0,0.3); transition: transform 0.18s cubic-bezier(0.16, 1, 0.3, 1); }
  .ios-switch.on { background: var(--accent); border-color: var(--accent); }
  .ios-switch.on::after { transform: translateX(17px); }
  .ios-switch.partial { background: var(--warn); border-color: var(--warn); }
  .ios-switch.partial::after { transform: translateX(8px); }
  .adapter-note {display:flex;gap:4px 10px;flex-wrap:wrap;align-items:center;font-size:11.5px;line-height:1.5;color:var(--text-2);overflow-wrap:anywhere}
  .settings-drawer .adapter-note {padding:4px 12px 8px}
  .runtime-row {display:flex;align-items:center;flex-wrap:wrap;gap:8px;min-width:0;font-size:12px;color:var(--text-2)}
  .runtime-row label {display:flex;align-items:center;gap:6px;flex:1 1 146px;white-space:nowrap}
  .runtime-row select {font:inherit;color:var(--text-1);background:var(--surface-sunken);border:1px solid var(--border-default);border-radius:8px;min-width:0;width:100%;padding:6px;cursor:pointer}
  .runtime-row select:focus {outline:1px solid var(--accent)}
  .runtime-row small {color:var(--text-3)}
  .settings-drawer .runtime-row {padding:8px 12px;gap:10px}
  .settings-drawer .runtime-row label {flex:1 1 120px;display:grid;grid-template-columns:minmax(0,1fr);gap:4px;font-weight:500;font-size:11.5px;color:var(--text-2)}
  .settings-drawer .runtime-row select {font-size:12px;padding:7px 8px;font-weight:500;background:var(--surface-1);border-color:var(--border-default)}
  .settings-drawer .runtime-row button {align-self:flex-end;height:32px}
  .settings-drawer .runtime-row + .sync-row {padding:9px 12px 10px}
  #runtimeComposer {padding-top:6px;max-width:560px}
  .sync-row { display:flex; align-items:center; justify-content:space-between; gap:12px; padding:9px 12px; border-top:1px solid var(--border-subtle); }
  .adv-fold { border-top:1px solid var(--border-subtle); padding:6px 12px 8px; font-size:11.5px; color:var(--text-3); }
  .adv-fold summary { cursor:pointer; user-select:none; color:var(--text-2); font-weight:500; }
  .adv-fold-body { margin-top:6px; display:flex; flex-direction:column; gap:5px; overflow-wrap:anywhere; }

  .kv-list { display: flex; flex-direction: column; border-radius: 11px; border: 1px solid var(--border-subtle); background: var(--surface-1); overflow: hidden; }
  .kv-item { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 14px; border-bottom: 1px solid var(--border-subtle); font-size: 12.5px; }
  .kv-item:last-child { border-bottom: 0; }

  .toast-pill {
    position: fixed;
    bottom: 24px;
    left: 50%;
    transform: translateX(-50%) translateY(14px);
    background: var(--surface-2);
    color: var(--text-1);
    border: 1px solid var(--border-strong);
    border-radius: 999px;
    padding: 8px 16px;
    font-size: 12.5px;
    font-weight: 500;
    box-shadow: var(--shadow-float);
    display: flex;
    align-items: center;
    gap: 8px;
    opacity: 0;
    pointer-events: none;
    transition: opacity 0.18s, transform 0.18s;
    z-index: 60;
  }
  .toast-pill.show { opacity: 1; transform: translateX(-50%) translateY(0); }
  .empty-box { padding: 36px 20px; text-align: center; border-radius: var(--radius-md); border: 1px dashed var(--border-default); color: var(--text-3); font-size: 13px; }

  @media (max-width: 960px) {
    .app-shell { grid-template-columns: 0px minmax(0, 1fr); }
    .app-shell .sidebar { padding: 0; opacity: 0; pointer-events: none; }
    .workspace-wrap { padding: 6px; }
    .brief-grid, .form-grid, .opt-toggle-grid { grid-template-columns: 1fr; }
    .seg-ctrl.palette-seg { display: none; }
  }

  .language-picker { flex: 0 0 auto; }
  .language-picker .seg-btn { min-width: 38px; line-height: 18px; padding-inline: 8px; }
  .language-picker .seg-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .language-picker .seg-btn.on { color: var(--accent); }
  .drawer-hdr { gap: 10px; }
  .drawer-hdr .icon-btn { flex-shrink: 0; }
  .drawer-body > .setting-row { flex-wrap: wrap; }
  .drawer-body > .setting-row > .setting-info { flex: 1 1 120px; min-width: 0; }
  .drawer-body > .setting-row > .seg-ctrl { flex-shrink: 0; }
  .ws-title-group .pill-badge { max-width: 20vw; overflow: hidden; text-overflow: ellipsis; }
  html[lang="en"] .nav-group-hdr { letter-spacing: 0; }
  html[lang="en"] .drawer-hdr .micro-act { white-space: normal; line-height: 1.3; max-width: 142px; }
  html[lang="en"] .setting-info, html[lang="en"] .kv-item { overflow-wrap: anywhere; }
  html[lang="en"] .setting-info { min-width: 0; }
  html[lang="en"] .pipeline-bar, .composer-footer { flex-wrap: wrap; }
  html[lang="en"] .composer-footer { row-gap: 6px; }
  @media (max-width: 1190px) {
    .seg-ctrl.palette-seg { display:none; }
  }
  @media (max-width: 740px) {
    .ws-header { padding-inline: 10px; gap: 6px; }
    .ws-header .ws-title-group .pill-badge, .ws-header [data-act="open-settings"] span { display:none; }
    .ws-header [data-act="open-settings"] { padding-inline: 8px; }
    .drawer-body { padding: 12px; }
  }

  /* 1.7.0 Collaboration Depth, Evidence & Claims, Metrics */
  .preset-row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
  .disclosure-box { margin-top: 10px; padding: 10px 13px; border-radius: 10px; background: var(--surface-sunken); border: 1px solid var(--border-default); font-size: 11.8px; color: var(--text-2); line-height: 1.55; }
  .metrics-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(132px, 1fr)); gap: 10px; margin-top: 10px; }
  .metric-tile { background: var(--surface-sunken); border: 1px solid var(--border-subtle); border-radius: 10px; padding: 10px 12px; }
  .metric-lbl { font-size: 11px; color: var(--text-3); }
  .comparison-pickers { display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,230px),1fr));gap:12px; }
  .comparison-pickers label { display:grid;gap:6px;min-width:0;font-size:12px;color:var(--text-2); }
  .comparison-pickers select { width:100%;min-width:0; }
  .comparison-table { width:100%;border-collapse:separate;border-spacing:0;font-size:12px;line-height:1.4; }
  .comparison-table th, .comparison-table td { padding:8px 10px;border-bottom:1px solid var(--border-subtle);text-align:left; }
  .comparison-table th { font-weight:550;overflow-wrap:anywhere; }
  .comparison-table th:first-child { position:sticky;left:0;background:var(--surface-sunken);min-width:8em;max-width:15em;color:var(--text-2); }
  .comparison-table th[scope="col"] { min-width:9em;max-width:14em;vertical-align:bottom; }
  .comparison-table td { font-variant-numeric:tabular-nums; }
  .comparison-table tr > :nth-child(2) { background:var(--accent-soft); }
  .comparison-table small { display:block;color:var(--text-3);font-size:11px;font-weight:400; }
  .metric-val { font-size: 16px; font-weight: 650; color: var(--text-1); margin-top: 3px; font-family: var(--font-mono); }
  .claim-item, .ledger-item { padding: 11px 13px; border-radius: 10px; background: var(--surface-sunken); border: 1px solid var(--border-subtle); display: flex; flex-direction: column; gap: 6px; }
  .claim-actions { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 2px; }
  .stage-pill { font-size: 10.5px; padding: 1px 7px; border-radius: 999px; background: var(--accent-soft); color: var(--accent); border: 1px solid var(--accent-ring); }
  .btn.danger { color: var(--danger); border-color: rgba(239, 68, 68, 0.35); background: rgba(239, 68, 68, 0.1); }
  .btn.danger:hover { border-color: var(--danger); background: rgba(239, 68, 68, 0.18); }
  .muted { color: var(--text-3); font-size: 11.5px; }

  /* Version Update Quick Button & Dismissible Banner */
  a.btn { text-decoration: none; }
  .update-quick-btn {
    background: var(--ok-soft);
    border-color: rgba(16, 185, 129, 0.38);
    color: var(--ok);
    font-weight: 600;
  }
  .update-quick-btn:hover {
    background: rgba(16, 185, 129, 0.2);
    border-color: var(--ok);
  }
  .update-quick-btn.is-ready {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--on-accent);
    box-shadow: 0 2px 10px var(--accent-ring);
  }
  .update-quick-btn.is-ready:hover {
    background: var(--accent-hover);
    border-color: var(--accent-hover);
  }
  .update-progress-track {
    width: 100%;
    height: 6px;
    border-radius: 999px;
    background: var(--surface-3);
    overflow: hidden;
  }
  .update-progress-fill {
    height: 100%;
    background: linear-gradient(90deg, var(--accent), var(--ok));
    transition: width 0.25s ease;
  }
  .update-banner {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 10px;
    padding: 8px 20px;
    background: linear-gradient(90deg, var(--accent-soft), var(--ok-soft));
    border-bottom: 1px solid var(--border-default);
    font-size: 12.5px;
  }
  .update-banner-left {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px;
    min-width: 0;
  }
  .update-banner-actions {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 6px;
  }
  .update-notes-box {
    max-height: 220px;
    overflow: auto;
    padding: 10px 12px;
    border-radius: 9px;
    background: var(--code-bg);
    border: 1px solid var(--border-subtle);
    font-size: 12px;
    line-height: 1.55;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    color: var(--text-2);
  }
</style>"""
