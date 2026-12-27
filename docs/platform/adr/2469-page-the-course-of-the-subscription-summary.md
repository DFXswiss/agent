# ADR-2469: Page the course of the subscription summary

Status: Accepted (2026-12-24), the orchestrator's decision of 2026-12-24 for part 3 of the subscription step table, reversible by the owner.
Applies the paging of option 2 of ADR-2200 (Accepted 2026-12-24, option 2; #2200) to the course of `GET /v1/me/subscriptions/summary` alone; builds on the step table of #2448 and its backfill of #2458; amends nothing else of ADR-2200.
Amended by [ADR-2721](2721-read-the-course-from-prepared-rows-only.md) (2026-12-24): points 3 and 4, every span is read from prepared rows and comes in pages, and `history_page` has `prepared`.
Amended by ADR-2721 point 10 (2026-12-27): points 2, 3 and 6, the hub makes the whole course outside the request and one answer holds it, so there are no passes and no cursors; the page size of point 5 stays the hub's own slice of reading.

- [KONZEPT](../KONZEPT.md): [E-87](../KONZEPT.md#e-87), [E-30](../KONZEPT.md#e-30), [E-04](../KONZEPT.md#e-04)
- Deviates from DESIGN.md: no
- Summary: The course of the summary comes in pages of `coursepages.PAGE` subscriptions with an opaque cursor (`history_page`: `next`, `counted`, `total`, `restarted`); each page's answer holds the course of every subscription of the pages so far, summed by the hub, and the last page's course is exactly the course of one answer.
  The clients read the pages one after the other, show what they have and name it incomplete until the last page; no subscription is left out.

(Numbered after its pull request, `adr/README.md`.)

## Context

The course of the summary reads its points from the step table (`hub.subscription_step`, `hub.operator_step`, #2448) once the backfill is done (#2458).
With 200 shared subscriptions over 90 days a single answer read every step of every subscription: cold, the request took 120-189 ms and its statement `RECORD_ROWS` 81-119 ms, with 80 subscriptions one request took 104 ms (F-PR2469, V11).
The owner's rule: every request of the Agent API and every statement within 100 ms, each one; a raised limit, a timeout or an error response never excuses an overrun.
The owner's rule of the summary: the page and the agent tool show the figures as the hub sends them and compute none.

ADR-2200 (Accepted 2026-12-24, option 2) chooses, for large answers of the Agent API, paging with an opaque cursor, `next` and `restarted`, and a page size of 100.
Its sections 2.1 and 2.5 page the course of the summary from the step table of #2448, and its section 2.4 leaves the course's page size to this pull request, where it is measured and set (`coursepages.PAGE`, point 5).

## Decision

1. The orchestrator's decision of 2026-12-24: the course is paged as ADR-2200 option 2 defines it - an opaque cursor, the field `next`, a restart when the cursor no longer fits - and keeps the step table of #2448 and every point; no second format is prepared.
2. A page is a slice of `coursepages.PAGE` of the countable subscriptions in the order of the rows (`subscription_rows`).
   The hub reads only that slice's steps and files, and adds them to the running sums and counts of each line and step of the pass (`stepcourse.Sums`, `stepcourse.Running`, which mirrors the interpreter's `sum`).
   So every answer holds the course of the pages so far, and the last one's is bit for bit the course of one answer (the property test).
3. The pass lives in the hub's memory (exactly one hub process per database), keyed by the random part of the cursor, at most `coursepages.PASSES` passes, each `coursepages.KEPT_SECONDS` after its last page.
   It fixes the time of the course (its grid and probes) at its first page.
   A span asked for without `until` ends at that time on every page of the pass (#2897), so its pages come to an end while the clock moves on.
   A cursor sent with another `since` or `step` does not keep that end: its new pass ends at the time of its own first page.
   The limits of the span are checked against that end as well (#2958): a pass of the longest span or the most steps goes on after its first page.
   A pass restarts at page one (`restarted` true) for an unknown or expired cursor, another user, another span, variant or names, rows that changed since the first page (a subscription added or removed, another category, provider or name), or a cursor used twice; the answer then is page one of a new pass, never an error.
4. `history_page` is a top-level field of the answer, so the course objects keep their form; without a span the answer has none.
   Before the backfill is done the course comes in pages as well, with `prepared` false (ADR-2721; before, it was one page of every subscription computed from the samples).
5. The page size is set by the cold measurement at the hub (F-PR2469, V11): 10 subscriptions, `coursepages.PAGE`.
   Of 10, 20 and 40 a page, measured cold for 200 shared subscriptions over 90 days, 10 had the lowest median and 99th percentile of a page request, and its read of the course took at most 43 to 47 ms; no size kept every cold request at about 70 ms, since the rest of a request is the part every request reads, the same for every size.
   Cold page requests over 100 ms remain at page size 10 (4 of 336 in the timing test's cold rounds); ADR-2721 repairs them.
6. The web reads the pages one after the other, draws each page's course and names it incomplete (`subscriptions.history.incomplete`, `data-complete="false"`) until the last one; a complete course of the same range stays shown until the new one is complete; the card "Model availability" draws the past only from a complete course.
   `agent-platform subscriptions history` follows the pages and prints only the last one; more than `subsummary.RESTARTS` restarts in a row is `hub_refused` (`course_changing`).
   The Agent frontend reads only the Agent API.

## Consequences

- No subscription is capped or dropped: every subscription is reachable through the pages, and a client never shows a part of the course as all of it.
- A course of many subscriptions takes several requests, each bound by the 100 ms of ADR-1191 on its own; the total time grows with the number of pages.
- A hub restart between two pages ends the pass: the next page restarts.
- ADR-2200 is Accepted with option 2 (2026-12-24): its sections 2.1 and 2.5 page the course from the step table as point 1 does, and section 2.4 names this decision as the place of the course's page size (point 5).
