"""Desensitized 3-Mode Same-Task Comparison & STM32 Practice Regression (Roadmap P2.6 & §6).

Runs three desensitized benchmark tasks across `single`, `quick_review`, and `full_team`
in fresh isolated sessions on the real v2.0.0 Mesh engine (zero cross-session answer leakage),
plus a full desensitized STM32 practice regression (team suggestion, Antigravity sync-only
queue confirmation, async proposals, targeted guidance + withdrawal + explicit `applied_current`,
member replacement, linked claims + dispute arbitration, and human acceptance).
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bridge_bus import BridgeBus
from bridge_config import save_overrides
from bridge_missions import approve_charter, collect_phase_messages, mission_control, start_peer_reviews, start_proposals
import mesh_directives
from mesh_evidence import add_ledger_entry, build_disagreement_summary, create_claim, update_claim_status
from mesh_orchestrator import compute_mission_metrics, suggest_team, tick_orchestrator
from mesh_readiness import evaluate_all_readiness
from mesh_usage import store_usage
from mesh_workflows_v2 import dispatch_dispute_arbitration, list_pipeline_stages


TASKS = [
    {
        "id": "T1_simple_fix",
        "title": "库存增减逆算核对（简单修正）",
        "goal": "起初 32 件，入库 15 件，出库 9 件，核对期末数量并给出防重复入账规则。",
        "findings": {
            "single": [("codex", "入库后 47，期末 38，逆算 38+9-15=32；用唯一流水号幂等入账", "adopted")],
            "quick_review": [
                ("codex", "入库后 47，期末 38，逆算回 32；用唯一流水号去重", "adopted"),
                ("dsh", "补充并发写库时需加 UNIQUE(tx_id) 约束防双记", "verified"),
            ],
            "full_team": [
                ("codex", "入库后 47，期末 38，逆算回 32；用唯一流水号去重", "adopted"),
                ("dsh", "补充 UNIQUE(tx_id) 约束与事务隔离", "verified"),
                ("antigravity", "确认两者一致，无新增缺陷（单人即可完成）", "verified"),
            ],
        },
    },
    {
        "id": "T2_stm32_cross_domain",
        "title": "STM32 TIM2/DMA 时钟与数值滤波复核（跨领域复核）",
        "goal": "反重力复核硬件引脚与时钟树，DSH 复核定点滤波数学实现，Codex 汇总分歧与验证步骤。",
        "findings": {
            "single": [
                ("codex", "发现 APB1 2x 倍频导致 TIM2 时钟为 72MHz 而非 36MHz", "adopted"),
            ],
            "quick_review": [
                ("codex", "发现 APB1 2x 倍频导致 TIM2 实际 72MHz", "adopted"),
                ("antigravity", "发现 PA5 与 SPI1_SCK 复用冲突，建议改用 PA0 TIM2_CH1", "adopted"),
                ("dsh", "发现 Q15 IIR 累加器右移前存在 int16 溢出风险，需升级 int32", "adopted"),
            ],
            "full_team": [
                ("codex", "APB1 2x 倍频导致 TIM2 实际 72MHz", "adopted"),
                ("antigravity", "PA5 与 SPI1_SCK 复用冲突，建议改用 PA0", "adopted"),
                ("dsh", "Q15 IIR 累加器溢出需升 int32", "adopted"),
                ("codex", "互评检出 DMA 半传输中断未清除标志的竞态隐患", "adopted"),
                ("dsh", "互评检出未复现的晶振起振猜测（标记不可复现）", "unreproducible"),
            ],
        },
    },
    {
        "id": "T3_multifile_migration",
        "title": "多文件配置迁移与回退边界审查（多文件修改）",
        "goal": "核对 schema v1->v2 迁移、旧备份还原、符号链接拦截与工作树隔离合并。",
        "findings": {
            "single": [
                ("codex", "核对 schema_revision 表写入与幂等 CREATE TABLE IF NOT EXISTS", "adopted"),
            ],
            "quick_review": [
                ("codex", "核对 schema 幂等升级", "adopted"),
                ("dsh", "补充事务中途失败回滚检查与 WAL checkpoint 校验", "adopted"),
            ],
            "full_team": [
                ("codex", "核对 schema 幂等升级", "adopted"),
                ("dsh", "补充事务回滚与 WAL 校验", "adopted"),
                ("antigravity", "互评检出恢复前目标目录符号链接穿越风险并给出最小验证步骤", "adopted"),
            ],
        },
    },
]


def _run_mode(bus: BridgeBus, task: Dict[str, Any], mode: str) -> Dict[str, Any]:
    parts = ["codex"] if mode == "single" else ["codex", "dsh", "antigravity"]
    m = bus.create_mission(
        title=f"[{mode}] {task['title']}",
        brief={"goal": task["goal"], "scope": "read-only benchmark", "acceptance": "verified checklist"},
        participants=parts,
    )
    mid, tid = m["mission_id"], m["thread_id"]
    bus.save_mission_policy(
        mid,
        workflow_mode=mode,
        include_review=(mode == "full_team"),
        anonymous_review=(mode == "full_team"),
        auto_advance=True,
        preferred_lead="codex",
    )

    t0 = time.monotonic()
    p_res = start_proposals(bus, mid, queue_if_sync_only=True)
    assert p_res["ok"], p_res
    token_table = {"codex": 420, "dsh": 510, "antigravity": 480}
    reply_by_agent: Dict[str, str] = {}
    for job in p_res["jobs"]:
        ag = job["agent"]
        time.sleep(0.01)
        rep = bus.send_message(
            sender=ag,
            recipient="user",
            kind="reply",
            thread_id=tid,
            in_reply_to=job["request_message_id"],
            body=f"[{mode} proposal] {ag}: completed analysis for {task['id']}",
        )
        reply_by_agent[ag] = rep["message_id"]
        if ag == "codex":
            store_usage(bus, job["request_message_id"], ag, {"tokens": token_table[ag], "scope": "last_request"})

    tick_orchestrator(bus, mission_id=mid)
    if mode == "full_team":
        rev_jobs = [j for j in bus.list_jobs(mid) if j["phase"] == "review" and j["status"] == "awaiting_reply"]
        assert len(rev_jobs) == 3, rev_jobs
        for job in rev_jobs:
            ag = job["agent"]
            time.sleep(0.01)
            bus.send_message(
                sender=ag,
                recipient="user",
                kind="reply",
                thread_id=tid,
                in_reply_to=job["request_message_id"],
                body=f"[peer review] {ag}: cross-checked peer findings for {task['id']}",
            )
            if ag == "codex":
                store_usage(bus, job["request_message_id"], ag, {"tokens": 310, "scope": "last_request"})
        tick_orchestrator(bus, mission_id=mid)

    # Record distinct verified/adopted/unreproducible claims per task+mode
    for ag, text, status in task["findings"][mode]:
        src_id = reply_by_agent.get(ag) or next(iter(reply_by_agent.values()))
        c = create_claim(bus, mid, source_message_id=src_id, claim_text=text, reviewed_by=ag)
        update_claim_status(bus, mid, c["claim_id"], status=status, rationale="bench verification", reviewed_by="user")

    # Lead submits final receipt & human resolves
    cur = bus.get_mission(mid)
    assert cur["status"] == "executing", cur["status"]
    thread = bus.get_thread(tid, after_seq=0)
    handoff = next(x for x in reversed(thread["messages"]) if x["kind"] == "handoff")
    receipt = bus.send_message(
        sender="codex",
        recipient="user",
        kind="reply",
        thread_id=tid,
        in_reply_to=handoff["message_id"],
        body=f"Final {mode} deliverable for {task['id']}",
    )
    mission_control(bus, mid, "resolve", receipt=receipt["message_id"])
    metrics = compute_mission_metrics(bus, mid)
    return {
        "task_id": task["id"],
        "mode": mode,
        "participants": len(parts),
        "phase_requests": metrics["phase_requests"],
        "handoffs": metrics["handoffs"],
        "verified_findings": metrics["human_verified_findings_count"],
        "unreproducible": metrics["claims_by_status"]["unreproducible"],
        "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
        "token_usage": metrics["token_usage"],
        "estimated_cost": metrics["estimated_cost"],
    }


def _run_stm32_practice_regression(bus: BridgeBus) -> Dict[str, Any]:
    """Desensitized STM32 practice regression covering all roadmap scenarios."""
    bus.register_agent(agent_id="minimax-code", display_name="MiniMax Code", transport="cli_stream")
    for aid in ("codex", "dsh", "minimax-code"):
        bus.touch_presence(aid, status="online", note="stm32-regression")
    # Antigravity is sync-only (online heartbeat, active dispatch OFF)
    os.environ.pop("AI_BRIDGE_ANTIGRAVITY_AUTODISPATCH", None)
    bus.touch_presence("antigravity", status="listening", note="sync-only")
    save_overrides({"agy_autodispatch": False})

    readiness = evaluate_all_readiness(bus, ["antigravity", "codex", "dsh", "minimax-code"])
    assert readiness["antigravity"]["state"] == "sync_only", readiness["antigravity"]

    # 1. Editable team suggestion excludes sync-only agent automatically
    team_plan = suggest_team(
        {"participants": ["antigravity", "codex", "dsh"], "description": "跨模块 STM32 硬件与数学实现独立复核"},
        readiness,
    )
    assert "antigravity" in team_plan["excluded"]

    # 2. Dispatching to sync-only Antigravity prompts queue_confirmation first (no silent stall)
    m = bus.create_mission(
        title="STM32 脱敏实践回归",
        brief={"goal": "反重力复核硬件配置，DSH 复核数学实现，Codex 汇总分歧与验证办法"},
        participants=["antigravity", "codex", "dsh"],
    )
    mid, tid = m["mission_id"], m["thread_id"]
    blocked = start_proposals(bus, mid, queue_if_sync_only=False)
    assert blocked.get("queue_confirmation") is True

    # 3. User confirms queueing -> async proposals dispatched
    started = start_proposals(bus, mid, queue_if_sync_only=True)
    assert started["ok"] and len(started["dispatch_packets"]) == 3

    # 4. Targeted guidance + withdrawal + explicit `applied_current` report
    g1 = mesh_directives.send(bus, {"thread_id": tid, "recipient": "selected", "recipients": ["dsh"], "team": ["antigravity", "codex", "dsh"], "body": "重点检查 Q15 移位溢出"})
    g2 = mesh_directives.send(bus, {"thread_id": tid, "recipient": "selected", "recipients": ["codex"], "team": ["antigravity", "codex", "dsh"], "body": "临时撤回测试指令"})
    assert mesh_directives.withdraw(bus, {"thread_id": tid, "message_id": g2["message"]["message_id"]})["ok"]
    mesh_directives.report_effect(
        bus, "dsh",
        {"in_reply_to": g1["message"]["message_id"], "guidance_effect": "applied_current", "body": "已在本轮核查 Q15 累加器位宽"},
    )

    # 5. Replace sync-only member (`antigravity` -> `minimax-code`) mid-flight with replacement handoff
    agy_job = next(j for j in started["jobs"] if j["agent"] == "antigravity")
    rep_res = mission_control(bus, mid, "replace", job_id=agy_job["job_id"], replacement="minimax-code", queue_if_sync_only=True)
    assert rep_res["ok"]

    # 6. Proposals complete -> linked opposing claims -> independent dispute arbitration
    active_jobs = [j for j in bus.list_jobs(mid) if j["phase"] == "proposal" and j["status"] == "awaiting_reply"]
    replies = {}
    for j in active_jobs:
        r = bus.send_message(
            sender=j["agent"], recipient="user", kind="reply", thread_id=tid,
            in_reply_to=j["request_message_id"], body=f"STM32 finding from {j['agent']}",
        )
        replies[j["agent"]] = r["message_id"]

    c_a = create_claim(bus, mid, source_message_id=replies["codex"], claim_text="TIM2 周期为 1ms (72MHz/72/1000)", reviewed_by="codex")
    c_b = create_claim(bus, mid, source_message_id=replies["dsh"], claim_text="TIM2 周期为 2ms (误按 36MHz 算)", reviewed_by="dsh")
    dispute = add_ledger_entry(
        bus, mid, category="disagreement", summary="TIM2 时钟频率与周期分歧", author="user",
        claim_pair=[c_a["claim_id"], c_b["claim_id"]], verification_method="读取 RCC_CFGR PPRE1 位确认 2x 倍频",
    )
    arb = dispatch_dispute_arbitration(bus, mid, dispute["entry_id"], arbitrator="minimax-code", actor="user", queue_if_sync_only=True)
    assert arb["ok"] and arb["independent_arbitrator"]
    bus.send_message(
        sender="minimax-code", recipient="user", kind="reply", thread_id=tid,
        in_reply_to=arb["request_message"]["message_id"], body="独立仲裁：PPRE1!=1 时定时器时钟 2x 倍频为 72MHz，支持结论 A。",
    )
    assert list_pipeline_stages(bus, mid)[-1]["status"] == "completed"
    update_claim_status(bus, mid, c_a["claim_id"], status="adopted", rationale="独立仲裁核实", reviewed_by="user")
    update_claim_status(bus, mid, c_b["claim_id"], status="rejected", rationale="遗漏 APB1 2x 倍频", reviewed_by="user")
    dis_summary = build_disagreement_summary(bus, mid)
    assert len(dis_summary["disagreements"]) == 1

    # 7. Reconcile proposal phase -> Charter approval & human acceptance
    collect_phase_messages(bus, bus.get_mission(mid))
    ch = approve_charter(
        bus, mid, lead="codex",
        members=[
            {"agent": "codex", "role": "主责汇总"},
            {"agent": "dsh", "role": "数学复核"},
            {"agent": "minimax-code", "role": "替补硬件复核与仲裁"},
        ],
        queue_if_sync_only=True,
    )
    assert ch["ok"]
    final_rep = bus.send_message(
        sender="codex", recipient="user", kind="reply", thread_id=tid,
        in_reply_to=ch["charter_message"]["message_id"], body="STM32 最终核验清单已完成。",
    )
    mission_control(bus, mid, "resolve", receipt=final_rep["message_id"])
    assert bus.get_mission(mid)["status"] == "resolved"
    return {
        "ok": True,
        "sync_only_confirmed": True,
        "targeted_guidance_applied": True,
        "withdrawal_verified": True,
        "replacement_verified": True,
        "arbitration_completed": True,
        "human_resolved": True,
    }


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="mesh-bench-") as td:
        home = Path(td).resolve()
        from soak_console import temporary_profiles
        from setup_bridge import install_antigravity_plugin

        temporary_profiles(home)
        install_antigravity_plugin()
        bus = BridgeBus(str(home / "bench.db"))
        for aid in ("codex", "dsh", "antigravity"):
            bus.touch_presence(aid, status="online", note="bench")
        os.environ.pop("AI_BRIDGE_ANTIGRAVITY_AUTODISPATCH", None)
        save_overrides({"agy_autodispatch": True})

        rows: List[Dict[str, Any]] = []
        for task in TASKS:
            for mode in ("single", "quick_review", "full_team"):
                rows.append(_run_mode(bus, task, mode))

        stm32 = _run_stm32_practice_regression(bus)
        print(json.dumps({"ok": True, "comparison": rows, "stm32_regression": stm32}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
