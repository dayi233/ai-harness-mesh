"""Release archive tests. Runs in a source tree, with no PyInstaller requirement."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import package_release as release
from bridge_config import APP_VERSION


class Release(unittest.TestCase):
    def test_release_inventory(self):
        version,groups = release.inventory()
        self.assertEqual(version,APP_VERSION)
        source = set(groups["source"])
        windows = set(groups["windows-x64"])
        self.assertEqual(windows - source,{release.EXE})
        self.assertFalse(any(f.startswith(("build/","dist/")) for f in source))
        self.assertEqual({p.name for p in release.ROOT.glob("*.py")}, {p for p in source if "/" not in p and p.endswith(".py")})
        self.assertEqual({p.name for p in (release.ROOT/"tests").glob("*.py")},
                         {Path(p).name for p in source if p.startswith("tests/") and p.endswith(".py")})
        self.assertFalse(any(p.endswith((".db",".log",".bak",".exe",".zip")) for p in source))
        for name in ("README.md","README_EN.md","LICENSE","ADAPTERS.md","TESTING.md",*release.NOTICES):
            self.assertIn(name,windows)
        for path in ("README.md","README_EN.md","TESTING.md"):
            self.assertIn(version,(release.ROOT/path).read_text(encoding="utf-8"))

    def test_package_is_reproducible_and_link_checked(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"notes.md").write_text("[sample](info.md)")
            (root/"info.md").write_text("demo")
            with patch.object(release,"ROOT",root):
                with self.assertRaisesRegex(ValueError,"missing file"):
                    release.build_archive(root/"candidate.zip",["notes.md"])
                files=["notes.md","info.md"]
                first=release.build_archive(root/"candidate.zip",files)
                self.assertEqual(first,release.build_archive(root/"candidate.zip",files))
                with ZipFile(root/"candidate.zip") as z:
                    self.assertEqual(z.namelist(),["candidate/notes.md","candidate/info.md"])

    @unittest.skipUnless(os.name=="nt", "Windows batch wrappers")
    def test_windows_command_exit_codes(self):
        with TemporaryDirectory() as directory:
            env = dict(os.environ, AI_BRIDGE_PYTHON=sys.executable, AI_BRIDGE_STATE_DIR=directory,
                       AI_BRIDGE_DB=str(Path(directory)/"wrappers.db"))
            for launcher in ("bridge.cmd", "bridge-gui.cmd"):
                for arg, result in (("--help",0),("--mesh-invalid-argument",2)):
                    with self.subTest(launcher=launcher, arg=arg):
                        child = subprocess.run([str(release.ROOT/launcher),arg], cwd=directory,
                                               capture_output=True, env=env, timeout=30,
                                               creationflags=subprocess.CREATE_NO_WINDOW)
                        self.assertEqual(child.returncode, result)

    def test_repository_metadata(self):
        _, groups=release.inventory()
        source=set(groups["source"])
        expected={".gitattributes",".gitignore",".github/workflows/tests.yml",
                  ".github/workflows/packages.yml",".github/ISSUE_TEMPLATE/bug.md",
                  ".github/ISSUE_TEMPLATE/compatibility.md",".github/PULL_REQUEST_TEMPLATE.md"}
        self.assertLessEqual(expected,source)
        self.assertFalse(expected & set(groups["windows-x64"]))
        self.assertTrue((release.ROOT/"LICENSE").read_text(encoding="utf-8").startswith("MIT License"))
        for launcher in ("bridge","start-mesh-console.sh"):
            self.assertTrue((release.ROOT/launcher).read_bytes().startswith(b"#!/usr/bin/env sh\n"))

    def test_fail_missing_and_duplicate(self):
        for names in (["LICENSE","license"],["missing.txt"]):
            with self.assertRaises(ValueError):
                list(release.inputs(names))

    def test_clean_build_env_and_dependency_pins(self):
        import build_exe
        import xml.parsers.expat as expat_mod

        self.assertEqual(build_exe.EXPECTED_PYPDF_VERSION, "7.4.2")
        self.assertEqual(build_exe.EXPECTED_CRYPTOGRAPHY_VERSION, "51.0.1")
        self.assertEqual(build_exe.EXPECTED_WEBSOCKET_VERSION, "1.8.0")
        self.assertEqual(build_exe.MIN_EXPAT_VERSION, (2, 9, 0))
        with patch.dict(os.environ, {"PATH": r"C:\Evil\JDK\bin;" + os.environ.get("PATH", "")}):
            env = build_exe._clean_build_env()
        self.assertNotIn("JDK", env["PATH"])
        self.assertEqual(env["PYTHONUTF8"], "1")
        sanitized = build_exe._sanitize_clean_build_path(env["PATH"])
        self.assertNotIn(str(Path.home()), sanitized)
        with patch.object(expat_mod, "EXPAT_VERSION", "expat_2.7.1"):
            self.assertEqual(build_exe.main([]), 1)
