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
           "licenses/Tcl-Tk.txt", "licenses/pypdf.txt", "licenses/cryptography.txt",
           "licenses/cffi.txt", "licenses/pycparser.txt")
SCREENSHOTS = (
    "docs/screenshots/console-mission.png",
    "docs/screenshots/agent-hub.png",
    "docs/screenshots/evidence-workflows.png",
    "docs/screenshots/dispute-arbitration.png",
    "docs/screenshots/settings-diagnostics.png",
)
DEVELOPER = """
.gitattributes .gitignore .github/PULL_REQUEST_TEMPLATE.md
.github/ISSUE_TEMPLATE/bug.md .github/ISSUE_TEMPLATE/compatibility.md
.github/workflows/tests.yml .github/workflows/packages.yml
AI-Harness-Mesh.pyw bridge bridge-gui.cmd bridge.cmd start-mesh-console.cmd start-mesh-console.sh
templates/collaboration-request.json templates/handoff-packet.json
pyproject.toml package_release.py tests/shared_browser.cjs tests/desktop_flow.cjs tests/worktree_flow.cjs tests/ds_bot_fixture.mjs tests/ui83_flow.cjs tests/v2_ui_flow.cjs tests/test_dsh_plugin.mjs
""".split()
TESTS = """
check_ui83 check_v2_ui benchmark_3modes_stm32 parallel_clients check_cancel check_dsh_headless test_cancel
acceptance_stress check_browser check_codex_worktree check_worktree_ui check_desktop check_ds_bot check_real_clients check_dsh check_shared_codex soak_bus soak_console check_package check_upgrade
test_acp test_agy_errors test_beta test_codex_reliability test_compat_matrix test_catalog_profiles test_directives test_usage
document_samples test_backup test_hosts test_inputs test_lifecycle test_mission_control test_native test_opencode
test_preflight test_readiness test_recovery test_models_v2 test_v160_http test_orchestrator test_evidence test_v170_http test_worktree test_workflow test_workspace test_release_packaging test_i18n test_roadmap test_updates test_v2_migrations test_v2_capabilities test_v2_workflows test_v2_diagnostics_security test_v2_security_hardening test_v2_client_security test_v2_redteam_audit verify_bridge verify_release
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
              f"RELEASE-{version}.md", f"TEST-REPORT-{version}.md", *PLUGIN, *NOTICES, *SCREENSHOTS]
    source = shared + DEVELOPER + [name + ".py" for name in modules] + ["tests/" + n + ".py" for n in TESTS]
    return version, {"source": sorted(source), "windows-x64": sorted([*shared, EXE])}


def inputs(files, dist_dir: Path | None = None):
    if len(set(f.casefold() for f in files)) != len(files):
        raise ValueError("Repeated file in package")
    eff_dist = dist_dir if dist_dir is not None else (ROOT / "dist")
    for relative in files:
        base = eff_dist if relative == EXE else ROOT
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


def build_archive(destination, files, dist_dir: Path | None = None):
    prefix = destination.stem + "/"
    contents = dict(inputs(files, dist_dir=dist_dir))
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
    parser.add_argument(
        "--dist-dir",
        default="",
        help="Optional output directory for generated archives and SHA256SUMS.txt (defaults to dist/)",
    )
    parser.add_argument(
        "--sign",
        action="store_true",
        help="Sign SHA256SUMS.txt into SHA256SUMS.txt.sig using ~/.ai-harness-mesh-release-keys/release-ed25519.key or AI_MESH_RELEASE_KEY",
    )
    parser.add_argument(
        "--sign-key",
        default="",
        help="Explicit path to offline Ed25519 PEM private key for signing SHA256SUMS.txt",
    )
    options = parser.parse_args()
    version, groups = inventory()
    tag = os.environ.get("GITHUB_REF", "")
    if tag.startswith("refs/tags/") and tag != "refs/tags/v" + version:
        raise ValueError("Tag does not match package version")
    destination = Path(options.dist_dir).resolve() if options.dist_dir.strip() else (ROOT / "dist")
    destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination) as staging:
        staged = Path(staging)
        sums = []
        for label, files in groups.items():
            if options.source_only and label != "source":
                continue
            name = f"ai-harness-mesh-{version}-{label}.zip"
            digest = build_archive(staged / name, files, dist_dir=destination)
            sums.append(f"{digest}  {name}")
            print(name, len(files), digest)
        sums_bytes = ("\n".join(sums) + "\n").encode("ascii")
        (staged / "SHA256SUMS.txt").write_bytes(sums_bytes)

        sign_key_raw = options.sign_key.strip() or (
            os.environ.get("AI_MESH_RELEASE_KEY", "").strip()
            or str(Path.home() / ".ai-harness-mesh-release-keys" / "release-ed25519.key")
            if options.sign
            else ""
        )
        if sign_key_raw:
            import mesh_updates

            key_path = Path(sign_key_raw).expanduser().resolve()
            if key_path.is_relative_to(ROOT.resolve()):
                raise ValueError("Refusing to use a signing private key stored inside the repository root")
            if not key_path.is_file():
                raise FileNotFoundError(f"Signing private key not found: {key_path}")
            raw_pass = os.environ.get("AI_MESH_RELEASE_KEY_PASSPHRASE", "")
            pass_bytes = raw_pass.encode("utf-8") if raw_pass else None
            sig_text, pub_b64 = mesh_updates.sign_sha256sums_bytes(
                sums_bytes, key_path.read_bytes(), password=pass_bytes
            )
            sig_bytes = sig_text.encode("ascii")
            if not mesh_updates.verify_sha256sums_signature(sums_bytes, sig_bytes):
                raise RuntimeError(
                    "Generated signature does not match embedded TRUSTED_RELEASE_PUBLIC_KEY_B64 in mesh_updates.py "
                    f"(key pub={pub_b64})"
                )
            (staged / "SHA256SUMS.txt.sig").write_bytes(sig_bytes)
            print("SHA256SUMS.txt.sig verified Ed25519", pub_b64)
        else:
            stale_sig = destination / "SHA256SUMS.txt.sig"
            if stale_sig.is_file():
                stale_sig.unlink(missing_ok=True)

        for path in staged.iterdir():
            os.replace(path, destination / path.name)


if __name__ == "__main__":
    main()
