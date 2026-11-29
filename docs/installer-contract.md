# Project-local release management

[A2.4](https://github.com/DRAGGON-Lab/ANDES/issues/25) manages an explicitly approved release in a local Git worktree. A2.3 doctor and dry-run remain available for read-only inspection of fresh targets. [Preflight contract](preflight-contract.md)

## Commands and approval

Run `scripts/manage_release.py preview ACTION --project ABSOLUTE_PATH` with the required arguments below. Review the local JSON plan, including the canonical project path, physical identity, release and file hashes. Repeat the same inputs with `apply` and `--approve-plan-sha256` set to that preview's digest. The installer takes the project lock, measures the live state and regenerates the plan. Any difference that affects the digest requires a new approval.

| Action | Other inputs and effect |
|---|---|
| `install` | Requires the host and pinned artifact arguments. A matching active release, pin and profiles gives a verified no-op. A different request requires upgrade. |
| `upgrade` | Requires the host and incoming pinned artifact arguments. Saves the outgoing active generation as the sole rollback target. |
| `rollback` | Requires the host arguments. Restores and consumes the prior verified local snapshot. |
| `uninstall` | Uses the project argument only. Restores the original project instructions and removes verified owned files and retained history. |
| `recover` | Uses the project argument only. Resolves a published journal after separate approval. With no journal, the plan is a no-op. |

Host arguments are `--home`, `--codex-home`, and `--codex-bin`. Install, upgrade and rollback require Codex CLI 0.172.0 on Darwin arm64. Uninstall and recovery check the same OS and architecture, project ownership and recorded bytes, so an operator can clean up after a Codex update.

Artifact arguments are `--artifact`, `--release`, and `--manifest-sha256` plus repeatable `--profile`. An existing `AGENTS.md` requires a digest-bound `--instructions-review` for fresh installation and upgrades. On upgrade, review the unchanged original suffix against the incoming policy. Preview reports the required digests if review is missing. [Review record](preflight-contract.md#review-project-guidance)

Exit 0 returns a ready preview or a successful apply. A blocked operation exits 1 with actionable findings and a null plan. Usage errors exit 2. The local plan is versioned by the report and hashes its deterministic sorted JSON encoding, including its final LF. The digest binds operator intent to inputs, observed state and the receipt template. The plan binds observed metadata and identifies which directory stamps will be allocated during apply. The installer fills those stamps into the receipt and journal after validating staging. Local installer state relies on the same user's filesystem authority and project ownership.

## Ownership and recovery

The installer owns only its verified receipt and payloads, the recorded prefix in root `AGENTS.md`, and the directories it creates. A directory stamp records device, inode, UID, GID and ordinary POSIX mode. Modification timestamps can change during normal use. Its private receipt records the active release, at most one previous release, file hashes and recovery payload bytes. It retains the digest, presence, group and ordinary POSIX mode of the original instructions. User-authored instruction bytes remain in the project file. Installation does not modify personal Codex state or Git metadata. Avoid staging the installer receipt or private recovery directories in version control.

Unowned destinations, changed managed bytes or modes, unknown entries in exclusive managed namespaces, and unsafe entries block the operation. Reconcile a conflict before attempting another preview. Pre-existing shared directories are observed by device and inode and keep their metadata. An owned shared ancestor with unrelated entries stays in place. Uninstall restores the original bytes, group and ordinary mode if there was an original instruction file. A file created by ANDES is removed after verification. ACLs, extended attributes, special flags, and metadata drift on owned directories block destructive operations. The installer also checks extended metadata on files it replaces. Restoration across filesystem copies is outside the contract.

Use a stable same-filesystem local worktree and pause editors and Codex during apply or recovery. The lock serializes installer processes. Apply creates staging and directory slots with a scoped umask. It normalizes their modes by descriptor, retains their filesystem-assigned group, and verifies their metadata. Private staging, the journal and `.andes` require exact `0700`. Other new managed directories require `0755`. An unsupported layout blocks publication. Apply publishes the verified journal before editing live managed files, verifies the results and commits the receipt. Recover restores the prior committed files before the commit boundary and finishes cleanup after it. Recovery validates owned directory stamps, including the journal and staged slots, and refuses unexpected changes. Only unchanged, empty owned directories are pruned. A new recovery approval measures the state left by any interrupted recovery. An unpublished or retired `.andes-stage-*` directory is inactive and may remain after interruption. Keep it for inspection and remove it manually only after identifying its owner and contents. The installer does not adopt it. Process interruption is the tested recovery boundary.

## State compatibility and limits

Installer receipts, journals and approval reports use schema `2.0.0`. Version 1 records lack recorded ownership metadata. Preserve them and reconcile them with compatible tooling before applying the corrected installer. Generate a fresh approval from the corrected preview. Resolver and standalone preflight formats retain their existing versions.

| Data | Maximum |
|---|---:|
| Live and final `AGENTS.md` and rendered policy prefix | 32 KiB each |
| Selected managed file, including skill and reference payloads | 1 MiB each |
| One retained generation, counting its file bytes and rendered prefix | 32 MiB decoded and 48 MiB serialized |
| Receipt, including active and prior generations | 98 MiB serialized |
| Transaction journal record, including before and after receipts | 202 MiB serialized |
| Installer artifact manifest and catalog | 2 MiB each |
| Installer artifact adapter metadata | 64 KiB |

Selected norms and the routing policy still have preflight's 32 KiB per-file limit. A generation allows up to 1,024 managed file and ancestor entries, inclusive of the receipt path. Managed paths are ASCII, with at most 1,024 bytes per path and 255 bytes per component. A generation allows up to 1,024 profile identifiers. Release and profile identifiers and source repository strings are capped at 4,096 characters. The state parser also bounds JSON nesting, strings and structural tokens.

The installer checks descriptor sizes and bounds the bytes read, including when a file grows past its initial size. It checks serialized state before publishing the journal and validates decoded payload sizes before base64 allocation. Preview budgets for the largest directory stamps. Oversized or invalid state blocks the operation and preserves the conflicting data. The installer bounds artifact metadata reads while using the pinned resolver. Standalone resolution and read-only preflight retain their existing unbounded reads of manifest, catalog and adapter metadata. Full inventory hashing streams payloads, and total inventory hashing work is uncapped.

The native target remains a local macOS ARM64 worktree with Codex CLI 0.172.0. Linux fixtures exercise filesystem behavior with simulated host compatibility. The protocol covers process interruption and assumes a quiescent project. Concurrent external editors and machine power loss remain outside its recovery contract.

The [core candidate quickstart](core-release-candidate.md) uses this contract with the pinned canonical artifact. Its smoke probe checks the production receipt and installed files before observing native discovery.

## Reproduce a fresh install

Run from the ANDES checkout after `uv sync --locked` on the supported macOS host. Use a disposable project and home.

```sh
fixture=$(mktemp -d)
fixture=$(cd "$fixture" && pwd -P)
mkdir -p "$fixture/project" "$fixture/home/.codex"
git init -q "$fixture/project"
set -- --project "$fixture/project" --home "$fixture/home" \
  --codex-home "$fixture/home/.codex" --codex-bin "$(command -v codex)" \
  --artifact "$(pwd -P)/tests/fixtures/preflight/artifact" \
  --release andes@0.0.0 --manifest-sha256 "$(cat tests/fixtures/preflight/manifest.sha256)"
.venv/bin/python -B scripts/manage_release.py preview install "$@"
```

After inspecting the preview, run `.venv/bin/python -B scripts/manage_release.py apply install "$@" --approve-plan-sha256 DIGEST` with its exact digest. Use the same preview/apply sequence for uninstall or recovery with only the project argument. Run `.venv/bin/python -B -m unittest discover -s tests -p test_manage_release.py -v` to reproduce the lifecycle and process-interruption fixtures.
