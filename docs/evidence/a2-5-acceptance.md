# A2.5 exact-digest maintainer acceptance

On 2026-11-29 the maintainer accepted the validated core candidate within its documented scope, following independent L2 verification, automated Codex review, and AEGIS assessment. The maintainer also approved [PR #78](https://github.com/DRAGGON-Lab/ANDES/pull/78) for merge.

| Item | Accepted value |
|---|---|
| Release | `andes@0.1.0` |
| Source revision | `d494b312cdf30f7ab01a912bd2a3541f5c4fbccc` |
| Manifest SHA-256 | `6052065c1cced748f491de6464381424387f9a93355b053e2381558348aeac57` |
| Inventory SHA-256 | `adbce93ece376f47184c495ac8ce75839dd41468aa0800197bc30155d794f00a` |
| Supported native target | macOS ARM64 with Codex CLI 0.172.0 |

The acceptance covers these exact artifact bytes and the compatibility and verification limits in the [original validation packet](a2-5.md). A byte change requires renewed exact-digest acceptance. Release tagging and artifact publication require separate explicit authorization.

The reviewed validation tooling is `10e0b93e0e012d9a3661ef1038edcfc7d0d478a0`. [Hosted Foundation CI passed on the reviewed PR revision](https://github.com/DRAGGON-Lab/ANDES/actions/runs/46250344746). The separate [native receipt](a2-5-native.json) retains the original test observations.
