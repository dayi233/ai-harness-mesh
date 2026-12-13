"""Focused regressions for the Mesh 1.1 delivery, process, and upgrade changes."""
from __future__ import annotations

import io
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def check_bus(root):
    from bridge_bus import BridgeBus
    from bridge_missions import collect_phase_messages, start_proposals

    bus = BridgeBus(str(root / "delivery.db"))
    mission = bus.create_mission(title="Smoke", brief={"goal": "Verify delivery"}, participants=["codex"])
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(start_proposals, bus, mission["mission_id"]) for _ in range(2)]
        results = [worker.result() for worker in futures if worker.exception() is None]
    assert len(results) == 1 and len(bus.list_jobs(mission["mission_id"])) == 1
    message_id = results[0]["jobs"][0]["request_message_id"]
    for index in range(8):
        bus.send_message(sender="dsh", recipient="broadcast", body=f"Notice {index}")
    assert [m["message_id"] for m in bus.fetch_inbox("codex", limit=1, direct_only=True)] == [message_id]
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: bus.claim_delivery("codex", message_id), range(2)))
    active = [item for item in claims if item]
    assert len(active) == 1
    assert bus.fail_delivery("codex", message_id, active[0], "Synthetic failure")
    assert bus.fail_delivery("codex", message_id, active[0], "Synthetic failure")
    state = collect_phase_messages(bus, bus.get_mission(mission["mission_id"]))
    assert state["jobs"][0]["status"] == "failed" and state["mission"]["status"] == "proposal_failed"
    assert not state["proposals"] and bus.get_message(message_id)["delivery_status"] == "read"

    other = bus.create_mission(title="Rollback", brief={"goal": "Atomic phase"}, participants=["codex"])
    with patch.object(bus, "create_job", side_effect=OSError("simulated write failure")):
        try:
            start_proposals(bus, other["mission_id"])
        except OSError:
            pass
        else:
            raise AssertionError("Expected a write failure")
    assert bus.get_mission(other["mission_id"])["status"] == "draft"
    assert not bus.get_thread(other["thread_id"])["messages"]


def check_transport(root):
    from codex_appserver_bridge import AppServerConnectionError, CodexAppServerClient, CodexSessionBusyError

    client = CodexAppServerClient()
    closed = []
    client._proc = SimpleNamespace(terminate=lambda: closed.append(True), wait=lambda timeout: None)
    started = time.monotonic()
    try:
        client._read_line(client._proc, started + 0.05, "thread/read")
    except AppServerConnectionError as error:
        assert "thread/read" in str(error)
    else:
        raise AssertionError("Absent app-server response was not timed out")
    assert closed and client._proc is None and time.monotonic() - started < 1
    proc = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO())
    client._output.put('{"jsonrpc":"2.0","id":11,"result":{"ok":true}}')
    assert client._rpc_raw(proc, "thread/read", {}) == {"ok": True}

    for existing, status, opted_in, should_release in (
        (None, "completed", True, True),
        ("original", "completed", True, True),
        (None, "failed", True, False),
        (None, "completed", False, False),
    ):
        client = CodexAppServerClient()
        calls = []
        sid = existing or "created"
        process = SimpleNamespace(stdout=io.StringIO(), poll=lambda: 0 if "close" in calls else None)
        client._proc = process
        client._output.put(json.dumps({"method": "item/completed", "params": {
            "threadId": sid, "item": {"type": "agentMessage", "phase": "final_answer", "text": "OK"},
        }}))
        client._output.put(json.dumps({"method": "turn/completed", "params": {
            "threadId": sid, "turn": {"id": "turn-1", "status": status},
        }}))

        def rpc(_proc, method, _params):
            calls.append(method)
            return {"thread": {"id": sid}, "turn": {"id": "turn-1"}}

        with patch.object(client, "_ensure_started", return_value=process), patch.object(client, "_rpc_raw", side_effect=rpc), \
                patch.object(client, "close", side_effect=lambda: calls.append("close")):
            turn = client.execute_turn(prompt_text="Test", title="Test", cwd=root,
                                       existing_codex_thread_id=existing, release_for_desktop=opted_in)
        assert turn["desktop_ready"] is should_release
        assert calls[-1] == ("close" if should_release else "thread/unsubscribe")
        if should_release:
            assert calls[-2] == "thread/unsubscribe"

    client = CodexAppServerClient()
    with patch.object(client, "_ensure_started", return_value=process), patch.object(
        client, "_rpc_raw", side_effect=RuntimeError("thread already has an active writer"),
    ) as rpc:
        try:
            client.execute_turn(prompt_text="Test", title="Test", cwd=root, existing_codex_thread_id="original")
        except CodexSessionBusyError:
            pass
        else:
            raise AssertionError("A busy thread must remain bound rather than fork")
        assert [call.args[1] for call in rpc.call_args_list] == ["thread/resume"]


def check_busy_delivery(root):
    from bridge_bus import BridgeBus
    from codex_appserver_bridge import CodexAppServerBridge, CodexSessionBusyError

    bus = BridgeBus(str(root / "busy.db"))
    msg = bus.send_message(sender="user", recipient="codex", body="Continue in place")
    mid, tid = msg["message_id"], msg["thread_id"]
    bus.set_peer_session(tid, "codex", "original")
    attempted = []

    def dispatch(bus, msg, claim_id):
        attempted.append(msg["message_id"])
        if len(attempted) == 1:
            raise CodexSessionBusyError("another writer owns the original")
        assert bus.confirm_delivery("codex", msg["message_id"], claim_id)
        bus.send_message(sender="codex", recipient="user", kind="reply", body="OK", in_reply_to=mid, thread_id=tid)

    worker = SimpleNamespace(_enabled=True, _dispatch_message=dispatch, _sync_human_guidance_once=lambda _: None)
    CodexAppServerBridge.poll_once(worker, bus)
    CodexAppServerBridge.poll_once(worker, bus)
    assert attempted == [mid] and bus.get_message(mid)["delivery_status"] == "unread"
    assert bus.get_thread(tid)["live_streams"][0]["phase"] == "waiting"
    assert not bus.find_delivery_failure(mid, "codex")
    with bus._connect() as conn:
        conn.execute("UPDATE delivery_claims SET expires_at = 0 WHERE message_id=?", (mid,))
    CodexAppServerBridge.poll_once(worker, bus)
    assert attempted == [mid, mid] and bus.find_reply(mid)["body"] == "OK"
    assert bus.get_peer_session(tid, "codex")["native_session_id"] == "original"


def check_http(root):
    from bridge_bus import BridgeBus
    from bridge_config import APP_VERSION, load_overrides, mesh_agent_token
    from bridge_gui import BridgeGUIHandler, MeshHTTPServer

    bus = BridgeBus(str(root / "http.db"))
    msg = bus.send_message(sender="user", recipient="dsh", body="Reply OK")
    BridgeGUIHandler.bus = bus
    codex_worker = SimpleNamespace(enabled=True)
    codex_worker.set_enabled = lambda enabled: setattr(codex_worker, "enabled", enabled)
    BridgeGUIHandler.codex_worker = codex_worker
    BridgeGUIHandler.cli_worker = SimpleNamespace(enabled=True)
    with ThreadingHTTPServer(("127.0.0.1", 0), BridgeGUIHandler) as server:
        try:
            duplicate = MeshHTTPServer(server.server_address, BridgeGUIHandler)
        except OSError:
            pass
        else:
            duplicate.server_close()
            raise AssertionError("A second Mesh server must not bind an occupied address")
        runner = threading.Thread(target=server.serve_forever, daemon=True)
        runner.start()
        base = f"http://127.0.0.1:{server.server_port}"

        def request(path, payload=None, headers=None):
            data = None if payload is None else json.dumps(payload).encode()
            req = Request(base + path, data=data, headers={"Content-Type": "application/json", **(headers or {})})
            try:
                with urlopen(req, timeout=3) as response:
                    return response.status, json.load(response)
            except HTTPError as error:
                return error.code, json.load(error)

        try:
            assert request("/api/health")[1]["version"] == APP_VERSION
            assert request("/api/thread/" + msg["thread_id"])[0] == 401
            control = {"X-Mesh-Session": BridgeGUIHandler.browser_token}
            assert not load_overrides().get("codex_open_completed")
            assert request("/api/codex/open-completed", {"enabled": True}, control)[1]["open_completed"] is True
            assert load_overrides()["codex_open_completed"] is True
            assert request("/api/codex/open-completed", {"enabled": False}, control)[1]["open_completed"] is False
            discovered = [
                {"agent_id": aid, "display_name": aid, "transport": transport, "detected": detected,
                 "connected": connected, "auto_stream": automatic}
                for aid, transport, detected, connected, automatic in (
                    ("codex", "codex_mesh", True, True, True),
                    ("dsh", "dsh_plugin", True, True, True),
                    ("ds-bot", "dsh_plugin", True, True, True),
                    ("antigravity", "agy_sidecar", True, True, True),
                    ("claude-code", "cli_stream", True, True, True),
                    ("cursor", "mcp_stdio", True, True, False),
                    ("unmounted", "dsh_plugin", True, False, True),
                    ("missing", "cli_stream", False, True, True),
                )
            ]
            toggle = "/api/agents/auto-sync"
            with patch("bridge_gui.discover_all_agents", return_value=discovered), \
                    patch("bridge_gui._cordis_stream_blocks", return_value=()):
                assert request(toggle, {"agent_id": "codex", "enabled": False})[0] == 401
                assert request(toggle, {"agent_id": "cursor", "enabled": True}, control)[0] == 400
                assert request(toggle, {"agent_id": "dsh", "enabled": "false"}, control)[0] == 400
                states = request("/api/overview", headers=control)[1]["agent_auto_sync"]
                assert set(states) == {"codex", "dsh", "ds-bot", "antigravity", "claude-code"}
                assert states["codex"]["state"] == "partial" and states["codex"]["listening"]
                for enabled in (True, False):
                    status, result = request(toggle, {"agent_id": "codex", "enabled": enabled}, control)
                    assert status == 200
                    assert result["agent_auto_sync"]["codex"]["enabled"] is enabled
                    assert codex_worker.enabled is enabled
                    assert load_overrides()["codex_open_completed"] is enabled
                    assert load_overrides()["auto_sync_codex"] is enabled
                for aid in ("ds-bot", "antigravity", "claude-code"):
                    for enabled in (False, True):
                        status, result = request(toggle, {"agent_id": aid, "enabled": enabled}, control)
                        assert status == 200
                        assert result["agent_auto_sync"][aid]["enabled"] is enabled
                        assert result["agent_auto_sync"]["dsh"]["enabled"]
                        assert load_overrides()[f"auto_sync_{aid}"] is enabled
            assert request("/api/thread/" + msg["thread_id"], headers=control)[0] == 200
            assert request("/api/mesh/dsh/poll", headers=control)[0] == 401
            agent = {"Authorization": "Bearer " + mesh_agent_token("dsh")}
            assert request("/api/mesh/dsh/poll", headers=agent)[1]["messages"][0]["message_id"] == msg["message_id"]
            assert bus.get_message(msg["message_id"])["delivery_status"] == "unread"
            info = {"thread_id": msg["thread_id"], "message_id": msg["message_id"]}
            info["claim_id"] = request("/api/mesh/dsh/claim", info, agent)[1]["claim_id"]
            assert request("/api/mesh/dsh/bind", {**info, "native_session_id": "test-dsh-session"}, agent)[0] == 200
            assert request("/api/mesh/dsh/ack", info, agent)[0] == 200
            next_msg = bus.send_message(sender="user", recipient="dsh", body="Reply again", thread_id=msg["thread_id"])
            next_info = {"thread_id": msg["thread_id"], "message_id": next_msg["message_id"]}
            assert request("/api/mesh/dsh/claim", next_info, agent)[1]["claim_id"] is None
            reply = {"thread_id": msg["thread_id"], "in_reply_to": msg["message_id"], "session_id": "test-dsh-session", "body": "OK"}
            with patch("bridge_gui.discover_all_agents", return_value=discovered), \
                    patch("bridge_gui._cordis_stream_blocks", return_value=()):
                status, result = request(toggle, {"agent_id": "dsh", "enabled": False}, control)
                assert status == 200
                states = result["agent_auto_sync"]
                assert not states["dsh"]["enabled"] and states["ds-bot"]["enabled"]
                assert request("/api/mesh/dsh/poll", headers=agent)[1]["messages"] == []
                assert request("/api/mesh/dsh/claim", next_info, agent)[1]["claim_id"] is None
                stream = {"thread_id": msg["thread_id"], "session_id": "test-dsh-session", "body": "Partial"}
                assert request("/api/mesh/dsh/stream", stream, agent)[1]["skipped"] is True
                assert request("/api/mesh/dsh/stream", {**stream, "in_reply_to": msg["message_id"]}, agent)[0] == 200
                assert request("/api/mesh/dsh/reply", reply, agent)[0] == 200
                assert request("/api/mesh/dsh/reply", reply, agent)[1]["deduplicated"] is True
                assert request(toggle, {"agent_id": "dsh", "enabled": True}, control)[0] == 200
            assert bus.find_reply(msg["message_id"])["body"] == "OK"
            assert request("/api/mesh/dsh/claim", next_info, agent)[1]["claim_id"]
        finally:
            server.shutdown()
            runner.join(3)


def check_sync_workers(root):
    from agent_discovery import _cordis_home_status
    from agy_sidebar_bridge import _sync_conversations_once
    from bridge_bus import BridgeBus
    from bridge_config import save_agent_auto_sync
    from cli_stream_bridge import UniversalCliStreamBridge
    from codex_appserver_bridge import CodexAppServerBridge

    home = root / "cordis"
    headless = home / "profiles" / "headless"
    headless.mkdir(parents=True)
    (headless / "cordis.patch.yml").write_text("id: mcp-harness-bridge\n", encoding="utf-8")
    assert _cordis_home_status(home) == (True, ["headless"], False)
    desktop = home / "profiles" / "desktop"
    desktop.mkdir()
    (desktop / "cordis.patch.yml").write_text(
        "id: mcp-harness-bridge\nid: dsh-harness-bridge-stream\n", encoding="utf-8",
    )
    connected, profiles, can_sync = _cordis_home_status(home)
    assert connected and set(profiles) == {"headless", "desktop"} and can_sync

    worker = SimpleNamespace()
    roster = SimpleNamespace(registered_agent_ids=lambda: ["claude-code", "cursor"])
    discover_cli = lambda aid, cfg: f"{aid}.exe"
    with patch("cli_stream_bridge.find_agent_cli", side_effect=discover_cli):
        assert UniversalCliStreamBridge.active_cli_agents(worker, roster, {"overrides": {}}) == {
            "claude-code": "claude-code.exe",
        }
        assert UniversalCliStreamBridge.active_cli_agents(worker, roster, {"overrides": {"auto_sync_claude-code": False}}) == {}
    save_agent_auto_sync("codex", False)
    codex_worker = CodexAppServerBridge(str(root / "codex-paused.db"))
    assert not codex_worker.enabled

    bus = BridgeBus(str(root / "agy-paused.db"))
    msg = bus.send_message(sender="user", recipient="antigravity", body="Already delivered")
    store = SimpleNamespace(data={
        "active": {"thread_id": msg["thread_id"], "pending_msg_id": msg["message_id"], "baseline_step": 0},
        "other": {"thread_id": "unrelated"},
    }, save=lambda: None)
    steps = [
        {"step_index": 1, "type": "USER_INPUT", "source": "USER", "content": "Unsynced guidance"},
        {"step_index": 2, "type": "PLANNER_RESPONSE", "content": "Accepted reply"},
    ]
    with patch("agy_sidebar_bridge._get_conversation_run_state", return_value="RUN_STATE_IDLE") as state, \
            patch("agy_sidebar_bridge._read_transcript_steps", return_value=steps):
        _sync_conversations_once(bus, store, pending_only=True)
        state.assert_called_once_with("active")
    assert bus.find_reply(msg["message_id"])["body"] == "Accepted reply"
    assert all(m["kind"] != "guidance" for m in bus.get_thread(msg["thread_id"])["messages"])


def check_upgrade(root):
    from setup_bridge import _codex_registration, _remove_codex_registration, replace_plugin_copies
    from agent_discovery import _strip_jsonc_comments
    from bridge_config import local_process_lock

    assert json.loads(_strip_jsonc_comments('{"sample": ",}", // keep value\n}')) == {"sample": ",}"}
    config_sample = ('model = "test"\n\n[mcp_servers.harness_bridge]\ncommand = "mesh"\n'
                     'args = ["--mcp"]\n\n[mcp_servers.harness_bridge.env]\nPYTHONUTF8 = "1"\n\n'
                     '# preserve next tool\n[mcp_servers.other]\ncommand = "other"\n')
    assert 'args = ["--mcp"]' in _codex_registration(config_sample, "harness_bridge")
    reduced = _remove_codex_registration(config_sample, "harness_bridge")
    assert 'model = "test"' in reduced and '# preserve next tool' in reduced and not _codex_registration(reduced, "harness_bridge")
    profile = root / "profile"
    profile.mkdir()
    config = profile / "cordis.patch.yml"
    config.write_text("old patch")
    old_plugin = profile / "dsh-plugin"
    old_plugin.mkdir()
    (old_plugin / "old").touch()
    source = Path(__file__).resolve().parents[1] / "dsh-plugin-harness-bridge"
    with patch("setup_bridge.os.replace", side_effect=PermissionError("simulated locked patch")):
        try:
            replace_plugin_copies(source, (old_plugin,), config, "new patch", "old patch")
        except PermissionError:
            pass
        else:
            raise AssertionError("Expected the locked config to abort the update")
    assert config.read_text() == "old patch" and (old_plugin / "old").is_file()
    lock = root / "process.lock"
    with local_process_lock(lock) as acquired:
        assert acquired
        with local_process_lock(lock) as other:
            assert not other


if __name__ == "__main__":
    with TemporaryDirectory(prefix="mesh-release-regression-") as directory:
        scratch = Path(directory)
        os.environ["AI_BRIDGE_STATE_DIR"] = str(scratch / "state")
        os.environ["AI_BRIDGE_WORKSPACE_DIR"] = str(scratch / "workspace")
        for name, check in (("bus", lambda: check_bus(scratch)), ("app-server", lambda: check_transport(scratch)),
                            ("desktop writer handoff", lambda: check_busy_delivery(scratch)),
                            ("HTTP", lambda: check_http(scratch)), ("sync workers", lambda: check_sync_workers(scratch)),
                            ("upgrade", lambda: check_upgrade(scratch))):
            check()
            print(f"PASS {name}", flush=True)
