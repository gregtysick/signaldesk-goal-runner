"""Bounded Windows checkpoint reads; no live providers or services."""
import os
import errno
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from build_vault_goal_runner import pilot


@unittest.skipUnless(os.name == "nt", "Windows sharing behavior")
class WindowsReadRetryTests(unittest.TestCase):
    def test_crt_eacces_without_winerror_retries(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            path.write_text('{}', encoding="utf-8")
            original = Path.read_text
            failure = PermissionError(errno.EACCES, "CRT sharing denial")
            calls = 0
            def read(file, *args, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 1:
                    raise failure
                return original(file, *args, **kwargs)
            with patch.object(Path, "read_text", read), patch.object(pilot.time, "sleep"):
                self.assertEqual(pilot.read_json(path), {})
            self.assertEqual(calls, 2)

    def test_transient_denial_then_read_succeeds(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            path.write_text('{"sequence":1}', encoding="utf-8")
            original = Path.read_text
            failure = PermissionError("transient sharing denial")
            failure.winerror = 5
            calls = 0
            def read(file, *args, **kwargs):
                nonlocal calls
                calls += 1
                if calls <= 2:
                    raise failure
                return original(file, *args, **kwargs)
            with patch.object(Path, "read_text", read), patch.object(pilot.time, "sleep"):
                self.assertEqual(pilot.read_json(path), {"sequence": 1})
            self.assertEqual(calls, 3)

    def test_persistent_denial_is_propagated(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            path.write_text('{}', encoding="utf-8")
            failure = PermissionError("persistent denial")
            failure.winerror = 5
            with patch.object(Path, "read_text", side_effect=failure) as call, patch.object(pilot.time, "sleep"):
                with self.assertRaises(PermissionError):
                    pilot.read_json(path)
            self.assertEqual(call.call_count, 6)


if __name__ == "__main__":
    unittest.main()
