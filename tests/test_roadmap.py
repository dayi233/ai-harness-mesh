"""Exercise the roadmap's STM32 review with synthetic values and no device or account."""
from __future__ import annotations

import tempfile
import unittest
from contextlib import ExitStack
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from bridge_bus import BridgeBus
from bridge_missions import (approve_charter, collect_phase_messages, mission_control,
                             recover_background_jobs, start_peer_reviews, start_proposals)
from mesh_directives import annotate, member_dispatch, report_effect, send, withdraw
from mesh_evidence import add_ledger_entry, create_claim, list_claims, update_claim_status
from mesh_orchestrator import compute_mission_metrics
import mesh_readiness


class STM32ReviewTests(unittest.TestCase):
    team = ["codex", "antigravity", "dsh"]

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.db = self.root / "review.db"
        self.bus = BridgeBus(str(self.db))
        checks = {agent: {"status": "ok"} for agent in self.team}
        for name, value in (("plugin_preflight", checks), ("agent_auto_sync_enabled", True),
                            ("agy_link_blocked", False)):
            stack.enter_context(patch.object(mesh_readiness, name, return_value=value))
        self.enabled = stack.enter_context(patch.object(mesh_readiness, "agy_dispatch_enabled", return_value=True))
        stack.enter_context(patch("bridge_missions._is_auto_stream_agent", return_value=True))
        self.bus.touch_presence("antigravity", status="listening", note="agy-sidecar-streaming")
        self.bus.touch_presence("dsh", status="listening", note="dsh-mesh-streaming")

    def create(self, team):
        mission = self.bus.create_mission(
            title="STM32 定时采样复核（模拟）", participants=team,
            brief={"goal": "反重力核对定时器，DSH 复算 ADC，Codex 核对证据。已知 TIMCLK 72 MHz，"
                           "向上计数，PSC=71，ARR=999。ADC 读数 2048，按 4095 满量程映射至 3300 mV。"
                           "没有实板、示波器或实际测量数据。"})
        self.mid, self.tid = mission["mission_id"], mission["thread_id"]
        self.bus.save_mission_policy(self.mid, workflow_mode="full_team", include_review=True, anonymous_review=True)
        for agent in team:
            self.bus.set_peer_session(self.tid, agent, f"fixture-{agent}", str(self.root))
        return mission

    def answer(self, agent, request, text, *, effect=None):
        claim = self.bus.claim_delivery(agent, request)
        self.assertTrue(claim and self.bus.confirm_delivery(agent, request, claim))
        if effect:
            reply = report_effect(self.bus, agent, dict(in_reply_to=request, body=text, guidance_effect=effect))
        else:
            reply = self.bus.send_message(sender=agent, recipient="user", kind="reply",
                                          in_reply_to=request, body=text)
        self.bus.finish_http_delivery(agent, request)
        self.assertEqual(reply["thread_id"], self.tid)
        self.assertFalse(self.bus.claim_delivery(agent, request))
        return reply["message_id"]

    def test_scope_review_and_receipt_survive_restart(self):
        m = self.create(self.team)
        self.enabled.return_value = False
        refused = start_proposals(self.bus, self.mid)
        self.assertTrue(refused["queue_confirmation"])
        self.assertEqual(self.bus.list_jobs(self.mid), [])
        self.assertEqual(self.bus.get_mission(self.mid)["status"], "draft")
        self.enabled.return_value = True
        start_proposals(self.bus, self.mid)
        requests = {j["agent"]: j["request_message_id"] for j in self.bus.list_jobs(self.mid)}
        self.assertEqual(set(requests), set(self.team))
        for request in requests.values():
            self.assertFalse(self.bus.get_message(request)["allowed_write_paths"])

        selected = ["dsh", "antigravity"]
        control = dict(team=self.team, member=selected, previous=[], paused=True)
        member_dispatch(self.bus, self.mid, control)
        payload = dict(thread_id=self.tid, team=self.team, recipient="selected",
                       recipients=selected, body="区分公式复算和实板测量")
        sent = send(self.bus, payload)
        guidance = {d["recipient"]: d["message_id"] for d in sent["deliveries"]}
        self.assertEqual(set(guidance), set(selected))
        for agent in selected:
            self.assertFalse(self.bus.claim_delivery(agent, requests[agent]))
            self.assertFalse(self.bus.claim_delivery(agent, guidance[agent]))
        discarded = send(self.bus, dict(thread_id=self.tid, recipient="dsh", body="暂缓，撤回此条"))["message"]
        withdraw(self.bus, {"thread_id": self.tid, "message_id": discarded["message_id"]})
        lead_reply = self.answer("codex", requests["codex"], "按证据逐项复核。待证伪假设为周期 2 ms。")
        member_dispatch(self.bus, self.mid, dict(control, previous=self.bus.held_members(self.tid), paused=False))
        self.assertFalse(self.bus.claim_delivery("dsh", discarded["message_id"]))
        frequency = Fraction(72_000_000, (71 + 1) * (999 + 1))
        reading = Fraction(2048 * 3300, 4095)
        self.assertEqual(frequency, 1000)
        self.assertNotEqual(Fraction(1000, frequency), 2)
        self.assertEqual(round(reading, 2), Fraction(165040, 100))
        hw = self.answer("antigravity", requests["antigravity"], "按题定时钟和分频计算为 1 kHz。板上频率尚未实测。")
        adc = self.answer("dsh", requests["dsh"], "满量程端点线性映射得 1650.40 mV。")
        self.answer("antigravity", guidance["antigravity"], "只报告理论值。", effect="applied_current")
        self.answer("dsh", guidance["dsh"], "下一轮复核。", effect="deferred")
        detail = collect_phase_messages(self.bus, m)
        self.assertEqual(len(detail["proposals"]), 3)
        self.assertEqual(detail["mission"]["status"], "proposals_ready")
        start_peer_reviews(self.bus, self.mid)
        reviews = [j for j in self.bus.list_jobs(self.mid) if j["phase"] == "review"]
        self.assertEqual(len(reviews), 3)
        for job in reviews:
            body = self.bus.get_message(job["request_message_id"])["body"]
            self.assertIn("### 方案 A", body)
            self.assertNotIn(lead_reply, body)
            self.answer(job["agent"], job["request_message_id"], f"{job['agent']} 核对完毕。1 ms，未实测。")
        report_effect(self.bus, "dsh", dict(in_reply_to=guidance["dsh"], body="互评中已区分实测。",
                                            guidance_effect="applied_current"))
        reviewed = collect_phase_messages(self.bus, m)
        self.assertEqual(reviewed["mission"]["status"], "ready_to_approve")
        self.assertEqual(len(reviewed["reviews"]), 3)
        expected = {}
        for source, text, method, result in (
                (hw, "理论定时频率 1 kHz", "72000000/(72*1000)", "verified"),
                (adc, "端点映射约 1650.40 mV", "2048*3300/4095", "verified"),
                (lead_reply, "理论周期 2 ms", "1/1000 秒 = 1 ms", "rejected"),
                (hw, "电路板上实际输出频率", "缺少测量数据", "unreproducible")):
            row = create_claim(self.bus, self.mid, source_message_id=source, claim_text=text,
                               verification_method=method)
            update_claim_status(self.bus, self.mid, row["claim_id"], status=result, rationale=method)
            expected[text] = result

        charter = approve_charter(self.bus, self.mid, lead="codex", members=[
            {"agent": agent, "role": "lead" if agent == "codex" else "verify"} for agent in self.team])
        receipt = self.answer("codex", charter["charter_message"]["message_id"],
                              "理论周期 1 ms，电压按题约 1650.40 mV。上板需另测。")
        with self.assertRaises(ValueError):
            mission_control(self.bus, self.mid, "resolve", receipt=lead_reply)
        mission_control(self.bus, self.mid, "resolve", receipt=receipt)
        measured = compute_mission_metrics(self.bus, self.mid)
        self.assertEqual(measured["status"], "resolved")
        self.assertTrue(measured["elapsed_final"])
        self.assertEqual((measured["phase_requests"], measured["handoffs"]), (6, 1))
        self.assertEqual((measured["human_followup_batches"], measured["human_followup_count"]), (2, 3))
        self.assertEqual(measured["verified_findings_count"], 2)
        self.assertEqual((measured["token_usage"], measured["estimated_cost"]), ("unknown", "unknown"))
        fresh = BridgeBus(str(self.db))
        recover_background_jobs(fresh)
        recovered = annotate(fresh, collect_phase_messages(fresh, fresh.get_mission(self.mid)))
        self.assertEqual(recovered["mission"]["status"], "resolved")
        self.assertEqual(recovered["receipt_id"], receipt)
        self.assertEqual({r["claim_text"]: r["status"] for r in list_claims(fresh, self.mid)}, expected)
        effects = {r["message_id"]: r.get("directive_effect") for r in recovered["messages"]}
        for mid in guidance.values():
            self.assertEqual(effects[mid], "applied_current")
        final = compute_mission_metrics(fresh, self.mid)
        self.assertEqual(final["elapsed_seconds"], measured["elapsed_seconds"])
        self.assertEqual(final["human_followup_batches"], 2)
        for agent in self.team:
            self.assertFalse(fresh.fetch_inbox(agent, thread_id=self.tid, direct_only=True, available_only=True))

    def test_replace_pending_hardware_reviewer_and_quarantine_late_result(self):
        m = self.create(["codex", "antigravity"])
        add_ledger_entry(self.bus, self.mid, category="decision", summary="计数周期暂按 72 MHz 理论计算")
        start_proposals(self.bus, self.mid)
        old = next(j for j in self.bus.list_jobs(self.mid) if j["agent"] == "antigravity")
        mission_control(self.bus, self.mid, "replace", job_id=old["job_id"], replacement="dsh")
        pending = {j["agent"]: j["request_message_id"] for j in self.bus.list_jobs(self.mid)
                   if j["status"] == "awaiting_reply"}
        self.assertEqual(set(pending), {"codex", "dsh"})
        self.assertIn("计数周期暂按 72 MHz 理论计算", self.bus.get_message(pending["dsh"])["body"])
        late = self.bus.send_message(sender="antigravity", recipient="user", kind="reply",
                                     in_reply_to=old["request_message_id"], body="迟到的结论，不能替代新成员")
        before = collect_phase_messages(self.bus, m)
        self.assertNotIn(late["message_id"], str(before["proposals"]))
        for agent, request in pending.items():
            self.answer(agent, request, f"{agent} 依约只给出理论值。")
        after = collect_phase_messages(self.bus, m)
        self.assertEqual(len(after["proposals"]), 2)
        self.assertNotIn(late["message_id"], str(after["proposals"]))
        self.assertEqual(after["mission"]["status"], "proposals_ready")
