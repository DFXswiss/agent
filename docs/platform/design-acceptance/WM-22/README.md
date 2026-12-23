# Design acceptance of work package WM-22: the timeline of a topic, and the dates of a task

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-22 ([ADR-906](../../adr/906-work-management.md) section 5, "Start date, due date and the timeline", and section 10,
"Navigation and visual design": "Drag and drop shows nothing the hub has not answered", "Tokens, light and dark",
"Phone", "Accessibility", "Calm pages without an allow-list entry", "One place per view"; the specification is
[06-web.md section 12.1b](../../spec/06-web.md#121b-the-timeline-and-the-dates-of-a-task-wm-22-adr-906-5-10)).
A record of its time: the pictures show the web client as pull request #2179 built it and are not kept up to date
afterwards.

**How they were made.**
By `web/e2e/timeline.spec.ts` with `DESIGN_ACCEPTANCE=<this directory>`, with Playwright (Chromium, one worker) in a
work VM against the hub test server of the end-to-end suite (`scripts/hub_test_server.py`: a real hub with a real
PostgreSQL 16, work management switched on) and the web client built by the suite, with the data its tests create
through the hub's routes (`web/e2e/helpers/work.ts`, `seedTimeline`: five epics of the topic "Payments" with dates from
the day of the run - "Payments revamp" with its story, "Checkout redesign" blocked late by it, "Fraud checks" whose span
comes from its story, "Legacy cleanup" overdue, "Reporting" without dates).
The dates in the pictures are those of the run (the reader's day was 2026-12-23).
The device's colour scheme was set to light or dark.
Desktop: 1280 × 720 CSS px; phone: the suite's profile Pixel 7.
Each picture is the viewport with the named part in it; every picture is taken after the test asserted the state it
shows.

**File names**: `<number>-<screen>-<light|dark>-<desktop|phone>.png`.

**The pictures and what each shows (ADR-906 section 10 unless named otherwise).**

- `01-timeline-month` - the timeline of the topic as the view of its shell (the sidebar's topic with its views on the
  desktop, the topic's page bar on a phone): the hub's three figures, the zoom and the period "Earlier", "Today",
  "Later" with the period in words, the axis with today's mark, the epics by rank with their dates in words and their
  bars, the progress of an epic's children, a span from the children dashed, the overdue epic before the period, an epic
  without dates without a bar, and the late `blocks` link as an arrow in the colour of a danger, said as "Late
  dependency" (section 5: "a view of a topic computed by the hub", "Dependencies are the `blocks` links ... drawn as
  arrows"; "Calm pages": the first ten); on a phone the bars stand below the names and each row says its dependencies
  in words instead of an arrow ("Phone": no page scrolls sideways).
- `02-timeline-week` - the same day in the week view: a bar beyond the period without the handle of its end, epics that
  start later said so (section 5: "zooms by week, month and quarter and pages through time instead of scrolling
  sideways (C12)").
- `03-timeline-quarter` - the quarter view, the marks named by their months (section 5, C12).
- `04-timeline-children` - an epic's children opened on request, below it, with their own bars and progress (section
  5: "its epics in rank order with their children"; C6: closed until asked).
- `05-timeline-all` - the full list on its sub-page: every epic with its dates in words and the overdue state, the
  search and the order, the way back ("Calm pages without an allow-list entry", C3, C4; "One place per view").
- `06-move-pending` - a bar moved by keyboard a week later: the bar at its drop place with the pending mark until the
  hub answered, the focus on the handle (section 5: "Editing on the timeline ... by dragging a bar or its end, and by
  the keyboard"; "Drag and drop shows nothing the hub has not answered").
- `07-move-refused` - the due date moved before the start: the hub refused it, the bar stands at its old place and the
  refusal is said in words with "Dismiss", the focus on the handle (section 5: "the start is never after the due
  date"; "moves and refusals are announced").
- `08-task-dates` - the section "Dates" of the task page's detail column: the two dates in words, the hub's overdue
  state for the reader's day and "Change dates" (section 5: "Whether a task is overdue is a state the hub answers for
  the reader's day"; "The task page").
- `09-task-dates-form` - "Change dates": two date fields in the look of the time section, the start after the due date
  said before anything is sent, "Save" waiting (section 5).
- `10-create-dates` - "Create" with the start and the due date of the new epic, the order the hub would refuse said
  and "Capture task" waiting ("Create from everywhere").
