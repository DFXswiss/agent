# LISTS-BILLING – the lists of the billing and the market prices answer a limit and a total

Additive contract change (ADR-027 section 3) without a feature switch.
A page that shows other content next to a list shows at most 10 entries of it, loads no more than these and leads with the total to the full list.
A request without one of the new parameters gets exactly the answer of before.

## Changed
- `api/org-billing.request.json`: optional `part` (`credits`, `days`, `workgroups`, `people` or `token_prices`), `before` and `limit` (1 to 200).
- `api/org-billing.response.json`: optional `totals` and `series` of an answer with `limit`; optional `part`, `token_prices`, `next_before` and `total` of a page.
  An answer is the whole answer of before, the one with `totals` and `series`, or a page with `part`, `next_before` and `total`; none of them has a field of another.
  A page has exactly the list its `part` names.
  `price_list.body` is no longer required, and `credits` holds at most 200 entries instead of 100, because a page has up to 200.
- `api/market-prices.request.json`: optional `before` and `limit`.
- `api/market-prices.response.json`: optional `next_before` and `total`.

## Hub
- `GET /v1/orgs/{org}/billing?limit=` answers the figures of the organization and at most `limit` rows of each list: the newest credits, the newest days, the workgroups and people with the largest amounts and the first token prices.
  `totals` names the rows of each whole list.
  `series` carries the amounts of every day of the 30 with consumption, because the chart of the days shows its whole course.
  The operator's document `price_list.body` is left out, because it names every price; no client shows it.
- `GET /v1/orgs/{org}/billing?part=` answers one page of one list in the same order, with its `total` and `next_before`.
  The workgroups and people are ordered by their amount, as the cost monitoring orders the tasks of a person.
  A row may move between two pages: one whose amount rises above the cursor is missing until the list is read again, and one whose amount falls below it, because the oldest day left the 30 days, comes a second time.
  The pages of the token prices stay in the price list of the first page, because a stored price list never changes.
  A cursor of a price list that was never in force answers `400 request_invalid` like one of an unknown price list: one that has not begun yet, and one that a higher version with the same `valid_from` replaced.
- `GET /v1/orgs/{org}/market-prices` with `before` or `limit` answers one page in the order of before, with the total.
  `in_force` stays that of the whole list.
  Both answers read it with one rule: per resource the newest entry that has begun to the microsecond, also when two entries begin within the same millisecond.
- A total is counted in the statement of its rows, under the same condition, up to 10001: 10001 means more than 10000.

## Compatibility
- An older client works with a newer hub: it sends none of the parameters.
- The hub image contains the web client and both ship in one release: the web part merges after its hub part and needs no fallback.

## Fixtures
- `org-billing.request`: `valid/preview.json`, `valid/page.json`, `invalid/part-other.json`, `invalid/limit-over.json`.
- `org-billing.response`: `valid/preview.json`, `valid/page-credits.json`, `valid/page-days.json`, `valid/page-workgroups.json`, `valid/page-people.json`, `valid/page-token-prices.json`, `invalid/totals-over-bound.json`, `invalid/totals-without-days.json`, `invalid/totals-without-series.json`, `invalid/page-without-total.json`, `invalid/page-with-balance.json`, `invalid/part-other.json`.
  A page and its list: `invalid/page-without-its-list.json`, `invalid/page-with-another-list.json`, `invalid/page-with-two-lists.json`.
- `market-prices.request`: `valid/page.json`, `invalid/limit-zero.json`.
- `market-prices.response`: `valid/page.json`, `invalid/total-over-bound.json`.
