"""v2.0 Schema migration, SAVEPOINT transaction, concurrency, and crash recovery tests."""
from __future__ import annotations

import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app_launcher import _has_inflight_work
from bridge_bus import BridgeBus
from bridge_config import APP_VERSION
from bridge_missions import recover_background_jobs
from mesh_backup import SCHEMA_REVISION, inspect_database
from mesh_directives import member_dispatch


class V2MigrationsAndRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="mesh-v2-mig-")
        self.root = Path(self._tmp.name)
        self.db = self.root / "v2.db"
        self.bus = BridgeBus(str(self.db))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_v1_to_v2_upgrade_records_history_and_creates_v2_tables(self) -> None:
        m = self.bus.create_mission(title="Legacy v1 task", brief={"goal": "Verify upgrade"}, participants=["codex", "dsh"])
        with closing(sqlite3.connect(self.db, isolation_level=None)) as conn:
            conn.executescript(
                "DROP TABLE adapter_capabilities; DROP TABLE cancel_requests; "
                "DROP TABLE mission_stages; DROP TABLE subtasks; "
                "DELETE FROM mesh_schema_history; "
                "INSERT INTO mesh_schema_history(revision, app_version, applied_at, origin) "
                "VALUES(1, '1.8.3', 1700000000.0, 'new');"
            )
        before = inspect_database(self.db)
        self.assertEqual(before["revision"], 1)
        self.assertEqual(len(before["history"]), 1)

        upgraded_bus = BridgeBus(str(self.db))
        after = inspect_database(self.db)
        self.assertEqual(after["revision"], SCHEMA_REVISION)
        self.assertEqual(SCHEMA_REVISION, 2)
        self.assertEqual([h["revision"] for h in after["history"]], [1, 2])
        self.assertEqual(after["history"][-1]["origin"], "upgrade")
        self.assertEqual(after["history"][-1]["app_version"], APP_VERSION)
        self.assertEqual(upgraded_bus.get_mission(m["mission_id"])["title"], "Legacy v1 task")

    def test_nested_transaction_uses_savepoint_rollback(self) -> None:
        with self.bus.transaction() as outer_conn:
            outer_conn.execute(
                "INSERT INTO agents (agent_id, display_name, color, transport, default_role, enabled, created_at) "
                "VALUES ('outer_ok', 'Outer OK', '#112233', 'mcp_stdio', 'role', 1, ?)",
                (time.time(),),
            )
            try:
                with self.bus.transaction() as inner_conn:
                    inner_conn.execute(
                        "INSERT INTO agents (agent_id, display_name, color, transport, default_role, enabled, created_at) "
                        "VALUES ('inner_fail', 'Inner Fail', '#445566', 'mcp_stdio', 'role', 1, ?)",
                        (time.time(),),
                    )
                    raise RuntimeError("boom inside nested savepoint")
            except RuntimeError:
                pass
        ids = {a["agent_id"] for a in self.bus.list_agents(include_disabled=True)}
        self.assertIn("outer_ok", ids)
        self.assertNotIn("inner_fail", ids)

    def test_list_live_streams_is_pure_read_and_prune_cleans_stale(self) -> None:
        m = self.bus.create_mission(title="Streams", brief={"goal": "Check pure read"}, participants=["codex"])
        tid = m["thread_id"]
        self.bus.upsert_live_stream(tid, "codex", body="hello", mode="replace")
        with self.bus._connect() as conn:
            conn.execute("UPDATE live_streams SET updated_at = ? WHERE thread_id = ?", (time.time() - 500, tid))
        self.assertEqual(self.bus.list_live_streams(tid), [])
        # Row is still in table because list_live_streams did not perform a write
        with self.bus._connect() as conn:
            raw_count = conn.execute("SELECT COUNT(*) FROM live_streams WHERE thread_id = ?", (tid,)).fetchone()[0]
        self.assertEqual(raw_count, 1)
        removed = self.bus.prune_stale_live_streams()
        self.assertEqual(removed, 1)

    def test_recover_background_jobs_reconciles_orphan_receipts_and_expired_claims(self) -> None:
        m = self.bus.create_mission(title="Crash", brief={"goal": "Recover receipts"}, participants=["codex"])
        tid = m["thread_id"]
        req = self.bus.send_message(sender="user", recipient="codex", kind="task_request", thread_id=tid, body="Run")
        self.bus.save_delegation_receipt({
            "request_id": "req_orphan_1",
            "thread_id": tid,
            "message_id": req["message_id"],
            "reply_message_id": None,
            "sender": "user",
            "target_harness": "codex",
            "native_session_id": None,
            "permission_mode": "read-only",
            "authorization_source": "test",
            "input_fingerprint": "abc",
            "hop_depth": 1,
            "status": "running",
            "created_at": time.time() - 60,
        })
        with self.bus._connect() as conn:
            conn.execute(
                "INSERT INTO delivery_claims (message_id, agent_id, claim_id, expires_at) VALUES (?, 'codex', 'clm1', ?)",
                (req["message_id"], time.time() - 10),
            )
        summary = recover_background_jobs(self.bus)
        self.assertEqual(summary["reconciled_receipts"], 1)
        self.assertEqual(summary["expired_claims_purged"], 1)
        self.assertEqual(self.bus.get_message(req["message_id"])["delivery_status"], "read")
        rec = self.bus.list_receipts(tid)[0]
        self.assertEqual(rec["status"], "failed")

    def test_unpause_does_not_launch_stale_phase_headless_job(self) -> None:
        m = self.bus.create_mission(title="Phase Guard", brief={"goal": "No stale launch"}, participants=["codex", "dsh"])
        mid, tid = m["mission_id"], m["thread_id"]
        self.bus.update_mission(mid, status="reviewing")
        # Create a stale queued proposal job while mission is already in 'reviewing'
        self.bus.create_job(mid, "proposal", "codex", mode="headless", timeout_sec=60)
        with self.bus._connect() as conn:
            conn.execute("INSERT INTO member_holds VALUES (?, 'codex', ?)", (tid, time.time()))
        with patch("threading.Thread") as mock_thread:
            res = member_dispatch(self.bus, mid, {
                "team": ["codex", "dsh"],
                "previous": ["codex"],
                "member": "codex",
                "paused": False,
            })
            self.assertTrue(res["ok"])
            mock_thread.assert_not_called()

    def test_has_inflight_work_honors_auto_advance_missions(self) -> None:
        m = self.bus.create_mission(title="Auto", brief={"goal": "Drain auto advance"}, participants=["codex"])
        mid = m["mission_id"]
        self.assertFalse(_has_inflight_work(self.bus))
        self.bus.update_mission(mid, status="proposals_ready")
        self.bus.save_mission_policy(mid, auto_advance=True)
        self.assertTrue(_has_inflight_work(self.bus))

    def test_restored_v2_db_reenables_wal_mode_on_startup(self) -> None:
        from mesh_backup import copy_database

        snap = self.root / "snap.db"
        restored = self.root / "restored.db"
        copy_database(self.db, snap)
        copy_database(snap, restored, restore=True)
        with closing(sqlite3.connect(restored)) as conn:
            self.assertEqual(str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower(), "delete")
        bus2 = BridgeBus(str(restored))
        with bus2._connect() as conn:
            self.assertEqual(str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower(), "wal")


if __name__ == "__main__":
    unittest.main()
