# Contract change: a runner pulls only what it reads, and fetches by name what a session waits for

No route, field, error code, audit action or migration changes.
What changes is how a runner uses `GET /v1/device/pull` (03-api.md section 6.1, 05-runner.md section 2.3).

- **The pull** names the kinds the runner has a consumer for (`kinds`, the kinds of
  `agent_hub.events.notify.HINTED_KINDS`) and asks for `heads=true`.
  Once the hub has nothing more of a scope, the runner sets the scope's cursor to that head, which the hub reads in the
  same snapshot as the page.
  It so passes any number of events of other kinds in one request, without receiving, checking or storing them.
- **By name**: a routed prompt (`task` and its position), the `operation.params` of a child placed on the device and the
  `operation.result` an operation waits for (`ref`) are asked for by their own key also above the runner's cursor, and
  while a pull runs.
  The settings of the workgroup between the cursor and the event come first, since they may restrict rights.
- A pull with `kinds` records no drained scopes (`device_presence.inbox_drained`), as before.
  The placement has not read that list since ADR-819 section 4.
- A signature that does not verify on an event of a kind the runner does not read is no longer seen, and no longer
  audited, by the runner; the hub checks every event when it takes it, and every reader checks what it reads.

Compatibility: every hub since ADR-538 section 6a knows `heads`, `task` and `ref`; an older runner pulls every kind as
before.

Reason: on 2026-12-26 a device of a busy workgroup handled about 30 events per second, each in a transaction of its own,
while the workgroup wrote about 25.
It stood 34,000 to 38,000 events behind, and a prompt reached its waiting session after 20 minutes and 32 seconds.
