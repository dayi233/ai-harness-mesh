"""Run v2.0.0 UI end-to-end flows with a disposable headless Chrome browser and database."""
import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def run(temp: Path, packaged: bool) -> None:
    from soak_console import temporary_profiles
    from check_worktree_ui import start_package

    browser_env = dict(os.environ)
    os.environ["AI_BRIDGE_DISABLE_UPDATE_CHECK"] = "1"
    browser_env["AI_BRIDGE_DISABLE_UPDATE_CHECK"] = "1"
    home = temp / "v2 ui profile"
    temporary_profiles(home)

    from bridge_bus import BridgeBus
    from bridge_config import STATE_DIR
    from mesh_evidence import add_ledger_entry, create_claim
    from mesh_workflows_v2 import list_pipeline_stages, list_subtasks

    with ExitStack() as stack:
        if packaged:
            port = start_package(stack, temp, home)
        else:
            from bridge_gui import BridgeGUIHandler, MeshHTTPServer
            from codex_appserver_bridge import get_shared_codex_runtime
            from setup_bridge import install_antigravity_plugin, install_codex_integration, install_dsh_integration

            stack.callback(get_shared_codex_runtime()[0].close)
            (home / "codex").mkdir(parents=True, exist_ok=True)
            (home / "dsh" / "profiles" / "web").mkdir(parents=True, exist_ok=True)
            (home / "dsh" / "profiles" / "web" / "cordis.patch.yml").write_text("# test\n", encoding="utf-8")
            install_antigravity_plugin()
            install_codex_integration()
            install_dsh_integration()
            BridgeGUIHandler.bus = BridgeBus(str(home / "mesh.db"))
            BridgeGUIHandler.cli_worker = BridgeGUIHandler.codex_worker = SimpleNamespace(enabled=False)
            server = stack.enter_context(MeshHTTPServer(("127.0.0.1", 0), BridgeGUIHandler))
            port = server.server_port
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)

        from bridge_config import save_overrides
        save_overrides({"agy_autodispatch": True})
        bus = BridgeBus(str(home / "mesh.db"))
        for aid in ("codex", "dsh", "antigravity"):
            bus.touch_presence(aid, status="online", note="ui-e2e")
        # Inject an outdated plugin handshake for DSH to verify prominent version_drift UI banner
        bus.record_adapter_handshake(
            "dsh",
            protocol_version="2.0",
            adapter_version="1.8.3",
            runtime_plugin_version="1.8.3",
            transport="dsh_plugin",
            capabilities={"streaming": True, "mid_turn_cancel": True, "worktree_write": True},
        )

        # Mission 1: Pipeline
        pipe_m = bus.create_mission(title="V2 Pipeline UI", brief={"goal": "Verify custom stage editor"}, participants=["codex", "dsh"])
        bus.save_mission_policy(pipe_m["mission_id"], workflow_mode="pipeline", auto_advance=False, include_review=False)

        # Mission 2: Master-Slave
        ms_m = bus.create_mission(title="V2 MasterSlave UI", brief={"goal": "Verify subtask lifecycle"}, participants=["codex", "dsh"])
        bus.save_mission_policy(ms_m["mission_id"], workflow_mode="master_slave", auto_advance=False, include_review=False, preferred_lead="codex")

        # Mission 3: Dispute Arbitration
        arb_m = bus.create_mission(title="V2 Arbitration UI", brief={"goal": "Verify arbitration modal"}, participants=["antigravity", "codex", "dsh"])
        bus.save_mission_policy(arb_m["mission_id"], workflow_mode="dispute_arbitration", auto_advance=False, include_review=True)
        m1 = bus.send_message(sender="codex", recipient="user", kind="proposal", thread_id=arb_m["thread_id"], body="TIM2 period is 1ms")
        m2 = bus.send_message(sender="dsh", recipient="user", kind="proposal", thread_id=arb_m["thread_id"], body="TIM2 period is 10ms")
        c1 = create_claim(bus, arb_m["mission_id"], source_message_id=m1["message_id"], claim_text="1ms period", reviewed_by="codex")
        c2 = create_claim(bus, arb_m["mission_id"], source_message_id=m2["message_id"], claim_text="10ms period", reviewed_by="dsh")
        dispute = add_ledger_entry(
            bus,
            arb_m["mission_id"],
            category="disagreement",
            summary="TIM2 period conflict",
            author="user",
            claim_pair=[c1["claim_id"], c2["claim_id"]],
            verification_method="Compute 72MHz/(72*1000)",
        )

        tok_file = STATE_DIR / "ui-session.token"
        boot_tok = tok_file.read_text(encoding="utf-8").strip() if packaged else BridgeGUIHandler.browser_token
        cmd = [
            shutil.which("node"),
            str(ROOT / "tests" / "v2_ui_flow.cjs"),
            f"http://127.0.0.1:{port}",
            pipe_m["mission_id"],
            ms_m["mission_id"],
            arb_m["mission_id"],
            dispute["entry_id"],
            str(STATE_DIR),
        ]
        subprocess.run(cmd, cwd=ROOT, env={**browser_env, "MESH_BOOTSTRAP_TOKEN": boot_tok}, timeout=150, check=True)

        # Verify persisted DB state produced by the browser UI actions
        stages = list_pipeline_stages(bus, pipe_m["mission_id"])
        assert len(stages) == 2 and stages[0]["name"] == "硬件引脚核对" and stages[0]["status"] == "running", stages
        subs = list_subtasks(bus, ms_m["mission_id"])
        assert subs["counts"]["completed"] == 1 and subs["counts"]["cancelled"] == 1, subs
        arb_stages = list_pipeline_stages(bus, arb_m["mission_id"])
        assert any(s["stage_type"] == "arbitration" and s["status"] == "running" for s in arb_stages), arb_stages
        print("PASS v2.0 UI E2E (capabilities, drift, zip bundle, custom stages, subtasks, arbitration)", "packaged" if packaged else "source")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--packaged", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="mesh-v2-ui-") as d:
        run(Path(d).resolve(), args.packaged)
