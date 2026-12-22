"""Tests for v1.7.0 anonymous review, per-claim review, shared ledger, replacement isolation, directives, and attachment cleanup."""
from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import mesh_directives
import mesh_inputs
from bridge_bus import BridgeBus
from bridge_missions import mission_control, start_peer_reviews, start_proposals
from mesh_evidence import (
    add_ledger_entry,
    build_disagreement_summary,
    build_replacement_context,
    create_claim,
    list_claims,
    list_ledger_entries,
    update_claim_status,
)


class EvidenceAndIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.bus = BridgeBus(db_path=str(self.tmp_path / "evidence.db"))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_disagreement_requires_two_traceable_same_mission_claims(self):
        tasks=[self.bus.create_mission(title=title,brief={"goal":"Compare"},
               participants=["codex","dsh"]) for title in ["A","B"]]
        mid=tasks[0]["mission_id"]
        def claim(task,agent,text):
            msg=self.bus.send_message(sender=agent,recipient="user",thread_id=task["thread_id"],
                                      kind="review",body="source "+text)
            return create_claim(self.bus, task["mission_id"], source_message_id=msg["message_id"],
                                claim_text=text, reviewed_by=agent)
        a=claim(tasks[0],"codex","first")
        b=claim(tasks[0],"dsh","second")
        c=claim(tasks[1],"dsh","private")
        def link(x,y,how="read clock register"):
            return add_ledger_entry(self.bus,mid,category="disagreement",summary="different clocks",
                       claim_pair=[x["claim_id"],y["claim_id"]],verification_method=how)
        for args in ((a,a),(a,c),(b,a,"")):
            with self.assertRaises(ValueError):
                link(*args)
        self.assertEqual(list_ledger_entries(self.bus,mid),[])
        link(a,b)
        changed=update_claim_status(self.bus,mid,a["claim_id"],status="",rationale="datasheet",
                        expected_updated_at=a["updated_at"])
        self.assertEqual(changed["reviewed_by"],"codex")
        self.assertEqual(changed["status"],"pending")
        with self.assertRaises(ValueError):
            update_claim_status(self.bus,mid,a["claim_id"],status="",expected_updated_at=a["updated_at"])
        summary=build_disagreement_summary(self.bus,mid)
        self.assertEqual(summary["counts"]["verified"],0)
        item=summary["disagreements"][0]
        self.assertEqual([x["author_agent"] for x in item["positions"]],["codex","dsh"])
        self.assertEqual(item["positions"][0]["rationale"],"datasheet")
        self.assertEqual(item["verification_method"],"read clock register")
        ctx=build_replacement_context(self.bus,mid)
        self.assertIn(a["source_message_id"],ctx)
        self.assertIn(b["source_message_id"],ctx)
        self.assertIn("read clock register",ctx)
        self.assertNotIn("private",ctx)

    def test_anonymous_review_hides_authors_in_prompt_while_bus_preserves_sender(self) -> None:
        m = self.bus.create_mission(
            title="Anon Review Test",
            brief={"goal": "Compare proposals anonymously"},
            participants=["codex", "dsh"],
        )
        mid = m["mission_id"]
        self.bus.save_mission_policy(mid, workflow_mode="full_team", include_review=True, anonymous_review=True)
        start_proposals(self.bus, mid, dispatch_mode="interactive")
        for j in self.bus.list_jobs(mid):
            req = self.bus.get_message(j["request_message_id"])
            self.bus.send_message(
                sender=j["agent"],
                recipient="user",
                kind="reply",
                thread_id=req["thread_id"],
                in_reply_to=req["message_id"],
                body=f"独立结论内容 {j['job_id']}",
                authorization_source="test",
                allow_duplicate=True,
            )
        start_peer_reviews(self.bus, mid, dispatch_mode="interactive")
        rev_jobs = [j for j in self.bus.list_jobs(mid) if j["phase"] == "review"]
        self.assertEqual(len(rev_jobs), 2)
        req_msg = self.bus.get_message(rev_jobs[0]["request_message_id"])
        # Proposal section uses 方案 A / 方案 B without revealing sender names OR msg_id (no de-anonymization leak)
        self.assertIn("### 方案 A\n", req_msg["body"])
        self.assertIn("### 方案 B\n", req_msg["body"])
        self.assertNotIn("msg_id=", req_msg["body"])
        self.assertNotIn("来自 `codex`", req_msg["body"])
        self.assertNotIn("来自 `dsh`", req_msg["body"])
        # Meanwhile real sender is preserved on the bus
        msgs = self.bus.get_thread(m["thread_id"])["messages"]
        prop_senders = {x["sender"] for x in msgs if x["kind"] == "reply"}
        self.assertEqual(prop_senders, {"codex", "dsh"})

    def test_per_claim_review_and_cross_mission_rejection(self) -> None:
        m1 = self.bus.create_mission(title="M1", brief={"goal": "G1"}, participants=["codex", "dsh"])
        m2 = self.bus.create_mission(title="M2", brief={"goal": "G2"}, participants=["codex"])
        reply_m1 = self.bus.send_message(
            sender="codex",
            recipient="user",
            kind="reply",
            thread_id=m1["thread_id"],
            body="结论1：A成立；结论2：B成立；结论3：C成立",
            authorization_source="test",
            allow_duplicate=True,
        )
        reply_m2 = self.bus.send_message(
            sender="codex",
            recipient="user",
            kind="reply",
            thread_id=m2["thread_id"],
            body="其他任务消息",
            authorization_source="test",
            allow_duplicate=True,
        )

        # Splitting one reply into 3 independent claims with distinct verdicts
        c1 = create_claim(self.bus, m1["mission_id"], source_message_id=reply_m1["message_id"], claim_text="A成立", verification_method="run unit test")
        c2 = create_claim(self.bus, m1["mission_id"], source_message_id=reply_m1["message_id"], claim_text="B成立")
        c3 = create_claim(self.bus, m1["mission_id"], source_message_id=reply_m1["message_id"], claim_text="C成立")

        update_claim_status(self.bus, m1["mission_id"], c1["claim_id"], status="verified")
        update_claim_status(self.bus, m1["mission_id"], c2["claim_id"], status="rejected", rationale="反例推翻")
        update_claim_status(self.bus, m1["mission_id"], c3["claim_id"], status="unreproducible")

        claims = list_claims(self.bus, m1["mission_id"])
        self.assertEqual({c["claim_text"]: c["status"] for c in claims}, {"A成立": "verified", "B成立": "rejected", "C成立": "unreproducible"})

        summary = build_disagreement_summary(self.bus, m1["mission_id"])
        self.assertTrue(summary["majority_rule_disabled"])
        self.assertEqual(summary["counts"]["verified"], 1)
        self.assertEqual(summary["counts"]["rejected"], 1)
        self.assertEqual(summary["counts"]["unreproducible"], 1)
        self.assertEqual(len(summary["needs_verification"]), 1)
        self.assertEqual(summary["needs_verification"][0]["claim_id"], c3["claim_id"])

        # Cross-mission source_message_id must be rejected
        with self.assertRaises(ValueError):
            create_claim(self.bus, m1["mission_id"], source_message_id=reply_m2["message_id"], claim_text="越权引用")

        # Adversarial P0-2 checks: agents cannot mark claims adopted, non-lead cannot verify, author cannot self-verify
        with self.assertRaises(ValueError):
            update_claim_status(self.bus, m1["mission_id"], c1["claim_id"], status="adopted", reviewed_by="codex")
        with self.assertRaises(ValueError):
            update_claim_status(self.bus, m1["mission_id"], c1["claim_id"], status="verified", reviewed_by="dsh")
        self.bus.update_mission(m1["mission_id"], lead="codex")
        with self.assertRaises(ValueError):
            update_claim_status(self.bus, m1["mission_id"], c1["claim_id"], status="verified", reviewed_by="codex")
        # Outsider agent cannot update or create claims
        with self.assertRaises(ValueError):
            update_claim_status(self.bus, m1["mission_id"], c1["claim_id"], status="rejected", reviewed_by="antigravity")
        with self.assertRaises(ValueError):
            create_claim(self.bus, m1["mission_id"], source_message_id=reply_m1["message_id"], claim_text="外部注入", reviewed_by="antigravity")

    def test_replacement_injects_scoped_ledger_without_cross_mission_leakage(self) -> None:
        m1 = self.bus.create_mission(title="Scoped M1", brief={"goal": "M1 goal"}, participants=["codex", "dsh"])
        m2 = self.bus.create_mission(title="Other M2", brief={"goal": "M2 secret context"}, participants=["codex"])
        add_ledger_entry(self.bus, m1["mission_id"], category="decision", summary="M1决策：仅改接口层")
        add_ledger_entry(self.bus, m2["mission_id"], category="decision", summary="M2绝密：不得泄露给M1")

        ctx = build_replacement_context(self.bus, m1["mission_id"])
        self.assertIn("M1决策：仅改接口层", ctx)
        self.assertNotIn("M2绝密", ctx)

        start_proposals(self.bus, m1["mission_id"], dispatch_mode="interactive")
        dsh_job = [j for j in self.bus.list_jobs(m1["mission_id"]) if j["agent"] == "dsh"][0]
        mission_control(self.bus, m1["mission_id"], "replace", job_id=dsh_job["job_id"], replacement="antigravity")

        agy_job = [j for j in self.bus.list_jobs(m1["mission_id"]) if j["agent"] == "antigravity"][0]
        req = self.bus.get_message(agy_job["request_message_id"])
        self.assertIn("M1决策：仅改接口层", req["body"])
        self.assertNotIn("M2绝密", req["body"])
        self.assertEqual(len(list_ledger_entries(self.bus, m1["mission_id"])), 1)

    def test_cleanup_mission_attachments_isolated_and_preserves_shared(self) -> None:
        att_root = self.tmp_path / "attachments"
        att_root.mkdir()
        external_file = self.tmp_path / "outside.txt"
        external_file.write_text("do not delete", encoding="utf-8")

        with mock.patch.object(mesh_inputs, "ROOT", att_root):
            f1 = mesh_inputs.store_files([{"name": "a.txt", "data": base64.b64encode(b"hello m1").decode()}])
            f_shared = mesh_inputs.store_files([{"name": "s.txt", "data": base64.b64encode(b"shared").decode()}])
            f2 = mesh_inputs.store_files([{"name": "b.txt", "data": base64.b64encode(b"hello m2").decode()}])

            m1 = self.bus.create_mission(
                title="Att M1",
                brief={"goal": "G1", "attachments": f1 + f_shared + [{"name": "outside.txt", "path": str(external_file), "kind": "file"}]},
                participants=["codex"],
            )
            m2 = self.bus.create_mission(
                title="Att M2",
                brief={"goal": "G2", "attachments": f2 + f_shared},
                participants=["codex"],
            )

            res = mesh_inputs.cleanup_mission_attachments(self.bus, m1["mission_id"])
            self.assertTrue(res["ok"])
            self.assertEqual(res["removed_bundles"], 1)
            self.assertEqual(res["skipped_shared"], 1)
            self.assertGreater(res["removed_bytes"], 0)
            self.assertFalse(Path(f1[0]["path"]).exists())
            self.assertTrue(Path(f_shared[0]["path"]).exists())
            self.assertTrue(Path(f2[0]["path"]).exists())
            self.assertTrue(external_file.exists())

    def test_directive_stage_distinguishes_queued_vs_next_turn(self) -> None:
        m = self.bus.create_mission(title="Dir Stage", brief={"goal": "G"}, participants=["codex", "dsh"])
        tid = m["thread_id"]
        # Send follow-up when codex is idle -> queued
        out1 = mesh_directives.send(self.bus, {"thread_id": tid, "recipient": "codex", "body": "第一条补充"})
        detail1 = mesh_directives.annotate(self.bus, {"messages": self.bus.get_thread(tid)["messages"]})
        msg1 = [x for x in detail1["messages"] if x["message_id"] == out1["message"]["message_id"]][0]
        self.assertEqual(msg1["directive_stage"], "queued")

        # Mark codex actively streaming in this thread -> directive shows next_turn, dsh unaffected
        self.bus.upsert_live_stream(tid, "codex", body="生成中...", phase="streaming")
        detail2 = mesh_directives.annotate(self.bus, self.bus.get_thread(tid))
        msg1_busy = [x for x in detail2["messages"] if x["message_id"] == out1["message"]["message_id"]][0]
        self.assertEqual(msg1_busy["directive_stage"], "next_turn")

        out_dsh = mesh_directives.send(self.bus, {"thread_id": tid, "recipient": "dsh", "body": "发给 dsh 的补充"})
        detail3 = mesh_directives.annotate(self.bus, self.bus.get_thread(tid))
        msg_dsh = [x for x in detail3["messages"] if x["message_id"] == out_dsh["message"]["message_id"]][0]
        self.assertEqual(msg_dsh["directive_stage"], "queued")

        # Once read by recipient, stage reports honest 'read_in_progress' (never false 'applied_current_turn')
        self.bus.ack_messages("dsh", [out_dsh["message"]["message_id"]])
        detail4 = mesh_directives.annotate(self.bus, self.bus.get_thread(tid))
        msg_dsh_read = [x for x in detail4["messages"] if x["message_id"] == out_dsh["message"]["message_id"]][0]
        self.assertEqual(msg_dsh_read["directive_stage"], "read_in_progress")

    def test_mcp_manage_claims_enforces_expected_updated_at(self) -> None:
        from bridge_mcp import BridgeMCPServer
        m = self.bus.create_mission(title="MCP Lock", brief={"goal": "G"}, participants=["codex", "dsh"])
        req = self.bus.send_message(sender="user", recipient="dsh", kind="task_request", body="check", thread_id=m["thread_id"])
        rep = self.bus.send_message(sender="dsh", recipient="user", kind="reply", body="10 MHz", thread_id=m["thread_id"], in_reply_to=req["message_id"])
        c = create_claim(self.bus, m["mission_id"], source_message_id=rep["message_id"], claim_text="10 MHz")
        mcp = BridgeMCPServer("codex", db_path=str(self.bus.db_path))
        updated = mcp._dispatch_tool("bridge_manage_claims", {
            "mission_id": m["mission_id"],
            "action": "update",
            "claim_id": c["claim_id"],
            "status": "rejected",
            "rationale": "实测不符",
            "expected_updated_at": c["updated_at"],
        })
        self.assertEqual(updated["claim"]["status"], "rejected")
        with self.assertRaisesRegex(ValueError, "已更新"):
            mcp._dispatch_tool("bridge_manage_claims", {
                "mission_id": m["mission_id"],
                "action": "update",
                "claim_id": c["claim_id"],
                "status": "unreproducible",
                "expected_updated_at": c["updated_at"],
            })


if __name__ == "__main__":
    unittest.main()
