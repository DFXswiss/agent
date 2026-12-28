# ADR-3757: Every chart fills the full width

Status: Accepted (2026-12-28), a decision of that day.
It extends [ADR-3670](3670-every-chart-spans-its-card.md) and amends its points 2 and 10, [ADR-3035](3035-the-fleet-page-shows-one-state-and-one-load-figure.md) point 4, the costs overview of [06-web.md](../spec/06-web.md) §9.3 and every other text that sets a chart beside another chart or beside other content (section "Amended texts").

- [KONZEPT](../KONZEPT.md): none
- Deviates from DESIGN.md: no
- Summary: In the web client every chart fills the full width of the content area it stands in, at every viewport width, and two charts never stand side by side: several charts stand one below the other, each in the full width.
  It is a complete prohibition, with no exception by page, breakpoint or feature.

(Numbered after its pull request, `adr/README.md`.)

## Context

- On `/platform/fleet` on a wide screen the two charts "Load of the platform" and "Work carried" ("Auslastung der Plattform", "Getragene Arbeit") of the section "Load over time" ("Auslastung im Verlauf") stood side by side, each at half the width, as ADR-3035 point 4 had set them from `lg` on.
- ADR-3670 requires a chart to span its card or container, but a card at half the width of the page met that rule, and so did a cell of a table from 861 px on.
- The cost overview sets its course card beside the models card from `lg` on (`PAIR` of `CostsScreen.tsx`), so its charts stand at half the width as well.
- Earlier decisions already took single pages back to charts one below the other: [ADR-796](796-calm-pages.md) section 8 point 6 and [ADR-1189](1189-start-page-net-free.md) section 11 for the two charts of the subscriptions.
- The decision of 2026-12-28 makes this a complete prohibition for the whole web client: every chart fills the full width, and two charts never stand side by side.

## Decision

1. **Scope.**
   The rule holds for every page, view, dialog, card and section of the web client of this repository (`web/src`), at every viewport width, in every theme and language.
   No page, breakpoint, feature, switch or compact form is an exception, and only a later decision that amends this ADR grants one.
2. **What a chart is.**
   A chart is every element that draws a series of values:
   - every use of the shared `Chart` of `web/src/ui/charts` and of `LineChart` of `web/src/ui/calm`, in any of their forms (the uPlot chart, the drawing below 861 px, a compact card, bars, a preview);
   - every component that renders one of them, such as `NetFreeChart`, `HoursChart`, `FleetCharts` or the timeline of a job, where the component's frame is the chart's box;
   - anything else that draws a series of values (a path, bars, a canvas, a sparkline), which ADR-3670 point 1 forbids outside the shared charts and which this rule binds as long as it exists.
   For the rule of side by side (point 5) one chart is one distinct rendered drawing: a component that renders a `Chart` or `LineChart` (such as `HoursChart`) is no second chart beside the drawing it renders.
   Such a component stays bound by the full width of point 4 like the drawing inside it.
   An icon, an arrow, an illustration and a single bar of one value (`UsageBar`, a progress bar) are no chart.
   The timeline of a topic (`web/src/ui/screens/timeline/TimelineScreen.tsx`, the bars of its tasks over dates beside the names of the tasks) is no chart in the sense of this rule: it draws no series of values but a plan of tasks, consistent with ADR-3670 point 11, which names the drawing of that screen (the arrows between the bars of its tasks) as no time series.
3. **The content area.**
   The content area of a chart is the content box of the page's content column (the column beside the navigation, inside the page's own padding and its own maximum width).
   Where the chart stands in a container, its content area is the content box of the innermost container it stands in, where that container itself spans the full width of its own content area up to the page's content column.
   Such a container is a card, a section, the panel of a disclosure, a dialog, a drawer or a popover, or a row of a table that spans every column of its table.
   The own horizontal padding of each such container is allowed and is part of the content area's edge, not a narrowing of it.
   That is the inset of a card (16 px left and right, ADR-3670 point 2 for `LineChart`), the page's padding, the indentation `pl-6` of the panel of the shared `Disclosure` (`web/src/ui/calm/Disclosure.tsx`), allowed by name, and the padding of a row of a table that spans every column (such as `md:px-4`).
   In a dialog, a drawer or a popover the content area of a chart is the full content box of that dialog, drawer or popover, in place of the content column: the chart fills it, points 4 to 7 hold inside it as on a page, and two charts never stand side by side in it.
4. **Full width.**
   At every viewport width the left and right edge of a chart's box are the left and right edge of its content area.
   Every element between the chart and the content column has the full width of the content box of its parent: it stretches across its parent and nothing stands beside it.
5. **Never side by side.**
   Two charts, that is two distinct rendered drawings of point 2, stand side by side when their boxes overlap vertically, that is when they share any horizontal line of the page, at any viewport width.
   That is forbidden, also for two compact charts, two charts of one card, a chart and its own second series drawn as a chart of its own, and charts of two different cards.
   Several charts stand one below the other, each in the full width of point 4, in the order the page gives them.
6. **Forbidden placements.**
   Each of these places a chart below the full width or beside other content, and is forbidden for the chart and for every element between it and the content column:
   1. a grid with more than one column at any breakpoint: `grid-cols-<n>` with n above 1, with or without a variant such as `md:` or `lg:`; `grid-cols-[…]` with more than one track; `grid-cols-subgrid` of such a grid; `grid-flow-col` or `auto-cols-…`; `grid-template-columns` in a style with more than one track;
      a span changes nothing: an element with such a grid is never an ancestor of a chart up to the content column, also where the chart or its wrapper spans every column (`col-span-full`, `col-span-<n>` over all columns, `col-start-1` with `col-end--1`), so a chart always stands outside such a grid;
   2. CSS columns: `columns-<n>` or `columns-[…]`, and `column-count` or `column-width` in a style;
   3. a flex row that holds a chart beside other content or beside another chart: `flex` or `inline-flex` without `flex-col` (also `flex-row`, `md:flex-row` or a `flex-wrap` row) with more than one child that is shown at the same width, unless the chart's element is the only one in its line at every width;
   4. a table cell or a table column shared with other content: a chart inside a `<td>`, `<th>` or a cell of a card table (`ResponsiveTable`) that does not span every column of its table as a row of its own; a chart in a cell from 861 px on is such a placement;
   5. a fraction or percentage of the width below the full: `w-1/2`, `w-1/3`, `w-2/3`, `w-<a>/<b>` with a below b, `basis-1/2` and every `basis-<a>/<b>` below 1, `w-[50%]` and every width or basis below `100%` in a class or a style, and `calc(…)` that subtracts from the full;
   6. a maximum width that keeps a chart below the full width of its content area (`max-w-…` of any size, `max-w-[…]`, `maxWidth` in a style), except the page's own maximum width of its content column;
   7. a width that does not stretch: a fixed width (ADR-3670 point 13), `w-fit`, `w-min`, `w-max`, `inline-block`, `float-left` or `float-right`, `mx-auto` with a width below the full (under this point alone, not under point 8), a `justify-self-…` other than `stretch` in a grid,
      and in a flex column (`flex-col`) or a grid an alignment that does not stretch the chart's element (`items-start`, `items-center`, `items-end`, `self-start`, `self-center`, `self-end`);
      in a flex row these alignments only align vertically and narrow nothing, so they are no finding there, and the phone row of `ResponsiveTable` with its full-width cell `line` stays allowed;
   8. a horizontal margin or padding that narrows the chart, with or without a variant, in a class or a style; only the left and right part counts, and vertical spacing (`mt-2`, `pb-2`, `gap-y-…`) is allowed:
      the margins are `m-…`, `mx-…`, `ml-…`, `mr-…`, `ms-…`, `me-…`, `space-x-…` and `margin` to the left, right or inline or on all sides in a style, the paddings `p-…`, `px-…`, `pl-…`, `pr-…`, `ps-…`, `pe-…` and `padding` to the left, right or inline or on all sides in a style;
      `m-…`, `p-…` and a margin or padding on all sides count for their left and right part, and `mx-auto` falls under point 7 alone;
      a horizontal margin on any element between the chart and the page's content column is forbidden, because that element then does not span the full width, such as `ml-4 sm:ml-8` of an indented row of a chat;
      a horizontal padding is forbidden on an element between the chart and the content box of its container that is no container of point 3 (a plain wrapper), while the own horizontal padding of a container of point 3 is allowed, also its `p-4` (such as the card of `web/src/ui/charts/Chart.tsx`);
      a chart in an indented row of a chat (such as a test run card with its memory timeline in a subagent's row of the chat, `web/src/ui/task-tabs/chat/Timeline.tsx`) falls under this point.
   Grids and flex rows that hold no chart stay allowed, also on the same page: figures, tiles, lists and cards without a chart may stand side by side.
7. **What stays allowed.**
   The chart's own parts are no content beside it:
   - its header line above the plot with its title, its i symbol, its newest value or figure, its range switch, its switch "Preview" and the control of its data table;
   - its legend, its value-range and time-range rows (ADR-3670 points 4 and 8) and its axis labels;
   - one row of shared controls above several charts one below the other (one range switch and one switch "Preview", ADR-1189 section 11);
   - its data table and its notes below or above it, each in the full width.
   A chart may stand in a container of point 3 (a card, a section, the panel of a disclosure, a dialog, a drawer, a popover or a row of a table across every column) that itself spans the full width up to the content column, with that container's own horizontal padding; text, figures and other content stand above or below it, never beside it.
8. **Heights.**
   The heights of ADR-3670 continue to hold unchanged: the shared `Chart` below 861 px 128 px and 64 px in a compact card, from 861 px a plot of 200 px and at least 80 px where a caller gives it a `height`; `LineChart` 220 px and 180 px below `md`, at least 180 px where a caller gives it a `height`.
   Filling the full width never lowers a chart below these heights.
9. **Calm pages.**
   This rule takes precedence over the height of calm-page rule C2 ([ADR-796](796-calm-pages.md), 06-web.md §12.3c).
   A page that the charts one below the other make higher than C2 allows keeps C2 by other means where it can (the charts' card closed by default, fewer rows), and otherwise is named as an accepted exception of C2 by the pull request that sets its charts one below the other, with its measurement.
   Setting charts side by side is never a means to keep C2.
10. **Binding and review.**
    The rule is binding (CONTRIBUTING.md "Every chart fills the full width"); a change that places a chart against it is a `merge_blocker` with harm `rule` (REVIEW.md "Every chart fills the full width (web client)").
    A chart that a change does not touch and that breaks this rule is open work of the implementation pull request (below), not a defect of another change.
11. **Implementation.**
    The implementation pull request #3758 brings the web client into line with this rule (among others the fleet charts of `FleetCharts.tsx`, the course card of the cost overview beside the models card, and the timeline of a job in a cell of the CI checks from 861 px).
    It also brings the mechanical check for this rule and names it.

## Amended texts

- ADR-3670 point 2 ("the content width of its card or container") reads with point 3 of this ADR: a card or container that does not itself fill the full width is no content area of a chart.
- ADR-3670 point 10: from 861 px a chart no longer stands in a cell of a table; the row that opens it gives it a row of its own across every column of the table at every width, as the cell `line` of `ResponsiveTable` does below 861 px, and the least width of 18 rem in a cell (`inCell`) is no longer a placement this rule allows.
- ADR-3035 point 4: the two compact charts of the platform stand one below the other, each in the full width of the section "Load over time", at every width, never side by side from `lg` on.
- ADR-796 section 8 point 6 and section 9 and ADR-1189 section 11 already set the charts of the subscriptions one below the other; this ADR makes that the rule of every chart.
- 06-web.md §9.3 (the cost overview): the course card stands in the full width, the models card below it.
- CONTRIBUTING.md, REVIEW.md and 06-web.md §12.1 name the rule beside "Every chart spans its card".

## Consequences

- Every page with more than one chart gets higher on a wide screen; point 9 decides what happens to C2.
- This pull request brings the rule and the amendments of the texts alone, and #3758 brings the web client and the check.
  The sentence of [06-web.md](../spec/06-web.md) section 12.1 that names the mechanical check of this rule and what it enforces is carried by #3758, not by this pull request, so that neither pull request is red alone and neither is stacked on the other.
  Until #3758 is merged, the places it changes are known open work and no defect of another change (point 10).
- No feature switch: the rule and its implementation hold wherever their state is deployed.
