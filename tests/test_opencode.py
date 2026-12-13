import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mesh_opencode


class OpenCodeTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        env = patch.dict(os.environ, dict(XDG_CONFIG_HOME=root.name, OPENCODE_CONFIG="",
                                        OPENCODE_CONFIG_DIR="", OPENCODE_CONFIG_CONTENT=""))
        env.start()
        self.addCleanup(env.stop)
        self.path = Path(root.name) / "opencode/opencode.json"
        self.path.parent.mkdir()
        self.data = {"nested": {"model": "keep"}, "provider": {
            "p": {"models": {"a": {}, "b": {}, "hidden": {}}, "blacklist": ["hidden"]},
            "q": {"models": {"c": {}}}}, "disabled_providers": ["q"]}
        self.path.write_text(json.dumps(self.data), encoding="utf-8-sig")

    def change(self, previous, model):
        return mesh_opencode.sync({"field": "model", "previous": previous, "value": model})["current"]

    def test_round_trip(self):
        state = mesh_opencode.sync()
        self.assertEqual([m["model"] for m in state["models"]], ["p/a", "p/b"])
        self.assertTrue(all(not m["levels"] for m in state["models"]))
        first = self.change(state["current"], "p/a")
        self.assertEqual(first, {"model": "p/a", "effort": ""})
        self.assertEqual(self.change(first, "p/b")["model"], "p/b")
        self.assertEqual(json.loads(self.path.read_bytes()), dict(self.data, model="p/b"))
        self.path.write_text(json.dumps(dict(self.data, model="p/a")))
        self.assertEqual(mesh_opencode.sync()["current"], first)

    def test_reject(self):
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.change({}, "p/a")
        with self.assertRaises(ValueError):
            self.change(mesh_opencode.sync()["current"], "q/c")
        self.path.with_suffix(".jsonc").write_text("{}")
        with self.assertRaises(ValueError):
            mesh_opencode.sync()
        self.assertEqual(before, self.path.read_bytes())
