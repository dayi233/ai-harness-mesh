"""Exercise both archives using isolated homes and real subprocesses, without model calls."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from package_release import EXE, inventory


def unpack(folder, destination, name, files, sums):
    file = folder / (name + ".zip")
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    if digest != sums.get(file.name):
        raise RuntimeError("Hash mismatch for " + file.name)
    with ZipFile(file) as z:
        if z.namelist() != [name + "/" + p for p in files] or z.testzip():
            raise RuntimeError("Invalid package contents")
        z.extractall(destination)
    return destination / name


def check_git_inventory(directory, files, scratch):
    # Stage only an unpacked copy inside this test's temporary directory.
    # No commit, remote, personal git configuration or push is involved.
    executable = shutil.which("git")
    if not executable:
        print("SKIP Git inventory (git not available)")
        return
    env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    def git(*args):
        return subprocess.run([executable,"-c","core.autocrlf=false",*args],
                              cwd=directory, env=env, capture_output=True, timeout=30,
                              creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0), check=True).stdout
    if ((directory/".git").exists() or directory.resolve().parent!=scratch.resolve()
            or directory.resolve()==ROOT or not directory.name.endswith("-source")):
        raise ValueError("Git inventory check requires a fresh, isolated copy")
    git("init","-q","-b","main")
    git("add","--all")
    staged = set(git("ls-files","-z").decode("utf-8").strip("\0").split("\0"))
    if staged!=set(files):
        raise RuntimeError("Git and source ZIP inventories differ")
    git("update-index","--chmod=+x","bridge","start-mesh-console.sh")
    modes = git("ls-files","--stage","bridge","start-mesh-console.sh").splitlines()
    if len(modes)!=2 or not all(line.startswith(b"100755 ") for line in modes):
        raise RuntimeError("Unexpected shell launcher permissions")
    print(f"PASS temporary Git index matches all {len(files)} source files",flush=True)


def check_sidebar(launcher, directory, home, env):
    """The same launcher the host uses must work without a usable HTTPS context."""
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, body, self.headers["x-antigravity-csrf-token"] == "fixture",
                          self.headers["Connect-Protocol-Version"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"conversations":[]}')

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        isolated = dict(env, ANTIGRAVITY_CSRF_TOKEN="fixture", ANTIGRAVITY_SIDECAR_WEB_PORT="",
                        HTTP_PROXY="http://127.0.0.1:1", NO_PROXY="", SSL_CERT_FILE=str(home/"missing.pem"),
                        ANTIGRAVITY_LS_ADDRESS=f"127.0.0.1:{server.server_port}")
        try:
            for expected in (0, 1):
                if expected:
                    isolated["ANTIGRAVITY_LS_ADDRESS"] = "example.invalid:443"
                result = subprocess.run([*launcher, "--agy-sidebar", "--test-list"], cwd=directory,
                                        env=isolated, timeout=45, capture_output=True, stdin=subprocess.DEVNULL,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if result.returncode != expected or Path(env["AI_BRIDGE_DB"]).exists():
                    raise RuntimeError("Sidebar probe failed or modified the test bus")
        finally:
            server.shutdown()
            thread.join(timeout=3)
    if calls != [("/product.v1.ConversationService/ListConversations", {"pageSize": 3}, True, "1")]:
        raise RuntimeError("Unexpected conversation service traffic")
    print(f"PASS {directory.name}  Antigravity local HTTP and startup error handling", flush=True)


def run_checks(directory, home, version, packaged):
    home.mkdir()
    state = home / "mesh-state"
    codex = home / "codex"
    web = home / "dsh/profiles/web"
    web.mkdir(parents=True)
    codex.mkdir()
    config = codex / "config.toml"
    config.write_text('model = "test"\n', encoding="utf-8")
    patch = web / "cordis.patch.yml"
    patch.write_text("# preserve me\n", encoding="utf-8")
    db = state / "local.db"
    env = {k:v for k,v in os.environ.items() if not k.startswith(("AI_BRIDGE_", "PYTHONPATH"))}
    env.update(AI_BRIDGE_STATE_DIR=str(state), AI_BRIDGE_DB=str(db), AI_BRIDGE_WORKSPACE_DIR=str(home/"work"),
               CODEX_HOME=str(codex), AGY_CONFIG_DIR=str(home/"agy"), DSH_HOME=str(home/"dsh"),
               HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home/"local"),
               APPDATA=str(home/"roaming"), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    launcher = [str(directory / EXE)] if packaged else [sys.executable, str(directory / "app_launcher.py")]
    check_sidebar(launcher, directory, home, env)

    def invoke(*args):
        res = subprocess.run([*launcher, *args], cwd=directory, env=env, timeout=60,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if res.returncode:
            detail = res.stderr.decode('utf-8', 'replace')[-240:]
            if not detail and res.stdout:
                try:
                    outcome = json.loads(res.stdout.decode("utf-8"))
                    detail = str({a:outcome[a]["error"] for a in ("antigravity","codex","dsh")
                                  if a in outcome and outcome[a].get("error")})
                except (ValueError, TypeError, AttributeError):
                    detail = "no structured diagnostics"
            raise RuntimeError(f"{directory.name} {' '.join(args)} exited with {res.returncode}, {detail}")

    if packaged:
        from document_samples import sample_docx, sample_pdf
        documents = [("docx", "1", sample_docx(), "UART-OK")]
        if importlib.util.find_spec("pypdf"):
            documents.append(("pdf", "2", sample_pdf(), "[p. 2]\nSecond sample"))
        else:
            print("SKIP generating sample PDF (install the documents extra)", flush=True)
        for kind, pages, payload, expected in documents:
            preview = subprocess.run([*launcher, "--document-preview", kind, pages],
                                     input=payload, capture_output=True, cwd=directory, env=env,
                                     timeout=45, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if preview.returncode or preview.stdout.decode("utf-8").strip() != expected:
                raise RuntimeError(f"Packaged {kind} preview failed (exit {preview.returncode})")
            print(f"PASS packaged {kind} text selection", flush=True)
    invoke("--cli", "--db", str(db), "status")
    if not db.is_file():
        raise RuntimeError("CLI failed to create the isolated bus")
    with sqlite3.connect(db) as conn:
        if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("SQLite check failed")
    conn.close()
    invoke("--setup", "install", "--targets", "all")
    invoke("--setup", "install", "--targets", "all")
    invoke("--setup", "doctor")
    report = json.loads((state / "doctor.json").read_text(encoding="utf-8"))
    if report["bridge_version"] != version or report["connected_harnesses"] != 3 or not report["ok"]:
        raise RuntimeError("Inconsistent version or unexpected registration state")
    checks = {row["check"]:row["status"] for row in report["checks"]}
    if checks.get("mcp_stdio_handshake") != "passed" or not all(
            checks.get(a+"_plugin") == "ok" for a in ("codex","antigravity","dsh")):
        raise RuntimeError(f"Plugin or handshake failure {checks}")
    if patch.read_text(encoding="utf-8").count("id: mcp-harness-bridge") != 1:
        raise RuntimeError("Duplicate DSH entry")
    invoke("--setup", "uninstall", "--targets", "all")
    if (config.read_text(encoding="utf-8").strip() != 'model = "test"'
            or patch.read_text(encoding="utf-8").strip() != "# preserve me"
            or (home/"agy/plugins/ai-harness-bridge").exists()):
        raise RuntimeError("Removal did not restore test profiles")
    print(f"PASS {directory.name}  SQLite, install x2, preflight x3, MCP initialize, uninstall",flush=True)


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist-dir", default="", help="Directory containing built archives and SHA256SUMS.txt")
    args = parser.parse_args(argv)
    version, packages = inventory()
    folder = Path(args.dist_dir).resolve() if args.dist_dir.strip() else (ROOT / "dist")
    sums = {line.split()[1]:line.split()[0] for line in (folder/"SHA256SUMS.txt").read_text().splitlines()}
    with tempfile.TemporaryDirectory(prefix="mesh-check-") as tmp:
        root = Path(tmp).resolve() / "测试 release"
        for label, files in packages.items():
            prefix = f"ai-harness-mesh-{version}-{label}"
            path = unpack(folder, root, prefix, files, sums)
            if label=="source":
                check_git_inventory(path, files, root)
            run_checks(path, root / ("home " + label), version, label=="windows-x64")


if __name__ == "__main__":
    main()
