"""Declarative Adapter Capability Contract & Protocol Version Negotiation (v2.0).

Single source of truth for static catalog capabilities, runtime handshake state,
and on-disk vs. in-memory plugin version drift detection across all 18+ agents.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from bridge_config import APP_VERSION

ADAPTER_PROTOCOL_VERSION = "2.0"

CAPABILITY_KEYS = (
    "auto_pickup",
    "session_resume",
    "streaming",
    "mid_turn_cancel",
    "worktree_write",
    "vision",
    "usage_reporting",
    "model_read",
    "model_write",
    "guidance_sync",
    "acp_config",
)


def _caps(**overrides: bool) -> Dict[str, bool]:
    base = {k: False for k in CAPABILITY_KEYS}
    base.update(overrides)
    return base


STATIC_AGENT_CAPABILITIES: Dict[str, Dict[str, Any]] = {
    "codex": {
        "transport": "codex_mesh",
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "capabilities": _caps(
            auto_pickup=True,
            session_resume=True,
            streaming=True,
            mid_turn_cancel=True,
            worktree_write=(os.name != "nt"),
            vision=True,
            usage_reporting=True,
            model_read=True,
            model_write=True,
            guidance_sync=True,
        ),
    },
    "antigravity": {
        "transport": "mcp_watch",
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "capabilities": _caps(
            auto_pickup=True,
            session_resume=True,
            streaming=True,
            mid_turn_cancel=False,
            worktree_write=False,
            vision=False,
            usage_reporting=False,
            model_read=True,
            model_write=False,
            guidance_sync=True,
        ),
    },
    "dsh": {
        "transport": "dsh_plugin",
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "capabilities": _caps(
            auto_pickup=True,
            session_resume=True,
            streaming=True,
            mid_turn_cancel=True,
            worktree_write=True,
            vision=False,
            usage_reporting=False,
            model_read=True,
            model_write=True,
            guidance_sync=True,
        ),
    },
    "claude-code": {
        "transport": "cli_stream",
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "capabilities": _caps(
            auto_pickup=True,
            session_resume=True,
            streaming=True,
            mid_turn_cancel=True,
            worktree_write=False,
            vision=True,
            usage_reporting=True,
            model_read=True,
            model_write=True,
            guidance_sync=True,
        ),
    },
    "opencode": {
        "transport": "cli_stream",
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "capabilities": _caps(
            auto_pickup=True,
            session_resume=True,
            streaming=True,
            mid_turn_cancel=True,
            worktree_write=False,
            vision=True,
            usage_reporting=True,
            model_read=True,
            model_write=True,
            guidance_sync=True,
        ),
    },
    "minimax-code": {
        "transport": "cli_stream",
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "capabilities": _caps(
            auto_pickup=True,
            session_resume=True,
            streaming=True,
            mid_turn_cancel=True,
            worktree_write=False,
            vision=True,
            usage_reporting=True,
            model_read=False,
            model_write=False,
            guidance_sync=True,
        ),
    },
    "qwen-code": {
        "transport": "cli_stream",
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "capabilities": _caps(
            auto_pickup=True,
            session_resume=True,
            streaming=True,
            mid_turn_cancel=True,
            worktree_write=False,
            vision=False,
            usage_reporting=True,
            model_read=False,
            model_write=False,
            guidance_sync=True,
        ),
    },
    "kimi-code": {
        "transport": "cli_stream",
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "capabilities": _caps(
            auto_pickup=True,
            session_resume=True,
            streaming=True,
            mid_turn_cancel=True,
            worktree_write=False,
            vision=False,
            usage_reporting=False,
            model_read=False,
            model_write=False,
            guidance_sync=True,
        ),
    },
    "gemini-cli": {
        "transport": "cli_stream",
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "capabilities": _caps(
            auto_pickup=True,
            session_resume=True,
            streaming=True,
            mid_turn_cancel=True,
            worktree_write=False,
            vision=False,
            usage_reporting=True,
            model_read=False,
            model_write=False,
            guidance_sync=True,
        ),
    },
    "codebuddy": {
        "transport": "cli_stream",
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "capabilities": _caps(
            auto_pickup=True,
            session_resume=True,
            streaming=True,
            mid_turn_cancel=True,
            worktree_write=False,
            vision=False,
            usage_reporting=True,
            model_read=False,
            model_write=False,
            guidance_sync=True,
        ),
    },
    "cursor": {
        "transport": "cli_stream",
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "capabilities": _caps(
            auto_pickup=True,
            session_resume=True,
            streaming=True,
            mid_turn_cancel=True,
            worktree_write=False,
            vision=False,
            usage_reporting=True,
            model_read=False,
            model_write=False,
            guidance_sync=True,
        ),
    },
    "devin": {
        "transport": "mcp_stdio",
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "capabilities": _caps(
            guidance_sync=True,
        ),
    },
    "ds-bot": {
        "transport": "ds_bot_api",
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "capabilities": _caps(
            auto_pickup=True,
            session_resume=True,
            streaming=False,
            mid_turn_cancel=False,
            worktree_write=False,
            vision=False,
            usage_reporting=False,
            model_read=False,
            model_write=False,
            guidance_sync=True,
        ),
    },
}

_DEFAULT_MCP_CAPS = {
    "transport": "mcp_stdio",
    "protocol_version": ADAPTER_PROTOCOL_VERSION,
    "capabilities": _caps(guidance_sync=True),
}


def sanitize_capabilities(raw: Any) -> Dict[str, bool]:
    """Validate and normalize an adapter's declared capability map."""
    out = _caps()
    if isinstance(raw, dict):
        for key in CAPABILITY_KEYS:
            if key in raw:
                out[key] = bool(raw[key])
    return out


def negotiate_protocol_version(requested: Optional[str]) -> Dict[str, Any]:
    """Negotiate HTTP adapter protocol version (supports 1.0 legacy and 2.0)."""
    req = str(requested or "1.0").strip()
    if req.startswith("2."):
        return {"protocol_version": ADAPTER_PROTOCOL_VERSION, "compatible": True, "legacy": False}
    if req.startswith("1."):
        return {"protocol_version": "1.0", "compatible": True, "legacy": True}
    return {"protocol_version": ADAPTER_PROTOCOL_VERSION, "compatible": False, "legacy": False}


def detect_plugin_drift(agent_id: str, handshake: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Detect when a running host still has an older plugin version loaded in memory."""
    if not handshake:
        return None
    runtime_ver = str(handshake.get("runtime_plugin_version") or handshake.get("adapter_version") or "").strip()
    if not runtime_ver:
        return None
    if runtime_ver != APP_VERSION:
        return {
            "agent_id": agent_id,
            "runtime_version": runtime_ver,
            "expected_version": APP_VERSION,
            "drifted": True,
            "message": f"{agent_id} 运行中插件版本 ({runtime_ver}) 与当前 Mesh ({APP_VERSION}) 不一致，请重启宿主加载新版插件",
        }
    return {
        "agent_id": agent_id,
        "runtime_version": runtime_ver,
        "expected_version": APP_VERSION,
        "drifted": False,
        "message": "",
    }


def resolve_agent_capabilities(
    agent_id: str,
    *,
    handshake: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Merge static catalog declarations with live runtime handshake capabilities."""
    aid = (agent_id or "").lower().strip()
    static = STATIC_AGENT_CAPABILITIES.get(aid, _DEFAULT_MCP_CAPS)
    merged_caps = dict(static["capabilities"])
    proto = static["protocol_version"]
    transport = static["transport"]
    runtime_ver = ""
    handshake_at = None

    if handshake:
        proto = str(handshake.get("protocol_version") or proto)
        transport = str(handshake.get("transport") or transport)
        runtime_ver = str(handshake.get("runtime_plugin_version") or handshake.get("adapter_version") or "")
        handshake_at = handshake.get("handshake_at")
        declared = handshake.get("capabilities")
        if isinstance(declared, dict) and declared:
            for k in CAPABILITY_KEYS:
                if k in declared:
                    merged_caps[k] = bool(declared[k])

    drift = detect_plugin_drift(aid, handshake)
    return {
        "agent_id": aid,
        "transport": transport,
        "protocol_version": proto,
        "runtime_plugin_version": runtime_ver,
        "expected_version": APP_VERSION,
        "version_drift": bool(drift and drift["drifted"]),
        "drift_message": (drift["message"] if drift and drift["drifted"] else ""),
        "handshake_at": handshake_at,
        "capabilities": merged_caps,
    }


def build_capability_matrix(
    agent_ids: List[str],
    handshakes: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Dict[str, Any]]:
    hs_map = handshakes or {}
    return {
        aid: resolve_agent_capabilities(aid, handshake=hs_map.get(aid))
        for aid in agent_ids
    }


def run_adapter_selftest(
    agent_id: Optional[str] = None,
    *,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Standalone zero-billing Protocol v2.0 adapter self-test suite (CLI / developer tool).

    Verifies:
    1. Protocol v2.0 & legacy v1.0 version negotiation and plugin drift detection.
    2. Discovery & `catalog_preflight` status for the target agent (or all 20 catalog agents).
    3. Real in-process MCP stdio server handshake (`initialize`, `tools/list` = 25 tools, `ping`).
    4. `ModelAdapter` Protocol v2 handshake + `AcpSession` negotiation/sync/cancel contract
       against a disposable loopback HTTP server (zero external LLM calls).
    """
    import hmac
    import io
    import json
    import secrets
    import tempfile
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from agent_discovery import discover_all_agents
    from bridge_config import get_config
    from bridge_mcp import BridgeMCPServer
    from mesh_acp import AcpSession, negotiate_version
    from mesh_host_adapter import ModelAdapter
    from mesh_preflight import catalog_preflight

    cfg = get_config()
    discovered = discover_all_agents(cfg)
    disc_map = {str(d["agent_id"]).lower(): d for d in discovered}
    target_aid = (agent_id or "").strip().lower() or None
    if target_aid and target_aid not in disc_map and target_aid not in STATIC_AGENT_CAPABILITIES:
        return {
            "ok": False,
            "error": f"未知客户端 ID '{target_aid}'",
            "known_agents": sorted(set(disc_map) | set(STATIC_AGENT_CAPABILITIES)),
        }

    target_ids = [target_aid] if target_aid else sorted(set(disc_map) | set(STATIC_AGENT_CAPABILITIES))
    checks: List[Dict[str, Any]] = []

    # 1. Protocol negotiation & drift detection check
    neg2 = negotiate_protocol_version("2.0")
    neg1 = negotiate_protocol_version("1.0")
    neg_bad = negotiate_protocol_version("9.9")
    drift_hit = detect_plugin_drift(target_ids[0], {"runtime_plugin_version": "1.8.3"})
    drift_ok = detect_plugin_drift(target_ids[0], {"runtime_plugin_version": APP_VERSION})
    proto_ok = (
        neg2["compatible"] and not neg2["legacy"]
        and neg1["compatible"] and neg1["legacy"]
        and not neg_bad["compatible"]
        and bool(drift_hit and drift_hit["drifted"])
        and bool(drift_ok and not drift_ok["drifted"])
    )
    checks.append({
        "name": "protocol_v2_negotiation_and_drift",
        "ok": proto_ok,
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "expected_app_version": APP_VERSION,
    })

    # 2. Capability matrix & catalog preflight check
    all_pf = catalog_preflight(cfg, discovered=discovered, handshakes={})
    cap_matrix = build_capability_matrix(target_ids, handshakes={})
    caps_ok = all(
        set(row["capabilities"].keys()) == set(CAPABILITY_KEYS) and row["protocol_version"] == ADAPTER_PROTOCOL_VERSION
        for row in cap_matrix.values()
    )
    checks.append({
        "name": "capability_contract_schema",
        "ok": caps_ok,
        "agents_checked": len(target_ids),
    })

    # 3. Real MCP stdio handshake (strictly disposable DB so user state is never touched)
    probe_agent = target_aid or "codex"
    with tempfile.TemporaryDirectory(prefix="mesh-selftest-") as td:
        tmp_db = os.path.join(td, "selftest.db")
        srv = BridgeMCPServer(agent_id=probe_agent, db_path=tmp_db)
        req_lines = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping", "params": {}}),
        ]) + "\n"
        out_buf = io.BytesIO()
        srv.serve_stdio(io.BytesIO(req_lines.encode("utf-8")), out_buf)
        resps = [json.loads(line) for line in out_buf.getvalue().decode("utf-8").splitlines() if line.strip()]
        tools_list = next((r.get("result", {}).get("tools", []) for r in resps if r.get("id") == 2), [])
        mcp_ok = len(resps) == 3 and len(tools_list) >= 25 and any(r.get("id") == 3 and "result" in r for r in resps)
        checks.append({
            "name": "mcp_stdio_handshake",
            "ok": mcp_ok,
            "agent_id": probe_agent,
            "tool_count": len(tools_list),
        })

        # 4. ModelAdapter Protocol v2 handshake + AcpSession contract check over loopback
        recorded_handshake: Dict[str, Any] = {}
        expected_tok = secrets.token_urlsafe(24)

        class _MockHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_POST(self):
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    self.send_response(400)
                    self.end_headers()
                    return
                if length < 0 or length > 65536:
                    self.send_response(413)
                    self.end_headers()
                    return
                auth_hdr = self.headers.get("Authorization") or ""
                if not hmac.compare_digest(auth_hdr, f"Bearer {expected_tok}"):
                    self.send_response(401)
                    self.end_headers()
                    return
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                if self.path.endswith("/handshake"):
                    recorded_handshake.update(body)
                resp = json.dumps({"ok": True, "protocol_version": ADAPTER_PROTOCOL_VERSION}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        httpd = HTTPServer(("127.0.0.1", 0), _MockHandler)
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            adapter = ModelAdapter(
                probe_agent,
                httpd.server_port,
                expected_tok,
                snapshot=lambda: {"models": [], "current": None, "sessions": {}},
                apply=lambda sid, old, target: None,
                outbox_path=os.path.join(td, "outbox.json"),
                adapter_version=APP_VERSION,
            )
            hs_res = adapter.handshake()
            acp_ver = negotiate_version([1])
            cancel_calls: List[Any] = []

            def _acp_rpc(method, params):
                if method == "session/cancel":
                    cancel_calls.append(params)
                    return {"cancelled": True}
                if method == "session/set_config_option":
                    return {"configOptions": [
                        {"id": "model", "type": "select", "category": "model", "currentValue": params["value"],
                         "options": [{"value": "m1", "name": "M1"}, {"value": "m2", "name": "M2"}]},
                        {"id": "effort", "type": "select", "category": "thought_level", "currentValue": "high",
                         "options": [{"value": "low", "name": "Low"}, {"value": "high", "name": "High"}]},
                    ]}
                return {}

            sess = AcpSession(_acp_rpc, "sid-selftest", [
                {"id": "model", "type": "select", "category": "model", "currentValue": "m1",
                 "options": [{"value": "m1", "name": "M1"}, {"value": "m2", "name": "M2"}]},
                {"id": "effort", "type": "select", "category": "thought_level", "currentValue": "high",
                 "options": [{"value": "low", "name": "Low"}, {"value": "high", "name": "High"}]},
            ])
            synced = sess.sync({"previous": {"model": "m1", "effort": "high"}, "field": "model", "value": "m2"})
            sess.cancel()
            contract_ok = (
                bool(hs_res.get("ok"))
                and recorded_handshake.get("protocol_version") == ADAPTER_PROTOCOL_VERSION
                and acp_ver == 1
                and synced["current"]["model"] == "m2"
                and len(cancel_calls) == 1
            )
            checks.append({
                "name": "host_adapter_and_acp_contract",
                "ok": contract_ok,
                "acp_version": acp_ver,
            })
        finally:
            httpd.shutdown()
            httpd.server_close()

    overall_ok = all(c["ok"] for c in checks)
    return {
        "ok": overall_ok,
        "mesh_version": APP_VERSION,
        "protocol_version": ADAPTER_PROTOCOL_VERSION,
        "target_agent": target_aid or "all",
        "checks": checks,
        "preflight": {aid: all_pf.get(aid, {"status": "unknown", "detail": ""}) for aid in target_ids},
        "capabilities": cap_matrix,
    }
