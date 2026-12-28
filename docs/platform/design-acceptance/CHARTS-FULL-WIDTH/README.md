# Design acceptance of CHARTS-FULL-WIDTH: every chart in the full width, one below the other

The pictures of the platform overview and of a monitoring entity's charts before and after pull request #3758, which carries out the owner's order of 2026-12-28 (every chart fills the full width of the content area it stands in, two charts never stand side by side; ADR-3757).
A record of its time: the pictures show the web client as pull request #3758 built it and are not kept up to date afterwards.

**How they were made.**
With Playwright (Chromium) in a work VM, against the real screens of the web client rendered over the org world of its unit tests (`web/tests/core/org/world.ts`, `web/tests/ui/org-world.tsx`), in a frame with the grid of the app shell (`web/src/ui/shell/layout.tsx`: the sidebar from `md`, the header row, the content column) but without its navigation and header content.
The answers of `GET /v1/platform/fleet`, `GET /v1/platform/fleet/series`, `GET /v1/monitoring/overview` and `GET /v1/monitoring/series` are made-up data in the form of the contracts: three online devices, a day of 5-minute steps of the platform, and an hour of 15-second samples of an unassigned session.
The pictures "before" are the same tree with only the two containers of the charts set back to their former classes (`grid min-w-0 gap-2 lg:grid-cols-2` in `FleetCharts.tsx`, `grid grid-cols-1 gap-4 lg:grid-cols-2` in `EntityCharts.tsx`).
Light theme, 900 CSS px viewport height, each picture the whole page from its top.

**File names.**
`<number>-<screen>-<before|after>-<width>-light.png`.

- `01-fleet`: the landing page `/platform/fleet` with its two charts open at load (platform load, work carried).
  Before, from `lg` (1101 px), the two charts stood side by side; after, they stand one below the other in the full width of the page at every width.
- `02-monitoring-entity`: the page `/o/:org/monitoring/unassigned` with the charts of one session opened (CPU, memory, workspace, network).
  Before, from `lg`, the charts stood two by two; after, one below the other in the full width of the row.

Widths: before 1280 and 2560 px; after 390, 860, 861 (the first width of `md`), 1280, 1920 and 2560 px.

**What was measured.**
At every width after the change: no two charts overlap, no two charts share a line, the page does not scroll sideways, and every chart is exactly as wide as its container.

| Width | Fleet: container / each chart (px) | Entity: container / each chart (px) |
| ----- | ---------------------------------- | ----------------------------------- |
| 390   | 334 / 334                          | 340 / 340                           |
| 860   | 804 / 804                          | 810 / 810                           |
| 861   | 717 / 717                          | 723 / 723                           |
| 1280  | 952 / 952                          | 958 / 958                           |
| 1920  | 1592 / 1592                        | 1598 / 1598                         |
| 2560  | 2232 / 2232                        | 2238 / 2238                         |

At 390 px the charts of an entity were 440 px wide in a row of 340 px before this pull request and ran past its right edge: the panel below the button "Charts" (`web/src/ui/screens/monitoring/rows.tsx`), a flex item without `min-w-0`, took the width of the range switch (`w-max`).
It has `min-w-0` since, the range switch wraps, and every chart fits the row.

The block of the fleet charts grows from one chart's height (154 px from `md`) to two charts and their gap (154 + 8 + 154 = 316 px), so the page with its charts open is 162 px taller from `lg` (calm-page rule C2 is measured by the volume gate, `web/e2e/volume/platform-fleet.spec.ts`).
