"""Console follow-ups share the adapters' ordinary durable, per-thread inboxes."""
from __future__ import annotations

import time

from mesh_inputs import staged_files, with_files


ORIGIN = "User Mesh follow-up"


def recipients(mission):
    charter = mission.get("charter") or {}
    if charter.get("members"):
        return [member["agent"] for member in charter["members"]]
    return mission["participants"]


def send(bus, payload):
    """Fan out to the confirmed team atomically. Never re-route a stale draft."""
    target = payload.get("recipient", "broadcast")
    thread = payload.get("thread_id")
    with staged_files(payload.get("files")) as files, bus.transaction() as conn:
        if thread and not conn.execute("SELECT 1 FROM threads WHERE thread_id=? AND status='open'", (thread,)).fetchone():
            raise ValueError("会话不存在或已归档")
        mission = bus.get_mission_by_thread(thread) if thread else None
        targets = [target]
        if mission:
            if mission["status"] in ("cancelled", "resolved"):
                raise ValueError("本次任务已结束，请新建任务")
            team = recipients(mission)
            if target == "broadcast":
                if payload.get("team") != team:
                    raise ValueError("请核对当前任务成员后再群发")
                targets = team
            elif target not in team:
                raise ValueError("接收方不在当前任务成员中，请重新选择")
        if not targets or len(set(targets)) != len(targets):
            raise ValueError("请核对接收方")
        body = with_files(payload["body"], files)
        messages = [
            bus.send_message(
                sender="user", recipient=agent, kind="question",
                subject="任务补充指令" if mission else "控制台指令",
                body=body, evidence=files, thread_id=thread,
                authorization_source=ORIGIN, allow_duplicate=True,
            ) for agent in targets
        ]
    return {"ok": True, "message": messages[0], "count": len(messages)}


def withdraw_pending(conn, thread, *, agent=None, message_id=None):
    """Only unclaimed, unread console directives can be withdrawn, never phase jobs."""
    result = conn.execute(
        """UPDATE messages SET delivery_status='withdrawn'
           WHERE thread_id=? AND sender='user' AND kind='question'
             AND authorization_source=? AND recipient!='broadcast'
             AND delivery_status='unread'
             AND (? IS NULL OR recipient=?)
             AND (? IS NULL OR message_id=?)
             AND NOT EXISTS (SELECT 1 FROM delivery_claims c
                             WHERE c.message_id=messages.message_id AND c.expires_at>?)""",
        (thread, ORIGIN, agent, agent, message_id, message_id, time.time()),
    )
    return result.rowcount


def withdraw(bus, payload):
    mid = payload.get("message_id")
    if not mid or not isinstance(mid, str):
        raise ValueError("请选择一条指令")
    with bus.transaction() as conn:
        if not withdraw_pending(conn, payload["thread_id"], message_id=mid):
            raise ValueError("只可撤回尚未被认领的补充指令，请刷新状态")
    return {"ok": True}


def annotate(bus, detail):
    """Show inbox state and explicit effective turn stage separately from final reply existence."""
    rows = [m for m in detail["messages"] if m["authorization_source"] == ORIGIN
            and m["sender"] == "user" and m["recipient"] != "broadcast"]
    if rows:
        tid = rows[0]["thread_id"]
        now = time.time()
        with bus._connect() as conn:
            claim_rows = conn.execute(
                """SELECT c.message_id, c.agent_id FROM delivery_claims c JOIN messages m USING(message_id)
                   WHERE m.thread_id=? AND c.expires_at>?""", (tid, now)
            ).fetchall()
        claimed = {r[0] for r in claim_rows}
        busy_agents = {str(r[1]).lower() for r in claim_rows}
        streams = detail.get("live_streams")
        if streams is None:
            streams = bus.list_live_streams(tid)
        for ls in (streams or []):
            if ls.get("agent_id"):
                busy_agents.add(str(ls["agent_id"]).lower())
        failures = {(m["in_reply_to"], m["sender"]) for m in detail["messages"]
                    if m["kind"] == "status" and ("失败" in m["subject"] or "异常" in m["subject"])}
        for msg in rows:
            status = msg["delivery_status"]
            if status == "unread" and msg["message_id"] in claimed:
                status = "claimed"
            if status != "replied" and (msg["message_id"], msg["recipient"]) in failures:
                status = "failed"
            msg["directive_status"] = status
            if status == "unread" and str(msg["recipient"]).lower() in busy_agents:
                msg["directive_stage"] = "next_turn"
            elif status == "unread":
                msg["directive_stage"] = "queued"
            elif status == "claimed":
                msg["directive_stage"] = "claimed"
            elif status == "read":
                msg["directive_stage"] = "read_in_progress"
            else:
                msg["directive_stage"] = status
    return detail
