# ADR-3670: Every chart spans its card

Status: Accepted (2026-12-28), on the owner's order of that day.
It amends [ADR-1189](1189-start-page-net-free.md) §11: the small drawing beside a label below 861 px and its switch `fullSpark` are gone, and the drawing across the card is the one form of every chart below 861 px.
It amends [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) §8 and [ADR-3035](3035-the-fleet-page-shows-one-state-and-one-load-figure.md) point 4 for the drawing of their charts on a phone.

- [KONZEPT](../KONZEPT.md): none
- Deviates from DESIGN.md: no
- Summary: Below 861 px every chart is an SVG drawing across the content width of its card, 128 px high (64 px on a compact card), with its value range above and its time range below, both naming the real ends of the scale.
  `web/tests/ui/charts-span-their-card.test.ts` fails on a chart drawn past the shared charts.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Below the wide breakpoint (861 px) the shared `Chart` drew a sparkline instead of the uPlot chart.
  Most of its users got the small form: a drawing of 8 rem by 2 rem beside the names and their values, about a third of a phone's width.
  Only the charts of the subscriptions page asked for a drawing across the card with the switch `fullSpark`.
- The history of the open pull requests on the page Pull Requests was such a small drawing on a phone and on a tablet below 861 px.
  It showed neither the range of its values nor the span of its time, so the drawing could not be read.
- The owner ordered on 2026-12-28 that the history be drawn as a real chart below the wide breakpoint, and that the same hold for every chart of the app as a rule with a check that enforces it.
- Two places held a chart narrower than its card below 861 px: the memory and CPU timeline of a job in a chat card (a flex column that shrank to its content) and in the CI checks of a task (a cell of a card table that shared its line with other cells).
- From 861 px the CI checks are a table, and the timeline opened in the auto-width cell "Log", whose charts shrank towards their least width of about 200 px.

## Decision

1. Every chart of a time series in `web/src` is drawn with the shared `Chart` (`web/src/ui/charts`) or the line chart `LineChart` (`web/src/ui/calm`).
   No other file imports uPlot, the sparkline or the uPlot chart, and no other file draws a time series with its own SVG path, polyline or canvas.
2. At every viewport width a chart spans the content width of its card or container, at a height that makes its course readable.
   A small drawing beside a label is never the only drawing of a chart that has a card of its own.
   From 861 px the shared chart stays the uPlot chart of [06-web.md](../spec/06-web.md) §9.1.
3. Below 861 px it is an SVG drawing across the content width of its card, 128 px high, and 64 px in a compact card (point 8).
   This is the only form of the drawing; the small form and its switch `fullSpark` are removed.
4. A row above the drawing names its value range from 0 to the top of the scale, written as the value axis of the wide chart writes it (`formatAxis`, else `format` where `formatAxis` gives no text), with a unit both ends share written once at the end (`0–100 %`).
   A row below the drawing names the start of the time axis at the left and its end at the right, written as the ticks of the wide chart's time axis (`formatTick`); an axis longer than 12 hours names the date of both ends, so a day back from now never reads as a time running backwards.
   An axis shorter than 5 minutes, such as the timeline of a short job, names the seconds (`13:05:05 – 13:05:55`), on the narrow and on the wide chart, so its two ends never read alike; from 5 minutes on, the wide chart's axis names hours and minutes as before.
5. The rows name the real ends of the scale.
   The top is the fixed top of the chart (`yMax`), else its largest value, else the highest stack of a bar chart.
   The time axis is the one the wide chart computes (`xRange`): the axis shared with the chart above it, else the span of the preview, else up to the end of the last bar, else from the first to the last point.
6. Every point stands at its time on that axis, so two charts that share an axis begin and end at the same x even with uneven points.
   An axis of length 0 puts its point in the middle and names its one time once.
7. Hairlines mark the top and 0; there is no gutter at the left, so the drawing takes the whole width.
   A point without a neighbour is a dot, bars, the preview, its dashes, the "now" line and the colours of the theme stay as they were.
8. The names of the series with their newest values stand below the drawing, each beside its colour.
   A compact card (the platform overview) draws its chart 64 px high and names the newest value of its line at the right of the value-range row; the name of the line repeats the card's title and stays in the drawing's name for a screen reader.
   Where range and value do not fit one line (German at 360 px before the unit was written once), the value wraps below the range and is never cut off.
   Below 861 px its rows stand directly against the drawing and it keeps 8 px of room above and below, so the platform overview stays within C2 on a phone (see Measurement).
9. A screen reader hears the chart once: the drawing's name holds the names with their values, the value range and the time range, and the visible rows are hidden from it.
   The rows carry the test IDs `monitoring.chart.scale.values` and `monitoring.chart.scale.times`.
10. Below 861 px (`md`) a place narrower than its card gives the chart the width of the card.
    The memory panel of a job stretches across its card, and the cell of the CI checks that opens the timeline takes a line of its own (`line` of `ResponsiveTable`).
    From 861 px a chart in a cell of a table spans its cell, and the cell is wide enough to read the course: the open timeline of the CI checks keeps a least width of 18 rem (288 px) in its cell (`inCell` of `OpenJobMemory`), and the page does not scroll sideways (C12).
    24 rem made the German table scroll sideways at 861 px, and 20 rem broke the name of a check inside a word; 18 rem keeps every word whole in English and German and leaves the plot about 180 px with three times on its axis.
    A cell that fills the row (`fill`) was refused: with `[overflow-wrap:anywhere]` it squeezed the name of the check to 69 px even at 1280 px.
11. The rule is binding (CONTRIBUTING.md "Every chart spans its card"); a new chart that breaks it is a `merge_blocker` with harm `rule` (REVIEW.md "Every chart spans its card").
    `web/tests/ui/charts-span-their-card.test.ts` scans the text of `web/src` and fails on:
    - uPlot, the sparkline or the uPlot chart imported outside `web/src/ui/charts`, also lazily and with `.tsx` at the end of the path;
    - another chart library anywhere (recharts, Chart.js, d3, visx, nivo, ECharts, ApexCharts, Highcharts, Plotly and the others of its list);
    - outside the shared charts: a polyline, a polygon, `points={…}`, a `<rect>` whose width or height is no plain number, a `Path2D`, a 2D canvas context, and the commands of an SVG path built from values;
    - the commands of a path: an absolute command (`M L H V C Q`) at the start of a template or after a value, with or without a space (`M${x}`, `M ${x}`, `${a} L${b}`), relative commands where a template holds two of them, a command chosen by a condition (`${i ? 'L' : 'M'}`, `(i ? 'L' : 'M') + …`) or joined with `+`;
    - the switch `fullSpark`, and a fixed width or height of the sparkline.
    Its fixtures prove that each form fails and that an ID, a duration or a date that looks alike does not.
    It cannot see a relative command alone in its template, a path joined from an array, `<line>` or `<circle>` elements placed from values, bars of `<div>`s sized from values in a style, or a path built by a helper of another name; these are for the review (REVIEW.md "Every chart spans its card").
    The two arrows of the timeline screen are no time series: `ACCEPTED` names their exact code, and the rest of that file is guarded like every other.
12. The rendering is checked by `web/tests/ui/chart-narrow.test.tsx` for lines, bars, a preview and isolated points, and in the browser by `web/e2e/devices/pulls.spec.ts` at 360, 735 and 1280 px and on both phones at their own width, and by `web/e2e/devices/ci-timeline.spec.ts`.
    That spec opens the timeline of a check in the CI tab and checks its three charts at 861 and 1280 px and, with the cell "Log" on a line of its own, at 735 px, in English and German.
    The browser helper `expectSpansItsCard` compares the drawing with the frame of its chart and that frame with the content box of the card or cell it stands in.

## Consequences

- A chart on a phone takes about 100 px more height than the small drawing did.
  The landing pages that show a chart open at load were checked against the calm-page rule C2 of [ADR-796](796-calm-pages.md).
  The pages Pull Requests, the subscriptions and the organization start page are accepted exceptions of C2 already.
  The platform overview `/platform/fleet` has none; its compact cards keep it within C2, measured below.
- The charts of the subscriptions page lose their switch and look as before.
- A chart below 861 px needs no chart library and still loads none: the axis computation `xRange` moved to `web/src/ui/charts/range.ts`, out of the lazily loaded uPlot chunk.
- The rows of the figures of ADR-3035 for the phone were taken with the small drawings; this ADR measures the new ones.

## Measurement

The document height (`scrollHeight`) of `/platform/fleet` at 390 × 844 px on the volume hub, with both charts drawn, against the limit of C2 of 2532 px (2385 px with the small drawings before this ADR):

| Compact card | Drawing 64 px | 72 px | 80 px | 96 px | 128 px |
| --- | --- | --- | --- | --- | --- |
| Rows 4 px apart, 12 px room above and below | 2552 | 2568 | 2584 | 2616 | 2680 |
| Rows against the drawing, 8 px room above and below (this ADR) | 2520 | 2536 | 2552 | 2584 | 2648 |

- Each pixel of drawing adds 2 px to the page, one per card.
  Even 64 px did not fit with the room of the earlier compact card, so below 861 px the compact card sets its rows directly against the drawing and keeps 8 px of room above and below instead of 12 px; from 861 px it stays as it was.
- The compact drawing is 64 px high: 2520 px, 12 px below the limit.
  70 px would reach the limit exactly and 72 px is over it; the 12 px are kept as a reserve for a label that wraps in another language or with other data, so 64 px is the largest height that fits with it.
- The value page `/o/:org/costs/value` shows no chart at load (2233 px measured, no chart drawn), so it is not changed.
  The other landing pages with a chart open at load (the Pull Requests page, the subscriptions and the organization start page) are accepted exceptions of C2.
