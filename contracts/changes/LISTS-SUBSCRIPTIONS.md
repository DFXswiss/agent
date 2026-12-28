# LISTS-SUBSCRIPTIONS – the first entries of the lists of subscriptions

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameter gets the answer of before.

## Changed
- `api/subscriptions-usage.request.json`: optional `by_session` (1 to 500), only with `subscription`, `session` or `task`.
  Each person then lists at most that many sessions, the latest use first.
- `api/subscriptions-usage.response.json`: `by_session_truncated` also says that a person has more sessions than were asked for.
  Every figure stays the one of all sessions, `sessions` (their number) included.
- `api/subscriptions-summary.request.json`: optional `holds` (1 to 200), never with `part`: the organizations `urgency_holds` lists at most, the most held tasks first.
- `api/subscriptions-summary.response.json`: with `holds` or `limit` the holds also carry `next_before`, the cursor with which `part=urgency_holds` goes on; `orgs_total` is the exact number of all.
- `api/subscriptions-list.request.json` and `api/org-subscriptions.request.json`: `list=one` also goes with `limit`, `part=subscriptions`, `before`, `need`, `state` and `sort`, for the one list of both providers.
- `api/subscriptions-list.response.json` and `api/org-subscriptions.response.json`: a page of the one list, with `subscriptions_total` or `next_before` and `total`.
  With `sort` and without `need` and `state` it also carries `waiting_total`: how many rows of the whole list wait for a person.
  Beside it stands `unlisted`: the IDs of the owner's stored subscriptions no list shows yet (no outcome of the first measurement, or an unfinished login; ADR-1892 sections 6d and 6e).
- `api/org-subscriptions.response.json`: with `list=one` and `limit` also `primary_held`, and with `records=sealed` the `records` and `addresses` of the listed rows alone.

## What a client must know
- The page of one subscription shows ten sessions of a person and their number, and asks for ten; the list page of the person's sessions asks without the parameter and gets at most 500.
- "My subscriptions" shows ten organizations with paused tasks and their number, and asks for ten; every figure and chart of the answer stays the one of all subscriptions.
- "Manage subscriptions" asks for the first ten of each list with `sort=attention`: what waits for a login or a check of a person first, then what the platform settles by itself, then the rest, each newest change first.
  The hub does not know what only an opened record says (never logged in, not verifiable), so only the list page, which reads every record, orders and filters by the status.
- A page that waits for a new login to be listed reads `unlisted`: the first ten rows may never hold it, because what waits for a person stands first.
  From a hub without the field it waits until the rows name the login.
- An order for a chosen span belongs to its `by_session` as to every other parameter.

## Compatibility
- An older client works with a newer hub: it does not send the parameter.
- An older hub refuses the unknown parameter with `400 request_invalid`; the web client then asks without it and shows the first ten of the longer list.
  The figures are then asked for without `holds` and without `list=one`, as an earlier hub knows them.
- An older hub refuses `list=one` beside `limit` with `400 request_invalid`; the web client then reads the whole list and shows its first ten.

## Fixtures
- `subscriptions-usage.request`: `valid/by-session.json`, `invalid/by-session-zero.json`, `invalid/by-session-above.json`.
- `subscriptions-summary.request`: `valid/holds.json`, `invalid/holds-zero.json`, `invalid/holds-above-200.json`.
- `subscriptions-summary.response`: `valid/urgency-holds-next.json`, `invalid/urgency-holds-next-number.json`.
- `subscriptions-list.request`: `valid/one-list-page.json`; `subscriptions-list.response`: `valid/one-list-page.json`, `invalid/one-list-page-waiting-negative.json`, `invalid/one-list-page-unlisted-no-id.json`.
- `org-subscriptions.request`: `valid/one-list-limit.json`; `org-subscriptions.response`: `valid/one-list-limit.json`, `valid/one-list-page.json`, `invalid/one-list-limit-primary-text.json`.
