"""Run a bounded, no-dispatch qualification under the installed Windows identity."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(r"C:\ProgramData\BuildVaultGoalRunner")
DEADLINE = datetime(2026, 11, 25, 0, 0, tzinfo=timezone.utc)
SYSTEM = "S-1-5-18"
MANIFEST = "da5eb6aed48f394712ac35d306f9f9edef28098e7a8e13b2cc4609a226263fef"


def open_qualification_installation(installation):
    """Validate machine selection before opening an adapter or accessing state."""
    selected_root, selected_pin = installation._installed_binding()
    if selected_root != ROOT:
        raise RuntimeError("machine selection does not match qualification root")
    descriptor = installation._read_file(ROOT / "installation.json", 65536)
    if hashlib.sha256(descriptor).hexdigest() != selected_pin:
        raise RuntimeError("qualification descriptor does not match machine selection")
    director = installation.open_installed()
    if director._root != ROOT or director._pin != selected_pin:
        raise RuntimeError("installation selection changed during open")
    return director


def main() -> int:
    # -I -S prevents environment and user-site imports. The package is installed
    # next to this script in the protected directory, not in the working tree.
    if not sys.flags.isolated or not sys.flags.no_site:
        raise RuntimeError("isolated Python with site imports disabled is required")
    if Path(__file__).resolve().parent != ROOT / "code":
        raise RuntimeError("runner is outside the protected installation")
    if datetime.now(timezone.utc) >= DEADLINE:
        raise RuntimeError("qualification window expired")
    sys.path.insert(0, str(ROOT / "code"))
    from build_vault_goal_runner import installation

    if installation.principal_identity() != SYSTEM:
        raise RuntimeError("runner must execute under LocalSystem")
    director = open_qualification_installation(installation)
    if sys.argv[1:] == ["read-state"]:
        print(json.dumps(director.read(), sort_keys=True))
        return 0
    if sys.argv[1:]:
        raise RuntimeError("unsupported runner invocation")
    revision, tasks = director.verify_authority()
    if revision != MANIFEST or tasks != ("BV-GR-01", "BV-GR-02"):
        raise RuntimeError("installed scope is not the reviewed restricted scope")
    digest = hashlib.sha256(b"Build Vault deterministic qualification\n").hexdigest()
    director.initialize()
    result = director.record("BV-GR-01", digest, 0)
    if result["sequence"] != 1:
        raise RuntimeError("recorded state has the wrong sequence")
    child = subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()), "read-state"],
        check=True, capture_output=True, text=True, timeout=30, cwd=ROOT / "code",
    )
    if json.loads(child.stdout) != result:
        raise RuntimeError("fresh process failed to read the recorded state")
    try:
        director.record("BV-GR-03", digest, 1)
    except installation.StateError as exc:
        if "outside installed scope" not in str(exc):
            raise
    else:
        raise RuntimeError("out-of-scope task was accepted")
    director.revoke()
    try:
        director.read()
    except installation.StateError as exc:
        if "revoked or unavailable" not in str(exc):
            raise
    else:
        raise RuntimeError("revocation failed")
    pin = hashlib.sha256((ROOT / "installation.json").read_bytes()).hexdigest()
    if (ROOT / "revoked").read_bytes() != f"revoked {pin}\n".encode("ascii"):
        raise RuntimeError("revocation marker does not match the installation")
    evidence = {"revision": revision, "tasks": list(tasks), "sequence": 1, "revoked": True}
    output = ROOT / "qualification-result.json"
    with output.open("x", encoding="utf-8") as stream:
        json.dump(evidence, stream, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
