"""Real-client mid-turn cancellation check against local model fixtures (Codex, Claude Code, OpenCode)."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class StallingResponses(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"models":[],"data":[]}')

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        prompt = json.dumps(req.get("input", []))
        self.server.calls += 1
        i = self.server.calls
        is_stall = "MESH_CANCEL_ME" in prompt and "MESH_AFTER_CANCEL" not in prompt
        is_after = "MESH_AFTER_CANCEL" in prompt

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def emit(name, **fields):
            data = json.dumps(dict(type=name, **fields))
            self.wfile.write(("event: " + name + "\ndata: " + data + "\n\n").encode())
            self.wfile.flush()

        response = dict(id=f"resp_cancel_{i}", model=req.get("model", "fixture"))
        emit("response.created", response=dict(response, status="in_progress"))
        if is_stall:
            self.server.stalled.set()
            # Keep connection open until cancelled or timeout so turn/interrupt hits a genuinely active turn
            self.server.release.wait(25)
            return
        text = "AFTER_CANCEL_OK" if is_after else "INITIAL_OK"
        item = dict(id=f"msg_{i}", type="message", role="assistant", status="completed",
                    content=[dict(type="output_text", text=text)])
        emit("response.output_item.added", output_index=0, item=item)
        emit("response.output_item.done", output_index=0, item=item)
        emit("response.completed", response=dict(response, status="completed", output=[item]))


def check_codex(root: Path, exe: Path) -> None:
    from bridge_bus import BridgeBus
    import codex_appserver_bridge as cb
    from mesh_directives import send

    profile = root / "codex"
    profile.mkdir(parents=True)
    os.environ.update(
        CODEX_HOME=str(profile), CODEX_EXE=str(exe),
        AI_BRIDGE_STATE_DIR=str(root / "state"), AI_BRIDGE_DB=str(root / "mesh.db"),
        AI_BRIDGE_WORKSPACE_DIR=str(root / "ws"), NO_PROXY="127.0.0.1,localhost",
    )
    with ExitStack() as stack:
        srv = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), StallingResponses))
        srv.calls = 0
        srv.stalled = threading.Event()
        srv.release = threading.Event()
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        stack.callback(srv.shutdown)
        stack.callback(srv.release.set)
        (profile / "config.toml").write_text(
            f'model = "gpt-5.4"\nmodel_provider = "mesh_local"\ncheck_for_update_on_startup = false\n'
            f'[model_providers.mesh_local]\nname = "Mesh local"\nbase_url = "http://127.0.0.1:{srv.server_port}/v1"\n'
            f'wire_api = "responses"\nrequires_openai_auth = false\nrequest_max_retries = 0\nstream_max_retries = 0\n'
            f'[analytics]\nenabled = false\n[feedback]\nenabled = false\n',
            encoding="utf-8",
        )
        bus = BridgeBus(str(root / "mesh.db"))
        with patch.object(cb.CodexAppServerBridge, "_load_enabled_default", return_value=False):
            listener = cb.CodexAppServerBridge(str(bus.db_path))
        stack.callback(listener.shutdown)
        listener._enabled = True

        m = bus.create_mission(title="Codex Cancel", brief={"goal": "Check interrupt"}, participants=["codex"])
        tid = m["thread_id"]
        # Turn 1: establish session
        m1 = send(bus, {"thread_id": tid, "recipient": "codex", "body": "MESH_INIT"})["message"]
        with patch.object(listener, "_sync_human_guidance_once"):
            listener.poll_once(bus)
        r1 = bus.find_reply(m1["message_id"])
        assert r1 and r1["body"] == "INITIAL_OK", r1
        sid = bus.get_peer_session(tid, "codex")["native_session_id"]
        assert sid

        # Turn 2: stall and cancel via turn/interrupt
        m2 = send(bus, {"thread_id": tid, "recipient": "codex", "body": "MESH_CANCEL_ME"})["message"]
        def run_turn2():
            with patch.object(listener, "_sync_human_guidance_once"), patch.object(cb.LOGGER, "exception"):
                listener.poll_once(bus)
        worker = threading.Thread(target=run_turn2, daemon=True)
        worker.start()
        assert srv.stalled.wait(30), "Codex turn did not reach local provider"
        time.sleep(0.25)
        outcome = listener.cancel_active_turn(tid)
        srv.release.set()
        worker.join(timeout=25)
        assert not worker.is_alive(), "Codex worker hung after cancel"
        assert outcome["ok"] and outcome["cancelled"] and outcome["host_confirmed"], outcome
        assert bus.find_delivery_failure(m2["message_id"], "codex") and not bus.find_reply(m2["message_id"])
        assert not bus.list_live_streams()
        assert bus.get_peer_session(tid, "codex")["native_session_id"] == sid

        # Turn 3: verify same session recovers cleanly after interrupt
        m3 = send(bus, {"thread_id": tid, "recipient": "codex", "body": "MESH_AFTER_CANCEL"})["message"]
        with patch.object(listener, "_sync_human_guidance_once"):
            listener.poll_once(bus)
        r3 = bus.find_reply(m3["message_id"])
        assert r3 and r3["body"] == "AFTER_CANCEL_OK", r3
        assert bus.get_peer_session(tid, "codex")["native_session_id"] == sid
        print("PASS Codex native turn/interrupt confirmed, no fake reply, same session resumed", flush=True)


def check_cli(client: str, root: Path, exe: Path) -> None:
    from check_real_clients import LocalModel, environment, opencode_profile
    from bridge_bus import BridgeBus
    from bridge_config import save_agent_auto_sync
    from cli_stream_bridge import UniversalCliStreamBridge
    from mesh_directives import send
    import mesh_opencode

    class CancelableModel(LocalModel):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            data = json.loads(raw)
            prompt = json.dumps(data.get("messages"))
            if (getattr(self.server, "hold_cancel", None)
                    and "MESH_CANCEL_ME" in prompt and "MESHRECOVER" not in prompt):
                self.server.hold_cancel.set()
                self.server.release_cancel.wait(25)
                self.close_connection = True
                return
            import io
            self.rfile = io.BytesIO(raw)
            self.headers["Content-Length"] = str(len(raw))
            return super().do_POST()

    aid = "claude-code" if client == "claude" else "opencode"
    env = environment(root, exe)
    with patch.dict(os.environ, env, clear=True):
        os.chdir(root / "workspace")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), CancelableModel)
        srv.calls = []
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_port}"
        os.environ.update(ANTHROPIC_API_KEY="local-only", ANTHROPIC_BASE_URL=url, MESH_DUMMY_KEY="local-only")
        if client == "claude":
            (Path(os.environ["CLAUDE_CONFIG_DIR"]) / "settings.json").write_text(
                json.dumps({"model": "sonnet", "effortLevel": "low"}), encoding="utf-8"
            )
        else:
            major = mesh_opencode.major(str(exe))
            cfg = opencode_profile(major, url)
            cfg["model"] = "mesh-local/mesh-test"
            path = mesh_opencode.config_path().with_suffix(".jsonc")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cfg), encoding="utf-8")

        bus = BridgeBus(os.environ["AI_BRIDGE_DB"])
        bus.register_agent(agent_id=aid, display_name=aid, transport="cli_stream")
        save_agent_auto_sync(aid, True)
        worker = UniversalCliStreamBridge(str(bus.db_path), poll_interval_sec=0.15)
        try:
            m = bus.create_mission(title="CLI Cancel", brief={"goal": "Check subprocess cancel"}, participants=[aid])
            tid = m["thread_id"]
            # Turn 1: establish session
            m1 = send(bus, {"thread_id": tid, "recipient": aid, "body": "INIT_TURN"})["message"]
            deadline = time.monotonic() + 75
            while not bus.find_reply(m1["message_id"]) and time.monotonic() < deadline:
                assert not bus.find_delivery_failure(m1["message_id"], aid)
                time.sleep(0.15)
            assert bus.find_reply(m1["message_id"])["body"] == "FIRST_OK"
            sid = bus.get_peer_session(tid, aid)["native_session_id"]
            assert sid

            # Turn 2: hold local provider mid-request, then cancel via UniversalCliStreamBridge
            srv.hold_cancel = threading.Event()
            srv.release_cancel = threading.Event()
            m2 = send(bus, {"thread_id": tid, "recipient": aid, "body": "MESH_CANCEL_ME"})["message"]
            assert srv.hold_cancel.wait(60), f"{aid} did not reach stalled provider"
            time.sleep(0.25)
            try:
                outcome = worker.cancel_active_turn(aid, tid)
            finally:
                srv.release_cancel.set()
            assert outcome["ok"] and outcome["cancelled"] and outcome["host_confirmed"], outcome
            deadline = time.monotonic() + 25
            while not bus.find_delivery_failure(m2["message_id"], aid) and time.monotonic() < deadline:
                time.sleep(0.1)
            assert bus.find_delivery_failure(m2["message_id"], aid) and not bus.find_reply(m2["message_id"])
            assert not bus.list_live_streams()
            assert bus.get_peer_session(tid, aid)["native_session_id"] == sid

            # Turn 3: verify same session recovers cleanly after subprocess cancel
            srv.hold_cancel = None
            srv.release_cancel = None
            m3 = send(bus, {"thread_id": tid, "recipient": aid, "body": "MESHRECOVER"})["message"]
            deadline = time.monotonic() + 75
            while not bus.find_reply(m3["message_id"]) and time.monotonic() < deadline:
                assert not bus.find_delivery_failure(m3["message_id"], aid)
                time.sleep(0.15)
            assert bus.find_reply(m3["message_id"])["body"] == "RECOVER_OK"
            assert bus.get_peer_session(tid, aid)["native_session_id"] == sid
            assert not bus.list_live_streams()
            print(f"PASS {aid} native subprocess cancel confirmed, no fake reply, same session resumed", flush=True)
        finally:
            worker.shutdown()
            srv.shutdown()
            srv.server_close()
            if os.name == "nt":
                time.sleep(1.5)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--client", choices=("codex", "claude", "opencode"), required=True)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    original = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="mesh-cancel-real-") as td:
        root = Path(td).resolve()
        try:
            if args.client == "codex":
                check_codex(root, args.exe.resolve(strict=True))
            else:
                check_cli(args.client, root, args.exe.resolve(strict=True))
        finally:
            os.chdir(original)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
