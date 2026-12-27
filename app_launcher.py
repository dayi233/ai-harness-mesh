"""Standalone Desktop App Launcher & Unified Binary Entrypoint for AI Harness Mesh.

Behaves like a native desktop utility (similar to Magpie):
- Zero black console window when launched via `AI-Harness-Mesh.pyw` or compiled `AI-Harness-Mesh.exe`.
- Single-instance aware: reuses an already-running local Mesh daemon if active on the port, or
  starts an embedded `ThreadingHTTPServer` + `CodexAppServerBridge` automatically.
- Opens a native frameless/chromeless Desktop App window (`pywebview` if installed, otherwise
  Edge / Chrome `--app` mode with dedicated window profile, falling back to default browser).
- Unified sub-mode dispatch (`--mcp`, `--cli`, `--agy-sidebar`, `--setup`) so a compiled single-file
  executable works without requiring an external Python installation.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import http.client
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit
import webbrowser
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import List, Optional

ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True


def _ensure_safe_std_streams() -> None:
    """Under `pythonw.exe` or PyInstaller `--noconsole`, stdout/stderr are None; redirect safely."""
    if sys.stdout is not None and sys.stderr is not None:
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        return
    from bridge_config import STATE_DIR

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    log_path = STATE_DIR / "desktop_app.log"
    try:
        if log_path.is_file() and log_path.stat().st_size > 2 * 1024 * 1024:
            rotated = STATE_DIR / "desktop_app.log.1"
            os.replace(log_path, rotated)
    except OSError:
        pass
    log_file = open(log_path, "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = log_file
    if sys.stderr is None:
        sys.stderr = log_file


def _set_windows_app_id() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AIHarnessMesh.CommandCenter.1")
    except Exception:
        pass


def _read_server_identity(url: str, timeout: float = 1.5) -> Optional[dict]:
    """Probe only the local listener. Never use system proxies or follow redirects."""
    try:
        target = urlsplit(url)
        if target.scheme != "http" or target.hostname not in ("127.0.0.1", "localhost"):
            return None
        connection = http.client.HTTPConnection("127.0.0.1", target.port, timeout=timeout)
        try:
            connection.request("GET", "/api/health", headers={"Accept": "application/json", "Connection": "close"})
            with connection.getresponse() as resp:
                if resp.status != 200:
                    return None
                body = resp.read(16385)
                if len(body) > 16384:
                    return None
                data = json.loads(body.decode("utf-8"))
                if (isinstance(data, dict) and data.get("service") == "ai-harness-mesh"
                        and (isinstance(data.get("install_root_sha256"), str)
                             or isinstance(data.get("install_root"), str))):
                    return data
        finally:
            connection.close()
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        pass
    return None


def _find_chromium_app_browser() -> Optional[str]:
    if os.name == "nt":
        pf = os.environ.get("ProgramFiles", "C:/Program Files")
        pfx86 = os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")
        local_app = os.environ.get("LOCALAPPDATA", "")
        candidates = [
            Path(pfx86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(local_app) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(pfx86) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ]
        for c in candidates:
            if c.is_file():
                return str(c)
        from bridge_config import safe_which
        for name in ("msedge", "chrome", "brave"):
            w = safe_which(name)
            if w:
                return w
    elif sys.platform == "darwin":
        mac_apps = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
        for app in mac_apps:
            if Path(app).is_file():
                return app
    else:
        from bridge_config import safe_which
        for name in ("google-chrome", "microsoft-edge", "chromium", "chromium-browser", "brave-browser"):
            w = safe_which(name)
            if w:
                return w
    return None


def _has_inflight_work(bus) -> bool:
    """Do not keep a server alive for stale mission rows or manual MCP inboxes."""
    now = time.time()
    with bus._connect() as conn:
        return bool(conn.execute("""
            SELECT EXISTS (
                SELECT 1 FROM delivery_claims c JOIN messages m ON c.message_id=m.message_id
                WHERE c.expires_at>? AND m.delivery_status IN ('read','unread')
            ) OR EXISTS (
                SELECT 1 FROM mission_jobs j JOIN job_dispatch d ON d.job_id=j.job_id
                WHERE d.mode='headless' AND j.status IN ('queued','running')
            ) OR EXISTS (
                SELECT 1 FROM live_streams s LEFT JOIN messages m ON s.in_reply_to=m.message_id
                WHERE s.phase IN ('thinking','streaming') AND s.updated_at>?
                  AND (s.in_reply_to IS NULL OR m.delivery_status IN ('read','unread'))
            ) OR EXISTS (
                SELECT 1 FROM missions m JOIN mission_policies p ON p.mission_id=m.mission_id
                WHERE p.auto_advance=1 AND m.status IN ('proposals_ready','ready_to_approve')
            )
        """, (now, now - 420)).fetchone()[0])


def _drain_after_close(bus, handler, thread, grace=420.0) -> None:
    """Allow a bounded final delivery, unless a second UI has taken over or update restart was requested."""
    restart_ev = getattr(handler, "restart_requested", None)
    heartbeat = handler.last_ui_heartbeat
    deadline = time.monotonic() + grace
    idle_since = None
    ui_until = 0.0
    while thread.is_alive():
        if restart_ev is not None and restart_ev.is_set():
            return
        now = time.monotonic()
        # A reopened desktop attaches to this instance. Its process does not own
        # the server, so rely on the new window's overview heartbeat instead.
        if handler.last_ui_heartbeat != heartbeat:
            heartbeat = handler.last_ui_heartbeat
            deadline = now + grace
            ui_until = now + 12.0
        if now >= deadline:
            break
        try:
            active = _has_inflight_work(bus)
        except sqlite3.OperationalError:
            active = True
        if active or now < ui_until:
            idle_since = None
        elif idle_since is None:
            idle_since = now
        elif now - idle_since >= 3.0:
            break
        time.sleep(1.0)


def _launch_desktop_window(
    url: str,
    state_dir: Path,
    prefer_browser: bool,
    wait_for_close: bool,
    restart_event: Optional[threading.Event] = None,
) -> None:
    if not prefer_browser:
        try:
            import webview  # type: ignore

            win = webview.create_window(
                "AI Harness · 多智能体全网状协作总控制台",
                url,
                width=1380,
                height=880,
                min_size=(980, 640),
            )
            if restart_event is not None:
                def _watch_webview_restart() -> None:
                    restart_event.wait()
                    time.sleep(0.5)
                    try:
                        win.destroy()
                    except Exception:
                        pass

                threading.Thread(target=_watch_webview_restart, name="mesh-webview-restart", daemon=True).start()
            webview.start()
            return
        except ImportError:
            pass

        browser_bin = _find_chromium_app_browser()
        if browser_bin:
            profile_dir = (state_dir / "app-window-profile").resolve()
            profile_dir.mkdir(parents=True, exist_ok=True)
            cmd: List[str] = [
                browser_bin,
                f"--app={url}",
                "--window-size=1380,880",
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-features=Translate",
            ]
            no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            t0 = time.time()
            proc = subprocess.Popen(cmd, creationflags=no_win)
            if wait_for_close:
                try:
                    while proc.poll() is None:
                        if restart_event is not None and restart_event.is_set():
                            time.sleep(0.5)
                            proc.terminate()
                            return
                        time.sleep(0.3)
                    # On Windows 11 with Edge Startup Boost, `msedge.exe` may hand off the `--app` window
                    # to an existing background broker process and exit `proc` within < 3 seconds.
                    # Fall back to UI poll heartbeat tracking (the open UI polls `/api/overview` every 1.5s)
                    # so the embedded server stays alive until the user actually closes the app window.
                    if time.time() - t0 < 4.0:
                        if proc.returncode not in (0, None):
                            return
                        from bridge_gui import BridgeGUIHandler

                        deadline = time.time() + 25.0
                        while BridgeGUIHandler.last_ui_heartbeat == 0.0 and time.time() < deadline:
                            if restart_event is not None and restart_event.is_set():
                                return
                            time.sleep(0.3)
                        while BridgeGUIHandler.last_ui_heartbeat > 0.0 and (
                            time.time() - BridgeGUIHandler.last_ui_heartbeat < 12.0
                        ):
                            if restart_event is not None and restart_event.is_set():
                                return
                            time.sleep(0.5)
                except KeyboardInterrupt:
                    if proc.poll() is None:
                        proc.terminate()
                    raise
            return

    webbrowser.open(url)
    if wait_for_close:
        while True:
            if restart_event is not None and restart_event.is_set():
                return
            time.sleep(0.5)


def main(argv: Optional[List[str]] = None) -> int:
    with ExitStack() as resources:
        return _run(argv, resources)


def _run(argv: Optional[List[str]], resources: ExitStack) -> int:
    _ensure_safe_std_streams()
    raw_args = list(sys.argv[1:] if argv is None else argv)

    # Sub-mode dispatch for unified CLI / compiled executable
    if raw_args:
        head = raw_args[0]
        rest = raw_args[1:]
        if head == "--document-preview":
            from mesh_documents import worker
            return worker(rest)
        if head == "--mcp":
            sys.argv = [sys.argv[0], *rest]
            import bridge_mcp

            return bridge_mcp.main()
        if head == "--cli":
            sys.argv = [sys.argv[0], *rest]
            import bridge_cli

            return bridge_cli.main()
        if head == "--agy-sidebar":
            sys.argv = [sys.argv[0], *rest]
            import agy_sidebar_bridge

            return agy_sidebar_bridge.main()
        if head == "--setup":
            sys.argv = [sys.argv[0], *rest]
            import setup_bridge

            return setup_bridge.main()

    _set_windows_app_id()

    from bridge_config import (
        APP_VERSION,
        STATE_DIR,
        clear_ui_session_token,
        get_config,
        local_process_lock,
        read_ui_session_token,
        write_ui_session_token,
    )

    cfg = get_config()
    parser = argparse.ArgumentParser(description="AI Harness Mesh Standalone Desktop Launcher")
    parser.add_argument("--host", default=cfg["host"])
    parser.add_argument("--port", type=int, default=cfg["port"])
    parser.add_argument("--db", default=None)
    parser.add_argument("--browser", action="store_true", help="Open in default web browser tab instead of standalone App window.")
    parser.add_argument("--no-window", action="store_true", help="Run background HTTP + Mesh server only without opening a window.")
    parser.add_argument("--keep-alive", action="store_true", help="Keep background server running even after closing the App window.")
    args = parser.parse_args(raw_args)
    if args.host not in ("127.0.0.1", "localhost"):
        parser.error("Mesh only supports loopback HTTP listeners")

    url = f"http://{args.host}:{args.port}"

    # Single-instance check: if daemon is already listening, just open the Desktop App window!
    def _same_install(identity: dict) -> bool:
        expected_hash = hashlib.sha256(str(ROOT.resolve()).encode("utf-8")).hexdigest()
        if isinstance(identity.get("install_root_sha256"), str):
            return identity["install_root_sha256"] == expected_hash
        return Path(identity.get("install_root", ".")).resolve() == ROOT.resolve()

    def reuse(identity: dict) -> int:
        if identity.get("version") != APP_VERSION or not _same_install(identity):
            message = f"端口 {args.port} 已由另一个 Mesh 安装使用。请先关闭旧实例再启动新版。"
            if os.name == "nt" and not args.no_window:
                ctypes.windll.user32.MessageBoxW(None, message, "AI Harness Mesh", 0x10)
            print(message, file=sys.stderr)
            return 2
        if not args.no_window:
            tok = read_ui_session_token(state_dir=STATE_DIR)
            launch_url = f"{url}/?bootstrap={tok}" if tok else url
            _launch_desktop_window(launch_url, STATE_DIR, prefer_browser=args.browser, wait_for_close=False)
        return 0

    identity = _read_server_identity(url)
    if identity:
        return reuse(identity)

    from bridge_bus import BridgeBus
    from bridge_gui import BridgeGUIHandler, MeshHTTPServer
    from cli_stream_bridge import UniversalCliStreamBridge
    from codex_appserver_bridge import CodexAppServerBridge

    bus = BridgeBus(db_path=args.db)
    if not resources.enter_context(local_process_lock(bus.db_path.with_suffix(".instance.lock"))):
        # Another launch can own the database briefly before its listener is ready.
        for _ in range(8):
            time.sleep(0.15)
            identity = _read_server_identity(url, timeout=0.3)
            if identity:
                return reuse(identity)
        print("已有 Mesh 实例使用该协作数据库。并行测试须使用独立状态目录和数据库。", file=sys.stderr)
        return 2
    try:
        server = MeshHTTPServer((args.host, args.port), BridgeGUIHandler)
    except OSError as exc:
        message = f"Mesh 无法监听端口 {args.port}。请关闭占用端口的旧实例。{exc}"
        if os.name == "nt" and not args.no_window:
            ctypes.windll.user32.MessageBoxW(None, message, "AI Harness Mesh", 0x10)
        print(message, file=sys.stderr)
        return 2
    from bridge_missions import recover_background_jobs
    from mesh_orchestrator import MissionOrchestratorWorker
    recover_background_jobs(bus)
    BridgeGUIHandler.bus = bus
    BridgeGUIHandler.codex_worker = CodexAppServerBridge(db_path=str(bus.db_path))
    BridgeGUIHandler.cli_worker = UniversalCliStreamBridge(db_path=str(bus.db_path))
    orchestrator = MissionOrchestratorWorker(db_path=str(bus.db_path))
    BridgeGUIHandler.orchestrator_worker = orchestrator
    orchestrator.start()
    disk_code = BridgeGUIHandler.issue_bootstrap_code(ttl_sec=600.0, from_disk=True)
    write_ui_session_token(disk_code, state_dir=STATE_DIR)

    if hasattr(signal, "SIGTERM"):
        def _handle_sigterm(_signum, _frame):
            raise KeyboardInterrupt()
        try:
            signal.signal(signal.SIGTERM, _handle_sigterm)
        except (ValueError, OSError):
            pass

    if args.no_window:
        if hasattr(sys.stdout, "isatty") and sys.stdout.isatty():
            tty_code = BridgeGUIHandler.issue_bootstrap_code(ttl_sec=300.0)
            print(f"AI Harness Mesh Command Center listening on {url}/?bootstrap={tty_code}", flush=True)
        else:
            print(f"AI Harness Mesh Command Center listening on {url} (one-time unlock code written to ~/.ai-harness-bridge/ui-session.token)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            BridgeGUIHandler.reset_sessions()
            clear_ui_session_token(state_dir=STATE_DIR)
            orchestrator.shutdown()
            BridgeGUIHandler.codex_worker.shutdown()
            BridgeGUIHandler.cli_worker.shutdown()
            server.server_close()
        return 0

    srv_thread = threading.Thread(target=server.serve_forever, name="mesh-http-server", daemon=True)
    srv_thread.start()

    for _ in range(30):
        if _read_server_identity(url, timeout=0.25):
            break
        time.sleep(0.1)

    try:
        BridgeGUIHandler.restart_requested.clear()
        launch_code = BridgeGUIHandler.issue_bootstrap_code(ttl_sec=120.0)
        _launch_desktop_window(
            f"{url}/?bootstrap={launch_code}",
            STATE_DIR,
            prefer_browser=args.browser,
            wait_for_close=not args.keep_alive,
            restart_event=BridgeGUIHandler.restart_requested,
        )
        if args.keep_alive:
            while srv_thread.is_alive() and not BridgeGUIHandler.restart_requested.is_set():
                time.sleep(0.5)
        elif not BridgeGUIHandler.restart_requested.is_set():
            _drain_after_close(bus, BridgeGUIHandler, srv_thread)
    except KeyboardInterrupt:
        pass
    finally:
        BridgeGUIHandler.reset_sessions()
        clear_ui_session_token(state_dir=STATE_DIR)
        orchestrator.shutdown()
        BridgeGUIHandler.codex_worker.shutdown()
        BridgeGUIHandler.cli_worker.shutdown()
        server.shutdown()
        server.server_close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
