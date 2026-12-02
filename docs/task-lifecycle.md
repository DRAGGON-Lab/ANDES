# Propose and freeze a task contract

`scripts/task_lifecycle.py` uses the [A3.2 project context packet](project-context-contract.md) and writes existing [A3.1 v1 TaskContract records](task-evidence-contract.md). Run it using the locked local environment. The operator independently chooses the project directory and component scope and supplies the exact orientation packet SHA-256, a v1 validation context, and any source inventory. Keep the operator's context and approval separate from the task producer. The CLI performs local comparisons. The operator establishes the authenticity and completeness of the supplied trust inputs.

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

## Verification

```sh
UV_CACHE_DIR="$cache" uv sync --offline --locked
.venv/bin/python -B -m unittest discover -s tests -p test_task_lifecycle.py -v
```

The tests create disposable standalone and Git projects and supply separate synthetic authority. They exercise all levels, freshness, owner and scope conflicts, evidence controls, exact approvals, protected inputs, and preserved predecessor bytes. Run the [Foundation checks](development-workflow.md) at the candidate revision. [Design decision](decisions/ADR-012.md)
