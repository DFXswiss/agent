# LISTS-COSTS – the lists of the cost monitoring and of the AI value overview answer a limit and pages

Additive contract change (ADR-027 section 3) without a feature switch.
A page that shows other content next to a list shows at most 10 entries of it, loads no more than these and leads with the total to the full list, which reads on page by page.
A request without one of the new parameters gets exactly the answer of before.

## Changed
- `api/org-costs.request.json`: optional `part` (`people`, `tasks` or `models`), `before` and `limit` (1 to 200).
- `api/org-costs-person.request.json`: optional `part` (`tasks` or `models`) and `limit`; `before` without `part` goes on with the tasks as before.
- `api/org-costs-value.request.json`: optional `part` (`tasks`, `people`, `models` or `subscriptions`), `before` and `limit`.
- `api/org-costs.response.json`, `api/org-costs-person.response.json` and `api/org-costs-value.response.json`: optional `part`, `next_before` and `total`.
  An answer has every field that was required before, or it is a page with the span, `part`, the rows, `next_before` and `total`, never both.
  A page has one closed form per part: the list of its part is required and no other list may stand beside it.
  `tasks` of a person holds at most 200 entries instead of 50, because a page has up to 200.

## Hub
- `limit` alone answers the figures of the span and at most `limit` rows of each list; `limits` names it for every list.
  The numbers of the whole lists are the fields that were there before: `totals.people`, `totals.tasks`, `models_count` and `subscription.subscriptions`.
  The `*_truncated` fields say that rows cannot be read, so they are left out: `part` reads the rest.
- `part` answers one page of one list in the order of its sort parameter, with `total` and `next_before`.
  It reaches every row, also beyond the 10000 people and the 1000 tasks, models and subscriptions of a whole answer.
  The rows stand under the name the whole answer gives them, for example `by_person` for the part `people`.
- The cursor holds the sort value, two further values and the ID of the last row; that of a model holds a digest of the model ID, which may be longer than a cursor.
- A share of a page is the share of the whole span, not of the page.
- The total is counted in the statement of its rows, under the same condition, up to 10001: 10001 means more than 10000.
- `part=subscriptions` is an admin's; another member gets `403 forbidden`, as from the settings.
- `people=all` or `tasks=all` together with `limit` or `part` is `400 request_invalid`.
  So is a `limit` that is no number from 1 to 200 and a `before` with a number of more than 30 digits, however long the text is.
- Every page sums the span anew: a row whose amounts or person changed between two pages moves.
  In front of the cursor it is missing until the list is read again, behind the cursor it comes a second time.
- Both overviews read their figures in one statement each and run without JIT compilation.
- The hub keeps the sums of the computed costs per UTC day (ADR-1010 section 4a, hub migration `20261226115850_cost_day`), and the three routes read whole days from them.
  With 25 sessions around the clock a span of 92 days otherwise took about 210 ms.
  Every answer is byte for byte the one summed from the hour rows; until the hub has summed the stored hours of an organization it reads the hour rows as before.
- The hub keeps the person who opened a task with it (`hub.task.opener_id`, hub migration `20261226141110_task_opener`), so the figures per person look up no event for a task without an assignee; a job enters it for the tasks stored before, and no answer changes.

## Compatibility
- An older client works with a newer hub: it sends none of the parameters.
- The hub image contains the web client and both ship in one release: the web part merges after its hub part and needs no fallback.

## Fixtures
- `org-costs.request`, `org-costs-person.request` and `org-costs-value.request`: `valid/limited.json`, `valid/part.json`, `valid/part-models.json`, `invalid/part-unknown.json`, `invalid/limit-over.json`.
- `org-costs.response`: `valid/limited.json`, `invalid/page-with-totals.json`, `invalid/page-without-total.json`, `invalid/page-total-over-bound.json`, `invalid/page-part-unknown.json`.
- `org-costs-person.response`: `invalid/page-of-people.json`, `invalid/page-with-totals.json`, `invalid/page-total-over-bound.json`.
- `org-costs-value.response`: `invalid/page-with-totals.json`, `invalid/page-without-next.json`, `invalid/page-total-over-bound.json`, `invalid/page-part-unknown.json`.
- All three responses: `invalid/page-<part>-without-rows.json` for each of their parts and `invalid/page-with-another-list.json`.
- The valid pages come with the web part: `web/tests/core/costs` reads every valid answer of the three routes with the web client's parser, which knows no page before it.
  Until then `tests/platform/hub/costs/test_lists.py` checks the hub's own pages against the contracts.
