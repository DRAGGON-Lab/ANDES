# Observatory MVP verification and handoff

Implementation baseline `75f43dc30fbb320e865671ae7dd8de3822b722ce` is the PR #81 merge. The frozen implementation reviewed on 2026-12-01 was `8772ab8d672d81e5f917ba423bfa88ca34728c44`. The final reviewed implementation is `8923f28c02ea85654b84e3ef6782f27200335b90`, tree `bd688160658acff0bbd7013e9b33bcdc72104c8c`. The verification runs began with a clean isolated checkout. The evidence-only delivery commit adds this folder. The previous local checkout and project-local ANDES installation were preserved. [Baseline Foundation CI](https://github.com/DRAGGON-Lab/ANDES/actions/runs/46629921360)

The acceptance target is a runnable synthetic walkthrough, a verified native collection path on the pinned CLI, and reversible operator workflow. The software candidate is L2. The L3 live pilot remains under the proposed institutional protocol. [Operator workflow](../../observatory.md) · [Pilot protocol](../../observatory-pilot-protocol.md)

## Foundation, Core and synthetic walkthrough

Run on 2026-12-01 at 14:51 UTC, macOS 27.2.1 build 26B131 on ARM64, CPython 3.12.16, SQLite 3.54.1, uv 0.13.10 and Git 2.56.1. The lockfile SHA-256 is `c13b5bc38359c8a8761a67527b766db604404c8727f7f03a4a63f1bfede3c642`. The live schema SHA-256 is `b84630a2d8975d8823b15942ccfe38ac7619d1e48cfe0a858d72a4c54e055b5e`.

| Command or method | Observed result |
| --- | --- |
| `uv sync --locked` | 14 packages resolved and 13 checked. |
| `.venv/bin/python -m unittest discover -s tests -v` | 200 tests passed in 59.434 s. The macOS command sandbox needed loopback permission for the dashboard HTTP test. |
| `.venv/bin/python scripts/check_catalog_fixtures.py` | One valid fixture and all seven invalid fixtures behaved as expected. |
| `.venv/bin/python scripts/validate_catalog.py catalog/core.json --root .` | Exact existing Core catalog validated. |
| `.venv/bin/python upstream/check_inventory.py` | Six pinned sources and ten blocked-import candidates passed internal consistency. |
| `.venv/bin/python scripts/check_secrets.py` | Offline pattern scan passed. |
| `git diff --check 75f43dc30fbb320e865671ae7dd8de3822b722ce HEAD` | Passed. |
| Core package rebuild and resolver | From source `d494b312cdf30f7ab01a912bd2a3541f5c4fbccc`, manifest `6052065c1cced748f491de6464381424387f9a93355b053e2381558348aeac57` and inventory `adbce93ece376f47184c495ac8ce75839dd41468aa0800197bc30155d794f00a` matched both accepted pins. The resolver accepted `codex-project-local@1.0.0` for CLI 0.172.0 on Darwin ARM64. [Reproduction commands](../../core-release-candidate.md#build-and-verify) |
| `python -m observatory --archive DIRECTORY demo` and `report --project f8045dcc-cdc2-4a3b-b54a-ab91f815bf09` | 12 terminal turns, one terminal session, zero human acceptance dispositions, 1,560 inclusive tokens, six measured GitHub findings across four of five reviews, and unknown monetary cost. [Selected report](demo-report.json) |

The input fingerprints for the fabricated PR #80 import and A3.1 caller context are respectively `451c9d9a83e5053efa523aa7c3cf6fbe49dc0e02c3802555706d5668b566d81a` and `303d6834730697473cb036fe878e3751803e97079021e550689b23ee67375216`. The synthetic demo uses the real native projection, event and consent validation, separate synthetic archive, report queries and proposal engine. The generated UUIDs and time depend on archive-local correlation and the host clock.

## Browser and native evidence

On the same revision and environment, Node 26.13.1, Playwright Core 1.65.1, axe-core 4.14.1 and installed Chrome 158.0.8127.89 exercised the local synthetic server. Browser login and scoped cookie exchange, light and dark layouts, filters, search, task details and evidence pins, hostile markup search, empty state and error state passed. The filtered browser API and visible total agreed at 1,560 tokens. The browser fixture intercepted zero external requests. axe reported zero violations across the desktop overview, desktop task detail and 390-pixel mobile overview in the tested rule set. [Browser receipt and image digests](browser.json)

- [Desktop overview](overview.png)
- [Task evidence detail](task-evidence.png)
- [Mobile dark theme](mobile-dark.png)

```sh
browser_modules=$(mktemp -d)
npm install --prefix "$browser_modules" playwright-core@1.65.1 axe-core@4.14.1
node probes/observatory_browser.mjs "$browser_modules" \
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" .venv/bin/python /private/tmp/observatory-screens
.venv/bin/python probes/observatory_native.py
```

The native probe requires a host that permits its nested macOS sandbox and loopback provider. It records an executed synthetic protocol observation. Its scripted provider supplies fixed Responses events and no model inference.

| Surface | Evidence and boundary |
| --- | --- |
| Project hooks and trust | Without project trust, the fixture hooks did not run. With project trust alone, app-server reported the hooks untrusted and they still did not run. The disposable-only exact fixture bypass executed the lifecycle hooks. The actual Observatory adapter admitted startup, end, prompt-submission and Bash post-tool records and uninstalled its hooks. Operator-reviewed persisted trust remains a separate native step. |
| Tool, usage and managed stream | The scripted provider exercised native Bash pre/post hooks. Hook outcome remains unknown. The actual structured CLI stream admitted seven normalized records with zero refusals, and exact replay admitted zero duplicates. The observed managed fixture counters included input, cached input, output and reasoning output. |
| Timing and errors | A native turn with the collector completed in 1,215 ms. Direct normal and oversize replays returned the passive JSON result in 161 ms and 154 ms. Contention returned the same result in 303 ms, with no blocked row written. Several generic native diagnostic items appeared in the successful scripted turn; the collector ignored them. Normal, malformed and contended replays are local samples. |
| App-server and skills | Installed app-server 0.172.0 executed initialization, project hook discovery/trust inspection, and discovery of the fixture skill. A runtime skill-use or subagent lifecycle observation did not execute. Configured subagent events were discovered as untrusted metadata. The archive does not infer skill execution from a prompt. |
| Desktop | Installed ChatGPT 26.1120.50957, build 30866, reports embedded CLI 0.171.0-alpha.13.2. Desktop hook dispatch and collection were not run in a disposable Desktop profile. Desktop cannot borrow the standalone CLI verification. |

[Native receipt](native.json) · [Hooks documentation](https://learn.chatgpt.com/docs/hooks) · [Pinned structured output source](https://raw.githubusercontent.com/openai/codex/rust-v0.172.0/codex-rs/exec/src/exec_events.rs) · [App-server documentation](https://learn.chatgpt.com/docs/app-server)

Early negative attempts were retained in the verification record. The outer macOS command sandbox refused nested sandbox launch and HTTP binding. The first native collector probe refused to launch the checkout interpreter. The disposable probe now copies its interpreter inside the isolation boundary. One early hook run lacked its startup event before the final replay obtained all configured families. Initial real-browser form login was refused when the referrer policy suppressed the expected Origin. A later browser run exposed the need for explicit filter labels. The interrupted SQLite write recovered its prior bytes on read and retained a private non-hot journal until the next committed write. The exact final suite exercises the corresponding fixes and bounds.

## Independent review cycle

An independent reviewer replayed the frozen and corrected trees from separately extracted clean Git archives on macOS ARM64 with Python 3.12.16. The final replay at 14:51:25 UTC passed with no reproduced finding open. Regression coverage preserves the corrected behaviors.

- Parent-authorization deletion now removes the dependent child's exact bytes, and a new grant's re-import does not re-expose it.
- Managed-state aliases are refused and the same native project inode cannot be bound a second time under a different adapter.
- A malformed stream line terminates pending turn correlation. The replay kept two starts without storing the raw canary.
- Observed and simulated review observations cannot create an apparent measured duration across cohorts.
- A current failed A3.1 receipt remains current evidence while review readiness stays false.
- The preservation replay confirmed exact hook bytes and mode, unrelated file preservation, stale setup refusal, authorized reads after suspension and refusal to export after revocation. The v1 event schema, legacy validator and Foundation workflow have no diff against the baseline.

[Independent adversarial replay](independent-replay.txt) · [Preservation and freshness replay](independent-preservation.txt)

## Quality dimensions and remaining gates

| Dimension | Status | Rationale |
| --- | --- | --- |
| Functional correctness | pass | Foundation, synthetic CLI, Chrome, native adapter and reversal checks above. |
| Engineering quality | pass | Independent replay and checks for transactional intake, consent, exact approval, private paths, rollback and preservation. |
| Mathematical correctness | pass | Executed counter reset, scope, subset, missingness, population and mixed-cohort checks for the implemented measures. |
| Scientific validity | not_applicable | Fixture data and exploratory descriptions make no scientific or causal claim. |
| Reproducibility | pass | Exact implementation, schema, lock and fixture fingerprints, replay receipts and independently rebuilt Core pins. |
| Human understanding | not_run | Maintainers can inspect the guide and demonstration. No human evaluation was performed. |

Maintainer software acceptance, ADR approval and institutional live-pilot authorization remain open. Suggested tracker reconciliation is to review the synthetic O1 evidence against A11.1, track the Observatory software candidate as a separate L2 item linked to A11.1 and the proposed ADRs, and retain P1.1's blocked status pending explicit institutional approval and a named custodian. The draft changes no tracker state.
