// The time axis of a chart, the same in every presentation of it: the uPlot chart of the wide screens (`UPlotChart`)
// and the drawing below the wide breakpoint (`Sparkline`), which names its two ends. It stands in a module of its own,
// so the narrow drawing takes it without loading the chunk of the chart library.
import { barRange } from './bars';
import type { ChartAxis, ChartProps } from './types';

/** The time axis: the shared one (`ChartAxis`), the preview's `span` when it has one (`ChartPreview`), in a bar chart up
 *  to the end of the last bar (`barRange`), else the first to the last point. */
export const xRange = (
  preview: ChartProps['preview'],
  min: number,
  max: number,
  bars?: number,
  axis?: ChartAxis,
): [number, number] => {
  const span = axis?.span ?? preview?.span;
  if (span !== undefined) return [span[0], span[1]];
  return bars === undefined ? [min, max] : barRange(min, max, bars);
};

/** The x of a time (unix seconds) on the axis `span` in a box of `width`, unclamped: a point before the start lies left
 *  of the box, where the drawing cuts its line. An axis without a length (one point) puts every time in the middle. */
export const timePlace = (seconds: number, [from, to]: readonly [number, number], width: number): number =>
  to > from ? ((seconds - from) / (to - from)) * width : width / 2;
