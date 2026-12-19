# SUB-COURSE – contract changes

ADR-027 section 3 (additive, the fix of a defect).
Priority 1 owner rule (CONTRIBUTING.md, "Every hub call within 100 ms", ADR-1191): `GET /v1/me/subscriptions/summary` computed the course of the chart "net free" inside the request; at 200 subscriptions over 90 days its read of the samples took 275 to 303 ms and the computation 0.45 to 0.53 s (violation V11 of `docs/platform/hub-call-inventory.md`).
ADR-091 section 3c as amended 2026-12-19: the job `subscriptions.courses` computes the course outside the request and stores it; the route gives the stored course with its status.

## API
- `GET /v1/me/subscriptions/summary` (`api/subscriptions-summary.request.json`): the optional query parameter `range`, one of `1h`, `5h`, `24h`, `7d`, `30d` and `90d` (the ranges of the page's chart, `agent_hub.subscriptions.course.RANGES`).
  The answer's `history` of each variant is the course the hub stored for that range: its window ends with the step that held the time it was computed at and starts with the lead step before the range (`leadRange` of the web).
  Another value is `400 request_invalid` with the pointer `/range`.
  Fixtures `valid/range.json` and `invalid/range-unknown.json` of the request.
- `since`, `until` and `step` stay for clients of an older release: they name the range of the same step and the same length, with or without its lead step, and the answer is that range's stored course; another span is `400 request_invalid` at `/step`, and `range` together with them at `/range`.
  While no course of that range is stored, such a request gets in `history` the steps of the window without a line (`x` and `lines: []`), never null: the agent tool of an older release refused an answer without a course.
- `ahead` comes with `range` (or with such a span), as before with the span.
- `api/subscriptions-summary.response.json`: the optional `course {range, as_of, current, failed}`, once for both variants: `as_of` the time of the stored course (null:
  none stored yet, and `history` is null), `current` whether it is the course of the window that holds the hub's now and of the rows of this answer (without a newer reading a course stays current up to the end of the step that holds now:
  5 minutes for 1, 5 and 24 hours, up to 6 hours for 90 days), `failed` whether the computation of a newer one failed since the last one was stored (the hub tries again after a wait of 1 minute, doubling with each failure, at most an hour).
  The route writes nothing for the course: the job keeps every range of each user with a read of the page in the last 15 minutes (the read log's rows), so a missing course follows within one pass of the job (10 seconds) and a later read gives it; the page reads again after 15 seconds while it has none.
  With the keys of the names a token file folded into a record leaves the course and the record takes its measurements, as the list folds it; the hub builds that course from the stored figures per row and never stores the keys.
  `course` is null without a range; an older hub sends none.
  Fixture `invalid/course-without-current.json` of the response; `valid/fixed-readings.json` is written again by the hub's test (the course of the range `1h`, with its status).
- The web client and the agent tool (`subscriptions history`) ask with `range` and show the stored course with its time; the tool leaves out the lead step, as before its window.
  The hub delivers the web client itself (`src/agent_hub/static`), so both change together; an agent tool of an older release asks with its span and gets the stored course of its range.
