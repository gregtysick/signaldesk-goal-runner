import json
import os
import sys
import tempfile
import unittest
import time
from types import SimpleNamespace
from math import isfinite
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from build_vault_goal_runner import codex_adapter, account_probe
from build_vault_goal_runner.state import StateError
from build_vault_goal_runner.pilot import Loop, initialize, save, digest
from test_pilot import manifest
from build_vault_goal_runner import agent


BINDING = account_probe.account_binding({"type": "chatgpt", "email": "fixture@example.test"})


class CodexAdapterTests(unittest.TestCase):
    def execute(self, usage, extra=None):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            request = {"profile": {"timeout_seconds": 90}, "manifest_sha256": "pin", "role": "worker",
                       "goal": "fixture", "task": {"outputs": ["x.txt"]}, "files": {}, "feedback": ""}
            events = [{"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps({"files": {"x.txt": "x"}})}},
                      {"type": "turn.completed", "usage": usage}]
            if extra: events.insert(0, extra)
            def native(command, **kwargs):
                kwargs["stdout_path"].write_text("\n".join(json.dumps(e) for e in events))
                return 0
            with patch.object(codex_adapter, "qualify", return_value={}), patch.object(codex_adapter, "command", return_value=[]), patch("build_vault_goal_runner.windows_job.run", side_effect=native):
                return codex_adapter.execute(request, directory)

    def test_valid_accounted_output_is_parsed_without_live_call(self):
        self.assertEqual(self.execute({"input_tokens": 20, "output_tokens": 5}), {"files": {"x.txt": "x"}})

    def test_missing_usage_holds(self):
        with self.assertRaisesRegex(StateError, "usage is missing"): self.execute(None)

    def test_negative_usage_holds(self):
        with self.assertRaises(StateError): self.execute({"input_tokens": 20, "output_tokens": -1})

    def test_unexpected_tool_activity_holds(self):
        with self.assertRaisesRegex(StateError, "unexpected tool"):
            self.execute({"input_tokens": 20, "output_tokens": 5}, {"type": "item.completed", "item": {"type": "command_execution"}})

    def test_no_grant_never_probes_or_dispatches(self):
        with tempfile.TemporaryDirectory() as temporary, patch("build_vault_goal_runner.account_probe.probe") as probe:
            with self.assertRaises(StateError): codex_adapter.qualify(Path(temporary), {"id": "worker"}, "pin")
            probe.assert_not_called()

    def test_known_capacity_limit_waits_without_calls_or_blocked_latch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "goal"
            m = manifest(); m["profiles"] = [m["profiles"][0], m["profiles"][2]]
            for p in m["profiles"]: p.update(adapter="codex", model="gpt-6.1-terra", reasoning="low")
            initialize(root, m, "ordinary subscription trial", time.time()+600)
            reset = time.time()+300
            with patch.object(codex_adapter, "qualify", side_effect=codex_adapter.CapacityUnavailable(reset)):
                self.assertEqual(Loop(root).tick(), "waiting")
            loop = Loop(root)
            self.assertEqual(loop.runtime["calls"], 0)
            self.assertEqual(loop.runtime["cooldowns"]["worker-a"], reset)
            self.assertEqual(loop.runtime["cooldowns"]["reviewer"], reset)
            self.assertEqual(loop.tick(), "waiting")
            loop.runtime["cooldowns"] = {}; loop.checkpoint()
            self.assertEqual(loop.choose(m["tasks"][0], "worker")["id"], "worker-a")

    def fixture(self, root):
        exe = root / "native.exe"; exe.write_bytes(b"not-executed")
        grant = dict(manifest_sha256="pin", incremental_spend_ceiling=0, subscription_only=True,
                     independent_review="PASS", approval_source="owner request", review_evidence="review",
                     expires_at=time.time()+600, profiles=["worker"], plan="plus", account_binding=BINDING)
        profile = dict(id="worker", executable=str(exe), executable_sha256=digest(exe.read_bytes()), model="gpt-6.1-terra", reasoning="low")
        observation = dict(auth_type="chatgpt", plan="plus", account_binding=BINDING,
                           models=[dict(model="gpt-6.1-terra", supportedReasoningEfforts=[dict(reasoningEffort="low")])],
                           limits=dict(ordinaryUsageAllowed=True, rateLimits=dict(primary=dict(usedPercent=96), secondary=dict(usedPercent=20), credits=dict(hasCredits=False, unlimited=False, balance="0"), rateLimitReachedType=None)))
        return grant, profile, observation

    def test_available_subscription_is_not_stopped_at_arbitrary_95_percent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); grant, profile, observation = self.fixture(root)
            save(root / "dispatch-grant.json", grant)
            with patch.object(codex_adapter, "os", SimpleNamespace(name="nt", environ=os.environ)), patch("build_vault_goal_runner.account_probe.probe", return_value=observation):
                self.assertEqual(codex_adapter.qualify(root, profile, "pin"), observation)
                observation["limits"]["rateLimits"]["primary"].update(usedPercent=100, resetsAt=float("nan"))
                with self.assertRaises(codex_adapter.CapacityUnavailable) as failure:
                    codex_adapter.qualify(root, profile, "pin")
                self.assertTrue(isfinite(failure.exception.retry_at))
                self.assertGreaterEqual(failure.exception.retry_at, time.time()+299)

    def test_binding_extraction_rejects_missing_identity_and_hides_email(self):
        self.assertIsNone(account_probe.account_binding({"type": "chatgpt"}))
        self.assertIsNone(account_probe.account_binding({"type": "chatgpt", "email": "bad"}))
        self.assertIsNone(account_probe.account_binding({"type": "apiKey", "email": "fixture@example.test"}))
        self.assertTrue(codex_adapter.valid_binding(BINDING))
        self.assertNotIn("fixture", BINDING)
        self.assertEqual(BINDING, account_probe.account_binding({"type": "chatgpt", "email": "FIXTURE@example.test"}))

    def test_missing_malformed_and_drifted_bindings_hold(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); grant, profile, observation = self.fixture(root)
            with patch.object(codex_adapter, "os", SimpleNamespace(name="nt", environ=os.environ)), patch("build_vault_goal_runner.account_probe.probe", return_value=observation) as probe:
                for value in (None, "sha256:bad"):
                    grant["account_binding"] = value; save(root / "dispatch-grant.json", grant)
                    with self.assertRaises(StateError): codex_adapter.qualify(root, profile, "pin")
                probe.assert_not_called()
                grant["account_binding"] = BINDING; save(root / "dispatch-grant.json", grant)
                for value in (None, "bad", "sha256:" + "0" * 64):
                    observation["account_binding"] = value
                    with self.assertRaisesRegex(StateError, "account binding"):
                        codex_adapter.qualify(root, profile, "pin")
                observation["account_binding"] = BINDING
                self.assertEqual(codex_adapter.qualify(root, profile, "pin"), observation)

    def test_execute_uses_same_cwd_and_sanitized_environment_and_holds_on_drift(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); run_dir = root / "runs" / "fixture"; run_dir.mkdir(parents=True)
            grant, profile, observation = self.fixture(root); save(root / "dispatch-grant.json", grant)
            request = dict(profile=profile, manifest_sha256="pin", role="worker", goal="fixture", task={"outputs": ["x.txt"]}, files={}, feedback="")
            observation["account_binding"] = "sha256:" + "0" * 64
            with patch.object(codex_adapter, "os", SimpleNamespace(name="nt", environ={"CODEX_HOME": "auth-home", "OPENAI_API_KEY": "secret", "PATH": "path"})), patch("build_vault_goal_runner.account_probe.probe", return_value=observation) as probe, patch("build_vault_goal_runner.windows_job.run") as run:
                with self.assertRaisesRegex(StateError, "account binding"):
                    codex_adapter.execute(request, run_dir)
                run.assert_not_called()
                self.assertEqual(probe.call_args.kwargs, {"cwd": run_dir, "env": {"CODEX_HOME": "auth-home", "PATH": "path"}})
                observation["account_binding"] = BINDING
                def native(cmd, **kwargs):
                    self.assertEqual(kwargs["cwd"], probe.call_args.kwargs["cwd"])
                    self.assertEqual(kwargs["env"], probe.call_args.kwargs["env"])
                    self.assertIn("--ignore-user-config", cmd)
                    self.assertIn('forced_login_method="chatgpt"', cmd)
                    self.assertIn('model_provider="openai"', cmd)
                    kwargs["stdout_path"].write_text(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": '{"files":{"x.txt":"x"}}'}}) + "\n" + json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}))
                    return 0
                run.side_effect = native
                self.assertEqual(codex_adapter.execute(request, run_dir), {"files": {"x.txt": "x"}})

    def test_probe_invokes_explicit_route(self):
        responses = [dict(id=1, result={}), dict(id=2, result={"account": {"type": "chatgpt", "email": "fixture@example.test", "planType": "plus"}}), dict(id=3, result={}), dict(id=4, result={"data": []})]
        process = SimpleNamespace(stdout=iter(json.dumps(r) + "\n" for r in responses), stdin=SimpleNamespace(write=lambda value: None, flush=lambda: None), terminate=lambda: None, wait=lambda timeout: None)
        with patch.object(account_probe, "os", SimpleNamespace(name="posix")), patch.object(account_probe.subprocess, "Popen", return_value=process) as popen:
            result = account_probe.probe("codex", cwd="work", env={"CODEX_HOME": "auth"})
        args, kwargs = popen.call_args
        self.assertIn('forced_login_method="chatgpt"', args[0])
        self.assertIn('model_provider="openai"', args[0])
        self.assertNotIn("--ignore-user-config", args[0])
        self.assertEqual(kwargs["cwd"], "work")
        self.assertEqual(kwargs["env"], {"CODEX_HOME": "auth"})
        self.assertEqual(result["account_binding"], BINDING)
        self.assertNotIn("fixture@example.test", json.dumps(result))

    def test_agent_preserves_pre_model_capacity_classification(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            save(directory / "request.json", dict(profile=dict(adapter="codex"), run_id="fixture", manifest_sha256="pin", role="worker"))
            with patch.object(sys, "argv", ["agent", str(directory)]), patch.object(codex_adapter, "execute", side_effect=codex_adapter.CapacityUnavailable(time.time()+300)):
                self.assertEqual(agent.main(), 3)
            done = json.loads((directory / "done.json").read_text())
            self.assertEqual(done["classification"], "capacity-before-model")
            self.assertIs(done["model_started"], False)
            self.assertFalse((directory / "codex.jsonl").exists())

    def test_pre_model_capacity_receipt_waits_but_mid_model_failure_holds(self):
        for model_started in (False, True):
            with self.subTest(model_started=model_started), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / "goal"; m = manifest()
                m["profiles"][0].update(adapter="codex", model="gpt-6.1-terra", reasoning="low")
                initialize(root, m, "ordinary subscription trial", time.time()+600)
                loop = Loop(root); task = m["tasks"][0]; record = loop.runtime["tasks"][task["id"]]
                directory = root / "runs" / "fixture"; directory.mkdir()
                save(directory / "request.json", dict(profile=m["profiles"][0], run_id="fixture", manifest_sha256=loop.pin, role="worker"))
                save(directory / "done.json", dict(run_id="fixture", exit=3, classification="capacity-before-model", model_started=model_started, retry_at=time.time()+300))
                record.update(active_run="fixture", phase="running-worker"); loop.runtime["calls"] = 1
                self.assertIsNone(loop.finish_invocation(task, record, "worker", 3))
                self.assertEqual(loop.runtime["status"], "blocked" if model_started else "waiting")
                self.assertEqual(loop.runtime["calls"], 1)


if __name__ == "__main__": unittest.main()
