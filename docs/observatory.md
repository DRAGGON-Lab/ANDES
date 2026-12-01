# ANDES Observatory MVP

The Observatory is a Python 3.12 CLI and a local dashboard for authorized workflow metadata. The synthetic walkthrough uses the same archive and analytics as the operator interface. [Proposed storage ADR](decisions/ADR-011.md) · [Proposed live-pilot protocol](observatory-pilot-protocol.md)

## Run the synthetic walkthrough

From the Observatory checkout, with uv and Python 3.12 available:

```sh
uv sync --locked
demo_root=$(mktemp -d)
demo_root=$(cd "$demo_root" && pwd -P)
obs_python="$PWD/.venv/bin/python"
demo_archive="$demo_root/observations"
demo_project=f8045dcc-cdc2-4a3b-b54a-ab91f815bf09

"$obs_python" -m observatory --archive "$demo_archive" demo
"$obs_python" -m observatory --archive "$demo_archive" report --project "$demo_project"
"$obs_python" -m observatory --archive "$demo_archive" serve --project "$demo_project"
```

Open the loopback URL and enter the launch secret printed in the terminal. The Overview should show 12 terminal turns, 1,560 inclusive tokens and zero human-accepted tasks. The fixture includes four simulated scope corrections, an A3.1 task with a ready handoff, and a fabricated PR #80 cycle with five reviews and one unknown finding count. None of the PR facts describes the real PR. The Tasks view shows the exact evidence pins and two linked skill observations. Ctrl-C stops the server. The synthetic archive is separate and can be replayed.

## Contracts and analytics

The [existing v1 CLI and schema](experience-event-contract.md) remain synthetic. The [live v2 schema](../schemas/experience-event-v2.schema.json) keeps the same fifteen families, four provenance channels, A3.1 references and typed omissions. It uses controlled access and closed dimensions for measurement provenance, runtime environment, deployment, experiment, activity and counter epoch. A dimension carries the event's explicit provenance. An experiment association needs human feedback or simulated provenance.

The operator selects normalized event files, A3.1 evidence with its separate caller context, or metadata that has already been sanitized to the GitHub import schema. The GitHub shape is illustrated by the [fabricated fixture](../observatory/fixtures/pr-80.json). The importer accepts stable repository-local PR, review, commit, CI-run attempt and issue IDs with closed states, optional source times, and measured or omitted findings. Observation time governs GitHub import window filters. No API fetch, repository walk or native history discovery occurs. A3.1 raw records and caller context stay outside the archive. Exact pins, projected outcomes and the verifier's readiness, acceptance and resume results remain distinct.

Read-time eligibility precedes project, cohort, task and time filters. A verified source timestamp controls time-window membership, with an inclusive start and exclusive end. Rows with unknown source time stay out of time-constrained reports. Synthetic context time is part of the unchanged v1 input protocol. The demo derives its observation epoch locally and production intake takes UTC from the host application.

Metrics include populations, coverage, definitions and provenance. A terminal runtime event and a human-accepted task use different authorities. Cumulative resource values use ordered deltas inside one scope and epoch. Tied conflicting samples, missing intervals and resets break delta continuity. Complete eligible parent measurements have priority over child measurements. Coverage reflects unmatched or partial measurements. Ambiguous operation scopes remain visible at their observed scope. Cached input and reasoning output are displayed separately and never added to inclusive input plus output. The inclusive sum pairs measurements with the same scope and interval basis. Monetary cost is unknown. Any comparisons across runtime, stable, candidate, synthetic or actual observations are exploratory.

Rules are versioned and configurable through a closed JSON file passed to `propose --rules`. The [default config](../observatory/proposals.py) requires five eligible and three supporting observations for recurrence and ten comparable measured observations for resource outliers. Outliers use strictly more than twice the within-population median by default. The engine tracks exact support and population pins because a changed denominator can invalidate a proposal. Each proposal carries a hypothesis, alternative explanation, validation plan, invariants, prospective benefits and costs, and missingness. A documented review procedure remains necessary to attribute causes. The browser and CLI use the same query implementation.

## Prepare an authorized live archive

Run these steps only after the institutional review described in the [pilot protocol](observatory-pilot-protocol.md). The CLI keeps collection disabled on initialization and binding. Select a fresh owner-controlled archive directory outside both repositories, `.andes` and the Codex home. Use a canonical absolute project root. `archive_base` below is a private working directory separate from the repository.

```sh
archive_base=$(mktemp -d)
archive_base=$(cd "$archive_base" && pwd -P)
archive="$archive_base/live"
project_id=$("$obs_python" -c 'import uuid; print(uuid.uuid4())')
project_root=$(cd /path/to/reviewed/project && pwd -P)
obs() { "$obs_python" -m observatory --archive "$archive" "$@"; }

obs init --dataset live
obs doctor
obs setup bind --project "$project_id" --path "$project_root" --adapter hooks
obs setup hooks --project "$project_id"
```

Review the hook plan, including exact inserted bytes, file modes and before/after digests. Apply only the preview you approved. The candidate modifies the project hook file and records its own journal and receipt. The operator reviews and trusts the exact hooks in Codex using the native `/hooks` interface. Setup leaves trust and activation with the operator.

```sh
obs setup hooks --project "$project_id" --approve "$approved_setup_sha256"
until=$("$obs_python" -c 'from datetime import datetime, timedelta, timezone; print((datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))')
obs consent grant --project "$project_id" --until "$until" \
  --category session_started --category session_ended --category turn_started --category tool_outcome
obs enable --project "$project_id" --grant "$consent_ref" --approve-policy "$policy_sha256" \
  --institutional-approval "$approval_file"
obs status
```

Use the printed grant ID and policy pin. The separately selected approval JSON must contain exactly `schema_version` (`1.0.0`), `project_id`, `consent_ref`, `policy_sha256`, `policy_version`, `collector_version`, `role` (`maintainer`) and an exact `decision_sha256`. The operator verifies that the digest identifies the real institutional decision and retains that decision in its approved custody. The CLI verifies the local record's scope and stores its exact byte pin.

### Managed stream and manual imports

Select `exec-json` at binding in place of `hooks` for the managed stream. Grant only the requested event categories, including `turn_completed` and `resource_sample` for terminal and usage measures. Start the producer yourself from the authorized project. Generate one run UUID per distinct invocation and reuse it only when replaying the same stream.

```sh
run_id=$("$obs_python" -c 'import uuid; print(uuid.uuid4())')
(cd "$project_root" && codex exec --json "Run the authorized task") | \
  obs import exec-json --project "$project_id" --cwd "$project_root" --run-id "$run_id"
```

The consumer receives the stream through stdin and projects fixed classes and counters before storage. It never starts a model or opens a transcript. A pipe may contain sensitive raw data in memory. Keep it within the authorized operator account and omit raw stream redirects. Driver-generated recording times change on retry while the archive retains the first validated bytes for the same projection. A refused line increments the final refusal count. Other successfully committed lines remain available. Native hook errors return the same passive JSON response as successful observations and can create coverage gaps.

Choose `manual` for a project with only explicit file imports. An operator may also import explicitly authorized manual metadata alongside one configured native adapter.

```sh
obs import events /path/to/normalized-event.json
obs import a31 --context /path/to/caller-context.json /path/to/contract.json /path/to/attempt.json
obs import github /path/to/sanitized-metadata.json
obs inspect --project "$project_id" --event "$event_id"
obs report --project "$project_id" --filter provenance=observed
obs propose --project "$project_id"
obs propose --project "$project_id" --proposal "$proposal_id" --disposition investigate
```

Use `a31_metadata`, `github_metadata` and `lineage_metadata` consent categories for those imports. Cross-task ancestry requires `import a31 --lineage FILE`, where the independently authorized JSON holds `schema_version: "1.0.0"`, `project_id`, and v1-shaped `parent_tasks` in the same project with both exact contracts already available or imported. Live and synthetic archives refuse each other's event versions.

### Disable, revoke, delete and export

```sh
obs disable --project "$project_id"
obs consent revoke --project "$project_id" --grant "$consent_ref"
obs prune --project "$project_id"
obs prune --project "$project_id" --approve "$approved_prune_sha256"
obs delete --project "$project_id" --event "$event_id"
obs delete --project "$project_id" --event "$event_id" --approve "$approved_delete_sha256"
```

Suspension stops intake and preserves separately authorized reads. Revocation and expiry hide the affected records and dependent results immediately. An approved prune or deletion physically removes selected rows and dependent entries. The plan lists exact event and evidence pins. Large cascades require smaller leaf-first selections within the transaction limits. The archive suppresses same-grant replay of deleted data using keyed entries until grant expiry. The operator tracks separately copied data in the pilot custody register.

```sh
obs export --project "$project_id" --proposal "$proposal_id" --public --show-preview
obs export --project "$project_id" --proposal "$proposal_id" --public \
  --approve "$approved_export_sha256" --output "$export_directory/proposal.json"
```

Use a separate owner-only export directory and an unused output filename. The public proposal strips project IDs, raw pins and task identities. The public check screens the exact decoded projection for credential patterns. The explicit preview and digest bind the exact UTF-8 export and its access class. The same procedure supports controlled event bundles with `--event`. Bundles preserve original bytes in base64. Live normalized events are controlled. The operator reviews public bytes for identifying or sensitive content that survives a pattern screen before forwarding them to AEGIS or any other destination.

### Reverse instrumentation and recover

```sh
obs disable --project "$project_id"
obs uninstall --project "$project_id"
obs uninstall --project "$project_id" --approve "$approved_uninstall_sha256"
```

An unchanged managed file restores its original bytes and mode. Unrelated hook groups survive setup and reversal. A concurrent or manual edit of the managed file requires reconciliation and leaves its bytes in place. Quiesce other editors during setup and recovery. After an interruption, use `obs setup recover --project "$project_id"` and apply the approved recovery pin. It finalizes or clears the pending journal according to the actual file hash. Archive deletion is an independent operation. Back up only under approved custody.

## Native coverage

The reference runtime is CLI 0.172.0 on macOS ARM64. The probe uses a disposable project and an isolated scripted provider. Hook collection is limited to startup and end, prompt-submission turn starts, and Bash post-tool observations. The hook wire format cannot establish the frontend surface or tool success. The managed `exec --json` path supplies terminal turn outcomes and input, output, cache and reasoning counters. App-server hook and skill discovery is separate evidence. Skill execution, subagent lifecycle, Desktop dispatch and an approved live pilot retain separate verification status. [Native receipts](evidence/observatory/README.md)

The dashboard uses local assets with the DRAGGON Lab structural violet and an accessible deep-violet text/control pairing. [Palette reference at the Neruda design candidate](https://github.com/DRAGGON-Lab/Neruda/blob/0285be965e24bb89b6edac661d22ab5d64bf157f/docs/n1-3b-design.md)
