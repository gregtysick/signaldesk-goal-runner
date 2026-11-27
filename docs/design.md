# Design notes

> Historical design notes for the protected-installation and authority primitives. These describe a separate, not-qualified deployment path, not the capabilities of the current user-level direct pilot. For the working direct Codex controller and temporary watchdog proof, see [Pilot instructions](pilot.md).

The prototype separates task policy from persistence. The installation adapter rechecks current authority under the state lock before appending a hash-chained event or replacing its checkpoint. If an event exists without a matching checkpoint, writes stop for reconciliation.

## Historical primitive boundaries

- `EventStore` is a low-level synthetic primitive. The director uses `DirectorInstallation` for authority and persistence.
- Locks protect cooperating processes on one host. Shared-folder synchronization does not provide distributed exclusion or protect against an offline former coordinator.
- A real controller must resolve uncertain side effects before retrying and independently verify results against exact artifact revisions.
- This historical protected-installation primitive implements no worker invocation, service, watchdog, multi-host transfer, production approval, or cost enforcement. The separate user-level pilot implements bounded worker invocation and a temporary watchdog; it does not qualify the protected deployment.
- All examples and tests use disposable synthetic data.
## Multi-agent direction

The intended director owns the goal across workers and verifies exact results before advancing dependencies. The current selection module is pure decision logic; supplied eligibility, isolation, account, budget and recovery facts are not independently authenticated. It does not dispatch, stop, reconcile or verify a worker. Multica is a potential coordination adapter, and real handoffs require separate scoped authorization and end-to-end evidence.

## Protected installation authority (design only; not qualified)

The trusted launcher enters through `open_installed()`. Windows reads `HKLM\SOFTWARE\Build Vault\Goal Runner` and its separate `FirstOwner` child in the 64-bit registry view. Both have string values `InstallationRoot` and `InstallationSHA256`. Linux reads `/etc/build-vault-goal-runner/bootstrap.json` and `first-owner.json` with keys `root` and `sha256` from root-owned storage without group/other write access. The two slots must match. A missing first-owner anchor or a changed selection blocks both existing handles and new opens. Protect the first-owner anchor against changes for the lifetime of this installation. There is no live transfer protocol. Task input supplies a task identifier, artifact digest and expected state sequence.

Launcher code, its settings, the installed package, the root and its ancestors must be protected by operating-system permissions from workers and other untrusted principals. Verify that the Windows key is administrator-controlled and that the installed service identity exclusively controls its state. Workers must use distinct OS identities without write access to installation files, the launcher or its ancestors. The runtime account binding alone cannot enforce that separation. Qualify the deployment under actual identities before permitting canonical writes.

An installation has a pre-provisioned local root, a `documents/` directory, and a pre-provisioned empty `state/` directory. The root has an `installation.json` descriptor and an `authority` record. The operator verifies exact approval bytes, approved task scope and lease interval before creating and pinning the descriptor. The descriptor includes:

- `schema` of 1, a unique `installation_id`, `machine` from `machine_fingerprint()`, and `principal` from `principal_identity()`.
- `root_path` as the platform-normalized absolute root string. `root_identity` and `state_identity` as the respective `[st_dev, st_ino]` values.
- `documents` mapping the seven roles `architecture`, `technical_plan`, `gate_a`, `gate_b`, `manifest`, `policy` and `freeze` to distinct flat Markdown filenames and lowercase `sha256` digests. Each entry uses the keys `file` and `sha256`.
- `revision` equal to the pinned manifest SHA-256, the exact `tasks` allowlist, `valid_from` and `expires` in second-resolution UTC, and `model_dispatch` set to false.

The initial authority record is the ASCII line `active <descriptor SHA-256>` followed by a newline. Only the installation owner provisions the activation record. The installer's inspection of the approval receipts establishes their meaning. Runtime revalidation compares bytes and enforces the pinned scope.

Use `verify_authority()` for a read-only bundle check before initialization. A first-owner check before initialization must establish one authoritative writer and a local, unsynchronized filesystem. Reboots may reopen the same installation and bound state after validating the scope and checkpoint. Repinning or moving an initialized coordinator requires a separately verified migration protocol. There is no automatic host takeover.

The installation owner invalidates authority through `revoke()`, which writes a durable marker under the state lock. Restoring the old activation file does not clear the marker. An unavailable, expired, interrupted or revoked record prevents state changes. State records include an installation pin and reject lost checkpoint commits. A hold creates an exclusive fail-closed marker even during lock contention. An empty or partial marker blocks progress. An in-flight deterministic write that passed its last check may finish. Subsequent operations stop for reconciliation. Reconciliation and independent task acceptance have no override in this adapter. The prototype makes no provider calls and has no dispatch path.
