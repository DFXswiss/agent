# Design acceptance of work package WM-25a: the ranges of the task table by the hub

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-25a ([ADR-906](../../adr/906-work-management.md) section 6, invariant 7; section 10, "Tokens, light and dark",
"Phone", "Accessibility"; the specification is the task table of [06-web.md section 5.1a](../../spec/06-web.md)).
A record of its time: the pictures show the web client as pull request #2181 built it and are not kept up to date
afterwards.

**How they were made.**
By `web/e2e/hub-table.spec.ts` with `DESIGN_ACCEPTANCE=<this directory>`, with Playwright (Chromium) in a work VM
against the hub test server of the end-to-end suite (a real hub with a real PostgreSQL 16 serving the built web client,
work management switched on, one worker) and the data its test creates through the hub's routes: five captured tasks
`Task 1` to `Task 5` with the numbers 1 to 5.
The device's colour scheme was set to light or dark.
Desktop: 1280 × 720 CSS px; phone: the suite's profile Pixel 7.
Each picture is the viewport of the task overview in the mode "Table", scrolled to the table's header and sideways to
the filter it is about; the spec checks the request the list sent and the rows the hub answered before each picture is
taken.
Every picture's page passed the suite's checks first: no axe violation in both themes, no layout problem, no sideways
scroll of the page.

**File names**: `<number>-<screen>-<light|dark>-<desktop|phone>.png`.

**The pictures and what each shows (ADR-906 section 10 unless named otherwise).**

- `01-number-range-by-the-hub` - the range 2 to 4 of the number: the list asked the hub with the condition
  `number >= 2 AND number <= 4` in its own order of the latest activity, and the table shows the three rows the hub
  answered, sorted by the number in the browser, and "Tasks loaded: 3" (section 6, invariant 7: a range over a value the
  hub holds is the hub's); the filter row keeps the bounds as typed, and on the phone the table scrolls inside its own
  frame while the page does not ("no page scrolls sideways").
- `02-reversed-range-of-days-marked` - a range of the last activity from today up to 2000-01-01: the upper bound is
  below the lower one, so the field says "The lower bound is above the upper one; the filter is not applied." and the
  table shows every task - a range with a problem narrows nothing at the hub either; the text stands under its field in
  the error colour of both themes ("contrast holds in both themes"; "Accessibility": the problem said in words, not by
  colour alone).
