# Design acceptance of work package WM-19d: the boards of a topic in its settings

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-19d ([ADR-906](../../adr/906-work-management.md) section 10, "Navigation and visual design"; sections 3 and 4; the
specification is [06-web.md section 12.1f](../../spec/06-web.md)).
A record of its time: the pictures show the web client as pull request #2551 built it and are not kept up to date
afterwards.

**How they were made.**
By the test "the boards of a topic" of `web/e2e/topic-settings.spec.ts` with `DESIGN_ACCEPTANCE=<this directory>`, with
Playwright (Chromium) in a work VM against the hub test server of the end-to-end suite (a real hub with a real
PostgreSQL 16 serving the built web client, work management switched on, one worker) and the data its tests create
through the hub's routes: the topic `Payments` that uses the own workflow `Delivery` (statuses `Backlog`, `Doing`,
`Review`, `Shipped`), then the board `Delivery board` added in the section, and a second board stored by the same admin
through the hub's route without a sealed name.
The device's colour scheme was set to light or dark.
Desktop: 1280 × 720 CSS px; phone: the suite's profile Pixel 7.
The spec checks the state each picture shows before it is taken.
Every picture's page passed the suite's checks first: no axe violation in both themes, no layout problem, no sideways
scroll; the view with its two boards also passed the calm-page check (C2, C3, C7, C8, C9, C12).

**File names**: `<number>-<screen>-<light|dark>-<desktop|phone>.png`; the numbers follow those of WM-19b, whose view
holds the section.

**The pictures and what each shows (ADR-906 section 10 unless named otherwise).**

- `05-boards-default` - the section "Boards" below the types of the view "Settings" ("One place per view": a section of
  the view, no address of its own) while the topic has no board of its own: the computed default board named by the
  client, its mode, unit and swimlanes in words, the sentence that a board of its own replaces it, "Add a board" and the
  sentence that the archive and the change of a Scrum board to Kanban stay with the agent tool (section 3, "the computed
  default board"; "Calm pages": no figure the hub does not answer).
- `06-board-new` - "New board" in the one dialog of the client, centred on the desktop and a sheet on the phone
  ("dialogs become sheets"): the name typed, Scrum chosen, counted in points (section 4, "the unit a board counts in"),
  and the sentence that the board starts with one column per status ("Accessibility": every control named by its
  label).
- `07-boards` - the section with two live boards in the hub's order and the hub's numbers of live and archived boards:
  `Delivery board` by its sealed name, and a board without a name, said in muted words of its own and never as a name
  ("Lozenges, icons, avatars": the row's menu; invariant 16: the hub holds no name).
- `08-board-settings` - "Name and mode" of the Scrum board: the name, Kanban not offered with its sentence why, the
  swimlanes changed to "by epic" (section 3, "swimlanes"; the change to Kanban settles sprints, hub-call inventory
  `V40`).
- `09-board-conflict` - the same dialog after another writer changed the board (a limit of a column) since the section
  read it: the hub refused the change for its version, and the dialog says calmly that nothing was saved, with "Reload"
  ("Calm pages": no overwrite, no error page).
- `10-board-columns` - "Columns": the board's four columns in their order, each with its name, limit, up, down and
  remove, the first renamed and the second limited, "Add a column", and the column each status stands in, named by the
  workflow's sealed names (section 3, "columns, status map, WIP limits").
- `11-board-filters` - "Quick filters": two filters, each a name, a query of the query language and "Pinned" (section 3,
  "quick filters"; section 6, the query language).
- `12-filter-refused` - the same dialog after "Save": the second filter is refused in words because it names an order,
  which the board does not take; nothing was sealed.
- `13-board-unnamed` - "Quick filters" of the board without a name: the sentence to name it first, because its column
  names and quick filters are kept with its name, and no "Save" (section 3, the sealed `board.profile`).

**Not pictured: a board whose name this browser cannot open.**
The end-to-end suite cannot make such a board today: the hub signs every answer, so the spec cannot change an event on
its way in (the client refuses the changed answer as a whole), and the hub takes an event only in the current epoch of
its scope (or the one before for ten minutes after a change of the key), so a name this browser cannot open needs a second member and a change of the organization's key after which
this browser holds no key of the name's epoch - a flow the suite has no helper for.
The state is shown and tested in the web client's tests instead (`web/tests/ui/work/topic-boards.test.tsx`, "keeps the
name, column names and quick filters of a board whose profile this browser cannot open": the row's words "Name not
readable here", the name field disabled with its sentence, the row's settings still saved, no quick filters offered).
