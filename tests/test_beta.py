"""Offline v1.1.4 regression tests. Never launch a real client."""
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from bridge_bus import BridgeBus
from bridge_gui import diagnostic_snapshot
from bridge_missions import (collect_phase_messages, recover_background_jobs,
                             retry_job, start_peer_reviews, start_proposals)


class BetaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bus = BridgeBus(db_path=str(Path(tmp.name) / "test.db"))
        self.m = self.bus.create_mission(title="private-title", brief={}, participants=["codex", "dsh"])
        self.mid = self.m["mission_id"]

    def reply(self, job, kind="reply"):
        self.bus.send_message(sender=job["agent"], recipient="user", kind=kind,
            thread_id=self.m["thread_id"], body="private-" + job["job_id"],
            in_reply_to=job["request_message_id"])

    def status(self):
        return collect_phase_messages(self.bus, self.m)["mission"]["status"]

    def test_phase_retries(self):
        for start, phase, ready in [(start_proposals, "proposal", "proposals_ready"),
                                    (start_peer_reviews, "review", "ready_to_approve")]:
            a, b = start(self.bus, self.mid)["jobs"]
            self.reply(a)
            mid = b["request_message_id"]
            self.assertTrue(self.bus.fail_delivery(b["agent"], mid,
                self.bus.claim_delivery(b["agent"], mid), "private-log"))
            self.assertEqual(self.status(), phase + "_failed")
            def attempt(_):
                try:
                    return retry_job(self.bus, self.mid, b["job_id"])
                except ValueError:
                    return None
            with ThreadPoolExecutor(2) as pool:
                self.assertEqual(sum(bool(r) for r in pool.map(attempt, range(2))), 1)
            jobs = [j for j in self.bus.list_jobs(self.mid) if j["phase"] == phase]
            self.assertEqual([j["status"] for j in jobs], ["completed","retried","awaiting_reply"])
            self.assertEqual(jobs[-1]["agent"], b["agent"])
            self.reply(jobs[-1])
            self.assertEqual(self.status(), ready)

    def test_background_recovery(self):
        with patch("bridge_missions.threading.Thread.start"):
            start_proposals(self.bus, self.mid, dispatch_mode="headless")
            job = self.bus.list_jobs(self.mid)[0]
            self.bus.update_job(job["job_id"], status="running")
            recover_background_jobs(self.bus)
            recover_background_jobs(self.bus)
            self.assertEqual(self.status(), "proposal_failed")
            retry_job(self.bus, self.mid, job["job_id"])
            self.assertEqual(self.bus.list_jobs(self.mid)[-1]["mode"], "headless")

    def test_manual_recovery(self):
        job = start_proposals(self.bus, self.mid)["jobs"][0]
        mid = job["request_message_id"]
        claim = self.bus.claim_delivery(job["agent"], mid)
        self.bus.confirm_delivery(job["agent"], mid, claim)
        with self.bus._connect() as conn:
            conn.execute("UPDATE messages SET read_at=0 WHERE message_id=?", (mid,))
        with self.assertRaises(ValueError):
            retry_job(self.bus, self.mid, job["job_id"])
        self.bus.release_delivery(mid, claim)
        retry_job(self.bus, self.mid, job["job_id"])
        self.reply(job, "proposal")
        self.assertFalse(collect_phase_messages(self.bus, self.m)["proposals"])

    def test_export(self):
        job = start_proposals(self.bus, self.mid)["jobs"][0]
        self.bus.update_job(job["job_id"], error="private-log WinError 5")
        data = diagnostic_snapshot(self.bus)
        self.assertEqual(data["winerror5_jobs"], 1)
        for val in ("private", self.mid, job["job_id"], str(Path.home())):
            self.assertNotIn(val, json.dumps(data))
