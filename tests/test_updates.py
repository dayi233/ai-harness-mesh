"""Unit and HTTP integration tests for local version update checks & user preferences."""
from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from zipfile import ZipFile, ZIP_DEFLATED

import bridge_config
import bridge_gui
import mesh_updates
from bridge_bus import BridgeBus


class UpdateLogicTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name)
        self.prev_disable_env = os.environ.pop("AI_BRIDGE_DISABLE_UPDATE_CHECK", None)

    def tearDown(self):
        if self.prev_disable_env is not None:
            os.environ["AI_BRIDGE_DISABLE_UPDATE_CHECK"] = self.prev_disable_env
        else:
            os.environ.pop("AI_BRIDGE_DISABLE_UPDATE_CHECK", None)
        self.tmp.cleanup()

    def test_semver_comparison_and_validation(self):
        self.assertEqual(mesh_updates.parse_semver("v2.0.1"), (2, 0, 1))
        self.assertEqual(mesh_updates.parse_semver("2.10.0"), (2, 10, 0))
        self.assertIsNone(mesh_updates.parse_semver("2.0.1-beta.1"))
        self.assertIsNone(mesh_updates.parse_semver("not-a-version"))
        self.assertTrue(mesh_updates.is_newer_version("2.0.1", "2.0.0"))
        self.assertTrue(mesh_updates.is_newer_version("2.1.0", "2.0.9"))
        self.assertFalse(mesh_updates.is_newer_version("2.0.0", "2.0.0"))
        self.assertFalse(mesh_updates.is_newer_version("1.9.9", "2.0.0"))

    def test_quick_button_strictly_hidden_when_no_newer_version(self):
        # Never checked -> hidden
        st0 = mesh_updates.get_update_status(state_dir=self.state_dir, overrides={}, current_version="2.0.0", now=1000.0)
        self.assertFalse(st0["update_available"])
        self.assertFalse(st0["show_quick_button"])
        self.assertFalse(st0["show_banner"])
        self.assertTrue(st0["should_auto_check"])

        # Same version published -> still strictly hidden
        res = mesh_updates.check_for_updates(
            force=True,
            fetcher=lambda repo: {
                "tag_name": "v2.0.0",
                "name": "v2.0.0",
                "html_url": f"https://github.com/{repo}/releases/tag/v2.0.0",
                "body": "Current release",
                "published_at": "2026-12-25T00:00:00Z",
            },
            state_dir=self.state_dir,
            overrides={},
            current_version="2.0.0",
            now=2000.0,
        )
        self.assertTrue(res["ok"])
        st1 = res["update_status"]
        self.assertFalse(st1["update_available"])
        self.assertFalse(st1["show_quick_button"])
        self.assertFalse(st1["show_banner"])
        # Within 6h TTL, should not auto-check again immediately
        self.assertFalse(st1["should_auto_check"])

    def test_new_version_shows_banner_and_quick_button_with_user_controls(self):
        fake_release = lambda repo: {
            "tag_name": "v2.1.0",
            "name": "AI Harness Mesh v2.1.0",
            "html_url": f"https://github.com/{repo}/releases/tag/v2.1.0",
            "body": "New features and bug fixes.",
            "published_at": "2027-01-10T08:00:00Z",
            "assets": [
                {
                    "name": "ai-harness-mesh-2.1.0-windows-x64.zip",
                    "browser_download_url": f"https://github.com/{repo}/releases/download/v2.1.0/ai-harness-mesh-2.1.0-windows-x64.zip",
                },
                {
                    "name": "SHA256SUMS.txt",
                    "browser_download_url": f"https://github.com/{repo}/releases/download/v2.1.0/SHA256SUMS.txt",
                },
            ],
        }
        now = 10_000.0
        res = mesh_updates.check_for_updates(
            force=True, fetcher=fake_release, state_dir=self.state_dir, overrides={}, current_version="2.0.0", now=now
        )
        self.assertTrue(res["ok"])
        st = res["update_status"]
        self.assertTrue(st["update_available"])
        self.assertEqual(st["latest_version"], "2.1.0")
        self.assertTrue(st["show_quick_button"])
        self.assertTrue(st["show_banner"])
        self.assertTrue(st["windows_zip_url"].endswith("-windows-x64.zip"))
        self.assertTrue(st["sha256_url"].endswith("SHA256SUMS.txt"))

        # button_only: banner hidden, quick button remains visible
        st_btn = mesh_updates.get_update_status(
            state_dir=self.state_dir,
            overrides={"update_notify_mode": "button_only"},
            current_version="2.0.0",
            now=now + 30_000,
        )
        self.assertFalse(st_btn["show_banner"])
        self.assertTrue(st_btn["show_quick_button"])
        self.assertTrue(st_btn["should_auto_check"])

        # Long-term off: no banner, no auto-check, quick button still accessible for known update
        st_off = mesh_updates.get_update_status(
            state_dir=self.state_dir,
            overrides={"update_notify_mode": "off"},
            current_version="2.0.0",
            now=now + 30_000,
        )
        self.assertFalse(st_off["show_banner"])
        self.assertFalse(st_off["should_auto_check"])
        self.assertTrue(st_off["show_quick_button"])

        # Snoozed for 90 days: banner suppressed, quick button remains visible
        st_snz = mesh_updates.get_update_status(
            state_dir=self.state_dir,
            overrides={"update_snooze_until": now + 90 * 86400},
            current_version="2.0.0",
            now=now + 100,
        )
        self.assertTrue(st_snz["snoozed"])
        self.assertFalse(st_snz["show_banner"])
        self.assertTrue(st_snz["show_quick_button"])
        self.assertFalse(st_snz["should_auto_check"])

        # Skipped version 2.1.0: hides BOTH banner and quick button for 2.1.0
        st_skip = mesh_updates.get_update_status(
            state_dir=self.state_dir,
            overrides={"update_skipped_version": "2.1.0"},
            current_version="2.0.0",
            now=now + 100,
        )
        self.assertTrue(st_skip["skipped"])
        self.assertFalse(st_skip["show_banner"])
        self.assertFalse(st_skip["show_quick_button"])

        # Newer version 2.1.1 overrides prior 2.1.0 skip
        mesh_updates.check_for_updates(
            force=True,
            fetcher=lambda repo: {
                "tag_name": "v2.1.1",
                "html_url": f"https://github.com/{repo}/releases/tag/v2.1.1",
            },
            state_dir=self.state_dir,
            overrides={"update_skipped_version": "2.1.0"},
            current_version="2.0.0",
            now=now + 200,
        )
        st_newer = mesh_updates.get_update_status(
            state_dir=self.state_dir,
            overrides={"update_skipped_version": "2.1.0"},
            current_version="2.0.0",
            now=now + 200,
        )
        self.assertFalse(st_newer["skipped"])
        self.assertTrue(st_newer["show_quick_button"])
        self.assertTrue(st_newer["show_banner"])

    def test_rejects_untrusted_release_urls_and_prereleases(self):
        # Untrusted phishing html_url & asset URLs must be stripped/replaced with canonical GitHub URL
        res = mesh_updates.check_for_updates(
            force=True,
            fetcher=lambda repo: {
                "tag_name": "v2.2.0",
                "html_url": "https://evil.example.com/phish",
                "assets": [
                    {
                        "name": "ai-harness-mesh-2.2.0-windows-x64.zip",
                        "browser_download_url": "javascript:alert(1)",
                    },
                    {
                        "name": "SHA256SUMS.txt",
                        "browser_download_url": "https://evil.example.com/SHA256SUMS.txt",
                    },
                ],
            },
            state_dir=self.state_dir,
            overrides={},
            current_version="2.0.0",
            now=5000.0,
        )
        st = res["update_status"]
        self.assertEqual(st["release_url"], f"https://github.com/{mesh_updates.DEFAULT_UPDATE_REPO}/releases/tag/v2.2.0")
        self.assertEqual(st["windows_zip_url"], "")
        self.assertEqual(st["sha256_url"], "")

        # Prereleases are ignored
        res_pre = mesh_updates.check_for_updates(
            force=True,
            fetcher=lambda repo: {"tag_name": "v2.3.0", "prerelease": True},
            state_dir=self.state_dir,
            overrides={},
            current_version="2.0.0",
            now=6000.0,
        )
        self.assertTrue(res_pre["ok"])
        self.assertFalse(res_pre["update_status"]["update_available"])

    def test_repo_slug_validation_blocks_injection(self):
        self.assertEqual(mesh_updates.validate_repo_slug("dayi233/ai-harness-mesh"), "dayi233/ai-harness-mesh")
        for bad in ("../etc/passwd", "a/b/c", "https://evil.com/a/b", "owner/repo?x=1", "owner/repo#frag"):
            with self.assertRaises(ValueError):
                mesh_updates.validate_repo_slug(bad)

    def test_offline_error_graceful_fallback(self):
        def boom(_repo):
            raise OSError("network unreachable")

        res = mesh_updates.check_for_updates(
            force=True, fetcher=boom, state_dir=self.state_dir, overrides={}, current_version="2.0.0", now=7000.0
        )
        self.assertFalse(res["ok"])
        self.assertIn("无法连接更新源", res["error"])
        self.assertFalse(res["update_status"]["show_quick_button"])


def _ed_encode_point(pt) -> bytes:
    x, y, z, _t = pt
    zi = pow(z, mesh_updates._ED_P - 2, mesh_updates._ED_P)
    x = (x * zi) % mesh_updates._ED_P
    y = (y * zi) % mesh_updates._ED_P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _pure_ed25519_sign(seed: bytes, message: bytes):
    """RFC 8032 pure-Python Ed25519 signer for zero-dependency CI test runs."""
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    pub = _ed_encode_point(mesh_updates._ed_scalarmult(mesh_updates._ED_B, a))
    r = int.from_bytes(hashlib.sha512(h[32:] + message).digest(), "little") % mesh_updates._ED_L
    r_enc = _ed_encode_point(mesh_updates._ed_scalarmult(mesh_updates._ED_B, r))
    k = int.from_bytes(hashlib.sha512(r_enc + pub + message).digest(), "little") % mesh_updates._ED_L
    s = (r + k * a) % mesh_updates._ED_L
    sig = r_enc + s.to_bytes(32, "little")
    sig_text = f"# AI Harness Mesh Ed25519 Release Signature\ned25519:{base64.b64encode(sig).decode('ascii')}\n"
    pub_b64 = base64.b64encode(pub).decode("ascii")
    return sig_text, pub_b64


def _build_fake_release_zip(version: str, exe_bytes: bytes, *, extra_entry=None, plugin_version: str = "") -> bytes:
    buf = io.BytesIO()
    prefix = f"ai-harness-mesh-{version}-windows-x64/"
    pver = plugin_version or version
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as zf:
        zf.writestr(prefix + "AI-Harness-Mesh.exe", exe_bytes)
        zf.writestr(prefix + "dsh-plugin-harness-bridge/package.json", json.dumps({"name": "dsh-plugin-harness-bridge", "version": pver}))
        zf.writestr(prefix + "dsh-plugin-harness-bridge/lib/index.js", "// plugin v" + pver)
        if extra_entry:
            zf.writestr(extra_entry[0], extra_entry[1])
    return buf.getvalue()


class UpdateSigningAndHotSwapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.prev_disable_env = os.environ.pop("AI_BRIDGE_DISABLE_UPDATE_CHECK", None)
        mesh_updates._LAST_FORCED_CHECK_MONOTONIC = 0.0
        mesh_updates._set_stage_progress(state="idle", version="", percent=0, bytes_downloaded=0, bytes_total=0, message="", error="")

    def tearDown(self):
        mesh_updates._set_stage_progress(state="idle", version="", percent=0, bytes_downloaded=0, bytes_total=0, message="", error="")
        if self.prev_disable_env is not None:
            os.environ["AI_BRIDGE_DISABLE_UPDATE_CHECK"] = self.prev_disable_env
        else:
            os.environ.pop("AI_BRIDGE_DISABLE_UPDATE_CHECK", None)
        self.tmp.cleanup()

    def test_ed25519_rfc8032_vectors_both_crypto_and_pure_python(self):
        # Official RFC 8032 Section 7.1 TEST 1 (empty message)
        pub1 = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        sig1 = bytes.fromhex(
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
            "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
        )
        self.assertTrue(mesh_updates.verify_ed25519_signature(pub1, b"", sig1))
        self.assertTrue(mesh_updates._ed25519_verify_pure(pub1, b"", sig1))
        self.assertFalse(mesh_updates._ed25519_verify_pure(pub1, b"x", sig1))

        # Official RFC 8032 Section 7.1 TEST 2 (1-byte message 0x72)
        pub2 = bytes.fromhex("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
        sig2 = bytes.fromhex(
            "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
            "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
        )
        self.assertTrue(mesh_updates.verify_ed25519_signature(pub2, b"\x72", sig2))
        self.assertTrue(mesh_updates._ed25519_verify_pure(pub2, b"\x72", sig2))
        bad_sig = bytearray(sig2)
        bad_sig[0] ^= 0x01
        self.assertFalse(mesh_updates.verify_ed25519_signature(pub2, b"\x72", bytes(bad_sig)))
        self.assertFalse(mesh_updates._ed25519_verify_pure(pub2, b"\x72", bytes(bad_sig)))

        # Small-order identity public key & zero S must be rejected in both verifiers
        ident_pub = b"\x01" + b"\x00" * 31
        ident_sig = (b"\x01" + b"\x00" * 31) + (b"\x00" * 32)
        self.assertFalse(mesh_updates.verify_ed25519_signature(ident_pub, b"anything", ident_sig))
        self.assertFalse(mesh_updates._ed25519_verify_pure(ident_pub, b"anything", ident_sig))

    def test_stage_and_windows_swap_end_to_end_with_ed25519(self):
        seed = hashlib.sha256(b"mesh-test-key-seed-1").digest()
        new_exe = b"MZ-SIMULATED-NEW-BINARY-v2.1.0-PAYLOAD" * 8
        zip_bytes = _build_fake_release_zip("2.1.0", new_exe)
        zip_sha = hashlib.sha256(zip_bytes).hexdigest()
        sums_bytes = f"{zip_sha}  ai-harness-mesh-2.1.0-windows-x64.zip\n".encode("ascii")
        sig_text, pub_b64 = _pure_ed25519_sign(seed, sums_bytes)
        sig_bytes = sig_text.encode("ascii")

        repo = mesh_updates.DEFAULT_UPDATE_REPO
        base_dl = f"https://github.com/{repo}/releases/download/v2.1.0"
        mesh_updates.check_for_updates(
            force=True,
            fetcher=lambda r: {
                "tag_name": "v2.1.0",
                "html_url": f"https://github.com/{r}/releases/tag/v2.1.0",
                "assets": [
                    {"name": "ai-harness-mesh-2.1.0-windows-x64.zip", "browser_download_url": f"{base_dl}/ai-harness-mesh-2.1.0-windows-x64.zip"},
                    {"name": "SHA256SUMS.txt", "browser_download_url": f"{base_dl}/SHA256SUMS.txt"},
                    {"name": "SHA256SUMS.txt.sig", "browser_download_url": f"{base_dl}/SHA256SUMS.txt.sig"},
                ],
            },
            state_dir=self.state_dir,
            overrides={},
            current_version="2.0.0",
        )

        url_map = {
            f"{base_dl}/SHA256SUMS.txt": sums_bytes,
            f"{base_dl}/SHA256SUMS.txt.sig": sig_bytes,
            f"{base_dl}/ai-harness-mesh-2.1.0-windows-x64.zip": zip_bytes,
        }
        res = mesh_updates.stage_update_sync(
            state_dir=self.state_dir,
            overrides={},
            current_version="2.0.0",
            downloader=lambda u, _r, _m, _cb: url_map[u],
            public_key_b64=pub_b64,
            allow_non_frozen=True,
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["update_status"]["restart_ready"])
        self.assertEqual(res["update_status"]["staged_version"], "2.1.0")

        # Prepare disposable app_root + DB and verify apply plan + real PowerShell swap on Windows
        app_root = Path(self.tmp.name) / "install"
        (app_root / "dsh-plugin-harness-bridge" / "lib").mkdir(parents=True, exist_ok=True)
        old_exe = b"MZ-OLD-BINARY-v2.0.0" * 4
        (app_root / "AI-Harness-Mesh.exe").write_bytes(old_exe)
        (app_root / "dsh-plugin-harness-bridge" / "package.json").write_text('{"version":"2.0.0"}', encoding="utf-8")
        (app_root / "dsh-plugin-harness-bridge" / "lib" / "index.js").write_text("// old", encoding="utf-8")
        db_file = self.state_dir / "bridge.db"
        BridgeBus(db_path=db_file)

        restart_called = []
        apply_res = mesh_updates.apply_staged_update(
            state_dir=self.state_dir,
            app_root=app_root,
            db_path=db_file,
            current_version="2.0.0",
            on_restart_requested=lambda: restart_called.append(True),
            spawn_helper=False,
            relaunch=False,
            allow_non_frozen=True,
            public_key_b64=pub_b64,
        )
        self.assertTrue(apply_res["ok"])
        self.assertEqual(restart_called, [True])
        self.assertTrue(Path(apply_res["backup_db"]).is_file())

        if os.name == "nt":
            plan_path = Path(apply_res["plan_path"])
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            plan["old_pid"] = 999999  # already exited PID for immediate test execution
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            ps = bridge_config.system_exe("powershell.exe")
            proc = subprocess.run(
                [ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", apply_res["script_path"], "-PlanPath", str(plan_path)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual((app_root / "AI-Harness-Mesh.exe").read_bytes(), new_exe)
            self.assertEqual(json.loads((app_root / "dsh-plugin-harness-bridge" / "package.json").read_text(encoding="utf-8"))["version"], "2.1.0")
            self.assertEqual((Path(plan["backup_dir"]) / "AI-Harness-Mesh.exe").read_bytes(), old_exe)
            self.assertFalse(Path(plan["staged_manifest"]).exists())

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell swap helper test")
    def test_windows_real_spawn_helper_executes_swap_after_child_exit(self):
        seed = hashlib.sha256(b"mesh-test-key-seed-real-spawn").digest()
        new_exe = b"MZ-SIMULATED-NEW-BINARY-v2.1.0-REAL-SPAWN" * 8
        zip_bytes = _build_fake_release_zip("2.1.0", new_exe)
        zip_sha = hashlib.sha256(zip_bytes).hexdigest()
        sums_bytes = f"{zip_sha}  ai-harness-mesh-2.1.0-windows-x64.zip\n".encode("ascii")
        sig_text, pub_b64 = _pure_ed25519_sign(seed, sums_bytes)
        sig_bytes = sig_text.encode("ascii")

        repo = mesh_updates.DEFAULT_UPDATE_REPO
        base_dl = f"https://github.com/{repo}/releases/download/v2.1.0"
        mesh_updates.check_for_updates(
            force=True,
            fetcher=lambda r: {
                "tag_name": "v2.1.0",
                "html_url": f"https://github.com/{r}/releases/tag/v2.1.0",
                "assets": [
                    {"name": "ai-harness-mesh-2.1.0-windows-x64.zip", "browser_download_url": f"{base_dl}/ai-harness-mesh-2.1.0-windows-x64.zip"},
                    {"name": "SHA256SUMS.txt", "browser_download_url": f"{base_dl}/SHA256SUMS.txt"},
                    {"name": "SHA256SUMS.txt.sig", "browser_download_url": f"{base_dl}/SHA256SUMS.txt.sig"},
                ],
            },
            state_dir=self.state_dir,
            overrides={},
            current_version="2.0.0",
        )
        url_map = {
            f"{base_dl}/SHA256SUMS.txt": sums_bytes,
            f"{base_dl}/SHA256SUMS.txt.sig": sig_bytes,
            f"{base_dl}/ai-harness-mesh-2.1.0-windows-x64.zip": zip_bytes,
        }
        mesh_updates.stage_update_sync(
            state_dir=self.state_dir,
            overrides={},
            current_version="2.0.0",
            downloader=lambda u, _r, _m, _cb: url_map[u],
            public_key_b64=pub_b64,
            allow_non_frozen=True,
        )

        app_root = Path(self.tmp.name) / "install_spawn"
        (app_root / "dsh-plugin-harness-bridge" / "lib").mkdir(parents=True, exist_ok=True)
        old_exe = b"MZ-OLD-BINARY-v2.0.0" * 4
        (app_root / "AI-Harness-Mesh.exe").write_bytes(old_exe)
        (app_root / "dsh-plugin-harness-bridge" / "package.json").write_text('{"version":"2.0.0"}', encoding="utf-8")
        (app_root / "dsh-plugin-harness-bridge" / "lib" / "index.js").write_text("// old", encoding="utf-8")
        db_file = self.state_dir / "bridge.db"
        BridgeBus(db_path=db_file)

        # Spawn a real short-lived child process to test autonomous helper execution after exit.
        dummy = subprocess.Popen(
            [os.sys.executable, "-c", "import time; time.sleep(0.8)"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            pyi_poison = {
                "_PYI_PARENT_PROCESS_LEVEL": "1",
                "_PYI_APPLICATION_HOME_DIR": str(Path(self.tmp.name) / "dead_mei"),
                "_PYI_ARCHIVE_FILE": str(app_root / "AI-Harness-Mesh.exe"),
                "_MEIPASS": str(Path(self.tmp.name) / "dead_mei"),
                "_MEIPASS2": str(Path(self.tmp.name) / "dead_mei"),
            }
            captured_envs = []
            real_popen = subprocess.Popen

            def _capturing_popen(*pargs, **pkwargs):
                captured_envs.append(dict(pkwargs.get("env") or {}))
                return real_popen(*pargs, **pkwargs)

            with mock.patch.dict(os.environ, pyi_poison), mock.patch(
                "os.getpid", return_value=dummy.pid
            ), mock.patch.object(
                mesh_updates, "_current_process_start_utc_ticks", return_value=0
            ), mock.patch.object(
                mesh_updates.subprocess, "Popen", side_effect=_capturing_popen
            ):
                apply_res = mesh_updates.apply_staged_update(
                    state_dir=self.state_dir,
                    app_root=app_root,
                    db_path=db_file,
                    current_version="2.0.0",
                    spawn_helper=True,
                    relaunch=False,
                    allow_non_frozen=True,
                    public_key_b64=pub_b64,
                )
            self.assertEqual(len(captured_envs), 1)
            for forbidden in pyi_poison:
                self.assertNotIn(forbidden, captured_envs[0])
            script_text = Path(apply_res["script_path"]).read_text(encoding="utf-8")
            self.assertIn("Clear-PyInstallerEnv", script_text)
            self.assertTrue(apply_res["ok"])
            self.assertEqual(dummy.wait(timeout=10), 0)
        finally:
            if dummy.poll() is None:
                dummy.kill()
                dummy.wait(timeout=5)

        log_path = self.state_dir / "updates" / "apply-update.log"
        staged_manifest = mesh_updates._staged_manifest_path(self.state_dir)
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if (
                not staged_manifest.exists()
                and not Path(apply_res["plan_path"]).exists()
                and not Path(apply_res["script_path"]).exists()
                and (app_root / "AI-Harness-Mesh.exe").read_bytes() == new_exe
            ):
                break
            time.sleep(0.25)

        log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
        self.assertEqual((app_root / "AI-Harness-Mesh.exe").read_bytes(), new_exe, log_text)
        self.assertEqual(
            json.loads((app_root / "dsh-plugin-harness-bridge" / "package.json").read_text(encoding="utf-8"))["version"],
            "2.1.0",
        )
        self.assertFalse(staged_manifest.exists())
        self.assertIn("Swap & relaunch complete", log_text)
        backups = list((self.state_dir / "updates").glob("backup-v2.0.0-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "AI-Harness-Mesh.exe").read_bytes(), old_exe)

    def test_rejects_bad_signature_bad_hash_zipslip_and_disk_tamper(self):
        seed = hashlib.sha256(b"mesh-test-key-seed-2").digest()
        other_seed = hashlib.sha256(b"mesh-test-key-seed-other").digest()

        zip_bytes = _build_fake_release_zip("2.1.0", b"MZ-VALID-EXE-CONTENT-123456")
        zip_sha = hashlib.sha256(zip_bytes).hexdigest()
        sums_bytes = f"{zip_sha}  ai-harness-mesh-2.1.0-windows-x64.zip\n".encode("ascii")
        valid_sig, pub_b64 = _pure_ed25519_sign(seed, sums_bytes)
        wrong_key_sig, _ = _pure_ed25519_sign(other_seed, sums_bytes)

        repo = mesh_updates.DEFAULT_UPDATE_REPO
        base_dl = f"https://github.com/{repo}/releases/download/v2.1.0"
        mesh_updates.check_for_updates(
            force=True,
            fetcher=lambda r: {
                "tag_name": "v2.1.0",
                "html_url": f"https://github.com/{r}/releases/tag/v2.1.0",
                "assets": [
                    {"name": "ai-harness-mesh-2.1.0-windows-x64.zip", "browser_download_url": f"{base_dl}/ai-harness-mesh-2.1.0-windows-x64.zip"},
                    {"name": "SHA256SUMS.txt", "browser_download_url": f"{base_dl}/SHA256SUMS.txt"},
                    {"name": "SHA256SUMS.txt.sig", "browser_download_url": f"{base_dl}/SHA256SUMS.txt.sig"},
                ],
            },
            state_dir=self.state_dir,
            overrides={},
            current_version="2.0.0",
        )

        # 1. Wrong signing key rejected before ZIP download
        zip_called = []
        def dl_wrong_sig(u, _r, _m, _cb):
            if u.endswith(".zip"):
                zip_called.append(u)
            return sums_bytes if u.endswith("SHA256SUMS.txt") else wrong_key_sig.encode("ascii")

        with self.assertRaisesRegex(ValueError, "Ed25519"):
            mesh_updates.stage_update_sync(
                state_dir=self.state_dir, overrides={}, current_version="2.0.0",
                downloader=dl_wrong_sig, public_key_b64=pub_b64, allow_non_frozen=True,
            )
        self.assertEqual(zip_called, [])

        # 2. Tampered ZIP bytes rejected by SHA-256 check
        bad_zip_map = {
            f"{base_dl}/SHA256SUMS.txt": sums_bytes,
            f"{base_dl}/SHA256SUMS.txt.sig": valid_sig.encode("ascii"),
            f"{base_dl}/ai-harness-mesh-2.1.0-windows-x64.zip": zip_bytes + b"TAMPER",
        }
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            mesh_updates.stage_update_sync(
                state_dir=self.state_dir, overrides={}, current_version="2.0.0",
                downloader=lambda u, _r, _m, _cb: bad_zip_map[u], public_key_b64=pub_b64, allow_non_frozen=True,
            )

        # 3. ZipSlip entry inside even a signed ZIP is rejected
        slip_zip = _build_fake_release_zip("2.1.0", b"MZ-VALID-EXE-CONTENT-123456", extra_entry=("../escape.txt", b"bad"))
        slip_sums = f"{hashlib.sha256(slip_zip).hexdigest()}  ai-harness-mesh-2.1.0-windows-x64.zip\n".encode("ascii")
        slip_sig, _ = _pure_ed25519_sign(seed, slip_sums)
        slip_map = {
            f"{base_dl}/SHA256SUMS.txt": slip_sums,
            f"{base_dl}/SHA256SUMS.txt.sig": slip_sig.encode("ascii"),
            f"{base_dl}/ai-harness-mesh-2.1.0-windows-x64.zip": slip_zip,
        }
        with self.assertRaisesRegex(ValueError, "非法路径"):
            mesh_updates.stage_update_sync(
                state_dir=self.state_dir, overrides={}, current_version="2.0.0",
                downloader=lambda u, _r, _m, _cb: slip_map[u], public_key_b64=pub_b64, allow_non_frozen=True,
            )

        # 4. Non-EXE plugin tampering & unexpected extra file after staging are caught at apply time
        good_map = {
            f"{base_dl}/SHA256SUMS.txt": sums_bytes,
            f"{base_dl}/SHA256SUMS.txt.sig": valid_sig.encode("ascii"),
            f"{base_dl}/ai-harness-mesh-2.1.0-windows-x64.zip": zip_bytes,
        }
        res = mesh_updates.stage_update_sync(
            state_dir=self.state_dir, overrides={}, current_version="2.0.0",
            downloader=lambda u, _r, _m, _cb: good_map[u], public_key_b64=pub_b64, allow_non_frozen=True,
        )
        # AI-Harness-Mesh.exe must be ordered last for safe swap
        self.assertEqual(res["staged"]["files"][-1], "AI-Harness-Mesh.exe")
        app_root = Path(self.tmp.name) / "install_tamper"
        app_root.mkdir(parents=True, exist_ok=True)
        plugin_js = Path(res["staged"]["payload_dir"]) / "dsh-plugin-harness-bridge" / "lib" / "index.js"
        orig_js = plugin_js.read_bytes()
        plugin_js.write_bytes(b"// MALICIOUS INJECTED JS")
        with self.assertRaisesRegex(ValueError, "哈希发生变化"):
            mesh_updates.apply_staged_update(
                state_dir=self.state_dir, app_root=app_root, current_version="2.0.0",
                spawn_helper=False, relaunch=False, allow_non_frozen=True, public_key_b64=pub_b64,
            )
        plugin_js.write_bytes(orig_js)
        extra_file = Path(res["staged"]["payload_dir"]) / "injected.dll"
        extra_file.write_bytes(b"EVIL")
        with self.assertRaisesRegex(ValueError, "文件清单发生变化"):
            mesh_updates.apply_staged_update(
                state_dir=self.state_dir, app_root=app_root, current_version="2.0.0",
                spawn_helper=False, relaunch=False, allow_non_frozen=True, public_key_b64=pub_b64,
            )
        extra_file.unlink()

        # 4b. B2 independent proof-bundle verification across restart & proof tampering/deletion
        reloaded = mesh_updates._load_valid_staged(
            state_dir=self.state_dir, current_version="2.0.0", public_key_b64=pub_b64
        )
        self.assertIsNotNone(reloaded)
        # Tampering staged.json file_hashes alone cannot forge file inventory against signed proof ZIP
        manifest_path = mesh_updates._staged_manifest_path(self.state_dir)
        orig_manifest_bytes = manifest_path.read_bytes()
        tampered_manifest = json.loads(orig_manifest_bytes.decode("utf-8"))
        tampered_manifest["file_hashes"]["AI-Harness-Mesh.exe"] = "0" * 64
        manifest_path.write_text(json.dumps(tampered_manifest), encoding="utf-8")
        # Real proof ZIP overrides staged.json; replacing payload with matching fake hash fails against proof ZIP
        proof_dir = Path(res["staged"]["proof_dir"])
        sums_file = proof_dir / "SHA256SUMS.txt"
        orig_sums = sums_file.read_bytes()
        sums_file.write_bytes(b"0" * 64 + b"  ai-harness-mesh-2.1.0-windows-x64.zip\n")
        self.assertIsNone(
            mesh_updates._load_valid_staged(state_dir=self.state_dir, current_version="2.0.0", public_key_b64=pub_b64)
        )
        with self.assertRaisesRegex(ValueError, "签名重验失败"):
            mesh_updates.apply_staged_update(
                state_dir=self.state_dir, app_root=app_root, current_version="2.0.0",
                spawn_helper=False, relaunch=False, allow_non_frozen=True, public_key_b64=pub_b64,
            )
        sums_file.unlink()
        with self.assertRaisesRegex(ValueError, "证明文件不完整"):
            mesh_updates.apply_staged_update(
                state_dir=self.state_dir, app_root=app_root, current_version="2.0.0",
                spawn_helper=False, relaunch=False, allow_non_frozen=True, public_key_b64=pub_b64,
            )
        sums_file.write_bytes(orig_sums)
        manifest_path.write_bytes(orig_manifest_bytes)

        # 5. Backslash & percent-encoded traversal URLs rejected
        self.assertEqual(
            mesh_updates.validate_github_release_url(
                f"https://github.com/{repo}/releases/\\..\\..\\evil/repo", repo
            ),
            "",
        )
        self.assertEqual(
            mesh_updates.validate_github_release_url(
                f"https://github.com/{repo}/releases/%2e%2e/evil", repo
            ),
            "",
        )


class _StubWorker:
    enabled = False
    def set_enabled(self, v): self.enabled = bool(v); return self.enabled
    def request_reconnect(self): pass
    def shutdown(self): pass


class UpdateHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name)
        self.prev_disable_env = os.environ.pop("AI_BRIDGE_DISABLE_UPDATE_CHECK", None)
        mesh_updates._LAST_FORCED_CHECK_MONOTONIC = 0.0
        mesh_updates._set_stage_progress(state="idle", version="", percent=0, bytes_downloaded=0, bytes_total=0, message="", error="")
        self.bus = BridgeBus(db_path=self.state_dir / "bridge.db")
        self.orig_state = bridge_config.STATE_DIR
        self.orig_cfg = bridge_config.CONFIG_FILE
        self.orig_upd_state = mesh_updates.STATE_DIR
        bridge_config.STATE_DIR = self.state_dir
        bridge_config.CONFIG_FILE = self.state_dir / "config.json"
        mesh_updates.STATE_DIR = self.state_dir

        self.prev_bus = getattr(bridge_gui.BridgeGUIHandler, "bus", None)
        self.prev_codex = getattr(bridge_gui.BridgeGUIHandler, "codex_worker", None)
        self.prev_cli = getattr(bridge_gui.BridgeGUIHandler, "cli_worker", None)
        bridge_gui.BridgeGUIHandler.bus = self.bus
        bridge_gui.BridgeGUIHandler.codex_worker = _StubWorker()
        bridge_gui.BridgeGUIHandler.cli_worker = _StubWorker()
        self.token = bridge_gui.BridgeGUIHandler.browser_token

        self.server = bridge_gui.MeshHTTPServer(("127.0.0.1", 0), bridge_gui.BridgeGUIHandler)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        mesh_updates._LAST_FORCED_CHECK_MONOTONIC = 0.0
        mesh_updates._set_stage_progress(state="idle", version="", percent=0, bytes_downloaded=0, bytes_total=0, message="", error="")
        bridge_gui.BridgeGUIHandler.bus = self.prev_bus
        bridge_gui.BridgeGUIHandler.codex_worker = self.prev_codex
        bridge_gui.BridgeGUIHandler.cli_worker = self.prev_cli
        bridge_config.STATE_DIR = self.orig_state
        bridge_config.CONFIG_FILE = self.orig_cfg
        mesh_updates.STATE_DIR = self.orig_upd_state
        if self.prev_disable_env is not None:
            os.environ["AI_BRIDGE_DISABLE_UPDATE_CHECK"] = self.prev_disable_env
        else:
            os.environ.pop("AI_BRIDGE_DISABLE_UPDATE_CHECK", None)
        self.tmp.cleanup()

    def _req(self, method: str, path: str, body=None, auth: bool = True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Host": f"127.0.0.1:{self.port}"}
        if auth:
            headers["X-Mesh-Session"] = self.token
        raw = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(raw))
        conn.request(method, path, body=raw, headers=headers)
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8"))
        conn.close()
        return resp.status, data

    def test_update_endpoints_require_auth_and_persist_preferences(self):
        code_unauth, _ = self._req("POST", "/api/updates/preferences", {"notify_mode": "off"}, auth=False)
        self.assertEqual(code_unauth, 401)

        # Initial overview contains update_status with hidden quick button (zero network I/O)
        code, ov = self._req("GET", "/api/overview")
        self.assertEqual(code, 200)
        self.assertIn("update_status", ov)
        self.assertFalse(ov["update_status"]["show_quick_button"])

        # Trigger mocked update check discovering 2.1.0
        with mock.patch.object(
            mesh_updates,
            "_default_fetcher",
            return_value={
                "tag_name": "v2.1.0",
                "name": "v2.1.0",
                "html_url": f"https://github.com/{mesh_updates.DEFAULT_UPDATE_REPO}/releases/tag/v2.1.0",
                "body": "Release highlights",
            },
        ):
            code, chk = self._req("POST", "/api/updates/check", {"force": True})
            self.assertEqual(code, 200)
            self.assertTrue(chk["ok"])
            self.assertTrue(chk["update_status"]["show_quick_button"])
            self.assertTrue(chk["update_status"]["show_banner"])

        # Switch to button_only -> banner off, quick button stays on
        code, pref = self._req("POST", "/api/updates/preferences", {"notify_mode": "button_only"})
        self.assertEqual(code, 200)
        self.assertFalse(pref["update_status"]["show_banner"])
        self.assertTrue(pref["update_status"]["show_quick_button"])

        # Snooze 30 days & skip 2.1.0
        code, pref2 = self._req("POST", "/api/updates/preferences", {"snooze_days": 30, "skip_version": "2.1.0"})
        self.assertEqual(code, 200)
        self.assertTrue(pref2["update_status"]["snoozed"])
        self.assertTrue(pref2["update_status"]["skipped"])
        self.assertFalse(pref2["update_status"]["show_quick_button"])

        # Invalid snooze duration & update_repo override rejected over HTTP
        code_bad, _ = self._req("POST", "/api/updates/preferences", {"snooze_days": 9999})
        self.assertEqual(code_bad, 400)
        code_repo, _ = self._req("POST", "/api/updates/preferences", {"update_repo": "evil/mesh"})
        self.assertEqual(code_repo, 400)

        # Stage & apply endpoints require auth and reject non-frozen source runs cleanly
        code_stage_unauth, _ = self._req("POST", "/api/updates/stage", {}, auth=False)
        self.assertEqual(code_stage_unauth, 401)
        code_apply_unauth, _ = self._req("POST", "/api/updates/apply", {}, auth=False)
        self.assertEqual(code_apply_unauth, 401)
        code_stage_src, stage_data = self._req("POST", "/api/updates/stage", {})
        self.assertEqual(code_stage_src, 400)
        self.assertIn("源码", stage_data["error"])

    def test_http_async_stage_concurrent_and_retry_on_error(self):
        seed = hashlib.sha256(b"mesh-test-key-seed-http-async").digest()
        zip_bytes = _build_fake_release_zip("2.1.0", b"MZ-HTTP-ASYNC-STAGE-210" * 4)
        zip_sha = hashlib.sha256(zip_bytes).hexdigest()
        sums_bytes = f"{zip_sha}  ai-harness-mesh-2.1.0-windows-x64.zip\n".encode("ascii")
        sig_text, pub_b64 = _pure_ed25519_sign(seed, sums_bytes)
        sig_bytes = sig_text.encode("ascii")

        repo = mesh_updates.DEFAULT_UPDATE_REPO
        base_dl = f"https://github.com/{repo}/releases/download/v2.1.0"
        entered_worker = threading.Event()
        release_worker = threading.Event()
        worker_calls = []

        def fake_bytes(url, _r, _m, _cb):
            worker_calls.append(url)
            if len(worker_calls) == 1:
                entered_worker.set()
                release_worker.wait(timeout=5.0)
                raise OSError("simulated transient failure")
            if url.endswith("SHA256SUMS.txt"):
                return sums_bytes
            if url.endswith("SHA256SUMS.txt.sig"):
                return sig_bytes
            raise AssertionError(f"Unexpected URL: {url}")

        def fake_dl_file(url, _r, dest_path: Path, _m, on_progress=None):
            self.assertEqual(url, f"{base_dl}/ai-harness-mesh-2.1.0-windows-x64.zip")
            fd = os.open(dest_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(zip_bytes)
            if on_progress:
                on_progress(len(zip_bytes), len(zip_bytes))
            return zip_sha, len(zip_bytes)

        orig_verify = mesh_updates.verify_sha256sums_signature

        def verify_with_test_pub(sums_b: bytes, sig_b: bytes, *, public_key_b64: str = mesh_updates.TRUSTED_RELEASE_PUBLIC_KEY_B64) -> bool:
            return orig_verify(sums_b, sig_b, public_key_b64=pub_b64)

        with mock.patch.object(mesh_updates, "verify_sha256sums_signature", side_effect=verify_with_test_pub), mock.patch.object(
            mesh_updates, "_can_hot_update_runtime", return_value=True
        ), mock.patch.object(
            mesh_updates,
            "_default_fetcher",
            return_value={
                "tag_name": "v2.1.0",
                "name": "v2.1.0",
                "html_url": f"https://github.com/{repo}/releases/tag/v2.1.0",
                "assets": [
                    {"name": "ai-harness-mesh-2.1.0-windows-x64.zip", "browser_download_url": f"{base_dl}/ai-harness-mesh-2.1.0-windows-x64.zip"},
                    {"name": "SHA256SUMS.txt", "browser_download_url": f"{base_dl}/SHA256SUMS.txt"},
                    {"name": "SHA256SUMS.txt.sig", "browser_download_url": f"{base_dl}/SHA256SUMS.txt.sig"},
                ],
            },
        ), mock.patch.object(mesh_updates, "_default_download_bytes", side_effect=fake_bytes), mock.patch.object(
            mesh_updates, "_default_download_to_file", side_effect=fake_dl_file
        ):
            code, chk = self._req("POST", "/api/updates/check", {"force": True})
            self.assertEqual(code, 200)
            self.assertTrue(chk["update_status"]["can_stage_now"])

            # First POST /api/updates/stage must return immediately without _STAGE_LOCK self-deadlock
            code1, res1 = self._req("POST", "/api/updates/stage", {})
            self.assertEqual(code1, 200)
            self.assertTrue(res1["ok"])
            self.assertTrue(res1.get("started"))
            self.assertTrue(entered_worker.wait(timeout=3.0))

            # Concurrent duplicate click while downloading must return already_running without second worker
            code_dup, res_dup = self._req("POST", "/api/updates/stage", {})
            self.assertEqual(code_dup, 200)
            self.assertTrue(res_dup["ok"])
            self.assertTrue(res_dup.get("already_running"))
            self.assertEqual(len(worker_calls), 1)

            # Let first attempt fail and verify error state is observable and retryable
            release_worker.set()
            err_state = ""
            for _ in range(40):
                _, ov_err = self._req("GET", "/api/overview")
                err_state = ov_err["update_status"]["install_state"]["state"]
                if err_state == "error":
                    break
                time.sleep(0.1)
            self.assertEqual(err_state, "error")

            # Retry POST /api/updates/stage -> completes verification and marks restart_ready
            code2, res2 = self._req("POST", "/api/updates/stage", {})
            self.assertEqual(code2, 200)
            self.assertTrue(res2.get("started"))
            ready = False
            for _ in range(50):
                _, ov_ok = self._req("GET", "/api/overview")
                ust = ov_ok["update_status"]
                if ust.get("restart_ready") and ust.get("staged_version") == "2.1.0":
                    ready = True
                    break
                time.sleep(0.1)
            self.assertTrue(ready)


if __name__ == "__main__":
    unittest.main()
