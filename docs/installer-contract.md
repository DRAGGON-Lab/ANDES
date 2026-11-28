# Project-local release management v1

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

Exit 0 returns a ready preview or a successful apply. A blocked operation exits 1 with actionable findings and a null plan. Usage errors exit 2. The local plan is versioned by the report and hashes its deterministic sorted JSON encoding, including its final LF. The digest binds operator intent to inputs, observed state and the receipt template. The plan identifies directories whose identities are allocated during apply. Those kernel-assigned identities are filled into the committed receipt after staging. Local installer state relies on the same user's filesystem authority and project ownership.

## Ownership and recovery

The installer owns only its verified receipt and payloads, the recorded prefix in root `AGENTS.md`, and the recorded physical identities of directories it creates. Its private receipt records the active release, at most one previous release, file hashes and recovery payload bytes. It retains the digest, presence, group and ordinary POSIX mode of the original instructions. User-authored instruction bytes remain in the project file. Installation does not modify personal Codex state or Git metadata. Avoid staging the installer receipt or private recovery directories in version control.

Unowned destinations, changed managed bytes or modes, unknown entries in exclusive managed namespaces, and unsafe entries block the operation. Reconcile a conflict before attempting another preview. Shared directories with unrelated entries stay in place. Uninstall restores the original bytes, group and ordinary mode if there was an original instruction file. A file created by ANDES is removed after verification. ACLs, extended attributes and special flags on files to be replaced require manual reconciliation. Restoration across filesystem copies is outside the v1 contract.

Use a stable same-filesystem local worktree and pause editors and Codex during apply or recovery. The lock serializes installer processes. Apply stages a private journal, publishes it before editing project files, records the identities of staged directories before they enter the live tree, verifies the resulting files and commits the receipt. Recover restores the prior committed files before the commit boundary and finishes cleanup after it. It refuses unexpected changes. An unpublished or retired `.andes-stage-*` directory is inactive and may remain after interruption. Keep it for inspection and remove it manually only after identifying its owner and contents. The installer does not adopt it. Process interruption is the tested recovery boundary.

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
