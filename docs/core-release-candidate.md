# ANDES core release candidate quickstart

The local `andes@0.1.0` candidate packages the real core from main commit `d494b312cdf30f7ab01a912bd2a3541f5c4fbccc`. Its artifact bytes are pinned by the external manifest digest in the [validation packet](evidence/a2-5.md). The maintainer [accepted that exact artifact](evidence/a2-5-acceptance.md). Tagging and artifact publication require separate approval.

## Requirements

Use macOS ARM64, Codex CLI 0.172.0, Git, and the locked Python 3.12 environment. Use a disposable local Git worktree with the artifact and synthetic home in separate directories. Pause other writers during apply or recovery. [Installer limits and troubleshooting](installer-contract.md)

## Build and verify

From the A2.5 tooling checkout, run:

```sh
uv sync --locked
source_commit=d494b312cdf30f7ab01a912bd2a3541f5c4fbccc
fixture=$(mktemp -d)
fixture=$(cd "$fixture" && pwd -P)
artifact="$fixture/core"
project="$fixture/project"
fixture_home="$fixture/home"
codex_home="$fixture_home/.codex"
codex_bin=$(command -v codex)
mkdir -p "$project" "$codex_home"
git init --quiet "$project"

.venv/bin/python -B scripts/package_core.py --source-commit "$source_commit" \
  --output-dir "$artifact" --pin-file "$fixture/core.sha256"
pin=$(cat "$fixture/core.sha256")
.venv/bin/python -B scripts/resolve_release.py "$artifact" --release andes@0.1.0 \
  --manifest-sha256 "$pin" --adapter codex-project-local@1.0.0 \
  --runtime-version 0.172.0 --platform darwin --architecture arm64
```

Compare the computed pin with the trusted copy in the validation packet before installation. The resolver verifies every declared file. The artifact contains the canonical catalog, Constitution, router, four skill files, orientation reference, adapter, source and license records. The standalone resolver is subject to the [release contract](release-contract.md).

## Preflight and approve an install

```sh
set -- --project "$project" --home "$fixture_home" \
  --codex-home "$codex_home" --codex-bin "$codex_bin"
.venv/bin/python -B scripts/preflight.py doctor "$@"
.venv/bin/python -B scripts/preflight.py install --dry-run "$artifact" \
  --release andes@0.1.0 --manifest-sha256 "$pin" "$@"
.venv/bin/python -B scripts/manage_release.py preview install "$@" \
  --artifact "$artifact" --release andes@0.1.0 --manifest-sha256 "$pin"
```

For an existing `AGENTS.md`, doctor requests a pinned review. Dry-run prints digests for the project guidance and rendered ANDES policy. Review compatibility, confirm it as the operator, and add the resulting `--instructions-review REVIEW.json` to dry-run, preview, and apply. Read the target, operations and digests in the production plan. Supply the approved `plan_sha256` verbatim with `--approve-plan-sha256` and use the same inputs with `apply install`. A stale digest requires a fresh preview. [Review record](preflight-contract.md#review-project-guidance)

## Verify native discovery and explicit invocation

Supply a known public file inside the real home for the read-denial control. The probe checks for a production-installed receipt, loads native discovery metadata and observes project instruction sources. Pass `--discovery-only` to omit turns. By default it supplies the same explicit invocation an operator would select for each skill and captures request assembly on loopback.

```sh
public_read_control=/absolute/path/to/a/public/file/in/your/real/home
.venv/bin/python -B probes/release_validation.py --project "$project" --home "$fixture_home" \
  --codex "$codex_bin" --artifact "$artifact" --manifest-sha256 "$pin" \
  --denied-read-file "$public_read_control"
```

The probe uses ephemeral app-server state and a deliberate local provider error. It emits metadata and observation summaries. [Native capability evidence](evidence/a2-5.md#native-and-platform-evidence)

## Upgrade, recover, roll back, and uninstall

- Upgrade takes a separately pinned artifact and the same review and preview/apply steps under `upgrade`. The validation harness builds a distinctly named test-only companion with one tracked replacement skill body. It exercises upgrade and recovery entirely in disposable projects.
- Use `preview rollback` and `apply rollback` with the host arguments and approved digest. The installer consumes its one retained generation and works with both artifact paths unavailable.
- A pending transaction requires `preview recover --project "$project"` and a separate approved `apply recover --project "$project"`. Recovery follows the verified receipt commit boundary.
- Use `preview uninstall --project "$project"` and approved `apply uninstall --project "$project"`. Verify original guidance and unrelated files after uninstall. The native validation harness verifies that ANDES skills disappear from discovery.

Ownership and metadata drift require reconciliation before retry. Preserve older v1 state for compatible tooling and use fresh approvals for v2. The contract gives the 32 KiB instruction budget, file and state limits, supported configuration roots, and process-interruption assumptions. [Installer contract](installer-contract.md)

## Draft release notes

ANDES core `0.1.0` packages the Constitution, routing policy, and four project-local skills for orientation, contracts, verification, and handoff. The pinned candidate supports reviewed additive instructions and recoverable install, repeat install, upgrade, rollback, and uninstall on the verified macOS ARM64 target. The scope includes explicit native skill input assembly. Implicit routing, model completion, automatic reference following, broader native platforms, and marketplace distribution remain outside the validated scope.
