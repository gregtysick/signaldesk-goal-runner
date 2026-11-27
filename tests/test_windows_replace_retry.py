"""Bounded Windows atomic-replace retry, using disposable fixture files."""
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from build_vault_goal_runner import state


@unittest.skipUnless(os.name == "nt", "Windows sharing behavior")
class WindowsReplaceRetryTests(unittest.TestCase):
    def test_real_open_reader_releases_for_bounded_replacement(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "state.json"
            target.write_bytes(b"old")
            stream = target.open("rb")
            started = threading.Event()
            def release():
                started.set()
                time.sleep(0.1)
                stream.close()
            worker = threading.Thread(target=release)
            worker.start()
            original = os.replace
            actual_denials = []
            def observed_replace(source, destination):
                try:
                    return original(source, destination)
                except OSError as exc:
                    actual_denials.append(getattr(exc, "winerror", None))
                    raise
            try:
                self.assertTrue(started.wait(1))
                with patch.object(state.os, "replace", side_effect=observed_replace):
                    state._atomic_replace(target, b"new", retry_check=lambda: None)
            finally:
                worker.join(2)
                if not stream.closed:
                    stream.close()
            self.assertFalse(worker.is_alive())
            self.assertTrue(actual_denials)
            self.assertTrue(all(code in (5, 32) for code in actual_denials))
            self.assertEqual(target.read_bytes(), b"new")

    def test_transient_denial_then_success_preserves_atomic_result(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "state.json"
            target.write_bytes(b"old")
            original = os.replace
            failure = PermissionError("simulated sharing denial")
            failure.winerror = 5
            def attempt(src, dst):
                nonlocal calls
                calls += 1
                if calls <= 2:
                    raise failure
                original(src, dst)
            calls = 0
            with patch.object(state.os, "replace", side_effect=attempt), patch("time.sleep"):
                state._atomic_replace(target, b"new", retry_check=lambda: None)
            self.assertEqual(target.read_bytes(), b"new")
            self.assertEqual(calls, 3)
            self.assertEqual(list(Path(folder).glob("*.tmp")), [])

    def test_persistent_denial_preserves_previous_and_candidate(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "state.json"
            target.write_bytes(b"old")
            failure = PermissionError("persistent denial")
            failure.winerror = 5
            with patch.object(state.os, "replace", side_effect=failure) as call, patch("time.sleep"):
                with self.assertRaises(PermissionError):
                    state._atomic_replace(target, b"new", retry_check=lambda: None)
            self.assertEqual(call.call_count, 6)
            self.assertEqual(target.read_bytes(), b"old")
            self.assertEqual([p.read_bytes() for p in Path(folder).glob("*.tmp")], [b"new"])

    def test_unrelated_failure_is_not_retried(self):
        with tempfile.TemporaryDirectory() as folder:
            failure = OSError("unrelated")
            failure.winerror = 3
            with patch.object(state.os, "replace", side_effect=failure) as call:
                with self.assertRaises(OSError):
                    state._atomic_replace(Path(folder) / "state.json", b"new", retry_check=lambda: None)
            self.assertEqual(call.call_count, 1)

    def test_retry_rechecks_authority_before_second_attempt(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "state.json"
            target.write_bytes(b"old")
            failure = PermissionError("transient denial")
            failure.winerror = 5
            checks = 0
            def check():
                nonlocal checks
                checks += 1
                if checks > 1:
                    raise state.StateError("authority revoked")
            with patch.object(state.os, "replace", side_effect=failure) as call, patch("time.sleep"):
                with self.assertRaisesRegex(state.StateError, "authority revoked"):
                    state._atomic_replace(target, b"new", retry_check=check)
            self.assertEqual(call.call_count, 1)
            self.assertEqual(target.read_bytes(), b"old")
            self.assertEqual([p.read_bytes() for p in Path(folder).glob("*.tmp")], [b"new"])

    def test_default_shared_writer_never_retries(self):
        with tempfile.TemporaryDirectory() as folder:
            failure = PermissionError("denied")
            failure.winerror = 5
            with patch.object(state.os, "replace", side_effect=failure) as call:
                with self.assertRaises(PermissionError):
                    state._atomic_replace(Path(folder) / "state.json", b"new")
            self.assertEqual(call.call_count, 1)


if __name__ == "__main__":
    unittest.main()
