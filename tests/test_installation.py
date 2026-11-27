import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from build_vault_goal_runner import installation, state
from build_vault_goal_runner.installation import StateError, _DirectorInstallation, open_installed


class InstallationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "installation"
        self.state = self.root / "state"
        self.state.mkdir(parents=True)
        self.documents = self.root / "documents"
        self.documents.mkdir()
        self.authority = self.root / "authority"
        self.binding = {
            "schema": 1,
            "installation_id": "fixture",
            "machine": installation.machine_fingerprint(),
            "principal": installation.principal_identity(),
            "root_path": os.path.normcase(str(self.root)),
            "root_identity": self.identity(self.root),
            "state_identity": self.identity(self.state),
            "valid_from": "2000-01-01T00:00:00Z",
            "expires": "2099-01-01T00:00:00Z",
            "model_dispatch": False,
            "tasks": ["task-a", "task-b"],
            "documents": {},
        }
        for role in ("architecture", "technical_plan", "gate_a", "gate_b", "manifest", "policy", "freeze"):
            path = self.documents / f"{role}.md"
            data = f"fixture {role}\n".encode()
            path.write_bytes(data)
            self.binding["documents"][role] = {"file": path.name, "sha256": hashlib.sha256(data).hexdigest()}
        self.binding["revision"] = self.binding["documents"]["manifest"]["sha256"]
        self.pin = self.write_binding()
        patcher = patch.object(installation, "_read_machine_slot", return_value=(self.root, self.pin))
        self.machine_slot = patcher.start()
        self.addCleanup(patcher.stop)
        self.director = _DirectorInstallation(self.root, self.pin)
        self.artifact = "a" * 64

    @staticmethod
    def identity(path):
        info = path.stat()
        return [info.st_dev, info.st_ino]

    def write_binding(self):
        data = json.dumps(self.binding).encode()
        (self.root / "installation.json").write_bytes(data)
        pin = hashlib.sha256(data).hexdigest()
        self.authority.write_bytes(f"active {pin}\n".encode())
        return pin

    def test_restart_exact_retry_and_stale_sequence(self):
        self.assertEqual(self.director.verify_authority(), (self.binding["revision"], ("task-a", "task-b")))
        self.assertEqual(list(self.state.iterdir()), [])
        self.director.initialize()
        recorded = self.director.record("task-a", self.artifact, 0)
        restarted = _DirectorInstallation(self.root, self.pin)
        self.assertEqual(restarted.record("task-a", self.artifact, 0), recorded)
        with self.assertRaisesRegex(StateError, "stale checkpoint"):
            restarted.record("task-b", self.artifact, 0)
        with self.assertRaisesRegex(StateError, "different payload"):
            restarted.record("task-a", "b" * 64, 1)
        self.assertEqual(restarted.read()["sequence"], 1)

    def test_scope_rejection_does_not_initialize_or_mutate(self):
        with self.assertRaisesRegex(StateError, "outside installed scope"):
            self.director.record("task-c", self.artifact, 0)
        with self.assertRaisesRegex(StateError, "outside installed scope"):
            self.director.record("../task-a", self.artifact, 0)
        with self.assertRaisesRegex(StateError, "invalid artifact"):
            self.director.record("task-a", "unbound", 0)
        self.assertEqual(list(self.state.iterdir()), [])

    def test_expired_and_future_approval(self):
        for field, value in (("expires", "2001-01-01T00:00:00Z"), ("valid_from", "2098-01-01T00:00:00Z")):
            with self.subTest(field=field):
                original = self.binding[field]
                self.binding[field] = value
                self.machine_slot.return_value = (self.root, self.write_binding())
                stale = open_installed()
                with self.assertRaisesRegex(StateError, "validity interval"):
                    stale.initialize()
                self.assertEqual(list(self.state.iterdir()), [])
                self.binding[field] = original

    def test_revocation_denies_existing_and_restarted_adapter(self):
        self.director.initialize()
        activation = self.authority.read_bytes()
        other = _DirectorInstallation(self.root, self.pin)
        other.revoke()
        self.authority.write_bytes(activation)
        self.director.revoke()
        for candidate in (self.director, _DirectorInstallation(self.root, self.pin)):
            with self.assertRaisesRegex(StateError, "revoked"):
                candidate.record("task-a", self.artifact, 0)
        self.assertEqual(list((self.state / "events").iterdir()), [])

    def test_missing_or_interrupted_authority(self):
        (self.root / "revoked.fixture.tmp").write_bytes(b"revoked")
        with self.assertRaisesRegex(StateError, "interrupted authority"):
            self.director.initialize()
        (self.root / "revoked.fixture.tmp").unlink()
        self.authority.unlink()
        with self.assertRaises(StateError):
            self.director.initialize()
        self.assertEqual(list(self.state.iterdir()), [])

    def test_active_record_for_another_pin_cannot_authorize(self):
        self.authority.write_bytes(f"active {'c' * 64}\n".encode())
        with self.assertRaisesRegex(StateError, "revoked or unavailable"):
            self.director.initialize()
        self.assertEqual(list(self.state.iterdir()), [])

    def test_document_edit_and_descriptor_repin(self):
        self.director.initialize()
        path = self.documents / "gate_b.md"
        path.write_bytes(b"edited")
        with self.assertRaisesRegex(StateError, "approval document changed"):
            self.director.record("task-a", self.artifact, 0)
        self.binding["documents"]["gate_b"]["sha256"] = hashlib.sha256(b"edited").hexdigest()
        self.binding["tasks"].append("task-c")
        repin = self.write_binding()
        with self.assertRaisesRegex(StateError, "installation pin changed"):
            self.director.record("task-a", self.artifact, 0)
        self.machine_slot.return_value = (self.root, repin)
        replacement = open_installed()
        with self.assertRaisesRegex(StateError, "differs from replay"):
            replacement.record("task-c", self.artifact, 0)

    def test_manifest_revision_and_dispatch_flag_are_checked(self):
        previous = self.binding["revision"]
        self.binding["revision"] = "f" * 64
        with self.assertRaisesRegex(StateError, "manifest revision mismatch"):
            _DirectorInstallation(self.root, self.write_binding())
        self.binding["revision"] = previous
        self.binding["model_dispatch"] = True
        with self.assertRaisesRegex(StateError, "unsupported installation"):
            _DirectorInstallation(self.root, self.write_binding())

    def test_wrong_machine_and_relocated_installation(self):
        target = self.root.parent / "copy"
        shutil.copytree(self.root, target)
        with self.assertRaisesRegex(StateError, "unsupported installation"):
            _DirectorInstallation(target, self.pin)
        with patch.object(installation, "machine_fingerprint", return_value="f" * 64):
            with self.assertRaisesRegex(StateError, "unsupported installation"):
                _DirectorInstallation(self.root, self.pin)

    def test_wrong_runtime_principal_is_rejected(self):
        with patch.object(installation, "principal_identity", return_value="different-identity"):
            with self.assertRaisesRegex(StateError, "unsupported installation"):
                _DirectorInstallation(self.root, self.pin)

    def test_machine_selection_change_fences_existing_handle(self):
        first_owner = (self.root, self.pin)
        adapter = open_installed()
        adapter.initialize()
        selected = (self.root.parent / "competing", "f" * 64)
        self.machine_slot.side_effect = lambda first_owner: (self.root, self.pin) if first_owner else selected
        with self.assertRaisesRegex(StateError, "first-owner anchor"):
            adapter.record("task-a", self.artifact, 0)
        with self.assertRaisesRegex(StateError, "first-owner anchor"):
            open_installed()
        self.assertFalse(selected[0].exists())
        self.assertEqual(list((self.state / "events").iterdir()), [])
        selected = first_owner
        self.assertEqual(adapter.record("task-a", self.artifact, 0)["sequence"], 1)

    def test_missing_first_owner_denies_write(self):
        def read_slot(first_owner):
            if first_owner:
                raise FileNotFoundError("first-owner slot")
            return self.root, self.pin

        self.machine_slot.side_effect = read_slot
        with self.assertRaisesRegex(StateError, "machine-installed authority unavailable"):
            open_installed()
        self.assertEqual(list(self.state.iterdir()), [])

    def test_state_directory_replacement(self):
        self.director.initialize()
        saved = self.root / "previous"
        self.state.rename(saved)
        shutil.copytree(saved, self.state)
        with self.assertRaisesRegex(StateError, "storage identity changed"):
            self.director.record("task-a", self.artifact, 0)

    def test_hardlinked_approval_file_and_unsafe_document_name(self):
        source = self.documents / "manifest.md"
        os.link(source, self.root / "alias.md")
        with self.assertRaisesRegex(StateError, "private regular file"):
            self.director.initialize()
        self.binding["documents"]["manifest"]["file"] = "../alias.md"
        with self.assertRaisesRegex(StateError, "document binding"):
            _DirectorInstallation(self.root, self.write_binding())

    def test_hardlinked_state_event(self):
        target = self.root.parent / "redirect"
        target.mkdir()
        (self.state / "events").mkdir()
        link = self.state / "events" / "00000001.json"
        target_file = target / "event.json"
        target_file.write_bytes(b"unchanged")
        os.link(target_file, link)
        with self.assertRaisesRegex(StateError, "private regular file"):
            self.director.initialize()
        self.assertEqual(target_file.read_bytes(), b"unchanged")

    def test_directory_redirect_is_rejected(self):
        target = self.root.parent / "redirect"
        target.mkdir()
        alias = self.root.parent / "junction"
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(target)],
                           check=True, capture_output=True)
        else:
            alias.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(StateError, "reparse point|real directory"):
            _DirectorInstallation(alias, self.pin)
        self.assertEqual(list(target.iterdir()), [])

    def test_authority_rechecked_between_event_and_checkpoint(self):
        self.director.initialize()
        original = state._atomic_replace

        def lose_authority(path, data):
            original(path, data)
            if path.parent.name == "events":
                (self.root / "revoked").write_bytes(f"revoked {self.pin}\n".encode())

        with patch.object(state, "_atomic_replace", side_effect=lose_authority):
            with self.assertRaisesRegex(StateError, "revoked"):
                self.director.record("task-a", self.artifact, 0)
        saved = json.loads((self.state / "checkpoint.json").read_bytes())
        self.assertEqual(saved["sequence"], 0)
        self.assertEqual(len(list((self.state / "events").iterdir())), 1)

    def test_uncertain_effect_survives_restart_and_cannot_be_bypassed(self):
        self.director.initialize()
        self.director.record("task-a", self.artifact, 0)
        self.director.hold("task-b")
        restarted = _DirectorInstallation(self.root, self.pin)
        for operation in (restarted.read, lambda: restarted.record("task-b", self.artifact, 1)):
            with self.assertRaisesRegex(StateError, "uncertain previous effect"):
                operation()
        self.assertEqual(len(list((self.state / "events").iterdir())), 1)

    def test_interrupted_event_checkpoint_commit_is_not_retried(self):
        self.director.initialize()
        original = state._atomic_replace

        def lose_checkpoint(path, data):
            if path.name == "checkpoint.json":
                raise OSError("injected checkpoint failure")
            return original(path, data)

        with patch.object(state, "_atomic_replace", side_effect=lose_checkpoint):
            with self.assertRaisesRegex(OSError, "injected"):
                self.director.record("task-a", self.artifact, 0)
        restart = _DirectorInstallation(self.root, self.pin)
        with self.assertRaisesRegex(StateError, "event/checkpoint mismatch"):
            restart.record("task-a", self.artifact, 0)
        self.assertEqual(len(list((self.state / "events").iterdir())), 1)

    def test_live_process_lock_blocks_append_and_revoke(self):
        self.director.initialize()
        source = str(Path(installation.__file__).resolve().parents[1])
        script = (
            "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
            "from build_vault_goal_runner.state import _local_lock\n"
            "with _local_lock(Path(sys.argv[2])):\n"
            "    print('locked', flush=True)\n"
            "    sys.stdin.read()\n"
        )
        with subprocess.Popen(
            [sys.executable, "-B", "-c", script, source, str(self.state / "state.lock")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        ) as process:
            try:
                self.assertEqual(process.stdout.readline().strip(), "locked")
                for operation in (self.director.revoke, lambda: self.director.record("task-a", self.artifact, 0)):
                    with self.assertRaisesRegex(StateError, "busy"):
                        operation()
                self.director.hold("task-a")
                self.assertTrue((self.state / "uncertain").is_file())
            finally:
                process.stdin.close()
                process.wait(timeout=10)
        with self.assertRaisesRegex(StateError, "uncertain previous effect"):
            self.director.record("task-a", self.artifact, 0)
        self.assertEqual(list((self.state / "events").iterdir()), [])
