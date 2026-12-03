# Run the offline task lifecycle

`scripts/task_lifecycle.py` uses the [A3.2 project context packet](project-context-contract.md) and writes existing [A3.1 v1 task, observation and handoff records](task-evidence-contract.md). Run it using the locked local environment. The operator independently chooses the project directory and component scope and supplies the exact orientation packet SHA-256, a v1 validation context, and any source inventory. Keep the operator's context and approval separate from the task producer. The CLI performs local comparisons. The operator establishes the authenticity and completeness of the supplied trust inputs.

## Inputs

- `--project` and `--scope` identify the physical checkout and the indexed component. The default scope is `.`. The packet must identify the UUID in the independent `--context` and have current local observations. When the index recorded bindings or a historical validation context, supply the matching bytes using `--bindings` and `--orientation-context`. These controls describe orientation at index time and are distinct from current operator authority. Resolve conflicting guidance and obtain a complete diagnostic report before freezing.
- For a standalone snapshot or a Git identity with a snapshot digest, supply `--source-inventory` with the exact JSON bytes pinned by `context.source.snapshot_sha256`. Supply the same hash when indexing. The inventory is a sorted list of unique project-relative entries shaped like `{"path":"solver/run.py","sha256":"<64 lowercase hex characters>"}` or `{"path":"solver/old.py","deleted":true}`. The lifecycle CLI checks selected paths and bytes through the existing bounded project reader. For Git it compares HEAD, staged metadata, admitted files, and selected deletions. The operator supplies any whole-worktree clean assertion and selects the source coverage. Keep the checkout quiescent during verification.
- `--context` is a separate v1 `validation_context` with the expected project, task, owner, source, protected input map, authorized grant, and prior contract pin. Fresh proposal contexts may use 64 zeroes for `contract_sha256`, with empty `checks`, `accepted_dependencies` and `external_evidence` when appropriate. Supply the exact candidate pin for `freeze`. The task's protected input map must equal the operator's map. The workflow records digests and leaves protected payload custody with the operator.
- `--facts` contains `risks` (a nonempty list of applicable categories), `requested_rigour` (L0–L3), and `task` (the v1 task fields besides `schema_version`, `kind`, `source`, `rigour`, and `supersedes`). Include the proposed project and task, owner, protected input digests, scope, grant, gate and criteria. The named write paths must stay within the selected component and the independent grant.
- `--store` names an existing project-owned directory with mode 0700, outside the source tree. Operator files and exports also live outside the tree. Use paths under `/private/tmp` for a macOS temporary directory.

## Route and freeze

| Risk fact | Floor |
| --- | --- |
| `disposable-exploration` | L0 |
| `bounded-engineering` | L1 |
| `consequential-interface` | L2 |
| `central-scientific-claim`, `high-risk` | L3 |

An unresolved consequential risk requires operator resolution. Use `unresolved-consequential-risk` to record it as a refusal. The strongest applicable risk, requested level, caller minimum, and prior required level determine the result. The CLI returns those inputs and the determining fields. Supply the v1 controls for the required level. L0 is eligible for an exploratory freeze. The v1 current verifier withholds confirmatory and release credit for it.

```sh
cli=scripts/task_lifecycle.py
.venv/bin/python -B "$cli" propose --project "$project" --scope "$scope" \
  --orientation "$packet" --orientation-sha256 "$packet_pin" --context "$context" \
  --facts "$facts" --source-inventory "$inventory" --store "$store" --output "$candidate"

# After independent operator review, point --context at the context with the exact candidate pin.
.venv/bin/python -B "$cli" freeze --project "$project" --scope "$scope" \
  --orientation "$packet" --orientation-sha256 "$packet_pin" --context "$approved_context" \
  --facts "$facts" --source-inventory "$inventory" --store "$store" --candidate "$candidate"
```

The proposal writes a new candidate file and reports its exact byte digest. Freeze recomputes the proposed contract, checks candidate contents, and requires the operator to pin the actual bytes. It stores the immutable candidate as `$store/<digest>.json`. Retrying the same exact freeze with current authority preserves that file and reports the same digest. Both verbs write a JSON result to stdout and return exit 1 with diagnostic codes when blocked.

For revisions, present the accepted predecessor in that store under its digest. The new candidate links to it through `supersedes`. Preserve existing hard criteria, conditions and named checks and any required human gate. To freeze a protected change, supply the v1 `revision_approval` with both exact digests and provenance. Prior records remain available for replay.

## Capture one authorized observation

Supply the current project and orientation inputs described above, the current v1 context, and the private store. The context must pin a frozen contract. `capture --approval FILE` takes a separate operator-owned JSON object with these fields.

| Field | Value |
| --- | --- |
| `context_sha256` | SHA-256 of the exact current context bytes |
| `origin`, `checkout` | Absolute physical paths to the original project and its separate execution checkout |
| `check_id` | The contract's named measurement |
| `argv`, `executable_sha256` | Argument list with an absolute executable path and its exact byte digest |
| `scope` | The subset of the frozen grant for this command, with `permissions: ["local-test"]` and a positive `limits.wall_seconds` |
| `artifacts` | Optional map from output IDs to selected file paths in the command's write scope |

Orient the isolated checkout before capture. The host profile permits reads of admitted source files, the selected executable and system runtime resources. The selected write scope permits named regular files or new file paths under existing directories. Keep sensitive inputs outside the checkout and supply their independent digests. Network access and subprocess creation are denied in the command. The current backend uses macOS host containment. If the host cannot enforce the profile, record `not_run` with the reason. The subprocess receives a fixed local environment and exact argv.

Capture launches only physical native Mach-O binaries directly in `/bin` or `/usr/bin` on the running macOS read-only root volume. Each path component must be root-owned, free of symlinks and on that same volume. The launcher relies on the kernel's mount and pathname enforcement and trusts the booted OS and privileged host administration to keep the volume and mount layout stable through execution. Writable copies, scripts and other executable locations are outside this guarantee. A private directory or file mode alone does not protect against a same-owner writer. Unsupported identity conditions refuse execution or record `not_run`.

The executable digest identifies the launched binary. It does not pin dyld, the shared cache, individual frameworks or other system runtime resources allowed by the sandbox. Those resources remain part of the trusted host environment. Capture records the host OS and sandbox profile alongside the executable digest.

A successful capture publishes a fresh owner-only bundle under the attempt ID. It contains the v1 attempt and receipt, bounded stdout and stderr, an environment record, and fresh selected outputs. Output limits are disclosed in the receipt. An unavailable or unchanged selected output turns an otherwise successful command into a partial observation. Timeout and interruption stop the process group and retain the observations available at that point. An outcome of `failed`, `timed_out`, `interrupted`, `partial`, or `not_run` can still result in a successful record publication. Read the reported outcome to distinguish them.

Use `record --attempt FILE --receipt FILE` to preserve explicitly supplied v1 review, human attestation, or measurement omission bytes. Supply the current context separately. The receipt must pin the attempt and match its declared contract check. Publishing a review records the observation. Independence and evidence credit are assessed during verification.

## Verify current evidence

Use `verify` with the current project orientation, operator context, and store. Repeat `--record FILE` for exact attempts, receipts, the quality assessment, and a handoff when applicable. Include support or lineage records explicitly. For every output of a receipt selected by the operator's context, supply `--artifact RECEIPT_SHA256:ID=FILE` to confirm its bytes. Locators in incoming records are descriptive data.

Verification rechecks the current source and protected input identities, then uses the v1 validator for contract controls, observation bindings, evidence lineage and review independence. The output includes separate review readiness, human acceptance and resume readiness fields, all six quality dimensions, and the history of selected attempts and receipts. A pass without current evidence appears as `not_run` with its recorded status preserved. Historical outcomes, omissions and available exit codes remain inspectable. The command exits 1 for a blocked verification. Both capture and verification use an advisory checkout lock to keep cooperating measurements and current reads from overlapping.

## Hand off and resume one action

Use `handoff` with the source checkout's current orientation, operator context, and frozen contract. Supply `--interrupted-attempt` and `--interrupted-receipt` with the exact v1 measurement records, `--details` with the handoff narrative and references, `--action` with the next measurement, and `--output` with a new destination outside the source tree.

The details file has `summary`, `completed_work`, `changed_artifacts`, `evidence`, `decisions`, `blockers`, `omitted_checks`, `prerequisites`, and `human_gates`. Except for the human-readable summary, those fields keep their v1 handoff shape. The action has `check_id`, `argv`, `executable_sha256`, `scope`, and optional `artifacts` as in capture. The returned v1 handoff binds the three exact interruption and action digests in `next_action.description`. The proposed handoff still needs its operator pin.

The receiving operator supplies these independently.

- The former owner's v1 `--handoff-context`, including the exact `handoff_approval.handoff_sha256` and current selected evidence for work carried forward.
- A current v1 `--context` for the successor. Its frozen contract uses `supersedes` to pin the former contract, a distinct owner and grant, and `revision_approval` for both exact digests. Protected inputs and source must agree across the transfer.
- A capture `--approval` bound to the receiving context and checkout. Its measurement fields must match the exact handoff action.
- The explicitly selected `--record` and `--artifact` values for the former owner's evidence. Supply the original interruption files with `--interrupted-attempt` and `--interrupted-receipt`.

Index the receiving checkout with `orient_project.py index` before invoking `resume`. Supply its new orientation packet and exact pin, the source inventory when applicable, and the project store. A packet from the former physical checkout is stale at intake. Owner conflicts, stale required evidence, blockers, unresolved prerequisites, human gates and missing approvals block execution.

The former context must verify the handoff's carried-forward evidence, artifacts, decision provenance and supporting lineage. Other hard checks remain required, and an explicitly selected observation for the authorized action must have current credit. If the former context has no observation binding for the interrupted check, that exact check remains pending until the authorized retry. Optional failed, partial and omitted soft observations remain inspectable through `verify` on the former context. They earn no success credit. For a standalone `not_run` attempt, select a `not_run` receipt with the expected producer and no observed artifacts. An individual check can also be omitted within a larger executed attempt.

A successful intake claims the approved handoff once and runs the action under the capture boundary. The fresh v1 attempt points to the original interrupted attempt's exact digest through `resumes`. Check the returned observation outcome, then verify under the successor context with fresh selected evidence. Supply the interrupted attempt as ancestry. Earlier receipts stay historical for the successor contract. A claimed handoff requires a new decision before another action, including when the host records an omission.

## Verification

```sh
UV_CACHE_DIR="$cache" uv sync --offline --locked
.venv/bin/python -B -m unittest discover -s tests -p 'test_task_*.py' -v
```

The tests create disposable standalone and Git projects and supply separate synthetic authority. They exercise all levels, freshness, owner and scope conflicts, evidence controls, exact approvals, protected inputs, and preserved predecessor bytes. Run the [Foundation checks](development-workflow.md) at the candidate revision. [Design decision](decisions/ADR-012.md)
