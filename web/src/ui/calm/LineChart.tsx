// The line chart of the DFX Work design (06-web.md section 12.3a, "Charts"), for the body of a card whose head names
// it: the title is only the chart's accessible name. One or more series on one scale from 0 to their largest value: the
// first a 2 px line in the primary colour, the second in the tertiary text colour, every further one a 1.5 px line in
// the muted tone of a control's line, each named at its end like the second; three hairline gridlines (the top,
// the middle and 0), no area and no glow, a 4 px dot on the last point of each line only. The axis text is 11 px
// monospace in the tertiary colour: the largest value (with its unit) and 0 in a gutter at the left, the first, the
// middle and the last of the x labels in a 24 px gutter below. One series has no end label (the card's title names it);
// two series name each line at its last point, to the left of it when the point lies in the right half. 220 px high,
// 180 px below `md`, with the card's inset of 16 px left and right. Nothing is loaded for it: the lines are an SVG
// stretched to the plot, the dots and the labels stand in the page's pixels, so they never scale with it. The colours are
// tokens of the theme, in the light and the dark theme alike.
//
// The monitoring and cost charts (`ui/charts/Chart.tsx`, uPlot) and the course of net free (`subscriptions/FreeChart`,
// `HoursChart`) keep what this primitive does not draw (a preview, bars, a time axis with ticks, the data table); a chart
// of one or two plain lines takes this one.
import type { CSSProperties } from 'react';

export interface LineSeries {
  /** The name of the line: its end label when the chart has two. */
  readonly label: string;
  readonly values: readonly number[];
}

export interface LineChartProps {
  /** The chart's accessible name (the card's head shows the visible title). */
  readonly title: string;
  /** The lines: the first two in the design's two colours, further ones in a muted tone. */
  readonly series: readonly LineSeries[];
  /** The labels of the x axis, one per point; the first, the middle and the last are shown. */
  readonly xLabels: readonly string[];
  /** The unit after the largest value ("CHF", "%"). */
  readonly yUnit?: string;
  /** The height in px at every width (default 220 px, 180 px below `md`). */
  readonly height?: number;
  /** How a value of the y axis is written (default: a whole number, else one decimal). */
  readonly format?: (value: number) => string;
  readonly testId?: string;
}

/** A value as the axis writes it by default: a whole number, else rounded to one decimal. */
export const plainNumber = (value: number): string =>
  Math.round(value) === value ? String(value) : String(Math.round(value * 10) / 10);

/** The scale of the chart: 0 to the largest value of every series (1 when there is none above 0). */
export function chartMax(series: readonly LineSeries[]): number {
  const max = Math.max(0, ...series.flatMap((item) => item.values.filter((value) => Number.isFinite(value))));
  return max > 0 ? max : 1;
}

/** The number of points on the x axis: the most of the labels and of any series' values (at least 1). */
export function pointCount(series: readonly LineSeries[], xLabels: readonly string[]): number {
  return Math.max(1, xLabels.length, ...series.map((item) => item.values.length));
}

/** The place of a point in percent of the plot: x from the left, y from the top. */
export function pointAt(index: number, value: number, count: number, max: number): { x: number; y: number } {
  return { x: count <= 1 ? 0 : (index / (count - 1)) * 100, y: (1 - value / max) * 100 };
}

/** The polyline of `values` in the plot's 100 x 100 box. */
export function linePoints(values: readonly number[], count: number, max: number): string {
  return values
    .map((value, index) => {
      const point = pointAt(index, value, count, max);
      return `${point.x.toFixed(2)},${point.y.toFixed(2)}`;
    })
    .join(' ');
}

/** The indices of the x labels shown: the first, the middle and the last, each once (at most three). */
export function shownLabels(count: number): number[] {
  if (count <= 0) return [];
  return [...new Set([0, Math.floor((count - 1) / 2), count - 1])];
}

/** The colours of the lines, the dots and the end labels: the primary, then the tertiary text colour, every further
 *  line in the muted tone of a control's line (a chart of a hub's split into more parts, the costs per type). */
const STROKE = ['stroke-theme-accent-border-strong', 'stroke-theme-text-subtle'] as const;
const DOT = ['bg-theme-accent-border-strong', 'bg-theme-text-subtle'] as const;
const MUTED_STROKE = 'stroke-theme-border-control';
const MUTED_DOT = 'bg-theme-border-control';
const strokeOf = (at: number): string => STROKE[at as 0 | 1] ?? MUTED_STROKE;
const dotOf = (at: number): string => DOT[at as 0 | 1] ?? MUTED_DOT;
const AXIS = 'font-mono text-[11px] leading-4 text-theme-text-subtle';

/** One drawn line: the polyline in the plot's box. */
function Line({ values, count, max, at }: { values: readonly number[]; count: number; max: number; at: number }) {
  if (values.length === 0) return null;
  return (
    <polyline
      points={linePoints(values, count, max)}
      fill="none"
      className={strokeOf(at)}
      strokeWidth={at < 2 ? '2' : '1.5'}
      strokeLinejoin="round"
      strokeLinecap="round"
      vectorEffect="non-scaling-stroke"
      data-series={at}
    />
  );
}

/** The dot on the last point of a line and, with two lines, its end label (module comment). */
function End(props: {
  readonly line: LineSeries;
  readonly count: number;
  readonly max: number;
  readonly at: number;
  readonly named: boolean;
}) {
  const { line, count, max, at, named } = props;
  const last = line.values.length - 1;
  if (last < 0) return null;
  const point = pointAt(last, line.values[last]!, count, max);
  const place: CSSProperties = { left: `${point.x}%`, top: `${point.y}%` };
  // the first line's label above its point, the others below; near the top or the bottom all go to the free side
  const above = point.y < 18 ? false : point.y > 82 ? true : at === 0;
  const left = point.x >= 50;
  return (
    <>
      <span
        className={`absolute h-1 w-1 -translate-x-1/2 -translate-y-1/2 rounded-full ${dotOf(at)}`}
        style={place}
        data-testid="calm.chart.dot"
      />
      {named && (
        <span
          className={`absolute whitespace-nowrap ${AXIS} ${left ? '-translate-x-full pr-2' : 'pl-2'} ${
            above ? '-translate-y-full pb-1' : 'pt-1'
          }`}
          style={place}
          data-testid="calm.chart.end"
        >
          {line.label}
        </span>
      )}
    </>
  );
}

export function LineChart(props: LineChartProps) {
  const { title, xLabels, yUnit, height, format = plainNumber, testId = 'calm.chart' } = props;
  const { series } = props;
  const max = chartMax(series);
  const count = pointCount(series, xLabels);
  const labels = shownLabels(xLabels.length);
  const named = series.length >= 2;
  const top = `${format(max)}${yUnit === undefined ? '' : ` ${yUnit}`}`;
  return (
    <figure className="m-0 min-w-0 px-4" data-testid={testId}>
      <div
        role="img"
        aria-label={title}
        className={`grid min-w-0 grid-cols-[auto_minmax(0,1fr)] grid-rows-[minmax(0,1fr)_24px] ${
          height === undefined ? 'h-[180px] md:h-[220px]' : ''
        }`}
        style={height === undefined ? undefined : { height }}
        data-testid={`${testId}.frame`}
      >
        <div
          className={`flex flex-col items-end justify-between pr-2 ${AXIS}`}
          aria-hidden="true"
          data-testid={`${testId}.y`}
        >
          <span>{top}</span>
          <span>0</span>
        </div>
        <div className="relative min-w-0" aria-hidden="true">
          <svg
            className="absolute inset-0 h-full w-full overflow-visible"
            viewBox="0 0 100 100"
            preserveAspectRatio="none"
            focusable="false"
            data-testid={`${testId}.plot`}
          >
            <line
              x1="0"
              y1="0"
              x2="100"
              y2="0"
              className="stroke-theme-border"
              strokeWidth="1"
              vectorEffect="non-scaling-stroke"
            />
            <line
              x1="0"
              y1="50"
              x2="100"
              y2="50"
              className="stroke-theme-border"
              strokeWidth="1"
              vectorEffect="non-scaling-stroke"
            />
            <line
              x1="0"
              y1="100"
              x2="100"
              y2="100"
              className="stroke-theme-border"
              strokeWidth="1"
              vectorEffect="non-scaling-stroke"
            />
            {/* the muted lines first, so the primary and the tertiary line stand on top of them */}
            {[...series.slice(2), ...series.slice(0, 2)].map((line) => {
              const at = series.indexOf(line);
              return <Line key={at} values={line.values} count={count} max={max} at={at} />;
            })}
          </svg>
          {series.map((line, at) => (
            <End key={at} line={line} count={count} max={max} at={at} named={named} />
          ))}
        </div>
        <div className={`relative col-start-2 ${AXIS}`} aria-hidden="true" data-testid={`${testId}.x`}>
          {labels.length > 0 && <span className="absolute left-0 top-1">{xLabels[labels[0]!]}</span>}
          {labels.length === 3 && (
            <span className="absolute left-1/2 top-1 -translate-x-1/2">{xLabels[labels[1]!]}</span>
          )}
          {labels.length > 1 && <span className="absolute right-0 top-1">{xLabels[labels.at(-1)!]}</span>}
        </div>
      </div>
    </figure>
  );
}
