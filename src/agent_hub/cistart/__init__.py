"""The start of the heavy checks of a pull request head as a platform action (docs/platform/pull-request-records.md,
"The comments end"; feature `ci_start_action`).

- `store`: a person's start, stored `open` with the hub's own facts of the pull request and answered at once; the open
  starts of a device's organizations; the one end of a start by the CI controller (`taken` or `refused`).
- `routes`: `POST`/`GET /v1/workgroups/{wg}/ci-starts` for a person (the web, a local agent and the hosted
  orchestrator through `agent-platform pr ci-start`) and `GET /v1/device/ci-starts`, `POST /v1/device/ci-starts/{start}`
  for the CI controller of the device (`agent_runner.ci.starts`).
- `jobs`: the hub's own start of the light checks a CI controller owes a reviewed head (ADR-3419).

The comment `/agent-ci run <head sha> [<check> ...]` (ADR-889, `agent_runner.ci.controller`) works while the feature is
off and ends while it is on: the CI controller then handles a new command without starting anything
(`Controller.comments_end`).
"""
