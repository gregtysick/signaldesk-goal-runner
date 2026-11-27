# Build Vault Goal Runner

**Working single-host, manually launched nonproduction Codex pilot. Not a production release or general-purpose multi-agent runtime.**

Build Vault Goal Runner keeps an approved task graph outside agent sessions. The user-level pilot launches real Codex file-proposal and independent reviewer sessions, runs required Python checks, records exact artifacts and receipts, advances accepted dependencies and resumes local work. A temporary current-user Windows watchdog has demonstrated restart after the whole controller was killed during a real build, followed by successful tests, completion and unchanged replay.

See [Pilot instructions and limits](docs/pilot.md) and the [synthetic manifest](docs/synthetic-manifest.json). Real calls use the current ChatGPT subscription with per-run technical preflight receipts. Ordinary authorized subscription use does not require a new owner policy approval. Synthetic fixtures remain available for offline tests; their substitution tests do not qualify real agents or providers.

[Multica connection preparation](docs/multica.md) adds live read-only discovery and a Verifier packet/evidence interface. It does not yet dispatch to Multica. Engineer can remain a standalone agent while Builders and Verifier use Multica.

## Current prototype

- JSON event records and a checkpoint with hash-chain verification.
- Local process locking and fail-closed detection of interrupted saves.
- An installation-pinned authorization adapter for deterministic state writes, with scope, document hashes, expiry and revocation checks.
- A deterministic worker-selection policy that prefers a qualified alternate after safe reconciliation and waits when no compliant lane is available.
- Deterministic tests that do not use external services or model calls.
- User-level controller, bounded repair feedback, expiry/pause checks and pinned manifest from initialization.
- Three-task synthetic integration tests, real controller kill/recovery, no-duplicate replay and Windows process-tree tests.
- Independently verified three-task real Codex build, separate review, five actual unit tests and whole-controller scheduled restart.
- Required syntax/unittest receipts before acceptance, including minimum test count and rejection of skipped/expected-failing suites.
- Known pre-model subscription limits wait for capacity without model polling or account rotation; uncertain mid-model outcomes still require reconciliation.

The caller must route all writes to one qualified coordination endpoint. A local file lock is not a distributed lock. Do not use the prototype to control production tasks or synchronized replicas.

## Run the pilot

The controller is conventional Python software; it is not an AI agent. It starts from an already approved task manifest and delegates actual work to the selected implementation agent. The current real Codex adapter has been qualified on Windows for bounded trials; the controller is designed to be portable. Remote agents and alternate execution hosts need their own qualified adapter and preflight. Multica and adaptive routing are not prerequisites for the direct pilot.

Use the manual init, run, watch and status commands in [Pilot instructions](docs/pilot.md). No scheduler is required for a foreground run. The current candidate has demonstrated two real tasks, four separate native Codex turns, six actual passing unit tests, continuation after a clean controller exit and unchanged replay. A separate independent reviewer accepted the original bounded demonstration on recomputed receipt evidence; post-completion cache drift was documented. That review did not certify permanent installation. No permanent service or general-purpose skill is installed by cloning this repository.

## Run the tests

Requires Python 3.11 or later; no third-party packages are required.

```sh
PYTHONPATH=src python -B -m unittest discover -s tests -v
```

## Status and safety

Same-user local state is an operational control, not a hostile-worker security boundary. Real agent replacement, Multica, arbitrary repository edits/build commands, multi-host migration and production acceptance remain open. This pilot owns disjoint file outputs and Python checks; it is not yet the universal engineering builder. The protected installation work is preserved and deferred. See [Design notes](docs/design.md) for the earlier experimental primitives.
