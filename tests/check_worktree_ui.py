"""Real Git + browser, simulated inbox members. No model calls or host settings."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
import argparse
import os
import socket
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def start_package(stack, temp, home):
    from check_desktop import EXE, fixture_release, isolated_process, wait_ready
    app, version = fixture_release(temp / "测试程序")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    os.environ.update(AI_BRIDGE_PORT=str(port), TEMP=str(home), TMP=str(home), AI_BRIDGE_PYTHON=sys.executable)
    exe = str(app / EXE)
    with isolated_process([exe, "--setup", "install", "--targets", "all"], app) as installer:
        if installer.wait(timeout=60) != 0:
            raise RuntimeError("Test installation failed")
    process = stack.enter_context(isolated_process([exe, "--no-window", "--port", str(port)], app))
    wait_ready(process, f"http://127.0.0.1:{port}", app, version)
    return port


def run(temp: Path, packaged=False) -> None:
    # The executable and the simulated inbox readers must share only this test database.
    from soak_console import temporary_profiles
    browser_env = dict(os.environ)
    home = temp / "临时 home"
    temporary_profiles(home)
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(home / ".gitconfig"))
    from bridge_bus import BridgeBus
    from test_worktree import WorktreeParallelDevTests, _DummyWorker
    from bridge_missions import collect_phase_messages, start_proposals
    import bridge_gui as gui
    import mesh_worktree as wt

    with ExitStack() as stack:
        f = WorktreeParallelDevTests()
        f.setUp()
        stack.callback(f.tearDown)
        members = {"codex": "mod_a", "dsh": "mod_b"}
        if packaged:
            f.wt_root = wt.WORKTREE_ROOT
            if not f.wt_root.resolve().is_relative_to(home.resolve()):
                raise RuntimeError("Expected an isolated worktree root")
            f.bus = BridgeBus(str(home / "mesh.db"))
        else:
            stack.enter_context(patch.object(wt, "WORKTREE_ROOT", f.wt_root))
            roster = [dict(agent_id=agent, connected=True, detected=True) for agent in members]
            stack.enter_context(patch.object(gui, "discover_all_agents", return_value=roster))
            stack.enter_context(patch.object(gui, "get_integrations_status", return_value={}))
            for name, obj in dict(bus=f.bus, codex_worker=_DummyWorker(), cli_worker=_DummyWorker()).items():
                stack.enter_context(patch.object(gui.BridgeGUIHandler, name, obj, create=True))
        # An older tab remembers auto-advance, but the server has paused it.
        paused = f.bus.create_mission(title="Paused mission", brief={"goal":"No further dispatch"},
                                      participants=["codex","dsh"])
        paused_mid = paused["mission_id"]
        start_proposals(f.bus, paused_mid)
        for job in f.bus.list_jobs(paused_mid):
            f.bus.send_message(sender=job["agent"], recipient="user", kind="reply",
                               thread_id=paused["thread_id"], in_reply_to=job["request_message_id"],
                               body="fixture")
        collect_phase_messages(f.bus, f.bus.get_mission(paused_mid))
        assert f.bus.get_mission(paused_mid)["status"] == "proposals_ready"
        f.bus.save_mission_policy(paused_mid, auto_advance=False, paused_reason="operator paused")
        mid = f._create_chartered_mission(*([str(f.repo / d)] for d in members.values()))
        mission = f.bus.get_mission(mid)
        tid = mission["thread_id"]
        stop = threading.Event()

        def simulate_clients():
            seen = set()
            while not stop.wait(.1):
                for agent, subdir in members.items():
                    for message in f.bus.fetch_inbox(agent, thread_id=tid, direct_only=True, available_only=True):
                        assert agent not in seen, "duplicate dispatch"
                        key = message["message_id"]
                        claim = f.bus.claim_delivery(agent, key)
                        assert claim and f.bus.confirm_delivery(agent, key, claim)
                        try:
                            assignment = wt.resolve_worktree_assignment(f.bus, mission, agent, message)
                            dest = f.wt_root / mid / agent / subdir
                            assert Path(assignment["cwd"]) == dest
                            assert not (f.repo / subdir / "demo.txt").exists()
                            (dest / "demo.txt").write_text(agent + " OK\n", encoding="utf-8")
                            f.bus.send_message(sender=agent, recipient="user", kind="reply", thread_id=tid,
                                               body=agent + " fixture complete", in_reply_to=key)
                            seen.add(agent)
                        finally:
                            f.bus.release_delivery(key, claim)
                if len(seen) == len(members):
                    return seen

        if packaged:
            port = start_package(stack, temp, home)
        else:
            server = stack.enter_context(gui.MeshHTTPServer(("127.0.0.1", 0), gui.BridgeGUIHandler))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            stack.callback(thread.join, 5)
            stack.callback(server.shutdown)
            port = server.server_port
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        stack.callback(stop.set)
        worker = pool.submit(simulate_clients)
        from document_samples import sample_docx
        doc = f.tmp_path / "review.docx"
        doc.write_bytes(sample_docx("DOCX-OK"))
        tok_file = (home / "state" / "ui-session.token")
        boot_tok = tok_file.read_text(encoding="utf-8").strip() if tok_file.is_file() else gui.BridgeGUIHandler.browser_token
        subprocess.run(["node", "tests/worktree_flow.cjs", str(port), str(f.repo), sys.executable, paused_mid, mid, str(doc)],
                       cwd=ROOT, env={**browser_env, "MESH_BOOTSTRAP_TOKEN": boot_tok}, check=True, timeout=240)
        assert f.bus.get_mission(paused_mid)["status"] == "proposals_ready"
        assert len(f.bus.list_jobs(paused_mid)) == 2
        assert worker.result(timeout=5) == set(members)
        assert not (f.repo / "mod_a/demo.txt").exists()
        assert (f.repo / "mod_b/demo.txt").read_text() == "dsh OK\n"
        rows = wt.list_mission_worktrees(f.bus, mid)["worktrees"]
        assert {w["agent_id"]: w["status"] for w in rows} == {"codex": "rolled_back", "dsh": "adopted"}
        print("PASS browser, two dispatches, independent writes, tests, verification and selective rollback")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packaged", action="store_true",
                        help="Use the Windows ZIP and its matching SHA256SUMS.txt in dist instead of the source server.")
    args = parser.parse_args()
    if args.packaged and os.name != "nt":
        parser.error("--packaged requires Windows")
    with tempfile.TemporaryDirectory() as temp:
        run(Path(temp).resolve(), args.packaged)
