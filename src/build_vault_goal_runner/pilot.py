"""User-level, single-host engineering loop. Not a hostile-worker security boundary.

Workers propose bounded file contents; only the controller applies them. A separate
reviewer invocation gates dependency advancement. Model dispatch requires a qualified
subscription-only grant; the synthetic adapter makes no provider calls.
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
import uuid
from math import isfinite
from pathlib import Path, PurePosixPath

from .state import EventStore, StateError, _atomic_replace, _encode, _local_lock


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_json(path: Path):
    for attempt in range(6):
        try:
            safe_path(path)
            return json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            code = getattr(exc, "winerror", None)
            transient = code in (5, 32) or (code is None and exc.errno == errno.EACCES)
            if os.name != "nt" or not transient or attempt == 5:
                raise
            time.sleep(0.05)


def safe_path(path: Path) -> Path:
    """Reject existing links/junctions, hardlinked files and nonlocal Windows paths.

    Best effort same-user pilot check, not protection against concurrent path swaps.
    """
    path = Path(os.path.abspath(path))
    if os.name == "nt" and str(path).startswith("\\\\"):
        raise StateError("local drive required")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & 0x400
                or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1)):
            raise StateError(f"linked path rejected: {part}")
    return path


def relative_file(root: Path, name: str) -> Path:
    if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_./-]{1,180}", name)
            or any(p in ("", ".", "..") for p in name.split("/"))
            or PurePosixPath(name).is_absolute()):
        raise StateError("invalid artifact path")
    if os.name == "nt":
        for part in name.split("/"):
            if part.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *[f"COM{i}" for i in range(1, 10)], *[f"LPT{i}" for i in range(1, 10)]} or part.endswith("."):
                raise StateError("reserved Windows path")
    return safe_path(root / name)


def save(path: Path, value) -> None:
    safe_path(path)
    _atomic_replace(path, _encode(value))


def validate(manifest: dict) -> None:
    if "attempt_telemetry" in manifest and type(manifest["attempt_telemetry"]) is not bool:
        raise StateError("attempt_telemetry must be a boolean")
    if (manifest.get("version") != 2 or manifest.get("scope") != "disposable-nonproduction"
            or manifest.get("incremental_spend_ceiling") != 0
            or not isinstance(manifest.get("goal"), str)):
        raise StateError("unsupported manifest or spending policy")
    tasks, profiles = manifest.get("tasks"), manifest.get("profiles")
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 50 or not isinstance(profiles, list) or not profiles:
        raise StateError("tasks and qualified profiles required")
    ids, files = set(), set()
    for task in tasks:
        checks = task.get("checks", [])
        if (not isinstance(checks, list) or any(c not in ("python-syntax", "python-unittest") for c in checks)
                or len(checks) != len(set(checks))
                or type(task.get("minimum_tests", 1)) is not int or not 1 <= task.get("minimum_tests", 1) <= 10000):
            raise StateError("invalid deterministic checks")
        if "python-unittest" in checks:
            runtime = manifest.get("check_runtime")
            if not isinstance(runtime, dict) or not isinstance(runtime.get("executable"), str) or not re.fullmatch(r"[a-f0-9]{64}", str(runtime.get("executable_sha256", ""))):
                raise StateError("pinned check runtime required")
        ident = task.get("id")
        if not isinstance(ident, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", ident) or ident in ids:
            raise StateError("invalid or duplicate task ID")
        if not isinstance(task.get("depends"), list) or any(dep not in ids for dep in task["depends"]):
            raise StateError("dependencies must precede their task")
        ids.add(ident)
        if not isinstance(task.get("outputs"), list) or not task["outputs"]:
            raise StateError("bounded outputs required")
        for name in task["outputs"]:
            relative_file(Path.cwd(), name)
            key = name.casefold()
            if key in files or any(key.startswith(old + "/") or old.startswith(key + "/") for old in files):
                raise StateError("tasks must own disjoint artifact paths")
            files.add(key)
        if (not isinstance(task.get("instruction"), str) or not isinstance(task.get("skills"), list)
                or not all(isinstance(s, str) for s in task["skills"])):
            raise StateError("task instruction and skills required")
    pids = set()
    for profile in profiles:
        if not isinstance(profile.get("id"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", profile["id"]) or profile["id"] in pids:
            raise StateError("invalid profile identity")
        pids.add(profile["id"])
        if (profile.get("adapter") not in ("synthetic", "codex")
                or profile.get("role") not in ("worker", "reviewer")
                or type(profile.get("cost_rank")) is not int
                or not isinstance(profile.get("skills"), list)
                or profile.get("qualified") is not True):
            raise StateError("invalid or unqualified profile")
        if profile["adapter"] == "codex" and (not isinstance(profile.get("model"), str) or not isinstance(profile.get("reasoning"), str)):
            raise StateError("explicit model and reasoning required")
    if (type(manifest.get("max_repairs")) is not int or not 0 <= manifest["max_repairs"] <= 2
            or type(manifest.get("timeout_seconds")) is not int or not 1 <= manifest["timeout_seconds"] <= 300
            or type(manifest.get("max_invocations")) is not int or not 2 <= manifest["max_invocations"] <= 200):
        raise StateError("invalid run limits")


def initialize(root: Path, manifest: dict, approval_source: str, expires_at: float) -> str:
    root = safe_path(root)
    validate(manifest)
    if not approval_source.strip() or not time.time() < expires_at <= time.time() + 86400 * 7:
        raise StateError("approval reference and bounded expiry required")
    root.mkdir()  # exclusive: never adopt an existing directory
    try:
        for name in ("workspace", "runs", "accepted"):
            (root / name).mkdir()
        pin = digest(_encode(manifest))
        save(root / "manifest.json", manifest)
        save(root / "binding.json", {"manifest_sha256": pin, "approval_source": approval_source,
                                    "expires_at": expires_at, "root": str(root), "id": uuid.uuid4().hex})
        save(root / "runtime.json", {"version": 2, "manifest_sha256": pin, "status": "ready",
                                    "tasks": {t["id"]: {"phase": "pending", "attempts": 0, "attempts_version": 1, "repairs": 0, "failures": []} for t in manifest["tasks"]},
                                    "calls": 0, "cooldowns": {}, "updated_at": time.time()})
        EventStore(root / "accepted", lambda: True).initialize()
    except Exception:
        # Preserve interrupted provisioning; never erase ambiguous effects.
        raise
    return pin


class Loop:
    def __init__(self, root: Path):
        self.root = safe_path(root)
        # A prior interrupted checkpoint must be reconciled, not silently
        # treated as a completed or absent write. Keep the temporary bytes.
        if any(p.name.casefold().startswith("runtime.json.") and p.name.casefold().endswith(".tmp")
               for p in self.root.iterdir()):
            raise StateError("interrupted runtime checkpoint requires reconciliation")
        self.manifest = read_json(self.root / "manifest.json")
        validate(self.manifest)
        self.pin = digest(_encode(self.manifest))
        self.binding = read_json(self.root / "binding.json")
        self.runtime = read_json(self.root / "runtime.json")
        self.check()
        self.store = EventStore(self.root / "accepted", self.allowed)

    def allowed(self):
        try:
            self.check()
            return True
        except (StateError, OSError, ValueError):
            return False

    def check(self):
        safe_path(self.root)
        binding = read_json(self.root / "binding.json")
        if (binding != self.binding or binding.get("manifest_sha256") != self.pin
                or binding.get("root") != str(self.root)
                or digest(_encode(read_json(self.root / "manifest.json"))) != self.pin
                or self.runtime.get("manifest_sha256") != self.pin
                or time.time() >= binding.get("expires_at", 0)
                or (self.root / "PAUSE").exists()):
            raise StateError("manifest binding expired, changed, or paused")

    def checkpoint(self, status=None, reason=None):
        self.check()
        if status:
            self.runtime["status"] = status
        if reason is not None:
            self.runtime["reason"] = reason
        self.runtime["updated_at"] = time.time()
        self.runtime["controller_pid"] = os.getpid()
        path = safe_path(self.root / "runtime.json")
        _atomic_replace(path, _encode(self.runtime), retry_check=self.check)
        print(json.dumps({"status": self.runtime["status"], "reason": self.runtime.get("reason", ""),
                          "pid": os.getpid(), "calls": self.runtime["calls"]}), flush=True)

    def artifact_hashes(self):
        result = {}
        for path in safe_path(self.root / "workspace").rglob("*"):
            safe_path(path)
            if path.is_file():
                result[path.relative_to(self.root / "workspace").as_posix()] = digest(path.read_bytes())
        return result

    def accepted(self):
        state = self.store.read()
        for ident, receipt in state["events"].items():
            task_state = self.runtime["tasks"].get(ident)
            if not task_state or receipt.get("manifest_sha256") != self.pin:
                raise StateError("unexpected accepted task")
            response = read_json(self.root / "runs" / receipt["review_run"] / "result.json")
            if digest(_encode(response)) != receipt["review_sha256"] or response.get("accepted") is not True:
                raise StateError("acceptance receipt missing or changed")
            task = next(t for t in self.manifest["tasks"] if t["id"] == ident)
            if task.get("checks"):
                reference = receipt.get("checks")
                if not isinstance(reference, dict):
                    raise StateError("required test acceptance receipt absent")
                check_bytes = relative_file(self.root, reference["path"]).read_bytes()
                checked = json.loads(check_bytes)
                if (digest(check_bytes) != reference["sha256"] or checked.get("passed") is not True
                        or checked.get("checks") != task["checks"]):
                    raise StateError("test acceptance receipt changed or failed")
                for name, pin in checked["artifacts"].items():
                    if digest(relative_file(self.root / "workspace", name).read_bytes()) != pin:
                        raise StateError("tested artifacts changed")
            for name, pin in receipt["artifacts"].items():
                if digest(relative_file(self.root / "workspace", name).read_bytes()) != pin:
                    raise StateError("accepted artifact changed")
            task_state["phase"] = "accepted"  # recover crash after event append
        return state

    def choose(self, task, role):
        now = time.time()
        profiles = [p for p in self.manifest["profiles"] if p["role"] == role
                    and set(task["skills"]).issubset(p["skills"])
                    and self.runtime["cooldowns"].get(p["id"], 0) <= now]
        return min(profiles, key=lambda p: p["cost_rank"], default=None)

    def wait_for_capacity(self, retry_at):
        if type(retry_at) not in (int, float) or not isfinite(retry_at) or retry_at > time.time()+32*86400:
            raise StateError("invalid capacity reset observation")
        for lane in self.manifest["profiles"]:
            if lane["adapter"] == "codex":
                self.runtime["cooldowns"][lane["id"]] = max(time.time()+30, retry_at)
        self.checkpoint("waiting", "subscription capacity unavailable; waiting for provider reset")

    def invoke(self, task, record, role):
        profile = self.choose(task, role)
        if profile is None:
            self.checkpoint("waiting", f"no eligible {role} profile")
            return None
        if self.runtime["calls"] >= self.manifest["max_invocations"]:
            raise StateError("approved invocation limit exhausted")
        if profile["adapter"] == "codex":
            from .codex_adapter import CapacityUnavailable, qualify
            try:
                qualify(self.root, profile, self.pin)  # no call before qualified grant
            except CapacityUnavailable as unavailable:
                # This adapter uses one current ChatGPT login. Do not rotate
                # profiles of that same account to evade an account-wide limit.
                self.wait_for_capacity(unavailable.retry_at)
                return None
        run_id = uuid.uuid4().hex
        run_dir = self.root / "runs" / run_id
        run_dir.mkdir()
        snapshot = {name: relative_file(self.root / "workspace", name).read_bytes().decode("utf-8")
                    for name in self.artifact_hashes()}
        request = {"goal": self.manifest["goal"], "task": task, "role": role,
                   "run_id": run_id, "manifest_sha256": self.pin, "profile": profile,
                   "files": snapshot, "feedback": record.get("feedback", ""),
                   "candidate": record.get("proposal")}
        save(run_dir / "request.json", request)
        record["active_run"] = run_id
        record["started_at"] = time.time()
        record["invocation_before"] = self.artifact_hashes()
        record["phase"] = "running-" + role
        if role == "worker" and record.get("attempts_version") == 1 and type(record.get("attempts_version")) is int:
            attempts = record.get("attempts")
            if type(attempts) is not int or attempts < 0:
                raise StateError("invalid persisted worker attempt count")
            record["attempts"] = attempts + 1
        elif role == "worker" and "attempts_version" in record:
            raise StateError("invalid worker attempt accounting version")
        self.runtime["calls"] += 1
        if self.manifest.get("attempt_telemetry") is True:
            from .adaptive_runtime import begin
            begin(self, task, record, role, run_id, profile)
        self.checkpoint("running", f"{role}: {task['id']} via {profile['id']}")
        command = [sys.executable, "-B", "-m", "build_vault_goal_runner.agent", str(run_dir)]
        before = self.artifact_hashes()
        with (run_dir / "stdout.log").open("xb") as out, (run_dir / "stderr.log").open("xb") as err:
            child_env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONDONTWRITEBYTECODE="1")
            process = subprocess.Popen(command, stdout=out, stderr=err, env=child_env)
            # Agent is a read-only proposal producer. Its unique output is never
            # applied unless this invocation completed and its result is pinned.
            save(run_dir / "process.json", {"pid": process.pid, "started_at": time.time()})
            try:
                code = process.wait(timeout=self.manifest["timeout_seconds"] + 10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
                code = -1
        self.check()
        if self.artifact_hashes() != before:
            raise StateError("worker changed controller-owned artifacts")
        return self.finish_invocation(task, record, role, code)

    def finish_invocation(self, task, record, role, code):
        run_id = record["active_run"]
        run_dir = self.root / "runs" / run_id
        request = read_json(run_dir / "request.json")
        profile = request["profile"]
        result_path = run_dir / "result.json"
        done = read_json(run_dir / "done.json") if (run_dir / "done.json").is_file() else {}
        if self.manifest.get("attempt_telemetry") is True:
            from .adaptive_runtime import finish
            finish(self, task, record, role, code, request, done)
        if (profile["adapter"] == "codex" and code == 3 and done.get("exit") == 3
                and done.get("classification") == "capacity-before-model" and done.get("model_started") is False):
            if (done.get("run_id") != run_id or request.get("manifest_sha256") != self.pin
                    or ((run_dir / "codex.jsonl").exists() and (run_dir / "codex.jsonl").stat().st_size)):
                raise StateError("capacity completion receipt is inconsistent")
            record["failures"].append({"profile": profile["id"], "run": run_id, "exit": 3, "classification": "capacity-before-model"})
            record["phase"] = "pending" if role == "worker" else "review"
            self.wait_for_capacity(done.get("retry_at"))
            return None
        if code != 0 or done.get("exit") != 0 or not result_path.is_file():
            record["failures"].append({"profile": profile["id"], "run": run_id, "exit": code})
            self.runtime["cooldowns"][profile["id"]] = time.time() + 300
            record["phase"] = "pending" if role == "worker" else "review"
            record["feedback"] = f"Previous {role} failed (exit {code}); inspect saved run {run_id}."
            if profile["adapter"] == "codex":
                self.checkpoint("blocked", "Codex outcome/usage requires reconciliation; " + record["feedback"])
            else:
                self.checkpoint("running" if self.choose(task, role) else "waiting", record["feedback"])
            return None
        if done.get("run_id") != run_id or done.get("result_sha256") != digest(result_path.read_bytes()):
            raise StateError("incomplete or changed invocation receipt")
        response = read_json(result_path)
        if (response.get("run_id") != run_id or response.get("manifest_sha256") != self.pin
                or response.get("role") != role or response.get("profile_id") != profile["id"]):
            raise StateError("unbound agent response")
        record[role + "_run"] = run_id
        record[role + "_sha256"] = digest(_encode(response))
        return response

    def apply(self, task, record):
        proposal = record["proposal"]
        files = proposal.get("files")
        if (not isinstance(files, dict) or set(files) != set(task["outputs"])
                or not all(isinstance(v, str) and len(v.encode()) <= 100000 for v in files.values())):
            raise StateError("proposal is outside task output scope")
        for name, content in files.items():
            path = relative_file(self.root / "workspace", name)
            wanted = digest(content.encode())
            actual = digest(path.read_bytes()) if path.exists() else None
            if actual == wanted:
                continue  # recovery after an already-applied write, not a second effect
            if actual != record["before"].get(name):
                raise StateError("unreconciled artifact effect")
            self.check()
            path.parent.mkdir(parents=True, exist_ok=True)
            safe_path(path)
            _atomic_replace(path, content.encode())
        record["phase"] = "review"
        self.checkpoint("running", f"review required: {task['id']}")

    def tick(self):
        with _local_lock(self.root / "controller.lock"):
            try:
                return self._tick_locked()
            except (StateError, ValueError, KeyError, TypeError) as exc:
                # Latch semantic failures while still holding the same lock.
                # Invalid bindings cannot be rewritten and contention never
                # reaches this block.
                try:
                    self.checkpoint("blocked", str(exc))
                except (StateError, OSError, ValueError, KeyError, TypeError):
                    pass
                raise

    def _tick_locked(self):
        self.runtime = read_json(self.root / "runtime.json")
        self.check()
        if self.runtime["status"] == "blocked":
            return "blocked"  # reconciliation must explicitly release this hold
        accepted = self.accepted()
        # Recover only a completed, pinned invocation receipt. Wait for a
        # surviving read-only agent; never launch a duplicate while uncertain.
        for record in self.runtime["tasks"].values():
            if record["phase"].startswith("running-"):
                ident = next(k for k, v in self.runtime["tasks"].items() if v is record)
                task = next(t for t in self.manifest["tasks"] if t["id"] == ident)
                role = record["phase"][len("running-"):]
                done_path = self.root / "runs" / record["active_run"] / "done.json"
                if not done_path.is_file():
                    if time.time() - record["started_at"] > self.manifest["timeout_seconds"] + 30:
                        self.checkpoint("blocked", "interrupted invocation lacks completion receipt; reconcile saved process")
                        return "blocked"
                    self.checkpoint("waiting", "awaiting previous read-only invocation completion")
                    return "waiting"
                if self.artifact_hashes() != record["invocation_before"]:
                    raise StateError("artifact drift during interrupted invocation")
                response = self.finish_invocation(task, record, role, read_json(done_path)["exit"])
                if response is None:
                    return self.runtime["status"]
                if role == "worker":
                    record["proposal"] = response
                    record["before"] = record["invocation_before"]
                    record["phase"] = "applying"
                else:
                    record["review_result"] = response
                    record["phase"] = "review"
                self.checkpoint("running", f"reconciled completed {role}: {ident}")
        for task in self.manifest["tasks"]:
            record = self.runtime["tasks"][task["id"]]
            if task["id"] in accepted["events"]:
                continue
            if not all(dep in accepted["events"] for dep in task["depends"]):
                continue
            if record["phase"] == "pending":
                if "worker_run" not in record and any(relative_file(self.root / "workspace", n).exists() for n in task["outputs"]):
                    raise StateError("unowned existing artifact")
                if record.get("repairs", 0) and record.get("proposal"):
                    for name, content in record["proposal"]["files"].items():
                        path = relative_file(self.root / "workspace", name)
                        if not path.is_file() or digest(path.read_bytes()) != digest(content.encode()):
                            raise StateError("rejected artifact changed before repair")
                result = self.invoke(task, record, "worker")
                if result is None:
                    return self.runtime["status"]
                record["proposal"] = result
                record.pop("approved_review", None)
                record["before"] = self.artifact_hashes()
                record["phase"] = "applying"
                self.checkpoint("running", f"proposal saved: {task['id']}")
            if record["phase"] == "applying":
                self.apply(task, record)
            if record["phase"] == "review":
                result = record.pop("review_result", None)
                if result is None:
                    result = self.invoke(task, record, "reviewer")
                if result is None:
                    return self.runtime["status"]
                if result.get("artifacts") != self.artifact_hashes():
                    raise StateError("review not bound to exact artifact snapshot")
                if result.get("accepted") is not True:
                    if record["repairs"] >= self.manifest["max_repairs"]:
                        self.checkpoint("blocked", f"repair limit: {task['id']}")
                        return "blocked"
                    record["repairs"] += 1
                    record["feedback"] = str(result.get("findings", "Review failed"))
                    record["phase"] = "pending"
                    self.checkpoint("running", f"repair {record['repairs']}: {task['id']}")
                    return "running"
                record["approved_review"] = result
                record["phase"] = "checking"
                self.checkpoint("running", f"checks required: {task['id']}")
            if record["phase"] == "checking":
                result = record["approved_review"]
                if result.get("artifacts") != self.artifact_hashes():
                    raise StateError("artifact drift before deterministic checks")
                from .checks import execute
                checked = execute(self.root, task, self.artifact_hashes(), record["reviewer_run"], self.manifest.get("check_runtime"))
                if result.get("artifacts") != self.artifact_hashes():
                    raise StateError("test execution changed artifacts")
                if checked is not None and checked["passed"] is not True:
                    if record["repairs"] >= self.manifest["max_repairs"]:
                        self.checkpoint("blocked", f"test repair limit: {task['id']}")
                        return "blocked"
                    record["repairs"] += 1
                    record["feedback"] = "Actual deterministic checks failed. Preserve required behavior and assertions; never weaken tests to hide an accepted-dependency defect. " + json.dumps(checked["results"])
                    record["phase"] = "pending"
                    self.checkpoint("running", f"test repair {record['repairs']}: {task['id']}")
                    return "running"
                receipt = {"manifest_sha256": self.pin, "worker_run": record["worker_run"],
                           "review_run": record["reviewer_run"], "review_sha256": record["reviewer_sha256"],
                           "artifacts": {n: result["artifacts"][n] for n in task["outputs"]}}
                if checked is not None:
                    receipt["checks"] = {"path": checked["path"], "sha256": checked["sha256"]}
                self.store.append(task["id"], receipt, accepted["sequence"])
                record["phase"] = "accepted"
                self.checkpoint("running", f"accepted: {task['id']}")
                return "running"
        if len(accepted["events"]) == len(self.manifest["tasks"]):
            self.checkpoint("complete", "all approved tasks independently accepted")
            return "complete"
        raise StateError("no eligible task")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "run", "watch", "status"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--approval-source")
    parser.add_argument("--expires-in", type=int, default=86400)
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--max-ticks", type=int, default=200)
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            if args.manifest is None or not args.approval_source:
                parser.error("init requires --manifest and --approval-source")
            print(initialize(args.root, read_json(args.manifest), args.approval_source, time.time() + args.expires_in))
            return 0
        if args.command == "status":
            loop = Loop(args.root)
            loop.accepted()
            print(json.dumps(loop.runtime, indent=2))
            return 0
        if not 0.1 <= args.interval <= 3600 or not 1 <= args.max_ticks <= 10000:
            parser.error("invalid polling bounds")
        lock_name = "watchdog.lock" if args.command == "watch" else "session.lock"
        with _local_lock(safe_path(args.root / lock_name)):
            for unused in range(args.max_ticks):
                status = Loop(args.root).tick()
                if status == "complete":
                    return 0
                if status == "blocked":
                    return 2
                if status == "waiting" and args.command == "run":
                    return 3
                if args.command == "watch":
                    time.sleep(args.interval)
            return 3
    except (StateError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Goal Runner held: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
