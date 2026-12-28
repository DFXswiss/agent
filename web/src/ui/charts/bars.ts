// The parts of a bar chart (`ChartProps.bars`, SUB-HOURS: the token use per hour on "My subscriptions") that every
// presentation of the chart shares: every point is a bar from its time for `bars` seconds, so the time axis reaches
// the end of the last bar, the cursor stands on the bar it is in, the keyboard moves from bar to bar, and the drawing
// below the wide breakpoint (`Sparkline`) draws a rectangle per bar on that axis. Several series are stacked (ADR-896: one part per line of the course): the bar
// of a point is as high as the sum of its series, the first series on top (`stacked`).

/** The tops of the stacked bars: per series and point the sum of its value and the values of every later series (a
 *  missing value counts 0). Drawn in the order of the series, each over the ones before, the first series is the top
 *  part of the bar and its full height the sum of all; a single series keeps its values. */
export function stacked(series: readonly (readonly (number | null)[])[]): number[][] {
  const tops: number[][] = series.map(() => []);
  const length = Math.max(0, ...series.map((values) => values.length));
  for (let point = 0; point < length; point += 1) {
    let sum = 0;
    for (let index = series.length - 1; index >= 0; index -= 1) {
      sum += series[index]![point] ?? 0;
      tops[index]![point] = sum;
    }
  }
  return tops;
}

/** The time axis of a bar chart: from the first bar's start to the last bar's end. */
export const barRange = (min: number, max: number, bars: number): [number, number] => [min, max + bars];

/** The bar the cursor at `seconds` stands in: the last bar that begins at or before it; `closest` before the first. */
export function barIndex(x: ArrayLike<number>, seconds: number, closest: number): number {
  let found = closest;
  for (let index = 0; index < x.length && x[index]! <= seconds; index += 1) found = index;
  return found;
}

/** The bar the cursor at `seconds` stands in, null where no bar is: before the first, after the end of the last. */
export function barAt(x: ArrayLike<number>, seconds: number, bars: number): number | null {
  const index = barIndex(x, seconds, -1);
  return index >= 0 && seconds < x[index]! + bars ? index : null;
}

/** The first and the last bar that stand on the time axis from `min` to `max` (a bar cut by its end counts), null when
 *  none does: on an axis shared with the chart above, bars can lie before its start or after its end. */
export function shownBars(x: ArrayLike<number>, min: number, max: number, bars: number): [number, number] | null {
  let first: number | null = null;
  let last = 0;
  for (let index = 0; index < x.length; index += 1) {
    if (x[index]! + bars <= min || x[index]! >= max) continue;
    first ??= index;
    last = index;
  }
  return first === null ? null : [first, last];
}

/** The bars Page Up and Page Down move by: a day of hours. */
export const BAR_PAGE = 24;

/** The bar the keyboard moves to from `current` (null: none chosen yet, the newest bar on any key) with `key`: the
 *  arrows by one bar, Page Up and Page Down by `BAR_PAGE`, Home and End to the first and the last; null for a key that
 *  moves nothing. */
export function barKey(key: string, current: number | null, count: number): number | null {
  const last = count - 1;
  const steps = new Map([
    ['ArrowLeft', -1],
    ['ArrowRight', 1],
    ['PageUp', -BAR_PAGE],
    ['PageDown', BAR_PAGE],
  ]);
  if (current === null) return steps.has(key) || key === 'Home' || key === 'End' ? last : null;
  const step = steps.get(key);
  if (step !== undefined) return Math.min(Math.max(current + step, 0), last);
  switch (key) {
    case 'Home':
      return 0;
    case 'End':
      return last;
    default:
      return null;
  }
}

/** The bars of a narrow drawing of `values` in a box of `width` × `height` with the top `max`, as one SVG path (one
 *  closed rectangle per value; a value of 0 or null has none) – one element whatever the number of bars, so 90 days of
 *  hours are no list of 2161 elements. `place`: where the bar of an index begins and ends on the chart's time axis
 *  (`axisPlace`); a bar beside that axis has none. Absent, the bars stand side by side over the whole width. */
export function sparkBars(
  values: readonly (number | null)[],
  max: number,
  width: number,
  height: number,
  place?: (index: number) => readonly [number, number],
): string {
  const step = width / Math.max(values.length, 1);
  const bars = values.flatMap((value, index) => {
    if (value === null || value <= 0) return [];
    const [left, right] = place?.(index) ?? [index * step, (index + 1) * step];
    if (right <= left) return [];
    const top = (height - (value / max) * height).toFixed(1);
    return [`M${left.toFixed(1)} ${height} V${top} H${right.toFixed(1)} V${height} Z`];
  });
  return bars.join(' ');
}

/** The x of a time (unix seconds) on the axis `span` in a box of `width`, a time beside the axis at its end; an axis
 *  without a length puts every time in the middle. */
export const axisPlace = (seconds: number, [from, to]: readonly [number, number], width: number): number =>
  to > from ? Math.min(Math.max(((seconds - from) / (to - from)) * width, 0), width) : width / 2;
