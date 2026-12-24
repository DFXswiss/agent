# Design acceptance of work package WM-11b: the query in the header search

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-11b ([ADR-906](../../adr/906-work-management.md) section 10, "Navigation and visual design", "Top bar", "Tokens,
light and dark", "Phone", "Accessibility"; section 6; the specification is the header search of
[06-web.md section 12.1a](../../spec/06-web.md)).
A record of its time: the pictures show the web client as pull request #2056 built it and are not kept up to date
afterwards.

**How they were made.**
By `web/e2e/header-query.spec.ts` with `DESIGN_ACCEPTANCE=<this directory>`, with Playwright (Chromium) in a work VM
against the hub test server of the end-to-end suite (a real hub with a real PostgreSQL 16 serving the built web client,
work management switched on, one worker) and the data its tests create through the hub's routes
(`web/e2e/helpers/work.ts`, `seedWork`): the topic "Payments" with the key prefix PAY and the workflow "Review flow"
with the statuses "Open", "Working", "In review" and "Done".
The device's colour scheme was set to light or dark.
Desktop: 1280 × 720 CSS px; phone: the suite's profile Pixel 7.
Each picture is the viewport of the list of topics with the header search open; the spec checks that its options are
visible before each picture is taken.
Every picture's page passed the suite's checks first: no axe violation in both themes, no layout problem, no sideways
scroll.

**File names**: `<number>-<screen>-<light|dark>-<desktop|phone>.png`.

**The pictures and what each shows (ADR-906 section 10 unless named otherwise).**

- `01-query` - the header search with the query `topic = Payments`, resolved with the organization's names: the one
  option "Find the tasks of this query on the task overview" and the status that counts one result and names Enter, in
  the listbox below the field, which floats over the page and moves nothing on it ("Top bar": "a search, which takes a key,
  a title or a query"; section 6, "Where a query is used"); on the phone the field stands in the one dialog of the
  header's search, as a sheet ("dialogs become sheets", "no page scrolls sideways").
- `02-refused` - the query `status = Doen`, which names no status of the organization: refused in the status in the
  words of the query field with the field it concerns ("This is no query: No such name (status)."), the field marked
  invalid, the refusal announced, nothing covering it, and only the title search of the same text offered - a refused
  query is never led to the query field ("moves and refusals are announced"; "contrast holds in both themes").
- `03-unmarked` - the text `topic in (Payments)`, a query in lower case without an operator or a keyword in capitals,
  which may as well be a title: the title search of the text is the first option and chosen, so Enter searches the
  titles as before the query language came to the header, and the query is the second option; the status counts two
  results and names the arrow keys, and the field is not marked invalid ("Top bar": "a search, which takes a key, a
  title or a query"; "Accessibility": every option reached by the keyboard).
