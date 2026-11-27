# Multica connection preparation

This is a read-only discovery client and a strict review-packet interface. It is **not yet a live Multica dispatcher**. It does not create, assign, cancel, rerun or complete issues, change agents, unpause projects or start model calls.

## Roles

| Role | Responsibility |
| --- | --- |
| Project Sponsor | Existing domain specialist supplying requirements and functional acceptance |
| Engineer | Standalone engineering agent: architecture, hands-on implementation, integration and technical acceptance |
| Builders | Multiple adaptable Multica execution records; provider, host and model are selected for the task |
| Verifier | Separate review actor/context supplying independent findings and evidence; no implementation fixes |
| Goal Runner | Existing durable orchestration software; it does not become another named Chief Engineer |

Engineer need not have a Multica record. Do not clone it into Multica solely to satisfy a lead field. Resolve the current authorized engineering owner from the owning build's records; a future replacement blueprint is not proof of a completed cutover.

## Read-only native discovery

```powershell
python -B -m build_vault_goal_runner.multica --executable <existing-native-cli-path> --workspace <exact-workspace-uuid> --project <existing-project-uuid> --save <new-snapshot-path>
```

Use the existing authenticated CLI; the client does not read, print, copy or change login credentials. Exact workspace, project and agent UUIDs are required. It checks project/workspace binding and obtains live agent settings, runtime heartbeats and recent execution state. Only an explicit read-command allowlist is implemented. Fuzzy names and mutation operations are refused before subprocess execution. An existing snapshot is not overwritten.

Environment/MCP/runtime-config values are not exported. Instructions and arbitrary custom arguments are hashed. Only an exact `-p <profile>` or `--profile <profile>` selector is exposed when it matches the restricted profile-name format. A fingerprint is a configuration observation, not account, permission, model entitlement or qualification proof. The snapshot intentionally does not mark an online or idle agent qualified. Use actual task/tool, scope, cancellation, account/capacity and independent acceptance receipts from the owning qualification workstream.

## Verifier packet

`review_packet(...)` freezes:

- Task/request nonce, implementer identity, distinct Verifier identity and implementer execution/context.
- Exact source revision and complete relative artifact hash set in a named frozen worktree.
- Existing approved manifest hash and plan reference.
- Required checks, read-only implementation scope and explicitly permitted temporary test-write roots.
- Existing repair count/limit and the owning project's receipt location.

These are per-task execution details. They do not require a larger standing Verifier persona, a new database or another project tracker. The runtime must separately prove/enforce its read-only or isolated execution behavior. Multica `permission_mode=private` controls who can invoke the record; it is not a filesystem sandbox.

The result returns `task_id`, `packet_sha256`, `source_revision`, `artifact_hashes`, `reviewer_id`, `review_run_id`, `verdict`, `findings` and structured `checks`. Each check has a name, status and evidence SHA-256. PASS/FAIL/NEEDS-REVIEW follows the canonical Verifier blueprint. FAIL and NEEDS-REVIEW never advance dependencies.

## Trusted observations, not model assertions

`accept_review(...)` also requires the actual reviewing agent and execution IDs from the authenticated runtime history. For PASS, the caller supplies `ObservedCheck` objects collected independently from real check/receipt observations: actual task/actor/run/source/artifact bindings, pass/fail outcome and nonempty evidence bytes. These objects must **not** be reconstructed from the model's claims. Required PASS evidence hashes are recomputed from those observed bytes; stale, missing, failed or different-run evidence is rejected. Unresolved findings above low severity conflict with PASS.

This validates correlation and the observed check gate. It does not itself perform tests, fetch evidence bytes, establish actor independence, grant permissions, authenticate a provider or detect every dishonest claim. The collector, qualified review runtime and existing deterministic checks remain necessary. The new packet/client has unit and live read-only discovery evidence; it is not an end-to-end Multica review qualification.

## Next actual integration proof

Once the worker and review actors have their real qualification receipts and the intended scoped execution is authorized, bind a disposable existing-project task to the actual Builder and a different Verifier. Preserve the approved artifact/check set, native task IDs, test output, cancellation/recovery and single-writer receipts. Reconcile the previous execution before a replacement writes. Keep failures and repair counts; do not substitute another worker UUID into an old identity-specific approval or treat an online heartbeat as a passed task.

The standalone Engineer transition and any existing project ownership/description cleanup belong to their active owning workstream. Do not change production, unrelated project assignments, provider defaults, billing, credentials or another workspace as a side effect of preparing the adapter.
