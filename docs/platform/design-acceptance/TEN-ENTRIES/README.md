# Design acceptance of TEN-ENTRIES: a list page and a preview

The pictures of the shared list page and of the shared preview of a list, as pull request #2819 built them.
A record of its time: the pictures are not kept up to date afterwards.

**How they were made.**
With Playwright (Chromium) in a work VM: the components `FullListPage`, `Overview`, `ResponsiveTable` and `WindowedList` of the web client with the client's own stylesheet, on a page made only for the pictures.
The entries are simulated data ("Entry 1", "Entry 2", …) that a function of that page handed out in pages.
It is not the app against a hub: no screen of the app, no shell and no answer of the Agent API is in the pictures.
They were made at 390, 820 and 1470 CSS px, each light and dark, before the pull request's change of the Tab key at the end of a list, which alters nothing these pictures show.

**File names.**
`<number>-<list|preview>-<width>-<light|dark>.png`.

- Pictures: `01-list`
  - Screen: a list page scrolled down several hundred entries
  - What it shows: no control for further entries, which came while scrolling; "Jump to the newest" stays in view
- Pictures: `02-preview`
  - Screen: two previews on a landing page, one as a list and one as a table
  - What it shows: 10 entries each, then one link to the page of the list: "Show all 137" with a known total, "Show all" while the total is unknown

## The list page

| Width | Light | Dark |
|---|---|---|
| 390 px | ![List page, 390 px, light](01-list-390-light.png) | ![List page, 390 px, dark](01-list-390-dark.png) |
| 820 px | ![List page, 820 px, light](01-list-820-light.png) | ![List page, 820 px, dark](01-list-820-dark.png) |
| 1470 px | ![List page, 1470 px, light](01-list-1470-light.png) | ![List page, 1470 px, dark](01-list-1470-dark.png) |

## The preview

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Preview, 390 px, light](02-preview-390-light.png) | ![Preview, 390 px, dark](02-preview-390-dark.png) |
| 820 px | ![Preview, 820 px, light](02-preview-820-light.png) | ![Preview, 820 px, dark](02-preview-820-dark.png) |
| 1470 px | ![Preview, 1470 px, light](02-preview-1470-light.png) | ![Preview, 1470 px, dark](02-preview-1470-dark.png) |
