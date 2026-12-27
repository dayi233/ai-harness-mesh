"""One-click standalone executable builder (`dist/AI-Harness-Mesh.exe` / `dist/AI-Harness-Mesh`).

Usage:
    pip install pyinstaller==6.22.3 websocket-client==1.8.0 pypdf==7.4.2 cryptography==51.0.1
    python build_exe.py

Optional native WebView window (instead of Edge/Chrome `--app` mode):
    pip install pywebview pyinstaller==6.22.3 websocket-client==1.8.0 pypdf==7.4.2 cryptography==51.0.1
    python build_exe.py
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import platform
import re
import shutil
import sqlite3
import ssl
import subprocess
import sys
import xml.parsers.expat
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EXPECTED_PYPDF_VERSION = "7.4.2"
EXPECTED_CRYPTOGRAPHY_VERSION = "51.0.1"
EXPECTED_WEBSOCKET_VERSION = "1.8.0"
MIN_EXPAT_VERSION = (2, 9, 0)


def _expat_version_tuple(raw: str | None = None) -> tuple[int, int, int]:
    text = xml.parsers.expat.EXPAT_VERSION if raw is None else str(raw or "")
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _clean_build_env() -> dict[str, str]:
    """Build in a deterministic environment so third-party PATH entries never inject extra DLLs."""
    env = os.environ.copy()
    py_dir = str(Path(sys.executable).resolve().parent)
    base_dir = str(Path(sys.base_prefix).resolve())
    if os.name == "nt":
        sysroot = os.environ.get("SystemRoot") or r"C:\Windows"
        dirs = [
            py_dir,
            base_dir,
            str(Path(base_dir) / "Library" / "bin"),
            str(Path(sysroot) / "System32"),
            sysroot,
            str(Path(sysroot) / "System32" / "Wbem"),
            str(Path(sysroot) / "System32" / "WindowsPowerShell" / "v1.0"),
        ]
    else:
        dirs = [py_dir, base_dir, "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    env["PATH"] = os.pathsep.join(d for d in dirs if d and Path(d).is_dir())
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _sanitize_clean_build_path(clean_path: str) -> str:
    """Redact local machine/user paths before writing public build SBOM."""
    py_dir = str(Path(sys.executable).resolve().parent)
    base_dir = str(Path(sys.base_prefix).resolve())
    home_dir = str(Path.home().resolve())
    sysroot = (os.environ.get("SystemRoot") or r"C:\Windows") if os.name == "nt" else ""
    out_parts = []
    for seg in (clean_path or "").split(os.pathsep):
        if not seg:
            continue
        norm = str(Path(seg))
        if norm.lower() == py_dir.lower():
            out_parts.append("<venv>/Scripts" if os.name == "nt" else "<venv>/bin")
        elif norm.lower() == base_dir.lower():
            out_parts.append("<python-runtime>")
        elif norm.lower() == str(Path(base_dir) / "Library" / "bin").lower():
            out_parts.append("<python-runtime>/Library/bin")
        elif sysroot and norm.lower().startswith(sysroot.lower()):
            rel = norm[len(sysroot):].lstrip("\\/")
            out_parts.append(f"<SystemRoot>/{rel}" if rel else "<SystemRoot>")
        elif norm.lower().startswith(home_dir.lower()):
            out_parts.append("<redacted-home-path>")
        else:
            out_parts.append(norm)
    return os.pathsep.join(out_parts)


def _write_build_sbom(dist_dir: Path, build_dir: Path, out_bin: Path, clean_path: str) -> Path:
    from bridge_config import APP_VERSION

    pkgs = {}
    for dist in sorted(importlib.metadata.distributions(), key=lambda d: (d.metadata.get("Name") or "").lower()):
        name = dist.metadata.get("Name") or ""
        if name:
            pkgs[name] = dist.version
    pyz_modules = []
    pyz_toc = build_dir / "AI-Harness-Mesh" / "PYZ-00.toc"
    if pyz_toc.is_file():
        for line in pyz_toc.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"\s*\('([^']+)',", line)
            if m:
                pyz_modules.append(m.group(1))
    if any(mod == "PIL" or mod.startswith("PIL.") for mod in pyz_modules):
        raise RuntimeError("Unexpected Pillow (PIL) module detected in frozen PYZ archive")

    sha = hashlib.sha256(out_bin.read_bytes()).hexdigest()
    crypto_openssl = ""
    try:
        from cryptography.hazmat.backends.openssl import backend as _crypto_backend
        crypto_openssl = _crypto_backend.openssl_version_text()
    except Exception:
        pass
    sbom = {
        "schema": "ai-harness-mesh-sbom-v1",
        "app_version": APP_VERSION,
        "platform": sys.platform,
        "arch": platform.machine(),
        "python": platform.python_version(),
        "native_runtime": {
            "openssl": ssl.OPENSSL_VERSION,
            "cryptography_openssl": crypto_openssl,
            "sqlite": sqlite3.sqlite_version,
            "expat": xml.parsers.expat.EXPAT_VERSION,
        },
        "excluded_modules": ["PIL", "Pillow"],
        "installed_packages": pkgs,
        "frozen_pyz_module_count": len(pyz_modules),
        "clean_build_path": _sanitize_clean_build_path(clean_path),
        "artifact": {
            "name": out_bin.name,
            "size_bytes": out_bin.stat().st_size,
            "sha256": sha,
        },
    }
    sbom_path = dist_dir / f"sbom-{APP_VERSION}-{sys.platform}.json"
    sbom_path.write_text(json.dumps(sbom, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return sbom_path


def windows_version_file(directory):
    from bridge_config import APP_VERSION
    version = tuple(map(int, APP_VERSION.split("."))) + (0,)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "mesh-version.txt"
    target.write_text(f"""VSVersionInfo(
    ffi=FixedFileInfo(filevers={version}, prodvers={version}, mask=0x3f,
        flags=0, OS=0x40004, fileType=1, subtype=0, date=(0,0)),
    kids=[StringFileInfo([StringTable('040904B0', [
        StringStruct('ProductName', 'AI Harness Mesh'),
        StringStruct('FileDescription', 'AI Harness Mesh - Local collaboration console'),
        StringStruct('FileVersion', '{APP_VERSION}'),
        StringStruct('ProductVersion', '{APP_VERSION}'),
        StringStruct('OriginalFilename', 'AI-Harness-Mesh.exe')
    ])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])])
""", encoding="utf-8")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--distpath", default=str(ROOT / "dist"), help="Output directory for built binary and SBOM")
    parser.add_argument("--workpath", default=str(ROOT / "build"), help="PyInstaller work/spec directory")
    parser.add_argument("--allow-pillow-env", action="store_true", help="Allow building even if PIL is installed in Python (still excluded via --exclude-module)")
    parser.add_argument("--allow-legacy-expat", action="store_true", help="Allow building on Python with Expat < 2.9.0 (DOCX XML preview remains disabled at runtime)")
    args = parser.parse_args(argv)

    if _expat_version_tuple() < MIN_EXPAT_VERSION and not args.allow_legacy_expat:
        print(
            f"Refusing to build with legacy Expat ({xml.parsers.expat.EXPAT_VERSION} < 2.9.0). "
            "Use a patched Python runtime such as Python 3.14.11+ (Expat 2.11.0) on Windows or 3.12.16+ (Expat >= 2.9.0).",
            file=sys.stderr,
        )
        return 1

    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print(
            "PyInstaller is not installed yet.\n"
            "Install it first with:\n"
            f'  "{sys.executable}" -m pip install pyinstaller\n',
            file=sys.stderr,
        )
        return 1

    try:
        import pypdf
        if pypdf.__version__ != EXPECTED_PYPDF_VERSION:
            raise ImportError
    except ImportError:
        print(f"Install pypdf=={EXPECTED_PYPDF_VERSION} to package PDF text preview.", file=sys.stderr)
        return 1

    try:
        import cryptography
        if cryptography.__version__ != EXPECTED_CRYPTOGRAPHY_VERSION:
            raise ImportError
    except ImportError:
        print(f"Install cryptography=={EXPECTED_CRYPTOGRAPHY_VERSION} to package release signature verification.", file=sys.stderr)
        return 1

    try:
        import websocket
        if websocket.__version__ != EXPECTED_WEBSOCKET_VERSION:
            raise ImportError
    except ImportError:
        print(f"Install websocket-client=={EXPECTED_WEBSOCKET_VERSION} to build shared session support.", file=sys.stderr)
        return 1

    if importlib.util.find_spec("PIL") is not None and not args.allow_pillow_env:
        print(
            "Refusing to build from an environment containing unused Pillow (PIL). "
            "Use a clean virtual environment without Pillow (or pass --allow-pillow-env).",
            file=sys.stderr,
        )
        return 1

    sep = ";" if os.name == "nt" else ":"
    plugin_src = ROOT / "dsh-plugin-harness-bridge"
    dist_dir = Path(args.distpath).resolve()
    build_dir = Path(args.workpath).resolve()
    dist_dir.mkdir(parents=True, exist_ok=True)
    build_dir.mkdir(parents=True, exist_ok=True)

    meta = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    mod_match = re.search(r"(?ms)^py-modules = (\[.*?^\])", meta)
    py_modules = json.loads(re.sub(r",\s*\]$", "]", mod_match[1])) if mod_match else []
    hidden_flags: list[str] = []
    for mod_name in py_modules:
        if mod_name != "build_exe":
            hidden_flags.extend(["--hidden-import", mod_name])

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        *(["--version-file", str(windows_version_file(build_dir))] if os.name == "nt" else []),
        "--clean",
        "--onefile",
        "--noconsole",
        "--name",
        "AI-Harness-Mesh",
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(build_dir),
        "--specpath",
        str(build_dir),
        "--exclude-module",
        "PIL",
        "--exclude-module",
        "Pillow",
        "--add-data",
        f"{plugin_src / 'package.json'}{sep}dsh-plugin-harness-bridge",
        "--add-data",
        f"{plugin_src / 'lib/index.js'}{sep}dsh-plugin-harness-bridge/lib",
        *hidden_flags,
        str(ROOT / "app_launcher.py"),
    ]

    clean_env = _clean_build_env()
    print("Building standalone AI-Harness-Mesh executable...", flush=True)
    res = subprocess.run(cmd, cwd=str(ROOT), env=clean_env)
    if res.returncode != 0:
        return res.returncode

    exe_name = "AI-Harness-Mesh.exe" if os.name == "nt" else "AI-Harness-Mesh"
    out_bin = dist_dir / exe_name
    # Also copy dsh-plugin-harness-bridge next to dist/ just in case portable dir layout is desired
    if plugin_src.is_dir():
        dest_plug = dist_dir / "dsh-plugin-harness-bridge"
        (dest_plug / "lib").mkdir(parents=True, exist_ok=True)
        for name in ("package.json", "lib/index.js"):
            shutil.copy2(plugin_src / name, dest_plug / name)

    sbom_path = _write_build_sbom(dist_dir, build_dir, out_bin, clean_env["PATH"])
    print(f"\nBuild succeeded: {out_bin} (SBOM: {sbom_path})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
