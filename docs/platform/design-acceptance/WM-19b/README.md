# Design acceptance of work package WM-19b: the settings of a topic

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-19b ([ADR-906](../../adr/906-work-management.md) section 10, "Navigation and visual design"; sections 1 and 2; the
specification is [06-web.md section 12.1e](../../spec/06-web.md)).
A record of its time: the pictures show the web client as pull request #2182 built it and are not kept up to date
afterwards.

**How they were made.**
By `web/e2e/topic-settings.spec.ts` with `DESIGN_ACCEPTANCE=<this directory>`, with Playwright (Chromium) in a work VM
against the hub test server of the end-to-end suite (a real hub with a real PostgreSQL 16 serving the built web client,
work management switched on, one worker) and the data its tests create through the hub's routes: the topic `Payments`
that uses the own workflow `Delivery` (four statuses, one transition), seven live own types `Type 01` to `Type 07` and,
before the third picture, the own type `Chore`.
The device's colour scheme was set to light or dark.
Desktop: 1280 × 720 CSS px; phone: the suite's profile Pixel 7.
The spec checks the state each picture shows before it is taken (the settings read, the dialog open with its field
filled, the type hidden and moved, the full list read).
Every picture's page passed the suite's checks first: no axe violation in both themes, no layout problem, no sideways
scroll; the view and the full list also passed the calm-page check (C2, C3, C7, C8, C9, C12).

**File names**: `<number>-<screen>-<light|dark>-<desktop|phone>.png`.

**The pictures and what each shows (ADR-906 section 10 unless named otherwise).**

- `01-topic-settings` - the view "Settings" of the topic, the last view of its page bar after "Summary" and "Timeline"
  and marked in the sidebar's tree of the topic ("Topic views"; "Sidebar"): the workflow the topic uses by its name with
  the hub's numbers, the key with "no prefix yet" and the numbers not started, "Set a prefix" for an admin, and the
  types the topic offers - the default list said in a sentence, the five built-in types with their icons first (section
  2, "Types"; "Calm pages": a bounded beginning of ten rows, the rest on the full list).
- `02-key-dialog` - "Key prefix" in the one dialog of the client, centred on the desktop and a sheet on the phone
  ("dialogs become sheets"): the field with the typed prefix, shown in capitals, its rule as a hint, "Cancel" and "Save"
  ("Accessibility": the control named, the focus in the field; section 2, "Keys").
- `03-add-type` - after `Type 05` was hidden and "Epic" moved one step down: the topic's own list said in a sentence,
  `Type 05` marked "Hidden", the prefix `PAY` beside the topic in the sidebar, and "Add a type" with the one type the
  list does not name yet, `Chore` ("Lozenges, icons, avatars"; section 2, "a topic offers a subset of the types, in its
  order").
- `04-topic-types-all` - the full list of the topic's types in the sub-page shell with its search, the number of entries,
  the order of the topic and "Back to the settings", each row with its menu ("One place per view"; "Calm pages"; "Tokens,
  light and dark").
