# A6.1 claim and source ledger

This local candidate records claim status, exact source evidence, narrative
search provenance and limitations before scientific authoring. Use the ledger
with project-owned sources and an operator-supplied source pin file outside
the project. The schema and CLI are proposed for review under A6.1.

## Records and verification

- Assign a stable project UUIDv4 and keep claim IDs stable through manuscript
  and presentation revisions. Classify each claim as supported, contested or
  unsupported. Describe its scope and limitations. Attach supporting and
  contradictory citations separately, with a source ID, first line and exact
  excerpt for each citation.
- Store unmodified A3.1 evidence references by source ID. Preserve the
  issuer project, evidence SHA-256, and artifact ID and SHA-256. The operator
  selects source files independently, compares the incoming reference with
  their binding, and pins the exact reference and relative file paths in
  the external source pin file. A published text may be its own evidence
  record. When a reference specifies a distinct artifact, record and
  artifact hashes are checked separately and the excerpt comes from the
  artifact. Both paths may point to the same file when the bytes are shared.
- The verifier reads only bound project-relative files. It does not use
  locators as paths or fetch them. Only available public UTF-8 sources receive
  local verification credit. Missing, unverified and controlled references
  stay visible with their A3.1 metadata. Inspect controlled material through
  its approved custodian before claiming evidence support.
- Record a narrative search with a UTC time, exact single-line query, corpus,
  matches and limitations. The current replay uses Unicode case-folded
  substring matching in each verified source. A partial or unverified corpus
  cannot establish a zero-hit result. This bounded narrative search provides
  no claim of systematic coverage.
- A supported claim requires verified support and no contradictory citations.
  A contested claim records verified citations on both sides. An unsupported
  claim has no supporting citation. Contested and unsupported claims stay
  in the output and withhold readiness for use as supported claims.
  Exact excerpts establish what bytes the sources contain. Reviewers still
  assess relevance, interpretation, contrary evidence and scientific quality.

## Offline replay

From the ANDES checkout, with the existing locked verification environment:

```sh
fixture=tests/fixtures/claim-ledger
.venv/bin/python -B scripts/verify_claim_ledger.py \
  --project "$fixture/project" --ledger ledger.json \
  --source-pins "$fixture/operator-pins.json"
```

Exit 0 means structure and source checks passed for the stated supported
claims. Exit 1 means a malformed record or blocked readiness. The JSON result
gives structure and readiness separately, reports per-source verification,
and returns claim IDs and each exact shared reference for subsequent review
and Neruda linking. Neither result grants publication or scientific approval.
The committed fixture uses synthetic sources and synthetic operator authority.
Real operator pins must come through the project's authorized trust channel.

The candidate reuses the A3.1 schema and bounded project reads. It adds no
network search, shared database, core profile, lifecycle wire change or
runtime dependency. Independent review is required before adopting the
ledger interface or integrating it with Neruda.
