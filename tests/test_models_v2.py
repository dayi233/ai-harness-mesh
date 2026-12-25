"""Unit tests for 1.6.0 four-layer model catalog, scope verification, and traceability."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mesh_models_v2 as mv2
from bridge_bus import BridgeBus


class ModelV2Tests(unittest.TestCase):
    def test_cli_preserves_aligned_labels_and_never_invents_a_variant(self):
        rows = mv2.parse_agy_models_output(
            "gemini-4-neon-medium   Gemini 4 Neon (Medium)\n"
            "gemini-4-neon-xhigh    Gemini 4 Neon (XHigh)\n"
            "gemini-pro-orchestrator   Orchestrator (Carbon)\n"
            "retired-4-model  unavailable\n"
            "https://not-a-model.invalid/1  Warning\n")
        self.assertEqual([r["name"] for r in rows], ["Gemini 4 Neon (Medium)", "Gemini 4 Neon (XHigh)",
                                                    "Orchestrator (Carbon)"])
        mv2._bind_agy_variants(rows)
        self.assertEqual([r["effort"] for r in rows[0]["effort_variants"]], ["medium", "xhigh"])
        self.assertNotIn("effort_variants", rows[2])
        self.assertFalse(mv2.parse_agy_models_output('{"broken":\nmodel-4   false\n'))
        signed_out = mv2.discover_agy_cli_models(runner=lambda _: (0, "Please sign in.\nmodel-4  Old"))
        self.assertEqual(signed_out["status"], "sign_in")
        self.assertFalse(signed_out["models"])

    def test_linked_write_rejects_a_changed_catalog_or_account(self):
        import mesh_agy_preferences as prefs
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / "settings.json"
            initial = b'{"model":"Demo (Low)"}'
            path.write_bytes(initial)
            ov = {"agy_follow_cli": True}
            rows = mv2.parse_agy_models_output("demo-4-low\tDemo (Low)\ndemo-4-high\tDemo (High)")
            with patch.object(mv2, "_AGY_CLI_CACHE", {}), \
                 patch.object(mv2, "load_overrides", return_value=ov), \
                 patch.object(mv2, "_trusted_agy_cli_path", return_value="unit-test.exe"), \
                 patch.object(mv2, "_agy_identity", side_effect=["profile-A","profile-B","profile-B"]), \
                 patch.object(mv2, "_query_agy_catalog", side_effect=[(rows, "ok"),(rows, "ok"),(rows[:1], "ok")]), \
                 patch.object(prefs, "settings_path", return_value=path):
                state = mv2.agy_model_status_v2(state_dir=folder)
                for attempt in range(2):
                    with self.assertRaisesRegex(ValueError, "目录已变化"):
                        mv2.save_agy_selection(dict(previous="demo-4-low", linked=True, model="demo-4-high",
                                                    catalog_revision=state["catalog_revision"]))
                    state = mv2.agy_model_status_v2(state_dir=folder)
                    self.assertNotIn("profile-", json.dumps(state))
                    self.assertEqual(path.read_bytes(), initial)
                self.assertEqual(len(state["catalog"]), 1)

    def test_offline_cache_is_read_only_and_profile_scoped(self):
        rows = mv2.parse_agy_models_output("demo-4-low\tDemo Low")
        ov = {"agy_follow_cli":True}
        with tempfile.TemporaryDirectory() as tmp, patch.object(mv2, "_AGY_CLI_CACHE", {}), \
             patch.object(mv2, "_trusted_agy_cli_path", return_value="unit-test.exe"), \
             patch.object(mv2, "_agy_identity", side_effect=["A","A","B","B"]), \
             patch.object(mv2, "_query_agy_catalog", side_effect=[(rows,"ok"),([], "timeout"),
                                                                  ([], "timeout"),([], "sign_in")]):
            def load():
                return mv2.agy_model_status_v2(state_dir=Path(tmp), overrides=ov, force_catalog=True)
            first, offline = load(), load()
            self.assertTrue(offline["dispatch_blocked"])
            self.assertTrue(offline["catalog_stale"])
            self.assertEqual(offline["catalog_source"], "cached_offline")
            self.assertEqual(offline["catalog"][0]["source"], "agy_cli_cached")
            self.assertEqual(first["catalog_fetched_at"], offline["catalog_fetched_at"])
            self.assertTrue(mv2.agy_link_blocked(ov))
            self.assertFalse(load()["catalog"])
            self.assertFalse(load()["catalog"])

    def test_profile_changed_during_catalog_fetch_discards_results(self):
        rows = mv2.parse_agy_models_output("example-4   Example 4")
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"AGY_CONFIG_DIR":folder}), \
             patch.object(mv2, "_AGY_CLI_CACHE", {}), \
             patch.object(mv2, "_trusted_agy_cli_path", return_value="unit-test.exe"):
            def update(*args):
                (Path(folder)/"config.json").write_text("{}",encoding="utf8")
                return rows, "ok"
            with patch.object(mv2, "_query_agy_catalog", side_effect=update):
                info = mv2.discover_agy_cli_models(force=True)
            self.assertEqual(info["status"], "profile_changed")
            self.assertFalse(info["models"])

    def test_effort_mismatch_is_distinct_from_next_turn_drift(self):
        mismatch = mv2.build_model_trace(requested="m", actual="m", next_pending="m",
                                         requested_effort="high", actual_effort="low", next_effort="high")
        self.assertTrue(mismatch["execution_mismatch"])
        self.assertTrue(mismatch["effort_mismatch"])
        self.assertFalse(mismatch["host_drift"])
        drift = mv2.build_model_trace(requested="m", actual="", next_pending="m",
                                      requested_effort="low", next_effort="high")
        self.assertFalse(drift["execution_mismatch"])
        self.assertTrue(drift["host_drift"])

    def test_late_model_report_preserves_updated_selection(self):
        with tempfile.TemporaryDirectory() as folder:
            bus = BridgeBus(db_path=str(Path(folder) / "trace.db"))
            msg = bus.send_message(sender="user", recipient="codex", body="hello")
            key, tid = msg["message_id"], msg["thread_id"]
            bus.record_model_trace("codex", thread_id=tid, requested_model="first", requested_effort="high")
            claim = bus.claim_delivery("codex", key)
            self.assertTrue(claim)
            bus.record_model_trace("codex", thread_id=tid, requested_model="next", requested_effort="low")
            bus.record_model_trace("codex", thread_id=tid, actual_model="first", actual_effort="medium",
                                   message_id=key, source="session_ack")
            current = bus.get_model_trace("codex", tid)
            last = bus.latest_model_turn("codex", tid)
            self.assertEqual((current["requested_model"], current["actual_model"]), ("next",""))
            self.assertEqual((last["requested_model"], last["requested_effort"]), ("first","high"))
            self.assertEqual((last["actual_effort"], last["source"]), ("medium","session_ack"))
            self.assertIsNone(bus.latest_model_turn("codex", "different"))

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

        aliases = mv2.parse_agy_models_output("model-id\tName\nread-only\tMode\nlocal-model\tDemo model")
        self.assertEqual([m["raw_id"] for m in aliases],["local-model"])

        # Untrusted/missing `agy` binary must gracefully return empty without calling PATH
        with patch.object(mv2, "_trusted_agy_cli_path", return_value=None):
            res = mv2.discover_agy_cli_models(force=True)
            self.assertFalse(res["available"])
            self.assertEqual(res["models"], [])

    def test_agy_previous_report_and_pending_selection_are_not_compared(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "agy-turn-state.json").write_text(json.dumps({"conversation":{
                "pending_msg_id":"new", "requested_model":"new-model", "dispatched_at":104,
                "last_requested_model":"previous", "last_model":"previous", "last_reported_at":100
            }}), encoding="utf-8")
            state = mv2.agy_model_status_v2(state_dir=root, overrides={"agy_dispatch_model":"new-model"},
                                            cli_models=[])
            self.assertFalse(state["trace"]["mismatch"])
            self.assertEqual(state["last_reported_at"], 100)
            self.assertIsNone(state["catalog_fetched_at"])
            self.assertEqual([r["source"] for r in state["catalog"]], ["history_readback","user_override"])
            self.assertEqual(state["trace"]["next_pending"], "new-model")

    def test_agy_cli_cache_keeps_fetch_time_and_tracks_changed_source(self):
        from types import SimpleNamespace
        with patch.object(mv2, "_AGY_CLI_CACHE", {"stamp":0}), \
             patch.object(mv2, "_trusted_agy_cli_path", side_effect=["one","one","two"]), \
             patch.object(mv2.subprocess, "run", side_effect=[
                 SimpleNamespace(returncode=0, stdout='["first-model"]'),
                 SimpleNamespace(returncode=0, stdout='["second-model"]')]) as run:
            initial = mv2.discover_agy_cli_models()
            cached = mv2.discover_agy_cli_models()
            self.assertEqual(cached["fetched_at"], initial["fetched_at"])
            self.assertEqual(cached["models"][0]["raw_id"], "first-model")
            self.assertEqual(mv2.discover_agy_cli_models()["models"][0]["raw_id"], "second-model")
            self.assertEqual(run.call_count, 2)

    def test_agy_real_command_shape_catalog_guard_and_variants(self):
        calls = []
        def runner(cmd):
            calls.append(cmd)
            return 0, "\x1b[32m• gemini-4-low\tGemini Low\x1b[0m\n| gemini-4-high | Gemini High |\nother-5-low"
        result = mv2.discover_agy_cli_models(runner=runner)
        self.assertEqual(calls, [["agy", "models"]])
        self.assertEqual(result["status"], "ok")
        rows = result["models"]
        self.assertEqual(rows[0]["name"], "Gemini Low")
        mv2._bind_agy_variants(rows)
        self.assertEqual([v["raw_id"] for v in rows[0]["effort_variants"]], ["gemini-4-low", "gemini-4-high"])
        self.assertNotIn("effort_variants", rows[-1])
        signed_out = mv2.discover_agy_cli_models(runner=lambda _: (1, "Error: Please sign in to view available models."))
        self.assertEqual(signed_out["status"], "sign_in")
        self.assertFalse(signed_out["available"])
        self.assertEqual(mv2.discover_agy_cli_models(runner=lambda _: (0, "x"*262145))["status"], "too_large")
        if mv2.os.name == "nt":
            with tempfile.TemporaryDirectory() as folder:
                binary = Path(folder)/"agy/bin/agy.exe"
                binary.parent.mkdir(parents=True)
                binary.touch()
                with patch.dict(mv2.os.environ, {"LOCALAPPDATA":folder, "ANTIGRAVITY_CLI_EXE":""}):
                    self.assertEqual(Path(mv2._trusted_agy_cli_path({})), binary.resolve())

    def test_agy_cli_opt_in_link_roundtrip_conflicts_and_unlink(self):
        import mesh_agy_preferences as pref
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder) / "settings.json"
            initial = b'{"other":{"model":"untouched"},"model": "First", "opt":true}\n'
            profile.write_bytes(initial)
            rows = [mv2.normalize_catalog_entry(dict(model=m,name=n),source="agy_cli")
                    for m,n in (("codex-1-low","First"), ("codex-1-high","Second"))]
            response = dict(available=True, status="ok", models=rows)
            ov = {"agy_dispatch_model":"earlier"}
            with patch.object(mv2,"load_overrides",side_effect=lambda:dict(ov)), \
                 patch.object(mv2,"save_overrides",side_effect=ov.update), \
                 patch.object(mv2,"discover_agy_cli_models",return_value=response), \
                 patch.object(pref,"settings_path",return_value=profile), patch.object(pref,"STATE_DIR", Path(folder)):
                linked = mv2.save_agy_selection({"follow_cli": True, "previous":"earlier"})
                self.assertEqual(linked["model"],"codex-1-low")
                self.assertFalse(linked["desktop_default_sync"])
                self.assertEqual(profile.read_bytes(), initial)
                mv2.save_agy_selection({"previous":"codex-1-low","linked":True,"model":"codex-1-high"})
                self.assertEqual(profile.read_bytes(), initial.replace(b"First",b"Second"))
                self.assertEqual(mv2.agy_next_model(strict=True),"codex-1-high")
                profile.write_bytes(initial)
                self.assertEqual(mv2.agy_next_model(strict=True),"codex-1-low")
                with self.assertRaises(ValueError):
                    mv2.save_agy_selection({"previous":"codex-1-high","linked":True,"model":"codex-1-low"})
                response["models"] = [*rows,dict(rows[1],name="First")]
                self.assertTrue(mv2.agy_model_status_v2()["dispatch_blocked"])
                with self.assertRaises(ValueError):
                    mv2.agy_next_model(strict=True)
                response.update(models=[],status="sign_in")
                with self.assertRaises(ValueError):
                    mv2.agy_next_model(strict=True)
                unlinked = mv2.save_agy_selection({"follow_cli":False, "previous":"", "linked":True})
                self.assertEqual(unlinked["model"],"earlier")
                self.assertEqual(profile.read_bytes(), initial)

    def test_agy_settings_preserve_unknown_fields_and_refuse_duplicates(self):
        import mesh_agy_preferences as pref
        rows = [dict(name="Model 1",raw_id="mod-1")]
        with tempfile.TemporaryDirectory() as folder, patch.object(pref,"STATE_DIR", Path(folder)):
            path = Path(folder)/"settings.json"
            for data in [None, b'{}', b'{"permissions":{"foo":"ask"}}',b'\xef\xbb\xbf{ "schema": "intact" }\n']:
                path.unlink(missing_ok=True)
                if data is not None:
                    path.write_bytes(data)
                pref.update_selection(rows,"","mod-1",path)
                self.assertEqual(json.loads(path.read_bytes()), {**json.loads(data or b'{}'),"model":"Model 1"})
            for invalid in (b'{"model":"","model":""}',b'[]',b'{',b'{"model":true}'):
                path.write_bytes(invalid)
                with self.assertRaises(ValueError):
                    pref.update_selection(rows,"","mod-1",path)
                self.assertEqual(path.read_bytes(),invalid)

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

    def test_agy_official_aliases_and_favorite_model_pins_keep_honesty_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            ov_path = state_dir / "ov.json"

            def _load() -> dict:
                return json.loads(ov_path.read_text(encoding="utf-8")) if ov_path.is_file() else {}

            def _save(d: dict) -> dict:
                cur = _load()
                for k, v in d.items():
                    if v is None:
                        cur.pop(k, None)
                    else:
                        cur[k] = v
                ov_path.write_text(json.dumps(cur), encoding="utf-8")
                return cur

            with patch.object(mv2, "STATE_DIR", state_dir), \
                 patch.object(mv2, "load_overrides", side_effect=_load), \
                 patch.object(mv2, "save_overrides", side_effect=_save), \
                 patch.object(mv2, "discover_agy_cli_models", return_value={"available": False, "status": "not_installed", "models": [], "fetched_at": None}):
                st = mv2.agy_model_status_v2(state_dir=state_dir)
                alias_ids = [a["raw_id"] for a in st["official_aliases"]]
                self.assertEqual(alias_ids, ["pro", "flash", "flash_lite"])
                self.assertFalse(st["desktop_catalog_verified"])
                self.assertFalse(st["desktop_default_sync"])

                # Selecting official alias 'pro' works cleanly
                sel = mv2.save_agy_selection({"previous": "", "linked": False, "model": "pro"})
                self.assertEqual(sel["model"], "pro")

                # Pin and unpin custom favorite model ID
                pinned = mv2.save_agy_selection({"pin_favorite": "gemini-4-neon-high"})
                self.assertIn("gemini-4-neon-high", pinned["favorites"])
                with self.assertRaises(ValueError):
                    mv2.save_agy_selection({"pin_favorite": "bad model id with spaces"})
                with self.assertRaises(ValueError):
                    mv2.save_agy_selection({"pin_favorite": "sk-1234567890abcdefghijklmnop"})
                with self.assertRaises(ValueError):
                    mv2.save_agy_selection({"previous": "pro", "linked": False, "model": "ghp_1234567890abcdefghijkl"})
                unpinned = mv2.save_agy_selection({"unpin_favorite": "gemini-4-neon-high"})
                self.assertNotIn("gemini-4-neon-high", unpinned["favorites"])


if __name__ == "__main__":
    unittest.main()
