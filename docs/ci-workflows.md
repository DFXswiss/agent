| Workflow | main | staging | develop | Ø mm:ss |
| --- | --- | --- | --- | --- |
| [Auto release PR](../.github/workflows/auto-release-pr.yaml) | — | push | push | — |
| [CI after Review 1](../.github/workflows/ci-after-review-1.yml) | — | — | PR after Review 1 | — |
| [platform-static](../.github/workflows/platform-static.yml) | push | push | push + PR after Review 1 | — |
| [platform-pr-check](../.github/workflows/platform-pr-check.yml) | push | push | push + PR after Review 1 | — |
| [Release source branch](../.github/workflows/platform-release-source.yml) | PR | PR + CI dispatch | CI dispatch | — |
| [Release gate](../.github/workflows/platform-release-gate.yml) | release PR | CI dispatch | — | — |
| [heavy results check](../.github/workflows/platform-heavy-results-check.yml) | — | — | — | — |
| agent-core: [DEV](../.github/workflows/agent-core-dev.yaml), [PRD](../.github/workflows/agent-core-prd.yaml) | — | — | — | — |
| Cancel: [ci cancel](../.github/workflows/ci-cancel.yml), [nothing](../.github/workflows/ci-cancel-nothing.yml) | — | — | — | — |
| Cancel link: [platform-static](../.github/workflows/ci-cancel-platform-static.yml) | — | — | — | — |
| Cancel link: [platform-pr-check](../.github/workflows/ci-cancel-platform-pr-check.yml) | — | — | — | — |
| [agent/static](../.agent/ci.json) | — | — | — | — |
| [agent/platform](../.agent/ci.json) | — | — | — | — |
| [agent/legacy](../.agent/ci.json) | — | — | — | — |
| [agent/web](../.agent/ci.json) | — | — | — | — |
