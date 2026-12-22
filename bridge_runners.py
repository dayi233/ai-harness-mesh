"""Bounded headless delegation runners for Codex CLI and DeepSeek Harness (DSH).

Extends Reconstruction-Workflow-Kit-2.0.0's `delegate_dsh.py` to:
1. Bidirectional multi-turn sessions (`codex exec` / `codex exec resume` & `dsh headless` / `--session-id`).
2. Strict sandbox & compliance enforcement (`read-only` by default; `danger-full-access` hard-blocked).
3. Hop-depth propagation (`AI_BRIDGE_HOP_DEPTH`) so sub-delegations cannot loop infinitely.
4. Auditable SHA-256 receipts (`prepared` -> `running` -> `draft` / `failed` / `no_response`).
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from bridge_bus import BridgeBus, check_compliance_and_secrets, compute_fingerprint
from bridge_config import get_config, resolve_safe_workspace_dir
from mesh_workspace import validate_write_paths

ALLOWED_PERMISSION_MODES = ("read-only", "workspace-write")


def _build_delegation_prompt(
    *,
    sender: str,
    target_harness: str,
    thread_id: str,
    request_id: str,
    question: str,
    evidence: List[Dict[str, Any]],
    allowed_read_paths: List[str],
    allowed_write_paths: List[str],
    permission_mode: str,
    output_contract: str,
    is_resume: bool,
) -> str:
    envelope = {
        "bridge_protocol": "ai-harness-bridge/1.0",
        "request_id": request_id,
        "thread_id": thread_id,
        "from_harness": sender,
        "to_harness": target_harness,
        "session_continuity": "resumed_turn" if is_resume else "initial_turn",
        "permission_mode": permission_mode,
        "question": question,
        "evidence": evidence,
        "allowed_read_paths": allowed_read_paths,
        "allowed_write_paths": allowed_write_paths if permission_mode == "workspace-write" else [],
        "output_contract": output_contract,
    }
    header = (
        f"[Cross-Harness Collaboration Request from '{sender}' -> '{target_harness}' | thread={thread_id}]\n"
        "Rules:\n"
        "1. Respect permission boundaries strictly. Do NOT modify files unless `permission_mode` is "
        "`workspace-write` AND the target path is inside `allowed_write_paths`.\n"
        "2. Distinguish verified observations (with file/line citations), hypotheses/inferences, and unknowns.\n"
        "3. Never expose credentials, API keys, or session tokens.\n"
        "4. You may also inspect thread history or post structured intermediate notes via `harness_bridge` MCP tools if needed, "
        "and return your clear final synthesis in your response.\n\n"
        "Structured Request JSON:\n"
    )
    return header + json.dumps(envelope, ensure_ascii=False, indent=2) + "\n"


def _parse_dsh_json_stream(raw_stdout: str) -> Tuple[Optional[str], str, Optional[str]]:
    """Extract (session_id, final_text, error_message) from DSH `headless --json` NDJSON."""
    session_id: Optional[str] = None
    final_text_parts: List[str] = []
    terminal_text: Optional[str] = None
    error_msg: Optional[str] = None

    for line in raw_stdout.splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            evt = json.loads(line)
        except json.JSONDecodeError:
            continue
        etype = evt.get("type")
        if etype == "session" and isinstance(evt.get("sessionId"), str):
            session_id = evt["sessionId"]
        elif etype == "text" and isinstance(evt.get("text"), str):
            final_text_parts.append(evt["text"])
        elif etype == "final":
            if isinstance(evt.get("sessionId"), str):
                session_id = evt["sessionId"]
            if isinstance(evt.get("text"), str):
                terminal_text = evt["text"]
            reason = evt.get("reason")
            if isinstance(reason, dict) and reason.get("kind") == "error":
                err_obj = reason.get("error") or {}
                error_msg = f"{err_obj.get('code', 'ERROR')}: {err_obj.get('message', '')}"
        elif etype == "error" and isinstance(evt.get("message"), str):
            error_msg = evt["message"]

    answer = terminal_text if terminal_text is not None else "\n".join(final_text_parts).strip()
    return session_id, answer, error_msg


def _parse_codex_json_stream(raw_stdout: str, last_msg_file: Path) -> Tuple[Optional[str], str, Optional[str]]:
    """Extract (session_id, final_text, error_message) from `codex exec --json -o <file>`."""
    session_id: Optional[str] = None
    agent_messages: List[str] = []
    error_msg: Optional[str] = None

    for line in raw_stdout.splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            evt = json.loads(line)
        except json.JSONDecodeError:
            continue
        etype = evt.get("type", "")
        for key in ("thread_id", "session_id", "conversation_id"):
            if isinstance(evt.get(key), str) and evt[key]:
                session_id = evt[key]
        item = evt.get("item")
        if isinstance(item, dict):
            if item.get("type") in ("agent_message", "message") and isinstance(item.get("text"), str):
                agent_messages.append(item["text"])
        if etype in ("error", "turn.failed"):
            err = evt.get("error") or evt.get("message")
            error_msg = json.dumps(err, ensure_ascii=False) if isinstance(err, dict) else str(err)

    if last_msg_file.is_file():
        file_text = last_msg_file.read_text(encoding="utf-8", errors="replace").strip()
        if file_text:
            return session_id, file_text, error_msg

    return session_id, "\n".join(agent_messages).strip(), error_msg


def delegate_headless_task(
    bus: BridgeBus,
    *,
    sender: str,
    target_harness: str,
    question: str,
    authorization_source: str,
    evidence: Optional[List[Dict[str, Any]]] = None,
    thread_id: Optional[str] = None,
    thread_title: Optional[str] = None,
    peer_session_id: Optional[str] = None,
    resume_session: bool = True,
    workdir: Optional[str] = None,
    permission_mode: str = "read-only",
    allowed_read_paths: Optional[List[str]] = None,
    allowed_write_paths: Optional[List[str]] = None,
    output_contract: str = "observations, cited evidence, inferences/hypotheses, unknowns, and recommended next check",
    execute: bool = True,
    timeout_sec: Optional[int] = None,
    dsh_patch_file: Optional[str] = None,
    codex_model: Optional[str] = None,
    mesh_images: Optional[List[str]] = None,
    allow_duplicate: bool = False,
) -> Dict[str, Any]:
    """Prepare or execute a bounded headless turn against `codex` or `dsh`, recording thread messages & receipts."""
    cfg = get_config()
    sender = sender.lower().strip()
    target_harness = target_harness.lower().strip()

    if target_harness not in ("codex", "dsh"):
        raise ValueError(
            f"Direct headless CLI delegation supports 'codex' or 'dsh' (got '{target_harness}'). "
            "To reach a live 'antigravity' session, use `bridge_send_message` or `bridge_consult_peer`."
        )
    if sender == target_harness:
        raise ValueError(f"Agent '{sender}' cannot delegate a headless task to itself.")
    if permission_mode not in ALLOWED_PERMISSION_MODES:
        raise ValueError(
            f"Disallowed permission_mode '{permission_mode}'. Only {ALLOWED_PERMISSION_MODES} are permitted "
            "(danger-full-access / sandbox bypass are blocked by bridge policy)."
        )
    if permission_mode == "workspace-write" and not allowed_write_paths:
        raise ValueError("permission_mode='workspace-write' requires explicit non-empty allowed_write_paths.")
    if not question or not question.strip():
        raise ValueError("question is required.")
    if not authorization_source or not authorization_source.strip():
        raise ValueError("authorization_source is required.")

    evidence_list = evidence or []
    read_paths = allowed_read_paths or []
    write_paths = allowed_write_paths or []

    check_compliance_and_secrets(
        payload_text=question,
        evidence=evidence_list,
        allowed_read_paths=read_paths,
        allowed_write_paths=write_paths,
    )

    current_hop = int(os.environ.get("AI_BRIDGE_HOP_DEPTH", "0"))
    max_hops = int(cfg["max_hops"])
    if current_hop >= max_hops:
        raise ValueError(
            f"Anti-loop hop limit reached (AI_BRIDGE_HOP_DEPTH={current_hop} >= max_hops={max_hops}). "
            "Return current findings to the coordinator/user instead of chaining deeper delegations."
        )

    thread = bus.ensure_thread(
        thread_id=thread_id,
        title=thread_title or question.strip().splitlines()[0][:80],
        created_by=sender,
        authorization_source=authorization_source,
        production_writer=sender,
    )
    tid = thread["thread_id"]

    # ---- Mission charter enforcement (user-approved team formation) ----
    charter_role: Optional[Dict[str, Any]] = None
    mission = bus.get_mission_by_thread(tid)
    mounts = mission["brief"].get("mounts") if mission else None
    if mission and mission.get("status") == "executing" and mission.get("charter"):
        charter = mission["charter"]
        lead = charter.get("lead")
        members = {m["agent"]: m for m in charter.get("members", [])}
        if sender not in (lead, "user"):
            raise ValueError(
                f"Charter violation: only the user-designated lead '{lead}' may dispatch work in mission "
                f"{mission['mission_id']} (sender was '{sender}')."
            )
        if target_harness not in members:
            raise ValueError(
                f"Charter violation: '{target_harness}' is not a member of mission {mission['mission_id']}. "
                f"Members: {sorted(members)}."
            )
        charter_role = members[target_harness]
        if permission_mode == "workspace-write" and charter.get("isolation_mode") == "git_worktree":
            raise ValueError("隔离写入须由操作者从代码变更审阅页派发，不可直接写入主目录")
        if mounts and permission_mode == "workspace-write":
            write_paths = validate_write_paths(
                mounts, write_paths, grants=charter_role.get("allowed_write_paths") or []
            )
        granted = [str(Path(p).resolve()).lower() for p in charter_role.get("allowed_write_paths", [])]
        if permission_mode == "workspace-write":
            if not granted:
                raise ValueError(
                    f"Charter violation: user granted '{target_harness}' no write paths; use permission_mode='read-only'."
                )
            for wp in write_paths:
                rp = str(Path(wp).resolve()).lower()
                if not any(rp == g or rp.startswith(g.rstrip("\\/") + os.sep) for g in granted):
                    raise ValueError(
                        f"Charter violation: write path '{wp}' is outside what the user granted to "
                        f"'{target_harness}': {charter_role.get('allowed_write_paths')}."
                    )
    if execute and permission_mode == "workspace-write" and not charter_role:
        raise ValueError("自动写入需要用户批准的任务章程")

    # Resolve session continuity and stable working directory (critical for DSH --session-id cwd invariant!)
    stored_session = bus.get_peer_session(tid, target_harness) if resume_session else None
    effective_session_id = peer_session_id or (stored_session["native_session_id"] if stored_session else None)

    default_ws = Path(cfg["state_dir"]) / "workspaces" / tid
    default_ws = resolve_safe_workspace_dir("shared", tid)
    if target_harness == "dsh" and not workdir:
        default_ws = resolve_safe_workspace_dir("deepseek-harness-default-workspace")
    elif target_harness == "codex" and not workdir:
        from codex_appserver_bridge import default_codex_desktop_workdir
        default_ws = default_codex_desktop_workdir(tid, thread["title"])
    if stored_session and stored_session.get("workdir") and effective_session_id:
        effective_workdir = Path(stored_session["workdir"]).resolve()
    elif workdir:
        effective_workdir = Path(workdir).resolve()
    else:
        effective_workdir = default_ws.resolve()
    if execute and permission_mode == "workspace-write":
        roots = [Path(item).resolve() for item in write_paths]
        if any(not root.is_dir() for root in roots) or not any(effective_workdir.is_relative_to(root) for root in roots):
            raise ValueError("工作目录必须在获准写入的现有目录内，文件级授权不能自动扩大")
    if execute:
        try:
            effective_workdir.mkdir(parents=True, exist_ok=True)
        except OSError:
            if mounts and permission_mode == "workspace-write":
                raise ValueError("挂载任务的写入工作目录已不可用") from None
            effective_workdir = resolve_safe_workspace_dir("shared", tid)

    fingerprint = compute_fingerprint(
        sender=sender,
        recipient=target_harness,
        subject=f"delegate:{target_harness}:{permission_mode}",
        body=question,
        evidence=evidence_list,
        thread_id=tid,
        in_reply_to=effective_session_id,
    )

    receipts_root = Path(cfg["receipts_dir"]) / tid
    receipts_root.mkdir(parents=True, exist_ok=True)
    request_id = f"req_{uuid.uuid4().hex[:12]}"
    marker_path = receipts_root / f"receipt-{fingerprint[:16]}.json"
    if marker_path.exists() and not allow_duplicate:
        raise ValueError(
            f"Identical request fingerprint ({fingerprint[:16]}) already prepared/dispatched in thread {tid}: "
            f"{marker_path}. Inspect receipt before retrying or set allow_duplicate=True."
        )

    prompt = _build_delegation_prompt(
        sender=sender,
        target_harness=target_harness,
        thread_id=tid,
        request_id=request_id,
        question=question,
        evidence=evidence_list,
        allowed_read_paths=read_paths,
        allowed_write_paths=write_paths,
        permission_mode=permission_mode,
        output_contract=output_contract,
        is_resume=bool(effective_session_id),
    )

    prompt_file = receipts_root / f"input-{request_id}.txt"
    stdout_file = receipts_root / f"output-{request_id}.jsonl"
    stderr_file = receipts_root / f"diagnostic-{request_id}.log"
    last_msg_file = receipts_root / f"last-message-{request_id}.txt"
    prompt_file.write_text(prompt, encoding="utf-8")

    # Record outgoing request message on the unified bus
    req_msg = bus.send_message(
        sender=sender,
        recipient=target_harness,
        kind="task_request",
        subject=f"[Headless Delegation -> {target_harness}] {question.strip().splitlines()[0][:60]}",
        body=question,
        thread_id=tid,
        evidence=evidence_list,
        allowed_read_paths=read_paths,
        allowed_write_paths=write_paths,
        authorization_source=authorization_source,
        hop_depth=current_hop,
        allow_duplicate=allow_duplicate,
    )

    started = time.time()
    receipt: Dict[str, Any] = {
        "request_id": request_id,
        "thread_id": tid,
        "message_id": req_msg["message_id"],
        "reply_message_id": None,
        "sender": sender,
        "target_harness": target_harness,
        "native_session_id": effective_session_id,
        "workdir": str(effective_workdir),
        "permission_mode": permission_mode,
        "authorization_source": authorization_source,
        "input_fingerprint": fingerprint,
        "hop_depth": current_hop + 1,
        "status": "prepared",
        "production_owner_review": "pending",
        "safe_to_auto_retry": False,
        "input_file": str(prompt_file),
        "output_file": None,
        "diagnostic_file": None,
        "output_sha256": None,
        "exit_code": None,
        "elapsed_seconds": 0.0,
        "created_at": started,
    }
    marker_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    bus.save_delegation_receipt(receipt)

    if not execute:
        return receipt

    # Build command for target harness
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["AI_BRIDGE_HOP_DEPTH"] = str(current_hop + 1)
    env["AI_BRIDGE_THREAD_ID"] = tid
    env["AI_BRIDGE_DB"] = str(bus.db_path)

    if target_harness == "dsh":
        node_exe = cfg.get("node_exe")
        dsh_entry = cfg.get("dsh_entry")
        if not node_exe or not Path(node_exe).is_file():
            raise RuntimeError("Cannot find Node.js executable for DSH; check `setup_bridge.py doctor`.")
        if not dsh_entry or not Path(dsh_entry).is_file():
            raise RuntimeError("Cannot find DSH `bin.js` entry; check `setup_bridge.py doctor`.")
        env["DSH_HOME"] = cfg["dsh_home"]
        env["PATH"] = str(Path(node_exe).parent) + os.pathsep + env.get("PATH", "")

        cmd: List[str] = [node_exe, dsh_entry, "--profile", "headless"]
        headless_patch = Path(cfg["dsh_home"]) / "profiles" / "headless" / "cordis.patch.yml"
        headless_patch_text = headless_patch.read_text(encoding="utf-8", errors="replace") if headless_patch.is_file() else ""

        # Only attach MCP overlay if headless profile does not already mount mcp-harness-bridge
        if dsh_patch_file:
            cmd.extend(["--patch", str(Path(dsh_patch_file))])
        elif "mcp-harness-bridge" not in headless_patch_text:
            overlay = Path(cfg["state_dir"]) / "dsh-bridge.cordis.yml"
            if overlay.is_file():
                cmd.extend(["--patch", str(overlay)])

        # If headless profile defines a custom provider in cordis.patch.yml without an explicit
        # `agent-default-model` entry and `DEEPSEEK_API_KEY` is unset, align default model automatically.
        if (
            "providers:" in headless_patch_text
            and "id: agent-default-model" not in headless_patch_text
            and not os.environ.get("DEEPSEEK_API_KEY")
        ):
            import re as _re

            prov_match = _re.search(r"providers:\s*\r?\n\s+([A-Za-z0-9_-]+):", headless_patch_text)
            mod_match = _re.search(r"models:\s*\r?\n\s+-\s*id:\s*(\S+)", headless_patch_text)
            dsh_provider = cfg.get("dsh_provider") or (prov_match.group(1) if prov_match else "")
            dsh_model = cfg.get("dsh_model") or (mod_match.group(1) if mod_match else "")
            if dsh_provider and dsh_model:
                model_overlay = Path(cfg["state_dir"]) / "dsh-headless-model.cordis.yml"
                model_overlay.write_text(
                    json.dumps(
                        [{"id": "agent-default-model", "config": {"provider": dsh_provider, "model": dsh_model}}],
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                cmd.extend(["--patch", str(model_overlay)])

        cmd.extend(["--permission-mode", permission_mode, "--approval-policy", "never", "--json"])
        if effective_session_id:
            cmd.extend(["--session-id", effective_session_id])
        if permission_mode == "workspace-write":
            for wp in write_paths:
                wp_resolved = Path(wp).resolve()
                if not wp_resolved.is_dir():
                    raise ValueError("DSH 此运行方式只支持已存在的授权目录，不能扩大文件级授权")
                target_dir = wp_resolved
                cmd.extend(["--add-dir", str(target_dir)])
        cmd.append("-")
    else:
        codex_exe = cfg.get("codex_exe")
        if not codex_exe or not Path(codex_exe).is_file():
            raise RuntimeError("Cannot find Codex CLI `codex.exe`; check `setup_bridge.py doctor`.")
        codex_mcp_overrides = [
            "-c",
            'mcp_servers.harness_bridge.default_tools_approval_mode="approve"',
            "-c",
            "mcp_servers.harness_bridge.tool_timeout_sec=600",
        ]
        if effective_session_id:
            cmd = [
                codex_exe,
                "exec",
                *codex_mcp_overrides,
                "resume",
                effective_session_id,
                "--skip-git-repo-check",
                "--json",
                "-o",
                str(last_msg_file),
                "-",
            ]
            if codex_model:
                cmd[2:2] = ["-m", codex_model]
        else:
            cmd = [
                codex_exe,
                "exec",
                *codex_mcp_overrides,
                "-s",
                permission_mode,
                "--skip-git-repo-check",
                "-C",
                str(effective_workdir),
                "--json",
                "-o",
                str(last_msg_file),
            ]
            if codex_model:
                cmd.extend(["-m", codex_model])
            if permission_mode == "workspace-write":
                for wp in write_paths:
                    wp_resolved = Path(wp).resolve()
                    if not wp_resolved.is_dir():
                        raise ValueError("Codex CLI 此运行方式只支持已存在的授权目录，不能扩大文件级授权")
                    target_dir = wp_resolved
                    cmd.extend(["--add-dir", str(target_dir)])
            cmd.append("-")

    receipt["status"] = "running"
    marker_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    bus.save_delegation_receipt(receipt)

    effective_timeout = timeout_sec or int(cfg["default_timeout_sec"])
    answer_text = ""
    error_detail: Optional[str] = None
    discovered_session_id = effective_session_id
    desktop_thread_id = None

    try:
        if target_harness == "codex":
            # Use official `codex app-server` so threads materialize visibly in Codex Desktop's "最近" sidebar
            from codex_appserver_bridge import get_shared_codex_runtime

            client, turn_store = get_shared_codex_runtime()
            client._db_path = str(bus.db_path)
            raw_title = thread.get("title") or "协同委托"
            display_title = raw_title if raw_title.startswith("[") else f"[总控制台] {raw_title}"

            def _on_codex_ready(c_tid: str, seeded_turns: Optional[List[str]] = None) -> None:
                turn_store.ensure_thread_entry(c_tid, initialized=True)
                if seeded_turns:
                    turn_store.seed_historical_turns(c_tid, seeded_turns, 0)
                bus.set_peer_session(tid, "codex", c_tid, str(effective_workdir))

            def _on_codex_turn(c_tid: str, t_id: str) -> None:
                turn_store.register_bridge_turn(c_tid, t_id)

            res = client.execute_turn(
                images=mesh_images,
                prompt_text=prompt,
                title=display_title,
                cwd=effective_workdir,
                existing_codex_thread_id=effective_session_id,
                permission_mode=permission_mode,
                writable_roots=write_paths if permission_mode == "workspace-write" else None,
                restrict_to_mounts=bool(mounts),
                model=codex_model,
                timeout_sec=effective_timeout,
                release_for_desktop=cfg["codex_open_completed"],
                on_thread_ready=_on_codex_ready,
                on_turn_started=_on_codex_turn,
            )
            stdout_file.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
            stderr_file.write_text("", encoding="utf-8")
            discovered_session_id = res.get("codex_thread_id") or effective_session_id
            answer_text = (res.get("answer_text") or "").strip()
            error_detail = res.get("error")
            returncode = 0 if res.get("status") == "completed" else 1
            if res.get("desktop_ready"):
                desktop_thread_id = discovered_session_id
            out_hash = hashlib.sha256(stdout_file.read_bytes()).hexdigest()
        else:
            with stdout_file.open("wb") as so, stderr_file.open("wb") as se:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=so,
                    stderr=se,
                    cwd=str(effective_workdir),
                    env=env,
                )
                try:
                    proc.communicate(prompt.encode("utf-8"), timeout=effective_timeout)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.communicate(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    raise

            raw_out = stdout_file.read_text(encoding="utf-8", errors="replace")
            out_hash = hashlib.sha256(stdout_file.read_bytes()).hexdigest()
            parsed_sid, answer_text, error_detail = _parse_dsh_json_stream(raw_out)
            if parsed_sid:
                discovered_session_id = parsed_sid
                bus.set_peer_session(tid, target_harness, discovered_session_id, str(effective_workdir))
            returncode = proc.returncode

        receipt.update(
            status="draft" if returncode == 0 else "failed",
            exit_code=returncode,
            native_session_id=discovered_session_id,
            output_file=str(stdout_file),
            diagnostic_file=str(stderr_file),
            output_sha256=out_hash,
        )
        if error_detail:
            receipt["error_detail"] = error_detail

        if answer_text or returncode == 0:
            reply_msg = bus.send_message(
                sender=target_harness,
                recipient=sender,
                kind="reply",
                in_reply_to=req_msg["message_id"],
                thread_id=tid,
                subject=f"[Reply from {target_harness}] {request_id}",
                body=answer_text or "(Completed with empty text output; inspect output_file.)",
                authorization_source=authorization_source,
                hop_depth=current_hop + 1,
                allow_duplicate=True,
            )
            # Mark req_msg as read/replied and also mark reply read for immediate caller consumption
            bus.ack_messages(target_harness, [req_msg["message_id"]])
            receipt["reply_message_id"] = reply_msg["message_id"]
            receipt["response_text"] = answer_text
        else:
            diag_tail = stderr_file.read_text(encoding="utf-8", errors="replace")[-2000:]
            receipt["diagnostic_excerpt"] = diag_tail

    except (subprocess.TimeoutExpired, TimeoutError):
        receipt.update(
            status="no_response",
            output_file=str(stdout_file) if stdout_file.exists() else None,
            diagnostic_file=str(stderr_file) if stderr_file.exists() else None,
            outcome="Timed out; inspect receipt and target session before retrying.",
        )

    receipt["elapsed_seconds"] = round(time.time() - started, 3)
    marker_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    bus.save_delegation_receipt(receipt)
    if desktop_thread_id and receipt.get("reply_message_id") and get_config()["codex_open_completed"]:
        from codex_appserver_bridge import open_thread_in_codex_desktop

        open_thread_in_codex_desktop(desktop_thread_id)
    return receipt
