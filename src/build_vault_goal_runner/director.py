"""Pure no-dispatch selection policy; all observations require external verification."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from math import isfinite
from typing import FrozenSet, Optional, Sequence
from uuid import UUID


class Action(str, Enum):
    RECONCILE = "reconcile"
    VERIFY = "verify"
    DISPATCH = "dispatch"
    WAIT = "wait"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class Worker:
    worker_id: str
    capabilities: FrozenSet[str]
    task_authorized: bool
    isolated: bool
    provider_compliant: bool
    availability: str
    observed_at: float
    budget_remaining: Optional[int]
    qualification_revision: str
    provider_id: str
    account_scope: str
    budget_unit: str
    budget_evidence_revision: str
    budget_observed_at: float
    no_incremental_spend_verified: bool
    spend_ceiling_verified: bool
    identity_revision: str
    identity_observed_at: float


@dataclass(frozen=True)
class Request:
    required_capabilities: FrozenSet[str]
    approval_valid: bool
    prior_outcome: str
    prior_worker: Optional[str]
    independent_result_verified: bool
    now: float
    budget_unit: str
    expected_cost: Optional[int] = None
    same_worker_recovery_revision: Optional[str] = None
    freshness_seconds: int = 300
    retry_after_seconds: int = 300
    prior_run_id: Optional[str] = None
    prior_identity_run_id: Optional[str] = None
    prior_identity_revision: Optional[str] = None
    prior_identity_observed_at: Optional[float] = None
    recovery_run_id: Optional[str] = None
    recovery_observed_at: Optional[float] = None


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str
    worker_id: Optional[str] = None
    retry_at: Optional[float] = None


def _time(value: object) -> bool:
    return (type(value) in (int, float) and 0 <= value <= 10**12 and isfinite(value))


def _nonempty(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _identity(value: object) -> bool:
    # Adapters must authenticate that these canonical UUIDs identify real lanes.
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _fresh(value: object, now: float, limit: int) -> bool:
    return _time(value) and 0 <= now - value <= limit


def _capabilities(value: object) -> bool:
    return isinstance(value, frozenset) and all(_nonempty(item) for item in value)


def is_stalled(now: float, last_progress_at: float, stall_seconds: int = 900) -> bool:
    """A stall prompts investigation; it never proves termination."""
    if not _time(now) or not _time(last_progress_at) or type(stall_seconds) is not int or not 0 < stall_seconds <= 86400 or last_progress_at > now:
        raise ValueError("invalid progress observation")
    return now - last_progress_at >= stall_seconds


def decide(request: Request, workers: Sequence[Worker]) -> Decision:
    """Select a safe action; caller must authenticate observations and enforce decisions."""
    if request.approval_valid is not True:
        return Decision(Action.BLOCKED, "approval is not valid")
    if (not _time(request.now) or type(request.freshness_seconds) is not int or
        not 0 < request.freshness_seconds <= 86400 or type(request.retry_after_seconds) is not int or
        not 0 < request.retry_after_seconds <= 86400 or type(request.expected_cost) is not int or
        request.expected_cost < 0 or not _nonempty(request.budget_unit) or
        not _capabilities(request.required_capabilities)):
        return Decision(Action.BLOCKED, "invalid or unknown policy, time, units, or cost")
    if request.prior_outcome in ("running", "unknown", "stalled", "termination-unconfirmed"):
        return Decision(Action.RECONCILE, "prior run or effects are unresolved")
    if request.prior_outcome == "success-unverified":
        return Decision(Action.VERIFY, "independent result verification required")
    if request.prior_outcome == "success-verified":
        if request.independent_result_verified is not True:
            return Decision(Action.BLOCKED, "verification evidence missing")
        return Decision(Action.VERIFY, "advance only through the verified dependency gate")
    if request.prior_outcome not in ("not-started", "stopped-no-effect", "reconciled-safe"):
        return Decision(Action.BLOCKED, "unknown prior outcome")
    if request.prior_outcome != "not-started":
        if (not _identity(request.prior_worker) or not _nonempty(request.prior_run_id) or
            request.prior_identity_run_id != request.prior_run_id or
            not _nonempty(request.prior_identity_revision) or
            not _fresh(request.prior_identity_observed_at, request.now, request.freshness_seconds)):
            return Decision(Action.BLOCKED, "prior run identity is missing, ambiguous, or stale")
    elif request.prior_worker is not None:
        return Decision(Action.BLOCKED, "not-started request has prior worker")
    if not isinstance(workers, (list, tuple)) or any(not isinstance(worker, Worker) for worker in workers):
        return Decision(Action.BLOCKED, "invalid worker observations")
    ids = [worker.worker_id for worker in workers]
    if any(not _identity(item) for item in ids) or len(ids) != len(set(ids)):
        return Decision(Action.BLOCKED, "worker identity is missing or ambiguous")
    eligible = []
    for worker in workers:
        if not _time(worker.observed_at) or not _time(worker.budget_observed_at):
            continue
        age, budget_age = request.now - worker.observed_at, request.now - worker.budget_observed_at
        if (worker.task_authorized is not True or worker.isolated is not True or
            worker.provider_compliant is not True or worker.availability != "available" or
            age < 0 or age > request.freshness_seconds or budget_age < 0 or
            budget_age > request.freshness_seconds or not _capabilities(worker.capabilities) or
            not request.required_capabilities.issubset(worker.capabilities) or
            type(worker.budget_remaining) is not int or worker.budget_remaining < 0 or
            worker.budget_remaining < request.expected_cost or not _nonempty(worker.qualification_revision) or
            not _nonempty(worker.provider_id) or not _nonempty(worker.account_scope) or
            not _nonempty(worker.budget_evidence_revision) or worker.budget_unit != request.budget_unit or
            not _nonempty(worker.identity_revision) or
            not _fresh(worker.identity_observed_at, request.now, request.freshness_seconds) or
            (request.expected_cost == 0 and worker.no_incremental_spend_verified is not True) or
            (request.expected_cost > 0 and worker.spend_ceiling_verified is not True)):
            continue
        eligible.append(worker)
    alternatives = [worker for worker in eligible if worker.worker_id != request.prior_worker]
    if alternatives:
        return Decision(Action.DISPATCH, "qualified alternate", alternatives[0].worker_id)
    recovery_ok = (_nonempty(request.same_worker_recovery_revision) and
                   request.recovery_run_id == request.prior_run_id and
                   _fresh(request.recovery_observed_at, request.now, request.freshness_seconds))
    if eligible and (request.prior_outcome == "not-started" or recovery_ok):
        return Decision(Action.DISPATCH, "qualified lane with verified recovery", eligible[0].worker_id)
    return Decision(Action.WAIT, "no qualified lane currently available", retry_at=request.now + request.retry_after_seconds)