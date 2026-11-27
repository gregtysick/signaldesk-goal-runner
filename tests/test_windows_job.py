import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


@unittest.skipUnless(os.name == "nt", "Windows job-object test")
class WindowsJobTests(unittest.TestCase):
    def test_timeout_kills_native_parent_and_descendant(self):
        self.exercise(False)

    def test_killed_owner_closes_job_and_kills_descendants(self):
        self.exercise(True)

    def exercise(self, kill_owner):
        with tempfile.TemporaryDirectory(prefix="bvgr-job-test-") as temporary:
            root = Path(temporary)
            marker = root / "pids.json"
            code = "import subprocess,sys,time,os,json,pathlib;p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']);pathlib.Path(sys.argv[1]).write_text(json.dumps([os.getpid(),p.pid]));time.sleep(30)"
            (root / "stdin").write_bytes(b"")
            arguments = dict(cwd=str(root), env=dict(os.environ), stdin_path=str(root / "stdin"),
                             stdout_path=str(root / "stdout"), stderr_path=str(root / "stderr"), timeout=20 if kill_owner else 1)
            source = str(Path(__file__).resolve().parents[1] / "src")
            wrapper = f"import sys;sys.path.insert(0,{source!r});from build_vault_goal_runner.windows_job import run;run({[sys.executable,'-c',code,str(marker)]!r},**{arguments!r})"
            parent = subprocess.Popen([sys.executable, "-B", "-c", wrapper], stderr=subprocess.DEVNULL)
            control = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)"])
            pids = []
            try:
                end = time.time() + 5
                while not marker.exists() and time.time() < end: time.sleep(.02)
                self.assertTrue(marker.exists())
                pids = json.loads(marker.read_text())
                if kill_owner: parent.kill()
                parent.wait(timeout=10)
                k = ctypes.WinDLL("kernel32", use_last_error=True)
                k.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]; k.OpenProcess.restype = ctypes.c_void_p
                k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]; k.WaitForSingleObject.restype = ctypes.c_ulong
                k.CloseHandle.argtypes = [ctypes.c_void_p]
                for pid in pids:
                    handle = k.OpenProcess(0x100000, False, pid)
                    if handle:
                        try: self.assertEqual(k.WaitForSingleObject(handle, 5000), 0)
                        finally: k.CloseHandle(handle)
                self.assertIsNone(control.poll())
            finally:
                if parent.poll() is None: parent.kill(); parent.wait()
                control.terminate(); control.wait(timeout=5)


if __name__ == "__main__": unittest.main()
