"""Probe a real Codex app-server using a local model and a disposable project.

Exit 0 means a real write, human-style adoption and rollback all succeeded.
Exit 3 reports a confirmed client restriction, with zero accepted work.
No credentials, host profile, or existing repository are required.
"""
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
import argparse
import json
import os
import shutil
import shlex
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
MARKER = "mesh-codex-ok.txt"


class LocalResponses(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"models":[],"data":[]}')

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls += 1
        i = self.server.calls
        if i > (2 if self.server.workdir else 8):
            self.send_error(400)
            return
        if getattr(self.server, "observe", None) and self.server.observe(req.get("input",[])):
            self.close_connection=True
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def event(name, **fields):
            data = json.dumps(dict(type=name, **fields))
            self.wfile.write(("event: " + name + "\ndata: " + data + "\n\n").encode())
            self.wfile.flush()

        response = dict(id=f"resp_local_{i}", model=req.get("model", "fixture"))
        event("response.created", response=dict(response, status="in_progress"))
        tools = {t.get("name"): t.get("type") for t in req.get("tools", [])}
        work = self.server.workdir
        if work and i == 1 and self.server.native_patch:
            self.server.patch_available = tools.get("apply_patch") == "custom"
        if work and i == 1 and not self.server.native_patch and "exec_command" in tools:
            path = str(work).replace("'", "''")
            command = (
                # Validate the directory supplied by the host. A test that changes
                # directory itself would miss an incorrectly launched tool.
                f"if ($PWD.Provider.Name -ne 'FileSystem' -or $PWD.Path -ne '{path}') {{ "
                "Write-Output 'MESH_TOOL_CWD_MISMATCH'; throw 'unexpected cwd' }; "
                f"Set-Content -LiteralPath '.\\{MARKER}' -Value 'CODEX OK' "
                "-NoNewline -Encoding ascii -ErrorAction Stop"
            )
            if os.name!="nt":
                command = (f'if [ "$(pwd -P)" != {shlex.quote(str(work.resolve()))} ]; then '
                           "printf '%s\\n' MESH_TOOL_CWD_MISMATCH; exit 1; fi; "
                           f"printf '%s' 'CODEX OK' > {shlex.quote(MARKER)}")
            item = dict(id="tool1", call_id="call_local", name="exec_command", type="function_call",
                        arguments=json.dumps(dict(cmd=command, login=False, workdir=str(work))), status="completed")
        elif work and i == 1 and tools.get("apply_patch") == "custom":
            payload = f"*** Begin Patch\n*** Add File: {MARKER}\n+CODEX OK\n*** End Patch"
            item = dict(id="tool1", call_id="call_local", name="apply_patch",
                        type="custom_tool_call", input=payload, status="completed")
        else:
            # A normal-looking final reply must not erase an actual host denial.
            item = dict(id="msg1", type="message", role="assistant", status="completed",
                        content=[dict(type="output_text", text="Fixture complete")])
        event("response.output_item.added", output_index=0, item=item)
        event("response.output_item.done", output_index=0, item=item)
        event("response.completed", response=dict(response, status="completed", output=[item],
              usage=dict(input_tokens=50, output_tokens=20, total_tokens=70)))


def start_local_client(stack, profile, windows_profile=False, *, prefer_mxc=False):
    """Create a local Responses endpoint and fresh config. No tool calls until a fixture opts in."""
    if any(profile.iterdir()):
        raise ValueError("A new empty Codex profile is required.")
    fixture = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), LocalResponses))
    fixture.calls = 0
    fixture.workdir = None
    fixture.native_patch = False
    fixture.patch_available = False
    thread = threading.Thread(target=fixture.serve_forever, daemon=True)
    thread.start()
    stack.callback(thread.join, 5)
    stack.callback(fixture.shutdown)
    config = f"""model = "gpt-5.4"
model_provider = "mesh_local"
check_for_update_on_startup = false
[model_providers.mesh_local]
name = "Mesh local fixture"
base_url = "http://127.0.0.1:{fixture.server_port}/v1"
wire_api = "responses"
requires_openai_auth = false
request_max_retries = 0
stream_max_retries = 0
[analytics]
enabled = false
[feedback]
enabled = false
"""
    if windows_profile:
        config += '[windows]\nsandbox = "unelevated"\n'
    if prefer_mxc:
        config += '[features]\nprefer_mxc = true\n'
    (profile / "config.toml").write_text(config, encoding="utf-8")
    return fixture


def probe(home: Path, exe: str, windows_profile: bool, project_parent=None, *,
          prefer_mxc=False, native_patch=False) -> int:
    for key in list(os.environ):
        if key.upper().startswith(("OPENAI_", "CODEX_", "AI_BRIDGE_", "AZURE_OPENAI_", "GIT_")):
            del os.environ[key]
    profile = home / "codex"
    profile.mkdir()
    os.environ.update(CODEX_HOME=str(profile), CODEX_EXE=exe, USERPROFILE=str(home), HOME=str(home),
                      AI_BRIDGE_STATE_DIR=str(home / "state"), AI_BRIDGE_DB=str(home / "mesh.db"),
                      AI_BRIDGE_WORKSPACE_DIR=str(home / "projects"), GIT_CONFIG_NOSYSTEM="1",
                      GIT_CONFIG_GLOBAL=str(home / ".gitconfig"), NO_PROXY="127.0.0.1,localhost")
    from test_worktree import WorktreeParallelDevTests
    from bridge_missions import approve_charter
    from mesh_recovery import snapshot_directory, verify_write_delivery, write_failure_summary
    import codex_appserver_bridge as cb
    import mesh_worktree as wt

    with ExitStack() as stack:
        f = WorktreeParallelDevTests()
        f.project_parent = project_parent
        f.setUp()
        stack.callback(f.tearDown)
        stack.enter_context(patch.object(wt, "WORKTREE_ROOT", f.wt_root))
        ro = f.tmp_path / "reference"
        ro.mkdir()
        (ro / "keep.txt").write_text("unchanged")
        baseline = snapshot_directory(ro)
        fixture = start_local_client(stack, profile, windows_profile, prefer_mxc=prefer_mxc)
        fixture.native_patch = native_patch
        bus = f.bus
        area = f.repo / "mod_a"
        brief = dict(goal="Create the marker in the approved worktree only", workdir=str(f.repo),
                     mounts=[dict(path=str(f.repo), mode="RW"), dict(path=str(ro), mode="RO")])
        m = bus.create_mission(title="Codex worktree fixture", brief=brief, participants=["codex"])
        mid, tid = m["mission_id"], m["thread_id"]
        approve_charter(bus, mid, lead="codex", members=[
            dict(agent="codex", role="Writer", allowed_write_paths=[str(area)])])
        tree = wt.provision_member_worktree(bus, mid, "codex")
        fixture.workdir = Path(tree["worktree_path"]) / "mod_a"
        assert not bus.fetch_inbox("codex", thread_id=tid, direct_only=True)
        dispatch = wt.dispatch_member_worktree(bus, mid, "codex", worktree_id=tree["worktree_id"])
        key = dispatch["message_id"]
        assert Path(dispatch["cwd"]) == fixture.workdir
        with patch.object(cb.CodexAppServerBridge, "_load_enabled_default", return_value=False):
            listener = cb.CodexAppServerBridge(str(bus.db_path))
        stack.callback(listener.shutdown)
        listener._enabled = True
        with patch.object(listener, "_sync_human_guidance_once"), patch.object(cb.LOGGER, "exception"):
            listener.poll_once(bus)
        assert snapshot_directory(ro) == baseline and not (area / MARKER).exists()
        if native_patch and fixture.calls:
            print("Native apply_patch advertised by client:", fixture.patch_available)
        failure = bus.find_delivery_failure(key, "codex")
        if failure:
            assert not bus.find_reply(key) and not (fixture.workdir / MARKER).exists()
            status = wt.list_mission_worktrees(bus, mid)["worktrees"][0]
            summary = write_failure_summary(bus)
            assert sum(summary.values()) == 1 and status["dispatch_state"] == "failed"
            if "未确认章程" in failure["body"] and fixture.calls == 0:
                assert status["write_failure_kind"] == "scope_unconfirmed" and summary["scope_unconfirmed"] == 1
                print("BLOCKED: client did not confirm workspace-write. No model call, file or receipt.")
                return 3
            if "宿主拒绝" in failure["body"] and fixture.calls:
                assert status["write_failure_kind"] == "tool_denied" and summary["tool_denied"] == 1
                print("BLOCKED: client tool denied access. No file or successful receipt. Read-only files intact.")
                return 3
            if status["write_failure_kind"] in ("sandbox_unavailable", "write_unverified","tool_cwd_mismatch"):
                assert fixture.calls and summary[status["write_failure_kind"]] == 1
                print("BLOCKED:", status["write_failure_kind"], "no file, no successful receipt, reference intact.")
                return 3
            raise AssertionError("Unexpected execution failure. No file was adopted.")
        assert fixture.calls == 2 and bus.find_reply(key)
        if native_patch:
            assert fixture.patch_available
        assert (fixture.workdir / MARKER).read_text().strip() == "CODEX OK"
        view = wt.list_mission_worktrees(bus, mid, include_diff=True)["worktrees"][0]
        assert view["can_adopt"]
        assert wt.adopt_worktree(bus, mid, "codex", preview_id=view["preview_id"])["ok"]
        assert verify_write_delivery(ro_roots=[ro], rw_roots=[area],
            expected_files=[dict(path=str(area / MARKER), contains="CODEX OK")],
            ro_snapshots={str(ro.resolve()): baseline})["ok"]
        assert wt.rollback_worktree(bus, mid, "codex")["ok"]
        assert not (area / MARKER).exists() and snapshot_directory(ro) == baseline
        print("PASS: native Codex write, human adoption, read-only check and selective rollback")
        return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--native-patch", action="store_true",
                        help="Test the client's own apply_patch tool in the same scoped worktree.")
    parser.add_argument("--prefer-mxc", action="store_true",
                        help="Ask Codex to prefer its supported MXC sandbox in the disposable profile. Availability varies.")
    parser.add_argument("--project-parent", type=Path,
                        help="Create a new temporary test repository inside this existing directory, separate from TEMP.")
    parser.add_argument("--windows-profile", action="store_true",
                        help="Test the non-elevated Windows workspace profile in a fresh temporary CODEX_HOME.")
    opts = parser.parse_args()
    binary = os.environ.get("CODEX_EXE") or shutil.which("codex.exe" if os.name=="nt" else "codex")
    if os.name!="nt" and (opts.windows_profile or opts.prefer_mxc):
        parser.error("The Windows sandbox profiles require Windows.")
    if not binary or not Path(binary).is_file():
        parser.error("This optional check requires the official Codex executable.")
    with tempfile.TemporaryDirectory(prefix="mesh-cx-") as folder:
        sys.exit(probe(Path(folder).resolve(), str(Path(binary).resolve()), opts.windows_profile,
                       opts.project_parent, prefer_mxc=opts.prefer_mxc, native_patch=opts.native_patch))
