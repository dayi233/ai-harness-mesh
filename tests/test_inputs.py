"""Offline attachment and model adapter checks."""
import base64
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import mesh_inputs as mesh
from cli_stream_bridge import build_cli_stream_command
from codex_appserver_bridge import CodexAppServerClient


def encoded(name, data):
    return {"name": name, "data": base64.b64encode(data).decode()}


def archive(*names):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as z:
        for name in names:
            z.writestr(name, "ok")
    return stream.getvalue()


class InputTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        override = patch.object(mesh, "ROOT", self.root)
        override.start()
        self.addCleanup(override.stop)

    def test_select_zip(self):
        item = encoded("项目.zip", archive("src/main.py", "notes.txt"))
        item["selected"] = ["src/main.py"]
        result = mesh.store_files([item])
        dest = Path(result[0]["path"])
        self.assertEqual((dest / "src/main.py").read_text(), "ok")
        self.assertFalse((dest / "notes.txt").exists())
        self.assertFalse(list(self.root.rglob("*.zip")))

    def test_limits_and_cleanup(self):
        for name in ("../outside", "C:/test", "aux.txt", "dir/../file"):
            with self.assertRaises(ValueError):
                mesh.store_files([encoded("a.zip", archive(name))])
        with self.assertRaises(ValueError):
            mesh.safe_name(r"dir\file")
        with self.assertRaises(ValueError):
            mesh.store_files([encoded("demo.png", b"not an image")])
        with self.assertRaises(ValueError):
            mesh.store_files([encoded("a.txt", b"abc")] * 7)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_file_references(self):
        result = mesh.store_files([encoded("notes.pdf", b"%PDF"), encoded("示例.md", b"text")])
        self.assertEqual(mesh.image_paths(result), [])
        for r in result:
            self.assertIn(r["path"], mesh.with_files("read", result))

    def test_codex_turn(self):
        raw = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=")
        images = mesh.image_paths(mesh.store_files([encoded("sample.png", raw)]))
        self.assertEqual(Path(images[0]).read_bytes(), raw)
        client = CodexAppServerClient()
        client._ensure_started = Mock()
        client._rpc_raw = Mock(return_value={})
        client._thread_write_rpc = Mock(side_effect=[{"thread":{"id":"abc"}}, {"turn":{"id":"turn"}}])
        client._read_line = Mock(return_value=json.dumps({"method":"turn/completed",
            "params":{"threadId":"abc","turn":{"id":"turn","status":"completed"}}}))
        client.execute_turn(prompt_text="image", title="", cwd=self.root, existing_codex_thread_id="abc",
                            model="example", effort="high", images=images)
        _, method, params = client._thread_write_rpc.call_args.args
        self.assertEqual(method, "turn/start")
        self.assertEqual((params["model"], params["effort"]), ("example","high"))
        self.assertEqual(params["input"][-1], {"type":"localImage","path":images[0]})

    def test_model_catalog(self):
        client = Mock()
        client.rpc.return_value = {"data":[{"model":"example","inputModalities":["image"],
            "supportedReasoningEfforts":[{"reasoningEffort":"medium"}]}]}
        self.assertEqual(mesh.codex_models(client)[0]["levels"], ["medium"])
        self.assertEqual(client.rpc.call_args.args[0], "model/list")

    def test_claude_options(self):
        for sid in (None,"previous"):
            argv, _ = build_cli_stream_command("claude-code","claude.exe",existing_session_id=sid,
                                               permission_mode="read-only",writable_roots=[])
            self.assertNotIn("--model",argv)
            self.assertNotIn("--effort",argv)
            self.assertIn("plan",argv)
