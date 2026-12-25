# SUB-COURSE-PREPARED – contract changes

ADR-027 section 3 (additive), [ADR-2721](../../docs/platform/adr/2721-read-the-course-from-prepared-rows-only.md).
Owner rule ADR-1191: every request within 100 ms; the course of the subscriptions is read from prepared rows only, never computed from the stored samples in the request.

## API
- `GET /v1/me/subscriptions/summary` (`api/subscriptions-summary.request.json`): `since`, `until` and `step` keep their form and bounds.
  The hub keeps the course in steps of 300, 1800, 7200 and 21600 seconds.
  A span on that grid (every one of the web and the agent tool) is answered as asked; every other one on the longest kept step that is no longer than the one asked for and still holds the start, its ends rounded outwards to that step, and `history` names the `since`, `until` and `step` it holds.
  When no such step holds the start, the hub answers on the shortest longer step that does, and when none does, on the longest kept one.
  Before, such a span was computed from the samples.
- `api/subscriptions-summary.response.json`: `history_page` has `prepared`, false while the hub still prepares the course of measurements stored before this version, so that a step may miss its value; an older hub sends none, and its course misses none.
  Every course comes in pages now (`next`), whatever its span.
  Fixtures `valid/history-page.json` (`prepared` false) and `valid/fixed-readings.json` (true) of the response.
- A client never shows a course with `prepared` false as complete: the web names it, `agent-platform subscriptions history` adds `note`, and the card "Model availability" draws no trend from it.
