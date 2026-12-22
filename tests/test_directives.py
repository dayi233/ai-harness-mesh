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

    def hold(self, member, paused, previous=None):
        from mesh_directives import member_dispatch
        return member_dispatch(self.bus, self.mid, {"member":member,"paused":paused,"team":self.team,
             "previous":self.bus.held_members(self.tid) if previous is None else previous})

    def test_attachment_routes_do_not_equate_a_path_with_vision(self):
        img=dict(name="model.png",data="iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAKklEQVR4nO3NQQkAAAgEsLN/MbtYwhQ+hMH+y3SdikAgEAgEAoFAIPgSLB/90FskLWttAAAAAElFTkSuQmCC")
        result=send(self.bus,dict(self.base,recipient="broadcast",team=self.team,
                                  files=[img,dict(self.files[0],inline=True)]))
        expected={"codex":["native_image","inline"],"dsh":["path","inline"]}
        self.assertEqual({m["recipient"]:m["input_modes"] for m in result["deliveries"]},expected)
        data=annotate(self.bus,self.bus.get_thread(self.tid))
        for msg in data["messages"]:
            if msg.get("input_modes"):
                self.assertEqual(msg["input_modes"],expected[msg["recipient"]])
                self.assertIn("hello",msg["body"])
        self.assertEqual(mesh_inputs.input_modes("antigravity",result["message"]["evidence"]),["path","inline"])

    def test_pause_scoped_restart_withdraw_resume(self):
        self.hold("codex",True)
        send(self.bus, dict(self.base,recipient="broadcast",team=self.team))
        data = annotate(self.bus,self.bus.get_thread(self.tid))
        queue = {m["recipient"]:m for m in data["messages"] if m.get("directive_stage")}
        first = queue["codex"]["message_id"]
        self.assertEqual(queue["codex"]["directive_stage"],"held")
        self.assertEqual(queue["dsh"]["directive_stage"],"queued")
        self.assertFalse(self.bus.fetch_inbox("codex",direct_only=True,mark_read=True))
        self.assertTrue(self.bus.fetch_inbox("dsh",direct_only=True))
        self.assertFalse(self.bus.claim_delivery("codex",first))
        fresh = BridgeBus(str(self.bus.db_path))
        self.assertEqual(fresh.held_members(self.tid),["codex"])
        self.assertFalse(fresh.claim_delivery("codex",first))
        other = fresh.send_message(sender="user", recipient="codex", body="another thread")
        self.assertEqual(fresh.fetch_inbox("codex",direct_only=True,limit=1)[0]["message_id"],other["message_id"])
        withdraw(fresh,{"thread_id":self.tid,"message_id":first})
        pending = send(fresh,dict(self.base,body="keep this"))["message"]
        with self.assertRaises(ValueError):
            self.hold("*",True,previous=[])
        self.hold("*",True)
        self.assertFalse(fresh.fetch_inbox("dsh",direct_only=True))
        self.hold("*",False)
        self.assertEqual(fresh.held_members(self.tid),[])
        self.assertEqual([m["message_id"] for m in fresh.fetch_inbox("codex",thread_id=self.tid,direct_only=True)],
                         [pending["message_id"]])
        with ThreadPoolExecutor(max_workers=4) as pool:
            claims = list(pool.map(lambda _:fresh.claim_delivery("codex",pending["message_id"]),range(8)))
        self.assertEqual(sum(bool(c) for c in claims),1)

    def test_hold_and_pickup_have_a_single_order(self):
        from threading import Barrier
        # A worker may have fetched this item before the operator hits pause.
        # Either a claim is retained or the item stays withdrawable, never both.
        with ThreadPoolExecutor(max_workers=2) as pool:
            for trial in range(8):
                mid = send(self.bus, dict(self.base, body=str(trial)))["message"]["message_id"]
                gate = Barrier(2, timeout=10)
                def pickup():
                    gate.wait()
                    return self.bus.claim_delivery("codex", mid)
                claim = pool.submit(pickup)
                gate.wait()
                self.hold("codex", True)
                token = claim.result(timeout=10)
                self.assertFalse(self.bus.claim_delivery("codex", mid))
                if token:
                    self.assertTrue(self.bus.has_delivery_claim("codex", mid, token))
                    with self.assertRaises(ValueError):
                        withdraw(self.bus, {"thread_id":self.tid, "message_id":mid})
                    self.assertTrue(self.bus.confirm_delivery("codex", mid, token))
                    self.bus.release_delivery(mid, token)
                else:
                    self.assertEqual(self.state(mid), "unread")
                    withdraw(self.bus, {"thread_id":self.tid, "message_id":mid})
                self.hold("codex", False)
                self.assertFalse(self.bus.fetch_inbox("codex", direct_only=True))

    def test_pause_does_not_cancel_claim_or_follow_replaced_agent(self):
        jobs = start_proposals(self.bus,self.mid)["jobs"]
        job = next(j for j in jobs if j["agent"]=="codex")
        mid = job["request_message_id"]
        claim = self.bus.claim_delivery("codex",mid)
        self.assertTrue(claim)
        self.assertFalse(self.hold("codex",True)["already_running_stopped"])
        self.assertTrue(self.bus.has_delivery_claim("codex",mid,claim))
        self.assertTrue(self.bus.confirm_delivery("codex",mid,claim))
        self.bus.release_delivery(mid,claim)
        mission_control(self.bus,self.mid,"replace",job_id=job["job_id"],replacement="antigravity",
                        queue_if_sync_only=True)
        self.assertEqual(self.bus.held_members(self.tid),[])
        self.assertTrue(self.bus.fetch_inbox("antigravity",direct_only=True))

    def test_paused_headless_restart_and_double_resume(self):
        from bridge_missions import recover_background_jobs
        self.hold("codex",True)
        self.bus.update_mission(self.mid,status="proposing")
        self.bus.create_job(self.mid,"proposal","codex","headless",180)
        self.assertEqual(recover_background_jobs(self.bus)["failed_headless"],0)
        self.assertEqual(self.bus.list_jobs(self.mid)[0]["status"],"queued")
        captured=[]
        def capture(*args,**kw):
            captured.append(kw["args"])
            from unittest.mock import Mock
            return Mock()
        with patch("threading.Thread",side_effect=capture):
            self.hold("codex",False)
            self.hold("codex",False)
        self.assertEqual(len(captured),1)
        from bridge_missions import _run_headless_job
        with patch("bridge_missions.delegate_headless_task",return_value={"status":"failed","outcome":"test"}) as runner:
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(lambda _: _run_headless_job(*captured[0]),range(2)))
            self.assertEqual(runner.call_count,1)

    def test_message_quote_is_bound_to_thread_and_fails_after_withdraw(self):
        from mesh_directives import reference_preview
        first = send(self.bus,dict(self.base,body="note for review",files=self.files))["message"]
        payload = dict(self.base,recipient="dsh",reference={"kind":"message","id":first["message_id"]})
        preview = reference_preview(self.bus,payload)
        self.assertNotIn(str(self.folder),preview["text"])
        self.assertIn("note for review",preview["text"])
        with self.assertRaises(ValueError):
            send(self.bus, payload)
        payload["reference"] = preview["reference"]
        with self.assertRaises(ValueError):
            send(self.bus,dict(payload,reference=dict(payload["reference"],digest="changed")))
        msg = send(self.bus,payload)["message"]
        self.assertIn(first["message_id"],msg["body"])
        self.assertIn("note for review",msg["body"])
        self.assertFalse(msg["evidence"])
        other = self.bus.create_mission(title="different",brief={},participants=self.team)
        with self.assertRaises(ValueError):
            send(self.bus,dict(payload,thread_id=other["thread_id"]))
        withdraw(self.bus,{"thread_id":self.tid,"message_id":first["message_id"]})
        with self.assertRaises(ValueError):
            send(self.bus,payload)

    def test_mission_quote_bounds_and_recheck(self):
        from mesh_directives import reference_preview
        m = self.bus.create_mission(title="scope",brief={"goal":"a"*2100,"candidate_write_paths":"sensitive"},
                                    participants=self.team)
        p = dict(self.base,thread_id=m["thread_id"],reference={"kind":"mission","id":m["mission_id"]})
        preview = reference_preview(self.bus,p)
        self.assertNotIn("sensitive",preview["text"])
        self.assertNotIn("a"*2001,preview["text"])
        self.assertIn("已截取",preview["text"])
        p["reference"] = preview["reference"]
        self.assertIn(m["mission_id"],send(self.bus,p)["message"]["body"])
        with self.assertRaises(ValueError):
            send(self.bus,dict(p,thread_id=self.tid))

    def test_inline_content_stays_when_only_local_files_are_cleaned(self):
        item = dict(self.files[0],inline=True)
        msg = send(self.bus,dict(self.base,files=[item]))["message"]
        saved = Path(msg["evidence"][0]["path"])
        self.assertTrue(saved.is_file())
        self.assertEqual(mesh_inputs.cleanup_mission_attachments(self.bus,self.mid)["retained"],1)
        self.bus.ack_messages("codex",[msg["message_id"]])
        self.assertEqual(mesh_inputs.cleanup_mission_attachments(self.bus,self.mid)["retained"],1)
        self.bus.send_message(sender="codex",recipient="user",kind="reply",thread_id=self.tid,
                              in_reply_to=msg["message_id"],body="done")
        self.assertEqual(mesh_inputs.cleanup_mission_attachments(self.bus,self.mid,7)["retained"],1)
        self.assertTrue(saved.exists())
        result = mesh_inputs.cleanup_mission_attachments(self.bus,self.mid)
        self.assertEqual(result["removed_bundles"],1)
        self.assertFalse(saved.exists())
        self.assertIn("> hello",self.bus.get_message(msg["message_id"])["body"])

    def test_scoped_team(self):
        result = send(self.bus, dict(self.base, recipient="broadcast", team=self.team))
        self.assertEqual(result["count"], 2)
        messages = self.bus.get_thread(self.tid)["messages"]
        self.assertEqual([m["recipient"] for m in messages], self.team)
        self.assertFalse(self.bus.fetch_inbox("antigravity"))
        for agent in self.team:
            self.assertEqual(len(self.bus.fetch_inbox(agent, direct_only=True)), 1)

    def test_subset_selection_holds_only_chosen_members(self):
        from mesh_directives import member_dispatch
        team = ["codex","dsh","antigravity"]
        m = self.bus.create_mission(title="three", brief={}, participants=team)
        tid, mid = m["thread_id"], m["mission_id"]
        peers = ["antigravity","codex"]
        data = dict(self.base,thread_id=tid,recipient="selected",team=team,recipients=peers)
        for invalid in [[], "codex", ["dsh","dsh"], ["missing"], [None]]:
            with self.assertRaises(ValueError):
                send(self.bus,dict(data,recipients=invalid))
        with self.assertRaises(ValueError):
            send(self.bus,dict(data,team=team[:2]))
        with self.assertRaises(ValueError):
            send(self.bus,dict(data,recipient="broadcast"))
        self.assertFalse(self.bus.get_thread(tid)["messages"])
        args = dict(member=peers, team=team, previous=[], paused=True)
        status = member_dispatch(self.bus,mid,args)
        self.assertFalse(status["native_pause_confirmed"])
        self.assertEqual(status["scope"],"future_pickups")
        packet=send(self.bus,data)
        self.assertEqual([row["recipient"] for row in packet["deliveries"]], ["codex","antigravity"])
        self.assertFalse(self.bus.fetch_inbox("dsh",thread_id=tid,direct_only=True))
        fresh=BridgeBus(str(self.bus.db_path))
        for p in peers:
            self.assertFalse(fresh.fetch_inbox(p,thread_id=tid,direct_only=True))
        status=member_dispatch(fresh,mid,dict(args,paused=False,previous=sorted(peers)))
        self.assertEqual(status["held_members"],[])
        self.assertEqual(member_dispatch(fresh,mid,dict(args,paused=False))["changed"],[])
        for p in peers:
            self.assertEqual(len(fresh.fetch_inbox(p,thread_id=tid,direct_only=True)),1)

    def test_agent_report_is_explicit_atomic_and_bound_to_the_recipient(self):
        from bridge_mcp import BridgeMCPServer
        def report(mid, effect, agent="codex"):
            server=BridgeMCPServer(agent_id=agent,db_path=str(self.bus.db_path))
            return server._run_tool("bridge_reply",dict(in_reply_to=mid,body="acknowledging",guidance_effect=effect))
        def current(mid):
            return next(m for m in annotate(self.bus,self.bus.get_thread(self.tid))["messages"] if m["message_id"]==mid)
        key=send(self.bus,self.base)["message"]["message_id"]
        self.hold("codex",True)
        with self.assertRaises(ValueError):
            report(key,"applied_current")
        self.hold("codex",False)
        self.bus.ack_messages("codex",[key])
        self.assertEqual(current(key)["directive_effect"], "unconfirmed")
        with self.assertRaises(ValueError):
            report(key,"applied_current","dsh")
        with self.assertRaises(ValueError):
            report(key,"done")
        first=report(key,"deferred")["reply"]["message_id"]
        self.assertEqual(first,report(key,"deferred")["reply"]["message_id"])
        self.assertEqual(current(key)["directive_effect"], "deferred")
        second=report(key,"applied_current")["reply"]["message_id"]
        self.assertNotEqual(first,second)
        self.assertEqual(current(key)["directive_report_id"],second)
        with self.assertRaises(ValueError):
            report(key,"not_applied")
        other=send(self.bus,self.base)["message"]["message_id"]
        withdraw(self.bus, {"thread_id":self.tid,"message_id":other})
        with self.assertRaises(ValueError):
            report(other,"applied_current")
        self.bus.send_message(sender="codex",recipient="user",kind="reply",in_reply_to=other,body="late")
        self.assertEqual(current(other)["directive_status"], "withdrawn")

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
