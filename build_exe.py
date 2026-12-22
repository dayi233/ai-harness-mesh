"""One-click standalone executable builder (`dist/AI-Harness-Mesh.exe` / `dist/AI-Harness-Mesh`).

Usage:
    pip install pyinstaller websocket-client==1.8.0
    python build_exe.py

Optional native WebView window (instead of Edge/Chrome `--app` mode):
    pip install pywebview pyinstaller websocket-client==1.8.0
    python build_exe.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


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


def main() -> int:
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
        if pypdf.__version__ != "6.21.4":
            raise ImportError
    except ImportError:
        print("Install pypdf==6.21.4 to package PDF text preview.", file=sys.stderr)
        return 1

    try:
        import websocket
        if websocket.__version__ != "1.8.0":
            raise ImportError
    except ImportError:
        print("Install websocket-client==1.8.0 to build shared session support.", file=sys.stderr)
        return 1

    sep = ";" if os.name == "nt" else ":"
    plugin_src = ROOT / "dsh-plugin-harness-bridge"
    dist_dir = ROOT / "dist"
    build_dir = ROOT / "build"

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
        "--add-data",
        f"{plugin_src / 'package.json'}{sep}dsh-plugin-harness-bridge",
        "--add-data",
        f"{plugin_src / 'lib/index.js'}{sep}dsh-plugin-harness-bridge/lib",
        "--hidden-import",
        "agent_discovery",
        "--hidden-import",
        "cli_stream_bridge",
        "--hidden-import",
        "bridge_mcp",
        "--hidden-import",
        "bridge_cli",
        "--hidden-import",
        "bridge_gui",
        "--hidden-import",
        "bridge_bus",
        "--hidden-import",
        "bridge_config",
        "--hidden-import",
        "bridge_missions",
        "--hidden-import",
        "bridge_runners",
        "--hidden-import",
        "codex_appserver_bridge",
        "--hidden-import",
        "agy_sidebar_bridge",
        "--hidden-import",
        "setup_bridge",
        str(ROOT / "app_launcher.py"),
    ]

    print("Building standalone AI-Harness-Mesh executable...", flush=True)
    res = subprocess.run(cmd, cwd=str(ROOT))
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

    print(f"\nBuild succeeded: {out_bin}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
