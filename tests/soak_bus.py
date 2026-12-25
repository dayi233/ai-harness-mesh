"""Real-time, offline SQLite endurance check. No agents or app listeners are launched."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
CLIENTS = ("codex", "antigravity", "dsh")


def require(ok, what):
    if not ok:
        raise RuntimeError(what)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def exchange(bus, tid, agent, iteration):
    body = f"check {iteration} {agent}"
    bus.touch_presence(agent, status="listening", active_thread_id=tid, note="soak")
    msg = bus.send_message(sender="user", recipient=agent, thread_id=tid, body=body)
    mid = msg["message_id"]
    claim = bus.claim_delivery(agent, mid)
    require(claim, "missing delivery claim")
    require(bus.claim_delivery(agent, mid) is None, "claim granted twice")
    require(bus.confirm_delivery(agent, mid, claim), "claim confirmation")
    bus.upsert_live_stream(tid, agent, body=body, phase="streaming", in_reply_to=mid)
    bus.send_message(sender=agent, recipient="user", thread_id=tid,
                     kind="reply", in_reply_to=mid, body="reply " + body)
    bus.clear_live_stream(tid, agent)
    bus.finish_http_delivery(agent, mid)
    reply = bus.find_reply(mid)
    require(reply and reply["body"] == "reply " + body and reply["thread_id"] == tid, "reply mismatch")


def exercise(root, seconds, interval, report):
    os.environ.update(AI_BRIDGE_STATE_DIR=str(root), AI_BRIDGE_WORKSPACE_DIR=str(root / "work"),
                      USERPROFILE=str(root), HOME=str(root), APPDATA=str(root / "roaming"),
                      LOCALAPPDATA=str(root / "local"), AI_BRIDGE_DB=str(root / "soak.db"))
    from bridge_bus import BridgeBus
    from bridge_config import APP_VERSION
    db = str(root / "soak.db")
    bus = BridgeBus(db_path=db)
    tid = bus.ensure_thread(thread_id="soak-offline", title="Synthetic exercise", created_by="user",
                            authorization_source="offline", production_writer="user")["thread_id"]
    for agent in CLIENTS:
        bus.set_peer_session(tid,agent,"test-" + agent,str(root))
    start = last = time.monotonic()
    stats = dict(version=APP_VERSION, started_utc=now(), cycles=0, status="running", replies=0,
                 max_cycle_seconds=0, max_gap_seconds=0, max_wal_bytes=0, integrity_checks=0,
                 bus_sha256=hashlib.sha256((ROOT / "bridge_bus.py").read_bytes()).hexdigest())

    def save():
        stats.update(heartbeat_utc=now(), elapsed_seconds=round(time.monotonic() - start, 2))
        data = json.dumps(stats, indent=2)
        if report:
            report.parent.mkdir(parents=True,exist_ok=True)
            tmp = report.with_suffix(".progress")
            tmp.write_text(data, encoding="utf-8")
            tmp.replace(report)

    try:
        with ThreadPoolExecutor(max_workers=len(CLIENTS)) as pool:
            while True:
                begin = time.monotonic()
                stats["max_gap_seconds"] = max(stats["max_gap_seconds"], round(begin - last, 3))
                last = begin
                n = stats["cycles"] + 1
                tasks = [pool.submit(exchange,bus,tid,a,n) for a in CLIENTS]
                for task in tasks:
                    task.result()
                stats.update(cycles=n, replies=n * len(CLIENTS))
                if n % 10 == 1 or begin - start >= seconds:
                    bus = BridgeBus(db_path=db)
                    with bus._connect() as conn:
                        require(conn.execute("PRAGMA quick_check").fetchone()[0]=="ok", "SQLite quick_check")
                        require(conn.execute("SELECT COUNT(*) FROM delivery_claims").fetchone()[0]==0, "claim residue")
                        count,distinct,upper = conn.execute("SELECT COUNT(*),count(distinct seq),MAX(seq) FROM messages").fetchone()
                        require(count == distinct == upper == n * 2 * len(CLIENTS), "sequence gap")
                    require(not bus.list_live_streams(tid), "orphaned stream")
                    for a in CLIENTS:
                        require(bus.get_peer_session(tid,a)["native_session_id"]=="test-"+a, "lost session")
                    wal_path = Path(str(db) + "-wal")
                    if wal_path.is_file():
                        wal_sz = wal_path.stat().st_size
                        stats["max_wal_bytes"] = max(stats["max_wal_bytes"], wal_sz)
                        require(wal_sz < 64 * 1024 * 1024, f"WAL grew unexpectedly: {wal_sz}")
                    stats["integrity_checks"] += 1
                stats["max_cycle_seconds"] = max(stats["max_cycle_seconds"], round(time.monotonic()-begin,3))
                save()
                if begin - start >= seconds:
                    break
                time.sleep(max(0,min(start+seconds,begin+interval)-time.monotonic()))
        stats["status"]="passed"
    except BaseException as exc:
        stats.update(status="failed", error_type=type(exc).__name__)
        raise
    finally:
        save()
        print(json.dumps(stats), flush=True)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--interval", type=int, default=10)
    parser.add_argument("--report", type=Path)
    opts=parser.parse_args()
    if opts.seconds < 0 or opts.interval < 1 or (opts.report and opts.report.suffix != ".json"):
        parser.error("Use nonnegative seconds, positive interval, and an optional .json report.")
    with TemporaryDirectory(prefix="mesh-offline-soak-") as tmp:
        exercise(Path(tmp),opts.seconds,opts.interval,opts.report)
