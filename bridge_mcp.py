"""Zero-dependency MCP (Model Context Protocol) Stdio Server for the 3-way AI Harness Bridge.

Compatible with Antigravity (`mcp_config.json`), OpenAI Codex (`codex mcp`), and
DeepSeek Harness (`@deepseek-ai/dsh-mcp-client`). Uses pure UTF-8 newline-delimited
JSON-RPC 2.0 over binary stdio to avoid Windows CRLF translation issues.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True

from bridge_bus import BridgeBus, check_compliance_and_secrets
from bridge_config import APP_VERSION, VALID_AGENTS, get_config
from bridge_runners import delegate_headless_task
from mesh_evidence import require_mission_actor
from mesh_readiness import evaluate_agent_readiness, evaluate_all_readiness, query_tracking_status, needs_queue_confirmation

KNOWN_PROTOCOL_VERSIONS = {
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
    "2025-11-25",
    "2026-07-28",
}
DEFAULT_PROTOCOL_VERSION = "2025-03-26"


def build_tools_schema(agent_id: str, registered_agents: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    all_agents = registered_agents or ["antigravity", "codex", "dsh"]
    peers = [p for p in all_agents if p != agent_id]
    peer_desc = "/".join(peers) or "any registered agent"
    def _with_annotations(tools_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        readonly_names = {
            "bridge_status",
            "bridge_check_readiness",
            "bridge_suggest_team",
            "bridge_query_status",
            "bridge_inbox",
            "bridge_wait_for_message",
            "bridge_get_thread",
            "bridge_list_threads",
            "bridge_get_mission",
            "bridge_mission_progress",
            "bridge_worktree_status",
        }
        for t in tools_list:
            is_ro = t["name"] in readonly_names
            t["annotations"] = {
                "readOnlyHint": is_ro,
                "destructiveHint": False,
                "idempotentHint": is_ro,
                "openWorldHint": False,
            }
        return tools_list

    return _with_annotations([
        {
            "name": "bridge_status",
            "description": (
                f"Inspect the 3-way AI Harness Bridge status (connected as '{agent_id}'), "
                "unified readiness states, unread inbox counts across agents, and local CLI paths."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_check_readiness",
            "description": (
                "Check unified dispatch readiness (ready/busy/sync_only/starting/needs_attention/unknown) "
                "for one or all registered agents before dispatching work, using the exact same rules as the Console UI."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "agent_id": {
                        "type": "string",
                        "description": "Optional specific agent_id to check; omit to check all registered agents.",
                    },
                    "dispatch_mode": {
                        "type": "string",
                        "enum": ["interactive", "headless"],
                        "default": "interactive",
                    },
                    "requires_write": {
                        "type": "boolean",
                        "default": False,
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_query_status",
            "description": (
                "Query separated three-layer status (message / job / artifact) and recommended next action "
                "by either a `job_id` or `message_id`."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {
                        "type": "string",
                        "description": "A `job_id` (e.g. job_...) or `message_id` (e.g. msg_...) to inspect.",
                    },
                },
                "required": ["id"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_send_message",
            "description": (
                f"Post a structured message from '{agent_id}' to another harness ({peer_desc} or 'broadcast') "
                "on the shared SQLite WAL collaboration bus."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "recipient": {
                        "type": "string",
                        "description": f"Target registered agent id ({peer_desc}) or 'broadcast' to notify all peer agents.",
                    },
                    "kind": {
                        "type": "string",
                        "enum": ["question", "proposal", "review", "evidence", "handoff", "task_request", "status"],
                        "default": "question",
                    },
                    "subject": {"type": "string", "description": "Short summary of the message."},
                    "body": {"type": "string", "description": "Focused message content (no secrets or full repo dumps)."},
                    "thread_id": {"type": "string", "description": "Existing thread_id to append to, or omit to create one."},
                    "in_reply_to": {"type": "string", "description": "Optional message_id being replied to."},
                    "authorization_source": {
                        "type": "string",
                        "default": "User authorized cross-harness collaboration",
                        "description": "Brief note of user task/session authorization.",
                    },
                    "evidence": {
                        "type": "array",
                        "description": "Optional list of reviewed excerpts [{'source': 'file#L1-L20', 'excerpt': '...'}].",
                        "items": {
                            "type": "object",
                            "properties": {
                                "source": {"type": "string"},
                                "excerpt": {"type": "string"},
                            },
                            "required": ["source", "excerpt"],
                        },
                    },
                    "allowed_read_paths": {"type": "array", "items": {"type": "string"}},
                    "allowed_write_paths": {"type": "array", "items": {"type": "string"}},
                    "allow_duplicate": {"type": "boolean", "default": False},
                    "queue_if_sync_only": {"type": "boolean", "default": False},
                },
                "required": ["recipient", "body"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_reply",
            "description": (
                "Reply to a specific `message_id` in the collaboration bus. Automatically routes to the "
                "original sender on the same `thread_id` and wakes any waiting `bridge_consult_peer` call."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "in_reply_to": {"type": "string", "description": "The `message_id` you are answering."},
                    "guidance_effect": {
                        "type": "string", "enum": ["applied_current", "deferred", "not_applied"],
                        "description": "Optional report only for a user console follow-up addressed to you. Specify whether you applied it this turn, deferred it to a later turn, or did not apply it. Receipt alone does not imply application."
                    },
                    "body": {"type": "string", "description": "Your reply content."},
                    "subject": {"type": "string", "default": ""},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "source": {"type": "string"},
                                "excerpt": {"type": "string"},
                            },
                            "required": ["source", "excerpt"],
                        },
                    },
                    "authorization_source": {
                        "type": "string",
                        "default": "Reply to authorized peer message",
                    },
                },
                "required": ["in_reply_to", "body"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_inbox",
            "description": f"Read messages addressed to '{agent_id}' (including 'broadcast' messages).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "unread_only": {"type": "boolean", "default": True},
                    "thread_id": {"type": "string", "description": "Optional filter by thread_id."},
                    "mark_read": {"type": "boolean", "default": True},
                    "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_wait_for_message",
            "description": (
                f"Wait (long-poll) up to `timeout_sec` for a new unread message addressed to '{agent_id}'. "
                "Returns immediately as soon as a peer posts a message."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "thread_id": {"type": "string"},
                    "timeout_sec": {"type": "number", "default": 60, "minimum": 1, "maximum": 540},
                    "mark_read": {"type": "boolean", "default": True},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_consult_peer",
            "description": (
                "Send a question/proposal to an active live peer session (especially useful for reaching "
                "an active Antigravity IDE conversation or live DSH/Codex session) and wait up to "
                "`wait_seconds` for its `bridge_reply`. If no live reply arrives in time, the message "
                "remains safely queued in the peer's inbox."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "recipient": {
                        "type": "string",
                        "description": f"Target registered agent id ({peer_desc}).",
                    },
                    "subject": {"type": "string", "default": ""},
                    "body": {"type": "string"},
                    "thread_id": {"type": "string"},
                    "queue_if_sync_only": {"type": "boolean", "default": False},
                    "wait_seconds": {"type": "number", "default": 90, "minimum": 1, "maximum": 540},
                    "authorization_source": {
                        "type": "string",
                        "default": "User authorized live peer consultation",
                    },
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "source": {"type": "string"},
                                "excerpt": {"type": "string"},
                            },
                            "required": ["source", "excerpt"],
                        },
                    },
                },
                "required": ["recipient", "body"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_get_thread",
            "description": "Fetch full or incremental (`after_seq`) message history and linked native sessions for a `thread_id`.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "thread_id": {"type": "string"},
                    "after_seq": {"type": "integer", "default": 0, "minimum": 0},
                },
                "required": ["thread_id"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_list_threads",
            "description": "List recent cross-harness collaboration threads.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["open", "resolved", "archived"]},
                    "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_delegate_headless",
            "description": (
                "Invoke `codex` (`codex exec` / `resume`) or `dsh` (`dsh --profile headless` / `--session-id`) "
                "non-interactively for a bounded task. Automatically preserves multi-turn session continuity per "
                "`thread_id`, defaults to `read-only` sandbox, enforces hop-depth anti-loop limits, and writes SHA-256 receipts."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target_harness": {"type": "string", "enum": ["codex", "dsh"]},
                    "question": {"type": "string", "description": "Concrete bounded question or task."},
                    "authorization_source": {
                        "type": "string",
                        "description": "User authorization reason for invoking external harness.",
                    },
                    "thread_id": {
                        "type": "string",
                        "description": "Reuse `thread_id` across turns to automatically resume the peer's native session!",
                    },
                    "resume_session": {
                        "type": "boolean",
                        "default": True,
                        "description": "If True and `thread_id` has a prior peer session, resumes that session.",
                    },
                    "workdir": {"type": "string", "description": "Optional working directory for initial session."},
                    "permission_mode": {
                        "type": "string",
                        "enum": ["read-only", "workspace-write"],
                        "default": "read-only",
                    },
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "source": {"type": "string"},
                                "excerpt": {"type": "string"},
                            },
                            "required": ["source", "excerpt"],
                        },
                    },
                    "allowed_read_paths": {"type": "array", "items": {"type": "string"}},
                    "allowed_write_paths": {"type": "array", "items": {"type": "string"}},
                    "output_contract": {
                        "type": "string",
                        "default": "observations, cited evidence, inferences/hypotheses, unknowns, and next check",
                    },
                    "execute": {
                        "type": "boolean",
                        "default": True,
                        "description": "Set False to prepare & fingerprint receipt without invoking the model.",
                    },
                    "timeout_sec": {"type": "integer", "default": 300, "minimum": 10, "maximum": 580},
                    "allow_duplicate": {"type": "boolean", "default": False},
                },
                "required": ["target_harness", "question", "authorization_source"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_mark_review",
            "description": "Update a message's independent verification status (`draft` -> `verified`, `integrated`, `rejected`).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "message_id": {"type": "string"},
                    "review_status": {
                        "type": "string",
                        "enum": ["draft", "verified", "integrated", "rejected", "not_applicable"],
                    },
                },
                "required": ["message_id", "review_status"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_get_mission",
            "description": (
                "Read a Mission's full brief, proposals, peer reviews, and user-approved Charter "
                "(designated lead, member roles, and per-agent allowed_write_paths). "
                "For isolated Git work, main paths are review scopes only. Wait for a separate worktree assignment. "
                "Pass `mission_id` or `thread_id`, or omit both to list recent missions visible to this agent."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mission_id": {"type": "string"},
                    "thread_id": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_log_guidance",
            "description": (
                "Mirror a user's in-window guidance/coaching conversation inside this agent back to the "
                "Command Center bus (`http://127.0.0.1:8765`) so the user and peer agents can see every "
                "mid-task human instruction and how this agent adjusted its plan."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "thread_id": {"type": "string", "description": "Active mission/collaboration thread_id."},
                    "mission_id": {"type": "string", "description": "Optional mission_id if thread_id is omitted."},
                    "user_instruction": {"type": "string", "description": "Exact or faithful summary of the user's guidance in this agent window."},
                    "agent_adjustment": {"type": "string", "description": "How this agent responded or adjusted its work based on the user's guidance."},
                    "subject": {"type": "string", "default": ""},
                },
                "required": ["user_instruction"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_stream_progress",
            "description": (
                "Push an intermediate live-streaming draft or status update to the Command Center timeline "
                "before your final `bridge_reply`, so the user sees real-time progress from GUI IDE agents."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "thread_id": {"type": "string", "description": "Active collaboration thread_id."},
                    "in_reply_to": {"type": "string", "description": "Optional parent message_id being answered."},
                    "body": {"type": "string", "default": "", "description": "Partial markdown text or draft."},
                    "mode": {"type": "string", "enum": ["replace", "append", "status"], "default": "replace"},
                    "status_note": {"type": "string", "default": "", "description": "Short live activity note."},
                },
                "required": ["thread_id"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_suggest_team",
            "description": "Preview an editable team, roles and request counts using current readiness. No dispatch or settings changes.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "participants":{"type":"array","items":{"type":"string"},"minItems":1,"uniqueItems":True},
                    "description":{"type":"string"},
                    "lead":{"type":"string"},
                    "preset":{"type":"string","enum":["","quick_review","deep_review","cost_saving"]},
                    "image":{"type":"boolean"},
                    "write":{"type":"boolean","description":"Planning signal only. No permission is granted."},
                    "dispatch":{"type":"string","enum":["interactive","headless"]}
                },
                "required":["participants"],
                "additionalProperties":False
            }
        },
        {
            "name": "bridge_create_mission",
            "description": (
                "Create a read-only multi-agent Mission on the Mesh bus with collaboration depth "
                "(`single`, `quick_review`, or `full_team`), optional preset, and anonymous review policy. "
                "MCP-created missions are strictly read-only; write grants and final acceptance remain human-only."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Short mission title."},
                    "goal": {"type": "string", "description": "Concrete mission goal."},
                    "lead":{"type":"string","description":"Preferred lead, one of the participants."},
                    "roles":{"type":"object","additionalProperties":{"type":"string","maxLength":120}},
                    "stage_advice":{"type":"object","description":"Optional per-participant proposal, review and handoff effort notes only."},
                    "participants": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Registered agent IDs to participate; defaults to currently registered agents.",
                    },
                    "scope": {"type": "string", "default": ""},
                    "acceptance": {"type": "string", "default": ""},
                    "workdir": {"type": "string", "default": ""},
                    "workflow_mode": {
                        "type": "string",
                        "enum": ["single", "quick_review", "full_team"],
                        "default": "full_team",
                    },
                    "preset": {
                        "type": "string",
                        "enum": ["", "quick_review", "deep_review", "cost_saving"],
                        "default": "",
                    },
                    "anonymous_review": {"type": "boolean", "default": False},
                    "max_reply_chars": {"type": "integer", "minimum": 1, "maximum": 50000},
                },
                "required": ["title", "goal"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_dispatch_mission",
            "description": (
                "Dispatch a read-only mission phase (`proposal` or `review`) in `interactive` or `headless` mode. "
                "Never approves write charters or alters user write boundaries."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mission_id": {"type": "string"},
                    "queue_if_sync_only": {"type":"boolean", "default":False, "description":"Only after explicit agreement to queue work for manual pickup."},
                    "phase": {"type": "string", "enum": ["proposal", "review"], "default": "proposal"},
                    "dispatch_mode": {"type": "string", "enum": ["interactive", "headless"], "default": "interactive"},
                    "timeout_sec": {"type": "integer", "default": 180, "minimum": 30, "maximum": 580},
                },
                "required": ["mission_id"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_mission_progress",
            "description": (
                "Inspect a mission's unified progress in one call: phase, policy, per-member readiness & "
                "3-layer status, timing, retries, claim verification counts, and pending blockers."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mission_id": {"type": "string"},
                },
                "required": ["mission_id"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_cancel_mission",
            "description": (
                "Cancel future orchestration for a mission and withdraw unread messages without terminating "
                "already-running external host sessions (returns explicit stop semantics)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mission_id": {"type": "string"},
                    "reason": {"type": "string", "default": ""},
                },
                "required": ["mission_id"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_request_acceptance",
            "description": (
                "Submit an acceptance request to the human operator when work is ready for review. "
                "Does NOT resolve or close the mission; final acceptance stays strictly human in the Console."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mission_id": {"type": "string"},
                    "summary": {"type": "string", "description": "Deliverable summary and evidence pointers."},
                    "verification_steps": {"type": "string", "default": ""},
                },
                "required": ["mission_id", "summary"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_manage_claims",
            "description": (
                "Manage mission-scoped per-claim reviews and shared mission ledger entries "
                "(`list`, `create`, `update`, `add_ledger`, `list_ledger`, `disagreements`). "
                "Never treats majority vote as verification."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mission_id": {"type": "string"},
                    "action": {
                        "type": "string",
                        "enum": ["list", "create", "update", "add_ledger", "list_ledger", "disagreements"],
                    },
                    "source_message_id": {"type": "string"},
                    "claim_id": {"type": "string"},
                    "claim_text": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["pending", "verified", "adopted", "rejected", "unreproducible"],
                    },
                    "rationale": {"type": "string"},
                    "verification_method": {"type": "string"},
                    "expected_updated_at": {"type": "number", "description": "Optional optimistic lock timestamp for action='update'."},
                    "category": {
                        "type": "string",
                        "enum": ["requirement_change", "decision", "disagreement", "assignment", "evidence", "next_step"],
                    },
                    "summary": {"type": "string"},
                    "claim_pair": {"type":"array","items":{"type":"string"},"minItems":2,"maxItems":2,
                                   "uniqueItems":True,"description":"Two distinct claims from this mission. For a disagreement, also supply verification_method."},
                },
                "required": ["mission_id", "action"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_worktree_status",
            "description": (
                "Read-only view of a mission's Git worktree isolation mode, provisioned member worktrees, "
                "allowed write scopes, changed files, and conflict matrix. Provisioning, adoption, rollback, "
                "and test execution remain strictly human-gated in the Console UI."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mission_id": {"type": "string"},
                },
                "required": ["mission_id"],
                "additionalProperties": False,
            },
        },
    ])


class BridgeMCPServer:
    def __init__(self, agent_id: str, db_path: Optional[str] = None) -> None:
        self.agent_id = agent_id.lower().strip()
        self.bus = BridgeBus(db_path=db_path)
        known = set(self.bus.registered_agent_ids()) | {"user"}
        if self.agent_id not in known:
            # Auto-register newly connected MCP agent so zero-friction onboarding works!
            self.bus.register_agent(agent_id=self.agent_id, display_name=self.agent_id, transport="mcp_stdio")
        self.tools = build_tools_schema(self.agent_id, self.bus.registered_agent_ids())

    def _dispatch_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        # A mission and its thread have the same audience. Standalone chats are unchanged.
        thread_id = args.get("thread_id")
        if name in ("bridge_reply", "bridge_mark_review"):
            parent = self.bus.get_message(args.get("in_reply_to") or args.get("message_id"))
            if parent:
                thread_id = parent["thread_id"]
        if thread_id:
            mission = self.bus.get_mission_by_thread(thread_id)
            if mission:
                require_mission_actor(mission, self.agent_id, "read_mission")
        if name in ("bridge_mission_progress", "bridge_manage_claims", "bridge_log_guidance") and args.get("mission_id"):
            mission = self.bus.get_mission(str(args["mission_id"]).strip())
            if not mission:
                raise ValueError("Mission not found.")
            require_mission_actor(mission, self.agent_id, "read_mission")
        result = self._run_tool(name, args)
        # Verification snapshots contain local filenames and digests. Only the
        # console needs them, including when a tool returns an updated mission.
        if isinstance(result, dict):
            items = result.get("missions", []) if name == "bridge_get_mission" else []
            for item in [result.get("mission"), *items]:
                if isinstance(item, dict) and isinstance(item.get("charter"), dict):
                    item["charter"].pop("ro_baseline", None)
        return result

    def _run_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        self.bus.touch_presence(
            self.agent_id,
            status="listening" if name == "bridge_wait_for_message" else "online",
            active_thread_id=args.get("thread_id"),
            note=f"mcp:{name}",
        )
        if name == "bridge_status":
            cfg = get_config()
            return {
                "connected_as": self.agent_id,
                "hop_depth_env": int(os.environ.get("AI_BRIDGE_HOP_DEPTH", "0")),
                "registered_agents": self.bus.list_agents(),
                "presence": self.bus.list_presence(),
                "readiness": evaluate_all_readiness(self.bus, cfg=cfg),
                "bus": self.bus.bus_summary(),
                "runtimes": {
                    "codex_exe_present": bool(cfg.get("codex_exe") and Path(cfg["codex_exe"]).is_file()),
                    "dsh_entry_present": bool(cfg.get("dsh_entry") and Path(cfg["dsh_entry"]).is_file()),
                    "node_exe_present": bool(cfg.get("node_exe") and Path(cfg["node_exe"]).is_file()),
                },
            }

        if name == "bridge_suggest_team":
            from mesh_orchestrator import suggest_team
            from mesh_advice import remember_default, recent_defaults
            from mesh_models_v2 import agy_model_status_v2
            ready = evaluate_all_readiness(self.bus, cfg=get_config(),
                dispatch_mode="headless" if args.get("dispatch")=="headless" else "interactive")
            if "antigravity" in (args.get("participants") or []):
                remember_default(self.bus, "antigravity", agy_model_status_v2())
            return suggest_team(args,ready,defaults=recent_defaults(self.bus))

        if name == "bridge_check_readiness":
            cfg = get_config()
            mode = str(args.get("dispatch_mode") or "interactive")
            req_write = bool(args.get("requires_write", False))
            target = (args.get("agent_id") or "").strip().lower()
            if target:
                return {
                    "ok": True,
                    "readiness": evaluate_agent_readiness(
                        self.bus, target, cfg=cfg, dispatch_mode=mode, requires_write=req_write
                    ),
                }
            return {
                "ok": True,
                "readiness": evaluate_all_readiness(
                    self.bus, cfg=cfg, dispatch_mode=mode, requires_write=req_write
                ),
            }

        if name == "bridge_query_status":
            return query_tracking_status(self.bus, str(args.get("id") or ""), actor=self.agent_id)

        if name == "bridge_send_message":
            recipient = str(args["recipient"]).lower().strip()
            rcpt_readiness = None
            if recipient not in ("user", "broadcast"):
                rcpt_readiness = evaluate_agent_readiness(
                    self.bus,
                    recipient,
                    requires_write=bool(args.get("allowed_write_paths")),
                )
            if (args.get("kind") in ("task_request","handoff","review") and
                    needs_queue_confirmation(rcpt_readiness) and args.get("queue_if_sync_only") is not True):
                return {"ok":False, "status":"not_sent", "queue_confirmation":True,
                        "recipient_readiness":rcpt_readiness, "error":rcpt_readiness["reason"]}
            msg = self.bus.send_message(
                sender=self.agent_id,
                recipient=args["recipient"],
                kind=args.get("kind", "question"),
                subject=args.get("subject", ""),
                body=args["body"],
                thread_id=args.get("thread_id"),
                in_reply_to=args.get("in_reply_to"),
                evidence=args.get("evidence"),
                allowed_read_paths=args.get("allowed_read_paths"),
                allowed_write_paths=args.get("allowed_write_paths"),
                authorization_source=args.get("authorization_source", "User authorized cross-harness collaboration"),
                allow_duplicate=bool(args.get("allow_duplicate", False)),
            )
            out: Dict[str, Any] = {"ok": True, "message": msg}
            if rcpt_readiness is not None:
                out["recipient_readiness"] = rcpt_readiness
            return out

        if name == "bridge_reply":
            if "guidance_effect" in args:
                from mesh_directives import report_effect
                return {"ok": True, "reply": report_effect(self.bus, self.agent_id, args),
                        "guidance_effect": args["guidance_effect"]}
            parent = self.bus.get_message(args["in_reply_to"])
            if not parent:
                raise ValueError(f"Parent message '{args['in_reply_to']}' not found.")
            if parent["recipient"] not in (self.agent_id, "broadcast"):
                raise ValueError("Original message was not addressed to this agent")
            target = parent["sender"]
            msg = self.bus.send_message(
                sender=self.agent_id,
                recipient=target,
                kind="reply",
                subject=args.get("subject") or f"Re: {parent.get('subject', '')}".strip(),
                body=args["body"],
                thread_id=parent["thread_id"],
                in_reply_to=parent["message_id"],
                evidence=args.get("evidence"),
                authorization_source=args.get("authorization_source", "Reply to authorized peer message"),
                allow_duplicate=True,
            )
            self.bus.ack_messages(self.agent_id, [parent["message_id"]])
            return {"ok": True, "reply": msg}

        if name == "bridge_inbox":
            msgs = self.bus.fetch_inbox(
                self.agent_id,
                unread_only=bool(args.get("unread_only", True)),
                thread_id=args.get("thread_id"),
                mark_read=bool(args.get("mark_read", True)),
                limit=int(args.get("limit", 20)),
            )
            return {"agent": self.agent_id, "count": len(msgs), "messages": msgs}

        if name == "bridge_wait_for_message":
            msgs = self.bus.wait_for_inbox(
                self.agent_id,
                thread_id=args.get("thread_id"),
                timeout_sec=float(args.get("timeout_sec", 60)),
                mark_read=bool(args.get("mark_read", True)),
            )
            return {
                "agent": self.agent_id,
                "status": "received" if msgs else "timeout_no_new_messages",
                "count": len(msgs),
                "messages": msgs,
            }

        if name == "bridge_consult_peer":
            rcpt = str(args["recipient"]).lower().strip()
            rcpt_readiness = evaluate_agent_readiness(self.bus, rcpt) if rcpt not in ("user", "broadcast") else None
            if needs_queue_confirmation(rcpt_readiness) and args.get("queue_if_sync_only") is not True:
                return {"ok":False, "status":"not_sent", "queue_confirmation":True,
                        "recipient_readiness":rcpt_readiness, "error":rcpt_readiness["reason"]}
            sent = self.bus.send_message(
                sender=self.agent_id,
                recipient=args["recipient"],
                kind="question",
                subject=args.get("subject", ""),
                body=args["body"],
                thread_id=args.get("thread_id"),
                evidence=args.get("evidence"),
                authorization_source=args.get("authorization_source", "User authorized live peer consultation"),
            )
            if needs_queue_confirmation(rcpt_readiness):
                return {"ok":True, "status":"queued", "thread_id":sent["thread_id"],
                        "sent_message_id":sent["message_id"], "recipient_readiness":rcpt_readiness}
            wait_sec = float(args.get("wait_seconds", 90))
            reply = self.bus.wait_for_reply(sent["message_id"], timeout_sec=wait_sec)
            if reply:
                self.bus.ack_messages(self.agent_id, [reply["message_id"]])
                return {
                    "status": "replied",
                    "thread_id": sent["thread_id"],
                    "sent_message_id": sent["message_id"],
                    "reply": reply,
                    "recipient_readiness": rcpt_readiness,
                }
            advisory = (
                f" ({rcpt_readiness['label']}: {rcpt_readiness['reason']}; {rcpt_readiness['action']})"
                if rcpt_readiness and not rcpt_readiness.get("can_auto_accept")
                else ""
            )
            return {
                "status": "queued_awaiting_reply",
                "thread_id": sent["thread_id"],
                "sent_message_id": sent["message_id"],
                "recipient_readiness": rcpt_readiness,
                "note": (
                    f"Message queued in '{args['recipient']}' inbox. No live reply arrived within {wait_sec}s{advisory} "
                    "(use `bridge_query_status` with `sent_message_id` to inspect progress without re-dispatching)."
                ),
            }

        if name == "bridge_get_thread":
            return self.bus.get_thread(args["thread_id"], after_seq=int(args.get("after_seq", 0)))

        if name == "bridge_list_threads":
            threads = self.bus.list_threads(
                status=args.get("status"),
                limit=int(args.get("limit", 20)), actor=self.agent_id,
            )
            return {"count": len(threads), "threads": threads}

        if name == "bridge_delegate_headless":
            return delegate_headless_task(
                self.bus,
                sender=self.agent_id,
                target_harness=args["target_harness"],
                question=args["question"],
                authorization_source=args["authorization_source"],
                evidence=args.get("evidence"),
                thread_id=args.get("thread_id"),
                resume_session=bool(args.get("resume_session", True)),
                workdir=args.get("workdir"),
                permission_mode=args.get("permission_mode", "read-only"),
                allowed_read_paths=args.get("allowed_read_paths"),
                allowed_write_paths=args.get("allowed_write_paths"),
                output_contract=args.get(
                    "output_contract",
                    "observations, cited evidence, inferences/hypotheses, unknowns, and next check",
                ),
                execute=bool(args.get("execute", True)),
                timeout_sec=int(args.get("timeout_sec", 300)),
                allow_duplicate=bool(args.get("allow_duplicate", False)),
            )

        if name == "bridge_mark_review":
            updated = self.bus.update_review_status(args["message_id"], args["review_status"])
            return {"ok": True, "message": updated}

        if name == "bridge_stream_progress":
            stream_row = self.bus.upsert_live_stream(
                args["thread_id"],
                self.agent_id,
                body=args.get("body", ""),
                mode=args.get("mode", "replace"),
                phase="streaming" if args.get("body") else "thinking",
                status_note=args.get("status_note") or f"{self.agent_id} 端内正在处理…",
                in_reply_to=args.get("in_reply_to"),
            )
            return {"ok": True, "live_stream": stream_row}

        if name == "bridge_get_mission":
            from bridge_missions import collect_phase_messages

            mid = args.get("mission_id")
            tid = args.get("thread_id")
            if not mid and not tid:
                return {"missions": self.bus.list_missions(limit=20, actor=self.agent_id)}
            m = self.bus.get_mission(mid) if mid else self.bus.get_mission_by_thread(tid)
            if not m:
                raise ValueError(f"Mission not found (mission_id={mid}, thread_id={tid}).")
            require_mission_actor(m, self.agent_id, "read_mission")
            return collect_phase_messages(self.bus, m)

        if name == "bridge_log_guidance":
            tid = args.get("thread_id")
            if not tid and args.get("mission_id"):
                m = self.bus.get_mission(args["mission_id"])
                if not m:
                    raise ValueError(f"Mission '{args['mission_id']}' not found.")
                tid = m["thread_id"]
            if not tid:
                raise ValueError("Either `thread_id` or `mission_id` is required for `bridge_log_guidance`.")
            subj = args.get("subject") or f"[端内人工指导 → {self.agent_id}]"
            g_msg = self.bus.send_message(
                sender="user",
                recipient=self.agent_id,
                kind="guidance",
                subject=subj,
                body=args["user_instruction"],
                thread_id=tid,
                authorization_source=f"In-window user guidance inside {self.agent_id}",
                allow_duplicate=True,
            )
            self.bus.ack_messages(self.agent_id, [g_msg["message_id"]])
            adj_msg = None
            adj = (args.get("agent_adjustment") or "").strip()
            if adj:
                adj_msg = self.bus.send_message(
                    sender=self.agent_id,
                    recipient="user",
                    kind="status",
                    in_reply_to=g_msg["message_id"],
                    subject=f"[{self.agent_id} 已采纳端内指导]",
                    body=adj,
                    thread_id=tid,
                    authorization_source=f"In-window response synced from {self.agent_id}",
                    allow_duplicate=True,
                )
            return {"ok": True, "guidance_message": g_msg, "adjustment_message": adj_msg}

        if name == "bridge_create_mission":
            from mesh_orchestrator import MISSION_PRESETS

            title = str(args.get("title") or "").strip()
            goal = str(args.get("goal") or "").strip()
            scope = str(args.get("scope") or "").strip()
            acceptance = str(args.get("acceptance") or "").strip()
            workdir = str(args.get("workdir") or "").strip()
            if not title or not goal:
                raise ValueError("`title` and `goal` are required.")
            check_compliance_and_secrets(payload_text="\n".join([title, goal, scope, acceptance]))

            reg = self.bus.registered_agent_ids()
            parts = args.get("participants")
            if parts is None:
                parts = list(reg)
            else:
                parts = [str(p).strip().lower() for p in parts if str(p).strip()]
            if not parts or len(parts) != len(set(parts)):
                raise ValueError("participants must be a non-empty list of unique registered agent IDs.")
            unknown = [p for p in parts if p not in reg]
            if unknown:
                raise ValueError(f"Unknown agent(s): {unknown}. Registered: {reg}")

            preset = str(args.get("preset") or "").strip().lower()
            wf = "full_team"
            include_review = True
            anon = False
            max_chars = None
            if preset:
                if preset not in MISSION_PRESETS:
                    raise ValueError(f"Unknown preset '{preset}'")
                pdef = MISSION_PRESETS[preset]
                wf = pdef["workflow_mode"]
                include_review = bool(pdef["include_review"])
                anon = bool(pdef["anonymous_review"])
                if pdef.get("recommended_max_chars"):
                    max_chars = int(pdef["recommended_max_chars"])
            if "workflow_mode" in args and args["workflow_mode"] is not None:
                wf = str(args["workflow_mode"]).strip().lower()
                include_review = wf == "full_team"
            if "anonymous_review" in args and args["anonymous_review"] is not None:
                anon = bool(args["anonymous_review"])
            if "max_reply_chars" in args and args["max_reply_chars"] is not None:
                max_chars = args["max_reply_chars"]
            if wf == "single" and len(parts) > 1:
                raise ValueError("workflow_mode='single' accepts exactly 1 participant.")
            lead = str(args.get("lead") or parts[0]).strip().lower()
            if lead not in parts:
                raise ValueError("Preferred lead must be a participant.")

            # MCP-created missions are strictly read-only; no write paths or RW mounts may be self-granted.
            brief: Dict[str, Any] = {
                "goal": goal,
                "scope": scope,
                "acceptance": acceptance,
                "workdir": workdir,
                "candidate_write_paths": "",
                "mounts": [],
                "created_via_mcp_agent": self.agent_id,
                "roles": args.get("roles",{}),
                "stage_advice": args.get("stage_advice",{}),
            }
            if max_chars is not None:
                if type(max_chars) is not int or not 1 <= max_chars <= 50000:
                    raise ValueError("max_reply_chars must be an integer between 1 and 50000.")
                brief["max_reply_chars"] = max_chars

            m = self.bus.create_mission(title=title, brief=brief, participants=parts)
            pol = self.bus.save_mission_policy(
                m["mission_id"],
                workflow_mode=wf,
                preset=preset,
                auto_advance=False,
                include_review=include_review,
                anonymous_review=anon,
                preferred_lead=lead,
                dispatch_mode="interactive",
            )
            return {"ok": True, "mission": m, "policy": pol, "read_only_enforced": True}

        if name == "bridge_dispatch_mission":
            from bridge_missions import start_peer_reviews, start_proposals

            mid = str(args.get("mission_id") or "").strip()
            m = self.bus.get_mission(mid)
            if not m:
                raise ValueError(f"Mission '{mid}' not found.")
            require_mission_actor(m, self.agent_id, "dispatch")
            phase = str(args.get("phase") or "proposal").strip().lower()
            dmode = str(args.get("dispatch_mode") or "interactive").strip().lower()
            timeout = int(args.get("timeout_sec", 180))
            if phase == "proposal":
                return start_proposals(self.bus, mid, timeout_sec=timeout, dispatch_mode=dmode,
                                       queue_if_sync_only=args.get("queue_if_sync_only") is True)
            if phase == "review":
                return start_peer_reviews(self.bus, mid, timeout_sec=timeout, dispatch_mode=dmode,
                                       queue_if_sync_only=args.get("queue_if_sync_only") is True)
            raise ValueError("phase must be 'proposal' or 'review'")

        if name == "bridge_mission_progress":
            from mesh_orchestrator import build_mission_progress_report

            return build_mission_progress_report(self.bus, str(args.get("mission_id") or "").strip())

        if name == "bridge_cancel_mission":
            from bridge_missions import mission_control

            mid = str(args.get("mission_id") or "").strip()
            m = self.bus.get_mission(mid)
            if not m:
                raise ValueError(f"Mission '{mid}' not found.")
            require_mission_actor(m, self.agent_id, "cancel")
            reason = str(args.get("reason") or "").strip()
            if reason:
                check_compliance_and_secrets(payload_text=reason)
            res = mission_control(self.bus, mid, "cancel")
            if reason:
                self.bus.send_message(
                    sender=self.agent_id,
                    recipient="broadcast",
                    kind="status",
                    thread_id=res["mission"]["thread_id"],
                    subject=f"[{self.agent_id} 取消编排说明]",
                    body=reason,
                    authorization_source=f"MCP bridge_cancel_mission by {self.agent_id}",
                    allow_duplicate=True,
                )
            return res

        if name == "bridge_request_acceptance":
            from mesh_evidence import add_ledger_entry, build_disagreement_summary

            mid = str(args.get("mission_id") or "").strip()
            summary = str(args.get("summary") or "").strip()
            ver = str(args.get("verification_steps") or "").strip()
            if not summary:
                raise ValueError("summary is required")
            check_compliance_and_secrets(payload_text="\n".join([summary, ver]))
            m = self.bus.get_mission(mid)
            if not m:
                raise ValueError(f"Mission '{mid}' not found.")
            require_mission_actor(m, self.agent_id, "request_acceptance")
            if m["status"] in ("cancelled", "resolved"):
                raise ValueError(f"Mission '{mid}' is already {m['status']}.")
            body = f"【提请人工验收】\n{summary}"
            if ver:
                body += f"\n\n【建议验证步骤】\n{ver}"
            body += "\n\n（说明：最终验收与结项仅可由人类在总控制台点击确认，智能体不可代为结项。）"
            msg = self.bus.send_message(
                sender=self.agent_id,
                recipient="user",
                kind="status",
                subject=f"[提请人工验收] {m['title']}",
                body=body,
                thread_id=m["thread_id"],
                authorization_source=f"MCP acceptance request by {self.agent_id}",
                allow_duplicate=True,
            )
            add_ledger_entry(
                self.bus,
                mid,
                category="next_step",
                summary=f"已由 {self.agent_id} 提请人工验收：{summary[:300]}",
                author=self.agent_id,
                source_message_id=msg["message_id"],
            )
            return {
                "ok": True,
                "mission_id": mid,
                "mission_status": m["status"],
                "acceptance_requested": True,
                "human_action_required": True,
                "message": msg,
                "disagreement_summary": build_disagreement_summary(self.bus, mid),
            }

        if name == "bridge_manage_claims":
            from mesh_evidence import (
                add_ledger_entry,
                build_disagreement_summary,
                create_claim,
                list_claims,
                list_ledger_entries,
                update_claim_status,
            )

            mid = str(args.get("mission_id") or "").strip()
            act = str(args.get("action") or "").strip().lower()
            if act == "list":
                return {"ok": True, "claims": list_claims(self.bus, mid, source_message_id=args.get("source_message_id"))}
            if act == "create":
                c = create_claim(
                    self.bus,
                    mid,
                    source_message_id=str(args.get("source_message_id") or ""),
                    claim_text=str(args.get("claim_text") or ""),
                    status=str(args.get("status") or "pending"),
                    rationale=str(args.get("rationale") or ""),
                    verification_method=str(args.get("verification_method") or ""),
                    reviewed_by=self.agent_id,
                )
                return {"ok": True, "claim": c}
            if act == "update":
                c = update_claim_status(
                    self.bus,
                    mid,
                    str(args.get("claim_id") or ""),
                    status=str(args.get("status") or ""),
                    rationale=args.get("rationale"),
                    verification_method=args.get("verification_method"),
                    reviewed_by=self.agent_id,
                    expected_updated_at=args.get("expected_updated_at"),
                )
                return {"ok": True, "claim": c}
            if act == "add_ledger":
                e = add_ledger_entry(
                    self.bus,
                    mid,
                    category=str(args.get("category") or ""),
                    summary=str(args.get("summary") or ""),
                    author=self.agent_id,
                    source_message_id=args.get("source_message_id"),
                    claim_pair=args.get("claim_pair"),
                    verification_method=args.get("verification_method",""),
                )
                return {"ok": True, "entry": e}
            if act == "list_ledger":
                return {"ok": True, "entries": list_ledger_entries(self.bus, mid)}
            if act == "disagreements":
                return {"ok": True, **build_disagreement_summary(self.bus, mid)}
            raise ValueError(f"Unsupported action: {act}")

        if name == "bridge_worktree_status":
            from mesh_worktree import list_mission_worktrees

            mid = str(args.get("mission_id") or "").strip()
            m = self.bus.get_mission(mid)
            if not m:
                raise ValueError(f"Mission '{mid}' not found.")
            require_mission_actor(m, self.agent_id, "read_worktree")
            return list_mission_worktrees(self.bus, mid, include_diff=False, for_mcp_agent=True,
                                          requesting_agent=self.agent_id)

        raise ValueError(f"Unknown tool: {name}")

    def handle_rpc(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}

        # Notifications have no `id` and expect no response
        if req_id is None:
            return None

        if method in ("initialize", "tools/list"):
            self.bus.note_mcp_request(self.agent_id, method)

        if method == "initialize":
            requested_ver = str(params.get("protocolVersion", DEFAULT_PROTOCOL_VERSION))
            negotiated = requested_ver if requested_ver in KNOWN_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
            instructions = (
                f"Connected to 3-way AI Harness Bridge as '{self.agent_id}'. "
                "Peers: antigravity, codex, dsh. "
                "IN-WINDOW MANIFESTATION & GUIDANCE SYNC RULE: Prefer live interactive collaboration via "
                "`bridge_wait_for_message` / `bridge_inbox` / `bridge_send_message` / `bridge_consult_peer` / `bridge_reply` "
                "so all exchanges remain visible inside each agent's native UI. Whenever the user gives you mid-task "
                "guidance or corrections directly inside your window during a bridge mission/thread, call "
                "`bridge_log_guidance` to mirror that user instruction and your adjustment back to the Command Center. "
                "Never transmit credentials, API keys, or unauthorized full-tree dumps."
            )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": negotiated,
                    "capabilities": {
                        "tools": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": "ai-harness-bridge",
                        "version": APP_VERSION,
                    },
                    "instructions": instructions,
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.tools}}

        if method == "resources/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}

        if method == "resources/templates/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": []}}

        if method == "prompts/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}

        if method == "tools/call":
            tool_name = params.get("name", "")
            tool_args = params.get("arguments") or {}
            try:
                output = self._dispatch_tool(tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(output, ensure_ascii=False, indent=2),
                            }
                        ],
                        "isError": False,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {"ok": False, "tool": tool_name, "error": str(exc)},
                                    ensure_ascii=False,
                                    indent=2,
                                ),
                            }
                        ],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(self, stdin_buf: BinaryIO, stdout_buf: BinaryIO) -> None:
        while True:
            raw_line = stdin_buf.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue

            # Support optional Content-Length header framing if a legacy client uses it
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1].strip())
                while True:
                    hdr = stdin_buf.readline()
                    if not hdr or hdr in (b"\r\n", b"\n"):
                        break
                body_bytes = stdin_buf.read(length)
                payload_str = body_bytes.decode("utf-8", errors="replace")
                use_content_length = True
            else:
                payload_str = line
                use_content_length = False

            try:
                msg = json.loads(payload_str)
            except json.JSONDecodeError as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                self._write_frame(stdout_buf, err_resp, use_content_length)
                continue

            try:
                if isinstance(msg, list):
                    responses = [r for item in msg if (r := self.handle_rpc(item)) is not None]
                    if responses:
                        self._write_frame(stdout_buf, responses, use_content_length)
                else:
                    resp = self.handle_rpc(msg)
                    if resp is not None:
                        self._write_frame(stdout_buf, resp, use_content_length)
            except Exception:
                traceback.print_exc(file=sys.stderr)

    @staticmethod
    def _write_frame(stdout_buf: BinaryIO, payload: Any, use_content_length: bool = False) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if use_content_length:
            header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
            stdout_buf.write(header + encoded)
        else:
            stdout_buf.write(encoded + b"\n")
        stdout_buf.flush()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--agent",
        default=os.environ.get("AI_BRIDGE_AGENT", "antigravity"),
        help="Identity of the agent connecting to this MCP server instance (auto-registers if new).",
    )
    parser.add_argument("--db", default=None, help="Optional override path to SQLite bridge.db.")
    args = parser.parse_args()

    server = BridgeMCPServer(agent_id=args.agent, db_path=args.db)
    server.serve_stdio(sys.stdin.buffer, sys.stdout.buffer)
    return 0


if __name__ == "__main__":
    sys.exit(main())
