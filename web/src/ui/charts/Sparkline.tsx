// A sparkline for small screens (06-web.md section 12.1, 08-monitoring.md section 6): every series as an SVG line in
// its colour on one scale (no chart library, nothing loaded), labelled with the newest value of each; gaps break the
// line. With a preview (`ChartPreview`, ADR-091 section 3d) the points lie on one time axis: the measured part solid up
// to the line "now", the foreseen part dashed as steps on the preview's background, a dot where a line reaches the top;
// the label is each line's value at now (`nowValues`; none where it has no figure now), named as now, and the caption
// of the preview. A bar chart (`ChartProps.bars`) draws a rectangle per bar instead of a line, several series stacked
// (`stacked`), on the time axis of the chart above when it shares one (`ChartAxis`). In its form over the full width
// (`ChartProps.fullSpark`: the two charts of the subscriptions, ADR-1189 section 11) the drawing spans the content width
// of its card, its lines stand on the shared time axis with and without a preview, and the names with their values stand
// below it, each beside its colour.
import '../../core/i18n/lazy/monitoring';
import { Fragment } from 'react';
import { type ChartData, lastValue } from '../../core/monitoring/series';
import { axisPlace, sparkBars, stacked } from './bars';
import { nowValues, topPoints } from './preview';
import { seriesColor, seriesDash, seriesMark, useChartColors } from './colors';
import type { ChartPreview, ChartProps } from './types';

/** The coordinates a sparkline is drawn in. */
interface Box {
  readonly width: number;
  readonly height: number;
}

/** The small drawing beside its label: its coordinates are its pixels. */
const SMALL: Box = { width: 120, height: 32 };
/** The drawing over the full width: stretched to the content width and `h-32` (128 px, lower than the plot of the wide
 *  screens' chart), so its coordinates are finer than the pixels of any screen it is drawn on. */
const FULL: Box = { width: 1200, height: 320 };
/** Room above and below the full drawing (3 px of its height), so a line at 0 % or 100 % is not cut in half. */
const PAD = 8;

/** The top of the scale of `series`: the largest value (at least 1 when all are 0 or missing). */
export const sparkMax = (series: readonly (readonly (number | null)[])[]): number =>
  Math.max(0, ...series.flatMap((values) => values.map((value) => value ?? 0))) || 1;

/** The x of an index when `count` points stand evenly over `width`, the first at its start and the last at its end. */
const evenly =
  (count: number, width: number) =>
  (index: number): number =>
    count > 1 ? (index * width) / (count - 1) : 0;

/** SVG path segments of `values` scaled into the sparkline box (top `max`, default their own largest value); a null
 *  value starts a new segment. `place`: the x of an index on a shared time axis (`axisPlace`); absent, the points
 *  stand evenly over the whole width. */
export function sparkPath(
  values: readonly (number | null)[],
  max = sparkMax([values]),
  box = SMALL,
  place: (index: number) => number = evenly(values.length, box.width),
): string {
  let path = '';
  let open = false;
  values.forEach((value, index) => {
    if (value === null) {
      open = false;
      return;
    }
    const x = place(index).toFixed(1);
    const y = (box.height - (value / max) * box.height).toFixed(1);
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
  box = SMALL,
): {
  readonly now: number;
  readonly measured: string[];
  readonly foreseen: string[];
  readonly dots: { readonly x: number; readonly y: number; readonly position: number }[];
} {
  const [first, last] = preview.span ?? [data.x[0]!, data.x.at(-1)!];
  const span = last - first;
  const px = (seconds: number) => (((seconds - first) / span) * box.width).toFixed(1);
  const py = (value: number) => (box.height - (value / max) * box.height).toFixed(1);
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

/** A dot of the drawing: a circle, or over the full width, where a circle would be stretched, the round end of a line
 *  without a length. */
function Dot({
  full,
  x,
  y,
  r,
  fill,
  part,
}: {
  readonly full: boolean;
  readonly x: number | string;
  readonly y: number | string;
  readonly r: number;
  readonly fill: string;
  readonly part?: string;
}) {
  if (!full) return <circle cx={x} cy={y} r={r} fill={fill} data-part={part} />;
  return (
    <path
      d={`M${x} ${y} h0.01`}
      stroke={fill}
      strokeWidth={2 * r}
      strokeLinecap="round"
      vectorEffect="non-scaling-stroke"
      data-part={part ?? 'dot'}
    />
  );
}

export function Sparkline(props: ChartProps & { readonly emptyLabel: string }) {
  const { series } = props.data;
  // the colours of the page's theme (`colors.ts`)
  const colors = useChartColors(props.palette);
  const dash = (index: number) =>
    props.palette === undefined || props.bars !== undefined ? undefined : seriesDash(colors, index);
  const max = props.yMax ?? sparkMax(series.map((item) => item.values));
  // labelled with the newest value of each line; with a preview its value at now (never an older or a foreseen one),
  // named as now, and the preview by its caption, so the dashes are not its only sign
  const shown =
    props.preview === undefined ? series.map((item) => lastValue(item.values)) : nowValues(props.data, props.preview);
  const values = shown.map(
    (value, index) => `${props.labels[index]}: ${value === null ? props.emptyLabel : props.format(value)}`,
  );
  const tail = props.preview === undefined ? '' : ` (${props.preview.now}) · ${props.preview.caption}`;
  const label = `${values.join(' · ')}${tail}`;
  const full = props.fullSpark === true;
  const box = full ? FULL : SMALL;
  // the lines keep their width in pixels when the drawing is stretched
  const stroke = full ? ({ vectorEffect: 'non-scaling-stroke' } as const) : {};
  // the background of the preview and the line "now", from the top of the drawing to its bottom
  const [top, bottom] = full ? [-PAD, box.height + PAD] : [0, box.height];
  const background = (now: number) => (
    <rect x={now} y={top} width={box.width - now} height={bottom - top} fill={colors.previewFill} data-part="ahead" />
  );
  const nowLine = (now: number) => (
    <line x1={now} x2={now} y1={top} y2={bottom} stroke={colors.now} data-part="now" {...stroke} />
  );
  const drawing = () => {
    if (props.bars !== undefined) {
      // a bar chart (`bars.ts`): the stacked bars of every series as one path in its colour, each over the ones before,
      // on the scale of the highest stack
      const tops = stacked(series.map((item) => item.values));
      const highest = props.yMax ?? sparkMax(tops);
      // on the time axis of the chart above, with its preview's background and its line "now" (`ChartAxis`)
      const { axis, bars } = props;
      const { x } = props.data;
      const at = (seconds: number) => axisPlace(seconds, axis!.span, box.width);
      const place = axis && ((index: number) => [at(x[index]!), at(x[index]! + bars)] as const);
      const now = axis?.ahead === undefined ? null : at(axis.ahead.from);
      return (
        <>
          {now !== null && background(now)}
          {series.map((item, index) => (
            <path
              key={item.metric}
              d={sparkBars(tops[index]!, highest, box.width, box.height, place)}
              fill={seriesColor(colors, index)}
              data-part="bars"
            />
          ))}
          {now !== null && nowLine(now)}
        </>
      );
    }
    if (props.preview === undefined) {
      // over the full width the points stand on the shared time axis (`ChartAxis`), so a time has the same x as in the
      // chart that shares it; the small drawing spreads them over its width, whatever its axis
      const { axis } = props;
      const place =
        full && axis !== undefined
          ? (index: number) => axisPlace(props.data.x[index]!, axis.span, box.width)
          : evenly(props.data.x.length, box.width);
      return series.flatMap((item, index) => [
        <path
          key={item.metric}
          d={sparkPath(item.values, max, box, place)}
          fill="none"
          stroke={seriesColor(colors, index)}
          strokeWidth="2"
          strokeDasharray={dash(index)?.join(' ')}
          {...stroke}
        />,
        // with `isolated`, a point between two gaps is a dot: a path of one point draws nothing
        ...(props.isolated === true
          ? isolatedIndices(item.values).map((at) => (
              <Dot
                key={`${item.metric}:${at}`}
                full={full}
                x={place(at).toFixed(1)}
                y={(box.height - (item.values[at]! / max) * box.height).toFixed(1)}
                r={2}
                fill={seriesColor(colors, index)}
                part="isolated"
              />
            ))
          : []),
      ]);
    }
    const ahead = sparkAhead(props.data, props.preview, max, box);
    return (
      <>
        {background(ahead.now)}
        {series.flatMap((item, index) => [
          <path
            key={item.metric}
            d={ahead.measured[index]}
            fill="none"
            stroke={seriesColor(colors, index)}
            strokeWidth="2"
            {...stroke}
          />,
          <path
            key={`${item.metric}:ahead`}
            d={ahead.foreseen[index]}
            fill="none"
            stroke={seriesColor(colors, index)}
            strokeWidth="2"
            strokeDasharray="4 3"
            data-part="preview"
            {...stroke}
          />,
        ])}
        {nowLine(ahead.now)}
        {ahead.dots.map((dot) => (
          <Dot
            key={`dot:${dot.position}`}
            full={full}
            x={dot.x}
            y={dot.y}
            r={2.5}
            fill={seriesColor(colors, dot.position)}
          />
        ))}
      </>
    );
  };
  if (full)
    return (
      <div className="flex min-w-0 flex-col gap-2" data-testid="monitoring.chart.sparkline">
        <svg
          viewBox={`0 ${top} ${box.width} ${bottom - top}`}
          preserveAspectRatio="none"
          className="block h-32 w-full"
          role="img"
          aria-label={label}
        >
          {drawing()}
        </svg>
        {/* the names with their values, each beside its colour in the drawing */}
        <p className="text-sm tabular-nums">
          {values.map((value, index) => (
            <Fragment key={series[index]!.metric}>
              {index > 0 && ' · '}
              <span
                aria-hidden="true"
                className="mr-1 inline-block h-2.5 w-2.5"
                style={{ background: seriesMark(seriesColor(colors, index), dash(index)) }}
              />
              {value}
            </Fragment>
          ))}
          {tail}
        </p>
      </div>
    );
  return (
    <div className="flex items-center gap-2" data-testid="monitoring.chart.sparkline">
      <svg
        viewBox={`0 0 ${box.width} ${box.height}`}
        width={box.width}
        height={box.height}
        role="img"
        aria-label={label}
      >
        {drawing()}
      </svg>
      <span className="text-sm tabular-nums">{label}</span>
    </div>
  );
}
