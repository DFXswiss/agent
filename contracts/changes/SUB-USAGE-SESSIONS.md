# SUB-USAGE-SESSIONS – contract changes

ADR-103 section 8 (2026-12-27); ADR-1191.
`GET /v1/me/subscriptions/usage` listed every session of every person on every subscription, which took over 100 ms with the use of a week.

- `api/subscriptions-usage.request.json`: optional `subscription` (a record ID), beside `session` and `task`.
  The answer then holds that subscription's entry alone, with `people` and `people_total` over it.
- `api/subscriptions-usage.response.json`: `by_session` of a person, optional as before, comes only for a request with `subscription`, `session` or `task`.
  Every other figure is unchanged, `sessions` (their number) included.

An older client takes an answer without `by_session`, as it takes one of a hub before SESSION-SUBSCRIPTIONS: it shows every figure and no list of sessions, unless it asks with `session` or `task`.
An older hub refuses the unknown query parameter `subscription` with `400 request_invalid`.
The agent tool and the web client then ask once more without it and take the entry from the full answer.
So neither side has to be updated first.
