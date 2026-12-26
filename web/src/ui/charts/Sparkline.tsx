// A sparkline for small screens (06-web.md section 12.1, 08-monitoring.md section 6): every series as an SVG line in
// its colour on one scale (no chart library, nothing loaded), labelled with the newest value of each; gaps break the
// line. With a preview (`ChartPreview`, ADR-091 section 3d) the points lie on one time axis: the measured part solid up
// to the line "now", the foreseen part dashed as steps on the preview's background, a dot where a line reaches the top;
// the label is each line's value at now (`nowValues`; none where it has no figure now), named as now, and the caption
// of the preview. A bar chart (`ChartProps.bars`) draws a rectangle per bar instead of a line, several series stacked
// (`stacked`), on the time axis of the chart above when it shares one (`ChartAxis`).
import '../../core/i18n/lazy/monitoring';
import { type ChartData, lastValue } from '../../core/monitoring/series';
import { axisPlace, sparkBars, stacked } from './bars';
import { nowValues, topPoints } from './preview';
import { seriesColor, useChartColors } from './colors';
import type { ChartPreview, ChartProps } from './types';

const WIDTH = 120;
const HEIGHT = 32;
/** The box of every sparkline: never narrower for a long label beside it, so two of them below each other on one time
 *  axis keep the same width. */
const BOX = {
  viewBox: `0 0 ${WIDTH} ${HEIGHT}`,
  width: WIDTH,
  height: HEIGHT,
  className: 'shrink-0',
  role: 'img',
} as const;

/** The top of the scale of `series`: the largest value (at least 1 when all are 0 or missing). */
export const sparkMax = (series: readonly (readonly (number | null)[])[]): number =>
  Math.max(0, ...series.flatMap((values) => values.map((value) => value ?? 0))) || 1;

/** SVG path segments of `values` scaled into the sparkline box (top `max`, default their own largest value); a null
 *  value starts a new segment. */
export function sparkPath(values: readonly (number | null)[], max = sparkMax([values])): string {
  const step = values.length > 1 ? WIDTH / (values.length - 1) : 0;
  let path = '';
  let open = false;
  values.forEach((value, index) => {
    if (value === null) {
      open = false;
      return;
    }
    const x = (index * step).toFixed(1);
    const y = (HEIGHT - (value / max) * HEIGHT).toFixed(1);
    path += `${open ? 'L' : 'M'}${x} ${y} `;
    open = true;
  });
  return path.trim();
}

/** The indices of the points that stand between two gaps (or a gap and an end): a value whose neighbours are null or
 *  missing. A line draws nothing for such a point, so a chart with `isolated` gives it a dot. */
export function isolatedIndices(values: readonly (number | null | undefined)[]): number[] {
  const alone = (at: number) => at < 0 || at >= values.length || values[at] == null;
  return values.flatMap((value, at) => (value != null && alone(at - 1) && alone(at + 1) ? [at] : []));
}

/**
 * The paths of a sparkline with a preview (`ChartPreview`, ADR-091 section 3d) on one time axis – the preview's `span`,
 * else from the first to the last point: per series the measured part up to now (a null value starts a new segment)
 * and the foreseen part from now on as steps (a value holds until the next point), the x of now, and a dot where a
 * series first reaches the top (`topPoints`). A point before the span's start (the step that holds its left end) lies
 * left of the box: the SVG cuts its segment at the left edge.
 */
export function sparkAhead(
  data: ChartData,
  preview: ChartPreview,
  max: number,
): {
  readonly now: number;
  readonly measured: string[];
  readonly foreseen: string[];
  readonly dots: { readonly x: number; readonly y: number; readonly position: number }[];
} {
  const [first, last] = preview.span ?? [data.x[0]!, data.x.at(-1)!];
  const span = last - first;
  const px = (seconds: number) => (((seconds - first) / span) * WIDTH).toFixed(1);
  const py = (value: number) => (HEIGHT - (value / max) * HEIGHT).toFixed(1);
  const part = (values: readonly (number | null)[], inPart: (seconds: number) => boolean, step: boolean) => {
    let path = '';
    let open = false;
    values.forEach((value, index) => {
      const seconds = data.x[index]!;
      if (!inPart(seconds)) return;
      if (value === null) {
        open = false;
        return;
      }
      path += open
        ? step
          ? `H${px(seconds)} V${py(value)} `
          : `L${px(seconds)} ${py(value)} `
        : `M${px(seconds)} ${py(value)} `;
      open = true;
    });
    return path.trim();
  };
  return {
    now: Number(px(preview.from)),
    measured: data.series.map((item) => part(item.values, (seconds) => seconds <= preview.from, false)),
    foreseen: data.series.map((item) => part(item.values, (seconds) => seconds >= preview.from, true)),
    dots: topPoints(data, preview).map((dot) => ({
      x: Number(px(dot.x)),
      y: Number(py(preview.top)),
      position: dot.position,
    })),
  };
}

export function Sparkline(props: ChartProps & { readonly emptyLabel: string }) {
  const { series } = props.data;
  // the colours of the page's theme (`colors.ts`)
  const colors = useChartColors(props.palette);
  const max = props.yMax ?? sparkMax(series.map((item) => item.values));
  // labelled with the newest value of each line; with a preview its value at now (never an older or a foreseen one),
  // named as now, and the preview by its caption, so the dashes are not its only sign
  const shown =
    props.preview === undefined ? series.map((item) => lastValue(item.values)) : nowValues(props.data, props.preview);
  const values = shown
    .map((value, index) => `${props.labels[index]}: ${value === null ? props.emptyLabel : props.format(value)}`)
    .join(' · ');
  const label = props.preview === undefined ? values : `${values} (${props.preview.now}) · ${props.preview.caption}`;
  if (props.bars !== undefined) {
    // a bar chart (`bars.ts`): the stacked bars of every series as one path in its colour, each over the ones before,
    // on the scale of the highest stack
    const tops = stacked(series.map((item) => item.values));
    const top = props.yMax ?? sparkMax(tops);
    // on the time axis of the chart above, with its preview's background and its line "now" (`ChartAxis`)
    const { axis, bars } = props;
    const { x } = props.data;
    const at = (seconds: number) => axisPlace(seconds, axis!.span, WIDTH);
    const place = axis && ((index: number) => [at(x[index]!), at(x[index]! + bars)] as const);
    const now = axis?.ahead === undefined ? null : at(axis.ahead.from);
    return (
      <div className="flex items-center gap-2" data-testid="monitoring.chart.sparkline">
        <svg {...BOX} aria-label={label}>
          {now !== null && (
            <rect x={now} y={0} width={WIDTH - now} height={HEIGHT} fill={colors.previewFill} data-part="ahead" />
          )}
          {series.map((item, index) => (
            <path
              key={item.metric}
              d={sparkBars(tops[index]!, top, WIDTH, HEIGHT, place)}
              fill={seriesColor(colors, index)}
              data-part="bars"
            />
          ))}
          {now !== null && <line x1={now} x2={now} y1={0} y2={HEIGHT} stroke={colors.now} data-part="now" />}
        </svg>
        <span className="text-sm tabular-nums">{label}</span>
      </div>
    );
  }
  const ahead = props.preview === undefined ? null : sparkAhead(props.data, props.preview, max);
  return (
    <div className="flex items-center gap-2" data-testid="monitoring.chart.sparkline">
      <svg {...BOX} aria-label={label}>
        {ahead === null
          ? series.flatMap((item, index) => [
              <path
                key={item.metric}
                d={sparkPath(item.values, max)}
                fill="none"
                stroke={seriesColor(colors, index)}
                strokeWidth="2"
              />,
              // with `isolated`, a point between two gaps is a dot: a path of one point draws nothing
              ...(props.isolated === true
                ? isolatedIndices(item.values).map((at) => (
                    <circle
                      key={`${item.metric}:${at}`}
                      cx={(item.values.length > 1 ? (at * WIDTH) / (item.values.length - 1) : 0).toFixed(1)}
                      cy={(HEIGHT - (item.values[at]! / max) * HEIGHT).toFixed(1)}
                      r={2}
                      fill={seriesColor(colors, index)}
                      data-part="isolated"
                    />
                  ))
                : []),
            ])
          : [
              <rect
                key="ahead"
                x={ahead.now}
                y={0}
                width={WIDTH - ahead.now}
                height={HEIGHT}
                fill={colors.previewFill}
              />,
              ...series.flatMap((item, index) => [
                <path
                  key={item.metric}
                  d={ahead.measured[index]}
                  fill="none"
                  stroke={seriesColor(colors, index)}
                  strokeWidth="2"
                />,
                <path
                  key={`${item.metric}:ahead`}
                  d={ahead.foreseen[index]}
                  fill="none"
                  stroke={seriesColor(colors, index)}
                  strokeWidth="2"
                  strokeDasharray="4 3"
                  data-part="preview"
                />,
              ]),
              <line key="now" x1={ahead.now} x2={ahead.now} y1={0} y2={HEIGHT} stroke={colors.now} />,
              ...ahead.dots.map((dot) => (
                <circle
                  key={`dot:${dot.position}`}
                  cx={dot.x}
                  cy={dot.y}
                  r={2.5}
                  fill={seriesColor(colors, dot.position)}
                />
              )),
            ]}
      </svg>
      <span className="text-sm tabular-nums">{label}</span>
    </div>
  );
}
