# SUB-SUMMARY – contract changes

ADR-027 section 3.
Request of 2026-12-04: the figures of "My subscriptions" are computed once, by the hub; the page
and the agent tool show the same (ADR-091 section 3e).
Replaces the route of SUB-HISTORY.

## API (`api/INDEX.json`, section 4.8 of 03-api.md)
- Endpoint: `GET /v1/me/subscriptions/summary` (`subscriptions-summary`)
  - Right: `user`
  - Purpose: every figure of "My subscriptions" – per subscription its figure, factors and windows; per category and per category and provider the totals; the orders of "Sorted by"; the preview of the next 7 days; with a span the course – with the switch "Fable" off and on

- ADR-703 (SUB-SHARED): a subscription of another owner the caller's sessions may use is listed and counted with
  `source` `shared`, by its record ID, in the category `workspace` (fixture `valid/shared.json`); the lists of
  subscriptions, parts and ranks hold at most 1300 items (200 own records, 1000 token files, 100 of other owners).
- New `api/subscriptions-summary.request.json` (`skip`, `unloaded`, `names`, `since`, `until`, `step`, `ahead`) and
  `api/subscriptions-summary.response.json` (per variant also `ahead`: the chart's preview as long as its range, since
  #601 put "now" in the middle of the chart, ADR-091 section 3d; null without `ahead`).
- Removed: `GET /v1/me/subscriptions/history` (`subscriptions-history`) with `api/subscriptions-history.request.json` and
  `api/subscriptions-history.response.json` (with the `cursor` pages SUB-200 gave it for 200 subscriptions per user:
  the summary sends figures only, one answer of 200 subscriptions over 90 days stays far below the 8 MiB of the
  signed clients): its only readers were the page and `subscriptions history` of the agent
  tool, which both read the summary now.
  A client of an older release gets `404 not_found` for it.
- Fixtures `fixtures/api/subscriptions-summary.response/valid/fixed-readings.json` (an answer of the hub for fixed
  readings, written and kept in step by the hub's test) and `tests/platform/hub/models/subscriptions-summary.shown.json` (what the
  page and the tool show of it): the page's and the tool's tests check both against the same file.

## Audit
Action `read.me.subscriptions.summary` (group `read`) replaces `read.me.subscriptions.history` (no route writes it any
more; the audit detail contract and its fixtures move to the new action).

## Amendment 2026-12-12 (ADR-091 section 3d, "Every subscription recovers, or is named apart")
ADR-027 section 3, additive.
`api/subscriptions-summary.response.json`, `$defs/preview`: every line of `preview` and
of `ahead` may carry `held`, the subscriptions of the line that do not recover without an action, per reason - an array
of at most two `{reason, count}`, `reason` one of `blocked` (the provider refused it: a new login or reading is needed; amended below)
and `unknown_release` (not usable without any known end), `count` an integer of at least 1; a reason without such a
subscription is left out, a line without any has `[]`.
They count at `from`, as on the page, and are left out of every
later point.
The field is optional: an answer of an older hub has none, and the page (`parseSummary`) and the agent
tool (`subscriptions summary`, `subscriptions history --preview`) then name none.
Fixture
`fixtures/api/subscriptions-summary.response/valid/fixed-readings.json` written again by the hub's test (it adds
`held: []` to every line); `valid/shared.json` and `valid/empty.json` stay valid without it.

## Amendment 2026-12-14 (ADR-818 section 6, "A record that works again")
ADR-027 section 3, description only: no field, type or bound changes, and every answer and fixture stays valid.
`api/subscriptions-summary.response.json`, `held`: a `blocked` subscription holds until a new login or until its current version is shown to work after the block by a reading or an answered request on it; a block made within 24 hours after such an end of a block of the same version, by a session placed since that end, holds until a new login.
