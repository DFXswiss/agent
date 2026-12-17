# PULL-SUPERVISION – the hub supervises unfinished pull request work of a task

[ADR-1490](../../docs/platform/adr/1490-the-hub-supervises-unfinished-pull-request-work.md), behind the feature switch `pull_supervision`.
All changes are additive (ADR-027 section 3).

## Device: `GET /v1/device/notices`, `POST /v1/device/notices/{id}`
- New `kind` `supervision` (`device-notices.response.json`, `device-notice-post.request.json`): a wake of the hub's supervision for the task's own main session once its turn has ended, one prompt per wake, with the hub's text and sender line.
- `delivered` records the delivery once (audit `task.supervision` with `event` `delivered`, actor the device); `held` and `refused` change nothing.
- A runner of version 4 drops a notice of an unknown kind, so the runner version and the hub's minimum become 5 (KONZEPT E-89).
  ADR-1517 (merged on develop) adds the notice kind `pull`, the switch `open_pull_guard` and runner version 4; this pull request needs 5.

## Attention
- New reason `pulls_unfinished` of the category `blocked` (`contracts/enums/attention.json`): the hub's wake did not finish the review work of a pull request the task changed for the newest input of a person.
- A client that does not know the reason shows the generic text of its category, as for every added reason.

## Audit
- New action `task.supervision` (group `task`, `contracts/audit/task.supervision.json`): `{event, reason, pulls}` with `event` `woken`, `delivered`, `escalated`, `cleared` or `resolved` (a wake whose case resolved is ended), the reason of an escalation and the number of pull requests.

## Data
- New append-only table `hub.task_supervision` (migration `20261217164326_task_supervision`; the event `resolved` with migration `20261217214854_core_repo_reconciled`).
- New column `hub.core_repo.reconciled_at` (migration `20261217214854_core_repo_reconciled`, nullable, no backfill): the start time of the newest reconciliation of the repository that completed.
