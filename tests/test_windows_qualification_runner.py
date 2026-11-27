"""Nonprivileged negative tests for the proposed privileged runner."""
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_installation import InstallationTests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from build_vault_goal_runner import installation


RUNNER = Path(__file__).resolve().parents[1] / "src" / "build_vault_goal_runner" / "windows_qualification_runner.py"
spec = importlib.util.spec_from_file_location("qualification_runner", RUNNER)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class RunnerTests(unittest.TestCase):
    def test_refuses_nonisolated_interpreter(self):
        result = subprocess.run(
            [sys.executable, "-B", str(RUNNER)], capture_output=True, text=True, timeout=10
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("isolated Python", result.stderr)

    def test_refuses_unprotected_checkout_under_isolated_interpreter(self):
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", str(RUNNER)],
            capture_output=True, text=True, timeout=10,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("outside the protected installation", result.stderr)

    def test_deadline_is_explicit_and_timezone_aware(self):
        self.assertIsNotNone(runner.DEADLINE.tzinfo)
        self.assertEqual(runner.DEADLINE.isoformat(), "2026-11-25T00:00:00+00:00")


class BindingTests(InstallationTests):
    """Exercise the real adapter with disposable files and substituted slots."""

    def snapshot(self):
        return {
            str(path.relative_to(self.root)): path.read_bytes()
            for path in self.root.rglob("*") if path.is_file()
        }

    def test_alternate_valid_root_remains_unchanged(self):
        before = self.snapshot()
        with tempfile.TemporaryDirectory() as intended:
            with patch.object(runner, "ROOT", Path(intended)):
                with self.assertRaisesRegex(RuntimeError, "does not match qualification root"):
                    runner.open_qualification_installation(installation)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(list(self.state.iterdir()), [])

    def test_missing_selected_root_does_not_touch_alternate(self):
        before = self.snapshot()
        missing = self.root.parent / "missing"
        self.machine_slot.return_value = (missing, self.pin)
        with patch.object(runner, "ROOT", missing):
            with self.assertRaises((OSError, installation.StateError)):
                runner.open_qualification_installation(installation)
        self.assertFalse(missing.exists())
        self.assertEqual(self.snapshot(), before)

    def test_wrong_descriptor_pin_does_not_touch_state(self):
        before = self.snapshot()
        self.machine_slot.return_value = (self.root, "a" * 64)
        with patch.object(runner, "ROOT", self.root):
            with self.assertRaisesRegex(RuntimeError, "descriptor does not match"):
                runner.open_qualification_installation(installation)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(list(self.state.iterdir()), [])

    def test_substitution_during_open_does_not_touch_state(self):
        before = self.snapshot()
        alternate = type("Adapter", (), {"_root": self.root.parent / "alternate", "_pin": self.pin})()
        with patch.object(runner, "ROOT", self.root), patch.object(
            installation, "open_installed", return_value=alternate
        ):
            with self.assertRaisesRegex(RuntimeError, "selection changed"):
                runner.open_qualification_installation(installation)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(list(self.state.iterdir()), [])

    def test_registry_slots_disagree_without_mutation(self):
        before = self.snapshot()
        self.machine_slot.side_effect = lambda first_owner: (
            (self.root.parent / "alternate", self.pin) if first_owner else (self.root, self.pin)
        )
        with patch.object(runner, "ROOT", self.root):
            with self.assertRaisesRegex(installation.StateError, "first-owner anchor"):
                runner.open_qualification_installation(installation)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
