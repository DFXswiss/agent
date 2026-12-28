// The drawing of a chart below the wide breakpoint (06-web.md section 12.1, 08-monitoring.md section 6, ADR-3670): every
// series as an SVG line in its colour on one scale (no chart library, nothing loaded), across the content width of its
// card and 128 px high (lower in a compact card), never a small drawing beside a label. A row above the drawing names
// its value range from 0 to the top of its scale, a row below it the start and the end of its time axis (`xRange`, the
// axis of the wide chart), and hairlines mark the top and 0. Every point stands at its time on that axis, so a time has
// the same x as in a chart that shares the axis (`ChartAxis`); gaps break the line, and a point without a neighbour in
// its line is a dot in every chart, so a series with one value is never invisible (`isolatedIndices`, ADR-3670 point 7;
// `ChartProps.isolated` asks for it only on the wide chart). With a preview (`ChartPreview`, ADR-091 section 3d) the
// measured part is solid up to the line "now", the foreseen part dashed as steps on the preview's background, with a
// point alone in its part as a dot (`aloneInParts`) and a dot where a line reaches the top; each
// line is named with its value at now (`nowValues`; none where it has no figure now), named as now, and the caption of
// the preview. A bar chart (`ChartProps.bars`) draws a rectangle per bar instead of a line, several series stacked
// (`stacked`), up to the end of the last bar. The names with their values stand below the drawing, each beside its
// colour; a compact card names only the values, at the right of the value range. A screen reader hears the drawing's name once: the names,
// the value range and the time range, while the visible rows are hidden from it.
import '../../core/i18n/lazy/monitoring';
import { Fragment } from 'react';
import { type ChartData, lastValue } from '../../core/monitoring/series';
import { axisPlace, sparkBars, stacked } from './bars';
import { nowValues, topPoints } from './preview';
import { timePlace, xRange } from './range';
import { seriesColor, seriesDash, seriesMark, useChartColors } from './colors';
import type { ChartPreview, ChartProps } from './types';

/** The coordinates a drawing is drawn in. */
interface Box {
  readonly width: number;
  readonly height: number;
}

/** The drawing's coordinates: stretched to the content width of its card and to its height (`DRAWING_HEIGHT`), so they are
 *  finer than the pixels of any screen it is drawn on. */
export const BOX: Box = { width: 1200, height: 320 };
/** Room above and below the drawing (3 px of its height), so a line at 0 or at the top is not cut in half. */
const PAD = 8;

/** The height of the drawing in CSS pixels: 128 px (`h-32`), in a compact card (the platform overview, two charts at
 *  the top of a landing page that keeps the height of calm rule C2) 64 px (`h-16`), measured on the phone. */
export const DRAWING_HEIGHT = { full: 'h-32', compact: 'h-16' } as const;

/** The text of the axes: as the wide chart's, 11 px monospace in the tertiary text colour. */
const AXIS = 'font-mono text-[11px] leading-4 text-theme-text-subtle';

/** The top of the scale of `series`: the largest value (at least 1 when all are 0 or missing). */
export const sparkMax = (series: readonly (readonly (number | null)[])[]): number =>
  Math.max(0, ...series.flatMap((values) => values.map((value) => value ?? 0))) || 1;

/** SVG path segments of `values` scaled into `box` (top `max`); a null value starts a new segment. `place`: the x of
 *  an index, the time of its point on the chart's axis (`timePlace`). */
export function sparkPath(
  values: readonly (number | null)[],
  max: number,
  box: Box,
  place: (index: number) => number,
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
 *  missing. A line draws nothing for such a point, so the narrow drawing always gives it a dot, and the wide chart with
 *  `isolated`. */
export function isolatedIndices(values: readonly (number | null | undefined)[]): number[] {
  const alone = (at: number) => at < 0 || at >= values.length || values[at] == null;
  return values.flatMap((value, at) => (value != null && alone(at - 1) && alone(at + 1) ? [at] : []));
}

/** The indices of the points of a line with a preview that no part draws a line through: the measured part (up to
 *  `from`) and the foreseen part (from `from` on) are two paths, so a point counts as alone where it has no neighbour
 *  with a value in any part it belongs to; the point at `from` belongs to both and is alone only when it is in both. */
export function aloneInParts(values: readonly (number | null)[], x: readonly number[], from: number): number[] {
  const parts = [(at: number) => x[at]! <= from, (at: number) => x[at]! >= from];
  const near = (at: number, inPart: (at: number) => boolean) =>
    at >= 0 && at < values.length && inPart(at) && values[at] != null;
  return values.flatMap((value, at) =>
    value != null &&
    parts.every((inPart) => !inPart(at) || (!near(at - 1, inPart) && !near(at + 1, inPart)))
      ? [at]
      : [],
  );
}

/**
 * The paths of a drawing with a preview (`ChartPreview`, ADR-091 section 3d) on the time axis `span` (absent, the
 * preview's `span`, else from the first to the last point): per series the measured part up to now (a null value starts
 * a new segment) and the foreseen part from now on as steps (a value holds until the next point), the x of now, and a
 * dot where a series first reaches the top (`topPoints`). A point before the span's start (the step that holds its left
 * end) lies left of the box: the SVG cuts its segment at the left edge.
 */
export function sparkAhead(
  data: ChartData,
  preview: ChartPreview,
  max: number,
  box: Box = BOX,
  span: readonly [number, number] = preview.span ?? [data.x[0]!, data.x.at(-1)!],
): {
  readonly now: number;
  readonly measured: string[];
  readonly foreseen: string[];
  readonly dots: { readonly x: number; readonly y: number; readonly position: number }[];
} {
  const px = (seconds: number) => timePlace(seconds, span, box.width).toFixed(1);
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

/** What the rows of the scale name: the value range from 0 to `top` (`formatAxis`, else `format` where it names a value
 *  with nothing) and the start and the end of the time axis `span` as the wide chart's axis writes them. */
export function scaleTexts(
  props: Pick<ChartProps, 'format' | 'formatAxis' | 'formatTick'>,
  top: number,
  [from, to]: readonly [number, number],
): { readonly values: string; readonly start: string; readonly end: string } {
  const value = (at: number) => props.formatAxis?.(at) || props.format(at);
  // the ends of an axis longer than half a day lie on two dates as a rule (a day back from now): they are written as a
  // tick of an axis beyond a day, which names the date, so "11:05 – 11:00" never reads as a time running backwards
  const span = to - from > DATED ? Math.max(to - from, DAY + 1) : to - from;
  return {
    values: range(value(0), value(top)),
    start: props.formatTick(from, span),
    end: props.formatTick(to, span),
  };
}

/** The value range from `low` to `high`, its unit written once at its end where both name the same one after their
 *  number ("0–100 %", "0.00–4.50 core hours"), so the row stays short enough for the values beside it in a compact
 *  card; else both as they are ("0 B–1.6 GB"). */
export function range(low: string, high: string): string {
  const [a, b] = [UNIT_AFTER.exec(low), UNIT_AFTER.exec(high)];
  return a !== null && b !== null && a[2] !== '' && a[2] === b[2] ? `${a[1]}–${high}` : `${low}–${high}`;
}

/** A number and the unit after it (no digit in the unit). */
const UNIT_AFTER = /^(.*\d)(\D*)$/;

/** An axis longer than this names the date of its two ends (`scaleTexts`). */
const DATED = 12 * 3600;
/** A day in seconds: `formatTick` names the date of a tick of an axis longer than this. */
const DAY = 86_400;

/** A dot of the drawing: the round end of a line without a length, which keeps its size where a circle would be
 *  stretched with the drawing. */
function Dot({
  x,
  y,
  r,
  fill,
  part,
}: {
  readonly x: number | string;
  readonly y: number | string;
  readonly r: number;
  readonly fill: string;
  readonly part?: string;
}) {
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

export function Sparkline(
  props: ChartProps & {
    readonly emptyLabel: string;
    /** A compact card (`Chart`): the lower drawing, and the names with their values at the right of the value range. */
    readonly compact?: boolean;
  },
) {
  const { series, x } = props.data;
  const compact = props.compact === true;
  // the colours of the page's theme (`colors.ts`)
  const colors = useChartColors(props.palette);
  const dash = (index: number) =>
    props.palette === undefined || props.bars !== undefined ? undefined : seriesDash(colors, index);
  // the time axis of the wide chart: shared, the preview's, up to the end of the last bar, else the points'
  const span = xRange(props.preview, x[0] ?? 0, x.at(-1) ?? 0, props.bars, props.axis);
  // the top of the scale: the fixed one, else the largest value or the highest stack of bars
  const tops = props.bars === undefined ? null : stacked(series.map((item) => item.values));
  const max = props.yMax ?? sparkMax(tops ?? series.map((item) => item.values));
  // named with the newest value of each line; with a preview its value at now (never an older or a foreseen one),
  // named as now, and the preview by its caption, so the dashes are not its only sign
  const shown =
    props.preview === undefined ? series.map((item) => lastValue(item.values)) : nowValues(props.data, props.preview);
  const values = shown.map(
    (value, index) => `${props.labels[index]}: ${value === null ? props.emptyLabel : props.format(value)}`,
  );
  const tail = props.preview === undefined ? '' : ` (${props.preview.now}) · ${props.preview.caption}`;
  const scale = scaleTexts(props, max, span);
  const times = span[1] <= span[0] ? scale.start : `${scale.start} – ${scale.end}`;
  // what a screen reader hears, once: the names with their values, the value range and the time range
  const label = `${values.join(' · ')}${tail} · ${scale.values} · ${times}`;
  const box = BOX;
  // the lines keep their width in pixels when the drawing is stretched
  const stroke = { vectorEffect: 'non-scaling-stroke' } as const;
  // the background of the preview and the line "now", from the top of the drawing to its bottom
  const [top, bottom] = [-PAD, box.height + PAD];
  // the hairlines stand on the preview's background, never below it
  const background = (now: number) => (
    <>
      <rect x={now} y={top} width={box.width - now} height={bottom - top} fill={colors.previewFill} data-part="ahead" />
      {hairlines()}
    </>
  );
  const ahead = props.preview !== undefined || (tops !== null && props.axis?.ahead !== undefined);
  const nowLine = (now: number) => (
    <line x1={now} x2={now} y1={top} y2={bottom} stroke={colors.now} data-part="now" {...stroke} />
  );
  // the hairlines of the top and of 0
  const hairline = (y: number) => (
    <line
      x1={0}
      x2={box.width}
      y1={y}
      y2={y}
      stroke={colors.hairline}
      strokeWidth="1"
      data-part="hairline"
      {...stroke}
    />
  );
  const hairlines = () => (
    <>
      {hairline(0)}
      {hairline(box.height)}
    </>
  );
  const drawing = () => {
    if (tops !== null) {
      // a bar chart (`bars.ts`): the stacked bars of every series as one path in its colour, each over the ones before,
      // on the scale of the highest stack, every bar from its time to its end on the time axis
      const bars = props.bars!;
      const at = (seconds: number) => axisPlace(seconds, span, box.width);
      const place = (index: number) => [at(x[index]!), at(x[index]! + bars)] as const;
      // the preview of the chart above, with its background and its line "now" (`ChartAxis`)
      const ahead = props.axis?.ahead;
      const now = ahead === undefined ? null : at(ahead.from);
      return (
        <>
          {now !== null && background(now)}
          {series.map((item, index) => (
            <path
              key={item.metric}
              d={sparkBars(tops[index]!, max, box.width, box.height, place)}
              fill={seriesColor(colors, index)}
              data-part="bars"
            />
          ))}
          {now !== null && nowLine(now)}
        </>
      );
    }
    if (props.preview === undefined) {
      // every point at its time on the axis, so a time has the same x as in the chart that shares it
      const place = (index: number) => timePlace(x[index]!, span, box.width);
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
        // a point between two gaps is a dot in every line: a path of one point draws nothing
        ...isolatedIndices(item.values).map((at) => (
          <Dot
            key={`${item.metric}:${at}`}
            x={place(at).toFixed(1)}
            y={(box.height - (item.values[at]! / max) * box.height).toFixed(1)}
            r={2}
            fill={seriesColor(colors, index)}
            part="isolated"
          />
        )),
      ]);
    }
    const ahead = sparkAhead(props.data, props.preview, max, box, span);
    const from = props.preview.from;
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
          // a point that neither part draws a line through is a dot at its time
          ...aloneInParts(item.values, x, from).map((at) => (
            <Dot
              key={`${item.metric}:${at}`}
              x={timePlace(x[at]!, span, box.width).toFixed(1)}
              y={(box.height - (item.values[at]! / max) * box.height).toFixed(1)}
              r={2}
              fill={seriesColor(colors, index)}
              part="isolated"
            />
          )),
        ])}
        {nowLine(ahead.now)}
        {ahead.dots.map((dot) => (
          <Dot key={`dot:${dot.position}`} x={dot.x} y={dot.y} r={2.5} fill={seriesColor(colors, dot.position)} />
        ))}
      </>
    );
  };
  // the names with their values, each beside its colour in the drawing; a compact card names only the values, since
  // the name of its line repeats the card's title and the row beside the value range has no room for both
  const named = compact ? shown.map((value) => (value === null ? props.emptyLabel : props.format(value))) : values;
  const names = (
    <>
      {named.map((value, index) => (
        <Fragment key={series[index]!.metric}>
          {index > 0 && ' · '}
          <span
            className="mr-1 inline-block h-2.5 w-2.5"
            style={{ background: seriesMark(seriesColor(colors, index), dash(index)) }}
          />
          {value}
        </Fragment>
      ))}
      {tail}
    </>
  );
  return (
    <div
      // a compact card sets its rows directly against the drawing, whose own room (`PAD`) keeps them apart
      className={`flex min-w-0 flex-col ${compact ? 'gap-0' : 'gap-1'}`}
      data-testid="monitoring.chart.sparkline"
      data-compact={compact ? 'true' : undefined}
    >
      <div
        // where the value range and the values do not fit one line, the values wrap below it: never cut off
        className={`flex min-w-0 flex-wrap items-baseline justify-between gap-x-2 ${AXIS}`}
        aria-hidden="true"
        data-testid="monitoring.chart.scale.values"
      >
        <span className="shrink-0" data-part="range">
          {scale.values}
        </span>
        {compact && (
          <span className="ml-auto min-w-0 text-right font-sans text-xs tabular-nums text-theme-text">{names}</span>
        )}
      </div>
      <svg
        viewBox={`0 ${top} ${box.width} ${bottom - top}`}
        preserveAspectRatio="none"
        className={`block w-full ${compact ? DRAWING_HEIGHT.compact : DRAWING_HEIGHT.full}`}
        role="img"
        aria-label={label}
      >
        {!ahead && hairlines()}
        {drawing()}
      </svg>
      <div
        className={`flex min-w-0 justify-between gap-2 ${AXIS}`}
        aria-hidden="true"
        data-testid="monitoring.chart.scale.times"
      >
        {span[1] <= span[0] ? (
          <span className="mx-auto">{scale.start}</span>
        ) : (
          <>
            <span data-part="start">{scale.start}</span>
            <span data-part="end">{scale.end}</span>
          </>
        )}
      </div>
      {!compact && (
        <p className="text-sm tabular-nums" aria-hidden="true" data-testid="monitoring.chart.names">
          {names}
        </p>
      )}
    </div>
  );
}
