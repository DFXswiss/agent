| Workflow | main | staging | develop | Ø mm:ss |
| --- | --- | --- | --- | --- |
| [Auto release PR](../.github/workflows/auto-release-pr.yaml) | — | push | push | — |
| [CI after Review 1](../.github/workflows/ci-after-review-1.yml) | — | — | PR after Review 1 | — |
| [platform-static](../.github/workflows/platform-static.yml) | push | push | push + PR after Review 1 | — |
| [platform-pr-check](../.github/workflows/platform-pr-check.yml) | push | push | push + PR after Review 1 | — |
| [Release source branch](../.github/workflows/platform-release-source.yml) | PR | PR + CI dispatch | CI dispatch | — |
| [Release gate](../.github/workflows/platform-release-gate.yml) | release PR | CI dispatch | — | — |
| [heavy results check](../.github/workflows/platform-heavy-results-check.yml) | — | — | — | — |
| [test](../.github/workflows/test.yml) | — | — | — | — |
| [platform-runner](../.github/workflows/platform-runner.yml) | — | — | — | — |
| [platform-guest-linux](../.github/workflows/platform-guest-linux.yml) | — | — | — | — |
| [platform-web](../.github/workflows/platform-web.yml) | — | — | — | — |
| [platform-web-e2e](../.github/workflows/platform-web-e2e.yml) | — | — | — | — |
| [platform-hub-volume](../.github/workflows/platform-hub-volume.yml) | — | — | — | — |
| [heavy-results](../.github/workflows/heavy-results.yml) | — | — | — | — |
| [due-tests](../.github/workflows/due-tests.yml) | — | — | — | — |
| agent-core: [DEV](../.github/workflows/agent-core-dev.yaml), [PRD](../.github/workflows/agent-core-prd.yaml) | — | — | — | — |
| Cancel: [ci cancel](../.github/workflows/ci-cancel.yml), [nothing](../.github/workflows/ci-cancel-nothing.yml) | — | — | — | — |
| Cancel link: [test](../.github/workflows/ci-cancel-test.yml) | — | — | — | — |
| Cancel link: [platform-runner](../.github/workflows/ci-cancel-platform-runner.yml) | — | — | — | — |
| Cancel link: [platform-web](../.github/workflows/ci-cancel-platform-web.yml) | — | — | — | — |
| Cancel link: [platform-web-e2e](../.github/workflows/ci-cancel-platform-web-e2e.yml) | — | — | — | — |
| Cancel link: [platform-static](../.github/workflows/ci-cancel-platform-static.yml) | — | — | — | — |
| Cancel link: [platform-pr-check](../.github/workflows/ci-cancel-platform-pr-check.yml) | — | — | — | — |
| [agent/static](../.agent/ci.json) | — | — | — | — |
| [agent/platform](../.agent/ci.json) | — | — | — | — |
| [agent/legacy](../.agent/ci.json) | — | — | — | — |
| [agent/web](../.agent/ci.json) | — | — | — | — |
