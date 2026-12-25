"""Comprehensive offline verification suite for the 3-way AI Harness Bridge.

Validates:
1. 3-way bidirectional message bus (antigravity <-> codex <-> dsh + broadcast + incremental seq cursor).
2. Live synchronous `consult_peer` + reactive `wait_for_inbox` wakeup round-trip.
3. Compliance guards (API key / CSRF secret leak block, auth.json/.credentials.yaml block,
   SHA-256 duplicate fingerprint block, hop-depth anti-loop block, danger-full-access block).
4. Bounded `prepare_only` headless delegation receipts for both `codex` and `dsh`.
5. Real stdio MCP JSON-RPC 2.0 protocol handshakes (`2025-03-26` & `2026-07-28`), `tools/list`,
   and live cross-agent `tools/call` over subprocess pipes.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True

from bridge_bus import BridgeBus
from bridge_config import get_config
from bridge_runners import delegate_headless_task


def _assert(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def test_bus_and_guards(tmp_dir: Path) -> Dict[str, Any]:
    db_file = tmp_dir / "test_bridge.db"
    bus = BridgeBus(db_path=str(db_file))

    # 1. Antigravity -> Codex -> DSH -> Antigravity 3-way flow
    m1 = bus.send_message(
        sender="antigravity",
        recipient="codex",
        kind="proposal",
        subject="Architecture split",
        body="Please review module boundary A vs B.",
        authorization_source="Unit verification suite",
    )
    tid = m1["thread_id"]
    _assert(m1["seq"] == 1 and m1["review_status"] == "draft", "m1 seq/review_status mismatch")

    codex_inbox = bus.fetch_inbox("codex", unread_only=True, mark_read=True)
    _assert(len(codex_inbox) == 1 and codex_inbox[0]["message_id"] == m1["message_id"], "Codex inbox mismatch")
    _assert(len(bus.fetch_inbox("codex", unread_only=True)) == 0, "Codex inbox should be empty after mark_read")

    # Broadcast from antigravity reaches codex and dsh, not antigravity
    b1 = bus.send_message(
        sender="antigravity",
        recipient="broadcast",
        kind="status",
        subject="Milestone 1 frozen",
        body="Interface v1 frozen for review.",
        thread_id=tid,
        authorization_source="Unit verification suite",
    )
    _assert(len(bus.fetch_inbox("antigravity", unread_only=True)) == 0, "Sender should not receive own broadcast")
    _assert(len(bus.fetch_inbox("codex", unread_only=True, mark_read=True)) == 1, "Codex should receive broadcast")
    _assert(len(bus.fetch_inbox("dsh", unread_only=True, mark_read=False)) == 1, "DSH should still have unread broadcast")
    bus.ack_messages("dsh", [b1["message_id"]])
    _assert(len(bus.fetch_inbox("dsh", unread_only=True)) == 0, "DSH broadcast should be acked")

    # 2. Live reactive wakeup & consult round-trip (DSH -> Antigravity -> DSH)
    reply_holder: Dict[str, Any] = {}

    def antigravity_responder() -> None:
        arrived = bus.wait_for_inbox("antigravity", thread_id=tid, timeout_sec=5.0, mark_read=True)
        if arrived:
            incoming = arrived[0]
            bus.send_message(
                sender="antigravity",
                recipient=incoming["sender"],
                kind="reply",
                in_reply_to=incoming["message_id"],
                thread_id=tid,
                subject="Re: Clarify schema",
                body="Confirmed: use int64 timestamps.",
                authorization_source="Unit verification suite",
            )

    t = threading.Thread(target=antigravity_responder, daemon=True)
    t.start()
    time.sleep(0.1)
    q_msg = bus.send_message(
        sender="dsh",
        recipient="antigravity",
        kind="question",
        subject="Clarify schema",
        body="Should timestamps be int64 or ISO8601?",
        thread_id=tid,
        authorization_source="Unit verification suite",
    )
    live_reply = bus.wait_for_reply(q_msg["message_id"], timeout_sec=5.0)
    t.join(timeout=2.0)
    _assert(live_reply is not None and "int64" in live_reply["body"], "Live reactive reply failed")

    # Verify incremental cursor `after_seq` and review adjudication
    inc = bus.get_thread(tid, after_seq=2)
    _assert(len(inc["messages"]) == 2, "Incremental after_seq=2 should return 2 messages")
    verified = bus.update_review_status(live_reply["message_id"], "verified")
    _assert(verified["review_status"] == "verified", "Review status update failed")

    # 3. Compliance guards
    blocked_checks: List[str] = []

    # 3a. Duplicate fingerprint blocked
    try:
        bus.send_message(
            sender="antigravity",
            recipient="codex",
            kind="proposal",
            subject="Architecture split",
            body="Please review module boundary A vs B.",
            thread_id=tid,
            authorization_source="Unit verification suite",
        )
        raise AssertionError("Duplicate message should have raised ValueError")
    except ValueError as e:
        _assert("Duplicate message fingerprint" in str(e), f"Unexpected error: {e}")
        blocked_checks.append("duplicate_fingerprint_blocked")

    # 3b. Secret API key blocked
    fake_key = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"
    try:
        bus.send_message(
            sender="antigravity",
            recipient="dsh",
            body=f"Here is a key {fake_key}",
            authorization_source="Unit verification suite",
        )
        raise AssertionError("Secret key should have been blocked")
    except ValueError as e:
        _assert("Compliance guard blocked" in str(e), f"Unexpected error: {e}")
        blocked_checks.append("secret_key_blocked")

    # 3c. Protected credential file path blocked
    try:
        bus.send_message(
            sender="antigravity",
            recipient="codex",
            body="Read config",
            allowed_read_paths=[str(tmp_dir / ".credentials.yaml")],
            authorization_source="Unit verification suite",
        )
        raise AssertionError("Protected credential file should have been blocked")
    except ValueError as e:
        _assert("protected credential/secret file" in str(e), f"Unexpected error: {e}")
        blocked_checks.append("credential_file_blocked")

    # 3d. Danger-full-access blocked
    try:
        delegate_headless_task(
            bus,
            sender="antigravity",
            target_harness="codex",
            question="Test",
            authorization_source="Unit verification suite",
            permission_mode="danger-full-access",
            execute=False,
        )
        raise AssertionError("danger-full-access should have been blocked")
    except ValueError as e:
        _assert("Disallowed permission_mode" in str(e), f"Unexpected error: {e}")
        blocked_checks.append("danger_sandbox_blocked")

    # 3e. Prepare-only delegation receipts for codex & dsh + hop limit guard
    os.environ["AI_BRIDGE_DB"] = str(db_file)
    r_codex = delegate_headless_task(
        bus,
        sender="antigravity",
        target_harness="codex",
        question="Audit module entrypoints (dry-run).",
        authorization_source="Unit verification suite",
        evidence=[{"source": "bridge_bus.py#L1-L20", "excerpt": "Header docstring"}],
        execute=False,
    )
    r_dsh = delegate_headless_task(
        bus,
        sender="antigravity",
        target_harness="dsh",
        question="Audit state machine transitions (dry-run).",
        authorization_source="Unit verification suite",
        evidence=[{"source": "bridge_runners.py#L1-L20", "excerpt": "Runner docstring"}],
        execute=False,
    )
    _assert(r_codex["status"] == "prepared" and r_dsh["status"] == "prepared", "Prepare-only status mismatch")

    old_hop = os.environ.get("AI_BRIDGE_HOP_DEPTH")
    os.environ["AI_BRIDGE_HOP_DEPTH"] = "3"
    try:
        delegate_headless_task(
            bus,
            sender="codex",
            target_harness="dsh",
            question="Looping sub-call",
            authorization_source="Unit verification suite",
            execute=False,
        )
        raise AssertionError("Hop limit should have blocked call")
    except ValueError as e:
        _assert("hop limit reached" in str(e).lower(), f"Unexpected hop error: {e}")
        blocked_checks.append("hop_depth_limit_blocked")
    finally:
        if old_hop is None:
            os.environ.pop("AI_BRIDGE_HOP_DEPTH", None)
        else:
            os.environ["AI_BRIDGE_HOP_DEPTH"] = old_hop

    return {
        "bus_3way_and_live_consult": "passed",
        "compliance_guards": blocked_checks,
        "prepare_receipts": [r_codex["request_id"], r_dsh["request_id"]],
    }


def _mcp_roundtrip(agent_id: str, db_file: Path, protocol_version: str, calls: List[Dict[str, Any]]) -> Dict[str, Any]:
    cfg = get_config()
    cmd = [cfg["python_exe"], "-X", "utf8", str(ROOT / "bridge_mcp.py"), "--agent", agent_id, "--db", str(db_file)]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin and proc.stdout

    def send(obj: Dict[str, Any]) -> None:
        proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        proc.stdin.flush()

    def recv() -> Dict[str, Any]:
        line = proc.stdout.readline()
        if not line:
            err = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
            raise RuntimeError(f"MCP server closed stdout unexpectedly. stderr={err}")
        return json.loads(line.decode("utf-8"))

    try:
        send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": protocol_version,
                    "capabilities": {},
                    "clientInfo": {"name": f"verify-{agent_id}", "version": "1.0"},
                },
            }
        )
        init_resp = recv()
        send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools_resp = recv()

        call_results = []
        next_id = 3
        for c in calls:
            send({"jsonrpc": "2.0", "id": next_id, "method": "tools/call", "params": c})
            call_results.append(recv())
            next_id += 1

        return {
            "agent": agent_id,
            "negotiated_version": init_resp["result"]["protocolVersion"],
            "tool_count": len(tools_resp["result"]["tools"]),
            "call_results": call_results,
        }
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)


def test_mcp_stdio_across_harnesses(tmp_dir: Path) -> Dict[str, Any]:
    db_file = tmp_dir / "mcp_test.db"

    # 1. Antigravity sends message to Codex and DSH via MCP
    r_agy = _mcp_roundtrip(
        "antigravity",
        db_file,
        "2025-03-26",
        [
            {"name": "bridge_status", "arguments": {}},
            {
                "name": "bridge_send_message",
                "arguments": {
                    "recipient": "codex",
                    "kind": "question",
                    "subject": "MCP Ping Codex",
                    "body": "Hello Codex over MCP stdio.",
                },
            },
        ],
    )
    sent_payload = json.loads(r_agy["call_results"][1]["result"]["content"][0]["text"])
    msg_id = sent_payload["message"]["message_id"]
    thread_id = sent_payload["message"]["thread_id"]

    # 2. Codex reads inbox, replies to Antigravity, and forwards note to DSH via MCP
    r_codex = _mcp_roundtrip(
        "codex",
        db_file,
        "2025-03-26",
        [
            {"name": "bridge_inbox", "arguments": {"unread_only": True, "mark_read": True}},
            {
                "name": "bridge_reply",
                "arguments": {
                    "in_reply_to": msg_id,
                    "body": "Codex received and acknowledged.",
                },
            },
            {
                "name": "bridge_send_message",
                "arguments": {
                    "recipient": "dsh",
                    "kind": "handoff",
                    "thread_id": thread_id,
                    "subject": "Codex -> DSH Handoff",
                    "body": "Passing verified interface spec to DSH.",
                },
            },
        ],
    )

    # 3. DSH connects with protocol 2026-07-28, reads handoff from Codex, replies to thread
    dsh_handoff_payload = json.loads(r_codex["call_results"][2]["result"]["content"][0]["text"])
    dsh_msg_id = dsh_handoff_payload["message"]["message_id"]
    r_dsh = _mcp_roundtrip(
        "dsh",
        db_file,
        "2026-07-28",
        [
            {"name": "bridge_inbox", "arguments": {"unread_only": True, "mark_read": True}},
            {
                "name": "bridge_reply",
                "arguments": {
                    "in_reply_to": dsh_msg_id,
                    "body": "DSH received handoff and validated spec.",
                },
            },
            {
                "name": "bridge_log_guidance",
                "arguments": {
                    "thread_id": thread_id,
                    "user_instruction": "请把回归测试边界再收紧到只读验证。",
                    "agent_adjustment": "已采纳用户端内指导，保持只读并补充边界用例。",
                },
            },
        ],
    )

    _assert(r_agy["tool_count"] == 25 and r_codex["tool_count"] == 25 and r_dsh["tool_count"] == 25, "Expected 25 MCP tools")
    _assert(r_dsh["negotiated_version"] == "2026-07-28", "DSH 2026-07-28 protocol negotiation failed")
    guidance_res = json.loads(r_dsh["call_results"][2]["result"]["content"][0]["text"])
    _assert(guidance_res.get("ok") and guidance_res["guidance_message"]["kind"] == "guidance", "bridge_log_guidance failed")

    # 4th dynamic agent (`claude-code`) auto-registration, live stream progress, and mesh participation over MCP
    r_4th = _mcp_roundtrip(
        "claude-code",
        db_file,
        "2025-03-26",
        [
            {"name": "bridge_status", "arguments": {}},
            {
                "name": "bridge_stream_progress",
                "arguments": {
                    "thread_id": thread_id,
                    "body": "正在通过 MCP 实时流式推送草稿片段...",
                    "mode": "replace",
                },
            },
            {
                "name": "bridge_send_message",
                "arguments": {
                    "recipient": "dsh",
                    "kind": "question",
                    "thread_id": thread_id,
                    "subject": "4th Agent Mesh Ping",
                    "body": "Hello DSH from dynamically added claude-code agent!",
                },
            },
        ],
    )
    _assert(r_4th["tool_count"] == 25, "4th dynamic agent should receive all 25 MCP tools")
    st_4th = json.loads(r_4th["call_results"][0]["result"]["content"][0]["text"])
    _assert(any(a["agent_id"] == "claude-code" for a in st_4th["registered_agents"]), "claude-code auto-registration failed")

    return {
        "antigravity_mcp": {"tools": r_agy["tool_count"], "protocol": r_agy["negotiated_version"]},
        "codex_mcp": {"tools": r_codex["tool_count"], "protocol": r_codex["negotiated_version"]},
        "dsh_mcp": {"tools": r_dsh["tool_count"], "protocol": r_dsh["negotiated_version"]},
        "dynamic_4th_agent_mcp": {"agent": "claude-code", "tools": r_4th["tool_count"]},
        "cross_agent_mcp_roundtrip": "passed",
    }


def test_mission_charter_enforcement(tmp_dir: Path) -> Dict[str, Any]:
    from bridge_missions import approve_charter, collect_phase_messages

    db_file = tmp_dir / "mission_test.db"
    bus = BridgeBus(db_path=str(db_file))
    os.environ["AI_BRIDGE_DB"] = str(db_file)

    allowed_dir = tmp_dir / "allowed_mod"
    forbidden_dir = tmp_dir / "forbidden_mod"
    allowed_dir.mkdir(parents=True, exist_ok=True)
    forbidden_dir.mkdir(parents=True, exist_ok=True)

    m = bus.create_mission(
        title="Auth refactor mission",
        brief={"goal": "Refactor auth module", "acceptance": "Tests pass"},
        participants=["antigravity", "codex", "dsh"],
    )
    mid = m["mission_id"]
    tid = m["thread_id"]

    # Approve charter: Lead=antigravity, codex can write allowed_dir, dsh is read-only
    res = approve_charter(
        bus,
        mid,
        lead="antigravity",
        members=[
            {"agent": "antigravity", "role": "Lead", "allowed_write_paths": []},
            {"agent": "codex", "role": "Patch author", "allowed_write_paths": [str(allowed_dir)]},
            {"agent": "dsh", "role": "Reviewer", "allowed_write_paths": []},
        ],
        notes="Strictly scoped writes",
    )
    _assert(res["mission"]["status"] == "executing" and res["mission"]["lead"] == "antigravity", "Charter approval failed")

    blocked: List[str] = []
    # 1. Non-lead cannot dispatch
    try:
        delegate_headless_task(
            bus, sender="dsh", target_harness="codex", question="Do x",
            authorization_source="test", thread_id=tid, execute=False,
        )
        raise AssertionError("Non-lead dispatch should be blocked")
    except ValueError as e:
        _assert("only the user-designated lead" in str(e), str(e))
        blocked.append("non_lead_blocked")

    # 2. Read-only member cannot receive workspace-write
    try:
        delegate_headless_task(
            bus, sender="antigravity", target_harness="dsh", question="Edit file",
            authorization_source="test", thread_id=tid,
            permission_mode="workspace-write", allowed_write_paths=[str(allowed_dir)], execute=False,
        )
        raise AssertionError("Write to read-only member should be blocked")
    except ValueError as e:
        _assert("no write paths" in str(e), str(e))
        blocked.append("readonly_member_write_blocked")

    # 3. Write outside granted path is blocked
    try:
        delegate_headless_task(
            bus, sender="antigravity", target_harness="codex", question="Edit forbidden",
            authorization_source="test", thread_id=tid,
            permission_mode="workspace-write", allowed_write_paths=[str(forbidden_dir / "x.py")], execute=False,
        )
        raise AssertionError("Write outside granted path should be blocked")
    except ValueError as e:
        _assert("outside what the user granted" in str(e), str(e))
        blocked.append("out_of_scope_write_blocked")

    # 4. Write inside granted path from designated Lead succeeds (dry-run)
    ok_rec = delegate_headless_task(
        bus, sender="antigravity", target_harness="codex", question="Edit allowed file",
        authorization_source="test", thread_id=tid,
        permission_mode="workspace-write", allowed_write_paths=[str(allowed_dir / "auth.py")], execute=False,
    )
    _assert(ok_rec["status"] == "prepared", "Valid chartered write dispatch should succeed")

    state = collect_phase_messages(bus, m)
    _assert(state["mission"]["charter"]["kickoff_prompt"], "Kickoff prompt missing")
    return {"charter_enforcement": blocked, "valid_charter_dispatch": ok_rec["request_id"]}


def test_codex_guidance_sync(tmp_dir: Path) -> Dict[str, Any]:
    import codex_appserver_bridge as cab

    db_file = tmp_dir / "codex_guidance.db"
    bus = BridgeBus(db_path=str(db_file))
    th = bus.ensure_thread(title="Codex guidance test", created_by="antigravity", authorization_source="unit-test")
    tid = th["thread_id"]
    codex_tid = "01a23ce6-0000-7000-8000-000000000001"
    bus.set_peer_session(tid, "codex", codex_tid, str(tmp_dir))

    store = cab.CodexTurnStateStore(tmp_dir / "turn_state.json")
    store.ensure_thread_entry(codex_tid, initialized=True)
    store.register_bridge_turn(codex_tid, "turn_bridge_1")

    fake_turns = [
        {
            "id": "turn_bridge_1",
            "status": "completed",
            "items": [
                {"type": "userMessage", "id": "u1", "content": [{"type": "text", "text": "[来自总控制台 / antigravity → codex] 初始问题"}]},
                {"type": "agentMessage", "id": "a1", "phase": "final_answer", "text": "初始回答"},
            ],
        },
        {
            "id": "turn_human_2",
            "status": "inProgress",
            "items": [
                {"type": "userMessage", "id": "u2", "content": [{"type": "text", "text": "不对，这里请改成无状态设计并只读核查。"}]},
            ],
        },
    ]

    class FakeClient:
        def __init__(self) -> None:
            self.updated_at = 100

        def rpc(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
            if not params.get("includeTurns"):
                return {"thread": {"id": codex_tid, "updatedAt": self.updated_at}}
            return {"thread": {"id": codex_tid, "updatedAt": self.updated_at, "turns": fake_turns}}

    fake_client = FakeClient()
    orig_get = cab.get_shared_codex_runtime
    cab.get_shared_codex_runtime = lambda: (fake_client, store)
    try:
        worker = cab.CodexAppServerBridge.__new__(cab.CodexAppServerBridge)
        worker.db_path = str(db_file)
        worker._enabled = True

        # Pass 1: turn_human_2 is still inProgress -> guidance message mirrored immediately, bridge_turn_1 ignored!
        worker._sync_human_guidance_once(bus)
        msgs1 = bus.get_thread(tid)["messages"]
        _assert(len(msgs1) == 1 and msgs1[0]["kind"] == "guidance" and "无状态设计" in msgs1[0]["body"], f"Guidance sync pass 1 failed: {msgs1}")

        # Pass 2: Codex completes turn_human_2 -> Codex's adjusted answer mirrored automatically!
        fake_turns[1]["status"] = "completed"
        fake_turns[1]["items"].append(
            {"type": "agentMessage", "id": "a2", "phase": "final_answer", "text": "收到指导，已切换为无状态只读核查方案。"}
        )
        fake_client.updated_at = 105
        worker._sync_human_guidance_once(bus)
        msgs2 = bus.get_thread(tid)["messages"]
        _assert(len(msgs2) == 2 and msgs2[1]["sender"] == "codex" and "无状态只读核查" in msgs2[1]["body"], f"Guidance sync pass 2 failed: {msgs2}")

        # Pass 3: Idempotent re-poll creates zero duplicates
        worker._sync_human_guidance_once(bus)
        _assert(len(bus.get_thread(tid)["messages"]) == 2, "Idempotency check failed")
    finally:
        cab.get_shared_codex_runtime = orig_get

    return {"codex_guidance_sync": "passed", "mirrored_messages": 2}


def test_cross_machine_dsh_profiles_and_cordis4(tmp_dir: Path) -> Dict[str, Any]:
    """Verify DSH Desktop (`profiles/desktop`), bundle deduplication, empty-profile guard, and Cordis 4 `ctx.effect`."""
    import setup_bridge as sb

    old_dsh_home = os.environ.get("DSH_HOME")
    try:
        # 1. Empty ~/.dsh without initialized profiles MUST return connected=False (no false positive!)
        empty_home = tmp_dir / "dsh_empty"
        empty_home.mkdir(parents=True, exist_ok=True)
        os.environ["DSH_HOME"] = str(empty_home)
        res_empty = sb.install_dsh_integration()
        _assert(res_empty["connected"] is False and "error" in res_empty, f"Expected false-positive block, got: {res_empty}")

        # 2. DSH Desktop-only machine (`profiles/desktop` with package.json, NO `web`, NO `headless`, NO initial cordis.patch.yml)
        desk_home = tmp_dir / "dsh_desktop_only"
        desk_prof = desk_home / "profiles" / "desktop"
        desk_prof.mkdir(parents=True, exist_ok=True)
        (desk_prof / "package.json").write_text(
            json.dumps(
                {
                    "name": "@deepseek-ai/dsh-desktop-runtime",
                    "private": True,
                    "dsh": {"profile": {"bundles": ["@deepseek-ai/dsh-base", "@deepseek-ai/dsh-web-app"]}},
                }
            ),
            encoding="utf-8",
        )
        os.environ["DSH_HOME"] = str(desk_home)
        res_desk = sb.install_dsh_integration()
        _assert(res_desk["connected"] is True, f"Desktop-only DSH install failed: {res_desk}")
        _assert(res_desk["connected_profiles"] == ["desktop"], f"Unexpected profiles: {res_desk}")
        patch_txt = (desk_prof / "cordis.patch.yml").read_text(encoding="utf-8")
        _assert("id: mcp-harness-bridge" in patch_txt and "id: dsh-harness-bridge-stream" in patch_txt, "Missing patch entries in desktop")
        st_desk = sb.get_integrations_status()
        _assert(st_desk["dsh"]["connected"] is True and st_desk["dsh"]["connected_profiles"] == ["desktop"], f"Status mismatch: {st_desk}")

        # Uninstall restores cleanly
        sb.uninstall_dsh_integration()
        _assert(sb.get_integrations_status()["dsh"]["connected"] is False, "Uninstall did not disconnect desktop profile")

        patch_file = desk_prof / "cordis.patch.yml"
        patch_file.write_text(
            "# keep local configuration\n\n"
            "# --- BEGIN dsh-harness-bridge-stream ---\n"
            "- insert:\n"
            "    - id: dsh-harness-bridge-stream\n"
            '      name: "./dsh-plugin-harness-bridge/lib/index.js"\n'
            "      disabled: false\n"
            "# --- END dsh-harness-bridge-stream ---\n",
            encoding="utf-8",
        )
        _assert(sb.install_dsh_integration()["connected"], "Legacy stream upgrade failed")
        upgraded = patch_file.read_text(encoding="utf-8")
        _assert(upgraded.count("id: dsh-harness-bridge-stream") == 1, "Legacy stream entry was duplicated")
        _assert("dsh-plugin-harness-bridge-v1/lib/index.js" in upgraded, "Legacy plugin is still the registered entry")
        _assert("# keep local configuration" in upgraded and "disabled: false" in upgraded, "Upgrade changed local settings")
        _assert("ctx.scope" not in (desk_prof / "dsh-plugin-harness-bridge-v1/lib/index.js").read_text(encoding="utf-8"),
                "Packaged Cordis plugin still reads ctx.scope")
        sb.uninstall_dsh_integration()

        # 3. Bundle-installed DSH profile: must NOT insert duplicate blocks into cordis.patch.yml
        bundle_dir = tmp_dir / "ext_bundle"
        bundle_dir.mkdir(parents=True, exist_ok=True)
        (bundle_dir / "package.json").write_text(
            json.dumps({"name": "custom-mesh-bundle", "version": "1.0.0", "dsh": {"bundle": {"patch": "./cordis.patch.yml"}}}),
            encoding="utf-8",
        )
        (bundle_dir / "cordis.patch.yml").write_text(
            "- insert:\n    - id: mcp-harness-bridge\n    - id: dsh-harness-bridge-stream\n",
            encoding="utf-8",
        )
        (desk_prof / "package.json").write_text(
            json.dumps(
                {
                    "name": "@deepseek-ai/dsh-desktop-runtime",
                    "private": True,
                    "dependencies": {"custom-mesh-bundle": f"file:{bundle_dir.as_posix()}"},
                    "dsh": {"profile": {"bundles": ["@deepseek-ai/dsh-base", "custom-mesh-bundle"]}},
                }
            ),
            encoding="utf-8",
        )
        orig_patch = "# user custom comment\n"
        (desk_prof / "cordis.patch.yml").write_text(orig_patch, encoding="utf-8")
        res_bun = sb.install_dsh_integration()
        _assert(res_bun["connected"] is True, f"Bundle-backed install should report connected: {res_bun}")
        _assert((desk_prof / "cordis.patch.yml").read_text(encoding="utf-8") == orig_patch, "Bundle-backed profile patch was dirtied with duplicates!")
    finally:
        if old_dsh_home is None:
            os.environ.pop("DSH_HOME", None)
        else:
            os.environ["DSH_HOME"] = old_dsh_home

    # 4. Cordis 4 plugin runtime lifecycle check via Node.js (if node_exe available)
    cfg = get_config()
    node_exe = cfg.get("node_exe")
    cordis_check = "skipped_no_node"
    if node_exe and Path(node_exe).is_file():
        plugin_js = (ROOT / "dsh-plugin-harness-bridge" / "lib" / "index.js").resolve().as_uri()
        node_script = f"""
import {{ apply, inject }} from {json.dumps(plugin_js)};
import assert from "node:assert";

assert.ok(Array.isArray(inject) && inject.includes("agents"), "inject must include agents");
let disposeUsed = false;
let effectTeardown = null;
let getAgentsCalled = false;
let createCount = 0;
let pollFetches = 0;
let active = true;
let delivered = 0;
let appliedPermission;

let hostSelection = {{provider:"local",model:"test-model"}};
let initialCatalog;
let signalModelAck;
const modelAck = new Promise(resolve => {{ signalModelAck = resolve; }});
const modelKey = JSON.stringify(["local","test-model"]);
globalThis.fetch = async (url, opts) => {{
  if (url.endsWith("/models")) {{
    const report = JSON.parse(opts.body);
    initialCatalog ??= report;
    if (report.ack === "pick") signalModelAck(report);
  }}
  const isPoll = url.endsWith("/poll");
  if (isPoll) pollFetches += 1;
  return {{
    ok: true,
    status: 200,
    json: async () => ({{
      bindings: {{}},
      peer_sessions: {{}},
      model_change: isPoll && pollFetches === 2 ? {{id:"pick",previous:{{model:modelKey,effort:""}},target:{{model:modelKey,effort:"deep"}}}} : null,
      messages: isPoll && pollFetches === 1 ? [
        {{ message_id: "m1", thread_id: "t1", sender: "user", kind: "question", body: "ping" }},
        {{ message_id: "m2", thread_id: "t1", sender: "user", kind: "question", body: "wait for the first turn" }},
      ] : [],
      claim_id: url.endsWith("/claim") ? "claim-1" : undefined,
    }}),
  }};
}};

const ctx = new Proxy({{
  agents: {{
    get: () => null,
    create: async (options) => {{
      assert.ok(active, "cannot create effect on inactive context");
      assert.deepStrictEqual(options.agentOptions, {{ provider: "local", model: "test-model" }});
      createCount += 1;
      return {{ agent: {{ id: "s1", session: {{ id: "s1" }}, followup: (msg) => {{
        assert.ok(msg && typeof msg.id === "string" && msg.id.length > 0, "DSH 0.3+ user/message requires non-empty string id");
        assert.strictEqual(msg.role, "user", "followup message must have role 'user'");
        assert.strictEqual(msg.source?.kind, "user", "followup message must have source.kind 'user'");
        assert.ok(Array.isArray(msg.content) && msg.content.length > 0, "followup message must have content array");
        delivered += 1;
      }} }} }};
    }},
    resume: async () => {{ throw new Error("not found"); }},
  }},
  get: (k) => {{
    if (k === "agents") getAgentsCalled = true;
    if (k === "agentDefaultModel") return {{ currentSelection: () => hostSelection, saveSelection: async next=>{{hostSelection=next;}} }};
    if (k === "llm") return {{
      listProviders:()=>[{{id:"local"}}], listModels:async()=>[{{id:"test-model"}}],
      resolveModelInfo:async()=>({{reasoning:{{efforts:[{{id:"deep"}}]}}}}), resolveCallConfig:async()=>{{}}
    }};
    if (k === "permissionPresets") return {{ resolve: () => ({{ sandbox: "read-only", approval: "ask" }}), set: (_, preset) => {{ appliedPermission = preset; }} }};
    return null;
  }},
  on: (evt) => {{
    if (evt === "dispose") disposeUsed = true;
    return () => {{}};
  }},
  effect: (fn) => {{
    effectTeardown = fn();
    return () => {{ if (effectTeardown) effectTeardown(); }};
  }},
}}, {{
  get(target, prop, receiver) {{
    if (prop === "scope" || prop === "agentDefaultModel" || prop === "permissionPresets") {{
      throw new Error(`cannot get property "${{prop}}" without inject`);
    }}
    return Reflect.get(target, prop, receiver);
  }},
}});

apply(ctx, {{ consoleUrl: "http://127.0.0.1:19999", pollIntervalMs: 800, stateDir: {json.dumps(str(tmp_dir))}, defaultCwd: {json.dumps(str(tmp_dir / "dsh_ws"))} }});
// The second poll runs after the first batch and its outbox writes. Wait for
// that poll's model acknowledgement, even on a busy Windows runner.
let timeout;
const selectionReport = await Promise.race([
  modelAck,
  new Promise((_, reject) => {{
    timeout = setTimeout(() => reject(new Error("Timed out waiting for the second Cordis poll")), 8000);
  }}),
]).finally(() => clearTimeout(timeout));
assert.ok(pollFetches >= 2);
assert.strictEqual(disposeUsed, false, "Must NOT use ctx.on('dispose') in Cordis 4");
assert.strictEqual(getAgentsCalled, false, "Must use ctx.agents instead of ctx.get('agents')");
assert.strictEqual(typeof effectTeardown, "function", "Must register ctx.effect teardown");
assert.strictEqual(createCount, 1, "Expected 1 session creation on active Fiber");
assert.strictEqual(delivered, 1, "A second message in the same DSH thread must wait for the first turn");
assert.strictEqual(appliedPermission, "read-only");

assert.deepStrictEqual(initialCatalog.models[0].levels,["deep"]);
assert.deepStrictEqual(selectionReport.models[0].levels,["deep"]);
assert.strictEqual(hostSelection.reasoningEffort,"deep");
assert.strictEqual(selectionReport.ack,"pick");
assert.strictEqual(selectionReport.current.effort,"deep");
// Simulate Cordis 4 hot-reload Fiber disposal
active = false;
effectTeardown();
const fetchesAfterDispose = pollFetches;
await new Promise((r) => setTimeout(r, 950));
assert.strictEqual(pollFetches, fetchesAfterDispose, "Zombie poller still ran after ctx.effect disposal!");
console.log("CORDIS4_OK");
"""
        r = subprocess.run([node_exe, "--input-type=module", "-e", node_script], capture_output=True, text=True, timeout=15)
        _assert(r.returncode == 0 and "CORDIS4_OK" in r.stdout, f"Cordis 4 plugin test failed: {r.stdout} {r.stderr}")
        cordis_check = "passed"

    return {
        "empty_profile_false_positive_blocked": True,
        "desktop_only_profile_mount_and_unmount": "passed",
        "bundle_deduplication": "passed",
        "cordis4_effect_and_ctx_agents": cordis_check,
    }


def test_safe_workspace_and_antigravity_sidecar_sync(tmp_dir: Path) -> Dict[str, Any]:
    """Verify WinError 5 Documents fallback + Antigravity Sidecar + automatic transcript reply mirroring."""
    import agy_sidebar_bridge as asb
    import bridge_config as bcfg
    import setup_bridge as sb
    from bridge_missions import collect_phase_messages, start_proposals

    # 1. Simulate `C:\Users\Administrator\Documents` denying write access (`PermissionError` / `[WinError 5]`)
    orig_probe = bcfg._probe_writable_dir
    orig_docs = bcfg._os_documents_candidates
    bcfg.clear_discovery_cache()
    blocked_doc = tmp_dir / "Blocked_Administrator_Documents"
    try:
        bcfg._os_documents_candidates = lambda: [blocked_doc]
        bcfg._probe_writable_dir = lambda p: False if str(p).startswith(str(blocked_doc)) else orig_probe(p)
        ws = bcfg.resolve_safe_workspace_dir("Codex", "MeshBridge")
        _assert(ws.is_dir() and not str(ws).startswith(str(blocked_doc)), f"Fallback workspace failed: {ws}")
    finally:
        bcfg._probe_writable_dir = orig_probe
        bcfg._os_documents_candidates = orig_docs
        bcfg.clear_discovery_cache()

    # 2. Verify Antigravity plugin installation emits `sidecars/mesh-listener/sidecar.json`
    old_agy_cfg = os.environ.get("AGY_CONFIG_DIR")
    fake_agy_cfg = tmp_dir / "agy_cfg"
    try:
        os.environ["AGY_CONFIG_DIR"] = str(fake_agy_cfg)
        agy_res = sb.install_antigravity_plugin()
        sc_path = Path(agy_res["sidecar_config"])
        _assert(sc_path.is_file(), f"Missing sidecar.json: {sc_path}")
        sc_data = json.loads(sc_path.read_text(encoding="utf-8"))
        _assert(
            sc_data.get("restart_policy") == "always"
            and ("--agy-sidebar" in str(sc_data) or "agy_sidebar_bridge.py" in str(sc_data)),
            f"Bad sidecar: {sc_data}",
        )
    finally:
        if old_agy_cfg is None:
            os.environ.pop("AGY_CONFIG_DIR", None)
        else:
            os.environ["AGY_CONFIG_DIR"] = old_agy_cfg

    # 3. Verify Antigravity transcript auto-sync completes a Mission Proposal even if MCP `bridge_reply` is NOT called!
    db_file = tmp_dir / "agy_sync.db"
    bus = BridgeBus(db_path=str(db_file))
    mission = bus.create_mission(
        title="Antigravity Auto Transcript Sync Test",
        brief={"goal": "Verify zero-MCP-tool reply fallback"},
        participants=["antigravity"],
    )
    prop_launch = start_proposals(bus, mission["mission_id"], dispatch_mode="interactive")
    req_msg_id = prop_launch["jobs"][0]["request_message_id"]

    fake_brain = tmp_dir / "fake_brain"
    conv_id = "conv-agy-auto-sync-01"
    logs_dir = fake_brain / conv_id / ".system_generated" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    transcript_lines = [
        json.dumps({"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "content": "[来自全网状总控制台 / user → antigravity]"}),
        json.dumps({"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "这是 Antigravity 自动从侧边栏会话日志回传的完整提案内容。"}),
    ]
    (logs_dir / "transcript_full.jsonl").write_text("\n".join(transcript_lines) + "\n", encoding="utf-8")

    store = asb.AgyTurnStateStore(tmp_dir / "agy-turn-state.json")
    store.data[conv_id] = {
        "thread_id": mission["thread_id"],
        "pending_msg_id": req_msg_id,
        "baseline_step": 0,
        "synced_user_steps": [],
        "synced_reply_steps": [],
    }
    bus.set_peer_session(mission["thread_id"], "antigravity", conv_id, "")

    old_brain_env = os.environ.get("ANTIGRAVITY_BRAIN_DIR")
    orig_get_rs = asb._get_conversation_run_state
    try:
        os.environ["ANTIGRAVITY_BRAIN_DIR"] = str(fake_brain)
        asb._get_conversation_run_state = lambda cid: "RUN_STATE_IDLE"
        asb._sync_conversations_once(bus, store)
    finally:
        asb._get_conversation_run_state = orig_get_rs
        if old_brain_env is None:
            os.environ.pop("ANTIGRAVITY_BRAIN_DIR", None)
        else:
            os.environ["ANTIGRAVITY_BRAIN_DIR"] = old_brain_env

    updated_m = collect_phase_messages(bus, bus.get_mission(mission["mission_id"]))  # type: ignore[arg-type]
    _assert(updated_m["mission"]["status"] == "proposals_ready", f"Mission did not advance: {updated_m['mission']}")
    _assert(len(updated_m["proposals"]) == 1 and "自动从侧边栏会话日志回传" in updated_m["proposals"][0]["body"], "Missing auto-synced proposal")

    return {
        "winerror5_documents_fallback": "passed",
        "antigravity_sidecar_generation": "passed",
        "antigravity_transcript_auto_reply": "passed",
    }


def test_magpie_style_agent_discovery_and_roster_sync(tmp_dir: Path) -> Dict[str, Any]:
    """Verify Magpie-style multi-agent auto-discovery, surgical JSON/JSONC connect & disconnect, and Two-Stage Mission roster sync."""
    import agent_discovery as ad

    cfg = get_config()
    iso_home = tmp_dir / "iso_home"
    iso_roam = tmp_dir / "iso_roam"
    iso_local = tmp_dir / "iso_local"
    iso_home.mkdir(parents=True, exist_ok=True)
    iso_roam.mkdir(parents=True, exist_ok=True)
    iso_local.mkdir(parents=True, exist_ok=True)

    # Pre-populate realistic user configs (must NEVER be clobbered by connect/disconnect)
    claude_json = iso_home / ".claude.json"
    claude_json.write_text(
        json.dumps({"numStartups": 42, "mcpServers": {"user_existing_mcp": {"command": "uvx", "args": ["demo"]}}}, indent=2),
        encoding="utf-8",
    )
    opencode_dir = iso_home / ".config" / "opencode"
    opencode_dir.mkdir(parents=True, exist_ok=True)
    opencode_jsonc = opencode_dir / "opencode.jsonc"
    opencode_jsonc.write_text(
        '// OpenCode JSONC with comments and trailing comma\n{\n  "theme": "tokyonight",\n  "mcp": {\n    "keep_me": {"type": "local", "enabled": true},\n  },\n}\n',
        encoding="utf-8",
    )
    vsc_user = iso_roam / "Code" / "User"
    vsc_user.mkdir(parents=True, exist_ok=True)
    (vsc_user / "settings.json").write_text('{"editor.fontSize": 15}', encoding="utf-8")

    from unittest.mock import patch
    isolated = patch.dict(os.environ, {"CLAUDE_CONFIG_DIR":"","XDG_CONFIG_HOME":str(iso_home/".config"),
                            "OPENCODE_CONFIG":"", "OPENCODE_CONFIG_CONTENT":"", "OPENCODE_CONFIG_DIR":""})
    isolated.start()
    orig_home = Path.home
    orig_roam = ad._appdata_roaming
    orig_local = ad._appdata_local
    try:
        Path.home = classmethod(lambda cls: iso_home)  # type: ignore[assignment]
        ad._appdata_roaming = lambda: iso_roam
        ad._appdata_local = lambda: iso_local

        iso_cfg = {
            **cfg,
            "agy_config_dir": str(iso_home / ".gemini" / "config"),
            "codex_home": str(iso_home / ".codex"),
            "dsh_home": str(iso_home / ".dsh"),
        }

        # 1. Auto-discovery identifies pre-populated local tools
        catalog_before = ad.discover_all_agents(iso_cfg)
        _assert(len(catalog_before) >= 16, f"Expected >= 16 catalog entries, got {len(catalog_before)}")
        by_id = {e["agent_id"]: e for e in catalog_before}
        _assert(by_id["claude-code"]["detected"] and not by_id["claude-code"]["connected"], "claude-code detection mismatch")
        _assert(by_id["opencode"]["detected"] and not by_id["opencode"]["connected"], "opencode detection mismatch")
        _assert(by_id["vscode"]["detected"] and not by_id["vscode"]["connected"], "vscode detection mismatch")

        # 2. Surgical connect (`开启接入`) injects `harness_bridge` while preserving existing user settings
        ad.connect_catalog_agent("claude-code", iso_cfg)
        ad.connect_catalog_agent("opencode", iso_cfg)
        ad.connect_catalog_agent("vscode", iso_cfg)

        c_after = json.loads(claude_json.read_text(encoding="utf-8"))
        _assert(
            c_after["numStartups"] == 42
            and "user_existing_mcp" in c_after["mcpServers"]
            and "harness_bridge" in c_after["mcpServers"]
            and (iso_home / ".claude" / "skills" / "harness-bridge" / "SKILL.md").is_file(),
            f"Claude surgical connect failed: {c_after}",
        )
        assert "// OpenCode JSONC" in opencode_jsonc.read_text(encoding="utf-8")
        oc_after = ad._read_json_dict(opencode_jsonc)
        _assert(
            oc_after["theme"] == "tokyonight"
            and "keep_me" in oc_after["mcp"]
            and ("harness_bridge" in oc_after["mcp"] or "harness_bridge" in oc_after["mcp"].get("servers", {})),
            f"OpenCode JSONC surgical connect failed: {oc_after}",
        )
        vsc_after = json.loads((vsc_user / "mcp.json").read_text(encoding="utf-8"))
        _assert("harness_bridge" in vsc_after.get("servers", {}), f"VS Code mcp.json connect failed: {vsc_after}")

        # 3. Stage 1 -> Stage 2 Roster Sync: ONLY toggled-ON agents enter active Mesh roster & Mission secondary picker
        catalog_on = ad.discover_all_agents(iso_cfg)
        db_file = tmp_dir / "switchboard_roster.db"
        bus = BridgeBus(db_path=str(db_file))
        bus.sync_catalog_roster(catalog_on)
        active_ids = bus.registered_agent_ids()
        _assert(
            active_ids == ["claude-code", "opencode", "vscode"],
            f"Active Mesh roster should strictly match toggled-ON agents, got: {active_ids}",
        )

        # Stage 2: Creating a Mission with a secondary subset of enabled agents (`claude-code` + `opencode`) succeeds,
        # while attempting to include a toggled-OFF agent (`codex`) is rejected cleanly.
        m_ok = bus.create_mission(
            title="Two-Stage Subset Collaboration",
            brief={"goal": "Test per-task secondary team selection"},
            participants=["claude-code", "opencode"],
        )
        _assert(m_ok["participants"] == ["claude-code", "opencode"], "Secondary subset mission creation failed")
        try:
            bus.create_mission(
                title="Disabled Agent Rejected",
                brief={"goal": "Should reject toggled-off agent"},
                participants=["claude-code", "codex"],
            )
            raise AssertionError("Toggled-off agent should not be selectable in Mission")
        except ValueError as e:
            _assert("subset of registered agents" in str(e), f"Unexpected error: {e}")

        # 4. Surgical disconnect (`关闭接入`) removes ONLY `harness_bridge`, preserves user keys, and withdraws from active roster
        ad.disconnect_catalog_agent("claude-code", iso_cfg)
        ad.disconnect_catalog_agent("opencode", iso_cfg)
        c_restored = json.loads(claude_json.read_text(encoding="utf-8"))
        _assert(
            c_restored["numStartups"] == 42
            and "user_existing_mcp" in c_restored["mcpServers"]
            and "harness_bridge" not in c_restored["mcpServers"]
            and not (iso_home / ".claude" / "skills" / "harness-bridge").exists(),
            f"Claude surgical disconnect dirty: {c_restored}",
        )
        bus.sync_catalog_roster(ad.discover_all_agents(iso_cfg))
        _assert(bus.registered_agent_ids() == ["vscode"], f"Expected only vscode left enabled, got {bus.registered_agent_ids()}")
    finally:
        isolated.stop()
        Path.home = orig_home  # type: ignore[assignment]
        ad._appdata_roaming = orig_roam
        ad._appdata_local = orig_local

    return {
        "catalog_size": len(catalog_before),
        "surgical_json_and_jsonc_connect_disconnect": "passed",
        "two_stage_roster_sync_and_mission_subset": "passed",
    }


def test_universal_cli_live_streaming_and_delta_bus(tmp_dir: Path) -> Dict[str, Any]:
    """Verify real-time `StreamAccumulator` across CLI formats, subprocess streaming into `live_streams`, and atomic cleanup."""
    import cli_stream_bridge as csb

    # 1. Verify NDJSON stream parsers for Claude Code, OpenCode, and Gemini/Qwen CLI formats
    acc_claude = csb.StreamAccumulator(initial_session_id="uuid-init-1")
    acc_claude.feed_line(json.dumps({"type": "system", "subtype": "init", "session_id": "uuid-claude-99"}))
    acc_claude.feed_line(
        json.dumps({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hmm"}}})
    )
    _assert(acc_claude.phase == "thinking" and acc_claude.session_id == "uuid-claude-99", "Claude thinking state mismatch")
    acc_claude.feed_line(
        json.dumps({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "第一段流式"}}})
    )
    acc_claude.feed_line(
        json.dumps({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": " + 第二段完成"}}})
    )
    _assert(acc_claude.best_answer() == "第一段流式 + 第二段完成", f"Claude delta accumulation failed: {acc_claude.best_answer()}")

    acc_oc = csb.StreamAccumulator()
    acc_oc.feed_line(json.dumps({"type": "step_start", "sessionID": "ses_opencode_01"}))
    acc_oc.feed_line(json.dumps({"type": "text", "sessionID": "ses_opencode_01", "part": {"text": "OpenCode 实时块"}}))
    _assert(acc_oc.session_id == "ses_opencode_01" and acc_oc.best_answer() == "OpenCode 实时块", "OpenCode NDJSON parse failed")

    acc_gem = csb.StreamAccumulator()
    acc_gem.feed_line(json.dumps({"type": "init", "session_id": "gem_sid_77"}))
    acc_gem.feed_line(json.dumps({"type": "message", "role": "assistant", "content": "Gemini ", "delta": True}))
    acc_gem.feed_line(json.dumps({"type": "message", "role": "assistant", "content": "Stream OK", "delta": True}))
    _assert(acc_gem.session_id == "gem_sid_77" and acc_gem.best_answer() == "Gemini Stream OK", "Gemini NDJSON parse failed")

    # 2. End-to-end live subprocess CLI stream -> `live_streams` delta table -> atomic clear upon final `reply`
    db_file = tmp_dir / "cli_live_stream.db"
    bus = BridgeBus(db_path=str(db_file))
    bus.register_agent(agent_id="claude-code", display_name="Claude Code", transport="cli_stream")

    # Create a mock `claude` CLI script emitting NDJSON partial deltas
    fake_cli = tmp_dir / ("fake_claude.cmd" if os.name == "nt" else "fake_claude.sh")
    py_exe = get_config()["python_exe"]
    emitter_py = tmp_dir / "emit_stream.py"
    emitter_py.write_text(
        "import json, sys, time\n"
        "_ = sys.stdin.read()\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'session_id': 'ses-live-e2e'}), flush=True)\n"
        "print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': '实时分片A '}}}), flush=True)\n"
        "time.sleep(0.22)\n"
        "print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': '实时分片B'}}}), flush=True)\n"
        "print(json.dumps({'type': 'result', 'session_id': 'ses-live-e2e', 'result': '实时分片A 实时分片B'}), flush=True)\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        fake_cli.write_text(f'@"{py_exe}" -B -X utf8 "{emitter_py}" %*\r\n', encoding="utf-8")
    else:
        fake_cli.write_text(f'#!/usr/bin/env sh\nexec "{py_exe}" -B -X utf8 "{emitter_py}" "$@"\n', encoding="utf-8")
        fake_cli.chmod(0o755)

    req_msg = bus.send_message(
        sender="user",
        recipient="claude-code",
        kind="task_request",
        subject="Stream E2E Test",
        body="请流式输出两段分片",
        authorization_source="Unit verification suite",
    )
    tid = req_msg["thread_id"]
    observed_mid_stream: List[str] = []

    def _capture_prog(acc: csb.StreamAccumulator) -> None:
        if acc.partial_text:
            observed_mid_stream.append(acc.partial_text)
        bus.upsert_live_stream(tid, "claude-code", body=acc.partial_text, mode="replace", phase=acc.phase, in_reply_to=req_msg["message_id"])

    turn_res = csb.execute_cli_streaming_turn(
        agent_id="claude-code",
        cli_exe=str(fake_cli),
        prompt_text="test prompt",
        cwd=tmp_dir,
        on_progress=_capture_prog,
    )
    _assert(turn_res["session_id"] == "ses-live-e2e" and turn_res["answer_text"] == "实时分片A 实时分片B", f"CLI stream turn failed: {turn_res}")
    _assert(any("实时分片A" in s for s in observed_mid_stream), f"Did not observe incremental stream chunks: {observed_mid_stream}")
    _assert(len(bus.get_thread(tid)["live_streams"]) == 1, "Expected 1 active live_stream row before final reply commit")

    # Committing final reply must atomically clear `live_streams` for `(tid, "claude-code")`!
    bus.send_message(
        sender="claude-code",
        recipient="user",
        kind="reply",
        in_reply_to=req_msg["message_id"],
        body=turn_res["answer_text"],
        thread_id=tid,
        authorization_source="Unit verification suite",
    )
    _assert(len(bus.get_thread(tid)["live_streams"]) == 0, "live_streams row was not atomically cleared on final reply commit!")

    return {
        "ndjson_parsers_claude_opencode_gemini": "passed",
        "live_subprocess_chunk_streaming": "passed",
        "atomic_live_stream_cleanup": "passed",
    }


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="ai-bridge-verify-") as td:
        tmp = Path(td)
        bus_res = test_bus_and_guards(tmp)
        mcp_res = test_mcp_stdio_across_harnesses(tmp)
        charter_res = test_mission_charter_enforcement(tmp)
        codex_sync_res = test_codex_guidance_sync(tmp)
        dsh_multi_res = test_cross_machine_dsh_profiles_and_cordis4(tmp)
        agy_ws_res = test_safe_workspace_and_antigravity_sidecar_sync(tmp)
        magpie_res = test_magpie_style_agent_discovery_and_roster_sync(tmp)
        cli_stream_res = test_universal_cli_live_streaming_and_delta_bus(tmp)
        summary = {
            "ok": True,
            "bus_and_guards": bus_res,
            "mcp_stdio": mcp_res,
            "mission_charter": charter_res,
            "codex_desktop_sync": codex_sync_res,
            "cross_machine_dsh_and_cordis4": dsh_multi_res,
            "safe_workspace_and_agy_sidecar": agy_ws_res,
            "magpie_discovery_and_two_stage_roster": magpie_res,
            "universal_cli_live_streaming": cli_stream_res,
        }
        out_file = tmp / "verification-receipt.json"
        out_file.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
