// The parts of a chart with a preview (`ChartPreview`, ADR-091 section 3d) that every presentation of the chart shares:
// which point is measured, now or foreseen, the label of a point's time, the data up to now (the sparkline of a phone
// shows what was measured, the preview's milestones stand below the chart), the measured and the foreseen part of a
// series, and the point the cursor stands on in the preview (a value holds until the next point).
import type { ChartData } from '../../core/monitoring/series';
import type { ChartPreview } from './types';

export type PointKind = 'measured' | 'now' | 'preview';

/** What the point at `seconds` is: measured (before now, or every point without a preview), now, or foreseen. */
export const pointKind = (seconds: number, preview: ChartPreview | undefined): PointKind =>
  preview === undefined || seconds < preview.from ? 'measured' : seconds === preview.from ? 'now' : 'preview';

/** The time of a point as the tooltip and the data table write it: with "now" or the mark of the preview. */
export function pointTime(seconds: number, preview: ChartPreview | undefined, time: string): string {
  const kind = pointKind(seconds, preview);
  return kind === 'measured' ? time : `${time} · ${kind === 'now' ? preview!.now : preview!.mark}`;
}

/** The data up to now (now included): the chart without its preview. */
export function measuredData(data: ChartData, preview: ChartPreview | undefined): ChartData {
  if (preview === undefined) return data;
  const count = data.x.filter((seconds) => seconds <= preview.from).length;
  return {
    x: data.x.slice(0, count),
    series: data.series.map((series) => ({ metric: series.metric, values: series.values.slice(0, count) })),
  };
}

/** A series in two parts on the same points: measured (up to now, solid) and foreseen (from now, dashed), each null
 *  outside its part; both hold the point of now, so the two lines meet there. */
export function splitAt(
  x: readonly number[],
  values: readonly (number | null)[],
  from: number,
): { readonly measured: (number | null)[]; readonly foreseen: (number | null)[] } {
  return {
    measured: values.map((value, index) => (x[index]! <= from ? value : null)),
    foreseen: values.map((value, index) => (x[index]! >= from ? value : null)),
  };
}

/** The point the cursor at `seconds` stands on: in the preview the last point at or before it (a value holds until the
 *  next point, so the nearest point could be the next step), else – and in a chart without a preview – `closest`. */
export function stepIndex(
  x: ArrayLike<number>,
  seconds: number,
  preview: ChartPreview | undefined,
  closest: number,
): number {
  if (preview === undefined || seconds < preview.from) return closest;
  let found = closest;
  for (let index = 0; index < x.length; index += 1) {
    if (x[index]! >= preview.from && x[index]! <= seconds) found = index;
  }
  return found;
}

/** The dots of the preview: per series that reaches `preview.top` in the preview its first such point (its time in
 *  Unix seconds and the series' position). */
export function topPoints(data: ChartData, preview: ChartPreview): { readonly x: number; readonly position: number }[] {
  return data.series.flatMap((series, position) => {
    const index = series.values.findIndex(
      (value, at) => data.x[at]! >= preview.from && value !== null && value >= preview.top - 1e-9,
    );
    return index < 0 ? [] : [{ x: data.x[index]!, position }];
  });
}

/** The first of `texts` that fits into `room` as `measure` measures it, '' when none does (a caption with its short
 *  form, drawn only where it fits). */
export const fitting = (texts: readonly string[], room: number, measure: (text: string) => number): string =>
  texts.find((text) => measure(text) <= room) ?? '';
