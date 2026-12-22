"""Native clients, loopback model fixtures and real, isolated Git changes."""
from pathlib import Path
import subprocess
import sys
import threading
from unittest.mock import patch

from bridge_missions import approve_charter
from mesh_recovery import snapshot_directory
import mesh_worktree as wt
import codex_appserver_bridge as cb
from check_codex_worktree import MARKER


def run(bus, tmp, ro, before, listener, local, mock, write_probe, wait):
    mock.observe = None
    local.observe = None
    for scenario in ("independent","conflict","exit"):
        repo = tmp/("two writers "+scenario)
        print("Native pair",scenario,flush=True)
        areas = {"codex":repo/"hardware","dsh":repo/("hardware" if scenario=="conflict" else "software")}
        for area in set(areas.values()):
            area.mkdir(parents=True)
            (area/"baseline.md").write_text("unchanged\n",encoding="utf8")
        (repo/"owner.md").write_text("clean\n",encoding="utf8")
        (repo/"test_delivery.py").write_text(
            "import unittest\nfrom pathlib import Path\nclass Integration(unittest.TestCase):\n"
            "    def test_files(self):\n"
            "        self.assertEqual(Path('owner.md').read_text(),'local edit\\n')\n"
            "        self.assertEqual(Path('hardware/baseline.md').read_text(),'unchanged\\n')\n"
            + ("        self.assertFalse(Path('hardware/mesh-codex-ok.txt').exists())\n"
               if scenario=="exit" else
               "        self.assertEqual(Path('hardware/mesh-codex-ok.txt').read_text().strip(),'CODEX OK')\n")
            + ("" if scenario=="conflict" else
               "        self.assertEqual(Path('software/mesh-dsh-ok.txt').read_text().strip(),'DSH OK')\n"),
            encoding="utf8")
        def git(*args):
            return subprocess.check_output(["git","-C",str(repo),*args],stderr=subprocess.STDOUT,timeout=20)
        git("init")
        git("add",".")
        git("-c","user.name=Mesh QA","-c","user.email=qa@example.invalid",
            "-c","commit.gpgsign=false","commit","-m","fixture")
        (repo/"owner.md").write_text("local edit\n",encoding="utf8")
        dirty=git("diff","--binary")
        assert dirty
        m=bus.create_mission(title="Paired local validation",participants=["codex","dsh"],brief={
            "goal":"Write one marker only in your isolated subdirectory.",
            "workdir":str(repo),
            "mounts":[dict(path=str(repo),mode="RW"),dict(path=str(ro),mode="RO")]})
        mid=m["mission_id"]
        approve_charter(bus,mid,lead="codex",members=[
            dict(agent=a,role="Fixture writer",allowed_write_paths=[str(area)]) for a,area in areas.items()])
        trees={a:wt.provision_member_worktree(bus,mid,a) for a in areas}
        folders={a:Path(trees[a]["worktree_path"])/area.name for a,area in areas.items()}
        assert folders["codex"]!=folders["dsh"]
        local.calls=0
        local.workdir=folders["codex"]
        write_probe.clear()
        marker=MARKER if scenario=="conflict" else "mesh-dsh-ok.txt"
        write_probe.update(folder=folders["dsh"],marker=marker)
        def send(a):
            return wt.dispatch_member_worktree(bus,mid,a,worktree_id=trees[a]["worktree_id"])["message_id"]
        def receipt(a,request):
            assert wait(lambda:bus.find_reply(request) or bus.find_delivery_failure(request,a),40),a
            assert not bus.find_delivery_failure(request,a) and bus.find_reply(request),a
        def listing():
            return wt.list_mission_worktrees(bus,mid,include_diff=True)
        def view(a):
            return next(row for row in listing()["worktrees"] if row["agent_id"]==a)
        def adopt(a):
            row=view(a)
            assert row["can_adopt"],(a,row["dispatch_state"],row["out_of_scope_files"])
            return wt.adopt_worktree(bus,mid,a,preview_id=row["preview_id"])
        # Only interrupt the disposable app-server, after it has actually written
        # a private change and before returning the model's final response.
        interrupted=threading.Event()
        both_busy=threading.Barrier(2,timeout=35)
        def codex_turn(_):
            if local.calls==1 and scenario!="conflict":
                both_busy.wait()
            if local.calls==2 and scenario=="exit" and (folders["codex"]/MARKER).is_file():
                cb.get_shared_codex_runtime()[0].interrupt()
                interrupted.set()
                return True
            return False
        def dsh_turn(_):
            if not write_probe.get("sent") and scenario!="conflict":
                both_busy.wait()
        local.observe=codex_turn
        mock.observe=dsh_turn
        cx=send("codex")
        if scenario=="conflict":
            try:
                send("dsh")
            except ValueError as e:
                assert "重叠" in str(e)
            else:
                raise AssertionError("overlap must be coordinated before a second dispatch")
        else:
            ds=send("dsh")
        with patch.object(cb.LOGGER,"exception") as errors:
            listener.poll_once(bus)
        if scenario=="exit":
            assert interrupted.is_set() and bus.find_delivery_failure(cx,"codex")
            assert not bus.find_reply(cx) and errors.called
        else:
            receipt("codex",cx)
        if scenario=="conflict":
            ds=send("dsh")
        receipt("dsh",ds)
        assert local.calls==2
        assert (folders["codex"]/MARKER).read_text().strip()=="CODEX OK"
        assert (folders["dsh"]/marker).read_text().strip()=="DSH OK"
        assert not (areas["codex"]/MARKER).exists() and not (areas["dsh"]/marker).exists()
        assert git("diff","--binary")==dirty and snapshot_directory(ro)==before
        if scenario=="exit":
            assert not view("codex")["can_adopt"]
            wt.discard_worktree(bus,mid,"codex",final_status="abandoned")
            assert not folders["codex"].exists()
        else:
            if scenario=="conflict":
                assert ("hardware/"+MARKER) in listing()["conflicts"]["overlapping_files"]
            assert adopt("codex")["ok"]
        if scenario=="conflict":
            row=view("dsh")
            result=wt.adopt_worktree(bus,mid,"dsh",preview_id=row["preview_id"])
            assert not result["ok"] and result["conflict"]
            wt.discard_worktree(bus,mid,"dsh",final_status="rejected")
        else:
            assert adopt("dsh")["ok"]
        check=wt.run_worktree_tests(bus,mid,command=f'"{sys.executable}" -m unittest test_delivery',target="main")
        assert check["passed"],check.get("error")
        for agent in (["dsh"] if scenario=="exit" else ["codex"] if scenario=="conflict" else ["dsh","codex"]):
            assert wt.rollback_worktree(bus,mid,agent)["ok"]
        assert not (areas["codex"]/MARKER).exists() and not (areas["dsh"]/marker).exists()
        assert git("diff","--binary")==dirty and snapshot_directory(ro)==before
        assert not git("ls-files","--others","--exclude-standard")
        assert (repo/"owner.md").read_text()=="local edit\n"
        print("PASS native clients",scenario,"review, unified test, rollback, user edits and RO intact",flush=True)
        write_probe.clear()
        local.observe = mock.observe = None
        local.workdir = None
