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

    def test_transient_lock_and_concurrent_edit(self):
        previous = mesh_opencode.sync()["current"]
        replace = Path.replace
        attempts = []
        def locked_once(src, dest):
            if not attempts:
                attempts.append(1)
                raise PermissionError("busy")
            return replace(src, dest)
        with patch.object(Path, "replace", locked_once):
            self.assertEqual(self.change(previous, "p/a")["model"], "p/a")

        external = json.dumps(dict(self.data, model="p/b", other="preserve"))
        def changed(src, dest):
            dest.write_text(external, encoding="utf-8")
            raise PermissionError("busy")
        with patch.object(Path, "replace", changed), self.assertRaisesRegex(ValueError, "变更"):
            self.change(mesh_opencode.sync()["current"], "p/b")
        self.assertEqual(self.path.read_text(encoding="utf-8"), external)

    def test_variants_stay_local_and_check_model_support(self):
        model=self.data["provider"]["p"]["models"]["a"]
        model.update(variants={"high":{},"low":{},"max":{"disabled":True}})
        self.data["model"]="p/a"
        cfg="// keep\n"+json.dumps(self.data)
        self.path.write_text(cfg,encoding="utf8")
        scratch=self.path.parents[1]
        with patch.object(mesh_opencode,"STATE_DIR",scratch),patch.object(mesh_opencode,"major",return_value=1):
            current=mesh_opencode.sync()["current"]
            updated=mesh_opencode.sync(dict(previous=current,field="effort",value="high"))
            self.assertEqual(updated["current"]["effort"],"high")
            self.assertEqual(self.path.read_text(encoding="utf8"),cfg)
            args,env=mesh_opencode.read_only_turn("cli")
            self.assertEqual(args,["--model","p/a","--variant","high"])
            policy=json.loads(env["OPENCODE_CONFIG_CONTENT"])["permission"]
            self.assertEqual(policy["read"],"allow")
            for tool in ("*","edit","bash","external_directory","task","harness_bridge_*"):
                self.assertEqual(policy[tool],"deny")
            with self.assertRaises(ValueError):
                mesh_opencode.read_only_turn("cli",images=True)
            model.update(attachment=True,modalities={"input":["text","image"],"output":["text"]})
            self.path.write_text(json.dumps(self.data),encoding="utf8")
            self.assertEqual(mesh_opencode.read_only_turn("cli",images=True)[0],args)
            self.assertEqual(self.change(updated["current"],"p/b")["effort"],"")
            other=mesh_opencode.sync()["current"]
            self.assertEqual(self.change(other,"p/a")["effort"],"high")
            with patch.object(mesh_opencode,"major",return_value=2):
                self.assertEqual(mesh_opencode.read_only_turn("cli")[0],["--standalone","--model","p/a#high"])
            model["variants"]={}
            self.path.write_text(json.dumps(self.data),encoding="utf8")
            stale=mesh_opencode.sync()
            self.assertTrue(stale["variant_missing"])
            with self.assertRaises(ValueError):
                mesh_opencode.checked_view()
            mesh_opencode.sync(dict(previous=stale["current"],field="effort",value=""))
            self.assertFalse(mesh_opencode.checked_view()["variant_missing"])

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
