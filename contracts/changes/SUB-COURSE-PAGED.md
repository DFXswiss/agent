# SUB-COURSE-PAGED – contract changes

ADR-027 section 3 (additive), [ADR-2469](../../docs/platform/adr/2469-page-the-course-of-the-subscription-summary.md).
Owner rule ADR-1191: every request within 100 ms, also cold; the course of 200 shared subscriptions over 90 days took 120 to 189 ms cold in one answer (docs/platform/hub-call-inventory/F-PR2469.md).

## API
- `GET /v1/me/subscriptions/summary` (`api/subscriptions-summary.request.json`): the optional query parameter `cursor`, only with the course (`since`): the next page of the course, `history_page.next` of the answer before, asked with the same span, `variant` and `names`.
  A malformed cursor, or one without a course, is `400 request_invalid` with the pointer `/cursor`.
  Fixtures `valid/cursor.json` and `invalid/cursor-malformed.json` of the request.
- `api/subscriptions-summary.response.json`: with a course the answer has `history_page` `{next, counted, total, restarted}`.
  Where the step tables hold the span, the hub reads the steps of at most a page of subscriptions per request and adds their figures to the pages before (the hub computes every figure): `history` of each variant is the course of the `counted` subscriptions of the pages so far, of `total`; `next` is the cursor of the next page, null once the course is complete.
  `restarted` is true when the cursor asked for was not continued (a pass the hub no longer keeps, another span, variant or names, or the subscriptions changed) and the answer is the first page of a new pass.
  Every other part of the answer is whole in every page.
  A span the step tables do not hold is computed in one answer, with `next` null and `counted` equal to `total`.
  Fixtures `valid/history-page.json` and `invalid/history-page-without-next.json` of the response.
- A client never shows a course with `next` set as complete: the web follows `next` one page after the other, draws the course of the pages so far and names it incomplete ("x of y subscriptions"); `agent-platform subscriptions history` follows `next` to the last page and prints the course then.
  An older client without `cursor` gets the first page, whose course counts only its subscriptions and says so in `history_page`.
  The hub delivers the web client itself (`src/agent_hub/static`), so both change together.
