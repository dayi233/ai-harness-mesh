"""Isolated real-client verification for DSH headless profile against a local model fixture."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class LocalHeadlessModel(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        prompt = json.dumps(req.get("messages", []), ensure_ascii=False)
        title = "Generate the session title" in prompt
        is_third = "HEADLESS_TURN_3" in prompt
        is_second = "HEADLESS_TURN_2" in prompt and not is_third
        has_prior_1 = "HEADLESS_FIRST_OK" in prompt
        has_prior_2 = "HEADLESS_SECOND_OK" in prompt
        if not title:
            self.server.calls.append({
                "model": req.get("model"),
                "turn": 3 if is_third else (2 if is_second else 1),
                "prior_1": has_prior_1,
                "prior_2": has_prior_2,
                "effort": req.get("reasoning_effort") or (req.get("reasoning") or {}).get("effort"),
            })
        reply = "HEADLESS_SWITCHED_OK" if is_third else ("HEADLESS_SECOND_OK" if is_second else "HEADLESS_FIRST_OK")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta, reason in (({"role": "assistant", "content": reply}, None), ({}, "stop")):
            chunk = {
                "id": "chatcmpl-headless",
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": req.get("model"),
                "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
            }
            self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode("utf-8"))
        self.wfile.write(b"data: [DONE]\n\n")


def main() -> int:
    packages = Path(os.environ.get("QA_DSH_MODULES", Path.home() / ".dsh/profiles/node_modules")).resolve(strict=True)
    entry = (packages / "@deepseek-ai/dsh/lib/bin.js").resolve(strict=True)
    assert (packages / "@deepseek-ai/dsh-headless").is_dir(), "Missing @deepseek-ai/dsh-headless package"
    node = shutil.which("node")
    assert node, "Node.js is required"

    with tempfile.TemporaryDirectory(prefix="mesh-dsh-hl-") as td:
        tmp = Path(td).resolve()
        dsh_home = tmp / "dsh"
        profile = dsh_home / "profiles/headless"
        profile.mkdir(parents=True)
        # Symlink or point node_modules via NODE_PATH / profile junction? DSH resolves modules under $DSH_HOME/profiles/node_modules
        nm_link = dsh_home / "profiles/node_modules"
        if os.name == "nt":
            import subprocess
            subprocess.run(["cmd", "/c", "mklink", "/J", str(nm_link), str(packages)], check=True, capture_output=True)
        else:
            nm_link.symlink_to(packages)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), LocalHeadlessModel)
        srv.calls = []
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            (profile / "cordis.yml").write_text("[]\n", encoding="utf-8")
            (profile / "package.json").write_text(json.dumps({
                "name": "dsh-profile-headless",
                "private": True,
                "dependencies": {},
                "dsh": {"profile": {"bundles": ["@deepseek-ai/dsh-base", "@deepseek-ai/dsh-headless"]}},
            }), encoding="utf-8")
            (profile / "cordis.patch.yml").write_text(
                f"""- id: agent-default-model
  config:
    provider: mesh-local
    model: mesh-hl
    reasoningEffort: low
- id: llm-pi-ai
  config:
    providers:
      mesh-local:
        api: openai-completions
        apiKeyEnv: MESH_LOCAL_TEST
        baseURL: http://127.0.0.1:{srv.server_port}/v1
        models:
          - id: mesh-hl
            reasoningEfforts:
              low: low
              high: high
          - id: mesh-hl-pro
            reasoningEfforts:
              low: low
              high: high
""",
                encoding="utf-8",
            )
            os.environ.update(
                DSH_HOME=str(dsh_home),
                DSH_ENTRY=str(entry),
                AI_BRIDGE_STATE_DIR=str(tmp / "state"),
                AI_BRIDGE_DB=str(tmp / "test.db"),
                AI_BRIDGE_WORKSPACE_DIR=str(tmp / "ws"),
                MESH_LOCAL_TEST="local-only",
                NO_PROXY="127.0.0.1,localhost",
            )
            import setup_bridge
            from bridge_bus import BridgeBus
            from bridge_runners import delegate_headless_task

            mounted = setup_bridge.install_dsh_integration()
            assert mounted["connected"] and "headless" in mounted.get("connected_profiles", []), mounted
            print("DSH headless mounted:", mounted.get("connected_profiles"), flush=True)

            bus = BridgeBus(str(tmp / "test.db"))
            r1 = delegate_headless_task(
                bus,
                sender="user",
                target_harness="dsh",
                question="HEADLESS_TURN_1 reply only",
                authorization_source="Isolated DSH headless test turn 1",
                workdir=str(tmp / "ws"),
                permission_mode="read-only",
                timeout_sec=90,
            )
            assert r1["status"] == "draft" and "HEADLESS_FIRST_OK" in r1.get("response_text", ""), r1
            sid1 = r1.get("native_session_id")
            assert sid1, r1

            r2 = delegate_headless_task(
                bus,
                sender="user",
                target_harness="dsh",
                thread_id=r1["thread_id"],
                question="HEADLESS_TURN_2 reply only",
                authorization_source="Isolated DSH headless test turn 2",
                workdir=str(tmp / "ws"),
                permission_mode="read-only",
                resume_session=True,
                timeout_sec=90,
            )
            assert r2["status"] == "draft" and "HEADLESS_SECOND_OK" in r2.get("response_text", ""), r2
            assert r2.get("native_session_id") == sid1, (sid1, r2.get("native_session_id"))
            assert any(c["turn"] == 2 and c["prior_1"] and c["model"] == "mesh-hl" for c in srv.calls), srv.calls

            # Turn 3: switch model & reasoning effort (`mesh-hl`/low -> `mesh-hl-pro`/high) on the same resumed session
            patch_path = profile / "cordis.patch.yml"
            before_switch = patch_path.read_text(encoding="utf-8")
            switched = before_switch.replace("    model: mesh-hl\n    reasoningEffort: low", "    model: mesh-hl-pro\n    reasoningEffort: high", 1)
            assert switched != before_switch, "Failed to update headless default model"
            patch_path.write_text(switched, encoding="utf-8")

            r3 = delegate_headless_task(
                bus,
                sender="user",
                target_harness="dsh",
                thread_id=r1["thread_id"],
                question="HEADLESS_TURN_3 reply only",
                authorization_source="Isolated DSH headless test turn 3 model switch",
                workdir=str(tmp / "ws"),
                permission_mode="read-only",
                resume_session=True,
                timeout_sec=90,
            )
            assert r3["status"] == "draft" and "HEADLESS_SWITCHED_OK" in r3.get("response_text", ""), r3
            assert r3.get("native_session_id") == sid1, (sid1, r3.get("native_session_id"))
            assert any(
                c["turn"] == 3 and c["prior_2"] and c["model"] == "mesh-hl-pro" and c["effort"] == "high"
                for c in srv.calls
            ), srv.calls

            un = setup_bridge.uninstall_dsh_integration()
            assert not un["connected"]
            patch_after = (profile / "cordis.patch.yml").read_text(encoding="utf-8")
            assert "agent-default-model" in patch_after and "mesh-hl-pro" in patch_after
            print("PASS DSH headless: install, 3-turn same-session resume + model/effort switch (mesh-hl/low -> mesh-hl-pro/high), uninstall preserved config", flush=True)
        finally:
            srv.shutdown()
            srv.server_close()
            if os.name == "nt" and nm_link.exists():
                try:
                    nm_link.rmdir()
                except OSError:
                    pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
