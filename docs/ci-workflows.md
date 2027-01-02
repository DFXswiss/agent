| Workflow | PR | develop | staging | main |
| --- | --- | --- | --- | --- |
| [platform-pr-check](../.github/workflows/platform-pr-check.yml) | 5.1 min | 4.1 min | 5.5 min | not measured |
| [platform-static](../.github/workflows/platform-static.yml) | 0.6 min | 0.3 min | 0.6 min | 1.1 min |
| [Auto release PR](../.github/workflows/auto-release-pr.yaml) | – | 1.1 min | 1.4 min | – |
| [CI after Review 1](../.github/workflows/ci-after-review-1.yml) | 0.4 min | – | – | – |
| [Release source branch](../.github/workflows/platform-release-source.yml) (release PR only) | – | – | 0.6 min | 1.4 min |
| [Release gate](../.github/workflows/platform-release-gate.yml) (release PR into main only) | – | – | – | 0.9 min |
| Total | 6.1 min | 5.5 min | 8.1 min | ≥ 3.4 min |

Starts nothing by itself:
[platform-heavy-results-check.yml](../.github/workflows/platform-heavy-results-check.yml),
[agent-core-dev.yaml](../.github/workflows/agent-core-dev.yaml),
[agent-core-prd.yaml](../.github/workflows/agent-core-prd.yaml),
[ci-cancel.yml](../.github/workflows/ci-cancel.yml),
[ci-cancel-nothing.yml](../.github/workflows/ci-cancel-nothing.yml),
[ci-cancel-platform-static.yml](../.github/workflows/ci-cancel-platform-static.yml),
[ci-cancel-platform-pr-check.yml](../.github/workflows/ci-cancel-platform-pr-check.yml),
[agent/static](../.agent/ci.json).
