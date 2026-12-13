"""Offline acceptance of concurrent synthetic missions, not model quality or native clients.

Run python tests/acceptance_stress.py --rounds 20 --concurrency 5.
Each round is a mission. All batches share one temporary database.
"""
import argparse
import json
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge_bus import BridgeBus
from bridge_missions import (approve_charter, collect_phase_messages, mission_control,
                             recover_background_jobs, start_peer_reviews, start_proposals)

AGENTS = ("codex", "antigravity", "dsh")


def check(valid, detail):
    if not valid:
        raise AssertionError(detail)


def process(bus, number, barrier, directory):
    tag = f"sample-{number:06d}"
    folder = directory / tag
    folder.mkdir()
    m = bus.create_mission(title=tag, participants=list(AGENTS),
                           brief={"goal": f"{tag} compute {number}+3", "workdir": str(folder)})
    mid, tid = m["mission_id"], m["thread_id"]
    lead = AGENTS[number % len(AGENTS)]
    for agent in AGENTS:
        bus.set_peer_session(tid, agent, f"{tag}-{agent}", str(folder))

    def respond(agent, request, body):
        inbox = bus.fetch_inbox(agent, thread_id=tid, direct_only=True, available_only=True)
        check([row["message_id"] for row in inbox] == [request], f"{tag} {agent} misrouted")
        check(tag in inbox[0]["body"], f"{tag} wrong request")
        claim = bus.claim_delivery(agent, request)
        check(claim and bus.confirm_delivery(agent, request, claim), f"{tag} delivery")
        reply = bus.send_message(sender=agent, recipient="user", kind="reply",
                                 in_reply_to=request, body=body)
        bus.finish_http_delivery(agent, request)
        check(reply["thread_id"] == tid, f"{tag} wrong reply thread")
        return reply["message_id"]

    for start, phase, status in ((start_proposals, "proposal", "proposals_ready"),
                                 (start_peer_reviews, "review", "ready_to_approve")):
        barrier.wait()
        start(bus, mid)
        jobs = [j for j in bus.list_jobs(mid) if j["phase"] == phase]
        check(len(jobs) == 3 and {j["agent"] for j in jobs} == set(AGENTS), f"{tag} {phase} roster")
        barrier.wait()  # All threads have queued work for the very same three agents.
        for job in jobs:
            agent = job["agent"]
            answer = f"{number}+3={number+3}" if phase == "proposal" else f"{number+3}-3={number}"
            respond(agent, job["request_message_id"], f"{tag} {phase} {agent} {answer}")
        state = collect_phase_messages(bus, m)
        check(state["mission"]["status"] == status, f"{tag} {phase} failed to advance")
        check(len(state[phase + "s"]) == 3, f"{tag} {phase} result count")

    charter = approve_charter(bus, mid, lead=lead, members=[
        {"agent": agent, "role": "lead" if agent == lead else "verify"} for agent in AGENTS])
    receipt = respond(lead, charter["charter_message"]["message_id"], f"{tag} accepted {number+3}")
    state = mission_control(bus, mid, "resolve", receipt=receipt)
    check(state["mission"]["status"] == "resolved", f"{tag} resolution")
    return mid, tid, tag, lead, receipt


def verify_restart(path, records, retried=()):
    # Reopen all bus storage and run the same recovery hook as a fresh launcher.
    bus = BridgeBus(str(path))
    recover_background_jobs(bus)
    check(len(bus.list_missions(limit=len(records)+1)) == len(records), "unexpected mission count")
    check(len({r[1] for r in records}) == len(records), "thread reused")
    for mid, tid, tag, lead, receipt in records:
        data = collect_phase_messages(bus, bus.get_mission(mid))
        m = data["mission"]
        check((m["status"], m["thread_id"], m["lead"]) == ("resolved", tid, lead), f"{tag} after restart")
        check(data["receipt_id"] == receipt, f"{tag} wrong receipt")
        check(len(data["jobs"]) == 6, f"{tag} wrong job count")
        messages = {row["message_id"]:row for row in data["messages"]}
        handoffs = [r["message_id"] for r in data["messages"] if r["kind"]=="handoff"]
        check(len(handoffs)==1+int(mid in retried), f"{tag} handoff count")
        check(messages[receipt]["in_reply_to"]==handoffs[-1], f"{tag} stale receipt")
        if mid in retried:
            check(bus.find_delivery_failure(handoffs[0], lead), f"{tag} missing failure")
            check(not bus.find_delivery_failure(handoffs[-1], lead), f"{tag} failed retry")
        check(messages[receipt]["body"].startswith(tag+" accepted "), f"{tag} wrong result")
        for job in data["jobs"]:
            reply = messages[job["reply_message_id"]]
            check(job["status"] == "completed" and reply["in_reply_to"] == job["request_message_id"]
                  and reply["body"].startswith(f"{tag} {job['phase']} {job['agent']} "),
                  f"{tag} lost or crossed reply")
        for agent in AGENTS:
            bound = bus.get_peer_session(tid, agent)
            check(bound["native_session_id"] == f"{tag}-{agent}" and Path(bound["workdir"]).name == tag,
                  f"{tag} crossed session")
    for agent in AGENTS:
        check(not bus.fetch_inbox(agent, direct_only=True), f"{agent} unclaimed requests")


def run(rounds=20, concurrency=5):
    if rounds < 1 or concurrency < 1:
        raise ValueError("rounds and concurrency must be positive")
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="mesh-stress-") as root:
        path = Path(root) / "shared.db"
        bus = BridgeBus(str(path))
        records = []
        with patch("bridge_missions._is_auto_stream_agent", return_value=True), \
                ThreadPoolExecutor(max_workers=min(rounds, concurrency)) as pool:
            for first in range(0, rounds, concurrency):
                batch = range(first, min(first+concurrency, rounds))
                barrier = threading.Barrier(len(batch), timeout=45)
                futures = [pool.submit(process, bus, i, barrier, path.parent) for i in batch]
                records.extend(f.result() for f in futures)
        verify_restart(path, records)
    return {"ok": True, "mode": "offline", "rounds": rounds, "concurrency": min(rounds, concurrency),
            "resolved": len(records), "jobs": rounds*6, "sessions": rounds*3,
            "reopen_verified": True, "elapsed_seconds": round(time.monotonic()-start, 3)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=20, help="total number of missions")
    parser.add_argument("--concurrency", type=int, default=5, help="maximum simultaneous missions")
    args = parser.parse_args()
    print(json.dumps(run(args.rounds, args.concurrency)))
