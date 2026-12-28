# LISTS-ACCOUNT – the lists of an account answer a limit and a total

Additive contract change (ADR-027 section 3) without a feature switch.
A page that shows other content next to a list shows at most 10 entries of it, loads no more than these and leads with the total to the full list.
A request without one of the new parameters gets exactly the answer of before.

## Changed
- `api/me-agents-list.request.json`: optional `state` (`live` or `ended`), `before` and `limit` (1 to 200, default 50).
- `api/me-agents-list.response.json`: optional `next_before`, `total` and `live_held`.
- `api/github-identities-list.request.json`: optional `owner`, `before` and `limit`.
- `api/github-identities-list.response.json`: optional `next_before` and `total`; an answer has `choices`, or it is a page with `enablement`, `next_before` and `total`, never both.
- `api/mailboxes-list.request.json`: optional `before` and `limit`.
- `api/mailboxes-list.response.json`: optional `next_before` and `total`.
- `api/push-subscriptions-list.request.json`: optional `limit` (1 to 20) and `endpoint_sha256`.
- `api/push-subscriptions-list.response.json`: optional `total` (at most 20) and `own`.

## Hub
- One parameter is enough for a page; the answer then carries the new fields.
- `total` counts the rows of the same filters and rights as the page, in the same statement, whatever the page holds.
  It is counted up to 10001: 10001 means more than 10000.
- `GET /v1/me/agents`: `state=live` holds the active agents and the confirmed ones before their claim deadline, `state=ended` the revoked and the expired ones.
  `live_held` says whether any live agent of the caller held a copy of the caller's identity, because the question before all agents are disconnected needs it for agents outside the page.
- `GET /v1/me/github-identities`: `owner` is the caller or an organization the caller is an active member of, else `404 not_found`.
  A page has an order of its own: the caller's primary record first, then the defaults of the organizations, then the defaults of the workgroups the caller reads, then the other records, each group newest change first.
  So the first page without `owner` always shows the primary record, however old it is, and as many defaults of organizations as fit behind it.
  With `owner` it always shows the primary record of the caller or the default of that organization.
  A page ends before its `limit` where the `enablement` of its identities would pass 20000 entries, and `next_before` goes on behind the last identity shown.
  `defaults` and `enablement` of a page name only its identities; `choices`, which grows with the workgroups and not with the page, is left out.
- The GitHub records and the mailboxes are ordered by their newest change, so a record that changes between two pages moves.
  In front of the cursor it is missing on the later pages until the list is read again, behind the cursor it comes a second time; so it is with a GitHub record that becomes or stops being a default or the primary one.
- `GET /v1/me/push-subscriptions`: a user has at most 20 subscriptions, so the answer has no cursor.
  With a parameter the rows come newest first, so a short answer holds the newest ones; without one they keep their order, oldest first.
  `own` is the row of the browser whose endpoint has the given SHA-256, also when it is not among the shown ones.
- `GET /v1/vault/items` was always paged.
  Its figures are now counted in the statement of the page and stay exact for a collection of any size, because the web client shows them as they are.
- The hub migration `20261226103100_agent_user_live` adds a partial index of the live agents of a user, and `20261227070100_vault_item_counted` an index that holds all the figures of a vault collection read.

## Not changed
- The Telegram bot and its linked accounts lie in the sealed record of `GET /v1/me/credentials/telegram_bot`.
  The hub cannot open it, so it can neither shorten nor count them; the client keeps at most 10 accounts.

## Compatibility
- An older client works with a newer hub: it sends none of the parameters.
- The hub image contains the web client and both ship in one release: the web part merges after its hub part and needs no fallback.

## Fixtures
- `me-agents-list.request`: `valid/page.json`, `valid/live.json`, `invalid/state-other.json`, `invalid/limit-over.json`.
- `me-agents-list.response`: `valid/page.json`, `invalid/total-over-bound.json`, `invalid/live-held-no-boolean.json`.
- `github-identities-list.request`: `valid/page.json`, `valid/owner.json`, `invalid/limit-over.json`.
- `github-identities-list.response`: `valid/page.json`, `invalid/total-over-bound.json`, `invalid/page-without-next-before.json`, `invalid/page-with-choices.json`.
- `mailboxes-list.request`: `valid/page.json`, `invalid/limit-over.json`.
- `mailboxes-list.response`: `valid/page.json`, `invalid/total-negative.json`.
- `push-subscriptions-list.request`: `valid/preview.json`, `invalid/limit-over.json`, `invalid/digest-short.json`.
- `push-subscriptions-list.response`: `valid/preview.json`, `valid/preview-without-own.json`, `invalid/total-over-bound.json`.
