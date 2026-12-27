"""Offline attachment and model adapter checks."""
import base64
import io
import importlib.util
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from document_samples import sample_docx, sample_pdf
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

    @unittest.skipUnless(importlib.util.find_spec("pypdf"),"Install the documents extra for the PDF integration test")
    def test_pdf_selection_and_encrypted_or_image_only_pages(self):
        item=encoded("example.pdf",sample_pdf())
        data=mesh.preview_text(dict(item,pages="2"))
        self.assertEqual(data["text"],"[p. 2]\nSecond sample")
        self.assertNotIn("First sample",data["text"])
        self.assertEqual(mesh.decode(data["excerpt"]).decode("utf8"),data["text"])
        for spec in ("0","1-13","2,2","-1","1,","13","1-0"):
            with self.subTest(spec=spec), self.assertRaisesRegex(ValueError,"页码"):
                mesh.preview_text(dict(item,pages=spec))
        with self.assertRaisesRegex(ValueError,"扫描"):
            mesh.preview_text(dict(item,pages="3"))
        with self.assertRaisesRegex(ValueError,"加密"):
            mesh.preview_text(encoded("locked.pdf",sample_pdf(True)))
        self.assertEqual(list(self.root.iterdir()),[])

    def test_docx_only_confirmed_body_enters_evidence(self):
        import mesh_documents as docs

        source=encoded("设计.docx",sample_docx("硬件复测"))
        if not docs.docx_xml_preview_supported():
            with self.assertRaisesRegex(ValueError, "Expat"):
                mesh.preview_text(source)
            plain = dict(encoded("notes.txt", "保留纯文本路径".encode()), inline=True)
            self.assertEqual(mesh.preview_text(plain)["text"], "保留纯文本路径")
            return
        result=mesh.preview_text(source)
        self.assertEqual(result["text"], "硬件复测")
        self.assertFalse(list(self.root.iterdir()))
        record=mesh.store_files([result["excerpt"]])
        self.assertEqual(record[0]["name"],"设计.docx.txt")
        self.assertEqual(Path(record[0]["path"]).read_text(encoding="utf8"),"硬件复测")
        self.assertFalse(list(self.root.rglob("*.docx")))
        self.assertIn("> 硬件复测",mesh.with_files("check",record))
        with self.assertRaises(ValueError):
            mesh.preview_text(encoded("bad.docx",sample_docx("<!ENTITY bad>")))
        with self.assertRaisesRegex(ValueError,"超限"):
            mesh.preview_text(encoded("large.docx",sample_docx("a"*32769)))
        with self.assertRaises(ValueError):
            mesh.preview_text(encoded("tree.docx",archive("document.txt")))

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

    def test_inline_text_preview_protected_data_and_limits(self):
        item = dict(encoded("diagnostic.log", "只读检查\nline2".encode()), inline=True)
        before = mesh.preview_text(item)
        self.assertEqual(before["text"], "只读检查\nline2")
        self.assertFalse(list(self.root.iterdir()))
        for invalid in (encoded("secret.pem",b"ok"), encoded("auth.json",b"{}"),
                        encoded("dump.md",b"\x00binary"),encoded("body.pdf",b"%PDF"),
                        encoded("code.py",b"sk-"+b"A"*45),
                        encoded("large.log",b"x"*32769),encoded("empty.txt",b"   ")):
            with self.assertRaises(ValueError):
                mesh.store_files([dict(invalid,inline=True)])
        with self.assertRaises(ValueError):
            mesh.store_files([dict(encoded("a.py",b"a"*20000),inline=True)]*2)
        with self.assertRaises(ValueError):
            mesh.store_files([encoded("tree.zip",archive("profile/.env.local"))])
        self.assertFalse(list(self.root.iterdir()))
        files = mesh.store_files([item,encoded("readme.md",b"path only")])
        prompt = mesh.with_files("inspect",files)
        self.assertIn("> 只读检查\n> line2",prompt)
        self.assertNotIn(files[0]["path"],prompt)
        self.assertNotIn("path only",prompt)
        self.assertIn(files[1]["path"],prompt)
        self.assertNotIn("line2",json.dumps(files))
        Path(files[0]["path"]).write_text("changed")
        with self.assertRaises(ValueError):
            mesh.with_files("changed",files)

    def test_native_image_input_and_changed_file(self):
        image = {"name":"photo.png","data":"iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAKklEQVR4nO3NQQkAAAgEsLN/MbtYwhQ+hMH+y3SdikAgEAgEAoFAIPgSLB/90FskLWttAAAAAElFTkSuQmCC"}
        paths = mesh.store_files([dict(image,pathOnly=True)])
        self.assertFalse(mesh.image_paths(paths))
        self.assertEqual(mesh.stream_request("claude-code","demo",paths),([],b"demo"))
        files = mesh.store_files([image])
        extra,stdin = mesh.stream_request("claude-code","demo",files)
        self.assertEqual(extra,["--input-format","stream-json"])
        self.assertEqual(json.loads(stdin)["message"]["content"][1]["source"]["data"],image["data"])
        self.assertEqual(mesh.stream_request("opencode","demo",files),(["--file",files[0]["path"]],b"demo"))
        Path(files[0]["path"]).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            mesh.stream_request("opencode","demo",files)

    def test_codex_turn(self):
        raw = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAKklEQVR4nO3NQQkAAAgEsLN/MbtYwhQ+hMH+y3SdikAgEAgEAoFAIPgSLB/90FskLWttAAAAAElFTkSuQmCC")
        images = mesh.image_paths(mesh.store_files([encoded("sample.png", raw)]))
        self.assertEqual(Path(images[0]).read_bytes(), raw)
        with self.assertRaises(ValueError):
            mesh.store_files([encoded("wrong.jpg",raw)])
        with self.assertRaises(ValueError):
            mesh.store_files([encoded("damaged.png",raw[:-16]+b"broken"+raw[-10:])])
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
        self.assertTrue(mesh.codex_models(client)[0]["vision"])
        from mesh_models_v2 import normalize_catalog_entry
        for row, expected in (({},None),({"inputModalities":[]},None),
                            ({"inputModalities":["text"]},False),({"inputModalities":["image"]},True)):
            client.rpc.return_value={"data":[dict(row,model="example")]}
            self.assertIs(normalize_catalog_entry(mesh.codex_models(client)[0])["vision"],expected)

    def test_claude_options(self):
        for sid in (None,"previous"):
            argv, _ = build_cli_stream_command("claude-code","claude.exe",existing_session_id=sid,
                                               permission_mode="read-only",writable_roots=[])
            self.assertNotIn("--model",argv)
            self.assertNotIn("--effort",argv)
            self.assertIn("plan",argv)

    def test_darwin_document_resource_limits(self):
        import types
        import mesh_documents as docs

        calls = []
        fake_res = types.SimpleNamespace(
            RLIMIT_CPU=0,
            RLIMIT_DATA=2,
            RLIMIT_AS=5,
            RLIM_INFINITY=10**12,
            getrlimit=lambda r: (10**9, 10**9),
            setrlimit=lambda r, lim: calls.append((r, lim)),
        )
        with patch.object(docs.sys, "platform", "darwin"), patch.dict("sys.modules", {"resource": fake_res}):
            docs._memory_limit()
        self.assertTrue(any(r == 0 and lim[0] == 15 for r, lim in calls))
        self.assertTrue(any(r == 2 and lim[0] == 384 * 1024**2 for r, lim in calls))
        fake_tm = types.SimpleNamespace(is_tracing=lambda: True, get_traced_memory=lambda: (300 * 1024**2, 300 * 1024**2))
        with patch.object(docs.sys, "platform", "darwin"), patch.dict("sys.modules", {"tracemalloc": fake_tm}):
            with self.assertRaises(docs._Rejected) as ctx:
                docs._check_darwin_heap(limit=256 * 1024**2)
            self.assertEqual(ctx.exception.args[0], 8)

    def test_docx_disabled_on_legacy_expat_keeps_plain_text_working(self):
        import mesh_documents as docs
        import xml.parsers.expat as expat_mod
        import xml.etree.ElementTree as et_mod

        docx_item = encoded("legacy.docx", sample_docx("不应解析"))
        plain_item = dict(encoded("plain.txt", "普通纯文本仍可用".encode("utf-8")), inline=True)
        for legacy_ver in ("expat_2.7.1", "expat_2.7.3", "expat_2.8.5"):
            with patch.object(expat_mod, "EXPAT_VERSION", legacy_ver), patch.object(
                et_mod, "fromstring", side_effect=AssertionError("ET.fromstring must not run on legacy Expat")
            ):
                self.assertFalse(docs.docx_xml_preview_supported())
                with self.assertRaisesRegex(ValueError, "Expat"):
                    mesh.preview_text(docx_item)
                with self.assertRaises(docs._Rejected) as ctx:
                    docs._docx(sample_docx("不应解析"))
                self.assertEqual(ctx.exception.args[0], 9)
                self.assertEqual(mesh.preview_text(plain_item)["text"], "普通纯文本仍可用")
