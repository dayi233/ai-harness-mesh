"""Temporary local workspaces only, no network and no host startup."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bridge_bus import BridgeBus
from bridge_missions import approve_charter, start_proposals, collect_phase_messages, mission_control
from bridge_runners import delegate_headless_task
from codex_appserver_bridge import CodexAppServerBridge, CodexAppServerClient
from mesh_workspace import normalize_mounts, validate_write_paths


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.docs = self.base / "参考 文档"
        self.src = self.base / "project"
        self.inner = self.src / "module"
        self.other = self.base / "different"
        for p in (self.docs, self.src, self.inner, self.other):
            p.mkdir()
        self.mounts = normalize_mounts([{"path": str(self.docs)}, {"path": str(self.src), "mode": "RW"}])
        self.bus = BridgeBus(str(self.base / "test.db"))
        m = self.bus.create_mission(title="Check workspace", participants=["codex"],
                                    brief={"mounts": self.mounts})
        self.mid, self.tid = m["mission_id"], m["thread_id"]

    def approve(self, directory):
        return approve_charter(self.bus, self.mid, lead="codex",
                               members=[{"agent": "codex", "allowed_write_paths": [str(directory)]}])

    def test_context_in_proposal(self):
        result = start_proposals(self.bus, self.mid)
        msg = self.bus.get_message(result["jobs"][0]["request_message_id"])
        self.assertIn("[RO] " + str(self.docs), msg["body"])
        self.assertIn("[RW] " + str(self.src), msg["body"])
        self.assertFalse(msg["allowed_write_paths"])

    def test_existing_missions_unchanged(self):
        self.assertEqual(normalize_mounts(None), [])
        self.assertEqual(validate_write_paths([], ["legacy.py"]), ["legacy.py"])

    def test_normalize(self):
        self.assertEqual(self.mounts[0]["mode"], "RO")
        self.assertEqual(normalize_mounts(self.mounts), self.mounts)
        for item in ({"path": "relative"}, {"path": str(self.base / "missing")},
                     {"path": str(self.src), "mode": "bad"}, self.mounts[0], {"path": str(self.inner)}):
            with self.subTest(item=item), self.assertRaises(ValueError):
                normalize_mounts([*self.mounts, item])

    def test_charter(self):
        for d in (self.docs, self.other, self.base):
            with self.subTest(directory=d), self.assertRaises(ValueError):
                self.approve(d)
        self.assertEqual(self.bus.get_mission(self.mid)["status"], "draft")
        result = self.approve(self.inner)
        self.assertIn("[RO] " + str(self.docs), result["charter_message"]["body"])
        self.assertEqual(result["charter_message"]["allowed_write_paths"], [str(self.inner)])
        self.assertEqual(CodexAppServerBridge._resolve_thread_permissions(
            None, self.bus, self.tid, result["charter_message"]), ("workspace-write", [str(self.inner)], self.inner))
        self.assertEqual(result["mission"]["charter"]["members"][0]["allowed_write_paths"], [str(self.inner)])

    def test_codex_only_writes_after_approval(self):
        def check(directory):
            return CodexAppServerBridge._resolve_thread_permissions(
                None, self.bus, self.tid, {"sender": "user", "allowed_write_paths": [str(directory)]})

        with self.assertRaises(ValueError):
            check(self.inner)
        self.approve(self.inner)
        self.assertEqual(check(self.inner), ("workspace-write", [str(self.inner)], self.inner))
        for p in (self.src, self.docs, self.other):
            with self.assertRaises(ValueError):
                check(p)

    def test_codex_resume_uses_signed_cwd(self):
        client = CodexAppServerClient()
        client._ensure_started = Mock()
        client._rpc_raw = Mock(return_value={})
        client._thread_write_rpc = Mock(side_effect=[{"thread": {"id": "abc"}, "cwd":str(self.inner),
            "runtimeWorkspaceRoots":[str(self.inner)],"sandbox":{"type":"workspaceWrite"}}, {"turn": {"id": "turn"}}])
        client._read_line = Mock(return_value=json.dumps({"method": "turn/completed",
            "params": {"threadId": "abc", "turn": {"id": "turn", "status": "completed"}}}))
        client.execute_turn(prompt_text="test", title="", cwd=self.inner, existing_codex_thread_id="abc",
                            permission_mode="workspace-write", writable_roots=[str(self.inner)], restrict_to_mounts=True)
        _, method, params = client._thread_write_rpc.call_args.args
        self.assertEqual(method, "turn/start")
        self.assertEqual(params["cwd"], str(self.inner))
        self.assertEqual(params["runtimeWorkspaceRoots"], [str(self.inner)])
        self.assertEqual(client._thread_write_rpc.call_args_list[0].args[-1]["runtimeWorkspaceRoots"], [str(self.inner)])
        self.assertEqual(params["sandboxPolicy"]["writableRoots"], [str(self.inner)])
        self.assertTrue(params["sandboxPolicy"]["excludeTmpdirEnvVar"])

    def test_codex_stops_when_host_cannot_confirm(self):
        client = CodexAppServerClient()
        client._ensure_started = Mock()
        client._rpc_raw = Mock(return_value={})
        client._thread_write_rpc = Mock(return_value={"thread":{"id":"abc"},"cwd":str(self.inner),
            "runtimeWorkspaceRoots":[str(self.src)],"sandbox":{"type":"readOnly"}})
        with self.assertRaisesRegex(ValueError, "未确认"):
            client.execute_turn(prompt_text="test", title="", cwd=self.inner, existing_codex_thread_id="abc",
                permission_mode="workspace-write", writable_roots=[str(self.inner)], restrict_to_mounts=True)
        self.assertEqual(client._thread_write_rpc.call_count,1)

    def test_scoped_failure_is_not_an_acceptance_receipt(self):
        self.approve(self.inner)
        client = Mock()
        with patch("codex_appserver_bridge.CodexAppServerBridge._load_enabled_default", return_value=False), \
                patch("codex_appserver_bridge.get_shared_codex_runtime", return_value=(client, Mock())):
            listener = CodexAppServerBridge(str(self.bus.db_path))
            listener._enabled = True
            listener._sync_human_guidance_once = Mock()
            for denied, answer in ((True, "internal tool text"), (False, "[MESH_WRITE_FAILED] details")):
                def execute(**kw):
                    kw["on_turn_started"]("thread", "turn")
                    return dict(status="completed", access_denied=denied, answer_text=answer)
                client.execute_turn.side_effect = execute
                with self.assertLogs("codex_appserver_bridge", level="ERROR"):
                    listener.poll_once(self.bus)
                detail = collect_phase_messages(self.bus, self.bus.get_mission(self.mid))
                self.assertFalse(detail["receipt_id"])
                self.assertTrue(detail["handoff"]["failed"])
                self.assertNotIn(answer, detail["handoff"]["error"])
                self.assertFalse(self.bus.list_live_streams(self.tid))
                mission_control(self.bus, self.mid, "retry-handoff", job_id=detail["handoff"]["message_id"])
            client.execute_turn.side_effect = None
            client.execute_turn.return_value = dict(status="completed", answer_text="Verified")
            listener.poll_once(self.bus)
            detail = collect_phase_messages(self.bus, self.bus.get_mission(self.mid))
            self.assertTrue(detail["receipt_id"])
            self.assertFalse(detail["handoff"]["failed"])

    def test_reject_extra_writable_roots_even_with_expected_cwd(self):
        client = CodexAppServerClient()
        client._ensure_started = Mock()
        client._rpc_raw = Mock(return_value={})
        client._thread_write_rpc = Mock(return_value={"thread":{"id":"abc"}, "cwd":str(self.inner),
            "runtimeWorkspaceRoots":[str(self.inner)],
            "sandbox":{"type":"workspaceWrite", "writableRoots":[str(self.src)]}})
        with self.assertRaisesRegex(ValueError, "未确认"):
            client.execute_turn(prompt_text="test", title="", cwd=self.inner, existing_codex_thread_id="abc",
                permission_mode="workspace-write", writable_roots=[str(self.inner)], restrict_to_mounts=True)
        self.assertEqual(client._thread_write_rpc.call_count, 1)

    def test_mxc_failure_from_turn_summary_never_leaks_tool_output(self):
        client = CodexAppServerClient()
        client._ensure_started = Mock()
        client._rpc_raw = Mock(return_value={})
        client._thread_write_rpc = Mock(side_effect=[{"thread":{"id":"abc"}, "cwd":str(self.inner),
            "runtimeWorkspaceRoots":[str(self.inner)],"sandbox":{"type":"workspaceWrite"}}, {"turn":{"id":"a"}}])
        failed = dict(type="commandExecution", status="failed", exitCode=1,
                      aggregatedOutput="MXC launcher: backend_error: CreateProcessSecurityEnvironment failed "
                                       "(HRESULT = 0x800706D9) private-file")
        client._read_line = Mock(side_effect=[
            json.dumps(dict(method="item/completed",params=dict(threadId="abc",turnId="a",
                       item=dict(type="agentMessage",phase="final_answer",text="done")))),
            json.dumps(dict(method="turn/completed",params=dict(threadId="abc",turn=dict(id="a",items=[failed]))))])
        result = client.execute_turn(prompt_text="test",title="",cwd=self.inner,existing_codex_thread_id="abc",
            permission_mode="workspace-write",writable_roots=[str(self.inner)],restrict_to_mounts=True)
        self.assertEqual(result["sandbox_failure"], "MXC 0x800706D9")
        self.assertNotIn("private-file", str(result))

    def test_denial_detection_is_scoped_to_current_failed_tools(self):
        def event(kind, turn="a", **values):
            return json.dumps({"method":kind, "params":{"threadId":"abc", "turnId":turn, **values}})
        for tool, turn, status, expected in (("commandExecution","a","failed",True),
                                              ("fileChange","a","failed",True),
                                              ("commandExecution","a","completed",False),
                                              ("commandExecution","other","failed",False),
                                              ("agentMessage","a","failed",False)):
            with self.subTest(tool=tool,turn=turn,status=status):
                client = CodexAppServerClient()
                client._ensure_started = Mock()
                client._rpc_raw = Mock(return_value={})
                client._thread_write_rpc = Mock(side_effect=[{"thread": {"id": "abc"}, "cwd":str(self.inner),
                    "runtimeWorkspaceRoots":[str(self.inner)],"sandbox":{"type":"workspaceWrite"}}, {"turn":{"id":"a"}}])
                client._read_line = Mock(side_effect=[
                    event("item/completed", turn, item=dict(type=tool, status=status,
                          aggregatedOutput="Access to the path 'secret-vault-denied-xyz' is denied.")),
                    event("item/completed", item=dict(type="agentMessage", phase="final_answer", text="done")),
                    json.dumps({"method":"turn/completed","params":{"threadId":"abc","turn":{"id":"a"}}})])
                result = client.execute_turn(prompt_text="test",title="",cwd=self.inner,existing_codex_thread_id="abc",
                    permission_mode="workspace-write",writable_roots=[str(self.inner)],restrict_to_mounts=True)
                self.assertEqual(result["access_denied"],expected)
                self.assertNotIn("secret-vault-denied-xyz",str(result))

    def test_native_powershell_denial_is_not_lost_in_a_truncated_message(self):
        from codex_appserver_bridge import _access_denied
        output = "CategoryInfo : PermissionDenied: (...) [Set-Location], Unauthorize\ndAccessException"
        self.assertTrue(_access_denied(dict(type="commandExecution", status="failed", aggregatedOutput=output)))
        self.assertFalse(_access_denied(dict(type="agentMessage", status="completed", text=output)))
        self.assertTrue(_access_denied(dict(type="fileChange", status="declined")))

    def test_delegation(self):
        roles = [{"agent": a, "allowed_write_paths": [str(self.inner)]} for a in ("codex", "dsh")]
        m = self.bus.create_mission(title="Test two runners", participants=["codex", "dsh"],
                                    brief={"mounts": self.mounts})
        cfg = {"state_dir": str(self.base), "max_hops": 4, "receipts_dir": str(self.base / "receipts")}
        with patch("bridge_runners.get_config", return_value=cfg), \
                patch("bridge_runners.resolve_safe_workspace_dir", return_value=self.base):
            for target in ("codex", "dsh"):
                # No Git repository. Rotate the sole signed writer to exercise both transports.
                result = approve_charter(self.bus, m["mission_id"], lead=target, members=roles)
                signed = result["mission"]["charter"]
                self.assertEqual(signed["fallback_writer"], target)
                self.assertEqual([x["agent"] for x in signed["members"] if x["allowed_write_paths"]], [target])
                def prepare(path):
                    return delegate_headless_task(self.bus, sender="user", thread_id=m["thread_id"],
                        target_harness=target, authorization_source="offline", question="check",
                        workdir=str(path), allowed_write_paths=[str(path)], permission_mode="workspace-write",
                        execute=False)
                for p in (self.docs, self.other, self.src):
                    with self.assertRaises(ValueError):
                        prepare(p)
                self.assertEqual(prepare(self.inner)["status"], "prepared")
