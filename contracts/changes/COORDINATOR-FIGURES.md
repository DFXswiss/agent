# COORDINATOR-FIGURES – figures of the pull request process of named tasks

Everybody who may read a workgroup reads the figures of the pull request process of its tasks in a period, with the working mode `coordinator` or without it.
What each figure means stands in [coordinator-figures.md](../../docs/platform/coordinator-figures.md).

The contract change is additive (ADR-027 section 3) and behind no feature switch.

## API

- `POST /v1/workgroups/{wg}/coordinator-figures` (`wg:read`, new, `api/INDEX.json`, owner ADR-1417; `api/workgroup-coordinator-figures.request.json`, `api/workgroup-coordinator-figures.response.json`): `{tasks, since, until}` → `{state, asked_at, computed_at, figures}`.
- The request computes nothing: it shows the stored answer to the same question, or stores the question and answers `computing`; the same request again shows the result.
  A workgroup stores one question at a time and has at most 10 waiting; beyond that the answer is `429 rate_limited`.
- `hub.github_waits` counts the waits of every identity and organization, so only a caller with `platform:admin` sees it.
  The number is never stored with the figures; everybody else gets `count` null and `not_measured` `withheld`.

## Audit

- No new action: the write log's row `request.write` names the request, and `hub.coordinator_figures` keeps who asked, for what, and the answer.
- `task.mode_driver` (`audit/task.mode_driver.json`) gets the optional field `cause`: what a job `fix_checks` or `write_back` is for, so a second one for another cause is told from a doubled one.
  A `write_back` names the kind of its write; a `fix_checks` names `light` or `rows_open`, then `findings`, `notice` and `refused` with a digest of the refused rows, joined by `_`.
  It never holds the name of a check or a text; older rows have none.

## Hub

- The table `hub.coordinator_figures` comes with hub migration `20261231080000_coordinator_figures`; a row is never deleted (rule E-66).
- The partial index `audit_task_driver` of `hub.audit` comes with hub migration `20261231080001_audit_task_driver`.
- The job `coordinator.figures` computes the answers.

## Clients

- The agent tool: `agent-platform wg coordinator-figures --wg <wg_id> --task <task_id> --since <time> --until <time> [--compare]`.
- The web client does not use the route.
