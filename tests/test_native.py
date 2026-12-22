"""Round trips against isolated settings and in-process adapters."""
import json
import os
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import mesh_native as native


class NativeTests(unittest.TestCase):
    def test_codex_bound_session_is_rechecked_before_modification(self):
        models = [{"model":"demo", "levels":["low","high"]}]
        change = {"field":"effort", "previous":{"model":"demo","effort":"low"}, "value":"high"}
        for returned, attached in (("other",True), (None,True), ("original",False)):
            with self.subTest(returned=returned, attached=attached), patch.object(native, "_catalog", return_value=models):
                client = Mock()
                client.rpc.return_value = {"thread":{"id":returned, "model":"demo", "reasoningEffort":"low"}}
                with self.assertRaises(native.ModelUnavailable):
                    native._codex(client,"original",change,still_bound=lambda:attached)
                client.rpc.assert_called_once_with("thread/read",{"threadId":"original","includeTurns":False})

    def test_codex_failed_readback_never_reapplies_a_setting(self):
        from codex_appserver_bridge import CodexThreadUnavailable
        client = Mock()
        client.rpc.side_effect = [
            {"thread":{"id":"original","model":"demo","reasoningEffort":"low"}},
            {}, CodexThreadUnavailable("private")]
        previous = {"model":"demo","effort":"low"}
        with patch.object(native, "_catalog", return_value=[{"model":"demo","levels":["low","high"]}]):
            with self.assertRaisesRegex(ValueError, "回读未确认"):
                native._codex(client,"original",{"field":"effort","value":"high","previous":previous})
        self.assertEqual([c.args[0] for c in client.rpc.call_args_list],
                         ["thread/read","thread/settings/update","thread/read"])

    def test_claude_bidirectional(self):
        models=[{"model":"default","levels":["high"]},{"model":"second","levels":["low","high"]}]
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ,{"CLAUDE_CONFIG_DIR":root,
             "ANTHROPIC_MODEL":"","CLAUDE_CODE_EFFORT_LEVEL":""}), patch.object(native,"_catalog",return_value=models):
            path=Path(root)/"settings.json"
            path.write_text('{"theme":"dark","effortLevel":"high"}')
            state=native._claude(None)["current"]
            second=native._claude({"field":"model","value":"second","previous":state})["current"]
            self.assertEqual(json.loads(path.read_text())["model"],"second")
            native._claude({"field":"effort","value":"low","previous":second})
            self.assertEqual(json.loads(path.read_text()),{"theme":"dark","model":"second","effortLevel":"low"})
            with self.assertRaises(ValueError):
                native._claude({"field":"effort","value":"high","previous":second})
            path.write_text('{"model":"default","effortLevel":"high"}')
            self.assertEqual(native._claude(None)["current"],state)

    def test_claude_per_model_effort_and_inheritance(self):
        import mesh_jsonc
        models=[{"model":"sonnet","resolved":"claude-sonnet-5-5[1m]","levels":["low","high"],"perModel":True},
                {"model":"older","resolved":"claude-sonnet-4-6","levels":["low","high"],"perModel":True}]
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ,{"CLAUDE_CONFIG_DIR":root,
             "ANTHROPIC_MODEL":"","CLAUDE_CODE_EFFORT_LEVEL":""}), patch.object(native,"_catalog",return_value=models):
            path=Path(root)/"settings.json"
            raw='// keep\n{"model":"sonnet","theme":"dark","effortLevel":"high",}\n'.encode("utf-8-sig")
            path.write_bytes(raw)
            first=native._claude(None)["current"]
            self.assertEqual(first,{"model":"sonnet","effort":""})
            second=native._claude({"field":"effort","value":"low","previous":first})["current"]
            data=mesh_jsonc.parse(path.read_bytes())
            self.assertEqual(data["modelSettings"]["claude-sonnet-5-5"]["effortLevel"],"low")
            self.assertEqual(data["effortLevel"],"high")
            self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf// keep\n"))
            self.assertEqual(native._claude({"field":"model","value":"older","previous":second})["current"],
                             {"model":"older","effort":"high"})
            before=path.read_bytes()
            with patch.dict(os.environ,{"ANTHROPIC_MODEL":"sonnet"}),self.assertRaises(ValueError):
                native._claude({"field":"effort","value":"high","previous":second})
            self.assertEqual(path.read_bytes(),before)

    def test_lossless_jsonc_nested_edit_delete_and_duplicate_rejection(self):
        import mesh_jsonc as codec
        for raw in [b'{"x":1,"b":[true,null]}',b'{"b":[true,null], /* comment */ "x":1,}',
                    b'{"x": 1,/* note, keep */}',b'{"x":1}',b'// header\n{"z":"} // not a comment","x":1}']:
            expected=codec.parse(raw)
            expected.pop("x")
            removed=codec.edit(raw,["x"],codec.DELETE)
            self.assertEqual(codec.parse(removed),expected)
            nested=codec.edit(removed,["m","sub"],"中文")
            self.assertEqual(codec.parse(nested),dict(expected,m={"sub":"中文"}))
        for invalid in (b'{"a":1,"a":2}',b'{"b":{"x":0,"x":1}}',b'{}/*incomplete'):
            with self.assertRaises(ValueError):
                codec.edit(invalid,["a"],0)

    def test_cli_resume_failure_is_not_replayed(self):
        import io
        import cli_stream_bridge as stream
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as root, patch.object(stream.subprocess,"Popen") as popen:
            child = Mock(stdin=io.BytesIO(),stdout=io.BytesIO(b'{"type":"result","session_id":"different"}\n'),
                         stderr=io.BytesIO(),returncode=1)
            child.poll.return_value=1
            popen.return_value=child
            result=stream.execute_cli_streaming_turn(agent_id="claude-code",cli_exe="claude",
                prompt_text="test",cwd=Path(root),existing_session_id="original")
            self.assertTrue(result["error"])
            self.assertEqual(result["session_id"],"original")
            popen.assert_called_once()
            args=popen.call_args.args[0]
            self.assertIn("--strict-mcp-config",args)
            self.assertIn("Read,Glob,Grep",args)
            self.assertNotIn("acceptEdits",args)

    def test_cordis_ack(self):
        state={"model":"m","effort":"low"}
        report={"models":[{"model":"m","levels":["low","high"]}],"current":state,"sessions":{"s":state}}
        native.cordis_report("dsh",report)
        with ThreadPoolExecutor() as pool:
            task=pool.submit(native._cordis,"dsh","s",{"previous":state,"field":"effort","value":"high"})
            for _ in range(100):
                cmd=native.cordis_command("dsh")
                if cmd:
                    break
                time.sleep(.005)
            self.assertEqual(cmd["sid"],"s")
            self.assertIsNone(native.cordis_command("dsh"))
            native.cordis_report("dsh",{**report,"sessions":{"s":cmd["target"]},"ack":cmd["id"]})
            self.assertEqual(task.result()["current"]["effort"],"high")
            self.assertEqual(native._cordis("dsh",None,None)["current"],state)

    def test_native_levels(self):
        models=[{"model":"m","levels":["ultra","high"]}]
        state={"model":"m","effort":"high"}
        self.assertEqual(native._selection(models,state,{"field":"effort","value":"ultra","previous":state})["effort"],"ultra")
        with self.assertRaises(ValueError):
            native._selection(models,state,{"field":"effort","value":"medium","previous":state})
