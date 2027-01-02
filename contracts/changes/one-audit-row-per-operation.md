# One audit row per operation – contract changes

ADR-063 section 4, amendment of 2027-01-01 (additive: every row that was valid stays valid).
An operation leaves one audit row, the row of its end, instead of one per step.

Producer: the hub; consumers: the audit log of the web client and of the agent tool, which show the detail as it is.

- `audit/operation.succeeded.json`, `audit/operation.failed.json` and `audit/operation.expired.json`: optional
  `accepted_at` and `started_at` (time or null) - when the hub accepted the operation and when the start of its
  execution was reported.
  Rows written before have neither.
  Fixtures: `valid/with-times.json`, `invalid/accepted-at-no-time.json`.

`enums/audit-actions.json` keeps `operation.accepted` and `operation.executing`: rows written before stay, and an
acceptance whose decision keeps more than the operation itself still leaves its row.
The hub writes no `operation.executing` any more.

Roll-out: the hub alone; no runner, client or tool has to change.
