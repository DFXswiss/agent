# ADR-538 section 6a – contract change (a device begins a workgroup scope at its present position)

Additive contract change (ADR-027 section 3) of pull request #1392: a device that gets a workgroup scope for the first time loads no history; it reads the scope's present position and fetches older events only as a session start or a read names them.
No new route, no new audit action, no new error code; one runner migration (`20261216093000_inbox_start`).

- `GET /v1/device/pull`, request: optional `task` and `ref` (UUIDv7) narrow every requested scope to the events of one
  task or with one header `ref` (the hub's `read_events` filters, served by `event_task (task_id, scope_seq)` and
  `event_kind_ref (kind, ref)`), and optional `heads=true`.
- `GET /v1/device/pull`, answer: optional `heads`, only with `heads=true`: the present `scope_seq` of every requested
  scope (`hub.scope_head`, 0 without events), read in the same repeatable-read snapshot as the page.
- A pull with `task` or `ref` records no drained scopes (`device_presence.inbox_drained`).
- An older hub refuses the unknown parameters `request_invalid`; the runner's begin then fails visibly and is tried
  again with the next pull, with no path of its own (rule E-76).
  The hub is deployed before the runners, as always.
- Fixtures: `api/device-pull.request/valid/begin-and-named.json`, `invalid/heads-false.json`,
  `api/device-pull.response/valid/heads.json`, `invalid/heads-negative.json`.
