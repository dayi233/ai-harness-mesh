import tempfile
import unittest
from pathlib import Path
from bridge_bus import BridgeBus
from bridge_missions import (start_proposals, start_peer_reviews, mission_control,
                             approve_charter, collect_phase_messages)


class Control(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.b=BridgeBus(str(Path(td.name)/"bus.db"))
        self.m=self.b.create_mission(title="test",brief={},participants=["codex","dsh"])
        self.mid=self.m["mission_id"]
        self.a,self.d=start_proposals(self.b,self.mid)["jobs"]

    def reply(self,j,kind="reply"):
        return self.b.send_message(sender=j["agent"],recipient="user",thread_id=self.m["thread_id"],
             body="answer "+j["request_message_id"],kind=kind,in_reply_to=j["request_message_id"])

    def test_skip_and_late_reply(self):
        self.reply(self.a)
        state=mission_control(self.b,self.mid,"skip",self.d["job_id"])["mission"]
        self.assertEqual(state["status"],"proposals_ready")
        self.assertFalse(self.b.claim_delivery("dsh",self.d["request_message_id"]))
        self.reply(self.d,"proposal")
        self.assertEqual(len(collect_phase_messages(self.b,self.m)["proposals"]),1)
        self.assertEqual(len(start_peer_reviews(self.b,self.mid)["jobs"]),1)

    def test_replace(self):
        with self.assertRaises(ValueError):
            mission_control(self.b,self.mid,"replace",self.a["job_id"],"dsh")
        mission_control(self.b,self.mid,"replace",self.a["job_id"],"antigravity")
        new=self.b.list_jobs(self.mid)[-1]
        self.assertEqual(new["agent"],"antigravity")
        self.reply(self.d)
        self.reply(new)
        self.assertEqual(collect_phase_messages(self.b,self.m)["mission"]["status"],"proposals_ready")

    def test_cancel(self):
        mission_control(self.b,self.mid,"cancel")
        self.assertFalse(self.b.claim_delivery("codex",self.a["request_message_id"]))
        self.reply(self.a)
        self.assertEqual(collect_phase_messages(self.b,self.m)["mission"]["status"],"cancelled")

    def test_limit(self):
        m=self.b.create_mission(title="short",brief={"max_reply_chars":5},participants=["dsh"])
        j=start_proposals(self.b,m["mission_id"])["jobs"][0]
        self.b.send_message(sender="dsh",recipient="user",thread_id=m["thread_id"],
             body="123456",kind="reply",in_reply_to=j["request_message_id"])
        result=collect_phase_messages(self.b,m)
        self.assertEqual(result["jobs"][0]["overflow"],"6/5")
        self.assertEqual(result["proposals"][0]["body"],"123456")

    def test_failed_lead_can_only_be_retried_once(self):
        self.reply(self.a)
        self.reply(self.d)
        collect_phase_messages(self.b,self.m)
        charter=approve_charter(self.b,self.mid,lead="dsh",members=[{"agent":"dsh"}])
        old=charter["charter_message"]["message_id"]
        with self.assertRaises(ValueError):
            mission_control(self.b,self.mid,"retry-handoff",old)
        claim=self.b.claim_delivery("dsh",old)
        self.assertTrue(self.b.fail_delivery("dsh",old,claim,"host offline"))
        mission_control(self.b,self.mid,"retry-handoff",old)
        with self.assertRaises(ValueError):
            mission_control(self.b,self.mid,"retry-handoff",old)
        self.reply({"agent":"dsh","request_message_id":old})
        detail=collect_phase_messages(self.b,self.b.get_mission(self.mid))
        self.assertIsNone(detail["receipt_id"])
        new=detail["handoff"]["message_id"]
        self.assertNotEqual(old,new)
        reply=self.reply({"agent":"dsh","request_message_id":new})
        self.assertEqual(mission_control(self.b,self.mid,"resolve",receipt=reply["message_id"])["mission"]["status"],"resolved")

    def test_accept(self):
        self.reply(self.a)
        self.reply(self.d)
        collect_phase_messages(self.b,self.m)
        result=approve_charter(self.b,self.mid,lead="dsh",members=[{"agent":"dsh"}])
        with self.assertRaises(ValueError):
            mission_control(self.b,self.mid,"resolve",receipt="wrong")
        rep=self.reply({"agent":"dsh","request_message_id":result["charter_message"]["message_id"]})
        state=mission_control(self.b,self.mid,"resolve",receipt=rep["message_id"])
        self.assertEqual(state["mission"]["status"],"resolved")
