"""Zero-dependency MCP (Model Context Protocol) Stdio Server for the 3-way AI Harness Bridge.

Compatible with Antigravity (`mcp_config.json`), OpenAI Codex (`codex mcp`), and
DeepSeek Harness (`@deepseek-ai/dsh-mcp-client`). Uses pure UTF-8 newline-delimited
JSON-RPC 2.0 over binary stdio to avoid Windows CRLF translation issues.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import sys
import threading
import time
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
from mesh_workflows_v2 import build_dispatch_packet, resolve_preset_policy, structured_error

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
                        "enum": ["single", "quick_review", "full_team", "pipeline", "master_slave", "dispute_arbitration"],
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
        {
            "name": "bridge_manage_subtasks",
            "description": (
                "Manage mission-scoped read-only master-slave subtasks (`list`, `create`, `update`) "
                "and ordered pipeline stages (`list_stages`, `create_stages`, `advance_stage`)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mission_id": {"type": "string"},
                    "action": {
                        "type": "string",
                        "enum": ["list", "create", "update", "list_stages", "create_stages", "advance_stage", "advance_master_slave"],
                    },
                    "subtask_id": {"type": "string"},
                    "parent_subtask_id": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "assignee": {"type": "string"},
                    "dispatch": {"type": "boolean", "default": False},
                    "status": {"type": "string", "enum": ["pending", "dispatched", "completed", "failed", "cancelled"]},
                    "result_summary": {"type": "string"},
                    "stages": {"type": "array", "items": {"type": "object"}},
                    "queue_if_sync_only": {"type": "boolean", "default": False},
                },
                "required": ["mission_id", "action"],
                "additionalProperties": False,
            },
        },
        {
            "name": "bridge_arbitrate_dispute",
            "description": (
                "Dispatch an independent read-only arbitrator to evaluate a linked `mission_disputes` claim pair "
                "with its minimal verification method. Final adoption remains strictly human-confirmed."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mission_id": {"type": "string"},
                    "entry_id": {"type": "string", "description": "Ledger entry_id of the linked disagreement."},
                    "arbitrator": {"type": "string", "description": "Independent participant agent_id."},
                    "queue_if_sync_only": {"type": "boolean", "default": False},
                },
                "required": ["mission_id", "entry_id", "arbitrator"],
                "additionalProperties": False,
            },
        },
    ])


class BridgeMCPServer:
    def __init__(self, agent_id: str, db_path: Optional[str] = None) -> None:
        self.agent_id = agent_id.lower().strip()
        self.bus = BridgeBus(db_path=db_path)
        self._write_lock = threading.Lock()
        self._cancel_lock = threading.Lock()
        self._cancelled_ids: set = set()
        self._active_events: Dict[Any, threading.Event] = {}
        self._shutdown_event = threading.Event()
        existing = self.bus.get_agent(self.agent_id) if self.agent_id != "user" else {"agent_id": "user", "enabled": 1}
        if existing is None:
            # Auto-register only genuinely new MCP agents; never re-enable disabled/revoked agents (B3).
            self.bus.register_agent(agent_id=self.agent_id, display_name=self.agent_id, transport="mcp_stdio")
        self.tools = build_tools_schema(self.agent_id, self.bus.registered_agent_ids())

    def _dispatch_tool(self, name: str, args: Dict[str, Any], *, cancel_event: Optional[threading.Event] = None) -> Dict[str, Any]:
        if self.agent_id != "user" and not self.bus.is_agent_enabled(self.agent_id):
            raise ValueError(f"成员 '{self.agent_id}' 已被禁用或解除接入，无法调用协作工具")
        # A mission and its thread have the same audience; standalone private threads also require participation.
        thread_id = args.get("thread_id")
        ref_msg_id = args.get("in_reply_to") or (args.get("message_id") if name == "bridge_mark_review" else None)
        if ref_msg_id:
            parent = self.bus.get_message(ref_msg_id)
            if parent:
                if thread_id and thread_id != parent["thread_id"]:
                    raise ValueError("Message thread_id mismatch with referenced message.")
                thread_id = parent["thread_id"]
        if thread_id:
            mission = self.bus.get_mission_by_thread(thread_id)
            if mission:
                require_mission_actor(mission, self.agent_id, "read_mission")
            elif name in ("bridge_get_thread", "bridge_mark_review", "bridge_log_guidance", "bridge_stream_progress"):
                if not self.bus.can_actor_access_thread(thread_id, self.agent_id):
                    raise ValueError(f"无权访问非参与线程 '{thread_id}'")
            elif name in ("bridge_send_message", "bridge_consult_peer", "bridge_delegate_headless"):
                if self.bus.is_bot_chat(thread_id):
                    raise ValueError("DS Bot 专用对话不可转投其他成员")
                with self.bus._connect() as conn:
                    exists = conn.execute("SELECT 1 FROM threads WHERE thread_id = ?", (thread_id,)).fetchone()
                if exists and not self.bus.can_actor_access_thread(thread_id, self.agent_id):
                    raise ValueError(f"无权向非参与线程 '{thread_id}' 发送消息")
        if name in ("bridge_mission_progress", "bridge_manage_claims", "bridge_log_guidance",
                    "bridge_manage_subtasks", "bridge_arbitrate_dispute") and args.get("mission_id"):
            mission = self.bus.get_mission(str(args["mission_id"]).strip())
            if not mission:
                raise ValueError("Mission not found.")
            require_mission_actor(mission, self.agent_id, "read_mission")
        result = self._run_tool(name, args, cancel_event=cancel_event)
        # Verification snapshots contain local filenames and digests. Only the
        # console needs them, including when a tool returns an updated mission.
        if isinstance(result, dict):
            items = result.get("missions", []) if name == "bridge_get_mission" else []
            for item in [result.get("mission"), *items]:
                if isinstance(item, dict) and isinstance(item.get("charter"), dict):
                    item["charter"].pop("ro_baseline", None)
        return result

    def _run_tool(self, name: str, args: Dict[str, Any], *, cancel_event: Optional[threading.Event] = None) -> Dict[str, Any]:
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
            req_writes = [p for p in (args.get("allowed_write_paths") or []) if p]
            if req_writes:
                eff_tid = args.get("thread_id")
                if not eff_tid and args.get("in_reply_to"):
                    pmsg = self.bus.get_message(args["in_reply_to"])
                    eff_tid = pmsg["thread_id"] if pmsg else None
                m_for_w = self.bus.get_mission_by_thread(eff_tid) if eff_tid else None
                charter_w = (m_for_w or {}).get("charter") or {}
                if (
                    not m_for_w
                    or m_for_w.get("status") != "executing"
                    or charter_w.get("lead") != self.agent_id
                    or args.get("kind", "question") not in ("handoff", "task_request")
                ):
                    raise ValueError("非任务主责或非执行阶段不可通过 MCP 附加 allowed_write_paths")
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
            if recipient not in ("user", "broadcast"):
                ps = self.bus.get_peer_session(msg["thread_id"], recipient)
                m_ref = self.bus.get_mission_by_thread(msg["thread_id"])
                out["dispatch_packet"] = build_dispatch_packet(
                    mission_id=m_ref["mission_id"] if m_ref else "",
                    thread_id=msg["thread_id"],
                    stage=f"mcp:{args.get('kind', 'question')}",
                    attempt_id=msg["message_id"],
                    agent_id=recipient,
                    session_id=(ps or {}).get("native_session_id", ""),
                    attachments=args.get("evidence") or [],
                    write_scope=args.get("allowed_write_paths") or [],
                    readiness=rcpt_readiness,
                )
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
                cancel_event=cancel_event,
            )
            return {
                "agent": self.agent_id,
                "status": "cancelled" if (cancel_event is not None and cancel_event.is_set() and not msgs) else ("received" if msgs else "timeout_no_new_messages"),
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
            ps = self.bus.get_peer_session(sent["thread_id"], rcpt) if rcpt not in ("user", "broadcast") else None
            m_ref = self.bus.get_mission_by_thread(sent["thread_id"])
            consult_packet = build_dispatch_packet(
                mission_id=m_ref["mission_id"] if m_ref else "",
                thread_id=sent["thread_id"],
                stage="mcp:consult",
                attempt_id=sent["message_id"],
                agent_id=rcpt,
                session_id=(ps or {}).get("native_session_id", ""),
                attachments=args.get("evidence") or [],
                readiness=rcpt_readiness,
            )
            wait_sec = float(args.get("wait_seconds", 90))
            reply = self.bus.wait_for_reply(sent["message_id"], timeout_sec=wait_sec, cancel_event=cancel_event)
            if reply:
                self.bus.ack_messages(self.agent_id, [reply["message_id"]])
                return {
                    "status": "replied",
                    "thread_id": sent["thread_id"],
                    "sent_message_id": sent["message_id"],
                    "reply": reply,
                    "recipient_readiness": rcpt_readiness,
                    "dispatch_packet": consult_packet,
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
                "dispatch_packet": consult_packet,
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
                cancel_event=cancel_event,
            )

        if name == "bridge_mark_review":
            target_msg = self.bus.get_message(args["message_id"])
            if not target_msg:
                raise ValueError(f"Message '{args['message_id']}' not found.")
            if not self.bus.can_actor_access_thread(target_msg["thread_id"], self.agent_id):
                raise ValueError("无权修改非参与线程的消息审核状态")
            new_status = str(args["review_status"]).strip().lower()
            if new_status == "integrated":
                raise ValueError("`integrated` 终态仅允许人类操作者在总控制台标记")
            if new_status == "verified" and target_msg["sender"] == self.agent_id:
                raise ValueError("智能体不可将自己发送的消息标记为 verified（禁止自证核验）")
            updated = self.bus.update_review_status(args["message_id"], new_status)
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

            resolved = resolve_preset_policy(
                preset=str(args.get("preset") or ""),
                workflow_mode=args.get("workflow_mode"),
                include_review=None,
                anonymous_review=args.get("anonymous_review"),
                max_reply_chars=args.get("max_reply_chars"),
            )
            wf = resolved["workflow_mode"]
            include_review = resolved["include_review"]
            anon = resolved["anonymous_review"]
            max_chars = resolved["max_reply_chars"]
            preset = resolved["preset"]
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
                "roles": args.get("roles", {}),
                "stage_advice": args.get("stage_advice", {}),
            }
            if max_chars is not None:
                brief["max_reply_chars"] = max_chars

            with self.bus.transaction():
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
                                       queue_if_sync_only=args.get("queue_if_sync_only") is True, actor=self.agent_id)
            if phase == "review":
                return start_peer_reviews(self.bus, mid, timeout_sec=timeout, dispatch_mode=dmode,
                                       queue_if_sync_only=args.get("queue_if_sync_only") is True, actor=self.agent_id)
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

        if name == "bridge_manage_subtasks":
            from mesh_workflows_v2 import (
                create_pipeline_stages,
                create_subtask,
                list_pipeline_stages,
                list_subtasks,
                reconcile_and_advance_master_slave,
                reconcile_and_advance_pipeline,
                update_subtask,
            )

            mid = str(args.get("mission_id") or "").strip()
            act = str(args.get("action") or "").strip().lower()
            if act == "list":
                return list_subtasks(self.bus, mid)
            if act == "create":
                return create_subtask(
                    self.bus,
                    mid,
                    title=str(args.get("title") or ""),
                    description=str(args.get("description") or ""),
                    assignee=str(args.get("assignee") or ""),
                    parent_subtask_id=args.get("parent_subtask_id"),
                    created_by=self.agent_id,
                    dispatch=bool(args.get("dispatch", False)),
                    queue_if_sync_only=args.get("queue_if_sync_only") is True,
                )
            if act == "update":
                return update_subtask(
                    self.bus,
                    mid,
                    str(args.get("subtask_id") or ""),
                    status=args.get("status"),
                    result_summary=args.get("result_summary"),
                    actor=self.agent_id,
                )
            if act == "list_stages":
                return {"ok": True, "mission_id": mid, "stages": list_pipeline_stages(self.bus, mid)}
            if act == "create_stages":
                stages = create_pipeline_stages(self.bus, mid, args.get("stages") or [], actor=self.agent_id)
                return {"ok": True, "mission_id": mid, "stages": stages}
            if act == "advance_stage":
                return reconcile_and_advance_pipeline(
                    self.bus, mid, actor=self.agent_id, queue_if_sync_only=args.get("queue_if_sync_only") is True
                )
            if act == "advance_master_slave":
                return reconcile_and_advance_master_slave(
                    self.bus, mid, actor=self.agent_id, queue_if_sync_only=args.get("queue_if_sync_only") is True
                )
            raise ValueError(f"Unsupported action: {act}")

        if name == "bridge_arbitrate_dispute":
            from mesh_workflows_v2 import dispatch_dispute_arbitration

            return dispatch_dispute_arbitration(
                self.bus,
                str(args.get("mission_id") or "").strip(),
                str(args.get("entry_id") or "").strip(),
                arbitrator=str(args.get("arbitrator") or "").strip(),
                actor=self.agent_id,
                queue_if_sync_only=args.get("queue_if_sync_only") is True,
            )

        raise ValueError(f"Unknown tool: {name}")

    def handle_rpc(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(msg, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        method = msg.get("method")
        req_id = msg.get("id")
        if req_id is not None and (isinstance(req_id, bool) or not isinstance(req_id, (str, int))):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: id must be string, integer, or null"}}
        raw_params = msg.get("params")
        if raw_params is None:
            params: Dict[str, Any] = {}
        elif isinstance(raw_params, dict):
            params = raw_params
        else:
            if req_id is None:
                return None
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params"}}

        # Notifications have no `id` and expect no response
        if req_id is None:
            if method == "notifications/cancelled":
                cancelled_id = params.get("requestId")
                if isinstance(cancelled_id, (str, int)) and not isinstance(cancelled_id, bool):
                    with self._cancel_lock:
                        ev = self._active_events.get(cancelled_id)
                        if ev is not None:
                            ev.set()
                        else:
                            self._cancelled_ids.add(cancelled_id)
            return None

        if method in ("initialize", "tools/list"):
            if self.agent_id == "user" or self.bus.is_agent_enabled(self.agent_id):
                self.bus.note_mcp_request(self.agent_id, method)

        if method == "initialize":
            requested_ver = str(params.get("protocolVersion", DEFAULT_PROTOCOL_VERSION))
            negotiated = requested_ver if requested_ver in KNOWN_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
            active_peers = [a for a in self.bus.registered_agent_ids() if a != self.agent_id]
            peers_label = ", ".join(active_peers) or "registered mesh peers"
            instructions = (
                f"Connected to AI Harness Mesh v{APP_VERSION} as '{self.agent_id}'. "
                f"Active peers: {peers_label}. "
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
                        "tools": {"listChanged": True},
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
            self.tools = build_tools_schema(self.agent_id, self.bus.registered_agent_ids())
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.tools}}

        if method == "resources/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}

        if method == "resources/templates/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": []}}

        if method == "prompts/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}

        if method == "tools/call":
            tool_name = params.get("name", "")
            tool_args = params.get("arguments")
            if tool_args is None:
                tool_args = {}
            elif not isinstance(tool_args, dict):
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid tool arguments"}}
            ev = threading.Event()
            with self._cancel_lock:
                if req_id in self._cancelled_ids or self._shutdown_event.is_set():
                    self._cancelled_ids.discard(req_id)
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32800, "message": "Request cancelled"},
                    }
                self._active_events[req_id] = ev
            try:
                output = self._dispatch_tool(tool_name, tool_args, cancel_event=ev)
                if ev.is_set():
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32800, "message": "Request cancelled"},
                    }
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
                err_payload = structured_error(exc, tool=tool_name)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(err_payload, ensure_ascii=False, indent=2),
                            }
                        ],
                        "isError": True,
                    },
                }
            finally:
                with self._cancel_lock:
                    self._active_events.pop(req_id, None)
                    self._cancelled_ids.discard(req_id)

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(self, stdin_buf: BinaryIO, stdout_buf: BinaryIO) -> None:
        # Handle blocking wait/consult calls concurrently so `ping` and fast status calls never stall.
        pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="mesh-mcp")
        pending_futures: list = []
        max_pending_blocking = 24
        max_batch_items = 50
        max_header_lines = 32
        max_header_bytes = 8192
        max_message_bytes = 4 * 1024 * 1024

        def _dispatch_message(payload_obj: Any, use_cl: bool) -> None:
            try:
                if isinstance(payload_obj, list):
                    if len(payload_obj) > max_batch_items:
                        with self._write_lock:
                            self._write_frame(
                                stdout_buf,
                                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Batch limit exceeded"}},
                                use_cl,
                            )
                        return
                    responses = [r for item in payload_obj if (r := self.handle_rpc(item)) is not None]
                    if responses:
                        with self._write_lock:
                            self._write_frame(stdout_buf, responses, use_cl)
                else:
                    resp = self.handle_rpc(payload_obj)
                    if resp is not None:
                        with self._write_lock:
                            self._write_frame(stdout_buf, resp, use_cl)
            except Exception:
                traceback.print_exc(file=sys.stderr)

        try:
            while True:
                raw_line = stdin_buf.readline(max_message_bytes + 1)
                if not raw_line:
                    break
                if len(raw_line) > max_message_bytes and not raw_line.endswith(b"\n"):
                    err_resp = {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": "Input line exceeds budget"},
                    }
                    with self._write_lock:
                        self._write_frame(stdout_buf, err_resp, False)
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue

                if line.lower().startswith("content-length:"):
                    raw_len = line.split(":", 1)[1].strip()
                    try:
                        length = int(raw_len)
                        if length < 0 or length > max_message_bytes:
                            raise ValueError("out of range")
                    except ValueError:
                        err_resp = {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": -32700, "message": "Invalid Content-Length header"},
                        }
                        with self._write_lock:
                            self._write_frame(stdout_buf, err_resp, True)
                        continue
                    hdr_lines = 0
                    hdr_bytes = len(raw_line)
                    bad_headers = False
                    while True:
                        hdr = stdin_buf.readline(4096)
                        hdr_lines += 1
                        hdr_bytes += len(hdr)
                        if hdr_lines > max_header_lines or hdr_bytes > max_header_bytes:
                            bad_headers = True
                            break
                        if not hdr or hdr in (b"\r\n", b"\n"):
                            break
                    if bad_headers:
                        err_resp = {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": -32700, "message": "Header block exceeds budget"},
                        }
                        with self._write_lock:
                            self._write_frame(stdout_buf, err_resp, True)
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
                    with self._write_lock:
                        self._write_frame(stdout_buf, err_resp, use_content_length)
                    continue

                pending_futures = [f for f in pending_futures if not f.done()]
                raw_p = msg.get("params") if isinstance(msg, dict) else None
                is_blocking_tool = (
                    isinstance(msg, dict)
                    and msg.get("method") == "tools/call"
                    and isinstance(raw_p, dict)
                    and raw_p.get("name") in ("bridge_wait_for_message", "bridge_consult_peer", "bridge_delegate_headless")
                )
                if is_blocking_tool:
                    if len(pending_futures) >= max_pending_blocking:
                        err_resp = {
                            "jsonrpc": "2.0",
                            "id": msg.get("id") if isinstance(msg.get("id"), (str, int)) else None,
                            "error": {"code": -32000, "message": "MCP blocking task queue is full"},
                        }
                        with self._write_lock:
                            self._write_frame(stdout_buf, err_resp, use_content_length)
                        continue
                    pending_futures.append(pool.submit(_dispatch_message, msg, use_content_length))
                else:
                    _dispatch_message(msg, use_content_length)
        finally:
            self._shutdown_event.set()
            with self._cancel_lock:
                for ev in self._active_events.values():
                    ev.set()
            deadline = time.monotonic() + 2.0
            for fut in pending_futures:
                rem = max(0.05, deadline - time.monotonic())
                try:
                    fut.result(timeout=rem)
                except Exception:
                    pass
            pool.shutdown(wait=False, cancel_futures=True)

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
