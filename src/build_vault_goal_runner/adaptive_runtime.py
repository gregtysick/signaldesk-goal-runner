"""Optional raw invocation telemetry for the existing pilot controller."""
from __future__ import annotations

import json
import math
import re

from .adaptive import COUNTERS, DURATIONS, append_attempt, validate_attempt
from .pilot import digest, read_json, safe_path
from .state import StateError, _encode


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _hash(value):
    return digest(_encode(value))


def _context(loop, task, record, role, run_id, profile):
    if (type(task) is not dict or not _text(task.get("id"))
            or loop.runtime.get("tasks", {}).get(task["id"]) is not record
            or task not in loop.manifest.get("tasks", [])
            or role not in ("worker", "reviewer")
            or not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id)
            or record.get("active_run") != run_id
            or type(profile) is not dict or profile.get("role") != role
            or profile not in loop.manifest.get("profiles", [])
            or not _text(loop.binding.get("id")) or not _text(loop.pin)):
        raise StateError("invalid telemetry invocation context")
    identity = profile.get("telemetry")
    if type(identity) is not dict or any(not _text(identity.get(k)) for k in ("actor", "account", "runtime")):
        raise StateError("explicit telemetry identity required")
    if (type(record.get("repairs")) is not int or not 0 <= record["repairs"] <= 2
            or type(record.get("started_at")) not in (int, float)
            or not math.isfinite(record["started_at"]) or record["started_at"] < 0):
        raise StateError("invalid telemetry counters or start")
    return identity


def begin(loop, task, record, role, run_id, profile):
    loop.check()
    _context(loop, task, record, role, run_id, profile)
    if record.get("phase") != "running-" + role:
        raise StateError("telemetry start phase mismatch")
    request = read_json(safe_path(loop.root / "runs" / run_id / "request.json"))
    if (type(request) is not dict or request.get("run_id") != run_id
            or request.get("manifest_sha256") != loop.pin or request.get("role") != role
            or request.get("profile") != profile or request.get("task") != task):
        raise StateError("telemetry request mismatch")
    count = record.get("telemetry_count", 0)
    if type(count) is not int or count < 0:
        raise StateError("invalid telemetry ordinal")
    old = record.get("telemetry_active")
    if old is not None and type(old) is not dict:
        raise StateError("invalid active telemetry")
    if old and old.get("run_id") == run_id:
        expected = {"run_id": run_id, "ordinal": count, "role": role,
                    "started_at": record["started_at"], "profile_hash": _hash(profile),
                    "request_hash": _hash(request), "repair_count": record["repairs"]}
        if old != expected or count < 1:
            raise StateError("conflicting telemetry reentry")
        return
    if old:
        ledger = safe_path(loop.root / "adaptive-attempts.json")
        if not ledger.is_file():
            raise StateError("previous telemetry is unfinished")
        from .adaptive import _read_ledger
        prior = _read_ledger(ledger).get(old.get("run_id"))
        if (prior is None or old.get("ordinal") != count
                or prior.get("attempt_number") != count or prior.get("task_id") != task["id"]):
            raise StateError("previous telemetry is unfinished")
    elif count:
        raise StateError("telemetry ordinal lacks active context")
    count += 1
    record["telemetry_count"] = count
    record["telemetry_active"] = {"run_id": run_id, "ordinal": count, "role": role,
                                  "started_at": record["started_at"], "profile_hash": _hash(profile),
                                  "request_hash": _hash(request), "repair_count": record["repairs"]}


def _usage(path):
    values = {"input_tokens": None, "cached_tokens": None, "output_tokens": None,
              "reasoning_tokens": None}
    if not path.exists():
        return values
    safe_path(path)
    completed = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            if type(event) is not dict:
                raise ValueError("event is not an object")
            if event.get("type") == "turn.completed":
                completed.append(event)
        if len(completed) > 1:
            raise ValueError("multiple completions")
        if completed:
            usage = completed[0].get("usage")
            if type(usage) is not dict:
                raise ValueError("invalid usage")
            for source, target in (("input_tokens", "input_tokens"),
                                   ("cached_input_tokens", "cached_tokens"),
                                   ("output_tokens", "output_tokens"),
                                   ("reasoning_output_tokens", "reasoning_tokens")):
                if source in usage:
                    value = usage[source]
                    if type(value) is not int or value < 0:
                        raise ValueError("invalid token count")
                    values[target] = value
    except (ValueError, UnicodeError, OSError) as exc:
        raise StateError("invalid Codex JSONL telemetry") from exc
    return values


def finish(loop, task, record, role, code, request, done):
    loop.check()
    run_id = record.get("active_run")
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise StateError("no active telemetry run")
    if type(request) is not dict or type(request.get("profile")) is not dict:
        raise StateError("missing telemetry request")
    profile = request["profile"]
    identity = _context(loop, task, record, role, run_id, profile)
    active = record.get("telemetry_active")
    count = record.get("telemetry_count")
    if (type(active) is not dict or type(count) is not int or count < 1
            or active.get("run_id") != run_id or active.get("ordinal") != count
            or active.get("role") != role or active.get("started_at") != record["started_at"]
            or active.get("profile_hash") != _hash(profile)
            or active.get("request_hash") != _hash(request)
            or active.get("repair_count") != record["repairs"]
            or request.get("run_id") != run_id or request.get("manifest_sha256") != loop.pin
            or request.get("role") != role or request.get("task") != task):
        raise StateError("telemetry checkpoint mismatch")
    directory = safe_path(loop.root / "runs" / run_id)
    done_path = safe_path(directory / "done.json")
    request_path = safe_path(directory / "request.json")
    if (not done_path.is_file() or not request_path.is_file()
            or read_json(request_path) != request or read_json(done_path) != done
            or type(done) is not dict or done.get("run_id") != run_id
            or type(code) is not int or type(done.get("exit")) is not int or done["exit"] != code):
        raise StateError("missing or inconsistent completion receipt")
    if code == 0:
        result_path = safe_path(directory / "result.json")
        if not result_path.is_file() or done.get("result_sha256") != digest(result_path.read_bytes()):
            raise StateError("result receipt mismatch")
        response = read_json(result_path)
        if (type(response) is not dict or response.get("run_id") != run_id
                or response.get("manifest_sha256") != loop.pin or response.get("role") != role
                or response.get("profile_id") != profile.get("id")):
            raise StateError("unbound result")
    ended = done_path.stat().st_mtime
    usage = {k: None for k in ("input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens")}
    jsonl = safe_path(directory / "codex.jsonl")
    if profile.get("adapter") == "codex":
        usage = _usage(jsonl)
    capacity = (profile.get("adapter") == "codex" and code == 3
                and done.get("classification") == "capacity-before-model"
                and done.get("model_started") is False)
    if capacity:
        if jsonl.exists() and jsonl.stat().st_size:
            raise StateError("capacity receipt has model output")
        usage.update(input_tokens=0, output_tokens=0)
    observed_capacity = None
    account_path = safe_path(directory / "account-before.json")
    if account_path.exists():
        account = read_json(account_path)
        if type(account) is not dict or (account.get("limits") is not None and type(account["limits"]) is not dict):
            raise StateError("invalid account observation")
        observed_capacity = account.get("limits")
    model = profile.get("model") if profile.get("adapter") == "codex" else "synthetic-fixture"
    effort = profile.get("reasoning") if profile.get("adapter") == "codex" else "synthetic-fixture"
    attempt = {"run_id": run_id, "goal_id": loop.binding["id"], "task_id": task["id"],
               "input_revision": _hash(request), "acceptance_revision": loop.pin,
               "task_class": task.get("task_class", "unknown"), "difficulty": task.get("difficulty", "unknown"),
               "actor": identity["actor"], "runtime": identity["runtime"], "account": identity["account"],
               "requested_model": model, "requested_effort": effort,
               "observed_model": "unknown", "observed_effort": "unknown",
               "attempt_number": count, "repair_count": active["repair_count"],
               "started_at": active["started_at"], "ended_at": ended,
               "failure_class": "quota" if capacity else ("none" if code == 0 else "unknown"),
               "verdict": "unknown", "independent_verified": None,
               "reviewer_id": None, "review_hash": None, "evidence_ref": None,
               "artifact_hashes": None, "event_ref": str(done_path),
               "observed_capacity": observed_capacity, "escalation_reason": record.get("escalation_reason"),
               "model_started": False if capacity else None}
    attempt.update({key: None for key in (*COUNTERS, *DURATIONS)})
    attempt.update(usage)
    attempt["wall_seconds"] = ended - active["started_at"]
    validate_attempt(attempt)
    return append_attempt(loop.root, attempt)
