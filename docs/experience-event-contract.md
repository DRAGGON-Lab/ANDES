# ANDES Observatory experience event contract v1

[A11.1](https://github.com/DRAGGON-Lab/ANDES/issues/23) · [Proposed ADR-010](decisions/ADR-010.md) · [Draft 2020-12 schema](../schemas/experience-event-v1.schema.json)

O1 validates explicitly supplied synthetic metadata. The event and validation
context use schema version `1.0.0`. The Observatory has its own version
boundary. [ADR-008](decisions/ADR-008.md) governs task and evidence authority,
and the [accepted core artifact](evidence/a2-5-acceptance.md) retains its
existing release and installer contracts.

## Event identity and payload

A producer assigns a lowercase UUIDv4 to each event. The logical key is
`(project_id, event_id)`. Fingerprint the exact UTF-8 file with SHA-256,
including any trailing whitespace. The digest lives outside the event record.
Identical deliveries collapse into one event. The batch fails if the same
logical key carries different bytes. Session and turn IDs are opaque UUIDv4s.
Use null for unavailable or inapplicable correlation. A turn ID requires a
session ID. Session lifecycle events require a session and null turn, and
turn lifecycle and tool outcomes require both IDs.

`recorded_at` is a UTC timestamp. `observation_time` carries either `at` in
UTC or an `unknown` omission code. UTC times have up to six fractional
digits and end in `Z`. Preserve `source` using the A3.1 source identity with a
typed reason for an unknown source. Optional `input_sha256` and
`environment_sha256` pin independently identified metadata without embedding
its contents. Evidence can contain an A3.1 evidence key, an optional A3.1
artifact selector and a bounded locator. All references are treated as
metadata. The CLI reads only its explicit context and event file arguments.

The dataset is synthetic. Separately, `provenance` selects exactly one
same-named object in `data`. Each event type closes its payload and admits
the channels listed below. A synthetic fixture may model an observed event.
A simulated correction belongs in `data.simulated`, and has no human
feedback authority.

| Event type | Channels | Metadata |
| --- | --- | --- |
| `session_started` | observed, simulated | Runtime, optional version and opaque model ID |
| `session_ended` | observed, simulated | Runtime outcome |
| `turn_started` | observed, simulated | Initiator class |
| `turn_completed` | observed, simulated | Runtime outcome |
| `tool_outcome` | observed, simulated | Tool ID and runtime outcome |
| `skill_invoked` | observed, simulated | Skill ID from an invocation |
| `skill_loaded` | observed, simulated | Skill ID from confirmed loading |
| `skill_use_inferred` | inferred, simulated | Skill ID and inference basis |
| `interaction_observed` | observed, simulated | Interaction class |
| `human_correction` | human feedback, simulated | Correction target class |
| `human_approval` | human feedback, simulated | Plan, action or scope approval class |
| `review_requested` | observed, simulated | Review ID |
| `review_result` | observed, simulated | Review ID and result category |
| `review_resolved` | observed, simulated | Review ID and resolution category |
| `resource_sample` | observed, inferred, simulated | Metric, unit, scope, counter semantics and measurement |

Human feedback uses the wire value `human_feedback`. Invocation, loading and
inference convey different observations. A review request, result and
resolution may share a review UUID, without implying that the other stages
occurred. Outcomes preserve success, failure, interruption and uncertainty.
Resource measurements use a nonnegative JSON integer or a typed omission.
Zero is a measured value. Scope is a project, session, turn or opaque
operation. Project, session and turn scope IDs must match the corresponding
field on the event. Samples identify their metric and unit and declare either
cumulative or incremental semantics. V1 leaves counter reconciliation to
consumers.

## Tasks and discovery state

`task` is explicitly `unlinked` or `linked`. A linked event supplies the A3.1
task ID, exact contract digest, attempt ID and exact attempt digest. The
caller context must pin that combination, within the event’s project, and
the attempt’s source identity. Only this binding may supply rigour, learning
mode and human acceptance. A turn, tool outcome or classified approval
confers no A3.1 task-acceptance credit.

When present, `state` declares a project-scoped UUID as a root or a child.
A child gives one explicit parent key. Repeated declarations of the same
state must agree on its parent, task binding and source. All referenced
parents must be defined in the supplied batch, regardless of order.
Cross-project links and cycles fail. An edge between different linked tasks
requires a same-project child-to-parent relation supplied in the context and
pinned to both exact contracts. Edges between linked and unlinked states
fail. An event may omit state entirely. Runtime correlation never creates a
state edge.

## Consent and public eligibility

The caller supplies the closed `validation_context` schema definition
separately from events. It contains a synthetic `as_of` time, consent grants,
task bindings, task parent relations and exact public approvals. A grant
matches the project and consent UUID, collector UUID and version, the policy
digest, event type, access and retention cutoff. Grant windows are
start-inclusive and end-exclusive. A known observation falls between the
grant start and recording. Recording must fall in the grant window and be
no later than `as_of`. Revocation blocks validation even of older events.
An event expires at its retention cutoff. The caller is responsible for
selecting current authoritative inputs and custody. The validator compares
supplied metadata and creates no records or collection state.

Public eligibility additionally requires public access and explicitly approved
`(project_id, event_sha256)` for every event in the supplied batch. Evidence
locators are ineligible for public export. The checker screens decoded
metadata using the locked offline pattern detectors and a supplemental credential
prefix check. Neither uses allowlists. Closed payloads exclude transcripts, prompts, raw tool input or
output and arbitrary keys. The caller must still review the exact bytes for
confidential data that fits permitted identifiers or fingerprints. The result
reports eligibility only.

```sh
uv sync --locked
examples=tests/fixtures/experience
.venv/bin/python scripts/validate_experience.py validate --context "$examples/context.json" \
  "$examples/simulated.json" "$examples/observed.json"
.venv/bin/python scripts/validate_experience.py check-public-export --context "$examples/context.json" \
  "$examples/simulated.json" "$examples/observed.json"
```

Inputs are limited to 64 KiB per event, 1 MiB for context and 1,024 event
arguments, including duplicate deliveries. Only regular files are read.
The CLI reports JSON with sorted unique diagnostics and fixed field
locations. Exit codes are 0 for success, 1 for refusal and 2 for invalid
arguments. On successful validation `event_count` is the number of unique
events. Public checks emit no record data or counts.

## Approved acceptance

> Schema rejects orphan/ambiguous transitions and secret-bearing public export; observed vs simulated fields separate; no unconsented trace ingestion.

The synthetic tests cover out-of-order branches, orphans, conflicting state
definitions, cycles and task/project boundaries. Public CLI cases pin exact
bytes and check that decoded secret canaries and rejected keys stay out of
diagnostics. Separate cases exercise observed and simulated channels,
measured zero and omissions, all fifteen payloads, consent policy mismatches,
revocation and expiry. [Acceptance tests](../tests/test_experience.py)
