# ADR-3670: Every chart spans its card

Status: Accepted (2026-12-28), on the owner's order of that day.
It amends [ADR-1189](1189-start-page-net-free.md) §11: the small drawing beside a label below 861 px and its switch `fullSpark` are gone, and the drawing across the card is the one form of every chart below 861 px.
It amends [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) §8 and [ADR-3035](3035-the-fleet-page-shows-one-state-and-one-load-figure.md) point 4 for the drawing of their charts on a phone.

- [KONZEPT](../KONZEPT.md): none
- Deviates from DESIGN.md: no
- Summary: Below 861 px every chart of the shared `Chart` is an SVG drawing across the content width of its card, 128 px high (64 px on a compact card), with its value range above and its time range below, both naming the real ends of the scale; the line chart `LineChart` keeps its own form across its card (point 2).
  `web/tests/ui/charts-span-their-card.test.ts` fails on a chart drawn past the shared charts and on a height or a narrow place its caller imposes in the same file.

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
   From 861 px the shared chart stays the uPlot chart of [06-web.md](../spec/06-web.md) §9.1: its plot is 200 px high (`HEIGHT`), and a caller that gives it a lower one (`height`) gives it at least 80 px, the height of the compact cards of the platform overview (`OVERVIEW_HEIGHT`); its accessible name is its title, and its data table is the accessible alternative.
   The line chart `LineChart` is not the shared chart and has one form at every width ([06-web.md](../spec/06-web.md) §12.3a "Charts"): it spans the content width of the card body it stands in, less the card's inset of 16 px left and right, 220 px high and 180 px below `md`; a caller that gives it a height (`height`, then at every width) gives it at least 180 px.
   Its scale is named in a gutter at its left, the largest value with its unit at the top and 0 at the bottom, and its first, middle and last x label stand in a row of 24 px below it.
   Its accessible name is its title alone, its axis texts are hidden from a screen reader, and its accessible alternative is the table of its figures in a disclosure of the same card (the course of the costs and the days of billing).
   Points 3 to 9 hold for the shared chart only.
3. Below 861 px the shared chart is an SVG drawing across the content width of its card, 128 px high, and 64 px in a compact card (point 8).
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
   A point without a neighbour with a value is a dot in every line, without the chart asking for it, so a line with one value (the CPU of a job with one sample) is never invisible; with a preview, a point that neither its measured nor its foreseen part draws a line through.
   The switch `isolated` asks for these dots on the wide chart only: there, a line without it shows no points, as before this ADR (amendment of 2026-12-28, Review 2 of pull request 3670).
   Bars, the preview, its dashes, the "now" line and the colours of the theme stay as they were.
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
    - the switch `fullSpark`, and a fixed width or height of the sparkline;
    - what a caller imposes on a chart in its own file (point 13).
    Its fixtures prove that each form fails and that an ID, a duration or a date that looks alike does not.
    It cannot see a relative command alone in its template, a path joined from an array, `<line>` or `<circle>` elements placed from values, bars of `<div>`s sized from values in a style, or a path built by a helper of another name; these are for the review (REVIEW.md "Every chart spans its card").
    The two arrows of the timeline screen are no time series: `ACCEPTED` names their exact code, and the rest of that file is guarded like every other.
12. The rendering is checked by `web/tests/ui/chart-narrow.test.tsx` for lines, bars, a preview and isolated points, and in the browser by `web/e2e/devices/ci-timeline.spec.ts`.
    `web/e2e/devices/pulls.spec.ts` measured the course of the open pull requests as well while it stood on the page Pull Requests (ADR-1516 section 16).
    The spec opens the timeline of a check in the CI tab and checks its three charts at 861 and 1280 px and, with the cell "Log" on a line of its own, at 735 px, in English and German.
    The browser helper `expectSpansItsCard` compares the drawing with the frame of its chart and that frame with the content box of the card or cell it stands in.
13. The same check reads the parsed tree of every file of `web/src` (the TypeScript parser) and reads every value as the list of all values it may have: a number, a text or an object literal, also through a constant of its own scope (the nearest block, function or file that declares the name, in any order of the declarations),
    through what does not change a value (`as const`, `satisfies`, `!`, parentheses), on both sides of a condition,
    as the property of an object literal or the element of an array literal it reads (`W.lg`, `W['lg']`, `W[1]` before the first spread of the array, and each one for any other index such as `W[size]`;
    the elements of an array spread into it each on their own, and each text or number any other spread may give, such as what a call returns, as one element: `[...Array.of(40)][0]`;
    where a class is asked for, every class of such an element touches a mark like a part of a call (`[...'w-0 flex-1'.split(' ')][0]`), and behind a spread that is not for certain an array literal the place read may also not be there, a mark in a class and else the empty text: `['120', [...'x'][1], 'px'].join('')`),
    and as every text a template or a `+` may give.
    It reads such a property or element alone only where every value its receiver may give is an object or array literal (`(open ? A : B).lg`); where one is anything else (a text, what the check cannot read, the result of a call), the read is also read like every other form (`cn('w-32', { flex: open }).trim()`, `(c ? 'w-32' : {}).trim()`).
    A value the check cannot read (a prop, a `let`, a parameter, a getter, an import, `undefined`) is the empty text, and a mark where a class is asked for, so a part of a text never takes the whole text with it (`` `120${x}px` `` with `let x = ''`, `'120' + x + 'px'`, `[120, undefined, 'px'].join('')`).
    Where JavaScript makes a text of an array literal, the check reads its elements joined by commas and also the empty text (`'120px' + [[]]`, `` `${[120]}px` ``),
    each array a spread in it may be in a list of its own (`` `${[...(c ? [120] : [120])]}px` ``) and the list without the spread where it may be anything else (`` `${[120, ...(c ? ['x'] : '')]}px` ``),
    and with each text or number it may give as one element (`` `${[...Array.of(120)]}px` ``, `[...'w-32 p-2'.split(' ')][0]`), and of an object literal the empty text; where a class is asked for, the parts of an array literal give its elements.
    An array or object literal given as a style value or a height is read as that text, as React writes it (`width: ['120px']`).
    A call never excuses: a call, a method, `&&`, `||`, `??`, a function and every other form not named here always gives each of its parts on its own, all of them joined by a space, and what it gives when it gives nothing (a mark where a class is asked for, else the empty text); of a property or element read the check does not hold (`W['at']`, `props.x`) only what it is read from.
    Where a class is asked for, every class of such a part touches a mark, so a growth inside a part excuses nothing, before or after its `w-0` (`cn('w-0 flex-1', open && 'p-2')`, `cn('flex-1 w-0', open && 'p-2')`, `'flex-1 w-0'.replace('flex-1', 'p-2')`).
    `.join(…)` of an array that is for certain one also gives its elements joined by its literal separator (a comma without one, the empty text for one the check cannot read, `['120', 'px'].join(sep)`), also written `['join']` and through `!` or parentheses, with each array a spread in it may be in a list of its own.
    Where a class is asked for, every class of that result touches a mark like every other result of a call, so a growth in it excuses nothing (`['w-', '0 flex-1'].join('')`); no width is lost by it, since a class touching a mark still sets the width of every class it may be.
    Every place that looks at the form of a node first takes away what does not change its value, in four places of the code: the reading of a value, the callee of a call, the literal text of a key, an index or a separator, and the literal a spread or a receiver is for certain.
    An expression is for certain one object or array only by its syntax: a literal, or a constant of its scope whose initializer is one, through `as const`, `satisfies`, `!` or parentheses; a condition, `??`, `||`, `&&`, a call, a prop, a `let` or `null` is not.
    In the order of the source a property there for certain replaces the earlier ones of its name (`{ ...BASE, lg: 'w-full' }`); a property spread in is there for certain only where the spread is for certain one object, and any other spread (`...(custom ?? { height: 200 })`) only adds.
    Where a class is asked for, a part that is false, `null`, `undefined` or not readable (a prop, any property or element read) is a mark, and an empty text is none (a separator of `.join` the check cannot read is the empty text, since the elements on their own stand for a space);
    a class that touches a mark is never a growth and sets the width of every class it may be, each mark in it either nothing or a space, so `` `w-0 flex-1${open && ' p-2'}` `` keeps `w-0` and `` `w-32${size}w-full` `` keeps `w-32`.
    The reading has three bounds, and a chart past any of them is reported as one the check cannot judge, never passed:
    eight reads deep (through a constant, a condition, a part, a property or an array made a text, also a constant behind a spread or `.join`), 64 values of one expression (also the texts of one template, the lists of one array made a text and the different texts of a style value or a height), and 10,000 steps of the budget of the chart.
    Each value read, each element and property looked at, each class a class with marks may be and each hundred characters of a text take a step, charged before the text is built or copied:
    a text joined, a class marked in a part of a call, a class text split into its classes and each class it may be, and each hundred elements of a list of an array copied; object and array literals spread into each other are bounded by the steps alone.
    Fixtures pin each bound with a form just inside it, which is judged, and one just past it, which is reported: eight constants deep and nine, an array nested seven deep made a text and eight, also as a style value,
    a constant in arrays six and seven deep, a spread of a constant in arrays five and six deep, objects spread seven and eight deep, 64 heights and 65, 64 lists of spreads and 128, an array as a style value of 64 different texts and 65 (and of seven choices of two), six choices of two in one template and seven, and 4,998 elements read and 4,999.
    Further fixtures reach the bounds through constants that read each other, nine nested conditions, 128 heights, spreads nested nine deep and eight spreads into one chart.
    The steps are also reached by a thousand spreads of a thousand elements, twenty thousand holes, 3,000 spreads of an empty array in a text, a list of a thousand holes copied for 400 spreads,
    a separator of 600,000 characters, one class of 600,000 characters, alone and in a call, a class of 135,000 characters in a call, one of 130,000 that a call gives spread into an array and a class of three hundred marks; object literals spread ten deep into each other stay within them and are read.
    About a thousand literals nested into each other overflow the stack of the TypeScript parser before the check reads them; that fails loudly and stays so.
    It fails on every use of `<Chart>` and `<LineChart>` that is given
    - a height lower than the rule allows: one value of `height` below 80 px on `Chart` or below 180 px on `LineChart` (point 2), on the chart or as the property of an object spread into it, also of an object chosen by a condition and under a quoted key (`compact ? 40 : 200`, `SIZES[size]`, `{...(compact ? LOW : HIGH)}`);
    - a place of the same file that keeps it narrower than its card: an element it stands in, up the tree of its JSX (also through a callback such as `map` or a prop that takes the chart),
      with a fixed width (`w-<n>`, `w-px`, `w-[<n>px|rem|em]`, `size-…`, with or without a variant such as `md:` or a leading `!`, or the style `width` as a number or a length) or with a maximum width below 18 rem (`max-w-<n>`, `max-w-[…]`, or the style `maxWidth`);
      the widths are read from every class string its `className` or `class` may give, each on its own, with the keys of an object as classes that may be there (`cn({ 'w-32': narrow })`),
      and from every object its `style` may be, whose values are read like a height; classes and style also from an object spread into the element.
    The named maximum widths start at `max-w-xs` (20 rem) and pass, and `w-0` beside `flex-1`, `grow` or `flex-grow` of the same variant in the same class string fills the rest of its line and passes; `w-0` alone, or where a condition chooses the growth apart from it (`grow ? 'flex-1' : 'w-0'`), does not.
    The check prefers a false alarm to a miss and accepts these: a growth beside `w-0` in a call, in another part or in the same one (`cn('w-0', 'flex-1')`, `cn('w-0 flex-1', open && 'p-2')`, `['w-0', 'flex-1'].join(' ')`; write such classes as one text outside a call),
    an object literal or an array made a text that is read as the empty text or as its elements apart (`` `${{}}120px` ``, `'w-' + [3, 2]`), two conditions on the same name read apart (`` `${open ? 'w-0' : ''} ${open ? 'flex-1' : ''}` ``),
    a mark where JavaScript glues a text that sets no width (`w-32false`) or joins nothing (an empty element of `.join`), a mark read as a space where the text it stands for has none, a property or element that is always there glued to a growth (`` `w-0 flex-1${W.lg}` ``), and, since the attributes of one element are read without their order,
    an attribute of one element replaced by a later spread (`<Chart height={40} {...{ height: 200 }} />`) and a property of a spread that a later attribute of the same element replaces (`<Chart {...{ height: 40 }} height={200} />`).
    Its fixtures prove each form, a constant of the same name in two functions in both orders, and that a least width, a full or wide maximum width, 18 rem exactly, a height class, a width on a sibling, the heights of the rule (also on both sides of a condition), a growing `w-0`, the wide value of a lookup object under its literal key and the constant of the chart's own scope pass.
    This list of what the check reads is complete and exact, and every other form is for the review,
    among them a wrapper in a component of its own (also in the same file) or in another file, a height or width that comes from a prop, a parameter, another file or a `let`, also where that name is itself the value (`i && 120` with `i` at `0`), a number that arithmetic computes (the check glues the texts of `200 + 0`, `false + 40` and `null + 0`),
    a class that a `function` declaration or a function of another file returns, a part the check cannot read that holds a text of its own (a prop holding `32` glued to `w-`, a getter, a separator of `.join` holding `px`), a text spread into an array, which the check reads as one element where JavaScript gives its characters (`[120, ...'px']`),
    a method that glues, reorders or changes texts or elements beyond its parts on their own and joined by a space (`'w-'.concat('32')`, `.replace(…)`, `.slice(…)`, and `.reverse()`, `.filter(…)`, `.map(…)` or `.concat(…)` before `.join(…)`),
    outside a class, a place that an array literal does not have (an index past its end, or an index the check cannot read), which the check does not read as absent (`['120', [...['x']][1], 'px'].join('')`),
    an array spread into an object literal (`({ ...['w-32'] })[0]`), a method of an object literal (`{ x() { return 'w-32'; } }.x()`),
    a destructured constant, a computed key, a width in percent or `calc(…)`, a fraction (`w-1/2`), a column of a grid, a flex item that shrinks, a growing `w-0` whose parent is no flex container, and a constant array or object changed after its declaration (`W.pop()`), which the check reads as its initializer.

## Consequences

- A chart on a phone takes about 100 px more height than the small drawing did.
  The landing pages that show a chart open at load were checked against the calm-page rule C2 of [ADR-796](796-calm-pages.md).
  The pages Pull Requests, the subscriptions and the organization start page are accepted exceptions of C2 already.
  The platform overview `/platform/fleet` had none; its compact cards keep it within C2 on the phone, measured below.
  Since its two charts stand one below the other on the desktop as well (ADR-3757), it is an accepted exception of C2 on the desktop by ADR-3757 point 9, and so is the cost overview `/o/:org/costs`.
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

## Amendment of 2026-12-28

[ADR-3757](3757-every-chart-fills-the-full-width.md) extends this ADR: every chart fills the full width of its content area at every width, and two charts never stand side by side.

- Point 2: "the content width of its card or container" counts only where that card or container itself fills the full width up to the page's content column (ADR-3757 point 3); a card at half the width, a column of a grid or a cell of a table is no such container.
- Point 10: from 861 px too, a chart that a row of a table opens takes a row of its own across every column of the table; a chart in a cell beside other cells, with or without the least width of 18 rem (`inCell`), is a placement ADR-3757 point 6 forbids.
- Point 12: `web/e2e/devices/ci-timeline.spec.ts` no longer checks the cell "Log" on a line of its own at 735 px.
  It opens the timeline in the row below the check's row, one cell over every column, and checks at 861 and 1280 px (uPlot) and at 735 px (the card table) that the row spans the table and each of its three charts the row, in English and German, without sideways scrolling.
  A narrowing step from 1280 to 861 px with the timeline open then checks that each chart follows its row and the page does not scroll sideways (#3758).
- The heights of points 2, 3 and 8 stay as they are.
- The implementation pull request of ADR-3757 (#3758) brings the mechanical check for that rule and names it.
