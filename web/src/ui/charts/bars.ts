// The parts of a bar chart (`ChartProps.bars`, SUB-HOURS: the token use per hour on "My subscriptions") that every
// presentation of the chart shares: every point is a bar from its time for `bars` seconds, so the time axis reaches
// the end of the last bar, the cursor stands on the bar it is in, the keyboard moves from bar to bar, and the phone's
// sparkline draws a rectangle per bar.

/** The time axis of a bar chart: from the first bar's start to the last bar's end. */
export const barRange = (min: number, max: number, bars: number): [number, number] => [min, max + bars];

/** The bar the cursor at `seconds` stands in: the last bar that begins at or before it; `closest` before the first. */
export function barIndex(x: ArrayLike<number>, seconds: number, closest: number): number {
  let found = closest;
  for (let index = 0; index < x.length && x[index]! <= seconds; index += 1) found = index;
  return found;
}

/** The bar the keyboard moves to from `current` (null: none chosen yet, the newest bar on any key) with `key`; null
 *  for a key that moves nothing. */
export function barKey(key: string, current: number | null, count: number): number | null {
  const last = count - 1;
  if (current === null) return ['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(key) ? last : null;
  switch (key) {
    case 'ArrowLeft':
      return Math.max(current - 1, 0);
    case 'ArrowRight':
      return Math.min(current + 1, last);
    case 'Home':
      return 0;
    case 'End':
      return last;
    default:
      return null;
  }
}

/** The rectangles of a sparkline of `values` in a box of `width` × `height` with the top `max`: one per value, side by
 *  side over the whole width; a value of 0 or null has none. */
export function sparkBars(
  values: readonly (number | null)[],
  max: number,
  width: number,
  height: number,
): { readonly x: number; readonly y: number; readonly width: number; readonly height: number }[] {
  const step = width / Math.max(values.length, 1);
  return values.flatMap((value, index) => {
    if (value === null || value <= 0) return [];
    const tall = (value / max) * height;
    return [{ x: index * step, y: height - tall, width: step, height: tall }];
  });
}
