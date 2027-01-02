# E-58 (notifications) – contract changes

ADR-027 section 3.
Decision of 2026-12-04 (rule E-58 of KONZEPT): a business figure, state or rule is computed once, by
the hub, and served on a route; clients show the hub's value.
Here: the split of a notification's reference, where
opening it leads, and the unread count.

## API
- `objects.json#/$defs/notification_row`: new required `detail` (`notification_detail`, the hub's split of `ref` per
  kind, null for a `ref` of another form) and `target` (`notification_target`: `{kind, org?, wg?, task?, level?,
  subscription?}`).
  `ref` stays for clients of before E-58; its schema moved to `$defs/notification_ref` (with the
  kind enum to `$defs/notification_kind`) and now also admits the forms the hub already wrote for `operator.request`
  (`<reason>:<org>`), `support.release` (`grant:<access>`, `revoke`) and `support.people` (`joined|left:<user>`).
  A row
  without `detail` and `target` is refused (fixture `notifications-list.response/invalid/old-row-without-detail`).
- `GET /v1/notifications`: new query `unread=1` (only the unread rows); any other value is `400 request_invalid` with
  the pointer `/unread`.
- `POST /v1/notifications/read`: the answer is `{unread}`, the caller's unread count after the marking, instead of `{}`
  (fixture `notifications-read.response/invalid/old-empty-answer`).

## Stream (`ws/sse/objects.json`)
- `data_notification`: the row as above plus the required `unread`, the recipient's unread count read after the
  commit of the row, once per recipient; the push payload of the row carries the same number (fixture
  `ws/sse/notification/invalid/old-frame-without-unread`).

## Amendment of 2027-01-01: the order of two counts
- `POST /v1/notifications/read` and `data_notification`: new optional `counted_at`, when `unread` was counted, in microseconds of the database's clock.
  The hub counts in a transaction that begins after the commit of the change, so of two counts the one with the later time is right, in whatever order they arrive.
  The web client keeps that one; a count without the time replaces the shown one as before.
- Additive: a client of before ignores the field, and a hub of before sends none.

## Shared fixture
- `notifications-list.response/valid/every-kind.json`: a row of every kind; the hub test produces it, the web client
  renders it and the agent tool prints it.
