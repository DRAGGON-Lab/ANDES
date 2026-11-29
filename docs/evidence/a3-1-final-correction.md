# A3.1 final semantic-validation correction

[PR #79](https://github.com/DRAGGON-Lab/ANDES/pull/79) · [Issue #20](https://github.com/DRAGGON-Lab/ANDES/issues/20) · [Original evidence](a3-1.md) · [Checkpoint evidence](a3-1-correction.md)

| Revision | Evidence |
| --- | --- |
| `b32925b4ea3022eedb06ebe1e4d649abb4963f1f` | Original reviewed revision. [Hosted Foundation CI](https://github.com/DRAGGON-Lab/ANDES/actions/runs/46276174248) passed 100 tests. |
| `cfddfd6758b5697a5cc80cfe6c3a6e1294417c26` | Four-correction checkpoint. [Hosted Foundation CI](https://github.com/DRAGGON-Lab/ANDES/actions/runs/46281155320) passed. The frozen-input failing-first regression was retained locally. |
| `166b12f60e77fb26fe1a1a5b8de287ba94c46c41` | Final implementation reviewed here. Tree `974f15d19bbe0ff0bb2282a9ab01fd05861148a7`. |

## Approved input policy and failing-first results

The maintainer approved exact equality between the accepted protected `TaskContract.inputs` map and current validation context. Adding, removing, or changing an entry requires an authorized revision that binds the previous and new contract digests. The current source may evolve inside the grant. Existing current-context validation binds attempt and receipt source to that actual source. Intermediate state uses the source snapshot, artifact, and evidence-reference fields.

The retained regression was completed before the fix and run against the checkpoint validator. Five subcases failed because changed datasets under both a newer and the same Git revision, a changed held-out identity, a missing named digest, and an extra digest all passed despite disagreement with the contract. Exact protected-input equality now refuses all five with `frozen_input_mismatch`.

Positive cases show that a newer Git commit, a dirty snapshot with unchanged protected inputs, and a newer standalone snapshot can pass with fresh evidence. A receipt from the previous implementation does not pass the current context. Adding, removing, and changing a protected entry each require exact revision approval. Following approval, the new evidence passes while the prior attempt and receipt remain structurally valid history and are refused for current credit. No wire field or schema version changed. [Contract](../task-evidence-contract.md#protected-inputs-and-evolving-implementation) · [Proposed ADR-008](../decisions/ADR-008.md#protected-inputs)

## Final verification and independent review

At the exact implementation revision on macOS 27.2.1 ARM64, CPython 3.12.16 and uv 0.13.10, all 26 focused tests and 111 full-suite tests passed. The full suite ran in 41.028 s. Locked dependency sync, catalog fixture and core validation, upstream inventory, offline secret scan, and diff checks passed.

- The independent scientific and authority reviewer passed the exact implementation. All 26 focused tests, 16 independent archive assertions, and six checkpoint regression replays passed. The independent checks confirmed evolving clean and dirty Git source and non-Git snapshots with fixed protected inputs, refusal of changed, omitted, and additional inputs, handoff refusal on mismatch, and explicit approval plus fresh evidence for changed contracts.
- The independent interoperability reviewer passed the exact implementation. All 26 focused tests passed. The separate replay checked both pinned Neruda exports, artifact digest mapping, acyclic provenance and exact approval, trusted native foreign bindings with and without raw bytes, substituted typed ancestry, and current-project aliases with and without stale raw receipts. No blockers remained in either review.

## Compatibility and boundaries

- The consolidated checkpoint evidence retains the original four failing-first findings and the independent concerns about omitted native aliases and typed foreign ancestry. This receipt adds the final frozen-input results and exact-revision disposition.
- The accepted `andes@0.1.0` candidate was reconstructed from `d494b312cdf30f7ab01a912bd2a3541f5c4fbccc`. The manifest SHA-256 was `6052065c1cced748f491de6464381424387f9a93355b053e2381558348aeac57` and the inventory SHA-256 was `adbce93ece376f47184c495ac8ce75839dd41468aa0800197bc30155d794f00a`. [Accepted candidate](a2-5-acceptance.md)
- The exact Neruda build-v2 and figure-v1 exports matched their reference fixture pins and recorded artifact digests. Build v2 remained `partial` with exit code 0 and no Git revision. The shared schemas, fixtures, and Neruda files were unchanged. [Neruda mapping](../task-evidence-contract.md#draft-shared-reference-for-neruda)
- The validator compares supplied identities and trust bindings. Input discovery, custody, authenticated authority, write-scope enforcement, factual correctness, and scientific truth remain external. The approved input policy is distinct from acceptance of ADR-008 or approval to merge the PR.
