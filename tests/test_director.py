import sys
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from build_vault_goal_runner.director import Action, Request, Worker, decide, is_stalled


A = "91af5862-ac28-4896-b9f2-b9c8a5158f5b"
B = "7cef99c2-105d-4829-b955-c3d4f98cbe05"


class DirectorTests(unittest.TestCase):
    def setUp(self):
        self.request = Request(frozenset({"code", "tests"}), True, "reconciled-safe", A, False, 1000, budget_unit="usd-microunits", expected_cost=0, prior_run_id="run-1", prior_identity_run_id="run-1", prior_identity_revision="identity-proof", prior_identity_observed_at=990)
        self.a = Worker(A, frozenset({"code", "tests"}), True, True, True, "available", 990, 0, "reviewed-a", "provider-a", "account-a", "usd-microunits", "budget-a", 990, True, False, "id-a", 990)
        self.b = Worker(B, frozenset({"code", "tests"}), True, True, True, "available", 990, 0, "reviewed-b", "provider-b", "account-b", "usd-microunits", "budget-b", 990, True, False, "id-b", 990)

    def test_safe_handoff_prefers_distinct_qualified_worker(self):
        decision = decide(self.request, [self.a, self.b])
        self.assertEqual((decision.action, decision.worker_id), (Action.DISPATCH, B))

    def test_uncertain_or_running_effects_never_dispatch(self):
        for outcome in ("unknown", "running", "stalled", "termination-unconfirmed"):
            with self.subTest(outcome=outcome):
                self.assertEqual(decide(replace(self.request, prior_outcome=outcome), [self.b]).action, Action.RECONCILE)

    def test_result_requires_independent_verification(self):
        self.assertEqual(decide(replace(self.request, prior_outcome="success-unverified"), [self.b]).action, Action.VERIFY)
        self.assertEqual(decide(replace(self.request, prior_outcome="success-verified"), [self.b]).action, Action.BLOCKED)

    def test_no_compliant_alternate_waits_then_can_resume(self):
        limited = replace(self.b, availability="limited")
        decision = decide(self.request, [limited])
        self.assertEqual((decision.action, decision.retry_at), (Action.WAIT, 1300))
        self.assertEqual(decide(replace(self.request, now=1300, prior_identity_observed_at=1300), [replace(self.b, observed_at=1300, budget_observed_at=1300, identity_observed_at=1300)]).worker_id, B)

    def test_prior_worker_requires_observed_recovery(self):
        workers = [self.a, replace(self.b, availability="offline")]
        self.assertEqual(decide(self.request, workers).action, Action.WAIT)
        recovered = replace(self.request, same_worker_recovery_revision="verified-reset", recovery_run_id="run-1", recovery_observed_at=990)
        self.assertEqual(decide(recovered, workers).worker_id, A)

    def test_invalid_or_unverified_cost_never_dispatches(self):
        for balance in (float("nan"), float("inf"), -1, None, True, "1"):
            with self.subTest(balance=balance):
                self.assertEqual(decide(self.request, [replace(self.b, budget_remaining=balance)]).action, Action.WAIT)
        for cost in (None, float("nan"), float("inf"), -1, True, "0"):
            with self.subTest(cost=cost):
                self.assertEqual(decide(replace(self.request, expected_cost=cost), [self.b]).action, Action.BLOCKED)
        no_proof = replace(self.b, no_incremental_spend_verified=False)
        self.assertEqual(decide(self.request, [no_proof]).action, Action.WAIT)
        paid = replace(self.request, expected_cost=1)
        self.assertEqual(decide(paid, [replace(self.b, budget_remaining=10)]).action, Action.WAIT)


    def test_unqualified_workers_do_not_dispatch(self):
        cases = [replace(self.b, task_authorized=False), replace(self.b, isolated=False),
                 replace(self.b, provider_compliant=False), replace(self.b, budget_remaining=None),
                 replace(self.b, capabilities=frozenset({"code"})), replace(self.b, observed_at=1),
                 replace(self.b, qualification_revision="")]
        for worker in cases:
            with self.subTest(worker=worker):
                self.assertEqual(decide(self.request, [worker]).action, Action.WAIT)

    def test_budget_evidence_is_per_candidate_and_in_matching_units(self):
        cases = [replace(self.b, provider_id=""), replace(self.b, account_scope=""),
                 replace(self.b, budget_unit="other"), replace(self.b, budget_evidence_revision=""),
                 replace(self.b, budget_observed_at=1), replace(self.b, budget_observed_at=float("nan"))]
        for worker in cases:
            with self.subTest(worker=worker):
                self.assertEqual(decide(self.request, [worker]).action, Action.WAIT)
        self.assertEqual(decide(replace(self.request, now=10**1000), [self.b]).action, Action.BLOCKED)
        self.assertEqual(decide(replace(self.request, required_capabilities=frozenset({""})), [self.b]).action, Action.BLOCKED)
        self.assertEqual(decide(self.request, [replace(self.b, worker_id=42)]).action, Action.BLOCKED)

    def test_approval_and_ambiguous_identity_fail_closed(self):
        self.assertEqual(decide(replace(self.request, approval_valid=False), [self.b]).action, Action.BLOCKED)
        self.assertEqual(decide(self.request, [self.b, self.b]).action, Action.BLOCKED)

    def test_post_run_requires_canonical_fresh_identity_bound_to_run(self):
        for outcome in ("reconciled-safe", "stopped-no-effect"):
            for bad in (None, "", " ", 42, "worker-alias", A.upper()):
                with self.subTest(outcome=outcome, identity=bad):
                    self.assertEqual(decide(replace(self.request, prior_outcome=outcome, prior_worker=bad), [self.b]).action, Action.BLOCKED)
        for change in (dict(prior_identity_run_id="other"), dict(prior_identity_revision=""),
                       dict(prior_identity_observed_at=1), dict(prior_run_id=None)):
            self.assertEqual(decide(replace(self.request, **change), [self.b]).action, Action.BLOCKED)

    def test_aliases_and_stale_worker_identity_cannot_dispatch(self):
        for bad in ("display-name", B.upper(), " " + B, None):
            self.assertEqual(decide(self.request, [replace(self.b, worker_id=bad)]).action, Action.BLOCKED)
        self.assertEqual(decide(self.request, [replace(self.b, identity_observed_at=1)]).action, Action.WAIT)
        self.assertEqual(decide(self.request, [self.b, self.b]).action, Action.BLOCKED)

    def test_recovery_is_bound_to_run_and_fresh(self):
        for change in (dict(same_worker_recovery_revision="proof", recovery_run_id="other", recovery_observed_at=990),
                       dict(same_worker_recovery_revision="proof", recovery_run_id="run-1", recovery_observed_at=1),
                       dict(same_worker_recovery_revision="", recovery_run_id="run-1", recovery_observed_at=990)):
            self.assertEqual(decide(replace(self.request, **change), [self.a]).action, Action.WAIT)

    def test_not_started_does_not_require_prior_identity(self):
        req = replace(self.request, prior_outcome="not-started", prior_worker=None, prior_run_id=None,
                      prior_identity_run_id=None, prior_identity_revision=None, prior_identity_observed_at=None)
        self.assertEqual((decide(req, [self.b]).action, decide(req, [self.b]).worker_id), (Action.DISPATCH, B))

    def test_stall_is_a_signal_not_termination(self):
        self.assertFalse(is_stalled(1000, 101, 900))
        self.assertTrue(is_stalled(1001, 101, 900))
        with self.assertRaises(ValueError):
            is_stalled(100, 101)


if __name__ == "__main__":
    unittest.main()