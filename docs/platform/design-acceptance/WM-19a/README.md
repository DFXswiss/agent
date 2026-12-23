# Design acceptance of work package WM-19a: the issue types and the resolutions of an organization

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-19a ([ADR-906](../../adr/906-work-management.md) section 10, "Navigation and visual design"; sections 1 and 2; the
specification is [06-web.md section 12.1c](../../spec/06-web.md)).
A record of its time: the pictures show the web client as pull request #2180 built it and are not kept up to date
afterwards.

**How they were made.**
By `web/e2e/work-config.spec.ts` with `DESIGN_ACCEPTANCE=<this directory>`, with Playwright (Chromium) in a work VM
against the hub test server of the end-to-end suite (a real hub with a real PostgreSQL 16 serving the built web client,
work management switched on, one worker) and the data its tests create through the hub's routes: eleven live own types
`Type 01` to `Type 11` and the archived `Old type`, and the resolutions "Fixed", "Won’t do", "Duplicate" and the
archived "Obsolete".
The device's colour scheme was set to light or dark.
Desktop: 1280 × 720 CSS px; phone: the suite's profile Pixel 7.
The spec checks the state each picture shows before it is taken (the list read, the dialog open with its fields
filled, the archived rows shown).
Every picture's page passed the suite's checks first: no axe violation in both themes, no layout problem, no sideways
scroll; the four pages also passed the calm-page check (C2, C3, C7, C8, C9, C12).

**File names**: `<number>-<screen>-<light|dark>-<desktop|phone>.png`.

**The pictures and what each shows (ADR-906 section 10 unless named otherwise).**

- `01-issue-types` - the page of the issue types in the category "Organization", beside "Task handling" in its page
  bar ("Sidebar": "the organization's configuration (workflows, issue types, automation) get their pages in the same
  tree"): the five built-in types with their icons and levels, then the first ten live own types by name, each with its
  icon in its colour, its level and colour in words and the row's menu, and "New type" for an admin ("Lozenges, icons,
  avatars"; "Calm pages": a bounded beginning, the full list on its own page; section 2, "Types").
- `02-type-dialog` - "New issue type" in the one dialog of the client, a sheet on the phone ("dialogs become sheets"):
  the name, the level (set once), the sixteen icon codes as a choice that writes nothing until "Save", the chosen one
  framed, and the colour ("Accessibility": every control named, the focus in the dialog; section 2, "an icon: one code
  of a closed list of icon codes").
- `03-type-edit` - "Edit Spike": the level of a stored type said as fixed, another icon chosen; on the phone the end of
  the sheet with the colour, "Cancel" and "Save" (section 2, "An own type's level is set once"; "Archived, not
  deleted": no delete is offered).
- `04-issue-types-all` - the full list of the own types in the sub-page shell with its search, the number of entries and
  the order, the two archived types marked "Archived" with their menu, which restores them ("One place per view";
  "Calm pages"; section 2, "Archived, not deleted").
- `05-resolutions` - the page of the resolutions: the sentence of the built-in resolution, the live resolutions in the
  hub's order with their places, the way to the archived one and "New resolution" (section 1, "Resolutions are one list
  of the organization that every workflow offers"; "every list has an empty state that says what to do next", here the
  list itself).
- `06-resolution-dialog` - "New resolution" with its name, the focus in the field, in the centred dialog and as a sheet
  on the phone ("Phone"; "Accessibility").
- `07-resolutions-all` - the full list of the resolutions after "Fixed" was moved one step down and "Duplicate"
  archived: the live ones in the hub's new order, the archived ones after them without a place ("Calm pages"; section
  1, "Archived, not deleted"; "Tokens, light and dark").
