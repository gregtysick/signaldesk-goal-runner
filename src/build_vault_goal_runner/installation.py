"""Local authorization boundary for the director's deterministic state writes."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import stat
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .state import EventStore, StateError, _atomic_replace, _local_lock


_IDENTIFIER = re.compile(r"[a-zA-Z0-9_-]{1,60}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_DOCUMENT = re.compile(r"[a-zA-Z0-9_-]{1,80}[.]md")


def _matches(pattern: re.Pattern, value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise StateError("duplicate installation field")
        result[key] = value
    return result


def _inspect(path: Path, directory: bool) -> os.stat_result:
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & 0x400:
        raise StateError("installation path contains a reparse point")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise StateError("installation path is not a real directory")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise StateError("installation file is not a private regular file")
    return info


def _identity(info: os.stat_result) -> tuple[int, int]:
    if not info.st_ino:
        raise StateError("filesystem identity unavailable")
    return info.st_dev, info.st_ino


def _local_path(path: Path) -> None:
    if not path.is_absolute() or ".." in path.parts:
        raise StateError("installation needs an absolute local path")
    if os.name == "nt":
        if not re.fullmatch(r"[A-Za-z]:\\", path.anchor) or (
            ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(path.anchor)) != 3
        ):
            raise StateError("installation needs a fixed local volume")
    for parent in reversed((path, *path.parents)):
        _inspect(parent, directory=True)


def _read_file(path: Path, limit: int = 1024 * 1024) -> bytes:
    before = _inspect(path, directory=False)
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if _identity(before) != _identity(opened):
            raise StateError("installation file changed during open")
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    current = _inspect(path, directory=False)
    same_content = {(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_nlink)
                    for info in (before, opened, after, current)}
    # Windows path and descriptor stat expose different meanings for ctime.
    if (len(same_content) != 1 or before.st_ctime_ns != current.st_ctime_ns
            or opened.st_ctime_ns != after.st_ctime_ns or len(data) > limit):
        raise StateError("installation file changed or exceeds its size bound")
    return data


def machine_fingerprint() -> str:
    """Return the host binding used by the trusted installer."""
    try:
        if os.name == "nt":
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                                0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                identity, _ = winreg.QueryValueEx(key, "MachineGuid")
        else:
            identity = Path("/etc/machine-id").read_text(encoding="ascii").strip()
        if not isinstance(identity, str) or not identity.strip():
            raise StateError("empty native machine identity")
        return hashlib.sha256(identity.strip().casefold().encode("utf-8")).hexdigest()
    except (OSError, ValueError) as exc:
        raise StateError("native machine identity unavailable") from exc


def _expiration(value: object) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value):
        raise StateError("invalid approval timestamp")
    return datetime.fromisoformat(value)


def principal_identity() -> str:
    """Identify the runtime account, independent of environment user labels."""
    if os.name != "nt":
        return f"uid:{os.geteuid()}"
    try:
        windows = ctypes.create_unicode_buffer(32768)
        size = ctypes.windll.kernel32.GetSystemWindowsDirectoryW(windows, len(windows))
        if not 0 < size < len(windows):
            raise StateError("Windows system directory unavailable")
        result = subprocess.run([str(Path(windows.value) / "System32" / "whoami.exe"), "/user", "/fo", "csv", "/nh"],
                                check=True, capture_output=True, timeout=5)
        identities = re.findall(rb'"(S-1-(?:[0-9]+-)*[0-9]+)"', result.stdout)
        if len(identities) != 1:
            raise StateError("Windows principal unavailable")
        return identities[0].decode("ascii")
    except (OSError, subprocess.SubprocessError) as exc:
        raise StateError("Windows principal unavailable") from exc


def _read_machine_slot(first_owner: bool) -> tuple[Path, str]:
    if os.name == "nt":
        import winreg

        key_path = r"SOFTWARE\Build Vault\Goal Runner"
        if first_owner:
            key_path += r"\FirstOwner"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path,
                            0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            root, root_type = winreg.QueryValueEx(key, "InstallationRoot")
            pin, pin_type = winreg.QueryValueEx(key, "InstallationSHA256")
        if root_type != winreg.REG_SZ or pin_type != winreg.REG_SZ:
            raise StateError("invalid machine-installed authority")
        return Path(root), pin

    config = Path("/etc/build-vault-goal-runner")
    _local_path(config)
    slot = config / ("first-owner.json" if first_owner else "bootstrap.json")
    for path in (config, *config.parents, slot):
        info = path.lstat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise StateError("machine-installed authority is writable outside root")
    binding = json.loads(_read_file(slot, 4096), object_pairs_hook=_unique_object)
    if (not isinstance(binding, dict) or set(binding) != {"root", "sha256"}
            or not isinstance(binding["root"], str) or not _matches(_SHA256, binding["sha256"])):
        raise StateError("invalid machine-installed authority")
    return Path(binding["root"]), binding["sha256"]


def _installed_binding() -> tuple[Path, str]:
    selection = _read_machine_slot(first_owner=False)
    if selection != _read_machine_slot(first_owner=True):
        raise StateError("machine selection differs from the first-owner anchor")
    return selection


def open_installed() -> _DirectorInstallation:
    """Open the only machine-selected director installation."""
    try:
        root, pin = _installed_binding()
        return _DirectorInstallation(root, pin)
    except (OSError, ValueError) as exc:
        raise StateError("machine-installed authority unavailable") from exc


class _DirectorInstallation:
    """Service-internal adapter. Bootstrap inputs belong to the trusted launcher."""

    def __init__(self, root: Path, pinned_sha256: str):
        self._root = Path(root)
        self._pin = pinned_sha256
        try:
            _local_path(self._root)
            self._host = machine_fingerprint()
            self._principal = principal_identity()
            self._binding = self._load_binding()
            self._store = _InstalledStore(self)
            self._verify_paths_and_pin()
        except (OSError, ValueError) as exc:
            raise StateError("installation authority unavailable") from exc

    def _load_binding(self) -> dict:
        raw = _read_file(self._root / "installation.json", 65536)
        if not _matches(_SHA256, self._pin) or hashlib.sha256(raw).hexdigest() != self._pin:
            raise StateError("installation descriptor does not match the launcher pin")
        config = json.loads(raw, object_pairs_hook=_unique_object)
        if not isinstance(config, dict) or set(config) != {
            "schema", "installation_id", "machine", "principal", "root_path", "root_identity", "state_identity",
            "revision", "documents", "tasks", "valid_from", "expires", "model_dispatch",
        }:
            raise StateError("invalid installation descriptor")
        if (type(config["schema"]) is not int or config["schema"] != 1
                or config["machine"] != self._host or config["model_dispatch"] is not False
                or config["principal"] != self._principal
                or config["root_path"] != os.path.normcase(str(self._root))
                or not _matches(_IDENTIFIER, config["installation_id"])
                or not _matches(_SHA256, config["revision"])):
            raise StateError("unsupported installation scope or machine")
        documents = config["documents"]
        if not isinstance(documents, dict) or set(documents) != {
            "architecture", "technical_plan", "gate_a", "gate_b", "manifest", "policy", "freeze",
        }:
            raise StateError("incomplete approval document bundle")
        filenames = set()
        for source in documents.values():
            if (not isinstance(source, dict) or set(source) != {"file", "sha256"}
                    or not _matches(_DOCUMENT, source["file"])
                    or not _matches(_SHA256, source["sha256"])
                    or source["file"].casefold() in filenames):
                raise StateError("invalid or repeated approval document binding")
            filenames.add(source["file"].casefold())
        if config["revision"] != documents["manifest"]["sha256"]:
            raise StateError("manifest revision mismatch")
        tasks = config["tasks"]
        if (not isinstance(tasks, list) or not tasks
                or not all(_matches(_IDENTIFIER, task) for task in tasks)
                or len(set(tasks)) != len(tasks)):
            raise StateError("invalid task scope")
        if _expiration(config["valid_from"]) >= _expiration(config["expires"]):
            raise StateError("invalid approval interval")
        return config

    def _verify_paths_and_pin(self) -> None:
        _local_path(self._root)
        if _installed_binding() != (self._root, self._pin):
            raise StateError("machine-selected coordinator changed")
        binding = self._binding
        for key, path in (("root_identity", self._root), ("state_identity", self._root / "state")):
            identity = list(_identity(_inspect(path, directory=True)))
            if (not isinstance(binding[key], list) or any(type(part) is not int for part in binding[key])
                    or binding[key] != identity or identity[0] != binding["root_identity"][0]):
                raise StateError("coordinator storage identity changed")
        if hashlib.sha256(_read_file(self._root / "installation.json", 65536)).hexdigest() != self._pin:
            raise StateError("installation pin changed")

    def _verify(self) -> None:
        try:
            self._verify_paths_and_pin()
            if any(self._root.glob("revoked.*.tmp")):
                raise StateError("interrupted authority change")
            if (os.path.lexists(self._root / "revoked")
                    or _read_file(self._root / "authority", 80) != self._authority_value("active")):
                raise StateError("current authority revoked or unavailable")
            now = datetime.now(timezone.utc)
            if not _expiration(self._binding["valid_from"]) <= now < _expiration(self._binding["expires"]):
                raise StateError("approval is outside its validity interval")
            bundle = self._root / "documents"
            if _inspect(bundle, directory=True).st_dev != self._binding["root_identity"][0]:
                raise StateError("approval documents are on a different volume")
            for source in self._binding["documents"].values():
                if hashlib.sha256(_read_file(bundle / source["file"])).hexdigest() != source["sha256"]:
                    raise StateError("approval document changed")
        except (OSError, ValueError) as exc:
            raise StateError("installation authority unavailable") from exc

    def _authority_value(self, status: str) -> bytes:
        return f"{status} {self._pin}\n".encode("ascii")

    def initialize(self) -> None:
        """Initialize a separately provisioned, empty, bound state directory."""
        self._store.initialize()

    def verify_authority(self) -> tuple[str, tuple[str, ...]]:
        """Read the current revision and scope without creating or modifying state."""
        self._verify()
        return self._binding["revision"], tuple(self._binding["tasks"])

    def read(self) -> dict:
        return self._store.read()

    def record(self, task: str, artifact_sha256: str, expected_sequence: int) -> dict:
        """Record deterministic evidence. This operation does not accept a task."""
        if not _matches(_SHA256, artifact_sha256):
            raise StateError("invalid artifact digest")
        if (not _matches(_IDENTIFIER, task) or task not in self._binding["tasks"]
                or type(expected_sequence) is not int or expected_sequence < 0):
            raise StateError("task or state sequence outside installed scope")
        payload = {"installation": self._pin, "task": task, "artifact": artifact_sha256}
        return self._store.append(f"{task}-evidence", payload, expected_sequence)

    def hold(self, task: str) -> None:
        """Latch uncertainty even if other deterministic events already advanced."""
        if not _matches(_IDENTIFIER, task) or task not in self._binding["tasks"]:
            raise StateError("task outside installed scope")
        try:
            self._verify_paths_and_pin()
            path = self._store.root / "uncertain"
            # Creation is itself the fence. Even an empty or partial marker
            # blocks advancement, and this operation cannot lose lock contention.
            with path.open("xb") as marker:
                marker.write(f"{self._pin} {task}\n".encode("ascii"))
                marker.flush()
                os.fsync(marker.fileno())
            if os.name != "nt":
                directory = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        except FileExistsError:
            if not os.path.lexists(self._store.root / "uncertain"):
                raise
        except OSError as exc:
            raise StateError("uncertain-effect hold could not be persisted") from exc

    def revoke(self) -> None:
        """Installation-owner operation, serialized with every state writer."""
        try:
            self._verify_paths_and_pin()
            with _local_lock(self._root / "state" / "state.lock"):
                self._verify_paths_and_pin()
                path = self._root / "revoked"
                if not os.path.lexists(path):
                    _atomic_replace(path, self._authority_value("revoked"))
                elif _read_file(path, 80) != self._authority_value("revoked"):
                    raise StateError("invalid revocation state")
        except OSError as exc:
            raise StateError("could not establish revocation") from exc


class _InstalledStore(EventStore):
    def __init__(self, installation: _DirectorInstallation):
        self._installation = installation
        super().__init__(installation._root / "state", installation._verify)

    def _check(self) -> None:
        self._installation._verify()
        expected = {"events", "checkpoint.json", "state.lock"}
        try:
            for path in self.root.iterdir():
                if path.name.casefold().split(".", 1)[0] == "uncertain":
                    raise StateError("uncertain previous effect requires reconciliation")
                if path.name not in expected:
                    raise StateError("unexpected coordinator state entry")
                if _inspect(path, directory=path == self.events).st_dev != self.root.stat().st_dev:
                    raise StateError("coordinator state is on a different volume")
                if path == self.events:
                    for entry in path.iterdir():
                        if not re.fullmatch(r"\d{8}[.]json", entry.name):
                            raise StateError("unexpected or interrupted event")
                        _inspect(entry, directory=False)
        except OSError as exc:
            raise StateError("could not inspect coordinator state") from exc

    def _empty_checkpoint(self) -> dict:
        return dict(super()._empty_checkpoint(), installation=self._installation._pin)

    def _read_locked(self) -> dict:
        state = super()._read_locked()
        for event_id, payload in state["events"].items():
            if (not isinstance(payload, dict)
                    or set(payload) != {"installation", "task", "artifact"}
                    or payload["installation"] != self._installation._pin
                    or payload["task"] not in self._installation._binding["tasks"]
                    or event_id != f'{payload["task"]}-evidence'
                    or not _matches(_SHA256, payload["artifact"])):
                raise StateError("unbound coordinator history")
        return state
