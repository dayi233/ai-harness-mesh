"""Exercise dispatch decisions without launching Codex or opening the desktop."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from bridge_bus import BridgeBus
from bridge_missions import start_proposals, start_peer_reviews
import codex_appserver_bridge as bridge


class CodexReliabilityTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bus = BridgeBus(str(self.root / "codex.db"))
        with patch.object(bridge.CodexAppServerBridge, "_load_enabled_default", return_value=False):
            self.worker = bridge.CodexAppServerBridge(str(self.bus.db_path))
        self.worker._enabled = True
        self.worker._sync_human_guidance_once = Mock()

    def test_busy_budget_fails_without_starting_a_new_session(self):
        msg = self.bus.send_message(sender="user", recipient="codex", body="Test")
        tid, mid = msg["thread_id"], msg["message_id"]
        self.bus.set_peer_session(tid, "codex", "unchanged", str(self.root))
        self.worker._dispatch_message = Mock(side_effect=bridge.CodexSessionBusyError())
        with patch.object(bridge, "BUSY_RETRY_LIMIT", 2):
            for _ in range(2):
                self.worker.poll_once(self.bus)
                self.assertEqual(self.bus.list_live_streams(tid)[0]["phase"], "waiting")
                with self.bus._connect() as conn:
                    conn.execute("UPDATE delivery_claims SET expires_at=0 WHERE message_id=?", (mid,))
            self.worker.poll_once(self.bus)
            self.worker.poll_once(self.bus)
        self.assertEqual(self.worker._dispatch_message.call_count, 3)
        self.assertIn("占用", self.bus.find_delivery_failure(mid, "codex")["body"])
        self.assertEqual(self.bus.get_peer_session(tid, "codex")["native_session_id"], "unchanged")
        self.assertFalse(self.bus.list_live_streams(tid))
        self.assertFalse(self.worker._busy_retries)

    def test_mission_stays_in_place_standalone_opens(self):
        mission = self.bus.create_mission(title="Read only", brief={"goal": "Test"}, participants=["codex"])
        client = Mock()

        def execute(**kw):
            kw["on_thread_ready"]("native")
            kw["on_turn_started"]("native", "turn")
            return dict(status="completed", answer_text="OK", codex_thread_id="native", desktop_ready=True)

        client.execute_turn.side_effect = execute
        with patch.object(bridge, "get_shared_codex_runtime", return_value=(client, Mock())), \
                patch.object(bridge, "get_config", return_value={"codex_open_completed": True, "max_hops": 4}), \
                patch.object(bridge, "default_codex_desktop_workdir", return_value=self.root), \
                patch.object(bridge, "open_thread_in_codex_desktop") as desktop:
            for stage in (start_proposals, start_peer_reviews):
                stage(self.bus, mission["mission_id"])
                self.worker.poll_once(self.bus)
                self.assertFalse(client.execute_turn.call_args.kwargs["release_for_desktop"])
                desktop.assert_not_called()
            self.assertEqual(client.execute_turn.call_args.kwargs["existing_codex_thread_id"], "native")
            self.assertEqual(self.bus.get_mission(mission["mission_id"])["status"], "ready_to_approve")
            from bridge_missions import approve_charter
            approve_charter(self.bus,mission["mission_id"],lead="codex",members=[dict(agent="codex")])
            self.worker.poll_once(self.bus)
            self.assertFalse(client.execute_turn.call_args.kwargs["release_for_desktop"])
            desktop.assert_not_called()
            self.bus.send_message(sender="user", recipient="codex", body="Standalone")
            self.worker.poll_once(self.bus)
            self.assertTrue(client.execute_turn.call_args.kwargs["release_for_desktop"])
            desktop.assert_called_once_with("native")
