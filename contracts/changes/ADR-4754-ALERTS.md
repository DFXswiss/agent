# The platform's alert rules evaluated by the hub - contract changes

ADR-027 section 3 (additive).
ADR-4754: the hub evaluates the alert rules of `deploy/monitoring/alerting/` in the background and shows their states to the platform's admins.
It sends no alert.

## API

- New endpoint: `GET /v1/platform/alerts` (`platform-alerts`), right `platform:admin`: every rule with its stored state, one row per series that is not in order, in the stored order
  - `state` is `ok`, `pending`, `firing` or `no_data`; `no_data` names its `reason`
  - from `stale_at` on a reader shows the state as unknown

## Stream

New frame `platform_alerts` `{evaluated_at, stale_at, changed}` to the platform's admins after every evaluation; it names no rule and no device.
The change of a device's connection is evaluated at once, and the frame is then sent when it changed the list; `evaluated_at` and `stale_at` are those of the oldest row of the list.

## Audit

New action `read.platform.alerts` with an empty detail.

## Data

Two tables the job `alerts.evaluate` writes: `hub.alert_state` (the state of each rule and of each series that was not in order) and `hub.alert_input` (the past values the rules compare with, removed once no rule reads them).
The job `alerts.connections` writes the rows of the rule `agent-runner-hub-disconnected` in `hub.alert_state` as well, with each change of a device's connection.
When a firing state ends, `hub.row_history` keeps the period with its rule and labels; no export carries it.
