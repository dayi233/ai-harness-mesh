"""Round trips against isolated settings and in-process adapters."""
import json
import os
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import mesh_native as native


class NativeTests(unittest.TestCase):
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
