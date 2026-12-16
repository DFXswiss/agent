# Placeholders of removed event contents (2026-12-15) – contract changes

Covers the read of the placeholders that the cleanup class `event-contents-2026-12` leaves for every event it removes.

ADR-027 section 3 (additive: a new route, a new audit action; no existing field changes).
Decision of the owner, 2026-12-15, recorded as the addendum 2026-12-15 on event contents of ADR-111 and in KONZEPT E-66.
The class removes the stored `session.tool`, `operation.result`, `workvm.run` and `session.file` events of before 2026-12-14 above 8192 sealed bytes, the bound the owner confirmed as option A on 2026-12-15 and again on 2026-12-16.
No feature switch: the route answers as soon as the hub has the migration `20261215135002_event_contents_cleanup`.

## Route (`api/INDEX.json` `scope-removed-events-get`, 03-api.md section 4.4)

New route `GET /v1/scopes/{scope_id}/removed-events` (browser addressed; rights `org:member` and `wg:read`, the same as the events read).
- `api/scope-removed-events-get.request.json`: the query `task` (required; `400 request_invalid` without it), `before` (newest first: the placeholders below this `scope_seq`) and `limit` (at most 1000).
  Fixtures `valid/basic.json`, `valid/before.json`, `invalid/missing-task.json`, `invalid/limit-over-1000.json`, `invalid/extra-field.json`.
- `api/scope-removed-events-get.response.json`: `{removed, next_before}`; each entry `{scope_seq, kind, ts, task, session, author, received_at, removed_at, reason}` with `reason` always `cleanup-2026-12`, newest first, at most 1000; `next_before` is the smallest returned `scope_seq` while older placeholders exist, else null.
  Fixtures `valid/basic.json`, `valid/empty.json`, `valid/paged.json`, `invalid/missing-next-before.json`, `invalid/other-reason.json`, `invalid/with-content.json`.

A placeholder is the hub's statement of where an event stood: it carries no content and no signature, and it is not part of the answer of `GET /v1/scopes/{scope_id}/events`, whose events every client verifies.

## Audit (`audit/read.scope.removed_events.json`, `enums/audit-actions.json`)

New action `read.scope.removed_events`: the read log of the route, with an empty detail like the other read actions (fixtures `valid/basic.json`, `invalid/extra-field.json`, `invalid/wrong-type.json`).

## Consumers

- The web: the chat reads the task's placeholders newest first only down to its floor (the oldest event seq it shows), after its newest page when it opens and again with every refresh after the live channel's resync.
  When "Earlier" lowers the floor, it reads the range below the old floor and adds it; it never reads every page in a loop (ADR-086 section 1).
  It shows each placeholder as the neutral row „Eintrag entfernt (Aufräumen 2026-12)“ / "Entry removed (cleanup 2026-12)" where its event stood (a dim line in the tab "Claude Code"); a failed read drops the task's placeholders instead of keeping an old copy.
- The agent tool: `task show` and `task follow` read the same route and print each placeholder as an item of `events` with `kind` `event.removed`, the removed event's `removed_kind`, `ts` and `session`, and no content.

## Compatibility

Hub first.
An older hub has no route and answers `404`: the web then shows no placeholders, and the agent tool treats the route as absent and prints none.
A web or agent tool of before this change ignores the placeholders and shows the task without the removed events.
Nothing a device writes changes.
