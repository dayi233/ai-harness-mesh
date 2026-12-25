"""Create sample data using trusted earlier source trees and rehearse upgrade and rollback.

Pass one or more trusted local source directories as arguments. This test executes
their Python code and uses temporary profiles, without starting any adapters.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from soak_console import ROOT, check, temporary_profiles


SEED = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from bridge_bus import BridgeBus
from bridge_config import APP_VERSION
db = Path(sys.argv[2])
bus = BridgeBus(str(db))
m = bus.create_mission(title="STM32 migration", brief={"goal": "Review the synthetic sample"},
                       participants=["codex", "dsh"])
mid, tid = m["mission_id"], m["thread_id"]
bus.set_peer_session(tid, "dsh", "old-session", str(db.parent))
path = db.parent / "external.txt"
path.write_text("synthetic attachment", encoding="utf-8")
request = bus.send_message(sender="user", recipient="dsh", thread_id=tid, kind="question",
                           body="Compute the period", evidence=[{"path": str(path), "type": "file"}])
reply = bus.send_message(sender="dsh", recipient="user", in_reply_to=request["message_id"],
                         kind="reply", body="One millisecond")
job = bus.create_job(mid, "proposal", "dsh")
bus.update_job(job, status="completed", request_message_id=request["message_id"],
               reply_message_id=reply["message_id"])
print(json.dumps(dict(version=APP_VERSION, mid=mid, tid=tid, request=request["message_id"],
                      reply=reply["message_id"], job=job)))
"""

READ = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from bridge_bus import BridgeBus
from bridge_config import APP_VERSION
bus = BridgeBus(sys.argv[2])
ids = json.loads(sys.argv[3])
m = bus.get_mission(ids["mid"])
request = bus.get_message(ids["request"])
reply = bus.get_message(ids["reply"])
session = bus.get_peer_session(ids["tid"], "dsh")
jobs = bus.list_jobs(ids["mid"])
evidence = Path(request["evidence"][0]["path"]).read_text(encoding="utf-8")
print(json.dumps(dict(version=APP_VERSION, title=m["title"], tid=m["thread_id"], status=m["status"],
                      session=session["native_session_id"], count=len(jobs), job=jobs[0]["job_id"],
                      reply_job=jobs[0]["reply_message_id"], job_status=jobs[0]["status"],
                      text=reply["body"], parent=reply["in_reply_to"], evidence=evidence)))
"""


def invoke(command, *args):
    result = subprocess.run([*command, *map(str, args)], cwd=ROOT, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=90, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    check(result.returncode == 0, (result.stderr or result.stdout)[-1200:].decode("utf-8", "replace"))
    return json.loads(result.stdout.decode("utf-8"))


def run(old: Path, folder: Path, cli: list[str]):
    check((old / "bridge_bus.py").is_file(), "Expected a trusted source tree with bridge_bus.py")
    olddb = folder / "original.db"
    snap = folder / "private.db"
    newdb = folder / "upgrade.db"
    back = folder / "rollback.db"
    runner = [sys.executable, "-B", "-X", "utf8", "-I", "-c"]
    ids = invoke(runner, SEED, old, olddb)
    original = hashlib.sha256(olddb.read_bytes()).hexdigest()
    info = invoke(cli, "--db", olddb, "db-info")
    saved = invoke(cli, "--db", olddb, "db-backup", snap)
    check(saved["counts"] == info["counts"], "Snapshot count mismatch")
    records = []
    for directory, path in ((ROOT, newdb), (old, back)):
        restored = invoke(cli, "db-restore", snap, path, "--sha256", saved["sha256"])
        check(restored["sha256"] == saved["sha256"] and not restored["activated"], "Restore changed bytes")
        check(snap.read_bytes() == path.read_bytes(), "Snapshot and restored copy differ")
        record = invoke(runner, READ, directory, path, json.dumps(ids))
        check(record == invoke(runner, READ, directory, path, json.dumps(ids)), "Second open changed records")
        records.append(record)
    upgraded = invoke(cli, "--db", newdb, "db-info")
    check(upgraded["counts"] == info["counts"] and upgraded["revision"] >= max(1, info["revision"]), "Migration mismatch")
    expected_history_len = 1 if info["revision"] in (0, upgraded["revision"]) else len(info["history"]) + 1
    check(len(upgraded["history"]) == expected_history_len, f"Unexpected schema migration count: {upgraded['history']}")
    check(records[1]["version"] == ids["version"], "Wrong rollback version")
    for record in records:
        check({k:v for k,v in record.items() if k != "version"} == dict(
            title="STM32 migration", tid=ids["tid"], status="draft", session="old-session", count=1,
            job=ids["job"], reply_job=ids["reply"], job_status="completed", text="One millisecond",
            parent=ids["request"], evidence="synthetic attachment"), "Mission or evidence did not survive")
    check(hashlib.sha256(olddb.read_bytes()).hexdigest() == original, "Old file changed")
    check(hashlib.sha256(snap.read_bytes()).hexdigest() == saved["sha256"], "Snapshot changed")
    return dict(ok=True, source=ids["version"], target=records[0]["version"], rollback=records[1]["version"],
                revision=[info["revision"], upgraded["revision"]], counts=info["counts"],
                original_unchanged=True, identical_restore=True, external_reference_verified=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", nargs="+", type=Path)
    parser.add_argument("--exe", type=Path, help="Use this built Windows EXE for all snapshot commands")
    args = parser.parse_args()
    command = ([str(args.exe.resolve()), "--cli"] if args.exe else
               [sys.executable, "-B", "-X", "utf8", str(ROOT / "bridge_cli.py")])
    with TemporaryDirectory(prefix="mesh-upgrade-") as temp:
        root = Path(temp).resolve()
        temporary_profiles(root / "profile")
        for index, old in enumerate(args.old):
            trial = root / f"sample {index}"
            trial.mkdir()
            print(json.dumps(run(old.resolve(), trial, command)), flush=True)
