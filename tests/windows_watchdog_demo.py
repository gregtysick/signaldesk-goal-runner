"""Explicit, temporary Windows Task Scheduler synthetic recovery demonstration."""
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from build_vault_goal_runner.pilot import Loop, initialize, read_json, save


def main():
    repo = Path(__file__).resolve().parents[1]
    root = Path(os.environ["LOCALAPPDATA"]) / ("bvgr-scheduler-demo-" + uuid.uuid4().hex)
    manifest = read_json(repo / "docs" / "synthetic-manifest.json")
    manifest["profiles"][0]["fixture_behavior"] = "slow"
    initialize(root, manifest, "Owner Work Mode continuation 2026-11-18; Gate B synthetic no-model restart proof", time.time() + 1800)
    script = repo / "src" / "build_vault_goal_runner" / "windows_pilot_watchdog.ps1"
    base = ["powershell.exe", "-NoProfile", "-File", str(script), "-Root", str(root)]
    installed = False
    report = {"root": str(root), "synthetic_only": True, "model_calls": 0, "started_at": time.time()}
    try:
        result = subprocess.run(base + ["-Action", "Install", "-Repository", str(repo), "-Python", sys.executable], capture_output=True, text=True, timeout=30)
        (root / "watchdog-install.log").write_text(result.stdout + result.stderr)
        if result.returncode: raise RuntimeError("watchdog install failed: " + result.stderr)
        installed = True
        deadline = time.time() + 45
        state = None
        while time.time() < deadline:
            state = read_json(root / "runtime.json")
            if state["tasks"]["task-1"]["phase"] == "accepted": break
            time.sleep(.05)
        if state["tasks"]["task-1"]["phase"] != "accepted": raise RuntimeError("scheduler did not accept task 1")
        first_pid = state["controller_pid"]
        # This PID came from the owned unique run, with the scheduler XML retained.
        os.kill(first_pid, 9)
        report["killed_controller_pid"] = first_pid
        report["killed_after_task_1"] = True
        report["killed_at"] = time.time()
        deadline = time.time() + 100
        while time.time() < deadline:
            state = read_json(root / "runtime.json")
            if state["status"] in ("complete", "blocked"): break
            time.sleep(.25)
        if state["status"] != "complete": raise RuntimeError("scheduled recovery did not complete: " + str(state))
        if state["controller_pid"] == first_pid: raise RuntimeError("controller was not replaced")
        if state["calls"] != 6: raise RuntimeError("unexpected or duplicated invocation count")
        loop = Loop(root)
        if loop.accepted()["sequence"] != 3: raise RuntimeError("three review gates not accepted")
        before = loop.artifact_hashes()
        replay = subprocess.run([sys.executable, "-B", "-m", "build_vault_goal_runner", "run", "--root", str(root)], env=dict(os.environ, PYTHONPATH=str(repo / "src")), capture_output=True, text=True, timeout=20)
        if replay.returncode or Loop(root).runtime["calls"] != 6 or Loop(root).artifact_hashes() != before:
            raise RuntimeError("replay duplicated or changed completed work")
        report.update(pass_result=True, resumed_controller_pid=state["controller_pid"], completed_at=time.time(),
                      accepted_tasks=3, agent_invocations=6, replay_unchanged=True, artifacts=before)
    except Exception as exc:
        report.update(pass_result=False, error=str(exc))
        raise
    finally:
        if installed:
            removal = subprocess.run(base + ["-Action", "Remove"], capture_output=True, text=True, timeout=30)
            (root / "watchdog-remove.log").write_text(removal.stdout + removal.stderr)
            report["watchdog_removed"] = removal.returncode == 0
        save(root / "demonstration.json", report)
        print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__": main()
