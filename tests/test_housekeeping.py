import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from build_vault_goal_runner.multica import (
    IntegrationError, ReadOnlyClient, checksum, housekeeping_checkpoint, housekeeping_sweep,
)

W = "00000000-0000-0000-0000-000000000001"
P = "00000000-0000-0000-0000-000000000002"
OTHER = "00000000-0000-0000-0000-000000000003"
A = "00000000-0000-0000-0000-000000000004"
B = "00000000-0000-0000-0000-000000000005"
H = "a" * 64


def issue(ident=A, **changes):
    return {"id": ident, "workspace_id": W, "project_id": P, "revision": "r1", "status": "open", **changes}


def inventory(*items):
    return {"workspace_id": W, "complete": True, "total": len(items), "issues": list(items)}


def observation(**changes):
    return {"revision": "r1", "runs_complete": True,
            "runs": [{"id": "implementer-run", "status": "completed"}, {"id": "review-run", "status": "completed"}], **changes}


def acceptance(**changes):
    return {"trusted": True, "accepted": True, "revision": "r1", "implementer_id": "builder",
            "reviewer_id": "reviewer", "implementer_run_id": "implementer-run", "review_run_id": "review-run",
            "effect_hashes": {"artifact": H}, "observed_effect_hashes": {"artifact": H}, **changes}


def sweep(items, obs=None, auth=None, event="event-1"):
    return housekeeping_sweep(items, obs or {}, auth or {}, workspace_id=W, project_id=P, event_id=event)


def response(page):
    return subprocess.CompletedProcess([], 0, json.dumps(page), "")


class HousekeepingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.executable = Path(self.temp.name) / "multica"
        self.executable.touch()

    def client(self, profile=None):
        return ReadOnlyClient(self.executable, W, profile)

    def test_inventory_short_page_does_not_end_scan(self):
        pages = [{"issues": [issue()], "has_more": True, "total": 2, "offset": 0, "limit": 100},
                 {"issues": [issue(B)], "has_more": False, "total": 2, "offset": 1, "limit": 100}]
        with patch("build_vault_goal_runner.multica.subprocess.run", side_effect=[response(p) for p in pages]) as run:
            result = self.client("safe-profile").issue_inventory()
        self.assertEqual([i["id"] for i in result["issues"]], [A, B])
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[0].args[0][1:], ["--profile", "safe-profile", "--workspace-id", W, "issue", "list", "--limit", "100", "--offset", "0", "--output", "json"])
        args = run.call_args_list[1].args[0]
        self.assertEqual(args[args.index("--offset") + 1], "1")

    def test_bad_inventory_rejected(self):
        cases = [
            [{"issues": [], "has_more": 0, "total": 0}],
            [{"issues": [], "has_more": False, "total": True}],
            [{"issues": [issue()], "has_more": False, "total": 1, "offset": 1}],
            [{"issues": [issue(workspace_id=OTHER)], "has_more": False, "total": 1}],
            [{"issues": [issue()], "has_more": True, "total": 2}, {"issues": [issue(revision="r2")], "has_more": False, "total": 2}],
            [{"issues": [issue()], "has_more": True, "total": 2}, {"issues": [issue(B)], "has_more": False, "total": 3}],
            [{"issues": [], "has_more": True, "total": 1}, {"issues": [], "has_more": False, "total": 1}],
            [{"issues": [], "has_more": False, "total": 1}],
            [{"issues": [issue(revision=True)], "has_more": False, "total": 1}],
            [{"issues": [issue(revision=-1)], "has_more": False, "total": 1}],
            [{"issues": [issue()], "has_more": True, "total": 2}, {"issues": [issue()], "has_more": False, "total": 2}],
        ]
        for pages in cases:
            with self.subTest(pages=pages):
                with patch("build_vault_goal_runner.multica.subprocess.run", side_effect=[response(p) for p in pages]):
                    with self.assertRaises(IntegrationError):
                        self.client().issue_inventory(max_pages=len(pages))

    def test_page_bound_profile_and_read_guard(self):
        with self.assertRaises(IntegrationError):
            self.client("../bad")
        c = self.client()
        with patch("build_vault_goal_runner.multica.subprocess.run", return_value=response({"issues": [issue()], "has_more": True, "total": 2})) as run:
            with self.assertRaises(IntegrationError):
                c.issue_inventory(max_pages=1)
            with self.assertRaises(IntegrationError):
                c.read("issue", "update", A)
            self.assertEqual(run.call_count, 1)

    def test_recommendations_and_isolation(self):
        accepted = observation(acceptance=acceptance())
        result = sweep(inventory(issue(), issue(B, project_id=OTHER)), {A: accepted, B: accepted}, {A: "r1", B: "r1"})
        rows = {row["id"]: row for row in result["issues"]}
        self.assertEqual(rows[A]["recommendation"], "done")
        self.assertIsNone(rows[B]["recommendation"])
        self.assertIn("outside authorized project", rows[B]["reason"])
        with self.assertRaises(IntegrationError):
            sweep(inventory(issue(workspace_id=OTHER)), {A: accepted}, {A: "r1"})

    def test_holds(self):
        cases = [
            (observation(acceptance=acceptance()), "r2", "open"),
            (observation(revision="r2", acceptance=acceptance()), "r1", "open"),
            (observation(runs=[{"id": "implementer-run", "status": "cancelling"}], acceptance=acceptance()), "r1", "open"),
            (observation(acceptance=acceptance()), "r1", "blocked"),
            (observation(acceptance=acceptance(reviewer_id="builder")), "r1", "open"),
            (observation(runs=[{"status": []}], acceptance=acceptance()), "r1", "open"),
            (observation(runs=[{"status": "unknown"}], acceptance=acceptance()), "r1", "open"),
            (observation(acceptance=acceptance()), "r1", "unknown"),
        ]
        for obs, auth, status in cases:
            with self.subTest(obs=obs, auth=auth, status=status):
                row = sweep(inventory(issue(status=status)), {A: obs}, {A: auth})["issues"][0]
                self.assertIsNone(row["recommendation"])
                self.assertIn("hand off", row["reason"])

    def test_superseded_and_exceptions(self):
        proof = {"trusted": True, "revision": "r1", "is_test": True, "superseded": True, "unique_unresolved_obligation": False}
        result = sweep(inventory(issue(), issue(B, project_id=None, status="blocked")), {A: observation(supersession=proof)}, {A: "r1"})
        self.assertEqual(result["issues"][0]["recommendation"], "cancelled")
        self.assertIsNone(result["issues"][1]["recommendation"])
        proof["unique_unresolved_obligation"] = True
        self.assertIsNone(sweep(inventory(issue()), {A: observation(supersession=proof)}, {A: "r1"})["issues"][0]["recommendation"])

    def test_checkpoint_idempotence_and_no_io(self):
        with patch("build_vault_goal_runner.multica.subprocess.run", side_effect=AssertionError("unexpected CLI")):
            receipt = sweep(inventory(), event="one")
            runtime, due = housekeeping_checkpoint({}, now=100, event_id="one", receipt=receipt)
            self.assertEqual(due, {"hourly_due": True, "daily_due": True, "duplicate": False})
            same, due = housekeeping_checkpoint(runtime, now=5000, event_id="one", receipt=receipt)
            self.assertEqual(same, runtime)
            self.assertTrue(due["duplicate"])
            second = sweep(inventory(), event="two")
            runtime, due = housekeeping_checkpoint(runtime, now=3700, event_id="two", receipt=second)
            self.assertTrue(due["hourly_due"])
            self.assertFalse(due["daily_due"])
            third = sweep(inventory(), event="three")
            runtime, due = housekeeping_checkpoint(runtime, now=86500, event_id="three", receipt=third)
            self.assertTrue(due["daily_due"])
            conflict = sweep(inventory(issue()), event="one")
            with self.assertRaises(IntegrationError):
                housekeeping_checkpoint(runtime, now=86500, event_id="one", receipt=conflict)
            self.assertEqual(sweep(inventory(), event="one"), receipt)

    def test_native_integer_inventory_and_revision_binding(self):
        # Representative CLI envelope and issue fields; no live call is made.
        records = [issue(f"00000000-0000-0000-0000-{n:012d}", revision=5,
                         status="done" if n % 2 else "cancelled", project_id=None)
                   for n in range(1, 382)]
        pages = [{"issues": records[n:n + 100], "has_more": n + 100 < 381,
                  "total": 381, "offset": n, "limit": 100} for n in (0, 100, 200, 300)]
        with patch("build_vault_goal_runner.multica.subprocess.run", side_effect=[response(p) for p in pages]):
            result = self.client().issue_inventory()
        self.assertEqual(result["total"], 381)
        self.assertIs(type(result["issues"][0]["revision"]), int)
        self.assertEqual(sweep(result)["issues"], [])
        accepted = observation(revision=5, acceptance=acceptance(revision=5))
        self.assertEqual(sweep(inventory(issue(revision=5)), {A: accepted}, {A: 5})["issues"][0]["recommendation"], "done")
        for auth, obs in [("5", accepted), (5, observation(revision="5", acceptance=acceptance(revision=5))),
                          (5, observation(revision=5, acceptance=acceptance(revision="5")))]:
            with self.subTest(auth=auth, obs=obs):
                self.assertIsNone(sweep(inventory(issue(revision=5)), {A: obs}, {A: auth})["issues"][0]["recommendation"])
        with self.assertRaises(IntegrationError):
            sweep(inventory(issue(revision=True)))
        with self.assertRaises(IntegrationError):
            sweep(inventory(issue()), auth={A: True})

    def test_checkpoint_rejects_incomplete_receipt(self):
        receipt = sweep(inventory(), event="one")
        receipt["complete"] = False
        receipt["receipt_sha256"] = checksum({k: v for k, v in receipt.items() if k != "receipt_sha256"})
        with self.assertRaises(IntegrationError):
            housekeeping_checkpoint({}, now=100, event_id="one", receipt=receipt)
        with self.assertRaises(IntegrationError):
            sweep({"workspace_id": W, "complete": False, "total": 0, "issues": []})


if __name__ == "__main__":
    unittest.main()
