# A2.4 security correction evidence

- Task and candidate PR [Issue #25](https://github.com/DRAGGON-Lab/ANDES/issues/25) · [PR #77](https://github.com/DRAGGON-Lab/ANDES/pull/77)
- Original reviewed revision `49542eda6269503e516dd909d7b41b737995ad5f`. The historical receipt is preserved. [Original evidence](a2-4.md)
- Final implementation revision `24fda5ca1034b967b9bafaaaf704f996d0034686`. The principal correction is `d5b8787b731c68c7963f5e7302a08074290e0d81`. This receipt is recorded in a separate commit.
- Local environment macOS 27.2.1 (26B131) ARM64, CPython 3.12.16, uv 0.13.10. All managed operations used disposable synthetic projects and homes.

## Failing-first regressions

| Finding | Observed against the original revision | Corrected regression |
| --- | --- | --- |
| Directory creation | Following a ready preview, apply under umask `0777` returned `operation_failed`. A separate raw local mkdir probe under that umask produced mode `0000` and the directory could not be reopened. | Fresh and repeat install, interrupted upgrade and recovery, upgrade, rollback, and uninstall all succeed. The private directories end at mode `0700`, managed bundle directories at `0755`, and the project root keeps its mode. |
| Unbounded state reads | The four oversized-file regressions failed. The original code reported `destination_conflict` for instructions, `file_drift` for a skill, `ownership_invalid` for a receipt, and `journal_invalid` for a journal. The original reader had no cap before those checks. | Each oversized file yields a path-specific `size_limit` finding and remains byte-identical. Instrumented reads verify the descriptor check, exact-limit EOF probe, and overflow when bytes exceed the initial size. A decoded aggregate overflow blocks before any base64 decoder call. |
| Directory ownership drift | After preview, changing the owned skill directory from mode `0755` to `0750` still allowed the previously approved uninstall to remove it. | Apply and interrupted recovery refuse directory mode drift before cleanup. Group changes, extended attributes and ACLs are independently exercised where available. Unchanged owned directories are pruned and unrelated shared directories are preserved. |

The pinned artifact tests cover a 1 MiB reference, exactly 32 KiB of live combined instructions, rejection of an aggregate over 32 MiB and rejection of oversized metadata before parsing. A separate probe filled each generation to exactly 32 MiB, retained active and prior generations, committed a second upgrade, and then recovered, rolled back, and uninstalled. The interrupted transaction had an 89,490,193-byte receipt and a 178,980,862-byte journal. The compatibility regression preserves a legacy record and returns `state_version_unsupported`. The installer hashes the schema version as part of approval so a v1 digest is stale even for recovery with no active journal.

## Foundation and native checks

- `uv sync --locked` passed with a writable temporary `UV_CACHE_DIR`. The default cache location was read-only in the task sandbox.
- `.venv/bin/python -m unittest discover -s tests -v` passed all **82 tests** locally on the final implementation revision in 36.536 s.
- Hosted Foundation checks on the principal correction commit passed on Ubuntu 26.04.1 LTS with all 81 tests. The set-group-ID regression confirmed the raw `02700` child and completed the corrected lifecycle. [Hosted run](https://github.com/DRAGGON-Lab/ANDES/actions/runs/46195123964)
- Catalog fixtures, core catalog validation, upstream inventory consistency, offline secret scan, and `git diff --check` passed using the requested commands.
- Both `test_restrictive_umask_and_setgid_project_lifecycle` and `test_interrupted_rollback_and_recovery_with_profile_swap` passed together in 5.434 s with actual Codex CLI 0.172.0 on the final implementation revision. Setting `ANDES_TEST_NATIVE_BINARY` to the executable uses the production host check. A first attempt inside the task sandbox could not start the nested version probe. Running the same tests with the task sandbox lifted allowed the installer's own read-only version probe to run. Fault injection still used real subprocess SIGKILL.
- The disposable macOS volume reported root mode `0755` after a request for `02755`. Its child created with `mkdir(0700)` had mode `0700` and the parent group. The native test therefore establishes restrictive-umask behavior on this volume. The Linux regression requires a real `02755` root and an initial `02700` child before exercising normalization with simulated Darwin host checks.

## Interruption matrix

| Operation and interruption | Observed recovery |
| --- | --- |
| Upgrade at staging, journal publication, scratch staging, file replacement, or before receipt commit | The old committed generation is restored. An unpublished staging directory stays inactive. |
| Upgrade immediately after receipt commit or during cleanup | The new generation remains committed and cleanup finishes. |
| Profile-swap upgrade after the fourth file replacement, then recovery after its second replacement | The original recovery approval is stale. Fresh, restarted recovery restores the old receipt byte-for-byte and restores the removed profile while removing the added one. |
| Profile-swap upgrade during post-commit pruning, then recovery interrupted during pruning | Fresh recovery completes cleanup, preserving the new receipt and the added profile. |
| Rollback after the third file replacement or just after its receipt commit | The old receipt survives the pre-commit interruption. The restored generation persists after the post-commit interruption and the retained rollback is consumed. |

Repeated recovery with a retired journal is a no-op. The profile-swap cycle verifies exact CRLF instruction bytes, ordinary mode and group after uninstall, and preserves unrelated project and home paths throughout.

## Independent security review

Independent L2 review of exact commit `d5b8787b731c68c7963f5e7302a08074290e0d81` found no blockers. On macOS ARM64 and CPython 3.12.16, a fresh Git archive passed all 26 focused installer tests in 24.876 s and independently completed the exact 32 MiB lifecycle. Genuine v1 receipts and interrupted journals from the original revision both returned `state_version_unsupported` and preserved the project snapshots. The old implementation then cleaned up its recorded states.

The reviewer passed a focused follow-up on exact final implementation commit `24fda5ca1034b967b9bafaaaf704f996d0034686`. An authentic v1 no-op recovery approval from the original revision was accepted before the follow-up. The final code returned `approval_stale`, accepted a fresh v2 approval, and preserved the fixture snapshot. All 27 focused installer tests passed from an exact archive in 25.418 s, and the diff check passed. No blocking security findings remained.

## Limitations

The supported lifecycle requires a quiescent macOS ARM64 worktree on one filesystem. Inactive staging can remain after an interruption. Legacy state requires reconciliation with compatible tooling. Native activation, concurrent external writers, machine power loss, and additional native platforms remain outside this contract. Standalone resolver and preflight metadata reads retain their existing behavior. Full artifact inventory hashing streams bytes but has no total-work cap.
