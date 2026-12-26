| Workflow | main | staging | develop | Ø mm:ss |
| --- | --- | --- | --- | --- |
| [Auto release PR](../.github/workflows/auto-release-pr.yaml) | — | push | push | 00:06 |
| [CI after Review 1](../.github/workflows/ci-after-review-1.yml) | — | — | PR after Review 1 | 00:07 |
| [platform-static](../.github/workflows/platform-static.yml) | push | push | push + PR after Review 1 | 01:32 |
| [platform-pr-check](../.github/workflows/platform-pr-check.yml) | push | push | push + PR after Review 1 | 04:28 |
| [Release source branch](../.github/workflows/platform-release-source.yml) | PR | PR + CI dispatch | CI dispatch | 00:18 |
| [Release gate](../.github/workflows/platform-release-gate.yml) | release PR | — | schedule + comment + CI run | 00:27 |
| [heavy results check](../.github/workflows/platform-heavy-results-check.yml) | — | — | — | — |
| [test](../.github/workflows/test.yml) | — | — | — | 05:45 |
| [platform-runner](../.github/workflows/platform-runner.yml) | — | — | — | — |
| [platform-guest-linux](../.github/workflows/platform-guest-linux.yml) | — | — | — | 05:33 |
| [platform-web](../.github/workflows/platform-web.yml) | — | — | — | 05:54 |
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
