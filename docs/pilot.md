# User-level Goal Runner pilot

## Qualified scope

One host, one controller task at a time, a disposable workspace, and a pinned approved manifest. Tasks run serially with dependency gates. Worker profiles declare role, capabilities and cost rank; the least-ranked eligible profile is selected. Separate processes propose file contents and review exact bytes. They do not own the goal. Worker and reviewer invocations, feedback, cooldowns and repair counts survive restart.

The Codex adapter has completed an independently verified real three-task file-proposal/review build with automatic Python test gates and controller restart. Its preflight record is technical qualification under the existing owner's task authority, not an extra policy approval for ordinary subscription use. The synthetic adapter remains a fixture for offline tests. Parallel work, arbitrary repository edits/build commands, real provider failover, Multica integration and canonical skill installation remain later qualification work.

## Run a synthetic goal

Python 3.11+; no external packages. From the repository in PowerShell:

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
$pilotRoot = Join-Path $env:LOCALAPPDATA ('bvgr-pilot-' + [guid]::NewGuid().ToString('N'))
py -3 -B -m build_vault_goal_runner init --root $pilotRoot --manifest docs/synthetic-manifest.json --approval-source 'Reference the actual owner approval here'
py -3 -B -m build_vault_goal_runner run --root $pilotRoot
py -3 -B -m build_vault_goal_runner status --root $pilotRoot
```

The root must not exist before `init`. `run` automatically processes eligible tasks and reviews. A completed run can be repeated without another worker invocation or artifact rewrite. `watch` also waits for temporarily unavailable profiles, with bounded polling and no model calls during idle waits. Neither command is an OS service or survives the death of its own process without an external launcher.

`status` shows the last persisted state and controller PID, not proof that that PID is currently alive. Exact accepted artifact and receipt drift is rejected. A semantic failure latches `blocked`; no automatic restart clears that hold. A known subscription limit before model start instead records `waiting` and a provider-reset cooldown; `watch`/the watchdog can resume when capacity returns. The cooldown covers profiles of the same current account, without rotating accounts. Missing/unsafe account evidence and uncertain mid-model failures still hold. Binding drift/expiry prevents writes. Adding a `PAUSE` file stops subsequent work; removing it permits rechecking current authority. User-owned approval and state files are not cryptographically authenticated approval provenance.

## Actual test gates

Tasks may declare `checks: ["python-syntax"]` or `checks: ["python-syntax", "python-unittest"]`. Unittest execution requires a pinned `check_runtime` native Codex executable/hash in the manifest and runs a fixed Python test loader under `codex sandbox -P :read-only`. No arbitrary shell-command field is accepted. `minimum_tests` defaults to one; the real proof required five. Failures, errors, skipped tests, expected failures, unexpected successes, or an empty/too-small suite cannot produce acceptance. Syntax-only validation does not execute code.

After independent review, the controller saves `checking` before executing checks. An exact-artifact check receipt is required before dependencies advance. Test failures feed bounded repair instructions; assertions must not be weakened to hide defects. Repairing an already accepted dependency is not automated by this disjoint-output pilot and requires engineering diagnosis. Interrupted checks can be resumed without redoing model work. A test timeout holds for inspection.

## Recovery and review

The controller records a complete proposal before changing workspace files. Each file has a known before-state and desired hash. Restart skips an already-matching file and finishes the remaining proposed effects. It never adopts an unrelated existing file. Accepted artifacts must continue matching their review receipts before dependencies advance.

An interrupted read-only agent may finish and publish its uniquely bound completion receipt. The controller waits rather than dispatching a duplicate. If the receipt never appears, it holds for process/usage reconciliation. A failed Codex call holds because provider usage or remote termination can remain uncertain even after the local tree stops. Local acceptance-journal interruption can also hold for explicit reconciliation; unattended recovery is not asserted for every possible crash point.

Windows links, junctions, hardlinked artifacts and invalid paths are rejected on inspection. Checks are best effort under the normal user account; concurrent hostile path swaps are outside this pilot's security claim.

## Temporary Windows watchdog proof

The reviewed helper installs a uniquely named current-user Limited/Interactive task for a disposable synthetic or qualified Codex goal, repeats once a minute, expires after a bounded interval, and refuses to overwrite an existing task. Codex roots require a current manifest-bound technical preflight grant covering the profile IDs. It needs no administrator token, SYSTEM identity, registry/ACL changes or new account. It runs while the user is logged on. It does not claim boot/logon recovery or execution while the computer is off.

```powershell
py -3 -B tests/windows_watchdog_demo.py
```

This optional integration exercise creates a unique LOCALAPPDATA root, installs a temporary task, kills the whole controller after task one, observes the scheduler resume remaining tasks, verifies three review receipts and replay idempotence, then removes the task. Its exact report, task XML and install/removal logs remain under that root. Failure evidence is preserved. `windows_pilot_watchdog.ps1 -Action Remove -Root <root>` is the ownership-checked rollback if cleanup is interrupted. The unique task expires automatically, but a retained expired definition may still need removal.

## Codex dispatch boundary

The existing native Codex executable and its hash, model and reasoning level must be explicitly selected in each profile. The adapter forces ChatGPT authentication, ignores user config, removes API-key environment routes, disables apps/plugins/shell/multi-agent features and web search, requests read-only/no-tools structured file proposals, and retains JSONL output and usage. Windows launches the model process suspended, assigns its kill-on-close job and then resumes it. Metadata is attached to its own job before account RPCs. A very small no-RPC startup interval remains between creating the metadata process and assigning its job.

Before each call, metadata checks require the expected ChatGPT plan, available ordinary usage, zero paid credits, a matching pseudonymous account binding from the independently reviewed, manifest-bound dispatch grant, and selected model/reasoning availability. The controller repeats that account check immediately before native execution using the same explicit login/provider route, environment and working directory. The binding is derived from account metadata and must be kept local; it is not anonymous or secret. Metadata and exec are separate processes; a login can change between check and launch. Do not change the active login during a trial. The native metadata server may read user configuration while exec ignores it, so the effective authentication storage must be checked during preflight. This is not a guarantee of atomic account identity or provider billing behavior. A missing/unaccounted successful-turn usage record holds the run. These are subscription-route checks and bounded invocation controls, **not a hard per-call token or monetary ceiling**. The owner explicitly withdrew the agent-written no-model/hard-ceiling candidate on November 18. Normal existing-subscription development proceeds under the owner's existing scope without another such approval. Technical preflight, scoped manifests and truthful actual test evidence still apply. No reusable active dispatch grant is shipped or inferred from initializing a synthetic pilot.

November 19 verified proof: three tasks, six actual Codex calls through the existing ChatGPT Plus lane, Terra low worker/medium fresh reviewer, five actual unit tests and syntax checks, whole-controller kill and scheduled restart, completion and unchanged replay. A separate reviewer recomputed the hash chain, exact review/check/artifact/log pins and task cleanup. The CLI selection is verified; native JSONL does not separately report the backend model ID. No live provider-limit event or real-provider failover was induced. The quota-wait branch is tested deterministically, not claimed as a real quota-reset demonstration. The temporary task was removed after the proof. Source command and test details remain in project-local evidence rather than embedding private machine paths in this repository.

## Tests

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
py -3 -B -m unittest discover -s tests -v
```

The inherited Windows adapter suites repeat inherited cases; aggregate counts are not unique behavior counts. Windows job tests verify actual process-tree termination using harmless Python children. Linux skips Windows-specific tests. The synthetic pilot suite includes CRLF/Unicode, repair cap persistence, repair drift, blocked-state persistence, clean scheduler bootstrap, controller kill, partial application, fallback, waiting, scope/manifest drift and replay.

## Rollback

Stop/remove only the unique pilot task using the helper. Preserve its root for evidence. No production files are changed. Revert the exact pilot Git commit if required; retain earlier protected-installation history. Do not enable unqualified agents or new paid provider routes as a rollback side effect.
