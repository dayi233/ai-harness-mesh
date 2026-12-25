"""v2.0 Orchestrator workflow tests: Pipeline stages, Master-Slave subtasks, Dispute Arbitration, and preset parity."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge_bus import BridgeBus
from bridge_mcp import BridgeMCPServer
from mesh_evidence import add_ledger_entry, create_claim
from mesh_orchestrator import tick_orchestrator
import mesh_readiness
from mesh_workflows_v2 import (
    create_pipeline_stages,
    create_subtask,
    dispatch_dispute_arbitration,
    list_pipeline_stages,
    list_subtasks,
    reconcile_and_advance_pipeline,
    resolve_preset_policy,
    update_subtask,
)


class V2WorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="mesh-v2-wf-")
        self.root = Path(self._tmp.name)
        self.db = self.root / "wf.db"
        self.bus = BridgeBus(str(self.db))
        self.bus.touch_presence("codex", status="listening", note="codex")
        self.bus.touch_presence("dsh", status="listening", note="dsh")
        self.bus.touch_presence("antigravity", status="listening", note="agy")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _patch_ready(self):
        return patch.multiple(
            mesh_readiness,
            plugin_preflight=lambda _c: {a: {"status": "ok"} for a in ("codex", "dsh", "antigravity")},
            agent_auto_sync_enabled=lambda *_a, **_k: True,
            agy_dispatch_enabled=lambda: True,
            agy_link_blocked=lambda *_a: False,
        )

    def test_pipeline_auto_advances_stages_with_output_chaining(self) -> None:
        m = self.bus.create_mission(
            title="Pipeline Demo",
            brief={"goal": "Verify multi-stage handoff"},
            participants=["codex", "dsh"],
        )
        mid, tid = m["mission_id"], m["thread_id"]
        self.bus.save_mission_policy(mid, workflow_mode="pipeline", auto_advance=True)
        stages = create_pipeline_stages(self.bus, mid, [
            {"name": "Stage 1 Analyze", "stage_type": "proposal", "participants": ["codex"]},
            {"name": "Stage 2 Verify", "stage_type": "verify", "participants": ["dsh"]},
        ])
        self.assertEqual(len(stages), 2)

        with self._patch_ready():
            step1 = reconcile_and_advance_pipeline(self.bus, mid)
            self.assertEqual(step1["action"], "started_stage")
            self.assertEqual(len(step1["dispatch_packets"]), 1)
            self.assertTrue(step1["dispatch_packets"][0]["read_only"])

            job1 = self.bus.list_jobs(mid)[0]
            self.bus.send_message(
                sender="codex",
                recipient="user",
                kind="reply",
                thread_id=tid,
                in_reply_to=job1["request_message_id"],
                body="Stage 1 confirmed metric = 42",
            )
            # Orchestrator tick reconciles Stage 1 and automatically starts Stage 2
            events = tick_orchestrator(self.bus, mission_id=mid)
            self.assertTrue(any(e["action"] == "pipeline_started_stage" for e in events))

            jobs = self.bus.list_jobs(mid)
            self.assertEqual(len(jobs), 2)
            req2 = self.bus.get_message(jobs[1]["request_message_id"])
            self.assertIn("Stage 1 confirmed metric = 42", req2["body"])

            self.bus.send_message(
                sender="dsh",
                recipient="user",
                kind="reply",
                thread_id=tid,
                in_reply_to=jobs[1]["request_message_id"],
                body="Stage 2 verified metric = 42",
            )
            step3 = reconcile_and_advance_pipeline(self.bus, mid)
            self.assertEqual(step3["action"], "pipeline_completed")
            final_stages = list_pipeline_stages(self.bus, mid)
            self.assertTrue(all(s["status"] == "completed" for s in final_stages))
            # Mission status must advance to ready_to_approve on pipeline completion
            self.assertEqual(self.bus.get_mission(mid)["status"], "ready_to_approve")

    def test_pipeline_failed_stage_halts_advancement_even_after_list_stages(self) -> None:
        m = self.bus.create_mission(
            title="Pipeline Failure Halt",
            brief={"goal": "Verify failed stage halts pipeline"},
            participants=["codex", "dsh"],
        )
        mid, tid = m["mission_id"], m["thread_id"]
        self.bus.save_mission_policy(mid, workflow_mode="pipeline", auto_advance=True)
        create_pipeline_stages(self.bus, mid, [
            {"name": "Stage 1", "stage_type": "proposal", "participants": ["codex"]},
            {"name": "Stage 2", "stage_type": "verify", "participants": ["dsh"]},
        ])
        with self._patch_ready():
            step1 = reconcile_and_advance_pipeline(self.bus, mid)
            self.assertEqual(step1["action"], "started_stage")
            job1 = self.bus.list_jobs(mid)[0]
            # Simulate delivery failure for Stage 1
            self.bus.send_message(
                sender="codex",
                recipient="user",
                kind="status",
                thread_id=tid,
                in_reply_to=job1["request_message_id"],
                subject="[codex 执行失败]",
                body="host error",
                allow_duplicate=True,
            )
            # Simulate a UI poll calling list_pipeline_stages BEFORE advance/tick runs
            polled = list_pipeline_stages(self.bus, mid)
            self.assertEqual(polled[0]["status"], "failed")
            self.assertEqual(polled[1]["status"], "pending")

            # Pipeline advance must halt with stage_failed and NEVER dispatch Stage 2
            res = reconcile_and_advance_pipeline(self.bus, mid)
            self.assertFalse(res["ok"])
            self.assertEqual(res["action"], "stage_failed")
            self.assertEqual(self.bus.get_mission(mid)["status"], "proposal_failed")
            self.assertEqual(len(self.bus.list_jobs(mid)), 1)
            self.assertEqual(list_pipeline_stages(self.bus, mid)[1]["status"], "pending")

    def test_mcp_workflow_authorization_prevents_spoofing_hijack_and_self_dispatch(self) -> None:
        m = self.bus.create_mission(
            title="Authz Guard",
            brief={"goal": "Verify actor authorization"},
            participants=["codex", "dsh", "antigravity"],
        )
        mid = m["mission_id"]
        self.bus.update_mission(mid, lead="antigravity")

        # Non-lead peer cannot overwrite stages or advance pipeline (directly OR via bridge_dispatch_mission)
        with self.assertRaisesRegex(ValueError, "无权"):
            create_pipeline_stages(self.bus, mid, [{"name": "Hijack", "participants": ["codex"]}], actor="dsh")
        with self.assertRaisesRegex(ValueError, "无权"):
            reconcile_and_advance_pipeline(self.bus, mid, actor="dsh")
        self.bus.save_mission_policy(mid, workflow_mode="pipeline")
        mcp_dsh = BridgeMCPServer("dsh", db_path=str(self.db))
        with self.assertRaisesRegex(ValueError, "无权"):
            mcp_dsh._dispatch_tool("bridge_dispatch_mission", {"mission_id": mid, "phase": "proposal"})

        # Lead can create stages, but cannot self-dispatch via MCP
        stages = create_pipeline_stages(self.bus, mid, [{"name": "SelfStage", "participants": ["antigravity"]}], actor="antigravity")
        self.assertEqual(len(stages), 1)
        with self._patch_ready():
            with self.assertRaisesRegex(ValueError, "向自身派发"):
                reconcile_and_advance_pipeline(self.bus, mid, actor="antigravity")

        # Non-lead cannot create subtasks; lead cannot self-dispatch subtask; non-assignee cannot update subtask
        with self.assertRaisesRegex(ValueError, "无权"):
            create_subtask(self.bus, mid, title="Rogue", assignee="codex", created_by="dsh")
        with self._patch_ready():
            with self.assertRaisesRegex(ValueError, "向自身派发"):
                create_subtask(self.bus, mid, title="SelfSub", assignee="antigravity", created_by="antigravity", dispatch=True)
            created = create_subtask(
                self.bus, mid, title="Legit", assignee="codex", created_by="antigravity", dispatch=True
            )["subtask"]
        # Sender on bus must be the actual lead actor, NOT spoofed as "user"
        req_msg = self.bus.get_message(created["request_message_id"])
        self.assertEqual(req_msg["sender"], "antigravity")
        with self.assertRaisesRegex(ValueError, "无权"):
            update_subtask(self.bus, mid, created["subtask_id"], status="completed", actor="dsh")
        # Ended mission blocks subtask mutations
        self.bus.update_mission(mid, status="cancelled")
        with self.assertRaisesRegex(ValueError, "任务已结束"):
            update_subtask(self.bus, mid, created["subtask_id"], status="completed", actor="user")

    def test_master_slave_subtasks_dispatch_and_reconcile(self) -> None:
        m = self.bus.create_mission(
            title="Master Slave",
            brief={"goal": "Split checks"},
            participants=["codex", "dsh"],
        )
        mid, tid = m["mission_id"], m["thread_id"]
        with self._patch_ready():
            root_sub = create_subtask(
                self.bus, mid, title="Root audit", assignee="codex", description="Audit core", dispatch=True
            )["subtask"]
            child_sub = create_subtask(
                self.bus, mid, title="Math check", assignee="dsh",
                parent_subtask_id=root_sub["subtask_id"], dispatch=True,
            )["subtask"]
        self.assertEqual(root_sub["status"], "dispatched")
        self.assertEqual(child_sub["parent_subtask_id"], root_sub["subtask_id"])

        self.bus.send_message(
            sender="dsh",
            recipient="user",
            kind="reply",
            thread_id=tid,
            in_reply_to=child_sub["request_message_id"],
            body="Formula verified exactly",
        )
        listed = list_subtasks(self.bus, mid)
        self.assertEqual(listed["counts"]["completed"], 1)
        self.assertEqual(listed["counts"]["dispatched"], 1)
        updated = update_subtask(self.bus, mid, root_sub["subtask_id"], status="cancelled")["subtask"]
        self.assertEqual(updated["status"], "cancelled")

    def test_dispute_arbitration_blocks_self_arbitration_and_dispatches_independent_peer(self) -> None:
        m = self.bus.create_mission(
            title="Arbitration",
            brief={"goal": "Resolve opposing claims"},
            participants=["codex", "dsh", "antigravity"],
        )
        mid, tid = m["mission_id"], m["thread_id"]
        msg_a = self.bus.send_message(sender="codex", recipient="user", kind="proposal", thread_id=tid, body="Period is 1ms")
        msg_b = self.bus.send_message(sender="dsh", recipient="user", kind="proposal", thread_id=tid, body="Period is 2ms")
        ca = create_claim(self.bus, mid, source_message_id=msg_a["message_id"], claim_text="1ms")
        cb = create_claim(self.bus, mid, source_message_id=msg_b["message_id"], claim_text="2ms")
        entry = add_ledger_entry(
            self.bus, mid, category="disagreement", summary="Timer period conflict",
            claim_pair=[ca["claim_id"], cb["claim_id"]], verification_method="Compute 72MHz/(72*1000)",
        )

        # Agent cannot assign one of the disputed authors as arbitrator
        with self.assertRaisesRegex(ValueError, "不可指定争议双方作者"):
            dispatch_dispute_arbitration(
                self.bus, mid, entry["entry_id"], arbitrator="codex", actor="dsh"
            )

        with self._patch_ready():
            res = dispatch_dispute_arbitration(
                self.bus, mid, entry["entry_id"], arbitrator="antigravity", actor="codex"
            )
            # Duplicate concurrent arbitration on the same unresolved dispute must be rejected
            with self.assertRaisesRegex(ValueError, "正在进行中的仲裁任务"):
                dispatch_dispute_arbitration(
                    self.bus, mid, entry["entry_id"], arbitrator="antigravity", actor="user"
                )
        self.assertTrue(res["ok"])
        self.assertTrue(res["independent_arbitrator"])
        self.assertTrue(res["human_confirmation_required"])
        self.assertIn("Compute 72MHz/(72*1000)", res["request_message"]["body"])

        # Also test MCP tool dispatch and arbitration stage settlement upon reply
        mcp = BridgeMCPServer("antigravity", db_path=str(self.db))
        listed = mcp._dispatch_tool("bridge_manage_subtasks", {"mission_id": mid, "action": "list_stages"})
        self.assertTrue(listed["ok"])
        self.assertEqual(listed["stages"][-1]["stage_type"], "arbitration")
        self.assertEqual(listed["stages"][-1]["status"], "running")

        # Once arbitrator replies, list_pipeline_stages settles the arbitration stage to completed
        self.bus.send_message(
            sender="antigravity",
            recipient="codex",
            kind="reply",
            thread_id=tid,
            in_reply_to=res["request_message"]["message_id"],
            body="Verified formula: 72MHz/(72*1000) = 1kHz => period is 1ms (supports A).",
        )
        settled = list_pipeline_stages(self.bus, mid)
        self.assertEqual(settled[-1]["status"], "completed")
        self.assertIn("period is 1ms", settled[-1]["output_summary"])

    def test_preset_resolver_enforces_mode_and_review_consistency(self) -> None:
        p = resolve_preset_policy(preset="cost_saving")
        self.assertEqual((p["workflow_mode"], p["include_review"], p["max_reply_chars"]), ("quick_review", False, 1200))
        # Turning on review on quick_review elevates cleanly to full_team
        p2 = resolve_preset_policy(workflow_mode="quick_review", include_review=True)
        self.assertEqual(p2["workflow_mode"], "full_team")
        self.assertTrue(p2["include_review"])

    def test_master_slave_end_to_end_orchestration(self) -> None:
        from bridge_missions import start_proposals

        m = self.bus.create_mission(
            title="Master-Slave Demo",
            brief={"goal": "Verify master decompose -> subtasks -> synthesis"},
            participants=["antigravity", "codex", "dsh"],
        )
        mid, tid = m["mission_id"], m["thread_id"]
        self.bus.save_mission_policy(mid, workflow_mode="master_slave", auto_advance=True, preferred_lead="antigravity")

        with self._patch_ready():
            # Phase 1: start_proposals dispatches ONLY master_decompose to the lead (not all members)
            r0 = start_proposals(self.bus, mid, queue_if_sync_only=True)
            self.assertTrue(r0["ok"])
            self.assertEqual(r0["action"], "started_master_decompose")
            self.assertEqual(r0["lead"], "antigravity")
            self.assertEqual(len(r0["dispatch_packets"]), 1)
            self.assertEqual(r0["dispatch_packets"][0]["stage"], "master_decompose")

            # Lead creates & dispatches two read-only subtasks to subordinate workers
            s1 = create_subtask(self.bus, mid, title="Hardware pin check", assignee="codex", created_by="antigravity", dispatch=True, queue_if_sync_only=True)
            s2 = create_subtask(self.bus, mid, title="Math overflow check", assignee="dsh", created_by="antigravity", dispatch=True, queue_if_sync_only=True)
            self.assertTrue(s1["ok"] and s2["ok"])
            self.assertEqual(s1["dispatch_packet"]["stage"], f"subtask:{s1['subtask']['subtask_id']}")

            # While subtasks are still pending/dispatched, tick_orchestrator waits
            ev_wait = tick_orchestrator(self.bus, mission_id=mid)
            self.assertEqual(ev_wait, [])

            # Both workers reply to their subtasks
            self.bus.send_message(
                sender="codex", recipient="antigravity", kind="reply", thread_id=tid,
                in_reply_to=s1["subtask"]["request_message_id"], body="PA5 TIM2_CH1 verified clean."
            )
            self.bus.send_message(
                sender="dsh", recipient="antigravity", kind="reply", thread_id=tid,
                in_reply_to=s2["subtask"]["request_message_id"], body="Prescaler arithmetic verified 1kHz."
            )

            # Next tick reconciles subtasks and automatically dispatches master_synthesis to lead
            ev_synth = tick_orchestrator(self.bus, mission_id=mid)
            self.assertTrue(any(e["action"] == "started_master_synthesis" for e in ev_synth), ev_synth)
            synth_job = next(j for j in self.bus.list_jobs(mid) if j["phase"] == "master_synthesis")
            self.assertEqual(synth_job["agent"], "antigravity")

            # Lead replies to synthesis -> orchestrator transitions to ready_to_approve and auto-approves read-only charter
            self.bus.send_message(
                sender="antigravity", recipient="user", kind="reply", thread_id=tid,
                in_reply_to=synth_job["request_message_id"], body="Consolidated checklist: both subtasks verified."
            )
            ev_done = tick_orchestrator(self.bus, mission_id=mid)
            self.assertTrue(any(e["action"] == "approved_charter" for e in ev_done), ev_done)
            self.assertEqual(self.bus.get_mission(mid)["status"], "executing")

    def test_unified_dispatch_packets_across_main_paths(self) -> None:
        from bridge_missions import approve_charter, collect_phase_messages, start_peer_reviews, start_proposals
        import mesh_directives

        m = self.bus.create_mission(
            title="Dispatch Packet Parity",
            brief={"goal": "Verify build_dispatch_packet on every main path"},
            participants=["codex", "dsh"],
        )
        mid, tid = m["mission_id"], m["thread_id"]
        self.bus.save_mission_policy(mid, workflow_mode="full_team", include_review=True)
        with self._patch_ready():
            p_res = start_proposals(self.bus, mid, queue_if_sync_only=True)
            self.assertTrue(p_res["ok"])
            self.assertEqual(len(p_res["dispatch_packets"]), 2)
            self.assertEqual({p["stage"] for p in p_res["dispatch_packets"]}, {"proposal"})

            # Reply both proposals so we can test review packets
            for job in p_res["jobs"]:
                self.bus.send_message(
                    sender=job["agent"], recipient="user", kind="reply", thread_id=tid,
                    in_reply_to=job["request_message_id"], body=f"Proposal by {job['agent']}",
                )
            collect_phase_messages(self.bus, self.bus.get_mission(mid))
            r_res = start_peer_reviews(self.bus, mid, queue_if_sync_only=True)
            self.assertTrue(r_res["ok"])
            self.assertEqual(len(r_res["dispatch_packets"]), 2)
            self.assertEqual({p["stage"] for p in r_res["dispatch_packets"]}, {"review"})
            for job in r_res["jobs"]:
                self.bus.send_message(
                    sender=job["agent"], recipient="user", kind="reply", thread_id=tid,
                    in_reply_to=job["request_message_id"], body=f"Review by {job['agent']}",
                )
            collect_phase_messages(self.bus, self.bus.get_mission(mid))

            c_res = approve_charter(
                self.bus, mid, lead="codex",
                members=[{"agent": "codex", "role": "lead"}, {"agent": "dsh", "role": "peer"}],
                queue_if_sync_only=True,
            )
            self.assertTrue(c_res["ok"])
            self.assertEqual(c_res["dispatch_packet"]["stage"], "charter_handoff")
            self.assertEqual(c_res["dispatch_packet"]["agent_id"], "codex")

            # Directive followup packet
            d_res = mesh_directives.send(self.bus, {"thread_id": tid, "recipient": "codex", "body": "Check boundary"})
            self.assertTrue(d_res["ok"])
            self.assertEqual(d_res["dispatch_packets"][0]["stage"], "directive_followup")

            # MCP send_message packet
            mcp = BridgeMCPServer("codex", db_path=str(self.db))
            s_res = mcp._dispatch_tool("bridge_send_message", {"recipient": "dsh", "body": "Ping from codex", "thread_id": tid})
            self.assertTrue(s_res["ok"])
            self.assertEqual(s_res["dispatch_packet"]["stage"], "mcp:question")
            self.assertEqual(s_res["dispatch_packet"]["protocol_version"], "2.0")

    def test_dsh_write_capability_aligned_with_suggest_team(self) -> None:
        from mesh_orchestrator import suggest_team
        from mesh_readiness import _write_capability

        self.assertTrue(_write_capability("dsh")["supported"])
        readiness = {
            "antigravity": {"can_auto_accept": True, "state": "ready", "write_capability": _write_capability("antigravity")},
            "dsh": {"can_auto_accept": True, "state": "ready", "write_capability": _write_capability("dsh")},
        }
        plan = suggest_team({"participants": ["antigravity", "dsh"], "write": True, "description": "multi-file edit"}, readiness)
        self.assertEqual(plan["lead"], "dsh")

    def test_mcp_notifications_cancelled_kills_delegate_headless_subprocess(self) -> None:
        import io
        import json
        import shutil
        import threading
        import time
        from unittest import mock

        node_exe = shutil.which("node")
        if not node_exe:
            self.skipTest("node not available")
        dummy_dsh = self.root / "slow_dsh_bin.js"
        dummy_dsh.write_text("setTimeout(() => { console.log(JSON.stringify({type:'result',text:'late'})); }, 15000);\n", encoding="utf-8")

        fake_cfg = {
            "node_exe": node_exe,
            "dsh_entry": str(dummy_dsh),
            "dsh_home": str(self.root / "dsh_home"),
            "state_dir": str(self.root / "state"),
            "receipts_dir": str(self.root / "receipts"),
            "max_hops": 3,
            "default_timeout_sec": 30,
            "codex_open_completed": False,
        }
        Path(fake_cfg["dsh_home"]).mkdir(parents=True, exist_ok=True)
        Path(fake_cfg["state_dir"]).mkdir(parents=True, exist_ok=True)
        Path(fake_cfg["receipts_dir"]).mkdir(parents=True, exist_ok=True)

        srv = BridgeMCPServer("antigravity", db_path=str(self.db))
        r_fd, w_fd = os.pipe()
        in_r = os.fdopen(r_fd, "rb", buffering=0)
        in_w = os.fdopen(w_fd, "wb", buffering=0)
        out_buf = io.BytesIO()

        def _feed() -> None:
            call_msg = {
                "jsonrpc": "2.0", "id": 77, "method": "tools/call",
                "params": {
                    "name": "bridge_delegate_headless",
                    "arguments": {
                        "target_harness": "dsh",
                        "question": "Slow test task",
                        "authorization_source": "unit test cancel",
                        "timeout_sec": 25,
                    },
                },
            }
            in_w.write((json.dumps(call_msg) + "\n").encode("utf-8"))
            in_w.flush()
            time.sleep(0.35)
            cancel_msg = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 77}}
            in_w.write((json.dumps(cancel_msg) + "\n").encode("utf-8"))
            in_w.flush()
            time.sleep(1.2)
            in_w.close()

        t0 = time.monotonic()
        with mock.patch("bridge_runners.get_config", return_value=fake_cfg):
            feeder = threading.Thread(target=_feed, daemon=True)
            feeder.start()
            srv.serve_stdio(in_r, out_buf)
            feeder.join(timeout=5)
        elapsed = time.monotonic() - t0
        in_r.close()

        self.assertLess(elapsed, 6.0, f"Cancelled delegate_headless took too long ({elapsed:.2f}s)")
        lines = [json.loads(x) for x in out_buf.getvalue().decode("utf-8").splitlines() if x.strip()]
        resp77 = next((r for r in lines if r.get("id") == 77), None)
        self.assertIsNotNone(resp77)
        self.assertEqual(resp77["error"]["code"], -32800)
        # Verify receipt marked cancelled and NO bogus reply posted
        with self.bus._connect() as conn:
            rec_row = conn.execute("SELECT status FROM delegation_receipts ORDER BY created_at DESC LIMIT 1").fetchone()
            reply_cnt = conn.execute("SELECT COUNT(*) FROM messages WHERE kind = 'reply'").fetchone()[0]
        self.assertIsNotNone(rec_row)
        self.assertEqual(rec_row["status"], "cancelled")
        self.assertEqual(reply_cnt, 0)

    def test_adapter_selftest_api_and_cli(self) -> None:
        from mesh_capabilities import run_adapter_selftest

        rep = run_adapter_selftest(agent_id="codex")
        self.assertTrue(rep["ok"], rep)
        names = {c["name"] for c in rep["checks"]}
        self.assertEqual(
            names,
            {"protocol_v2_negotiation_and_drift", "capability_contract_schema", "mcp_stdio_handshake", "host_adapter_and_acp_contract"},
        )
        self.assertTrue(all(c["ok"] for c in rep["checks"]))


if __name__ == "__main__":
    unittest.main()
