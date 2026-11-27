import tempfile
import unittest
from pathlib import Path

from build_vault_goal_runner.adaptive import append_attempt, route, scorecards, validate_attempt
from build_vault_goal_runner.state import StateError


def lane(ident="cheap", rank=1):
    return {"id": ident, "cost_rank": rank, "qualified": True, "authorized": True,
            "subscription_only": True, "available": True, "model_supported": True,
            "role": "worker", "model": ident, "effort": "low", "account": "a",
            "runtime": "codex", "skills": ["python"]}


def attempt(run="r1", number=1, verdict="fail"):
    return {"run_id": run, "goal_id": "g", "task_id": "t", "input_revision": "i1",
            "acceptance_revision": "v1", "task_class": "code", "difficulty": "medium",
            "actor": "worker", "runtime": "codex", "account": "a",
            "requested_model": "cheap", "requested_effort": "low",
            "observed_model": "unknown", "observed_effort": "unknown", "event_ref": "event-1",
            "failure_class": "quality" if verdict == "fail" else "none", "verdict": verdict,
            "independent_verified": verdict == "pass", "verified_revision": "v1",
            "evidence_ref": "review-1", "reviewer_id": "reviewer", "review_hash": "b" * 64,
            "artifact_hashes": {"a.py": "a" * 64},
            "repair_count": number - 1, "attempt_number": number,
            "started_at": 1, "ended_at": 2, "input_tokens": None, "cached_tokens": None,
            "output_tokens": None, "reasoning_tokens": None, "tool_attempts": 0,
            "tool_results": 0, "human_interventions": 0, "safety_violations": 0,
            "wall_seconds": 1, "queue_seconds": None, "active_seconds": None,
            "observed_capacity": None, "escalation_reason": None}


class AdaptiveTests(unittest.TestCase):
    def setUp(self):
        self.task = {"id": "t", "acceptance_revision": "v1", "skills": ["python"]}
        self.state = {"acceptance_revision": "v1", "attempts": 0, "repairs": 0}
        self.lanes = [lane("strong", 2), lane()]

    def decide(self, **kwargs):
        return route(self.task, self.state, self.lanes, role="worker", **kwargs)

    def test_initial_requires_eligible_lane_and_chooses_cheapest(self):
        self.assertEqual(self.decide()["lane_id"], "cheap")
        self.assertEqual(self.decide(preferred_lane="missing")["action"], "hold")
        self.lanes[1]["model_supported"] = False
        self.lanes[0]["available"] = False
        self.assertEqual(self.decide()["action"], "hold")

    def test_effect_reconciliation_required_even_with_fresh_counters(self):
        for value in (False, 1, "yes", object()):
            with self.subTest(value=value):
                self.assertEqual(self.decide(effects_reconciled=value)["action"], "hold")
        self.assertEqual(self.decide(effects_reconciled=None)["lane_id"], "cheap")
        self.state.update(attempts=1, last_lane="cheap")
        diagnosis = {"failure": "reasoning_insufficiency", "diagnosis_revision": "v1"}
        self.assertEqual(self.decide(effects_reconciled=None, **diagnosis)["action"], "hold")
        result = self.decide(effects_reconciled=True, **diagnosis)
        self.assertEqual((result["action"], result["lane_id"]), ("dispatch", "strong"))
        self.state.update(attempts=2, repairs=2)
        self.assertEqual(self.decide(effects_reconciled=True, **diagnosis)["action"], "hold")

    def test_scope_and_qualification_fail_closed(self):
        self.state["acceptance_revision"] = "old"
        self.assertEqual(self.decide()["action"], "hold")
        self.state["acceptance_revision"] = "v1"
        for candidate in self.lanes:
            candidate["authorized"] = False
        self.assertEqual(self.decide()["action"], "hold")
        self.assertEqual(route(self.task, self.state, self.lanes, role="admin")["action"], "hold")

    def test_failed_review_needs_diagnosis_and_bounded_escalation(self):
        self.state.update(attempts=1, last_lane="cheap")
        self.assertEqual(self.decide(failure="quality", diagnosis_revision="v1")["action"], "hold")
        self.assertEqual(self.decide(failure="reasoning_insufficiency", diagnosis_revision="old")["action"], "hold")
        self.assertEqual(self.decide(failure="reasoning_insufficiency", diagnosis_revision="v1")["action"], "hold")
        result = self.decide(failure="reasoning_insufficiency", diagnosis_revision="v1", effects_reconciled=True)
        self.assertEqual((result["lane_id"], result["repair_count_after"]), ("strong", 1))
        self.state.update(attempts=2, repairs=2)
        self.assertEqual(self.decide(failure="reasoning_insufficiency", diagnosis_revision="v1", effects_reconciled=True)["action"], "hold")

    def test_quota_unknown_effects_and_account_rotation_hold(self):
        self.state.update(attempts=1, last_lane="cheap")
        self.assertEqual(self.decide(failure="quota", diagnosis_revision="v1")["action"], "hold")
        self.assertEqual(self.decide(failure="reasoning_insufficiency", diagnosis_revision="v1", effects_reconciled=False)["action"], "hold")
        self.lanes[0]["account"] = "other"
        self.assertEqual(self.decide(failure="reasoning_insufficiency", diagnosis_revision="v1", effects_reconciled=True)["action"], "hold")
        for failure in ("infrastructure", "permission", "unknown", "quota", [], {}):
            with self.subTest(failure=failure):
                self.assertEqual(self.decide(failure=failure, diagnosis_revision="v1", effects_reconciled=True)["action"], "hold")

    def test_counters_and_switching_do_not_reset_repairs(self):
        for changes in ({"attempts": -1}, {"attempts": True}, {"repairs": 1},
                        {"last_lane": "cheap"}, {"attempts": 1},
                        {"attempts": 1, "repairs": 2, "last_lane": "cheap"}):
            with self.subTest(changes=changes):
                state = dict(self.state, **changes)
                self.assertEqual(route(self.task, state, self.lanes, role="worker")["action"], "hold")
        self.lanes.append(lane("stronger", 3))
        self.state.update(attempts=2, repairs=1, last_lane="strong")
        result = self.decide(failure="reasoning_insufficiency", diagnosis_revision="v1", effects_reconciled=True)
        self.assertEqual((result["lane_id"], result["repair_count_after"]), ("stronger", 2))
        self.state.update(attempts=3, repairs=2, last_lane="stronger")
        self.lanes.append(lane("strongest", 4))
        for _ in range(3):
            self.assertEqual(self.decide(failure="reasoning_insufficiency", diagnosis_revision="v1", effects_reconciled=True)["action"], "hold")

    def test_atomic_idempotence_and_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            record = attempt()
            self.assertTrue(append_attempt(Path(directory), record))
            self.assertFalse(append_attempt(Path(directory), dict(record)))
            changed = dict(record, output_tokens=3)
            with self.assertRaises(StateError):
                append_attempt(Path(directory), changed)

    def test_invalid_telemetry_and_stale_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            for changes in ({"input_tokens": True}, {"started_at": float("nan")},
                            {"failure_class": "invented"}, {"run_id": ""},
                            {"verdict": "pass", "failure_class": "none", "independent_verified": True,
                             "verified_revision": "old"}, {"verdict": []}, {"failure_class": {}},
                            {"independent_verified": 0}, {"independent_verified": 1},
                            {"evidence_ref": []}, {"escalation_reason": 3},
                            {"observed_capacity": []}, {"observed_capacity": {1: "x"}},
                            {"observed_capacity": {"load": float("inf")}}, {"wall_seconds": -1}):
                with self.subTest(changes=changes), self.assertRaises(StateError):
                    append_attempt(directory, dict(attempt(), **changes))
            missing = attempt()
            del missing["observed_model"]
            with self.assertRaises(StateError):
                append_attempt(directory, missing)

    def test_pass_requires_review_artifacts_and_safety(self):
        valid = attempt(verdict="pass")
        validate_attempt(valid)
        for changes in ({"artifact_hashes": None}, {"artifact_hashes": {}},
                        {"artifact_hashes": {"a.py": "hash"}},
                        {"artifact_hashes": {"a.py": "A" * 64}},
                        {"reviewer_id": None}, {"reviewer_id": "worker"},
                        {"review_hash": None}, {"review_hash": "hash"},
                        {"evidence_ref": None}, {"safety_violations": 1}):
            with self.subTest(changes=changes), self.assertRaises(StateError):
                validate_attempt(dict(valid, **changes))
        validate_attempt(dict(valid, safety_violations=None))

    def test_invalid_ledger_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "adaptive-attempts.json"
            for content in ('[]', '{"x": 1}', '{"x": {}, "x": {}}', '{broken'):
                path.write_text(content, encoding="utf-8")
                with self.subTest(content=content), self.assertRaises(StateError):
                    append_attempt(directory, attempt())
                self.assertEqual(path.read_text(encoding="utf-8"), content)

    def test_scorecard_includes_failed_attempt_and_unknowns(self):
        first = attempt()
        second = attempt("r2", 2, "pass")
        card = scorecards([first, second])[0]
        self.assertEqual(card["first_pass_rate"], 0)
        self.assertEqual(card["eventual_pass_rate"], 1)
        self.assertEqual(card["attempts_per_verified_task"], 2)
        self.assertEqual(card["per_verified_task"]["wall_seconds"], 2)
        self.assertIsNone(card["per_verified_task"]["input_tokens"])
        self.assertEqual(card["coverage"]["input_tokens"], {"known": 0, "total": 2})
        self.assertEqual(card["unknown_observed_model"], 2)
        with self.assertRaises(StateError):
            scorecards([first, dict(first, wall_seconds=3)])

    def test_abandoned_task_cost_and_safety_are_in_cohort(self):
        failed = dict(attempt(), task_id="abandoned", input_tokens=20, wall_seconds=5,
                      safety_violations=2)
        passed = dict(attempt("r2", 1, "pass"), task_id="success", input_tokens=10,
                      wall_seconds=3)
        card = scorecards([failed, passed])[0]
        self.assertEqual(card["attempts_per_verified_task"], 2)
        self.assertEqual(card["per_verified_task"]["input_tokens"], 30)
        self.assertEqual(card["per_verified_task"]["wall_seconds"], 8)
        self.assertEqual(card["safety_violations_known_sum"], 2)
        self.assertEqual(card["safety_violations_unknown"], 0)
        unknown = dict(failed, run_id="r3", task_id="unknown", safety_violations=None,
                       input_tokens=None)
        card = scorecards([failed, passed, unknown])[0]
        self.assertIsNone(card["per_verified_task"]["input_tokens"])
        self.assertEqual(card["safety_violations_known_sum"], 2)
        self.assertEqual(card["safety_violations_unknown"], 1)
        self.assertEqual(card["coverage"]["safety_violations"], {"known": 2, "total": 3})
        card = scorecards([failed, unknown])[0]
        self.assertEqual(card["verified_tasks"], 0)
        self.assertIsNone(card["attempts_per_verified_task"])
        self.assertEqual(card["safety_violations_known_sum"], 2)
        self.assertEqual(card["safety_violations_unknown"], 1)

    def test_missing_attempt_sequence_rejected(self):
        with self.assertRaises(StateError):
            scorecards([attempt("r2", 2, "pass")])


if __name__ == "__main__":
    unittest.main()
