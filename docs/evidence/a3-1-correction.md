# A3.1 consolidated semantic-validation correction

[PR #79](https://github.com/DRAGGON-Lab/ANDES/pull/79) · [Issue #20](https://github.com/DRAGGON-Lab/ANDES/issues/20) · [Historical A3.1 verification](a3-1.md)

Original reviewed revision `b32925b4ea3022eedb06ebe1e4d649abb4963f1f` passed 100 tests in [hosted Foundation CI](https://github.com/DRAGGON-Lab/ANDES/actions/runs/46276174248). Its archived evidence remains intact.

## Publication checkpoint

The branch carries the protected-field, cross-project evidence, exact support-set, and producer corrections. Frozen-input semantics still require a maintainer decision. A failing-first frozen-input regression is retained locally and excluded from this checkpoint's suite. This checkpoint is not the final A3.1 acceptance disposition.

Provisional scientific and interoperability reviews reproduced a typed foreign-ancestry mismatch and a same-project alias bypass with omitted raw bytes. Local regressions cover both. The scientific reviewer rechecked the typed-ancestry correction and all 24 focused tests outside the pending input policy. Final exact-revision L2 re-review remains pending.

## Failing-first regressions

The new correction tests were run against the original validator. They recorded 16 failed subcases across seven test methods. The same-project external-refusal control already passed on that revision.

| Finding | Observed on the reviewed revision |
| --- | --- |
| Protected fields | Objective-only and learning-mode-only revisions, including removal of an existing mode, passed without the required revision approval. |
| Cross-project native evidence | A trusted, complete foreign native binding was rejected. The existing same-project refusal was retained as a regression control. |
| Exact support | Adding a valid unused soft check changed the support set through its foreign ancestry and invalidated an otherwise correct acceptance. |
| Frozen inputs | The validator accepted updated or absent protected dataset and held-out digests when the context, attempt, and receipt agreed. An unchanged protected dataset with a newer implementation commit was already valid. |
| Evidence roles | A human attestation produced by an agent passed outside the human-understanding purpose. Bare attestations were accepted for reproducibility, domain validation, and protected evaluation. Specialized purpose and observation constraints were not applied consistently. |

## Checkpoint verification

All 24 focused tests passed. The complete local Foundation suite passed 109 tests in 39.849 s. Locked uv sync, catalog fixture and core checks, upstream inventory, offline secret scan, and `git diff --check` also passed. This verifies the checkpoint scope only. The separate frozen-input failing-first case remains pending.

## Scope and reproducibility

The correction retains Draft 2020-12 records, exact-byte SHA-256 identities, offline validation, project-owned persistence, and the separate caller-trusted authority model. Neither schema file changed. The proposed ADR remains subject to maintainer acceptance.

The accepted `andes@0.1.0` artifact was rebuilt from original source `d494b312cdf30f7ab01a912bd2a3541f5c4fbccc` in disposable storage. Manifest SHA-256 `6052065c1cced748f491de6464381424387f9a93355b053e2381558348aeac57` and inventory SHA-256 `adbce93ece376f47184c495ac8ce75839dd41468aa0800197bc30155d794f00a` match the accepted artifact. [A2.5 acceptance](a2-5-acceptance.md)

The pinned Neruda build-v2 and figure-v1 exports still hash to `2156df99826fc166bfa7d5ddbf3460adc542da63681ce02b524affd92df3d001` and `bfe1ca84659b887dd4f95057be24c46143f6badc9492a6623f7019d17f71a386`. The mapping preserves the partial build and standalone source semantics. [Mapping and trust boundary](../task-evidence-contract.md#draft-shared-reference-for-neruda)
