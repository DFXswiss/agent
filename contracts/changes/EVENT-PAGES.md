# EVENT-PAGES – a page of events that ended early says so

Additive contract change (ADR-027 section 3, ADR-1191).

- `GET /v1/scopes/{scope_id}/events` (`api/scope-events-get.response.json`): `short` (`true`, absent otherwise) when the
  page ended before `limit` events although further events match.
  The hub ends a page at 1 MiB of stored event bytes (4 MiB before) or once it has read for 30 ms, so the call stays
  within 100 ms.
  `next_after` and `next_before` name where the next page goes on, as before.
  A read with `session` may answer an empty page with `short: true` and a cursor at a position it passed: the reader goes on there.
- The web client reads on behind a short page until it holds the events it asked for (`web/src/core/net/pages.ts`).
  A client that does not know the field reads `next_after` or `next_before` as before and loses nothing.
- `GET /v1/device/pull` ends its page the same way and says it with `more`, as for its count and its bytes; its answer
  has no new field, so a runner of any version reads on.
