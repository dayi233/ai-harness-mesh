"""Build public archives from a fixed inventory. No user profiles or git checkout required."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parent
EXE = "AI-Harness-Mesh.exe"
PLUGIN = ("dsh-plugin-harness-bridge/package.json", "dsh-plugin-harness-bridge/lib/index.js")
NOTICES = ("licenses/Python.txt", "licenses/PyInstaller.txt", "licenses/websocket-client.txt",
           "licenses/Tcl-Tk.txt", "licenses/pypdf.txt")
DEVELOPER = """
.gitattributes .gitignore .github/PULL_REQUEST_TEMPLATE.md
.github/ISSUE_TEMPLATE/bug.md .github/ISSUE_TEMPLATE/compatibility.md
.github/workflows/tests.yml .github/workflows/packages.yml
AI-Harness-Mesh.pyw bridge bridge-gui.cmd bridge.cmd start-mesh-console.cmd start-mesh-console.sh
templates/collaboration-request.json templates/handoff-packet.json
pyproject.toml package_release.py tests/shared_browser.cjs tests/desktop_flow.cjs tests/worktree_flow.cjs tests/ds_bot_fixture.mjs tests/ui83_flow.cjs
""".split()
TESTS = """
check_ui83 parallel_clients check_cancel check_dsh_headless test_cancel
acceptance_stress check_browser check_codex_worktree check_worktree_ui check_desktop check_ds_bot check_real_clients check_dsh check_shared_codex soak_bus soak_console check_package check_upgrade
test_acp test_agy_errors test_beta test_codex_reliability test_compat_matrix test_catalog_profiles test_directives test_usage
document_samples test_backup test_hosts test_inputs test_lifecycle test_mission_control test_native test_opencode
test_preflight test_readiness test_recovery test_models_v2 test_v160_http test_orchestrator test_evidence test_v170_http test_worktree test_workflow test_workspace test_release_packaging test_i18n test_roadmap verify_bridge verify_release
""".split()


def inventory():
    meta = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    version = re.search(r'(?m)^version = "(\d+\.\d+\.\d+)"$', meta)[1]
    modules = json.loads(re.sub(r",\s*\]$", "]", re.search(r"(?ms)^py-modules = (\[.*?^\])", meta)[1]))
    if any(not m.isidentifier() for m in modules):
        raise ValueError("Unexpected module name")
    if (f'APP_VERSION = "{version}"' not in (ROOT / "bridge_config.py").read_text(encoding="utf-8")
            or json.loads((ROOT / PLUGIN[0]).read_text(encoding="utf-8"))["version"] != version):
        raise ValueError("Build, bridge, and plugin versions must match")
    shared = ["LICENSE", "THIRD_PARTY_NOTICES.md", "README.md", "README_EN.md",
              "SECURITY.md", "CONTRIBUTING.md", "TESTING.md", "ADAPTERS.md", "CLIENT-MATRIX.md", "RECOVERY.md",
              f"RELEASE-{version}.md", f"TEST-REPORT-{version}.md", *PLUGIN, *NOTICES]
    source = shared + DEVELOPER + [name + ".py" for name in modules] + ["tests/" + n + ".py" for n in TESTS]
    return version, {"source": sorted(source), "windows-x64": sorted([*shared, EXE])}


def inputs(files):
    if len(set(f.casefold() for f in files)) != len(files):
        raise ValueError("Repeated file in package")
    for relative in files:
        base = ROOT / "dist" if relative == EXE else ROOT
        path = base / relative
        if (not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(base.resolve())
                or not path.stat().st_size):
            raise ValueError(f"Missing or invalid release file: {relative}")
        data = path.read_bytes()
        if relative.endswith(".md"):
            for link in re.findall(r"\]\(([^()# :]+?\.[\w-]+)(?:#[^()]*)?\)",data.decode("utf-8")):
                if link not in files:
                    raise ValueError(f"{relative} links to missing file: {link}")
        yield relative, data


def build_archive(destination, files):
    prefix = destination.stem + "/"
    contents = dict(inputs(files))
    with ZipFile(destination, "w") as archive:
        for name, data in contents.items():
            item = ZipInfo(prefix + name, (2026, 1, 1, 0, 0, 0))
            item.create_system = 3
            item.external_attr = (0o100755 if name in ("bridge",EXE) or name.endswith(".sh") else 0o100644) << 16
            archive.writestr(item, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    with ZipFile(destination) as archive:
        if archive.namelist() != [prefix + name for name in contents] or archive.testzip() is not None:
            raise RuntimeError("Damaged ZIP or unexpected entry")
        for name, data in contents.items():
            if archive.read(prefix + name) != data:
                raise RuntimeError(f"Content mismatch for {name}")
    return sha256(destination.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-only", action="store_true")
    options = parser.parse_args()
    version, groups = inventory()
    tag = os.environ.get("GITHUB_REF", "")
    if tag.startswith("refs/tags/") and tag != "refs/tags/v" + version:
        raise ValueError("Tag does not match package version")
    destination = ROOT / "dist"
    destination.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=destination) as staging:
        staged = Path(staging)
        sums = []
        for label, files in groups.items():
            if options.source_only and label != "source":
                continue
            name = f"ai-harness-mesh-{version}-{label}.zip"
            digest = build_archive(staged / name, files)
            sums.append(f"{digest}  {name}")
            print(name, len(files), digest)
        (staged / "SHA256SUMS.txt").write_bytes(("\n".join(sums) + "\n").encode("ascii"))
        for path in staged.iterdir():
            os.replace(path, destination / path.name)


if __name__ == "__main__":
    main()
