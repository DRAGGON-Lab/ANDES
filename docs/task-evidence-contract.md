# Task, evidence, and handoff contract v1

A3.1 defines project-owned records and an offline verifier. Projects choose where to store and protect records. The CLI checks a named set of local inputs against a caller-supplied authority and observation context. Record validation does not establish that a claim is true, authenticate the caller, or enforce the permissions it describes. [A3.1](https://github.com/DRAGGON-Lab/ANDES/issues/20) · [Proposed ADR-008](decisions/ADR-008.md)

## Records and identity

| Record | Required information and use |
| --- | --- |
| Task contract | Project UUID, task ID, objective, source and named inputs, scope, non-goals, owner, requested and required rigour, authorization reference, criteria, and human-gate requirement. L2 and L3 also require motivation, reviewer and protected invariants. Dependencies, learning mode and predecessor are included when applicable. |
| Acceptance criterion | Stable ID, observable condition, hard or soft gate, and named checks with a purpose, eligible observation type and quality dimensions. One check ID belongs to one criterion per contract revision. |
| Attempt | Project and task, exact contract digest, unique attempt ID, owner, source, inputs and outcome. A resumed attempt may link the prior attempt's exact digest. Record checkpoints and verification receipts reference the attempt without embedding its receipts. |
| Evidence receipt | Contract, attempt digest and ID, check and criterion, observed source, inputs, observer, observation type and purpose, UTC timestamp, outcome, output identity, and limitations. Method and environment are required for executed observations. Optional fields include exit code, supporting evidence and independent review references. |
| Quality assessment | The same contract binding and all six dimensions, each with its own state, rationale and evidence list. |
| Handoff | Contract, current source and inputs, owner and scope, completed work, changed artifacts and evidence, decisions and provenance, blockers, omissions, prerequisites, next action and human gates. |

The [lifecycle schema](../schemas/task-evidence-v1.schema.json) and [standalone shared reference schema](../schemas/evidence-reference-v1.schema.json) use Draft 2020-12 and schema version `1.0.0`. Unknown versions and fields are refused. Preserve old records and create new records for a new schema or observation. V1 performs no automatic migration.

Assign a lowercase UUIDv4 once per project. Clones keep the same project identity and forks receive a new one. A Git remote, path or repository name is provenance or a locator. Logical task IDs are project-scoped. Attempt IDs are scoped to a project and task and cannot be reused for a distinct attempt snapshot. Criterion IDs survive deliberate revision. Check IDs are unique inside each contract. IDs use lowercase ASCII segments separated by periods, underscores or hyphens.

Hash the exact UTF-8 bytes of each record with SHA-256, including formatting and trailing whitespace. Keep the fingerprint outside its own record. A contract pins its predecessor in `supersedes` when revised. An evidence key is the issuing project UUID and exact evidence-record SHA-256. Artifact SHA-256 describes the artifact payload itself. The output ID disambiguates multiple outputs of a receipt. The same evidence digest can exist in independent project namespaces.

A Git source records the full commit ID and clean or dirty status. Dirty source also requires a snapshot hash of an explicit inventory of relevant inputs. For a standalone or non-Git source, use the inventory hash as its source identity. An inventory is a committed or explicitly supplied UTF-8 JSON list sorted by unique input key. Each entry contains a stable relative path or opaque identifier and the SHA-256 of its actual bytes or an explicit deletion marker. Include relevant tracked, untracked and deleted inputs, and fingerprint other inputs such as datasets by name in `inputs`. Keep externally controlled materials in their approved location. Supply an unknown-source reason for incomplete historical records. The CLI does not collect or reconstruct inventories.

## Offline checks and authority

Run the example commands from the checkout after `uv sync --locked`.

```sh
examples=tests/fixtures/task-evidence
.venv/bin/python scripts/validate_task_evidence.py structure "$examples/l1-contract.json"
.venv/bin/python scripts/validate_task_evidence.py current --context "$examples/l1-caller-context.json" \
  "$examples/l1-contract.json" "$examples/l1-attempt.json" "$examples/l1-check.json" \
  "$examples/l1-assessment.json" "$examples/l1-handoff.json"
```

The example context represents a synthetic operator decision. In use, a trusted operator supplies the context explicitly and keeps it separate from producer inputs. It pins the current and previous accepted contract, minimum rigour, owner, execution grant and ceilings, accepted dependencies, and the expected attempt, receipt, method, environment, observer and outputs for each selected check. The context also carries explicitly trusted external evidence bindings and optional revision, next-action and human-acceptance approvals. Approval provenance identifies the authoritative decision record, outside producer control.

`structure` reports `valid` or `invalid`. `current` reports `verified` or `blocked` with separate `review_ready`, `human_accepted`, and `resume_ready` fields. A result refers to its supplied context. Refusals exit 1 and report stable codes and record-relative locations. Only explicitly supplied files are read. Locator values, command strings and provenance strings are treated as data. The CLI caps individual records at 4 MiB and performs no network access or command execution.

- A revision comparison matches frozen criteria and checks by ID. External approval binds both exact digests for protected changes. A producer cannot drop `supersedes` to reset an existing contract. V1 refuses downward changes to the previously accepted required rigour or the caller's minimum. L2 needs hard independent review and reproducibility checks. L3 additionally needs domain validation, protected evaluation and scientific criticism. L0 is exploratory and cannot satisfy confirmatory or release gates. [Constitution](../CONSTITUTION.md)
- Current observations match the selected project, task, contract, attempt, criterion and check, source, named inputs, method, environment, observer, and output identity. A dated receipt stays valid as history even when the inputs change. Hard gates require observed success. Historical failure, timeout, interruption, partial progress and omission remain representable. The exit code records execution behavior. It does not determine an observation's quality or the task's acceptance.
- Quality stays independent for functional correctness, engineering quality, mathematical correctness, scientific validity, reproducibility and human understanding. Use `pass`, `fail`, `partial`, `not_run`, and `not_applicable`. Pass requires admissible current evidence for that dimension. Mathematical correctness and scientific validity need domain-specific evidence. Human understanding needs a trusted human assessment. Use the rationale to justify non-applicability, and supply an omission reason for not run. Record unsupported or unexecuted checks without giving them gate credit.
- The tool checks approval against supplied bindings. Human acceptance of a task requires matching approval for the contract and the exact evidence set used for the gate, including the chosen assessment. Review readiness can precede human acceptance. Handoff readiness separately requires an exact handoff approval, matching current owner and grant, an action within the approved scope, resolvable references and cleared prerequisites. Paths and permission names are matched as declared scope units. The validator does not infer recursive rights or confer execution authority.

Examples include [L1](../tests/fixtures/task-evidence/l1-contract.json), [L2](../tests/fixtures/task-evidence/l2-contract.json), [L3 with a non-Git snapshot](../tests/fixtures/task-evidence/l3-contract.json), and a [resumable handoff](../tests/fixtures/task-evidence/l1-handoff.json). To reproduce a blocked handoff, change its owner to another actor while keeping the trusted context. The structure remains readable and current validation reports an owner conflict and an unmatched exact handoff approval. [Regression cases](../tests/test_task_evidence.py)

## Draft shared reference for Neruda

The standalone schema names the issuer, evidence pin, issuer schema ID and version, and optional artifact ID, type and content digest. It records access, availability, an optional opaque locator, and `uses` or `derived_from` links by evidence key. Missing and unverified records include a reason and can preserve a known expected pin. An available controlled reference can support a current check through an individually pinned trusted observation. An opaque locator alone cannot resolve a required reference. ANDES does not read controlled payloads, and a standalone consumer can use the shared JSON Schema with its own verifier.

The mapping uses the public Neruda exports at `7757475fffab4fcbb83c773c8f74d7c589704008`. The fixture UUID represents the issuing project for these examples. Production projects supply their assigned UUID at export or intake.

| Existing receipt | Shared reference and interpretation |
| --- | --- |
| Build v2 | Pin SHA-256 `2156df99826fc166bfa7d5ddbf3460adc542da63681ce02b524affd92df3d001` for the exact sanitized export. Use issuer schema `neruda.build-receipt`, version `"2"`, and output selector `pdf` with `pdf_sha256`. Additional outputs can use labeled entries from `artifacts`. Retain source inputs, consumed files and external inputs as input identity, tool identities and lock/policy as environment, and verified figures as evidence relationships when the figure receipt bytes are pinned independently. Preserve the original `partial` status, exit code 0, and null source revision and dirty state. Those fields describe a standalone build with remaining visual and independent acceptance. |
| Figure v1 | Pin SHA-256 `bfe1ca84659b887dd4f95057be24c46143f6badc9492a6623f7019d17f71a386` for the exact export. Use issuer schema `neruda.figure-receipt`, version `"1"`, and map `output.sha256` to the labeled figure artifact. Map generator and data digests to provenance inputs and runtime to the observed toolchain. No Git revision is needed. |

The [build reference fixture](../tests/fixtures/task-evidence/neruda-build-ref.json) links to the separately pinned [figure reference](../tests/fixtures/task-evidence/neruda-figure-ref.json). The embedded build figure record matches the exported figure's generator, data, runtime, and output metadata. A sanitized export has its own receipt digest, while its recorded artifact hashes describe the original outputs. A successful compile, artifact hash, or verified figure link cannot establish scientific validity. [Neruda build v2](https://github.com/DRAGGON-Lab/Neruda/blob/7757475fffab4fcbb83c773c8f74d7c589704008/docs/evidence/n1-4-input-audit/article/receipt.json) · [Neruda figure v1](https://github.com/DRAGGON-Lab/Neruda/blob/7757475fffab4fcbb83c773c8f74d7c589704008/docs/evidence/n1-4/figure-receipt.json)

The synthetic chain starts at the [controlled dataset](../tests/fixtures/task-evidence/chain-dataset.json), then flows through analysis, result and figure to the [document build](../tests/fixtures/task-evidence/chain-build.json). A [missing reference](../tests/fixtures/task-evidence/chain-missing.json) has no observed bytes. These samples carry public-safe metadata only. Project indexing, automatic rigour routing, receipt collection, resumption services and Neruda N2.1 are later work.
