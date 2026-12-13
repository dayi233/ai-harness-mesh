"""Follow-up routing and draft attachment lifetime. No model or native host needed."""
from concurrent.futures import ThreadPoolExecutor
import base64
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from bridge_bus import BridgeBus
from bridge_missions import approve_charter, mission_control, start_proposals
from mesh_directives import send, withdraw, annotate
import mesh_inputs


class Directives(TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name) / "attachments"
        self.folder.mkdir()
        root = patch.object(mesh_inputs, "ROOT", self.folder)
        root.start()
        self.addCleanup(root.stop)
        self.bus = BridgeBus(str(Path(scratch.name) / "demo.db"))
        self.team = ["codex", "dsh"]
        self.m = self.bus.create_mission(title="notes", brief={}, participants=self.team)
        self.tid, self.mid = self.m["thread_id"], self.m["mission_id"]
        self.base = dict(thread_id=self.tid, body="brief note", recipient="codex")
        self.files = [dict(name="sample.txt", data=base64.b64encode(b"hello").decode())]

    def state(self, mid):
        data = annotate(self.bus, self.bus.get_thread(self.tid))
        return next(m.get("directive_status") for m in data["messages"] if m["message_id"] == mid)

    def test_scoped_team(self):
        result = send(self.bus, dict(self.base, recipient="broadcast", team=self.team))
        self.assertEqual(result["count"], 2)
        messages = self.bus.get_thread(self.tid)["messages"]
        self.assertEqual([m["recipient"] for m in messages], self.team)
        self.assertFalse(self.bus.fetch_inbox("antigravity"))
        for agent in self.team:
            self.assertEqual(len(self.bus.fetch_inbox(agent, direct_only=True)), 1)

    def test_rollback_on_unavailable_or_stale_recipient(self):
        for extra in (dict(recipient="broadcast"),dict(recipient="broadcast",team=["dsh"]),
                      dict(recipient="antigravity"),dict(thread_id="deleted")):
            with self.assertRaises(ValueError):
                send(self.bus,dict(self.base, files=self.files, **extra))
        self.assertFalse(list(self.folder.iterdir()))
        self.assertFalse(self.bus.get_thread(self.tid)["messages"])

    def test_failed_group_is_atomic(self):
        normal = self.bus.send_message
        def flake(**kw):
            if kw["recipient"] == "dsh":
                raise OSError("disk full")
            return normal(**kw)
        with patch.object(self.bus,"send_message",side_effect=flake), self.assertRaises(OSError):
            send(self.bus,dict(self.base,files=self.files,recipient="broadcast",team=self.team))
        self.assertFalse(list(self.folder.iterdir()))
        self.assertFalse(self.bus.get_thread(self.tid)["messages"])

    def test_followups_wait_while_claimed(self):
        first = send(self.bus, self.base)["message"]["message_id"]
        claim = self.bus.claim_delivery("codex", first)
        next_id = send(self.bus, self.base)["message"]["message_id"]
        self.assertTrue(claim)
        self.assertEqual(self.state(first), "claimed")
        self.assertEqual(self.state(next_id), "unread")
        self.assertFalse(self.bus.claim_delivery("codex", next_id))
        with self.assertRaises(ValueError):
            withdraw(self.bus, dict(thread_id=self.tid, message_id=first))
        self.assertTrue(self.bus.confirm_delivery("codex", first, claim))
        self.assertEqual(self.state(first), "read")
        self.bus.send_message(sender="codex",recipient="user",kind="reply",in_reply_to=first,body="OK")
        self.bus.release_delivery(first, claim)
        self.assertEqual(self.state(first), "replied")
        self.assertTrue(self.bus.claim_delivery("codex", next_id))

    def test_withdraw_race(self):
        def retract(msg):
            try:
                return withdraw(self.bus,msg)["ok"]
            except ValueError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            for _ in range(8):
                message = send(self.bus,self.base)["message"]
                mid = message["message_id"]
                a = pool.submit(retract,message)
                b = pool.submit(self.bus.claim_delivery,"codex",mid)
                won, claim = a.result(), b.result()
                self.assertNotEqual(won, bool(claim))
                if won:
                    self.assertEqual(self.state(mid),"withdrawn")
                else:
                    self.bus.fail_delivery("codex",mid,claim,"test")
                    self.assertEqual(self.state(mid),"failed")

    def test_phase_withdraw_and_cancel(self):
        job = start_proposals(self.bus,self.mid)["jobs"][0]
        with self.assertRaises(ValueError):
            withdraw(self.bus,dict(thread_id=self.tid,message_id=job["request_message_id"]))
        msg = send(self.bus,self.base)["message"]
        mission_control(self.bus,self.mid,"cancel")
        self.assertEqual(self.state(msg["message_id"]),"withdrawn")
        self.assertFalse(self.bus.fetch_inbox("codex",direct_only=True))
        with self.assertRaises(ValueError):
            send(self.bus,self.base)

    def test_replacement(self):
        job = start_proposals(self.bus,self.mid)["jobs"][0]
        msg = send(self.bus,self.base)["message"]
        mission_control(self.bus,self.mid,"replace",job["job_id"],"antigravity")
        self.assertEqual(self.state(msg["message_id"]),"withdrawn")
        with self.assertRaises(ValueError):
            send(self.bus,self.base)

    def test_charter_narrows_recipients(self):
        msg = send(self.bus,self.base)["message"]
        approve_charter(self.bus,self.mid,lead="dsh",members=[dict(agent="dsh")])
        self.assertEqual(self.state(msg["message_id"]),"withdrawn")
        with self.assertRaises(ValueError):
            send(self.bus,dict(self.base,recipient="broadcast",team=self.team))
        self.assertTrue(send(self.bus,dict(self.base,recipient="dsh"))["ok"])
