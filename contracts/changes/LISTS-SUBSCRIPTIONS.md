# LISTS-SUBSCRIPTIONS – the first sessions of each person on a subscription

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameter gets the answer of before.

## Changed
- `api/subscriptions-usage.request.json`: optional `by_session` (1 to 500), only with `subscription`, `session` or `task`.
  Each person then lists at most that many sessions, the latest use first.
- `api/subscriptions-usage.response.json`: `by_session_truncated` also says that a person has more sessions than were asked for.
  Every figure stays the one of all sessions, `sessions` (their number) included.

## What a client must know
- The page of one subscription shows ten sessions of a person and their number, and asks for ten; the list page of the person's sessions asks without the parameter and gets at most 500.
- An order for a chosen span belongs to its `by_session` as to every other parameter.

## Compatibility
- An older client works with a newer hub: it does not send the parameter.
- An older hub refuses the unknown parameter with `400 request_invalid`; the web client then asks without it and shows the first ten of the longer list.

## Fixtures
- `subscriptions-usage.request`: `valid/by-session.json`, `invalid/by-session-zero.json`, `invalid/by-session-above.json`.
