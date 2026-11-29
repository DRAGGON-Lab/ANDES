# Project context v1

A3.2 produces a bounded orientation inventory over the files of an existing
project. A3.3 consumes the versioned [project context schema](../schemas/project-context-v1.schema.json).
The project keeps its existing layout and source documents. The CLI treats
commands, instructions, links and recorded grants as data.

## Index and retrieve

Run with the repository's locked Python environment. Supply a physical project
directory and an existing physical directory for any external input or export.
On macOS, use `/private/tmp` for paths under the system temporary directory.

```sh
project=/path/to/project
scratch=/path/to/external/scratch
.venv/bin/python -B scripts/orient_project.py index --project "$project" \
  --scope solver --source field-notes/solver-plan.rst --export "$scratch/context.json"

.venv/bin/python -B scripts/orient_project.py retrieve --project "$project" \
  --index "$scratch/context.json" --category normative --query solver
```

Both commands emit JSON. `index` writes to stdout by default. `--export` creates a
new file with mode 0600 subject to umask. The existing destination and directory
tree are preserved on refusal. Keep the target and external export parent in
place while the command runs.

The root and selected component's ancestors contribute applicable instructions,
README files, and recognized static metadata. Root and component documentation
directories include conventional docs, design, specification, decision, and
evidence locations. Repeat `--source PATH` for a different layout. Paths are
literal and project-relative. For example, the [mixed-layout exercise](../tests/fixtures/project-orientation/blind/)
uses conventional component guidance alongside an explicitly located runbook.
Source discovery follows directory entries only under conventional documentation
trees and along the selected component path. Markdown titles supply line ranges.
Text outside Markdown has a whole-file range. Discovered shell examples include
a small set of recognized test invocations in fenced shell blocks. Static test
commands also come from declared or test-like Make targets and package
scripts, and from recognized tool configuration such as pytest settings.
These commands are candidates for inspection.

Retrieval filters by repeated `--source-id`, repeated `--category`, and
`--scope`. The scope filter uses the captured index's coverage. Query terms
must match within a single relative path and section heading, using
case-insensitive word matching. Results prioritize explicit selection, narrower
applicable scope, trusted authority and match count, then relative path and
line. The default limit is five and the maximum is twenty. Retrieval returns
references with one-based inclusive line ranges. For an excerpt, pass
`--excerpt --source-id EXACT_ID` for one eligible source from a current index.
The excerpt begins on line 1 and uses at most 4 KiB of source UTF-8. Its output
reports truncation. To use a stale index for navigation, inspect its diagnostics
and re-index before relying on an excerpt. Wrong-root and invalid selections
exit 1. Stale reference-only retrieval on the same root exits 0 and carries
`status: stale`.

## Identity and observations

`index_sha256` covers `index` as compact sorted-key ASCII JSON with a final LF.
The stable sources are ordered by relative path. A source ID hashes the exact
UTF-8 path and the source digest hashes the exact file bytes. The inventory
digest covers the ordered path and byte-digest records. It is separate from
the optional caller-supplied scientific snapshot digest. Equivalent clones
can reproduce the stable index with the same options, sources and control
inputs. Use an explicit lowercase UUIDv4 with `--project-id` when available.

The `observations` envelope holds source, directory and metadata-only entry identities together
with the Git observation. Retrieval compares admitted bytes and identities,
entrypoint and test-target observations, directory membership metadata, and
the bounded Git observation. Changed, removed and
same-byte replaced sources stale the index. Directory changes can stale an
index conservatively. Exported packets are local observation records. Resume
or transfer to a different checkout calls for re-indexing and caller trust.

The Git probe compares staged metadata with HEAD and compares raw admitted
bytes and executable mode with staged blob IDs. The whole-worktree state is
always `unknown`. The lightweight probe supports ordinary local .git
directories with a bounded index and standard object store. Linked worktrees,
alternates, split indexes and unsupported object layouts can yield an unknown
Git observation. The probe uses inert Git configuration for read-only
`ls-files` and `ls-tree` in a disposable external directory. It inspects Git
metadata and avoids worktree refresh, configured helpers, path filters, and
unrelated worktree payloads. Assume a quiescent local Git object store when
relying on a probe. [Git status](https://git-scm.com/docs/git-status) · [Git diff-files](https://git-scm.com/docs/git-diff-files)

## Classification, declarations and trust

Source categories distinguish normative guidance, intended specifications,
implementation metadata, coordination, observed evidence, and information.
Each source records its classification basis and authority status. An
independently supplied `--bindings FILE` maps exact project-relative paths
to byte-level SHA-256 pins, classifications, and optionally scopes. ADRs need
an explicit `decision` value of `accepted` or `superseded` for trusted
disposition. Filename and prose classifications stay unbound in the absence
of a caller pin. Multiple bound candidates with indistinguishable precedence
are reported with both references.

A binding file is an external JSON object keyed by source path. For each path,
use `sha256` with the exact digest and `category` with one of `normative`,
`specification`, `implementation`, `coordination`, `evidence`, or
`informational`. Use `scope` for a relative component or `.` for project
scope. A binding classifies an admitted source and provides an optional
disposition. Use `--source` when the path also needs discovery.

The optional `project-orientation.json` specification supports a literal
`version` string, an `entrypoints` map from names to relative file paths, and a
`test_targets` list of literal target names. The index checks entry types,
recognized static target declarations and version equality. Matching rules
are lexical and bounded. Ambiguous metadata and missing context remain
visible. `Version: …` lines in prose and the known ANDES installer/rollback
case produce review candidates. On accepted ANDES main, references identify the
affected lines of `PRODUCT.md` and `ARCHITECTURE.md` and the exact accepted
A2.4/A2.5 evidence. Proposed wording lives in `proposed_actions`.

## A3.1 records and the A3.3 boundary

Repeat `--record PATH` to admit an explicit project-owned A3.1 record. Pass a
separate external `--context FILE` conforming to the [A3.1 caller context](task-evidence-contract.md#offline-checks-and-authority)
and supply the expected `--project-id`. For standalone research and Git dirty
snapshots, also pass `--snapshot-sha256` from the operator's independent
inventory. An orientation inventory contains eligible context files.
Caller snapshots describe the actual protected scientific or implementation
inputs.

Lifecycle output separates exact contract and project binding, current source
binding, protected input equality, evidence freshness and handoff freshness.
The existing semantic validator evaluates current observations and checks
the identity and ancestry of all supplied records. Explicitly supplied,
untracked lifecycle records remain visible in Git observations and can
describe an otherwise clean source checkout. Later implementation revisions
can match current evidence while the contract
retains its initial revision and protected inputs. Historical, failed, partial
and omitted records retain their status and reference. Recorded grants and
prerequisites describe what was supplied. Every proposed action is a
recommendation. A3.3 should recheck source and caller context freshness and
obtain authority through its own task boundary.

## Limits

Discovery admits up to four directory levels, 4,096 entries, 128 sources,
256 KiB per source and 4 MiB of source bytes total. External index packets are
limited to 16 MiB. Source reads reject symbolic links, path aliases, hard
links, filesystem crossings, nested repositories, unsupported entries and
observable changes during reads. Hidden paths, installer state, skills, and
conventional private, controlled, data and credential locations are outside
discovery, including explicit source locators. Operators should use separate
controlled locations for restricted material with project-specific names.
Read-only access can update access times under host filesystem policy.
