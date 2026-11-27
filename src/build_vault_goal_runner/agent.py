"""Separate proposal/review process; never writes the build workspace."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from .pilot import digest, read_json, save
from .codex_adapter import CapacityUnavailable


def synthetic(request):
    """Explicit deterministic fixture, not an AI agent qualification claim."""
    task = request["task"]
    if request["role"] == "worker":
        behavior = request["profile"].get("fixture_behavior", "good")
        if behavior == "unavailable":
            raise RuntimeError("simulated worker outage")
        if behavior == "slow":
            time.sleep(2)
        files = task["fixture_files"]
        if behavior == "bad-first" and not request["feedback"]:
            files = {name: "incorrect fixture output\n" for name in files}
        return {"files": files}
    expected = task["fixture_files"]
    failures = [name for name, value in expected.items() if request["files"].get(name) != value]
    return {"accepted": not failures, "findings": "Correct these files: " + ", ".join(failures),
            "artifacts": {n: digest(v.encode()) for n, v in request["files"].items()}}


def main():
    directory = Path(sys.argv[1])
    request = read_json(directory / "request.json")
    try:
        if request["profile"]["adapter"] == "synthetic":
            answer = synthetic(request)
        else:
            from .codex_adapter import execute
            answer = execute(request, directory)
        answer.update({"run_id": request["run_id"], "manifest_sha256": request["manifest_sha256"],
                       "role": request["role"], "profile_id": request["profile"]["id"]})
        save(directory / "result.json", answer)
        save(directory / "done.json", {"run_id": request["run_id"], "exit": 0, "pid": os.getpid(),
                                       "result_sha256": digest((directory / "result.json").read_bytes())})
        return 0
    except CapacityUnavailable as exc:
        save(directory / "done.json", {"run_id": request["run_id"], "exit": 3, "pid": os.getpid(),
             "classification": "capacity-before-model", "model_started": False, "retry_at": exc.retry_at})
        return 3
    except Exception as exc:
        save(directory / "done.json", {"run_id": request["run_id"], "exit": 1, "pid": os.getpid(), "error": str(exc)})
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
