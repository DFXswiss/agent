# URGENCY-HOLD – pause tasks by urgency when the free subscription quota is low

Contract change of [ADR-1148](../../docs/platform/adr/1148-pause-tasks-by-urgency-when-free-subscription-quota-is-low.md).
ADR-027 section 3: additive, every message that was valid stays valid.
While the net free figure of the subscriptions an organization's sessions may use is below the threshold of a task's urgency (`low` 10 %, `normal` 6 %, `high` 3 %, `urgent` never), the hub holds the task's main session with a wait of its access order and releases it by itself.
Everything new belongs to the feature switch `urgency_quota_pause` (`agent_hub.features`).
While it is off, the hub holds nothing and the fields `urgency_hold` and `urgency_holds` are absent from the answers.

## Browser API

Producer: the hub; consumers: the web client and the agent tool.

- `api/config.response.json`: `features.urgency_quota_pause` (boolean, optional: absent from a hub before it, which a client reads as off).
- `api/objects.json#/$defs/urgency_hold` (new): `{session_id, urgency, threshold, variant, held_since, figure}`.
  `urgency` is the task's current urgency, `low`, `normal` or `high` (an `urgent` task is never held), and `threshold` its threshold, the one that decides the release, also after the urgency changed during the hold; `variant` is `general`, `fable` or `openai` (a session of the second agent program).
  `figure` is `{free_percent, measured_at}` of that variant as the hub keeps it (every variant every 60 s, the figure the rule judges by; at most about a minute old), or null when the organization has no figure or the kept one is five minutes old or older.
  No field names a time the task continues: it continues by itself once the figure is at the threshold and the hold lasted its minimum time, at once when the urgency is raised to one whose threshold the figure reaches at that moment, and always with `urgent`.
- `api/objects.json#/$defs/urgency_percent` (new): a percentage from 0 to 100.
- `api/task-get.response.json`: optional `urgency_hold`, the open hold of the task's main session or null.
- `api/subscriptions-summary.response.json`: optional `urgency_holds` = `{thresholds: {low, normal, high}, orgs: [{org_id, held, general, fable, openai}]}` (`openai` optional: absent from a hub before it).
  `orgs` names only the organizations of the caller that hold at least one task now in the workgroups the caller reads, the most held first, then by ID; `held` counts the tasks the rule holds now in those workgroups of that organization.
  `general`, `fable` and `openai` are the organization's net free figure of each variant as the hub keeps it (every 60 s; at most about a minute old), null without one or when the kept one is five minutes old or older.
- `enums/attention.json`: the reason `urgency_hold` of the category `blocked` (appended).
  Its state word is `paused`, its "since" kind `paused`, its situation `paused` (overview `no_agent`) and its record carries no `wait_until`.
- `api/objects.json#/$defs/attention_row`: the next action `urgency` (appended), raise the task's urgency.
  The descriptions of `open_stuck` and `open_paused` of the task counters name `urgency_hold` with `quota_wait`.

## Device API

- `common.json#/$defs/access_cause`: only the description changes.
  The reason `urgency_hold` marks an order that keeps the access the walk gave with a wait `{until, dfx_choice: false}`; the trigger `urgency` marks a decision made again after a change of the task's urgency.
  Both already fit the patterns of `trigger` and `reason`, so the device carries out the order as every wait and no device contract changes.

## Audit

- `session.urgency_held` `{urgency, threshold, variant, free_percent}` and `session.urgency_released` `{cause, free_percent, held_seconds}` (ADR-1148 section 8), with their contracts under `audit/` and in `enums/audit-actions.json`.
  `free_percent` of a release is null for the causes `no_figure`, `switch_off`, `access`, `quota_wait` and `ended`, and for `urgency` of a task that is `urgent` now (a raise to `low`, `normal` or `high` carries the figure, as `figure` does).
  The `cause` `urgency` is a raise whose threshold the figure reaches, in the decision made for that change, or a task that is `urgent`; a figure that reaches the threshold at any later look ends the hold after the minimum hold with `figure` (ADR-1148 section 3).

## The variant of the second agent program

The variant `openai` is appended to the three places that name a variant (`urgency_hold.variant`, `urgency_holds.orgs[]`, the audit `session.urgency_held`): the organization's subscriptions of the second agent program, judged by the same thresholds, minimum hold and exemptions.
A client before it reads a hold with this variant as none and shows no line of it; the hold itself is the hub's.

## Fixtures

- `api/config.response/valid/features-urgency-quota-pause.json`, `invalid/urgency-quota-pause-not-boolean.json`.
- `api/task-get.response/valid/urgency-hold.json`, `valid/urgency-hold-second-program.json`, `valid/urgency-hold-no-figure.json`, `valid/urgency-hold-null.json`.
- `api/task-get.response/invalid/urgency-hold-urgent.json`, `urgency-hold-variant-unknown.json`, `urgency-hold-threshold-above-100.json`, `urgency-hold-missing-figure.json`, `urgency-hold-figure-without-time.json`, `urgency-hold-extra-field.json`, `next-action-unknown.json`.
- `api/subscriptions-summary.response/valid/urgency-holds.json`, `valid/urgency-holds-second-program.json`, `valid/urgency-holds-no-org.json`.
- `api/subscriptions-summary.response/invalid/urgency-holds-held-negative.json`, `urgency-holds-held-zero.json` (`held` is at least 1: an organization that holds no task is left out), `urgency-holds-held-fraction.json`, `urgency-holds-missing-thresholds.json`, `urgency-holds-threshold-urgent.json`, `urgency-holds-figure-above-100.json`, `urgency-holds-org-without-fable.json`.

No new endpoint, so `api/INDEX.json` does not change.
No guest or MCP contract changes: the guest version stays.
