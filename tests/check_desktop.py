"""Test the unpacked Windows app with a real browser and three fake responders.

Requires Windows, Node.js, Chrome and Playwright. No host is launched for a model
turn. Only the temporary copy of the packaged app receives synthetic tasks.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.request import build_opener, ProxyHandler

from check_package import EXE, ROOT, inventory, unpack
from soak_console import temporary_profiles, check


@contextmanager
def isolated_process(command, directory, *, capture_errors=False):
    """Limit shutdown to our own copy, including the PyInstaller child process."""
    proc = subprocess.Popen(command, cwd=directory, creationflags=subprocess.CREATE_NO_WINDOW,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE if capture_errors else subprocess.DEVNULL)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            subprocess.run(["taskkill.exe", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        proc.wait(timeout=10)


def fixture_release(temp):
    version, packages = inventory()
    override = os.environ.get("MESH_TEST_DIST_DIR", "").strip()
    folder = Path(override).resolve() if override else (ROOT / "dist")
    sums = {line.split()[1]:line.split()[0] for line in (folder/"SHA256SUMS.txt").read_text().splitlines()}
    label = "windows-x64"
    return unpack(folder, temp, f"ai-harness-mesh-{version}-{label}", packages[label], sums), version


def wait_ready(process, url, directory, version):
    client = build_opener(ProxyHandler({}))
    for _ in range(120):
        if process.poll() is not None:
            raise RuntimeError(f"Isolated EXE exited with {process.returncode}")
        try:
            with client.open(url+"/api/health", timeout=1) as response:
                data = json.load(response)
        except OSError:
            time.sleep(.25)
            continue
        import hashlib as _hl
        expected_hash = _hl.sha256(str(directory.resolve()).encode("utf-8")).hexdigest()
        same_root = (
            data.get("install_root_sha256") == expected_hash
            if "install_root_sha256" in data
            else Path(data.get("install_root", ".")).resolve() == directory.resolve()
        )
        check(data["version"]==version and same_root, "EXE instance mismatch")
        return
    raise TimeoutError("Isolated EXE not ready")


def simulate(bus, trial, supported):
    # This function only sees the test database initialized in the disposable home.
    seen = set()
    retry = False
    pause_until = 0.0
    until = time.monotonic() + 120
    while trial.poll() is None and time.monotonic() < until:
        for agent in supported:
            for msg in bus.fetch_inbox(agent, direct_only=True, available_only=True):
                mid, tid = msg["message_id"], msg["thread_id"]
                mission = bus.get_mission_by_thread(tid)
                tag = mission["title"]
                check(tag in ("auto-demo", "manual-demo"), "unexpected task")
                check(mid not in seen and not msg.get("allowed_write_paths"), "unexpected dispatch")
                # Leave one proposal outstanding so the browser checks that review stays disabled.
                if tag=="manual-demo" and agent=="dsh" and not pause_until:
                    pause_until=time.monotonic()+3.5
                if tag=="manual-demo" and agent=="dsh" and time.monotonic()<pause_until:
                    continue
                claim = bus.claim_delivery(agent, mid)
                check(claim, "claim")
                seen.add(mid)
                if not bus.get_peer_session(tid, agent):
                    bus.set_peer_session(tid, agent, tag+"-"+agent)
                if tag=="manual-demo" and msg["kind"]=="handoff" and not retry:
                    check(bus.fail_delivery(agent, mid, claim, "Simulated temporary failure"), "failure")
                    retry = True
                    continue
                check(bus.confirm_delivery(agent, mid, claim), "confirmation")
                answer = f"{tag} {agent} {msg['kind']} 32 + 15 = 47, 47 - 9 = 38"
                bus.send_message(sender=agent,recipient="user",kind="reply",body=answer,in_reply_to=mid,
                                 allow_duplicate=True)
                bus.finish_http_delivery(agent, mid)
        time.sleep(.15)
    if trial.poll() is None:
        raise TimeoutError("Browser workflow timed out")
    check(trial.returncode==0, "Browser flow failed")
    check(retry and len(seen)==15, f"Expected 14 replies and one failed delivery, got {len(seen)}")


def run(temp):
    home = temp / "临时 home"
    app, version = fixture_release(temp / "测试程序")
    node = shutil.which("node")
    check(node, "Node.js is required")
    browser = os.environ.get("PW_MODULE","playwright")
    # Playwright needs the OS profile directories to create its own ephemeral Chrome profile.
    browser_env = dict(os.environ, PW_MODULE=browser)
    temporary_profiles(home)
    # This user-edited skill must survive both connecting and removing a host.
    skill = home / ".cursor/skills/harness-bridge/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("Private example skill", encoding="utf-8")
    note = skill.with_name("notes.txt")
    note.write_text("Keep this too", encoding="utf-8")
    mcp = home / ".cursor/mcp.json"
    original = {"mcpServers": {"other": {"command": "preserve-test-entry"}}}
    mcp.write_text(json.dumps(original), encoding="utf-8")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    os.environ.update(AI_BRIDGE_PORT=str(port), TMP=str(home), TEMP=str(home), PW_MODULE=browser)
    from bridge_bus import BridgeBus
    from bridge_missions import collect_phase_messages

    # Keep EXE runtime files and its test database under the same disposable root.
    cmd = [str(app / EXE)]
    start=time.monotonic()
    with isolated_process([*cmd,"--setup","install","--targets","all"], app) as install:
        check(install.wait(timeout=60)==0, "Install failed")
    print("install seconds", round(time.monotonic()-start,2), flush=True)
    bus = BridgeBus(str(home / "mesh.db"))
    supported = ("codex","dsh","antigravity")
    start=time.monotonic()
    with isolated_process([*cmd,"--no-window","--port",str(port)], app) as process:
        wait_ready(process, url, app, version)
        # A second same-install launch must reuse the existing server.
        print("startup seconds", round(time.monotonic()-start,2), flush=True)
        start=time.monotonic()
        with isolated_process([*cmd,"--no-window","--port",str(port)], app, capture_errors=True) as repeated:
            _, err = repeated.communicate(timeout=60)
            code = repeated.returncode
            if code:
                log = home / "state/desktop_app.log"
                detail = log.read_text(encoding="utf-8", errors="replace")[-900:] if log.is_file() else ""
                raise RuntimeError(f"Second launch failed ({code}) in disposable profile. "
                                   f"{err.decode('utf-8', errors='replace')[-900:]} {detail}")
        print("duplicate launch seconds", round(time.monotonic()-start,2), flush=True)
        wait_ready(process, url, app, version)
        tok = (home / "state" / "ui-session.token").read_text(encoding="utf-8").strip() if (home / "state" / "ui-session.token").is_file() else ""
        run_env = {**browser_env, "MESH_BOOTSTRAP_TOKEN": tok}
        script = str(ROOT / "tests/desktop_flow.cjs")
        with subprocess.Popen([node, script, url], cwd=ROOT, env=run_env) as browser_test:
            try:
                simulate(bus, browser_test, supported)
            finally:
                if browser_test.poll() is None:
                    browser_test.terminate()
        check(skill.read_text(encoding="utf-8") == "Private example skill", "user skill changed")
        check(note.read_text(encoding="utf-8") == "Keep this too", "sibling file changed")
        check(json.loads(mcp.read_bytes()) == original, "another server registration changed")
    time.sleep(.6)
    start=time.monotonic()
    with isolated_process([*cmd,"--no-window","--port",str(port)], app) as process:
        wait_ready(process, url, app, version)
        print("restart seconds", round(time.monotonic()-start,2), flush=True)
        recovered = BridgeBus(str(home / "mesh.db"))
        missions = recovered.list_missions()
        check(len(missions)==2,"task count after reopen")
        for mission in missions:
            detail = collect_phase_messages(recovered,mission)
            check(mission["status"]=="resolved" and len(detail["jobs"])==6, "reopen state")
            check(len(detail["proposals"])==3 and len(detail["reviews"])==3, "phase counts")
            check(detail["receipt_id"] and not detail["handoff"]["failed"], "receipt or stale failure")
            for agent in supported:
                binding = recovered.get_peer_session(mission["thread_id"],agent)
                check(binding["native_session_id"]==mission["title"]+"-"+agent,"session mismatch")
        # Three independent drafts. Comparing their metrics must not dispatch work.
        ids = []
        for n, mode in enumerate(("single", "quick_review", "full_team"), 1):
            draft = recovered.create_mission(title=mode+" <test> & 中文",
                brief={"goal":"Same input for all three modes"}, participants=list(supported[:n]))
            ids.append(draft["mission_id"])
            recovered.save_mission_policy(ids[-1], workflow_mode=mode, include_review=n==3,
                                          auto_advance=False)
        tok2 = (home / "state" / "ui-session.token").read_text(encoding="utf-8").strip() if (home / "state" / "ui-session.token").is_file() else ""
        result = subprocess.run([node, script, url, "--compare", *ids], cwd=ROOT, env={**browser_env, "MESH_BOOTSTRAP_TOKEN": tok2},
                                capture_output=True, timeout=75, creationflags=subprocess.CREATE_NO_WINDOW)
        check(result.returncode==0 and b"PASS three-mode comparison" in result.stdout,
              "Comparison check failed. "+result.stderr.decode("utf-8",errors="replace")[-1200:])
        print(result.stdout.decode("utf-8").strip(),flush=True)
        for mid in ids:
            detail = collect_phase_messages(recovered, recovered.get_mission(mid))
            check(detail["mission"]["status"]=="draft" and not detail["jobs"], "comparison dispatched work")
    print("EXE desktop PASS: duplicate launch, auto and manual tasks, failed handoff retry, restart")


if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit("Windows EXE check requires Windows")
    with TemporaryDirectory(prefix="mesh-ui-") as temp:
        run(Path(temp).resolve())
