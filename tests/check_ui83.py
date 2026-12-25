"""Run model provenance, usage and paired-evidence flows with a disposable browser and database."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def run(temp, packaged):
    from soak_console import temporary_profiles
    from check_worktree_ui import start_package
    browser_env = dict(os.environ)
    home = temp / "临时 profile"
    temporary_profiles(home)
    from bridge_bus import BridgeBus
    from bridge_config import STATE_DIR, get_config
    from mesh_evidence import create_claim, build_disagreement_summary
    from mesh_usage import store_usage
    cfg = get_config()
    for key in ("state_dir","db_path","agy_config_dir","dsh_home","codex_home"):
        assert Path(cfg[key]).resolve().is_relative_to(home)
    (STATE_DIR/"agy-turn-state.json").write_text(json.dumps({
        "fixture":{"last_origin":"desktop","last_model":"gemini-4-neon-high",
                   "last_requested_model":"gemini-4-neon-high","last_reported_at":200,
                   "recent_actual":["claude-sonnet-5-5-low","gemini-4-hydrogen-tiered-high"]},
        "older":{"last_origin":"mesh","last_model":"gemini-4-hydrogen-tiered-high","last_reported_at":100}
    }),encoding="utf8")
    with ExitStack() as stack:
        if packaged:
            port = start_package(stack,temp,home)
        else:
            from setup_bridge import install_antigravity_plugin
            from codex_appserver_bridge import get_shared_codex_runtime
            stack.callback(get_shared_codex_runtime()[0].close)
            from bridge_gui import BridgeGUIHandler, MeshHTTPServer
            install_antigravity_plugin()
            BridgeGUIHandler.bus = BridgeBus(str(home/"mesh.db"))
            BridgeGUIHandler.cli_worker = BridgeGUIHandler.codex_worker = SimpleNamespace(enabled=False)
            server = stack.enter_context(MeshHTTPServer(("127.0.0.1",0),BridgeGUIHandler))
            port = server.server_port
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
        bus=BridgeBus(str(home/"mesh.db"))
        bus.register_agent(agent_id="claude-code",display_name="Claude Code",transport="cli_stream")
        mission=bus.create_mission(title="Clock audit",brief={"goal":"Compare two readings",
                 "stage_advice":{"codex":{"proposal":"low","review":"high"}}},
                 participants=["codex","claude-code"])
        other=bus.create_mission(title="Isolated draft",brief={"goal":"Empty"},participants=["codex"])
        ids=[]
        for aid, label, count in (("claude-code","8 MHz",15),("codex","16 MHz",70)):
            msg=bus.send_message(sender="user",recipient=aid,kind="task_request",
                                 body="Inspect clock "+aid,thread_id=mission["thread_id"])
            receipt=bus.send_message(sender=aid,recipient="user",kind="reply",
                body="Original "+label+" <b>scope</b>",thread_id=mission["thread_id"],
                in_reply_to=msg["message_id"])
            assert store_usage(bus,msg["message_id"],aid,dict(tokens=count,usd="0.002",
                               scope="turn" if aid=="claude-code" else "last_request"))
            c=create_claim(bus,mission["mission_id"],source_message_id=receipt["message_id"],
                           claim_text=label,reviewed_by=aid)
            ids.append(c["claim_id"])
        tok_file = STATE_DIR / "ui-session.token"
        boot_tok = tok_file.read_text(encoding="utf-8").strip() if packaged else BridgeGUIHandler.browser_token
        cmd=[shutil.which("node"), ROOT/"tests/ui83_flow.cjs",f"http://127.0.0.1:{port}",
             mission["mission_id"],other["mission_id"],ids[0]]
        subprocess.run(cmd,cwd=ROOT,env={**browser_env,"MESH_BOOTSTRAP_TOKEN":boot_tok},timeout=150,check=True)
        summary=build_disagreement_summary(bus,mission["mission_id"])
        assert len(summary["disagreements"])==1 and summary["counts"]["pending"]==2
        dispute=summary["disagreements"][0]
        assert dispute["claim_pair"]==ids and dispute["verification_method"]=="read PLL"
        assert dispute["positions"][0]["rationale"]=="register evidence"
        assert not build_disagreement_summary(bus,other["mission_id"])["disagreements"]
        assert all(not bus.list_jobs(m["mission_id"]) for m in (mission,other))
        print("PASS desktop model receipts, partial usage, scoped drafts, source links and disputes",
              "packaged" if packaged else "source")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--packaged",action="store_true")
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="mesh-agy-ui-") as d:
        run(Path(d).resolve(),args.packaged)
