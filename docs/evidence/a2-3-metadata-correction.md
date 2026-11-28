# A2.3 final review correction — native skill metadata

This receipt records the P2 correction for [PR #76](https://github.com/DRAGGON-Lab/ANDES/pull/76) and [issue #24](https://github.com/DRAGGON-Lab/ANDES/issues/24). The review started at `c8a6c542ecb748382ca8d62ffc9584ee0952474c`, whose [hosted Foundation run](https://github.com/DRAGGON-Lab/ANDES/actions/runs/46135601062) passed. The earlier [A2.3 receipt](a2-3.md) retains its original results and fingerprints.

| Input | Identity |
|---|---|
| Tested correction | Clean `a87175b250f865a39c042412ab21b81a82aec530`, tree `1efd64a43e593fbd0d294712520ddb5eb61409dd` |
| Correction diff SHA-256 against reviewed head | `5516bbe34316ecff7087bfaefc6e12ffa5b7f0dd8acbb9da871f83d8b9467f93` |
| Corrected preflight fixture tree | `be0a34a4652b6758a562cde2bd3876910beb1800` |
| Fixture catalog SHA-256 | `949dfe4b2f9e3bb0280f50a42a0ba0c9973aa521cf7974b2be4c96396399a013` |
| Fixture manifest SHA-256 and external pin | `048060d7969a25c1a97e7ebe80a7480696de7078706826a136dbe4be035c4be1` |
| Disposable description-mismatch manifest SHA-256 and external pin | `15816144cdf03051ec63f31760a6236c6c5a0e7adaf7361f5ee6008abfe16913` |
| `uv.lock` SHA-256 | `c13b5bc38359c8a8761a67527b766db604404c8727f7f03a4a63f1bfede3c642` |

Local checks on 2026-11-28 used macOS 27.2.1 (26B131), arm64, CPython 3.12.16 and uv 0.13.10. The native observations used Codex CLI 0.172.0 with disposable synthetic projects and homes.

## Failing-first and Foundation checks

- On the reviewed code with only the fixture and test changes, `.venv/bin/python -B -m unittest discover -s tests -p test_preflight.py -k pinned_skill_description` failed in two subcases. The resolver accepted the repinned artifacts. Preflight incorrectly returned ready for a mismatched description and for a shared description whose doubled spaces would collapse in Codex. Local red log SHA-256 `2558c89fffae0a75420daa56a6113d33c3bc5857958169f6f8da312c6e64c1ff`.
- Independent review of interim `c31606d1fe39a0f02bd47c6223bd8dd540bbefe5` identified native null and terminal-colon cases. Four added focused subcases failed before the follow-up. Final preflight refuses these with `unsupported_layout` and a null plan. Local red log SHA-256 `6bed14032efa3d8e05673cf5ab0c59b51f85b4dd780b9b32139e9cf866ed5e80`.
- At the clean final candidate around 15:01 UTC, `uv sync --locked` and `.venv/bin/python -m unittest discover -s tests -v` passed all 55 tests. Local suite log SHA-256 `db567c8ce051e3b8d4ec51ffc73497499165dd8502706f83d6bbf1a8b0a5ea83`.
- The final candidate passed `.venv/bin/python scripts/check_catalog_fixtures.py`, `.venv/bin/python scripts/validate_catalog.py catalog/core.json --root .`, `.venv/bin/python upstream/check_inventory.py`, `.venv/bin/python scripts/check_secrets.py`, and `git diff --check` for the working tree and reviewed-head-to-candidate diff.

## Native reproduction and independent review

The native harness executed the [documented CLI](../preflight-contract.md#reproduce) and compared paths, types, bytes, link counts and modification times before and after every call. All snapshots matched, stderr was empty, and repeated previews were byte-identical.

| Invocation | Exit | Stdout SHA-256 |
|---|---:|---|
| Doctor | 0 | `76ae89e6a213323f92b755075eeeecdf862935d71eb869b13e9e3a55b1b4e9f6` |
| Core preview, repeated | 0 | `9cc9fb2a004ae65cc135b8ce44d25585c56d865c11f6ffcdded7edd9cd24fe3a` |
| Optional profile, repeated | 0 | `b5aefa9a931413d266b013ed160ccf679a87bb40c59d8eba9c808994f05dcb8d` |
| Repinned mismatch | 1 | `877f2688fe052fa63ab68b835e11556fd9e3c96dcd6a19fa625e90c061d56e11` |

Independent L2 re-review passed on the exact final correction. The reviewer ran `.venv/bin/python -B -m unittest discover -s tests -p test_preflight.py -v`; all 13 tests passed, including six correctly repinned refusal cases, deterministic output and independent personal-skill collision checks. A separate sandboxed native `skills/list` check with synthetic inputs observed that Codex omitted the null and terminal-colon entries and collapsed doubled spaces. The valid control retained its description. The reviewer reported no remaining blocker for the P2 finding. The reviewer also replayed an independently repinned catalog-only mismatch against archived copies of both revisions. The reviewed baseline returned ready and the corrected candidate returned exit 1 with the mismatch fingerprint above. A valid unrelated personal skill with doubled description spaces left the core preview bytes unchanged. Changing only that skill's name to the selected invocation returned a collision. All before-and-after snapshots matched.

Functional correctness, engineering quality and reproducibility passed for the correction. Mathematical correctness and scientific validity are not applicable to this synthetic software check. Human understanding remains partial, with implementation acceptance pending. Host support, real installation and rollback remain governed by their existing task boundaries.
