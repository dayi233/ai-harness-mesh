"""Collect bounded, numeric host reports. Never estimate a missing token count or price."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import logging
import math
import sqlite3
import time


def tokens(n):
    return n if type(n) is int and 0 <= n <= 10**12 else None


def dollars(n):
    if type(n) not in (float, int) or not 0 <= n <= 10**8 or not math.isfinite(n):
        return None
    try:
        return str(Decimal(str(n)))
    except InvalidOperation:
        return None


def _read(row, key):
    return row.get(key) if isinstance(row, dict) else None


class HostUsage:
    """Accumulate per-invocation CLI statistics. Never persist raw host events."""
    def __init__(self, agent):
        self.agent = agent
        self._entries = {}
        self.incomplete = False

    def feed(self, event):
        if not isinstance(event, dict):
            return
        kind = event.get("type")
        if self.agent in ("claude-code", "qwen-code", "codebuddy", "cursor", "gemini-cli") and kind == "result":
            usage = event.get("usage") or event.get("stats")
            total = tokens(_read(usage, "total_tokens"))
            if total is None:
                total = tokens(_read(usage, "totalTokens"))
            if total is None and isinstance(usage, dict):
                parts = [tokens(usage.get(k)) for k in ("input_tokens", "output_tokens")]
                if None in parts:
                    parts = [tokens(usage.get(k)) for k in ("inputTokens", "outputTokens")]
                if None not in parts:
                    extra = [tokens(usage.get(k, 0)) for k in ("cache_creation_input_tokens", "cache_read_input_tokens")]
                    if None not in extra:
                        total = tokens(sum(parts) + sum(extra))
            self._entries["result"] = total, dollars(event.get("total_cost_usd"))
        elif self.agent == "opencode" and kind in ("step_finish", "step-finish"):
            part = event.get("part")
            ident = _read(part, "id")
            if not isinstance(ident, str) or not ident or len(ident) > 256 or len(self._entries) >= 10000:
                self.incomplete = True
                return
            # OpenCode's explicit total includes cached tokens. Do not add them again.
            self._entries[ident] = (tokens(_read(part.get("tokens"), "total")), dollars(part.get("cost")))
        elif self.agent == "minimax-code" and kind in ("turn.completed", "exec.completed"):
            payload = event.get("result") if (kind == "exec.completed" and isinstance(event.get("result"), dict)) else event
            if payload.get("usageIncomplete") is True:
                return
            usage = payload.get("usage")
            if isinstance(usage, dict):
                total = tokens(_read(usage, "totalTokens"))
                if total is None:
                    total = tokens(_read(usage, "total_tokens"))
                if total is None:
                    parts = [tokens(usage.get(k)) for k in ("input", "output")]
                    if None in parts:
                        parts = [tokens(usage.get(k)) for k in ("inputTokens", "outputTokens")]
                    if None not in parts:
                        extra = [tokens(usage.get(k, 0)) for k in ("cacheRead", "cacheWrite")]
                        if None not in extra:
                            total = tokens(sum(parts) + sum(extra))
                cost_obj = usage.get("cost")
                cost = dollars(_read(cost_obj, "total")) if isinstance(cost_obj, dict) else dollars(payload.get("total_cost_usd"))
                if total is not None or cost is not None:
                    self._entries["result"] = (total, cost)

    def result(self):
        if self.incomplete or not self._entries:
            return None
        counts, amounts = zip(*self._entries.values())
        count = tokens(sum(counts)) if None not in counts else None
        cost = str(sum(Decimal(x) for x in amounts)) if None not in amounts else None
        if count is None and cost is None:
            return None
        return dict(tokens=count, usd=cost, scope="turn")


def codex_usage(params, thread_id, turn_id):
    """The notification's 'total' is for the thread, not this individual model call."""
    if not thread_id or not turn_id or params.get("threadId") != thread_id or params.get("turnId") != turn_id:
        return None
    last = _read(params.get("tokenUsage"), "last")
    n = tokens(_read(last, "totalTokens"))
    return dict(tokens=n, usd=None, scope="last_request") if n is not None else None


def store_usage(bus, message_id, agent, report):
    """Bind once to the original request. A duplicate receipt cannot double-charge a task."""
    if agent not in (
        "claude-code", "opencode", "minimax-code", "qwen-code", "kimi-code",
        "gemini-cli", "codebuddy", "cursor", "codex",
    ) or not isinstance(report, dict):
        return False
    scope = report.get("scope")
    if scope != ("last_request" if agent == "codex" else "turn"):
        return False
    count = tokens(report.get("tokens"))
    amount = report.get("usd") if scope == "turn" else None
    if amount is not None:
        try:
            if type(amount) not in (str, int, float) or len(str(amount)) > 40:
                return False
            price = Decimal(str(amount))
            if not price.is_finite() or not 0 <= price <= 10**8 or price.as_tuple().exponent < -324:
                return False
            amount = str(price)
        except (ValueError, InvalidOperation):
            return False
    if amount is None and count is None:
        return False
    try:
        with bus._connect() as con:
            return con.execute("""
                INSERT OR IGNORE INTO usage_reports(message_id,scope,token_count,cost_usd,observed_at)
                SELECT message_id,?,?,?,? FROM messages
                WHERE message_id=? AND recipient=? AND delivery_status != 'withdrawn'
            """, (scope,count,amount,time.time(),message_id,agent)).rowcount == 1
    except sqlite3.Error:
        # Failure to store optional metrics must never replay a billable invocation.
        logging.getLogger(__name__).warning("Could not persist optional usage report")
        return False


def usage_for_mission(conn, thread_id, jobs=()):
    """Count task requests and handoffs, including retries, once each. Unknown is not zero."""
    rows = conn.execute("""
        SELECT m.recipient, m.message_id, m.authorization_source, u.scope, u.token_count, u.cost_usd FROM messages AS m
        LEFT JOIN usage_reports AS u ON u.message_id=m.message_id
        WHERE m.thread_id=? AND m.sender='user' AND m.recipient NOT IN ('broadcast','user')
          AND m.kind IN ('task_request','handoff','guidance','question')
          AND m.delivery_status != 'withdrawn'
    """, (thread_id,)).fetchall()

    # A headless runner may fail before it returns its request ID. It can also
    # have a pending request already in the thread while the job is running.
    linked = {j["request_message_id"] for j in jobs if j.get("request_message_id")}
    inflight = [(r["recipient"], r["authorization_source"]) for r in rows
                if r["message_id"] not in linked]
    for job in jobs:
        if job.get("request_message_id") or job.get("status") in ("withdrawn", "cancelled"):
            continue
        pair = (job["agent"], f"User Mission Console ({job.get('mission_id')}:{job['phase']})")
        if pair in inflight:
            inflight.remove(pair)
            continue
        rows.append(dict(recipient=job["agent"], scope=None, token_count=None, cost_usd=None))

    def summarize(group):
        full = [r["token_count"] for r in group if r["scope"]=="turn" and r["token_count"] is not None]
        partial = [r["token_count"] for r in group if r["scope"]=="last_request" and r["token_count"] is not None]
        prices = []
        for row in group:
            if row["scope"] != "turn" or row["cost_usd"] is None:
                continue
            try:
                price = Decimal(row["cost_usd"])
                if price.is_finite() and 0 <= price <= 10**8 and price.as_tuple().exponent >= -324:
                    prices.append(price)
            except (InvalidOperation, ValueError, TypeError):
                continue
        return dict(requests=len(group), token_reports=len(full), tokens_reported=sum(full) if full else None,
                    cost_reports=len(prices), usd_reported=str(sum(prices)) if prices else None,
                    last_request_reports=len(partial), last_request_tokens=sum(partial) if partial else None)

    result = summarize(rows)
    result["by_agent"] = {a:summarize([r for r in rows if r["recipient"]==a])
                          for a in sorted({r["recipient"] for r in rows})}
    return result
