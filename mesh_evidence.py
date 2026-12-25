"""Shared mission ledger, per-claim review, disagreement synthesis, and replacement handoff (1.7.x)."""
from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List, Optional

from bridge_bus import BridgeBus, check_compliance_and_secrets, may_read_mission

VALID_LEDGER_CATEGORIES = (
    "requirement_change",
    "decision",
    "disagreement",
    "assignment",
    "evidence",
    "next_step",
)

LEDGER_CATEGORY_LABELS: Dict[str, str] = {
    "requirement_change": "需求变更",
    "decision": "已决事项",
    "disagreement": "分歧点",
    "assignment": "分工",
    "evidence": "证据",
    "next_step": "后续步骤",
}

VALID_CLAIM_STATUSES = (
    "pending",
    "verified",
    "adopted",
    "rejected",
    "unreproducible",
)

CLAIM_STATUS_LABELS: Dict[str, str] = {
    "pending": "待验证",
    "verified": "已证实",
    "adopted": "已采纳",
    "rejected": "已驳回",
    "unreproducible": "暂不可复现",
}


def require_mission_actor(mission: Dict[str, Any], actor: str, action: str) -> None:
    """Enforce mission-scoped authorization for MCP agents and local console operator."""
    who = (actor or "").strip().lower()
    if who == "user":
        return
    creator = str((mission.get("brief") or {}).get("created_via_mcp_agent") or "").strip().lower()
    lead = str(mission.get("lead") or "").strip().lower()
    if action == "cancel":
        if who and who in (creator, lead):
            return
        raise ValueError(f"无权取消任务 '{mission['mission_id']}'：仅人类、任务创建方或当前主责可取消")
    if action == "manage_workflow":
        if who and who in (creator, lead):
            return
        raise ValueError(f"无权编排任务 '{mission['mission_id']}' 的阶段或子任务：仅人类、任务创建方或当前主责可操作")
    if action in ("dispatch", "request_acceptance", "create_claim", "add_ledger", "update_claim", "read_worktree", "read_mission"):
        if may_read_mission(mission, who):
            return
        raise ValueError(f"无权操作任务 '{mission['mission_id']}'：调用方 '{actor}' 不是本任务成员、创建方或主责")
    raise ValueError(f"未知的授权动作: {action}")


def _require_mission_and_optional_msg(
    bus: BridgeBus, mission_id: str, source_message_id: Optional[str], *, require_message: bool = False
) -> tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")
    msg = None
    if source_message_id:
        msg = bus.get_message(source_message_id)
        if not msg or msg["thread_id"] != mission["thread_id"]:
            raise ValueError("引用的消息不存在或不属于当前任务线程，已阻止跨任务混用")
    elif require_message:
        raise ValueError("必须关联当前任务线程内的原文消息 ID (source_message_id)")
    return mission, msg


# ------------------------------------------------------------------ Shared Mission Ledger
def add_ledger_entry(
    bus: BridgeBus,
    mission_id: str,
    *,
    category: str,
    summary: str,
    author: str = "user",
    source_message_id: Optional[str] = None,
    claim_pair: Optional[List[str]] = None,
    verification_method: str = "",
) -> Dict[str, Any]:
    cat = (category or "").strip().lower()
    if cat not in VALID_LEDGER_CATEGORIES:
        raise ValueError(f"无效的记录分类 '{category}'，可选: {VALID_LEDGER_CATEGORIES}")
    text = (summary or "").strip()
    if not text:
        raise ValueError("共享任务记录内容不能为空")
    if claim_pair is not None:
        if (cat != "disagreement" or not isinstance(claim_pair,list) or len(claim_pair) != 2
                or any(not isinstance(c,str) or not c for c in claim_pair) or claim_pair[0]==claim_pair[1]):
            raise ValueError("请选择本任务内的两条不同结论")
        if not isinstance(verification_method,str) or not 1 <= len(verification_method.strip()) <= 2000:
            raise ValueError("请填写最小验证步骤，最多 2000 字")
    check_compliance_and_secrets(payload_text=text + "\n" + str(verification_method or ""))
    mission, _ = _require_mission_and_optional_msg(bus, mission_id, source_message_id, require_message=False)
    actor = (author or "user").strip().lower()
    require_mission_actor(mission, actor, "add_ledger")

    entry_id = f"ldg_{uuid.uuid4().hex[:10]}"
    now = time.time()
    with bus.transaction() as conn:
        if claim_pair:
            n = conn.execute("""
                SELECT COUNT(*) FROM mission_claims AS c
                JOIN messages AS m ON c.source_message_id=m.message_id
                WHERE c.mission_id=? AND m.thread_id=? AND c.claim_id IN (?,?)
            """,(mission_id,mission["thread_id"],*claim_pair)).fetchone()[0]
            if n != 2:
                raise ValueError("请选择本任务内的两条不同结论")
        conn.execute(
            """
            INSERT INTO mission_ledger (entry_id, mission_id, category, summary, source_message_id, author, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (entry_id, mission_id, cat, text, source_message_id or None, (author or "user").strip().lower(), now),
        )
        if claim_pair:
            conn.execute("INSERT INTO mission_disputes(entry_id,claim_a,claim_b,verification_method) VALUES (?,?,?,?)",
                         (entry_id,*claim_pair,verification_method.strip()))
        row = conn.execute("SELECT * FROM mission_ledger WHERE entry_id = ?", (entry_id,)).fetchone()
    d = dict(row)
    if claim_pair:
        d.update(claim_pair=claim_pair, verification_method=verification_method.strip())
    d["category_label"] = LEDGER_CATEGORY_LABELS.get(d["category"], d["category"])
    return d


def list_ledger_entries(bus: BridgeBus, mission_id: str) -> List[Dict[str, Any]]:
    if not bus.get_mission(mission_id):
        raise ValueError(f"Mission '{mission_id}' not found.")
    with bus._connect() as conn:
        rows = conn.execute(
            """SELECT l.*, d.claim_a, d.claim_b, d.verification_method FROM mission_ledger l
               LEFT JOIN mission_disputes d ON d.entry_id=l.entry_id WHERE l.mission_id=?
               ORDER BY l.created_at ASC""",
            (mission_id,),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        a,b = d.pop("claim_a"),d.pop("claim_b")
        if a and b:
            d["claim_pair"]=[a,b]
        else:
            d.pop("verification_method",None)
        d["category_label"] = LEDGER_CATEGORY_LABELS.get(d["category"], d["category"])
        out.append(d)
    return out


def build_replacement_context(bus: BridgeBus, mission_id: str, *, max_entries: int = 12) -> str:
    """Build a strictly mission-scoped handoff summary for a replacement member."""
    entries = list_ledger_entries(bus, mission_id)[-max_entries:]
    claims = list_claims(bus, mission_id)
    by_id = {c["claim_id"]:c for c in claims}
    lines: List[str] = []
    if entries:
        lines.append("--- 共享任务记录（仅限本任务范围，含原文引用）---")
        for e in entries:
            ref = f" [引用 {e['source_message_id']}]" if e.get("source_message_id") else ""
            lines.append(f"- [{e['category_label']}] ({e['author']}){ref}: {e['summary']}")
            for cid in e.get("claim_pair",[]):
                c = by_id.get(cid)
                if c:
                    lines.append(f"  · {c['author_agent']} [{c['source_message_id']}] {c['claim_text'][:500]}")
            if e.get("verification_method"):
                lines.append("  · 最小验证步骤 " + e["verification_method"])
    if claims:
        lines.append("--- 已拆分的分结论审核进度 ---")
        for c in claims[-12:]:
            lines.append(
                f"- [{c['status_label']}] ({c['author_agent']} / {c['source_message_id']}): {c['claim_text']}"
                + (f" | 验证方法: {c['verification_method']}" if c.get("verification_method") else "")
            )
    return "\n".join(lines)


# ------------------------------------------------------------------ Per-Claim Review
def create_claim(
    bus: BridgeBus,
    mission_id: str,
    *,
    source_message_id: str,
    claim_text: str,
    status: str = "pending",
    rationale: str = "",
    verification_method: str = "",
    reviewed_by: str = "",
) -> Dict[str, Any]:
    st = (status or "pending").strip().lower()
    if st not in VALID_CLAIM_STATUSES:
        raise ValueError(f"无效的结论状态 '{status}'，可选: {VALID_CLAIM_STATUSES}")
    text = (claim_text or "").strip()
    if not text:
        raise ValueError("结论正文不能为空")
    check_compliance_and_secrets(payload_text="\n".join([text, rationale or "", verification_method or ""]))
    mission, msg = _require_mission_and_optional_msg(bus, mission_id, source_message_id, require_message=True)
    assert msg is not None
    actor = (reviewed_by or "user").strip().lower()
    require_mission_actor(mission, actor, "create_claim")
    if actor != "user" and st in ("verified", "adopted"):
        raise ValueError("智能体创建分结论时不可直接标记为已证实或已采纳，须保持待验证")

    claim_id = f"clm_{uuid.uuid4().hex[:10]}"
    now = time.time()
    with bus.transaction() as conn:
        conn.execute(
            """
            INSERT INTO mission_claims (
                claim_id, mission_id, source_message_id, author_agent, claim_text,
                status, rationale, verification_method, reviewed_by, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                claim_id,
                mission_id,
                source_message_id,
                msg["sender"],
                text,
                st,
                (rationale or "").strip(),
                (verification_method or "").strip(),
                (reviewed_by or "").strip().lower(),
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM mission_claims WHERE claim_id = ?", (claim_id,)).fetchone()
    d = dict(row)
    d["status_label"] = CLAIM_STATUS_LABELS.get(d["status"], d["status"])
    return d


def update_claim_status(
    bus: BridgeBus,
    mission_id: str,
    claim_id: str,
    *,
    status: str,
    rationale: Optional[str] = None,
    verification_method: Optional[str] = None,
    reviewed_by: str = "user",
    expected_updated_at: Optional[float] = None,
) -> Dict[str, Any]:
    st = (status or "").strip().lower()
    notes_only = not st and reviewed_by == "user" and expected_updated_at is not None
    if not notes_only and st not in VALID_CLAIM_STATUSES:
        raise ValueError(f"无效的结论状态 '{status}'，可选: {VALID_CLAIM_STATUSES}")
    check_compliance_and_secrets(payload_text="\n".join([rationale or "", verification_method or ""]))
    mission = bus.get_mission(mission_id)
    if not mission:
        raise ValueError(f"Mission '{mission_id}' not found.")
    reviewer = (reviewed_by or "user").strip().lower()
    require_mission_actor(mission, reviewer, "update_claim")
    now = time.time()
    with bus.transaction() as conn:
        existing = conn.execute(
            "SELECT * FROM mission_claims WHERE claim_id = ? AND mission_id = ?",
            (claim_id, mission_id),
        ).fetchone()
        if not existing:
            raise ValueError(f"结论 '{claim_id}' 不存在或不属于任务 '{mission_id}'")
        if expected_updated_at is not None and expected_updated_at != existing["updated_at"]:
            raise ValueError("结论已更新，请刷新后重新核对")
        if notes_only:
            st = existing["status"]
        if reviewer != "user":
            if st == "adopted":
                raise ValueError("仅人类操作者可将分结论标记为已采纳 (adopted)")
            if st == "verified":
                lead = str(mission.get("lead") or "").strip().lower()
                if reviewer != lead:
                    raise ValueError("仅人类操作者或当前主责 (Lead) 可将他人结论标记为已证实 (verified)")
                if reviewer == str(existing["author_agent"] or "").strip().lower():
                    raise ValueError("禁止智能体自证自己提出的结论")
        new_rat = existing["rationale"] if rationale is None else rationale.strip()
        new_ver = existing["verification_method"] if verification_method is None else verification_method.strip()
        conn.execute(
            """
            UPDATE mission_claims
            SET status = ?, rationale = ?, verification_method = ?, reviewed_by = ?, updated_at = ?
            WHERE claim_id = ? AND mission_id = ?
            """,
            (st, new_rat, new_ver, existing["reviewed_by"] if notes_only else reviewer, now, claim_id, mission_id),
        )
        row = conn.execute("SELECT * FROM mission_claims WHERE claim_id = ?", (claim_id,)).fetchone()
    d = dict(row)
    d["status_label"] = CLAIM_STATUS_LABELS.get(d["status"], d["status"])
    return d


def list_claims(bus: BridgeBus, mission_id: str, *, source_message_id: Optional[str] = None) -> List[Dict[str, Any]]:
    if not bus.get_mission(mission_id):
        raise ValueError(f"Mission '{mission_id}' not found.")
    with bus._connect() as conn:
        if source_message_id:
            rows = conn.execute(
                "SELECT * FROM mission_claims WHERE mission_id = ? AND source_message_id = ? ORDER BY created_at ASC",
                (mission_id, source_message_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM mission_claims WHERE mission_id = ? ORDER BY created_at ASC",
                (mission_id,),
            ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["status_label"] = CLAIM_STATUS_LABELS.get(d["status"], d["status"])
        out.append(d)
    return out


def build_disagreement_summary(bus: BridgeBus, mission_id: str) -> Dict[str, Any]:
    """Synthesize unresolved disagreements, unverified claims, and minimal verification steps.

    Never treats majority vote as verification.
    """
    ledger = list_ledger_entries(bus, mission_id)
    claims = list_claims(bus, mission_id)
    disagreements = [e for e in ledger if e["category"] == "disagreement"]
    by_id = {c["claim_id"]:c for c in claims}
    for e in disagreements:
        # Only humans or participants explicitly link opposing positions.
        # Co-occurrence in a task or different votes never imply a conflict.
        if e.get("claim_pair"):
            e["positions"] = [by_id[cid] for cid in e["claim_pair"] if cid in by_id]
    counts = {k: 0 for k in VALID_CLAIM_STATUSES}
    for c in claims:
        counts[c["status"]] = counts.get(c["status"], 0) + 1
    needs_verification = [
        {
            "claim_id": c["claim_id"],
            "author_agent": c["author_agent"],
            "source_message_id": c["source_message_id"],
            "claim_text": c["claim_text"],
            "status": c["status"],
            "verification_method": c["verification_method"] or "待补充最小验证步骤（多数票不可替代实测）",
        }
        for c in claims
        if c["status"] in ("pending", "unreproducible")
    ]
    return {
        "mission_id": mission_id,
        "counts": counts,
        "disagreements": disagreements,
        "needs_verification": needs_verification,
        "majority_rule_disabled": True,
    }
