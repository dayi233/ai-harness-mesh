"""Costs are explicit host reports, never reconstructed from models, prices or thread totals."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from bridge_bus import BridgeBus
from cli_stream_bridge import StreamAccumulator
from mesh_orchestrator import compute_mission_metrics
from mesh_usage import HostUsage, codex_usage, store_usage


class HostReports(unittest.TestCase):
    def test_cli_turn_and_partial(self):
        acc = StreamAccumulator(agent_id="claude-code")
        for _ in range(2):
            acc.feed_line(json.dumps(dict(type="result", total_cost_usd=0.02,
                usage=dict(input_tokens=5, output_tokens=3, cache_read_input_tokens=2,
                           cache_creation_input_tokens=7), result="example")))
        self.assertEqual(acc.usage.result(), dict(scope="turn", tokens=17, usd="0.02"))
        acc.feed_line(json.dumps(dict(type="result", total_cost_usd=0, usage={"total_tokens":0})))
        self.assertEqual(acc.usage.result(), dict(scope="turn", tokens=0, usd="0"))
        acc.feed_line(json.dumps(dict(type="result", total_cost_usd=-1, usage={"total_tokens":True})))
        self.assertIsNone(acc.usage.result())

    def test_step_idempotency(self):
        u = HostUsage("opencode")
        for i in (1, 1, 2):
            u.feed(dict(type="step_finish", part=dict(id=str(i), tokens=dict(total=2*i), cost=0.1*i)))
        self.assertEqual(u.result(), dict(scope="turn", tokens=6, usd="0.3"))
        u.feed(dict(type="step_finish", part=dict(id="3", cost=0.02)))
        self.assertEqual(u.result(), dict(scope="turn", tokens=None, usd="0.32"))
        u.feed(dict(type="step_finish", part={}))
        self.assertIsNone(u.result())

    def test_last_request_never_cumulative(self):
        p = dict(threadId="t",turnId="n", tokenUsage={"total":{"totalTokens":500}})
        self.assertIsNone(codex_usage(p,"t","n"))
        p["tokenUsage"]["last"] = dict(totalTokens=100)
        self.assertIsNone(codex_usage(p,"t","wrong"))
        self.assertIsNone(codex_usage(p,"wrong","n"))
        self.assertEqual(codex_usage(p,"t","n"), dict(scope="last_request",tokens=100,usd=None))

    def test_report_coverage_and_late_retry(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bus = BridgeBus(str(Path(tmp.name)/"test.db"))
        bus.register_agent(agent_id="claude-code",display_name="Claude Code",transport="cli_stream")
        task = bus.create_mission(title="Count",brief={"goal":"Test"},participants=["codex","claude-code"])
        tid = task["thread_id"]
        def metrics():
            return compute_mission_metrics(bus,task["mission_id"])
        def send(agent, body, thread=tid):
            return bus.send_message(sender="user",recipient=agent,kind="task_request",
                                    thread_id=thread,body=body)["message_id"]
        a = send("claude-code","one")
        r = dict(scope="turn",tokens=100,usd="0.09")
        self.assertFalse(store_usage(bus,a,"opencode",r))
        self.assertFalse(store_usage(bus,a,"claude-code",dict(r,usd="NaN")))
        self.assertTrue(store_usage(bus,a,"claude-code",r))
        self.assertFalse(store_usage(bus,a,"claude-code",r))
        other = send("claude-code","other",None)
        self.assertTrue(store_usage(bus,other,"claude-code",dict(r,usd=0)))
        self.assertEqual((metrics()["token_usage"],metrics()["estimated_cost"]),(100,"0.09"))
        b = send("claude-code","two")
        self.assertEqual(metrics()["estimated_cost"],"unknown")
        self.assertEqual(metrics()["usage"]["requests"],2)
        self.assertTrue(store_usage(bus,b,"claude-code",dict(r,usd="0.01")))
        self.assertEqual(metrics()["token_usage"],200)
        self.assertEqual(metrics()["estimated_cost"],"0.10")
        c = send("codex","three")
        self.assertTrue(store_usage(bus,c,"codex",dict(scope="last_request",tokens=5)))
        m = metrics()
        self.assertEqual(m["token_usage"],"unknown")
        self.assertEqual(m["usage"]["tokens_reported"],200)
        self.assertEqual(m["usage"]["last_request_tokens"],5)
        self.assertEqual(m["usage"]["by_agent"]["claude-code"]["requests"],2)
        bus.create_job(task["mission_id"],"proposal","codex",mode="headless")
        self.assertEqual(metrics()["usage"]["requests"],4)
        with bus._connect() as conn:
            conn.execute("DROP TABLE usage_reports")
        with self.assertLogs("mesh_usage", level="WARNING"):
            self.assertFalse(store_usage(bus,b,"claude-code",r))

    def test_no_duplicate_thread_after_connection_loss(self):
        from codex_appserver_bridge import CodexAppServerClient
        for error, expected in [
            (ConnectionError("lost"),1),
            (RuntimeError("codex app-server RPC error on thread/start: unknown field projectId"),2),
            (RuntimeError("codex app-server RPC error on thread/start: permission denied"),1)
        ]:
            client = CodexAppServerClient()
            client._mesh_project_id = "test"
            client._ensure_started = Mock(return_value=Mock())
            seen = []
            def fail(_, method, params):
                self.assertEqual(method, "thread/start")
                seen.append(dict(params))
                raise error
            with patch.object(client,"_rpc_raw",side_effect=fail):
                with self.assertRaises(type(error)):
                    client.execute_turn(prompt_text="local", title="example", cwd=Path.cwd())
            self.assertEqual(len(seen),expected)
            self.assertIn("projectId",seen[0])
            if expected == 2:
                self.assertNotIn("projectId",seen[1])
