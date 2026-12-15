"""Unit tests for 1.6.0 four-layer model catalog, scope verification, and traceability."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mesh_models_v2 as mv2


class ModelV2Tests(unittest.TestCase):
    def test_layer1_agy_cli_parsing_and_graceful_fallback(self):
        json_out = json.dumps({
            "models": [
                {"id": "gemini-3-pro", "displayName": "Gemini 3 Pro", "supportedEffortLevels": ["low", "high"]},
                {"id": "claude-opus-5-5-medium", "displayName": "Claude Opus 5.5 Medium"},
            ]
        })
        parsed = mv2.parse_agy_models_output(json_out)
        self.assertEqual([m["raw_id"] for m in parsed], ["gemini-3-pro", "claude-opus-5-5-medium"])
        self.assertTrue(parsed[0]["lossless_effort"])
        self.assertFalse(parsed[1]["lossless_effort"])

        # Plain-text fallback parsing ignores help words like `read-only` or `--json`
        plain = "# Available models\n--json  Output JSON\nread-only  Mode\ngemini-3-flash   Fast\nclaude-sonnet-4-5-high  Balanced\n"
        parsed_plain = mv2.parse_agy_models_output(plain)
        self.assertEqual([m["raw_id"] for m in parsed_plain], ["gemini-3-flash", "claude-sonnet-4-5-high"])

        # Untrusted/missing `agy` binary must gracefully return empty without calling PATH
        with patch.object(mv2, "_trusted_agy_cli_path", return_value=None):
            res = mv2.discover_agy_cli_models(force=True)
            self.assertFalse(res["available"])
            self.assertEqual(res["models"], [])

    def test_layer2_and_layer4_agy_status_trace_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_file = root / "agy-turn-state.json"
            state_file.write_text(
                json.dumps({
                    "conv1": {
                        "dispatched_at": 200,
                        "requested_model": "claude-opus-5-5-high",
                        "last_model": "gemini-3-pro",
                    },
                    "conv0": {
                        "dispatched_at": 100,
                        "requested_model": "",
                        "last_model": "claude-opus-5-5-medium",
                    },
                }),
                encoding="utf-8",
            )
            with patch.object(mv2, "agy_dispatch_enabled", return_value=True):
                status = mv2.agy_model_status_v2(
                    state_dir=root,
                    overrides={"agy_dispatch_model": "claude-opus-5-5-high"},
                    cli_models=[],
                )
            self.assertEqual(status["model"], "claude-opus-5-5-high")
            self.assertEqual(status["history"], ["gemini-3-pro", "claude-opus-5-5-medium"])
            self.assertEqual(status["catalog_source"], "history_only")
            self.assertEqual(status["scope"], "per_dispatch")
            self.assertEqual(status["verification"], "dispatch_only")
            self.assertTrue(status["trace"]["mismatch"])
            self.assertIn("gemini-3-pro", status["trace"]["mismatch_note"])
            self.assertIn("claude-opus-5-5-high", status["trace"]["mismatch_note"])

    def test_layer3_and_layer4_real_verification_mismatch_and_drift(self):
        raw = {
            "models": [{"model": "gpt-5.4", "name": "GPT 5.4", "levels": ["low", "medium", "high"], "defaultEffort": "medium"}],
            "current": {"model": "gpt-5.4", "effort": "high"},
            "scope": "session",
            "host": False,
        }
        # 1. Read-only fetch without prior write must NOT claim readback_confirmed
        read_only = mv2.enrich_native_model_result("codex", "shared:abc12345", raw, written=False)
        self.assertEqual(read_only["scope"], "shared_session")
        self.assertEqual(read_only["verification"], "host_reported")
        self.assertFalse(read_only["trace"]["mismatch"])

        # 2. Explicit write + readback marks readback_confirmed
        written = mv2.enrich_native_model_result("codex", "shared:abc12345", raw, written=True)
        self.assertEqual(written["verification"], "readback_confirmed")
        self.assertEqual(written["models"][0]["raw_id"], "gpt-5.4")
        self.assertTrue(written["models"][0]["lossless_effort"])

        # 3. Real execution mismatch: user requested gpt-5.4, host actually executed gpt-4.1
        exec_mismatch = mv2.enrich_native_model_result(
            "codex", "shared:abc12345", raw, written=False,
            stored_trace={"requested_model": "gpt-5.4", "actual_model": "gpt-4.1", "verification": "readback_confirmed"},
        )
        self.assertTrue(exec_mismatch["trace"]["mismatch"])
        self.assertTrue(exec_mismatch["trace"]["execution_mismatch"])
        self.assertIn("gpt-4.1", exec_mismatch["trace"]["mismatch_note"])

        # 4. Real host drift: user requested gpt-5.4, live host drifted to gpt-5.3
        drifted_raw = {**raw, "current": {"model": "gpt-5.3", "effort": "high"}}
        drift = mv2.enrich_native_model_result(
            "codex", "shared:abc12345", drifted_raw, written=False,
            stored_trace={"requested_model": "gpt-5.4", "actual_model": "", "verification": "readback_confirmed"},
        )
        self.assertTrue(drift["trace"]["mismatch"])
        self.assertTrue(drift["trace"]["host_drift"])
        self.assertIn("gpt-5.3", drift["trace"]["mismatch_note"])

        # 5. Offline catalog cache preserves stale flag
        cached = mv2.cached_native_catalog("codex", "shared_session")
        self.assertIsNotNone(cached)
        self.assertTrue(cached["stale"])
        self.assertEqual(cached["catalog_source"], "cached_offline")

        # 6. SQLite model_traces merges default requested_model with thread actual_model
        from bridge_bus import BridgeBus
        with tempfile.TemporaryDirectory() as tmp:
            bus = BridgeBus(str(Path(tmp) / "trace.db"))
            bus.record_model_trace("dsh", requested_model='["p","model-a"]', verification="readback_confirmed")
            bus.record_model_trace("dsh", thread_id="thr_1", actual_model='["p","model-b"]')
            merged = bus.get_model_trace("dsh", "thr_1")
            self.assertEqual(merged["requested_model"], '["p","model-a"]')
            self.assertEqual(merged["actual_model"], '["p","model-b"]')
            tr = mv2.enrich_native_model_result(
                "dsh", "thr_1",
                {"models": [{"model": '["p","model-a"]', "levels": []}], "current": {"model": '["p","model-a"]', "effort": ""}, "host": True},
                written=False,
                stored_trace=merged,
            )
            self.assertEqual(tr["verification"], "host_reported")
            self.assertTrue(tr["trace"]["execution_mismatch"])


if __name__ == "__main__":
    unittest.main()
