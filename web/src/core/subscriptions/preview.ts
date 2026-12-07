// The preview on "My subscriptions" (ADR-091 section 3d; 2026-12-02: "dann hätte ich gern eine
// vorschau auf die nächsten 7 tage in dem ich sehen kann wie sich das kontingent wieder auf 100% erhohlt"): how the
// figure "net x% free" of every line of the chart (category and provider, `history.ts`) recovers when nothing more is
// used from now on.
//
// No second rule: the value of a line at a future time `t` is the page's own total (`sections` → the headline of the
// line, the mean of `accountFree` of its counted subscriptions) evaluated at `t` over the rows the page has now
// (`releasedAt`):
//
// - `freePercent` already gives 100 % for a window whose reset has passed, and the rule of the week and the week of
//   Fable (`factors`: only the fuller one binds) applies at `t` as it does now;
// - a subscription the hub counts as exhausted (`usage`, with the switch "Fable" `fableUsage`, `forFable`) is 0 % until
//   its release; from the release on it counts as usable with the product of its windows at `t`. One exhausted without
//   a known release (or with a release that has passed: the page knows no time for it), and one without a counted
//   window (no product to count with), stays 0 % for the whole preview;
// - a subscription without a figure now (no reading, unreadable, no state) is left out, as on the page.
//
// So the value is constant between the moments it can change: the resets of the counted windows and the releases that
// lie in `(now, now + length]` (`changes`). The points of the preview are now, every such moment at which a line
// changes, and the end of the preview – never a grid.
//
// Two lengths (2026-12-04: "Der Jetzt-Balken soll immer in der Mitte sein, also die linke und die rechte Seite von
// Jetzt soll immer gleich sein. Wenn ich 24 Stunden auswähle, will ich 24 Stunden links, 24 Stunden rechts."): the
// chart's preview is as long as its range, so "now" is the middle of its time axis (`withPreview`); the milestones
// below the chart keep the 7 days (`PREVIEW_MS`), whatever the range.
import type { ChartData } from '../monitoring/series';
import { type HistoryRange, lineTotals } from './history';
import { countedWindows, type SubscriptionRow } from './subscriptions';

/** The length of the preview of the milestones: 7 days (168 hours). */
export const PREVIEW_MS = 7 * 24 * 3600_000;

/** The marks of "net free" whose time the page names below the chart. */
export const MARKS: readonly number[] = [50, 75, 100];

/** A value that reaches a mark: the figure is a product and a mean of shares, so a mark may be missed by rounding. */
const REACHED = 1e-9;

/** The rows as they count at `t` when nothing more is used after `now`: an exhausted subscription whose known
 *  release lies in `(now, t]` is usable from its release on – its counted windows then make its figure at `t`
 *  (`accountFree`). One without a counted window has no product to count with: it stays at its 0 %, as one without a
 *  known release, so it never drops out of the mean while nothing resets. */
export function releasedAt(rows: readonly SubscriptionRow[], now: number, t: number): SubscriptionRow[] {
  return rows.map((row) => {
    const usage = row.usage;
    if (usage?.state !== 'exhausted' || usage.release === null || usage.release <= now || usage.release > t) return row;
    if (countedWindows(row.reading?.windows ?? []).length === 0) return row;
    return { ...row, usage: { state: 'usable', binding: usage.binding, release: null } };
  });
}

/** The moments in `(now, now + length]` at which a figure of `rows` can change, ascending, each once: the resets of
 *  the counted windows and the releases of the exhausted subscriptions. */
export function changes(rows: readonly SubscriptionRow[], now: number, length = PREVIEW_MS): number[] {
  const end = now + length;
  const found = new Set<number>();
  const add = (at: number | null) => {
    if (at !== null && at > now && at <= end) found.add(at);
  };
  for (const row of rows) {
    if (row.usage?.state === 'exhausted') add(row.usage.release);
    for (const window of countedWindows(row.reading?.windows ?? [])) add(window.resetsAt);
  }
  return [...found].sort((a, b) => a - b);
}

/** The preview of every line (`lineOf`) of `rows` – the rows as the page shows them (`forFable`). */
export interface Preview {
  /** Unix ms of now: the first point. */
  readonly from: number;
  /** Unix ms of the end of the preview: the last point. */
  readonly to: number;
  /** The points in Unix ms, ascending: now, every moment at which a line changes, the end. */
  readonly x: readonly number[];
  /** Per line (its key `lineOf`, in the order of the page) its value at each point, null where it has no figure. */
  readonly lines: ReadonlyMap<string, readonly (number | null)[]>;
}

/** The preview of `rows` from `now` over `length` ms (module comment: the range of the chart, or `PREVIEW_MS` for the
 *  milestones); `lines` the keys of the lines in the order of the chart. */
export function preview(
  rows: readonly SubscriptionRow[],
  lines: readonly string[],
  now: number,
  length = PREVIEW_MS,
): Preview {
  const to = now + length;
  const x: number[] = [];
  const values = lines.map((): (number | null)[] => []);
  const moments = [now, ...changes(rows, now, length).filter((at) => at < to), to];
  moments.forEach((at, position) => {
    const totals = lineTotals(releasedAt(rows, now, at), at);
    const point = lines.map((line) => totals.get(line) ?? null);
    // a moment at which no line changes is no point of its own (now and the end of the preview always are)
    const inner = position > 0 && position < moments.length - 1;
    if (inner && point.every((value, index) => value === values[index]!.at(-1))) return;
    x.push(at);
    point.forEach((value, index) => values[index]!.push(value));
  });
  return { from: now, to, x, lines: new Map(lines.map((line, index) => [line, values[index]!])) };
}

/** The time axis of a chart with `found` as its preview, in Unix seconds: as much before now as the preview lasts
 *  after it, so "now" is its middle. */
export const centred = (found: Preview): readonly [number, number] => [
  (2 * found.from - found.to) / 1000,
  found.to / 1000,
];

/** The range the chart reads: one step more than `range` at its start (the lead step). The read window ends with the
 *  step that holds now (`historyWindow`), so its first step of the range starts up to one step after now minus the
 *  range; the lead step is the one that holds now minus the range, so the course of a centred axis reaches its left
 *  end (`withPreview`). */
export const leadRange = (range: HistoryRange): HistoryRange => ({ ...range, seconds: range.seconds + range.step });

/** The course without its lead step (`leadRange`): the chart without a preview, exactly the steps of its range. */
export const withoutLead = (chart: ChartData): ChartData => ({
  x: chart.x.slice(1),
  series: chart.series.map((series) => ({ metric: series.metric, values: series.values.slice(1) })),
});

/** The chart of the course (`historyChart`) continued by the preview on the same time axis: its steps in the left half
 *  of the axis (`centred`: from now minus the length of the preview up to now) and the step before them that holds the
 *  left end (the chart draws it from there, cut at the end), then the points of the preview (x in Unix seconds), each
 *  series with the values of its line. */
export function withPreview(chart: ChartData, found: Preview): ChartData {
  const from = found.from / 1000;
  const [start] = centred(found);
  // the step that holds the left end starts at or before it; the steps after it start inside the left half
  const edge = chart.x.findLastIndex((x) => x <= start);
  const inside = chart.x.flatMap((x, index) => (x > start && x < from ? [index] : []));
  const past = edge < 0 ? inside : [edge, ...inside];
  return {
    x: [...past.map((index) => chart.x[index]!), ...found.x.map((at) => at / 1000)],
    series: chart.series.map((series) => ({
      metric: series.metric,
      values: [...past.map((index) => series.values[index]!), ...found.lines.get(series.metric)!],
    })),
  };
}

/** When a line reaches a mark: `at` the first point with at least the mark (`from` when it holds already now), null
 *  when it does not within the preview. */
export interface Milestone {
  readonly mark: number;
  readonly at: number | null;
}

/** The milestones (`MARKS`) of one line of `found` (a key of its `lines`); null for a line without a figure in the
 *  whole preview. */
export function milestones(found: Preview, line: string): Milestone[] | null {
  const values = found.lines.get(line)!;
  if (values.every((value) => value === null)) return null;
  return MARKS.map((mark) => {
    const index = values.findIndex((value) => value !== null && value >= mark - REACHED);
    return { mark, at: index < 0 ? null : found.x[index]! };
  });
}
