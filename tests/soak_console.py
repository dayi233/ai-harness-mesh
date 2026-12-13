"""Exercise the source HTTP console on loopback with three simulated clients.

Uses disposable profiles, real SQLite, interactive dispatch, mock client replies and
a final reopen. No external model provider or desktop client is launched.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Thread
import time
from types import SimpleNamespace
from urllib.request import build_opener, ProxyHandler, Request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
AGENTS = ("codex", "dsh", "antigravity")


def check(ok, detail):
    if not ok:
        raise RuntimeError(detail)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def temporary_profiles(home):
    # Set all home and client roots before importing any application modules.
    for key in tuple(os.environ):
        if key.startswith("AI_BRIDGE_"):
            del os.environ[key]
    os.environ.update(
        USERPROFILE=str(home), HOME=str(home), LOCALAPPDATA=str(home/"local"), APPDATA=str(home/"roaming"),
        AI_BRIDGE_STATE_DIR=str(home/"state"), AI_BRIDGE_WORKSPACE_DIR=str(home/"work"),
        CODEX_HOME=str(home/"codex"), DSH_HOME=str(home/"dsh"), AGY_CONFIG_DIR=str(home/"agy"),
        AI_BRIDGE_DB=str(home/"mesh.db"),
    )
    for directory in ("state", "work", "codex", "dsh/profiles/web", "agy"):
        (home / directory).mkdir(parents=True)
    (home / "state/config.json").write_text(json.dumps({"codex_open_completed": False,
        "auto_sync_codex": False, "auto_sync_dsh": False, "auto_sync_antigravity": False}))
    (home / "dsh/profiles/web/cordis.patch.yml").write_text("# test\n")
    (home / "codex/config.toml").write_text("# test\n")


def exercise(home, options):
    temporary_profiles(home)
    from bridge_config import APP_VERSION, get_config
    from bridge_bus import BridgeBus
    from bridge_gui import BridgeGUIHandler, MeshHTTPServer
    from setup_bridge import install_antigravity_plugin, install_codex_integration, install_dsh_integration
    from acceptance_stress import verify_restart

    cfg = get_config()
    for k in ("db_path", "state_dir", "codex_home", "dsh_home", "agy_config_dir"):
        check(Path(cfg[k]).resolve().is_relative_to(home), "Test home must be isolated")
    bus = BridgeBus(str(home / "mesh.db"))
    BridgeGUIHandler.bus = bus
    BridgeGUIHandler.codex_worker = BridgeGUIHandler.cli_worker = SimpleNamespace(enabled=False)
    stats = dict(version=APP_VERSION, status="starting", cycles=0, replies=0, started_utc=now(),
                 retries=0, ignored_late_replies=0, max_cycle_seconds=0, max_gap_seconds=0, queries=0, checks=0, reopen_verified=False,
                 sources={name: sha256((ROOT / name).read_bytes()).hexdigest()
                          for name in ("bridge_gui.py", "bridge_bus.py", "bridge_missions.py", "mesh_directives.py")})
    begin = time.monotonic()
    records = []
    retried = set()

    def save():
        stats.update(heartbeat_utc=now(), elapsed_seconds=round(time.monotonic()-begin, 2))
        if options.report:
            target = options.report
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_suffix(".progress")
            temp.write_text(json.dumps(stats, indent=2), encoding="utf-8")
            temp.replace(target)

    def respond(tid, tag, agent, request, body):
        inbox = bus.fetch_inbox(agent, thread_id=tid, direct_only=True, available_only=True)
        check(len(inbox)==1 and inbox[0]["message_id"]==request and tag in inbox[0]["body"], "inbox")
        claim = bus.claim_delivery(agent, request)
        check(claim and bus.confirm_delivery(agent, request, claim), "claim")
        bus.upsert_live_stream(tid, agent, body=body, phase="streaming", in_reply_to=request)
        reply = bus.send_message(sender=agent, recipient="user", kind="reply", in_reply_to=request, body=body)
        bus.clear_live_stream(tid, agent)
        bus.finish_http_delivery(agent, request)
        check(reply["thread_id"]==tid, "reply")
        return reply["message_id"]

    with MeshHTTPServer(("127.0.0.1", 0), BridgeGUIHandler) as server, ThreadPoolExecutor(3) as pool:
        os.environ["AI_BRIDGE_PORT"] = str(server.server_port)
        for install in (install_codex_integration, install_antigravity_plugin, install_dsh_integration):
            check(install()["connected"], "profile installation failed")
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = "http://127.0.0.1:" + str(server.server_port)
        client = build_opener(ProxyHandler({}))

        def api(path, payload=None):
            request = Request(base+path, None if payload is None else json.dumps(payload).encode(),
                              headers={"Content-Type":"application/json",
                                       "X-Mesh-Session":BridgeGUIHandler.browser_token})
            with client.open(request, timeout=20) as response:
                data = json.load(response)
            stats["queries"] += 1
            check(data.get("ok", True), "request "+path)
            return data

        try:
            stats["status"] = "running"
            save()
            last = begin
            while True:
                start = time.monotonic()
                stats["max_gap_seconds"] = max(stats["max_gap_seconds"], round(start-last, 3))
                last = start
                n = stats["cycles"]+1
                tag = f"offline-{n:05d}"
                check(api("/api/health")["version"]==APP_VERSION, "health")
                if n % 5 == 1:
                    with client.open(base+"/", timeout=8) as page:
                        check("<html" in page.read().decode("utf-8").lower(), "home")
                    status = api("/api/overview?preflight=1")
                    check(all(status["plugin_checks"][a]["status"]=="ok" for a in AGENTS), "preflight")
                    check(set(AGENTS).issubset(a["agent_id"] for a in status["agents"]), "roster")
                folder = home / "work" / tag
                folder.mkdir()
                m = api("/api/missions", dict(title=tag, participants=list(AGENTS),
                    brief={"goal": f"{tag} compute {n}+3", "workdir": str(folder),
                           "mounts":[{"path":str(folder), "mode":"RO"}]}))["mission"]
                mid, tid = m["mission_id"], m["thread_id"]
                path = "/api/missions/"+mid
                for agent in AGENTS:
                    bus.set_peer_session(tid, agent, f"{tag}-{agent}", str(folder))
                for endpoint, phase, expected in (
                    ("propose", "proposal", "proposals_ready"), ("review", "review", "ready_to_approve")
                ):
                    api(path+"/"+endpoint, {"dispatch_mode":"interactive"})
                    jobs = [j for j in api(path)["jobs"] if j["phase"]==phase]
                    check(len(jobs)==3 and {j["agent"] for j in jobs}==set(AGENTS), phase+" jobs")
                    tasks = [pool.submit(respond, tid, tag, job["agent"], job["request_message_id"],
                                         f"{tag} {phase} {job['agent']} {n}+3={n+3}") for job in jobs]
                    for task in tasks:
                        task.result()
                    state = api(path)
                    check(state["mission"]["status"]==expected and len(state[phase+"s"])==3, phase)
                lead = AGENTS[n % len(AGENTS)]
                charter = api(path+"/approve", dict(lead=lead,
                    members=[{"agent":a,"role":"lead" if a==lead else "verify"} for a in AGENTS]))
                request_id = charter["charter_message"]["message_id"]
                if options.retry_every and n % options.retry_every == 0:
                    claim = bus.claim_delivery(lead, request_id)
                    check(claim and bus.fail_delivery(lead, request_id, claim, "simulated error"), "fail lead")
                    failed = api(path)
                    check(failed["handoff"]["failed"] and not failed["receipt_id"], "failure marked")
                    api(path+"/control", {"action":"retry-handoff","job_id":request_id})
                    bus.send_message(sender=lead, recipient="user", kind="reply", in_reply_to=request_id,
                                     body=tag+" delayed old result")
                    detail = api(path)
                    check(not detail["receipt_id"] and not detail["handoff"]["failed"], "late reply")
                    check(detail["handoff"]["message_id"]!=request_id, "replacement request")
                    request_id = detail["handoff"]["message_id"]
                    retried.add(mid)
                    stats.update(retries=len(retried), ignored_late_replies=len(retried))
                receipt = respond(tid, tag, lead, request_id, f"{tag} accepted {n+3}")
                check(api(path)["receipt_id"]==receipt, "receipt")
                result = api(path+"/control", {"action":"resolve","receipt":receipt})
                check(result["mission"]["status"]=="resolved", "acceptance")
                check(not api(path)["live_streams"], "unfinished stream")
                records.append((mid, tid, tag, lead, receipt))
                stats.update(cycles=n, replies=n*7)
                if n % 10 == 1 or start-begin >= options.seconds:
                    with bus._connect() as db:
                        check(db.execute("PRAGMA quick_check").fetchone()[0]=="ok", "database")
                        check(db.execute("SELECT count(*) FROM delivery_claims").fetchone()[0]==0, "claims")
                    stats["checks"] += 1
                stats["max_cycle_seconds"] = max(stats["max_cycle_seconds"], round(time.monotonic()-start, 3))
                save()
                if start - begin >= options.seconds:
                    break
                time.sleep(max(0, min(start+options.interval, begin+options.seconds)-time.monotonic()))
            verify_restart(home / "mesh.db", records, retried)
            stats.update(status="passed", reopen_verified=True)
        except BaseException as exc:
            stats.update(status="failed", error_type=type(exc).__name__)
            raise
        finally:
            server.shutdown()
            thread.join(timeout=3)
            save()
            print(json.dumps(stats), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=30)
    parser.add_argument("--interval", type=int, default=5)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--retry-every", type=int, default=0, help="Fail and manually retry every Nth lead handoff")
    args = parser.parse_args()
    if args.seconds < 0 or args.retry_every < 0 or args.interval < 1 or (args.report and args.report.suffix != ".json"):
        parser.error("Use nonnegative seconds, a positive interval and a .json report.")
    with tempfile.TemporaryDirectory(prefix="mesh-console-") as folder:
        exercise(Path(folder).resolve() / "测试 console", args)
