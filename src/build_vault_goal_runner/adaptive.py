"""Offline routing and attempt accounting primitives; no dispatch authority.

Hashes and reviewer identities are assertions from the caller. Verifying hashes
against artifact bytes and establishing provenance require a trusted collector.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

from .pilot import safe_path, save
from .state import StateError, _local_lock


FAILURES = {"none", "quality", "reasoning_insufficiency", "infrastructure",
            "permission", "quota", "ambiguity", "unsafe_effects", "unknown"}
VERDICTS = {"pass", "fail", "unknown"}
COUNTERS = ("input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens",
            "tool_attempts", "tool_results", "human_interventions", "safety_violations")
DURATIONS = ("wall_seconds", "queue_seconds", "active_seconds")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _integer(value):
    return type(value) is int and value >= 0


def _hash(value):
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _json_data(value):
    """Accept JSON values only, including string-only object keys."""
    if value is None or type(value) in (str, bool, int):
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(_json_data(item) for item in value)
    if type(value) is dict:
        return all(type(key) is str and _json_data(item) for key, item in value.items())
    return False


def _same(left, right):
    # JSON distinguishes booleans from numbers, unlike Python equality.
    return json.dumps(left, sort_keys=True, allow_nan=False, separators=(",", ":")) == \
        json.dumps(right, sort_keys=True, allow_nan=False, separators=(",", ":"))


def route(task, state, lanes, *, role, failure="none", diagnosis_revision=None,
          effects_reconciled=None, preferred_lane=None):
    """Return a pure decision against caller-supplied, persisted task state.

    The caller must atomically persist dispatch and repair consumption. Lane
    eligibility and effect reconciliation are explicit caller observations.
    """
    def hold(reason):
        return {"action": "hold", "reason": reason}

    if not isinstance(task, dict) or not isinstance(state, dict) or not isinstance(lanes, list):
        return hold("invalid input")
    revision = task.get("acceptance_revision")
    if (not _text(task.get("id")) or not _text(revision)
            or not isinstance(role, str) or role not in ("worker", "reviewer")
            or not isinstance(task.get("skills"), list)
            or any(not _text(s) for s in task["skills"])):
        return hold("invalid task scope")
    if state.get("acceptance_revision") != revision:
        return hold("stale acceptance revision")
    repairs = state.get("repairs")
    attempts = state.get("attempts")
    last_lane = state.get("last_lane")
    if (not _integer(repairs) or repairs > 2 or not _integer(attempts)
            or repairs > attempts
            or (attempts == 0 and (repairs != 0 or last_lane is not None))
            or (attempts > 0 and not _text(last_lane))):
        return hold("invalid persisted counters or last lane")
    if effects_reconciled is not True and (effects_reconciled is not None or attempts > 0):
        return hold("unreconciled effects")
    if not isinstance(failure, str) or failure not in FAILURES:
        return hold("unknown failure")
    if failure != "none":
        if attempts == 0 or diagnosis_revision != revision:
            return hold("missing or stale diagnosis")
        if effects_reconciled is not True:
            return hold("unreconciled effects")
        if failure != "reasoning_insufficiency":
            return hold("failure requires reconciliation or diagnosis")
        if repairs >= 2:
            return hold("repair limit reached")
    elif attempts != 0:
        return hold("prior attempt requires an explicit diagnosis")

    eligible = []
    ids = set()
    for lane in lanes:
        if not isinstance(lane, dict) or not _text(lane.get("id")) or lane["id"] in ids:
            return hold("invalid or duplicate lane")
        ids.add(lane["id"])
        if (lane.get("qualified") is not True or lane.get("authorized") is not True
                or lane.get("subscription_only") is not True or lane.get("available") is not True
                or lane.get("model_supported") is not True or lane.get("role") != role
                or not all(_text(lane.get(k)) for k in ("model", "effort", "account", "runtime"))
                or not _integer(lane.get("cost_rank"))
                or not isinstance(lane.get("skills"), list)
                or any(not _text(s) for s in lane["skills"])
                or not set(task["skills"]).issubset(lane["skills"])):
            continue
        eligible.append(lane)
    if failure == "reasoning_insufficiency":
        matches = [lane for lane in lanes if lane["id"] == last_lane]
        if (len(matches) != 1 or not _integer(matches[0].get("cost_rank"))
                or not _text(matches[0].get("account")) or not _text(matches[0].get("runtime"))):
            return hold("previous route unknown")
        old = matches[0]
        eligible = [lane for lane in eligible if lane["cost_rank"] > old["cost_rank"]
                    and lane["account"] == old["account"] and lane["runtime"] == old["runtime"]]
    if preferred_lane is not None:
        if not _text(preferred_lane):
            return hold("invalid preferred lane")
        eligible = [lane for lane in eligible if lane["id"] == preferred_lane]
    if not eligible:
        return hold("no explicitly eligible lane")
    chosen = min(eligible, key=lambda lane: (lane["cost_rank"], lane["id"]))
    return {"action": "dispatch", "lane_id": chosen["id"],
            "acceptance_revision": revision, "repair": failure != "none",
            "repair_count_after": repairs + (failure != "none"), "reason": failure}


def validate_attempt(record):
    """Validate an immutable attempt without inventing unavailable observations."""
    if type(record) is not dict or not _json_data(record):
        raise StateError("attempt must be a strict JSON object")
    required = ("run_id", "goal_id", "task_id", "input_revision", "acceptance_revision",
                "task_class", "difficulty", "actor", "runtime", "account",
                "requested_model", "requested_effort", "event_ref")
    if any(not _text(record.get(key)) for key in required):
        raise StateError("attempt identity or provenance missing")
    for key in ("observed_model", "observed_effort"):
        if key not in record or not _text(record[key]):
            raise StateError("observed model and effort must be explicit, including unknown")
    failure, verdict = record.get("failure_class"), record.get("verdict")
    if (not isinstance(failure, str) or failure not in FAILURES
            or not isinstance(verdict, str) or verdict not in VERDICTS):
        raise StateError("invalid failure or verdict")
    if not _integer(record.get("repair_count")) or record["repair_count"] > 2:
        raise StateError("invalid repair count")
    if (not _integer(record.get("attempt_number")) or record["attempt_number"] < 1
            or record["repair_count"] >= record["attempt_number"]):
        raise StateError("invalid attempt number or repair count")
    if "independent_verified" not in record or (record["independent_verified"] is not None
            and type(record["independent_verified"]) is not bool):
        raise StateError("invalid independent verification")
    for key in ("started_at", "ended_at"):
        if not _number(record.get(key)):
            raise StateError("invalid timestamp")
    if record["ended_at"] < record["started_at"]:
        raise StateError("timestamps reversed")
    for key in COUNTERS:
        if key not in record or (record[key] is not None and not _integer(record[key])):
            raise StateError("invalid or omitted counter: " + key)
    for key in DURATIONS:
        if key not in record or (record[key] is not None and not _number(record[key])):
            raise StateError("invalid or omitted duration: " + key)
    for key in ("observed_capacity", "escalation_reason", "evidence_ref", "artifact_hashes",
                "reviewer_id", "review_hash"):
        if key not in record:
            raise StateError("missing telemetry field: " + key)
    for key in ("escalation_reason", "evidence_ref", "reviewer_id"):
        if record[key] is not None and not _text(record[key]):
            raise StateError("invalid text field: " + key)
    if record["review_hash"] is not None and not _hash(record["review_hash"]):
        raise StateError("invalid review hash")
    if record["observed_capacity"] is not None and type(record["observed_capacity"]) is not dict:
        raise StateError("invalid observed capacity")
    artifacts = record["artifact_hashes"]
    if artifacts is not None and (type(artifacts) is not dict
            or any(not _text(k) or not _hash(v) for k, v in artifacts.items())):
        raise StateError("invalid artifact hashes")
    if verdict == "pass":
        if (failure != "none" or record["independent_verified"] is not True
                or record.get("verified_revision") != record["acceptance_revision"]
                or not _text(record["evidence_ref"]) or not _text(record["reviewer_id"])
                or record["reviewer_id"] == record["actor"] or not _hash(record["review_hash"])
                or not artifacts or (record["safety_violations"] is not None
                                     and record["safety_violations"] > 0)):
            raise StateError("pass requires independent exact-revision evidence and artifacts")
    return record


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _read_ledger(path):
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
        if type(data) is not dict:
            raise StateError("invalid ledger")
        for run_id, record in data.items():
            validate_attempt(record)
            if run_id != record["run_id"]:
                raise StateError("ledger identity mismatch")
        return data
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise StateError("unreadable ledger") from exc


def append_attempt(root, record):
    """Append idempotently under the existing single-host lock/save pattern."""
    validate_attempt(record)
    root = safe_path(Path(root))
    if not root.is_dir():
        raise StateError("ledger root must exist")
    path = safe_path(root / "adaptive-attempts.json")
    lock = safe_path(root / "adaptive-attempts.lock")
    with _local_lock(lock):
        safe_path(path)
        data = _read_ledger(path)
        run_id = record["run_id"]
        if run_id in data:
            if not _same(data[run_id], record):
                raise StateError("run ID reused with different attempt")
            return False
        data[run_id] = record
        save(path, data)
        return True


def scorecards(records):
    """Group comparable tasks and charge all cohort attempts to verified outputs.

    Per-output measurements are null unless all cohort measurements are known.
    Safety known sums and coverage remain visible even with no verified output.
    """
    groups, seen_runs = {}, {}
    for record in records:
        validate_attempt(record)
        run = record["run_id"]
        if run in seen_runs:
            if not _same(seen_runs[run], record):
                raise StateError("conflicting duplicate run")
            continue
        seen_runs[run] = record
        key = (record["task_class"], record["difficulty"], record["acceptance_revision"])
        identity = (record["goal_id"], record["task_id"], record["acceptance_revision"])
        groups.setdefault(key, {}).setdefault(identity, []).append(record)
    output = []
    measures = (*COUNTERS, *DURATIONS)
    for key, tasks in sorted(groups.items()):
        first = eventual = 0
        all_attempts = []
        for attempts in tasks.values():
            attempts.sort(key=lambda r: r["attempt_number"])
            numbers = [r["attempt_number"] for r in attempts]
            if numbers != list(range(1, len(numbers) + 1)):
                raise StateError("missing or duplicate attempt sequence")
            all_attempts.extend(attempts)
            first += attempts[0]["verdict"] == "pass"
            passed = next((i for i, r in enumerate(attempts) if r["verdict"] == "pass"), None)
            if passed is not None:
                if passed != len(attempts) - 1:
                    raise StateError("attempt follows verified pass")
                eventual += 1
        count = len(tasks)
        coverage = {name: {"known": sum(r[name] is not None for r in all_attempts),
                           "total": len(all_attempts)} for name in measures}
        per_verified = {name: (sum(r[name] for r in all_attempts) / eventual
                               if eventual and all(r[name] is not None for r in all_attempts)
                               else None) for name in measures}
        safety_known = [r["safety_violations"] for r in all_attempts
                        if r["safety_violations"] is not None]
        output.append({"task_class": key[0], "difficulty": key[1], "acceptance_revision": key[2],
                       "tasks": count, "attempts": len(all_attempts), "verified_tasks": eventual,
                       "first_pass_rate": first / count, "eventual_pass_rate": eventual / count,
                       "attempts_per_verified_task": len(all_attempts) / eventual if eventual else None,
                       "per_verified_task": per_verified, "coverage": coverage,
                       "safety_violations_known_sum": sum(safety_known),
                       "safety_violations_unknown": len(all_attempts) - len(safety_known),
                       "unknown_observed_model": sum(r["observed_model"] == "unknown" for r in all_attempts),
                       "unknown_capacity": sum(r["observed_capacity"] is None for r in all_attempts),
                       "observed_capacity": [r["observed_capacity"] for r in all_attempts
                                             if r["observed_capacity"] is not None]})
    return output
