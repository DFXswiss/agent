# MILESTONES – a dated goal that pull requests decide (ADR-1049)

Contract changes of milestones, behind the feature switch `milestones` (on in `dev` and `local`, off in `stg` and
`prd`).

## Hub API (03-api.md section 4.18)

- `api/INDEX.json` (owner `ADR-1049`, section `4.18`, auth `browser`, right `org:member` on `{org}`, the finer rights of
  ADR-1049 section 5 checked by the hub), `tests/platform/contracts/spec/endpoints-milestones.json`, and per route
  `api/<name>.{request,response}.json` with fixtures:
  - `POST /v1/orgs/{org}/milestones` (`milestones-post`): `{id, wg_id?, responsible_id, target {day, time?, zone},
    event}` -> `{milestone}`; the same ID with the same content answers the stored milestone, other content
    `409 id_conflict`;
  - `GET /v1/orgs/{org}/milestones` (`milestones`, read log `read.milestones`): `?state=open|ended&wg=&task=&limit=
    &cursor=` -> `{items, counts {open, at_risk, overdue, live, ended, all}, next_cursor, profiles}` (`counts` within
    the filters, the same for both states and every page; `live`, `ended` and `all` are the numbers of "Show all {n}");
  - `GET /v1/orgs/{org}/milestones/{milestone}` (`milestone`, read log `read.milestone`) -> `{milestone, prs, tasks,
    items, hidden {prs, tasks}, missing {prs, items}, profiles, item_texts}`;
  - `PUT /v1/orgs/{org}/milestones/{milestone}` (`milestone-put`): `{target?, responsible_id?, event?}` (at least one)
    -> `{milestone}`;
  - `POST .../cancel` (`milestone-cancel`) -> `{milestone}`;
  - `POST .../prs` (`milestone-prs-post`): `{wg_id, epoch, tag}` -> `{pr, created, milestone}`;
    `POST .../prs/{link}/end` (`milestone-pr-end`) -> `{pr, milestone}`;
  - `POST .../tasks` (`milestone-tasks-post`): `{task_id}` -> `{task, created, milestone}`;
    `POST .../tasks/{link}/end` (`milestone-task-end`) -> `{task, milestone}`;
  - `POST .../items` (`milestone-items-post`): `{id, event}` -> `{item, milestone}`;
    `PUT .../items/{item}/done` (`milestone-item-done-put`): `{done}` -> `{item, milestone}`;
    `POST .../items/{item}/end` (`milestone-item-end`) -> `{item, milestone}`.
- Every answer is `200` (the hub answers no `201`); a repeated link answers `created: false`.
- `api/objects.json`: `milestone`, `milestone_target`, `milestone_figures`, `milestone_pr`, `milestone_pr_link`,
  `milestone_task`, `milestone_item`, `milestone_events`; `common.json`: `milestone_day`, `milestone_time`,
  `milestone_zone`, `milestone_state`, `milestone_reason`, `milestone_pr_state`, and the reason `milestone_ended` of
  `409 conflict` in the error detail.
  The bounds are `413 quota_exceeded` with `detail.quota.scope` `object` (per
  milestone) or `org` (open milestones of an organization).
- Notifications: the kinds `milestone.at_risk`, `milestone.overdue`, `milestone.reached` (`notification_kind`), their
  `ref` `<milestone>:<seq>`, `detail {milestone, seq}` and the target kind `milestone` (`notification_target.milestone`).
- `api/config.response.json`: optional `features.milestones`; `fixtures/api/config.response/valid/features-on.json`.

## Sealed kinds (04-crypto.md section 4.3)

- `enums/event-kinds.json`, `events/kinds.json`, `common.json` (`event_kind`, `event_header_other`): `milestone.profile`
  and `milestone.item`, each in the org scope (author a user, right `org_member`, `wg` and `task` empty, `ref` set) and
  in the wg scope (right `wg_write`, `wg` = scope, `task` empty, `ref` set); not delivered to devices.
  Only the milestone routes take them, which check the manager's or contributor's right: every other way into
  `hub.event` refuses both as `kind_not_allowed` (`POST /v1/events` with `request_invalid` at the event's kind first),
  also the events beside `POST /v1/orgs/{org}/log`.
- `events/milestone.profile.json` (`body_milestone_profile {title, goal}`), `events/milestone.item.json`
  (`body_milestone_item {text}`) with fixtures; `vectors/log-events.json` regenerated;
  `vectors/features/kinds.json`: both kinds belong to `milestones`, and the web client names them in its pull after a
  resync frame while the feature is on (`resync.on`), never while it is off.
- `api/scope-events-get.request.json`: `kinds` names at most 64 kinds instead of 32 - with the two milestone kinds the
  web client's pull after a resync frame names 34 (the hub's `agent_hub.events.routes.KINDS_MAX`).

## Audit (02-data-model.md section 2.9)

- `enums/audit-actions.json` (group `milestone`): `milestone.create`, `milestone.edit`, `milestone.cancel`,
  `milestone.pr_link`, `milestone.pr_unlink`, `milestone.task_link`, `milestone.task_unlink`, `milestone.item_add`,
  `milestone.item_remove`, `milestone.item_done`, `milestone.item_undone`, `milestone.state`; group `read`:
  `read.milestones`, `read.milestone`.
  Detail schemas `audit/<action>.json` with fixtures.
  A detail is flat:
  `milestone.edit` names each changed field as `<field>_from` and `<field>_to`, `milestone.state` its reasons as one
  comma-separated text.

## Operations (03-api.md section 9)

- `ops/milestone.list`, `ops/milestone.show`, `ops/milestone.link_pr`, `ops/milestone.link_task` (`.params.json`,
  `.result.json`, fixtures), `ops/INDEX.json` (no dedupe), `ops/classes.json` (`read`, `read`, `write`, `write`),
  `ops/objects.json` (params and results, the result union), `events/objects.json` (`body_operation_params`).
- `api/device-operations.request.json`: `milestone_query {state?, milestone_id?}` and `milestone_link {milestone_id,
  epoch?, tag?}` (only with `local_check: "passed"`); `api/device-operations.response.json`: `milestone` of an accepted
  decision, the work's result or `{error, reason?}`.
- While the feature is off the hub rejects the four types with `unknown_type`.

## Other data

- `enums/milestone-reasons.json`: the reason codes in their order.
- `vectors/milestones/state.json`: the shared vectors of the state function.
- `enums/ui-views.json`: the eight milestone routes (`/o/:org/milestones`, `/all`, `/new`, `/:milestone`, `/edit`,
  `/prs`, `/tasks`, `/items`) in the patterns of `other`, so the UI health report counts them as `other` until the hub
  knows a view type of their own; no new view type, the hub's copy is unchanged.

Rollout: the hub migration `20261212151830_milestones`, then the hub (feature on in `dev`, `local`), then the runner
(the clear fields and the executors), the agent tool (`agent-platform milestone`) and the web.
An older hub answers the
routes `404` and rejects the operation types with `unknown_type`; an older runner never sends the clear fields, which
the hub rejects with `params_invalid`.
