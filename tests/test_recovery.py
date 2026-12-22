"""Unit tests for 1.5.2 error taxonomy, timing breakdown, safe recovery, and write verification."""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from bridge_bus import BridgeBus
from bridge_missions import collect_phase_messages, mission_control, recover_background_jobs, retry_job, start_proposals
import mesh_readiness
import mesh_recovery as recovery
from unittest.mock import patch


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.bus = BridgeBus(db_path=str(self.root / "recovery.db"))

    def test_no_delivery_without_a_file_and_complete_read_only_baseline(self):
        ro = self.root / "reference"
        rw = self.root / "project"
        ro.mkdir()
        rw.mkdir()
        file = rw / "answer.txt"
        file.write_text("38", encoding="utf-8")
        snapshot = {str(ro.resolve()): recovery.snapshot_directory(ro)}
        def check(files, baseline):
            return recovery.verify_write_delivery(ro_roots=[ro], rw_roots=[rw],
                                                   expected_files=files, ro_snapshots=baseline)
        self.assertFalse(check([], snapshot)["ok"])
        self.assertFalse(check([str(file)], {})["ro_complete"])
        self.assertFalse(check([dict(path=str(file), exact="47")], snapshot)["ok"])
        self.assertTrue(check([dict(path=str(file), exact="38")], snapshot)["ok"])
        with patch.object(recovery, "snapshot_directory", side_effect=ValueError("incomplete")):
            self.assertFalse(check([str(file)], snapshot)["ok"])
        ro.rmdir()
        self.assertFalse(check([str(file)], snapshot)["ok"])

    def test_final_reply_after_failure_prevents_another_delivery(self):
        m = self.bus.create_mission(title="Reconcile", brief={"goal":"Compute"}, participants=["dsh"])
        mid = m["mission_id"]
        start_proposals(self.bus, mid)
        job = self.bus.list_jobs(mid)[0]
        key = job["request_message_id"]
        claim = self.bus.claim_delivery("dsh", key)
        self.assertTrue(self.bus.fail_delivery("dsh", key, claim, "temporary failure"))
        collect_phase_messages(self.bus, self.bus.get_mission(mid))
        self.assertEqual(self.bus.list_jobs(mid)[0]["status"], "failed")
        self.bus.send_message(sender="dsh", recipient="user", thread_id=m["thread_id"],
                              kind="reply", body="38", in_reply_to=key)
        with self.assertRaisesRegex(ValueError, "已有回复"):
            retry_job(self.bus, mid, job["job_id"])
        collect_phase_messages(self.bus, self.bus.get_mission(mid))
        self.assertEqual([j["status"] for j in self.bus.list_jobs(mid)], ["completed"])
        self.assertEqual(self.bus.get_mission(mid)["status"], "proposals_ready")
        self.assertEqual(self.bus.fetch_inbox("dsh", thread_id=m["thread_id"], direct_only=True), [])

    def test_error_classification_taxonomy(self):
        cases = [
            ("Individual quota reached", "quota_exhausted", False),
            ("HTTP 429 rate limit exceeded", "rate_limited", True),
            ("原 Codex 会话仍被占用，已停止自动重试", "session_busy", True),
            ("PermissionError: [WinError 5] Access is denied", "write_denied", False),
            ("HTTP 403 access denied forbidden", "awaiting_auth", False),
            ("HTTP 401 permission denied", "awaiting_auth", False),
            ("Awaiting approval from host", "awaiting_auth", False),
            ("反重力本轮发生过错误，宿主仍在运行。", "host_retrying", False),
            ("not retrying after fatal error", "unknown", True),
            ("did not time out and not 429", "unknown", True),
            ("unexpected EOF while streaming", "network_interrupted", True),
            ("后台进程已中断，请核对原客户端后重试", "host_exited", True),
            ("Antigravity 已空闲 60 秒，未收到本轮最终回复", "timeout_no_progress", True),
        ]
        for text, expected_code, expected_retry in cases:
            with self.subTest(text=text):
                info = recovery.classify_error(text)
                self.assertEqual(info["code"], expected_code)
                self.assertEqual(info["retryable"], expected_retry)
                self.assertTrue(info["label"])
                self.assertTrue(info["recommended_action"])

    def test_timing_breakdown_separates_queue_first_response_stall_and_total(self):
        now = 1000.0
        job = {"job_id": "job_1", "status": "awaiting_reply", "started_at": 900.0, "updated_at": 910.0, "timeout_sec": 180}
        req = {"created_at": 900.0, "read_at": 920.0}
        stream = {"started_at": 950.0, "updated_at": 980.0, "body": "partial", "status_note": "streaming"}
        timing = recovery.compute_job_timing(job, req_msg=req, live_stream=stream, now=now)
        self.assertEqual(timing["queue_seconds"], 20.0)
        self.assertEqual(timing["first_response_seconds"], 30.0)
        self.assertEqual(timing["stall_seconds"], 20.0)
        self.assertEqual(timing["total_seconds"], 100.0)
        self.assertEqual(timing["progress_state"], "streaming")

    def test_recovery_inspection_blocks_inflight_and_isolates_late_replies(self):
        m = self.bus.create_mission(title="recovery", brief={}, participants=["codex", "dsh"])
        a, b = start_proposals(self.bus, m["mission_id"])["jobs"]

        # Claim codex -> in_flight_do_not_retry
        claim_a = self.bus.claim_delivery("codex", a["request_message_id"])
        # Fail dsh -> confirmed_failed
        claim_b = self.bus.claim_delivery("dsh", b["request_message_id"])
        self.bus.fail_delivery("dsh", b["request_message_id"], claim_b, "host offline")
        collect_phase_messages(self.bus, m)

        report = recovery.inspect_mission_recovery(self.bus, m["mission_id"])
        by_agent = {j["agent"]: j for j in report["jobs"]}
        self.assertEqual(by_agent["codex"]["decision"], "in_flight_do_not_retry")
        self.assertFalse(by_agent["codex"]["can_retry"])
        self.assertEqual(by_agent["dsh"]["decision"], "confirmed_failed")
        self.assertTrue(by_agent["dsh"]["can_retry"])
        self.assertEqual(by_agent["dsh"]["error_classification"]["code"], "network_interrupted")

        # Retry dsh, then simulate late reply to old failed request
        retry_job(self.bus, m["mission_id"], b["job_id"])
        self.bus.send_message(
            sender="dsh", recipient="user", kind="reply",
            in_reply_to=b["request_message_id"], thread_id=m["thread_id"],
            body="stale late reply",
        )
        report2 = recovery.inspect_mission_recovery(self.bus, m["mission_id"])
        self.assertEqual(len(report2["superseded_late_replies"]), 1)
        self.assertEqual(report2["superseded_late_replies"][0]["in_reply_to"], b["request_message_id"])
        # Ensure stale reply never enters proposals
        self.assertEqual(collect_phase_messages(self.bus, m)["proposals"], [])
        self.bus.release_delivery(a["request_message_id"], claim_a)

    def test_stop_semantics_distinguishes_dispatch_stop_from_host_stop(self):
        cancel_sem = recovery.stop_semantics("cancel")
        self.assertTrue(cancel_sem["dispatch_stopped"])
        self.assertFalse(cancel_sem["host_stop_confirmed"])
        self.assertIn("计费", cancel_sem["billing_warning"])

        resolve_sem = recovery.stop_semantics("resolve")
        self.assertTrue(resolve_sem["host_stop_confirmed"])

    def test_write_delivery_verification_and_redacted_evidence(self):
        ro_dir = self.root / "ro_only"
        rw_dir = self.root / "rw_zone"
        ro_dir.mkdir()
        rw_dir.mkdir()
        (ro_dir / "keep.txt").write_text("original", encoding="utf-8")
        ro_snap = {str(ro_dir.resolve()): recovery.snapshot_directory(ro_dir)}

        # Case 1: Host denied write (WinError 5), file not created -> read_only + redacted evidence
        denied = recovery.verify_write_delivery(
            ro_roots=[ro_dir],
            rw_roots=[rw_dir],
            expected_files=[{"path": rw_dir / "receipt.txt", "contains": "OK"}],
            ro_snapshots=ro_snap,
            failure_text="WinError 5 Access is denied at C:\\Users\\secret\\rw_zone",
        )
        self.assertFalse(denied["ok"])
        self.assertTrue(denied["host_write_denied"])
        self.assertEqual(denied["recommended_capability"], "read_only")
        ev_json = json.dumps(denied["exportable_evidence"])
        self.assertNotIn("secret", ev_json)
        self.assertEqual(denied["exportable_evidence"]["error_code"], "write_denied")

        # Case 2: Valid write in RW, RO untouched -> passes
        (rw_dir / "receipt.txt").write_text("Verified OK", encoding="utf-8")
        passed = recovery.verify_write_delivery(
            ro_roots=[ro_dir],
            rw_roots=[rw_dir],
            expected_files=[{"path": rw_dir / "receipt.txt", "contains": "OK"}],
            ro_snapshots=ro_snap,
        )
        self.assertTrue(passed["ok"])
        self.assertEqual(passed["ro_violations"], 0)
        self.assertEqual(passed["recommended_capability"], "verified_write")

        # Case 3: Unauthorized mutation in RO -> fails with ro_violations > 0
        (ro_dir / "keep.txt").write_text("tampered", encoding="utf-8")
        tampered = recovery.verify_write_delivery(
            ro_roots=[ro_dir],
            rw_roots=[rw_dir],
            expected_files=[{"path": rw_dir / "receipt.txt", "contains": "OK"}],
            ro_snapshots=ro_snap,
        )
        self.assertFalse(tampered["ok"])
        self.assertEqual(tampered["ro_violations"], 1)

    def test_restart_reconciliation_and_real_sync_only_in_mission_layers(self):
        m = self.bus.create_mission(title="restart test", brief={"goal": "check"}, participants=["antigravity", "dsh"])
        a, b = start_proposals(self.bus, m["mission_id"])["jobs"]
        # Simulate Antigravity sync_only propagated into mission detail layers (not fake empty readiness!)
        self.bus.touch_presence("antigravity", status="listening", note="agy-sidecar-streaming")
        with patch.object(mesh_readiness, "plugin_preflight", return_value={"antigravity": {"status": "ok", "detail": "ok"}, "dsh": {"status": "ok", "detail": "ok"}}), \
             patch.object(mesh_readiness, "agy_dispatch_enabled", return_value=False), \
             patch.object(mesh_readiness, "agent_auto_sync_enabled", return_value=True):
            detail = collect_phase_messages(self.bus, m)
        agy_job = next(j for j in detail["jobs"] if j["agent"] == "antigravity")
        self.assertEqual(agy_job["layers"]["readiness"]["state"], "sync_only")
        self.assertIn("仅同步", agy_job["layers"]["last_progress"])

        # Reply arrives for dsh while console is down; antigravity stays read & stalled (ambiguous)
        self.bus.send_message(
            sender="dsh", recipient="user", kind="reply",
            in_reply_to=b["request_message_id"], thread_id=m["thread_id"], body="dsh reply",
        )
        claim = self.bus.claim_delivery("antigravity", a["request_message_id"])
        self.bus.confirm_delivery("antigravity", a["request_message_id"], claim)
        self.bus.release_delivery(a["request_message_id"], claim)
        with self.bus._connect() as conn:
            conn.execute("UPDATE messages SET read_at=0 WHERE message_id=?", (a["request_message_id"],))

        rec = recover_background_jobs(self.bus)
        self.assertEqual(rec["reconciled_replies"], 1)
        self.assertEqual(rec["ambiguous_left"], 1)

        # Stalled ambiguous job requires explicit confirmation when confirm_ambiguous=False
        with self.assertRaisesRegex(ValueError, "执行状态不明"):
            retry_job(self.bus, m["mission_id"], a["job_id"], confirm_ambiguous=False)


if __name__ == "__main__":
    unittest.main()
