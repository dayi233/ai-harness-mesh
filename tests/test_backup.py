"""Migration and recovery checks only use disposable databases."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from bridge_bus import BridgeBus
from bridge_config import APP_VERSION
from mesh_backup import SCHEMA_REVISION, copy_database, inspect_database

ROOT = Path(__file__).resolve().parents[1]


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.db = self.root / "临时 #1 % 数据库.db"
        self.snapshot = self.root / "private backup.db"
        self.restored = self.root / "restore.db"
        self.bus = BridgeBus(str(self.db))
        self.m = self.bus.create_mission(title="Recovery sample", brief={"goal": "Use the sample"},
                                         participants=["codex", "dsh"])
        self.tid = self.m["thread_id"]
        self.bus.set_peer_session(self.tid, "codex", "sample-session", str(self.root))

    def cli(self, *args, code=0):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "bridge_cli.py"), *map(str, args)],
                                cwd=self.root, capture_output=True, timeout=25)
        self.assertEqual(result.returncode, code, result.stderr[-400:])
        return json.loads(result.stdout.decode("utf-8"))

    def test_live_wal_snapshot_excludes_uncommitted_changes_and_restores_exact_bytes(self):
        with closing(sqlite3.connect(self.db, timeout=2)) as writer:
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("UPDATE missions SET title='Committed'")
            writer.commit()
            writer.execute("UPDATE missions SET title='In flight'")
            self.assertGreater(Path(str(self.db) + "-wal").stat().st_size, 32)
            saved = copy_database(self.db, self.snapshot)
            self.assertEqual(writer.execute("SELECT title FROM missions").fetchone()[0], "In flight")
            writer.rollback()
        self.assertFalse(saved["activated"])
        self.assertEqual(saved["counts"]["missions"], 1)
        self.assertEqual(saved["sha256"], hashlib.sha256(self.snapshot.read_bytes()).hexdigest())
        self.assertFalse(Path(str(self.snapshot) + "-wal").exists())
        restored = copy_database(self.snapshot, self.restored, restore=True, expected_sha256=saved["sha256"])
        self.assertEqual(saved["sha256"], restored["sha256"])
        self.assertEqual(self.snapshot.read_bytes(), self.restored.read_bytes())
        fresh = BridgeBus(str(self.restored))
        self.assertEqual(fresh.get_mission(self.m["mission_id"])["title"], "Committed")
        self.assertEqual(fresh.get_peer_session(self.tid, "codex")["native_session_id"], "sample-session")
        self.assertEqual(len(fresh.list_jobs(self.m["mission_id"])), 0)
        self.assertEqual(inspect_database(self.db)["history"], inspect_database(self.restored)["history"])

    def test_cli_before_upgrade_makes_an_unchanged_legacy_copy(self):
        with closing(sqlite3.connect(self.db, isolation_level=None)) as db:
            db.executescript("DROP TABLE mesh_schema_history; DROP TABLE directive_effects; "
                             "DROP TABLE directive_batches;")
        info = self.cli("--db", self.db, "db-info")
        self.assertEqual((info["revision"], info["history"]), (0, []))
        self.assertNotIn("sample-session", json.dumps(info))
        saved = self.cli("--db", self.db, "db-backup", self.snapshot)
        self.assertEqual(saved["revision"], 0)
        failed = self.cli("db-restore", self.snapshot, self.restored, "--sha256", "0"*64, code=2)
        self.assertFalse(failed["ok"])
        self.assertFalse(self.restored.exists())
        result = self.cli("db-restore", self.snapshot, self.restored, "--sha256", saved["sha256"])
        self.assertFalse(result["activated"])
        for path in (self.db, self.snapshot, self.restored):
            self.assertEqual(inspect_database(path)["revision"], 0)
        for _ in range(2):
            fresh = BridgeBus(str(self.restored))
            self.assertEqual(fresh.get_mission(self.m["mission_id"])["title"], self.m["title"])
        after = inspect_database(self.restored)
        self.assertEqual(after["revision"], SCHEMA_REVISION)
        self.assertEqual(len(after["history"]), 1)
        self.assertEqual(after["history"][0]["origin"], "legacy")
        self.assertEqual(after["history"][0]["app_version"], APP_VERSION)
        self.assertEqual(after["counts"], info["counts"])
        self.assertEqual(inspect_database(self.db)["revision"], 0)

    def test_missing_unrelated_corrupt_and_inconsistent_sources_do_not_publish(self):
        missing = self.root / "absent.db"
        self.assertFalse(self.cli("--db", missing, "db-info", code=2)["ok"])
        self.assertFalse(missing.exists())
        other = self.root / "other.db"
        with closing(sqlite3.connect(other)) as db:
            db.execute("CREATE TABLE unrelated (sample int)")
        junk = self.root / "junk.db"
        junk.write_bytes(b"this is not a SQLite database" * 100)
        with closing(sqlite3.connect(self.db, isolation_level=None)) as db:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("UPDATE missions SET thread_id='missing-thread'")
        for path in (missing, other, junk, self.db):
            with self.subTest(source=path.name), self.assertRaises((OSError, sqlite3.Error, ValueError)):
                copy_database(path, self.snapshot)
            self.assertFalse(self.snapshot.exists())
            self.assertEqual(list(self.root.glob(".mesh-snapshot-*")), [])

    def test_no_clobber_on_collision_sidecars_and_interrupted_validation(self):
        self.snapshot.write_bytes(b"retain")
        for target in (self.db, self.snapshot):
            with self.assertRaises(FileExistsError):
                copy_database(self.db, target)
        self.assertEqual(self.snapshot.read_bytes(), b"retain")
        sidecar = Path(str(self.restored) + "-wal")
        sidecar.touch()
        with self.assertRaises(FileExistsError):
            copy_database(self.db, self.restored)
        sidecar.unlink()
        with self.assertRaises(ValueError):
            copy_database(self.db, sidecar)
        with patch("mesh_backup.inspect_database", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                copy_database(self.db, self.restored)
        self.assertFalse(self.restored.exists())
        self.assertEqual(list(self.root.glob(".mesh-snapshot-*")), [])
        copy_database(self.db, self.restored)
        Path(str(self.restored) + "-shm").touch()
        with self.assertRaises(ValueError):
            copy_database(self.restored, self.root/"unwanted.db", restore=True)
        self.assertFalse((self.root/"unwanted.db").exists())

    def test_future_schema_is_refused_without_creating_missing_tables(self):
        with closing(sqlite3.connect(self.db, isolation_level=None)) as db:
            db.execute("UPDATE mesh_schema_history SET revision=?", (SCHEMA_REVISION + 1,))
            db.execute("DROP TABLE directive_batches")
        with self.assertRaisesRegex(ValueError, "revision"):
            BridgeBus(str(self.db))
        with self.assertRaisesRegex(ValueError, "revision"):
            copy_database(self.db, self.snapshot)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='directive_batches'").fetchone())
        self.assertFalse(self.snapshot.exists())

    def test_failed_migration_rolls_back_all_schema_changes(self):
        with closing(sqlite3.connect(self.db, isolation_level=None)) as db:
            db.executescript("DROP TABLE mesh_schema_history; DROP TABLE directive_batches;")
        with patch("bridge_bus.BUILTIN_AGENTS", [("bad-row",)]), self.assertRaises(ValueError):
            BridgeBus(str(self.db))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE name IN "
                                        "('mesh_schema_history','directive_batches')").fetchall(), [])
        self.assertEqual(inspect_database(self.db)["revision"], 0)
        self.assertEqual(BridgeBus(str(self.db)).get_mission(self.m["mission_id"])["title"], self.m["title"])
