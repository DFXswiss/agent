# DB-TRUTH (pull request 898) – contract changes

ADR-027 section 3. Owner rule of 2026-12-10: "Das Frontend zeigt an, was in der Datenbank steht.
Punkt.
Nichts
anderes."
Every figure and verdict the web client shows comes from the hub, read from the database.

- `api/subscriptions-summary.request.json`: `skip` and `unloaded` stay in the schema for clients of an older release,
  but the hub ignores them (it decides itself from the stored record and keys which records verify,
  `agent_hub.subscriptions.verdict`).
  Current clients send neither.
- `api/subscriptions-summary.response.json`: `verdict` is `verified` or `unverifiable`; `unloaded` is gone (the hub
  never decides it; new invalid fixture `verdict-unloaded.json`).
  A client of an older release that still sends
  `unloaded` gets the hub's own verdict for that record.
- `api/me-attention-summary.response.json`: new required `subscription_requests` (the caller's subscriptions that ask
  their owner to act, counted by the hub).
  A client of an older release ignores it and keeps counting its own rows.
- `api/session-starts.response.json`: new required `totals` (`sessions` and `models` per model, counted by the hub over
  every session of the listed tasks, also those a cut leaves out).
  A client of an older release ignores it.
- `api/objects.json` `operator_subscription`: new optional `free_percent` and `release_at` (what is left of the fullest
  window and the time the page names, computed by the hub); absent from a hub of an older release, which the current
  client shows as "quota not readable" and without a time until the hub is updated.
- `api/objects.json` `subscription_need`: `cause` may be `unreadable` - the hub derives it for an unreadable reading an
  older device reported without a need (`agent_hub.subscriptions.store.need_of`), so no client infers it.
- No schema change, a changed meaning: a row with the source `shared` of `api/subscriptions-summary.response.json`
  carries the hub's verdict of the record too (it was always `verified`), and the `session_access_candidate` reason
  `not_eligible` (`api/objects.json`) also names a record that does not verify by that verdict (ADR-818 section 3):
  the page and the decision never rank a record "My subscriptions" shows without a figure.

The fixtures of these schemas are updated; the hub writes `fixed-readings.json` and `subscriptions-summary.shown.json`
again (`AGENT_WRITE_FIXTURES=1`).
