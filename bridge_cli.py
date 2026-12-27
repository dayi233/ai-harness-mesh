"""Command-line interface for the 3-way AI Harness Bridge (Antigravity <-> Codex <-> DSH).

Supports both interactive agent shell usage (including Antigravity Reactive Wakeup background
`watch` tasks) and JSON file-driven delegation like Reconstruction-Workflow-Kit-2.0.0.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

from bridge_bus import VALID_KINDS, VALID_RECIPIENTS, VALID_REVIEW_STATUSES, BridgeBus
from bridge_config import VALID_AGENTS, get_config
from bridge_runners import ALLOWED_PERMISSION_MODES, delegate_headless_task


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _read_text_or_stdin(value: str) -> str:
    if value == "-":
        return sys.stdin.read()
    p = Path(value)
    if value.startswith("@") and Path(value[1:]).is_file():
        return Path(value[1:]).read_text(encoding="utf-8-sig")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=None, help="Optional SQLite DB path override.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # status
    sub.add_parser("status", help="Show bridge configuration, runtime paths, and unread counts.")
    p_diag = sub.add_parser("diagnostics", help="Print redacted diagnostics JSON or export a redacted .zip bundle.")
    p_diag.add_argument("--out", default=None, help="Optional output .zip path for a full redacted diagnostic bundle.")
    p_diag.add_argument("--include-logs", action="store_true", help="Include redacted desktop_app.log tail (off by default for privacy).")
    p_self = sub.add_parser("adapter-selftest", help="Run zero-billing Protocol v2 adapter & MCP self-test.")
    p_self.add_argument("--agent", default=None, help="Optional specific agent_id to test (omit to check all 20).")
    sub.add_parser("db-info", help="Check schema, integrity and counts without starting Mesh or upgrading the database.")
    backup = sub.add_parser("db-backup", help="Save a private, consistent SQLite backup to a new file.")
    backup.add_argument("destination", help="New database file in an existing private directory.")
    restore = sub.add_parser("db-restore", help="Verify and restore a private snapshot to a new, inactive file.")
    restore.add_argument("snapshot", help="Standalone database from db-backup.")
    restore.add_argument("destination", help="New database file. Existing files are never overwritten.")
    restore.add_argument("--sha256", help="Verify the original backup digest before restoring.")

    # send
    p_send = sub.add_parser("send", help="Send a structured message on the bus.")
    p_send.add_argument("--from", dest="sender", required=True)
    p_send.add_argument("--to", dest="recipient", required=True)
    p_send.add_argument("--kind", choices=list(VALID_KINDS), default="question")
    p_send.add_argument("--subject", default="")
    p_send.add_argument("--body", required=True, help="Message text, '-' for stdin, or '@path/to/file'.")
    p_send.add_argument("--thread", default=None)
    p_send.add_argument("--reply-to", default=None)
    p_send.add_argument("--auth", default="User interactive session")
    p_send.add_argument("--evidence-file", default=None, help="Optional JSON file containing evidence array.")
    p_send.add_argument("--allow-duplicate", action="store_true")

    # reply
    p_reply = sub.add_parser("reply", help="Reply to a specific message_id.")
    p_reply.add_argument("--from", dest="sender", required=True)
    p_reply.add_argument("--to-msg", required=True, help="Target message_id to answer.")
    p_reply.add_argument("--body", required=True, help="Reply text, '-' for stdin, or '@path/to/file'.")
    p_reply.add_argument("--subject", default="")
    p_reply.add_argument("--auth", default="Reply to authorized peer message")

    # inbox
    p_inbox = sub.add_parser("inbox", help="Fetch inbox for an agent.")
    p_inbox.add_argument("--agent", required=True)
    p_inbox.add_argument("--all", action="store_true", help="Include already-read messages.")
    p_inbox.add_argument("--thread", default=None)
    p_inbox.add_argument("--mark-read", action="store_true")
    p_inbox.add_argument("--limit", type=int, default=25)

    # watch (Reactive Wakeup listener for Antigravity or any registered agent!)
    p_watch = sub.add_parser(
        "watch",
        help="Block until at least one unread message arrives for --agent, print JSON, and exit 0.",
    )
    p_watch.add_argument("--agent", default="antigravity")
    p_watch.add_argument("--thread", default=None)
    p_watch.add_argument("--timeout", type=float, default=300.0)
    p_watch.add_argument("--mark-read", action="store_true")
    p_watch.add_argument("--direct-only", action="store_true", help="Ignore broadcast/guidance notifications and wake only on direct requests.")

    # consult
    p_consult = sub.add_parser("consult", help="Send a message to a live peer and wait for reply.")
    p_consult.add_argument("--from", dest="sender", required=True)
    p_consult.add_argument("--to", dest="recipient", required=True)
    p_consult.add_argument("--subject", default="")
    p_consult.add_argument("--body", required=True)
    p_consult.add_argument("--thread", default=None)
    p_consult.add_argument("--wait", type=float, default=120.0)
    p_consult.add_argument("--auth", default="User interactive consultation")

    # thread
    p_thread = sub.add_parser("thread", help="Inspect a thread and its messages.")
    p_thread.add_argument("thread_id")
    p_thread.add_argument("--after-seq", type=int, default=0)

    # threads
    p_threads = sub.add_parser("threads", help="List collaboration threads.")
    p_threads.add_argument("--status", choices=["open", "resolved", "archived"], default=None)
    p_threads.add_argument("--limit", type=int, default=20)

    # delegate (supports both CLI flags AND JSON request file like delegate_dsh.py!)
    p_del = sub.add_parser("delegate", help="Prepare or execute bounded headless delegation to codex or dsh.")
    p_del.add_argument("--from", dest="sender", default="antigravity")
    p_del.add_argument("--target", choices=["codex", "dsh"], help="Target harness (or set in --request-file).")
    p_del.add_argument("--request-file", default=None, help="Path to structured collaboration-request.json.")
    p_del.add_argument("--question", default=None, help="Question text, '-' for stdin, or '@file'.")
    p_del.add_argument("--auth", default=None, help="Authorization source.")
    p_del.add_argument("--thread", default=None, help="Thread ID for multi-turn session continuation.")
    p_del.add_argument("--no-resume", action="store_true", help="Start a fresh peer session even if thread has one.")
    p_del.add_argument("--workdir", default=None)
    p_del.add_argument("--permission-mode", choices=list(ALLOWED_PERMISSION_MODES), default=None)
    p_del.add_argument("--prepare-only", action="store_true", help="Only validate and write receipt; do not invoke model.")
    p_del.add_argument("--timeout", type=int, default=300)
    p_del.add_argument("--allow-duplicate", action="store_true")

    # review
    p_rev = sub.add_parser("review", help="Update review_status of a message.")
    p_rev.add_argument("message_id")
    p_rev.add_argument("review_status", choices=list(VALID_REVIEW_STATUSES))

    args = parser.parse_args()
    if args.cmd in ("db-info", "db-backup", "db-restore"):
        # Never construct BridgeBus here. Its normal startup applies schema migrations.
        from mesh_backup import copy_database, inspect_database
        try:
            if args.cmd == "db-restore":
                if args.db is not None:
                    parser.error("db-restore takes SNAPSHOT DESTINATION directly. Omit --db.")
                result = copy_database(args.snapshot, args.destination, restore=True, expected_sha256=args.sha256)
            else:
                path = args.db or get_config()["db_path"]
                result = inspect_database(path) if args.cmd == "db-info" else copy_database(path, args.destination)
        except (OSError, ValueError, sqlite3.Error) as exc:
            _print_json({"ok": False, "error": str(exc)})
            return 2
        _print_json(result)
        return 0
    if args.cmd == "adapter-selftest":
        from mesh_capabilities import run_adapter_selftest
        report = run_adapter_selftest(agent_id=args.agent)
        _print_json(report)
        return 0 if report.get("ok") else 1
    bus = BridgeBus(db_path=args.db)

    if args.cmd == "status":
        _print_json({"config": get_config(), "bus": bus.bus_summary()})
        return 0

    if args.cmd == "diagnostics":
        from mesh_diagnostics import build_redacted_diagnostics, export_diagnostic_bundle
        if args.out:
            _print_json(export_diagnostic_bundle(bus, args.out, include_logs=args.include_logs))
        else:
            _print_json(build_redacted_diagnostics(bus, include_logs=args.include_logs))
        return 0

    if args.cmd == "send":
        ev = json.loads(Path(args.evidence_file).read_text(encoding="utf-8-sig")) if args.evidence_file else None
        msg = bus.send_message(
            sender=args.sender,
            recipient=args.recipient,
            kind=args.kind,
            subject=args.subject,
            body=_read_text_or_stdin(args.body),
            thread_id=args.thread,
            in_reply_to=args.reply_to,
            evidence=ev,
            authorization_source=args.auth,
            allow_duplicate=args.allow_duplicate,
        )
        _print_json(msg)
        return 0

    if args.cmd == "reply":
        parent = bus.get_message(args.to_msg)
        if not parent:
            raise ValueError(f"Message '{args.to_msg}' not found.")
        msg = bus.send_message(
            sender=args.sender,
            recipient=parent["sender"],
            kind="reply",
            subject=args.subject or f"Re: {parent.get('subject', '')}".strip(),
            body=_read_text_or_stdin(args.body),
            thread_id=parent["thread_id"],
            in_reply_to=parent["message_id"],
            authorization_source=args.auth,
            allow_duplicate=True,
        )
        bus.ack_messages(args.sender, [parent["message_id"]])
        _print_json(msg)
        return 0

    if args.cmd == "inbox":
        msgs = bus.fetch_inbox(
            args.agent,
            unread_only=not args.all,
            thread_id=args.thread,
            mark_read=args.mark_read,
            limit=args.limit,
        )
        _print_json({"agent": args.agent, "count": len(msgs), "messages": msgs})
        return 0

    if args.cmd == "watch":
        msgs = bus.wait_for_inbox(
            args.agent,
            thread_id=args.thread,
            timeout_sec=args.timeout,
            mark_read=args.mark_read,
            direct_only=args.direct_only,
        )
        _print_json(
            {
                "agent": args.agent,
                "status": "received" if msgs else "timeout",
                "count": len(msgs),
                "messages": msgs,
            }
        )
        return 0

    if args.cmd == "consult":
        sent = bus.send_message(
            sender=args.sender,
            recipient=args.recipient,
            kind="question",
            subject=args.subject,
            body=_read_text_or_stdin(args.body),
            thread_id=args.thread,
            authorization_source=args.auth,
        )
        reply = bus.wait_for_reply(sent["message_id"], timeout_sec=args.wait)
        if reply:
            bus.ack_messages(args.sender, [reply["message_id"]])
            _print_json({"status": "replied", "sent": sent, "reply": reply})
        else:
            _print_json({"status": "queued_awaiting_reply", "sent": sent})
        return 0

    if args.cmd == "thread":
        _print_json(bus.get_thread(args.thread_id, after_seq=args.after_seq))
        return 0

    if args.cmd == "threads":
        items = bus.list_threads(status=args.status, limit=args.limit)
        _print_json({"count": len(items), "threads": items})
        return 0

    if args.cmd == "delegate":
        req_data: Dict[str, Any] = {}
        if args.request_file:
            req_data = json.loads(Path(args.request_file).read_text(encoding="utf-8-sig"))
        target = args.target or req_data.get("target_harness")
        question = (_read_text_or_stdin(args.question) if args.question else None) or req_data.get("question")
        auth = args.auth or req_data.get("authorization_source")
        perm = args.permission_mode or req_data.get("permission_mode", "read-only")
        if not target or not question or not auth:
            raise ValueError("delegate requires target_harness, question, and authorization_source (via flags or --request-file).")

        receipt = delegate_headless_task(
            bus,
            sender=args.sender,
            target_harness=target,
            question=question,
            authorization_source=auth,
            evidence=req_data.get("evidence"),
            thread_id=args.thread or req_data.get("thread_id"),
            resume_session=not args.no_resume,
            workdir=args.workdir or req_data.get("workdir"),
            permission_mode=perm,
            allowed_read_paths=req_data.get("allowed_read_paths"),
            allowed_write_paths=req_data.get("allowed_write_paths"),
            output_contract=req_data.get(
                "output_contract",
                "observations, cited evidence, inferences/hypotheses, unknowns, and next check",
            ),
            execute=not args.prepare_only,
            timeout_sec=args.timeout,
            allow_duplicate=args.allow_duplicate,
        )
        _print_json(receipt)
        return 0 if receipt["status"] in ("prepared", "draft") else 1

    if args.cmd == "review":
        _print_json(bus.update_review_status(args.message_id, args.review_status))
        return 0

    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(2)
