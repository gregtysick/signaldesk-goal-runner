import copy
import json
import sys
import tempfile
import unittest
import uuid
import hashlib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from build_vault_goal_runner.multica import IntegrationError, ObservedCheck, ReadOnlyClient, accept_review, agent_fingerprint, review_packet


class MulticaReviewTests(unittest.TestCase):
    def setUp(self):
        self.builder = str(uuid.uuid4()); self.verifier = str(uuid.uuid4()); self.run = str(uuid.uuid4())
        self.context = dict(manifest_sha256="f"*64, plan_ref="approved-plan.md#v1", implementer_run_id=str(uuid.uuid4()),
                            worktree_ref="isolated-worktree", receipt_root="project/_scribe/evidence", test_write_roots=[], repair_count=0, repair_limit=2)
        self.packet = review_packet("task-1", self.builder, self.verifier, "a"*40, {"app.py": "b"*64}, ["unit", "negative"], context=self.context)
        self.result = {key: self.packet[key] for key in ("task_id", "packet_sha256", "source_revision", "artifact_hashes", "reviewer_id")}
        self.observed = {c: ObservedCheck("task-1", self.verifier, self.run, "a"*40, {"app.py": "b"*64}, True, (c+" actual test result").encode()) for c in ("unit", "negative")}
        self.result.update(review_run_id=self.run, verdict="PASS", findings=[], checks=[{"check": c, "status": "PASS", "evidence_sha256": hashlib.sha256(self.observed[c].evidence).hexdigest()} for c in ("unit", "negative")])

    def accepted(self, result=None, **kwargs):
        return accept_review(self.packet, self.result if result is None else result,
                             observed_agent_id=kwargs.get("actor", self.verifier), observed_run_id=kwargs.get("run", self.run), observed_evidence=kwargs.get("evidence", self.observed))

    def test_exact_independent_review_passes(self):
        self.assertTrue(self.accepted())

    def test_fresh_context_of_same_actor_is_not_sufficient(self):
        with self.assertRaises(IntegrationError): review_packet("task", self.builder, self.builder, "a"*40, {"x": "b"*64}, ["unit"], context=self.context)
        with self.assertRaises(IntegrationError): self.accepted(actor=self.builder)

    def test_stale_task_run_and_artifacts_are_rejected(self):
        for key, value in (("task_id", "other"), ("review_run_id", str(uuid.uuid4())), ("source_revision", "d"*40), ("artifact_hashes", {"app.py": "e"*64})):
            with self.subTest(key=key):
                result = copy.deepcopy(self.result); result[key] = value
                with self.assertRaises(IntegrationError): self.accepted(result)

    def test_packet_drift_is_rejected(self):
        self.packet["required_checks"] = ["different"]
        with self.assertRaises(IntegrationError): self.accepted()

    def test_bare_pass_and_missing_evidence_cannot_advance(self):
        with self.assertRaises(IntegrationError): self.accepted({"verdict": "PASS"})
        result = copy.deepcopy(self.result); result["checks"].pop()
        with self.assertRaises(IntegrationError): self.accepted(result)

    def test_pass_with_unresolved_high_finding_is_rejected(self):
        result = copy.deepcopy(self.result); result["findings"] = [{"severity": "high", "description": "broken"}]
        with self.assertRaises(IntegrationError): self.accepted(result)

    def test_fail_and_needs_review_never_advance(self):
        for verdict in ("FAIL", "NEEDS-REVIEW"):
            result = copy.deepcopy(self.result); result.update(verdict=verdict, checks=[], findings=[{"severity": "high"}])
            self.assertFalse(self.accepted(result))

    def test_fingerprint_omits_secrets_but_changes_with_instructions(self):
        agent = dict(id=self.builder, instructions="original", custom_env={"SECRET": "do-not-export"}, runtime_config={"token": "secret"}, custom_args=["--api-key", "do-not-export-argument"])
        first = agent_fingerprint(agent)
        self.assertNotIn("custom_env", first); self.assertNotIn("runtime_config", first)
        self.assertNotIn("do-not-export", json.dumps(first))
        self.assertNotIn("custom_args", first)
        agent["instructions"] = "changed"
        self.assertNotEqual(first["configuration_sha256"], agent_fingerprint(agent)["configuration_sha256"])

    def test_only_safe_profile_selector_is_exposed(self):
        result = agent_fingerprint(dict(custom_args=["-p", "glm-worker"]))
        self.assertEqual(result["profile_selector"], "glm-worker")
        self.assertNotIn("custom_args", result)

    def test_unobserved_arbitrary_hash_cannot_pass(self):
        with self.assertRaises(IntegrationError): self.accepted(evidence=None)
        result = copy.deepcopy(self.result); result["checks"][0]["evidence_sha256"] = "c"*64
        with self.assertRaises(IntegrationError): self.accepted(result)

    def test_real_failed_or_stale_evidence_cannot_be_reported_as_pass(self):
        for field, value in (("passed", False), ("evidence", b"different bytes"), ("run_id", str(uuid.uuid4())), ("source_revision", "d"*40)):
            with self.subTest(field=field):
                observed = dict(self.observed); observed["unit"] = replace(observed["unit"], **{field: value})
                with self.assertRaises(IntegrationError): self.accepted(evidence=observed)

    def test_manifest_and_worktree_context_is_not_optional(self):
        with self.assertRaises(IntegrationError): review_packet("task", self.builder, self.verifier, "a"*40, {"x": "b"*64}, ["unit"], context={})
        with self.assertRaises(IntegrationError): review_packet("task", self.builder, self.verifier, "a"*40, {"../x": "b"*64}, ["unit"], context=self.context)

    def test_client_cannot_mutate_or_use_fuzzy_selectors(self):
        with tempfile.TemporaryDirectory() as temporary:
            executable = Path(temporary) / "cli.exe"; executable.write_bytes(b"not executed")
            client = ReadOnlyClient(executable, str(uuid.uuid4()))
            with patch("build_vault_goal_runner.multica.subprocess.run") as call:
                with self.assertRaises(IntegrationError): client.read("issue", "assign", str(uuid.uuid4()))
                with self.assertRaises(IntegrationError): client.read("agent", "get", "Desktop")
                call.assert_not_called()


if __name__ == "__main__": unittest.main()
