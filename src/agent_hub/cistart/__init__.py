"""The start of the heavy checks of a pull request head as a platform action (docs/platform/pull-request-records.md,
"The comments end"; feature `ci_start_action`).

- `store`: a person's start, stored `open` with the hub's own facts of the pull request and answered at once; the open
  starts of a device's organizations; the one end of a start by the CI controller (`taken` or `refused`).
- `routes`: `POST`/`GET /v1/workgroups/{wg}/ci-starts` for a person (the web, a local agent and the hosted
  orchestrator through `agent-platform pr ci-start`) and `GET /v1/device/ci-starts`, `POST /v1/device/ci-starts/{start}`
  for the CI controller of the device (`agent_runner.ci.starts`), and `GET /v1/device/light-starts`,
  `POST /v1/device/light-starts/{start}` for the device that registered a Review 1 record that queued a start
  (`records`, switch `pull_records_all_repositories`, `agent_runner.github.light_starts`).
- `records`: the start of the light checks a Review 1 record without merge blocker queues for a pull request outside
  the core repositories, in the record's transaction (migration `20261224090000_ci_start_record`).

The comment `/agent-ci run <head sha> [<check> ...]` (ADR-889, `agent_runner.ci.controller`) works unchanged beside it.
"""
