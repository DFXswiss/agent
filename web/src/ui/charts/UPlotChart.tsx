// A uPlot time-series chart (06-web.md sections 2.1 and 9.1), loaded lazily with its own chunk. uPlot draws on a
// canvas and sets sizes through the CSSOM (allowed by the CSP of 03-api.md section 1); its stylesheet is a static file
// of this chunk (section 10.2, no runtime `<style>`). The legend is uPlot's, one entry per
// series – its colour and its name, a click hides and shows it –, without values (`legendPlugin`); the tooltip
// (an element of uPlot's cursor layer, so its position is the cursor's) follows the cursor with the bucket time and the
// values; axis ticks use the active locale (24-hour times). The chart follows the width of its container and is built
// again only when its labels, its top, its preview's presence or texts or the colours of the page's theme (`colors.ts`)
// change (the formatters are read from the newest
// props); new points – a new read, or a preview that moves with the page's clock – are set into it (`setData`), so the
// tooltip, the series hidden in the legend and the canvas stay. With a preview
// (`ChartPreview`, ADR-091 section 3d) every series has a second, dashed and stepped part from now on (hidden and
// shown with its series), the preview's area its background, caption and the line "now", and the time axis the
// preview's `span` when it has one ("now" in its middle, set again with the points). Every tick of the time axis gets
// the room of its label (`tickSpace`), so labels never overlap; the value axis is as wide as its widest label
// (`yAxisSize`), so no label is cut, and as wide as the one of the chart it shares its time axis with
// (`ChartAxis.gutter`), so both plots begin and end at the same x. A bar chart (`ChartProps.bars`, `bars.ts`) draws filled
// bars from each point on up to the end of the last one, several series stacked (`stacked`; the tooltip names
// each series' own value), its tooltip names the bar the cursor is in (none beside the bars), its time axis may be the
// one of the chart above it (`ChartProps.axis`), and it takes the focus: the arrow keys, Page Up and Page Down (a day),
// Home and End choose a bar on the time axis (`shownBars`), whose tooltip shows and is read out
// (a live region); a click that focuses it leaves the cursor to the mouse.
import '../../core/i18n/lazy/monitoring';
import { type KeyboardEvent, useEffect, useLayoutEffect, useRef } from 'react';
import uPlot from 'uplot';
import 'uplot/dist/uPlot.min.css';
import { barAt, barIndex, barKey, barRange, shownBars, stacked } from './bars';
import { fitting, pointTime, splitAt, stepIndex, topPoints } from './preview';
import { type ChartColors, lineColor, seriesDash, seriesMark, useChartColors } from './colors';
import type { AxisGutter } from './gutter';
import { isolatedIndices } from './Sparkline';
import type { ChartAxis, ChartProps } from './types';

export const HEIGHT = 200;

/** The point the cursor at `seconds` stands on: in a bar chart the bar it is in (`barIndex`), else as `stepIndex`. */
export function pointIndex(
  x: ArrayLike<number>,
  seconds: number,
  props: Pick<ChartProps, 'bars' | 'preview'>,
  closest: number,
): number {
  return props.bars === undefined ? stepIndex(x, seconds, props.preview, closest) : barIndex(x, seconds, closest);
}

function tooltipPlugin(current: { readonly current: ChartProps }, tooltip: HTMLDivElement): uPlot.Plugin {
  return {
    hooks: {
      setCursor: (plot) => {
        const props = current.current;
        const closest = plot.cursor.idx;
        if (typeof closest !== 'number') {
          tooltip.hidden = true;
          return;
        }
        // in the preview the step the cursor is in (a value holds until the next point), in a bar chart the bar it is
        // in (none beside the bars, on an axis shared with the chart above), else the nearest point
        const at = plot.posToVal(plot.cursor.left!, 'x');
        const index =
          props.bars === undefined
            ? stepIndex(plot.data[0], at, props.preview, closest)
            : barAt(plot.data[0], at, props.bars);
        if (index === null) {
          tooltip.hidden = true;
          return;
        }
        const seconds = plot.data[0][index]!;
        const lines = [pointTime(seconds, props.preview, props.formatTime(seconds))];
        props.data.series.forEach((series, position) => {
          const value = series.values[index];
          lines.push(`${props.labels[position]}: ${typeof value === 'number' ? props.format(value) : '–'}`);
        });
        const total = props.totals?.values[index];
        if (props.totals !== undefined) {
          lines.push(`${props.totals.label}: ${typeof total === 'number' ? props.format(total) : '–'}`);
        }
        tooltip.textContent = lines.join('\n');
        tooltip.hidden = false;
        tooltip.style.left = `${Math.round(plot.cursor.left as number) + 8}px`;
        tooltip.style.top = `${Math.round(plot.cursor.top as number) + 8}px`;
      },
    },
  };
}

/** The font of the texts drawn on the canvas, in canvas pixels. */
const font = (bold: boolean) => `${bold ? '600' : '400'} ${Math.round(12 * uPlot.pxRatio)}px system-ui, sans-serif`;

/** The monospace of the design's axis text (11 px), in CSS pixels. */
const MONO = '"Source Code Pro", ui-monospace, SFMono-Regular, Menlo, monospace';
/** The axis text of the line style, in canvas pixels. */
const axisFont = () => `400 ${Math.round(11 * uPlot.pxRatio)}px ${MONO}`;

/** The three places of the design's axes (06-web.md section 12.3a, "Charts"): the start, the middle and the end. */
export const threeSplits = (min: number, max: number): number[] => [min, (min + max) / 2, max];

/** The x labels of the line style: the first at the left edge of the plot, the middle one centred, the last at the
 *  right edge, so none passes the edge of the canvas; 11 px monospace in the tertiary colour, in the 24 px gutter. */
function edgeLabelsPlugin(current: { readonly current: ChartProps }, colors: ChartColors): uPlot.Plugin {
  return {
    hooks: {
      draw: (plot) => {
        const { min, max } = plot.scales.x!;
        if (min === undefined || max === undefined || min === null || max === null) return;
        const { ctx } = plot;
        const { left, top, width, height } = plot.bbox;
        const ratio = uPlot.pxRatio;
        ctx.save();
        ctx.font = axisFont();
        ctx.fillStyle = colors.label;
        ctx.textBaseline = 'top';
        const y = top + height + 6 * ratio;
        const span = max - min;
        const at: [number, CanvasTextAlign, number][] = [
          [min, 'left', left],
          [(min + max) / 2, 'center', left + width / 2],
          [max, 'right', left + width],
        ];
        for (const [value, align, x] of at) {
          ctx.textAlign = align;
          ctx.fillText(current.current.formatTick(value, span), x, y);
        }
        ctx.restore();
      },
    },
  };
}

/** The dot of 4 px on the last measured point of every shown line (the design's line style); none for bars. */
function lastDotPlugin(stroke: (index: number) => string, ahead: boolean): uPlot.Plugin {
  return {
    hooks: {
      draw: (plot) => {
        const { ctx } = plot;
        const ratio = uPlot.pxRatio;
        ctx.save();
        plot.series.forEach((series, index) => {
          // the measured part of a line (with a preview every second series is the foreseen part)
          if (index === 0 || series.show === false || (ahead && index % 2 === 0)) return;
          const values = plot.data[index]!;
          let last = values.length - 1;
          while (last >= 0 && typeof values[last] !== 'number') last -= 1;
          if (last < 0) return;
          ctx.fillStyle = stroke(ahead ? (index - 1) >> 1 : index - 1);
          ctx.beginPath();
          ctx.arc(
            plot.valToPos(plot.data[0][last]!, 'x', true),
            plot.valToPos(values[last] as number, 'y', true),
            2 * ratio,
            0,
            2 * Math.PI,
          );
          ctx.fill();
        });
        ctx.restore();
      },
    },
  };
}

/** The light background of a preview, from `from` to the right end of the chart. */
function drawArea(plot: uPlot, from: number, colors: ChartColors): void {
  const { left, top, width, height } = plot.bbox;
  const x = plot.valToPos(from, 'x', true);
  plot.ctx.fillStyle = colors.previewFill;
  plot.ctx.fillRect(x, top, left + width - x, height);
}

/** The line "now" at `from` with its label. */
function drawNow(
  plot: uPlot,
  { from, now }: { readonly from: number; readonly now: string },
  colors: ChartColors,
): void {
  const { ctx } = plot;
  const { left, top, width, height } = plot.bbox;
  const ratio = uPlot.pxRatio;
  const x = plot.valToPos(from, 'x', true);
  ctx.strokeStyle = colors.now;
  ctx.lineWidth = 1.5 * ratio;
  ctx.beginPath();
  ctx.moveTo(x, top);
  ctx.lineTo(x, top + height);
  ctx.stroke();
  // a text starts right of the line "now" (uPlot leaves the alignment of the last axis it drew)
  ctx.textAlign = 'left';
  ctx.textBaseline = 'middle';
  ctx.font = font(true);
  ctx.fillStyle = colors.now;
  const label = fitting([now], left + width - x - 12 * ratio, (text) => ctx.measureText(text).width);
  ctx.fillText(label, x + 6 * ratio, top + 14 * ratio);
}

/** The preview of the chart above (`ChartAxis.ahead`): its background and its line "now", nothing while there is none. */
function aheadPlugin(current: { readonly current: ChartProps }, colors: ChartColors): uPlot.Plugin {
  return {
    hooks: {
      drawClear: (plot) => {
        const ahead = current.current.axis?.ahead;
        if (ahead !== undefined) drawArea(plot, ahead.from, colors);
      },
      draw: (plot) => {
        const ahead = current.current.axis?.ahead;
        if (ahead === undefined) return;
        plot.ctx.save();
        drawNow(plot, ahead, colors);
        plot.ctx.restore();
      },
    },
  };
}

/** Ctrl or Cmd and a click on the legend entry of a line (`legendPlugin`): only that line and its foreseen part are
 *  shown, or every line when no other one is; a click without them is left to uPlot. */
export function isolate(plot: uPlot, event: Event): void {
  const { ctrlKey, metaKey, target } = event as MouseEvent;
  const entry = (target as Element | null)?.closest('.u-series');
  if (!(ctrlKey || metaKey) || !entry) return;
  event.stopPropagation();
  event.preventDefault();
  const chosen = [...plot.root.querySelectorAll('.u-legend .u-series')].indexOf(entry) * 2 + 1;
  const others = plot.series.some((series, index) => index % 2 === 1 && index !== chosen && series.show);
  plot.batch(() => {
    for (let index = 1; index < plot.series.length; index += 2)
      plot.setSeries(index, { show: !others || index === chosen });
  });
}

/** The legend of a chart with a preview names every series once: the entry of its foreseen part (every second one) is
 *  taken out, and the part is hidden and shown with its series. */
const legendPlugin: uPlot.Plugin = {
  hooks: {
    ready: (plot) => {
      plot.root.querySelectorAll('.u-legend .u-series').forEach((entry, position) => {
        if (position % 2 === 1) entry.remove();
      });
      // Ctrl or Cmd and a click isolate a line with its foreseen part, or show every line again when it stands alone;
      // uPlot's own isolation would count the hidden entries' parts as lines of their own
      plot.root.querySelector('.u-legend')?.addEventListener('click', (event) => isolate(plot, event), true);
    },
    setSeries: (plot, index, { show }) => {
      if (index !== null && index % 2 === 1 && show !== undefined) plot.setSeries(index + 1, { show });
    },
  },
};

/**
 * The preview's area (`ChartPreview`): before the series its light background from now to the right end; after them
 * the line "now" with its label, the caption (its short form, or none, where the area is too narrow) and a dot where a
 * series first reaches the top of the axis.
 */
function previewPlugin(
  current: { readonly current: ChartProps },
  colors: ChartColors,
  stroke: (index: number) => string,
): uPlot.Plugin {
  return {
    hooks: {
      drawClear: (plot) => drawArea(plot, current.current.preview!.from, colors),
      draw: (plot) => {
        const { data } = current.current;
        const preview = current.current.preview!;
        const { ctx } = plot;
        const { left, top, width } = plot.bbox;
        const ratio = uPlot.pxRatio;
        const x = plot.valToPos(preview.from, 'x', true);
        const room = left + width - x - 12 * ratio;
        const measure = (text: string) => ctx.measureText(text).width;
        ctx.save();
        drawNow(plot, preview, colors);
        ctx.font = font(false);
        ctx.fillStyle = colors.previewText;
        ctx.fillText(fitting([preview.caption, preview.short], room, measure), x + 6 * ratio, top + 30 * ratio);
        for (const point of topPoints(data, preview)) {
          ctx.fillStyle = stroke(point.position);
          ctx.beginPath();
          ctx.arc(
            plot.valToPos(point.x, 'x', true),
            plot.valToPos(preview.top, 'y', true),
            4.5 * ratio,
            0,
            2 * Math.PI,
          );
          ctx.fill();
        }
        ctx.restore();
      },
    },
  };
}

/** The least room between two ticks of the time axis, in CSS pixels (uPlot's own for a time axis). */
export const TICK_SPACE = 50;

/** The room a tick of the time axis needs, in CSS pixels: its widest label (`measure` in canvas pixels, `ratio` canvas
 *  pixels per CSS pixel) and a gap of 16, at least `TICK_SPACE` – so uPlot picks a step whose labels never overlap,
 *  also with the date beyond a day. */
export const tickSpace = (label: string, measure: (text: string) => number, ratio: number): number =>
  Math.max(TICK_SPACE, Math.ceil(measure(label) / ratio) + 16);

/** The font of the value axis's labels: the one it is measured with (`yAxisSize`) is the one it is drawn with. */
export const Y_AXIS_FONT = `11px ${MONO}`;

/** The least width of the value axis, in CSS pixels (its width before it followed its labels). */
export const Y_AXIS_SIZE = 40;

/** What the value axis needs beside its widest label, in CSS pixels: uPlot's tick (10) and gap (5) between the plot
 *  and a label, and 4 of room. */
export const Y_AXIS_ROOM = 10 + 5 + 4;

/** The width of the value axis, in CSS pixels: its widest label (`measure` in canvas pixels, `ratio` canvas pixels per
 *  CSS pixel) and `Y_AXIS_ROOM`, at least `Y_AXIS_SIZE` – so no label is cut, however long the numbers are (billions with separators, any locale). uPlot asks before it has labels (`null`). */
export const yAxisSize = (
  labels: readonly (string | null)[] | null,
  measure: (text: string) => number,
  ratio: number,
): number => {
  const widest = Math.max(0, ...(labels ?? []).map((label) => (label === null ? 0 : measure(label))));
  return Math.max(Y_AXIS_SIZE, Math.ceil(widest / ratio) + Y_AXIS_ROOM);
};

/** The time axis: the shared one (`ChartAxis`), the preview's `span` when it has one (`ChartPreview`), in a bar chart up to the end of the last bar
 *  (`barRange`), else the first to the last point. */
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

/** A series of a bar chart: filled bars from each point on (`ChartProps.bars`), in `color`. */
const barSeries = (label: string, color: string): uPlot.Series => ({
  label,
  stroke: color,
  fill: color,
  width: 1,
  paths: uPlot.paths.bars!({ size: [0.8, Infinity], align: 1 }),
  points: { show: false },
});

/** The series of `props` as uPlot takes them: the times, then per series its values – with a preview its measured and
 *  its foreseen part (`splitAt`), in a bar chart the tops of the stacked bars (`stacked`). */
export function aligned({ data, preview, bars }: ChartProps): uPlot.AlignedData {
  if (bars !== undefined) return [data.x, ...stacked(data.series.map((item) => item.values))] as uPlot.AlignedData;
  const series = data.series.flatMap((item) => {
    if (preview === undefined) return [item.values];
    const parts = splitAt(data.x, item.values, preview.from);
    return [parts.measured, parts.foreseen];
  });
  return [data.x, ...series] as uPlot.AlignedData;
}

export default function UPlotChart(props: ChartProps) {
  const host = useRef<HTMLDivElement>(null);
  const live = useRef<HTMLParagraphElement>(null);
  const latest = useRef(props);
  const built = useRef<uPlot | null>(null);
  // the bar chosen with the keyboard (a bar chart, `bars`); null while none is
  const chosen = useRef<number | null>(null);
  // the colours of the page's theme (`colors.ts`); a new look builds the chart again
  const colors = useChartColors(props.palette);
  // the focus comes from a click (not from the keyboard)
  const pointer = useRef(false);
  useLayoutEffect(() => {
    latest.current = props;
  });
  const { data, yMax, bars } = props;
  // the plot's height: a compact chart names its own (`ChartProps.height`); a new height builds the chart again
  const height = props.height ?? HEIGHT;
  // a chart of one line whose name repeats its title draws no legend (`ChartProps.legend`)
  const legend = props.legend !== false;
  const labels = props.labels.join('\n');
  // the chart is built again when a preview comes or goes or one of its texts changes (a new language): the series of
  // the foreseen part carry the mark, the canvas draws the caption and "now"; its start (`from`) is new data
  const from = props.preview?.from ?? null;
  const ahead = from !== null;
  const texts = [props.preview?.mark, props.preview?.caption, props.preview?.short, props.preview?.now].join('\n');
  useEffect(() => {
    const element = host.current!;
    const names = labels.split('\n');
    const tooltip = document.createElement('div');
    tooltip.hidden = true;
    tooltip.setAttribute('role', 'tooltip');
    tooltip.className =
      'pointer-events-none absolute z-10 whitespace-pre rounded bg-gray-900 px-2 py-1 text-xs text-white';
    tooltip.dataset.testid = 'monitoring.chart.tooltip';
    // the axes of the design's line style (06-web.md section 12.3a, "Charts"): the text 11 px monospace in the
    // tertiary colour, three hairline gridlines (the top, the middle and 0) and no ticks
    const axisColors = { stroke: colors.label, grid: { stroke: colors.hairline, width: 1 }, ticks: { show: false } };
    // one or two lines in the primary and the tertiary colour; more lines, bars or an own palette keep their colours
    const stroke = (index: number) =>
      lineColor(colors, index, names.length, bars === undefined && latest.current.palette === undefined);
    const dash = (index: number) =>
      bars !== undefined || latest.current.palette === undefined ? undefined : seriesDash(colors, index);
    // the gutter this chart has its say in
    let joined: AxisGutter | undefined;
    const options: uPlot.Options = {
      width: Math.max(element.clientWidth, 200),
      height,
      // room above the top line and beside the last point's dot
      padding: [8, 8, 0, 0],
      series: [
        {},
        ...names.flatMap((label, index) => [
          bars === undefined
            ? {
                label,
                stroke: stroke(index),
                width: 2,
                ...(dash(index) === undefined ? {} : { dash: dash(index)! }),
                spanGaps: false,
                // with `isolated`, only the points between two gaps get a dot (`isolatedIndices`); else none
                points:
                  latest.current.isolated === true
                    ? {
                        show: true,
                        size: 5,
                        filter: (plot: uPlot, seriesIndex: number) =>
                          isolatedIndices(plot.data[seriesIndex] as (number | null | undefined)[]),
                      }
                    : { show: false },
              }
            : barSeries(label, stroke(index)),
          // the foreseen part: dashed, as steps (a value holds until the next point), named as the preview
          ...(!ahead
            ? []
            : [
                {
                  label: `${label} · ${latest.current.preview!.mark}`,
                  stroke: stroke(index),
                  width: 2,
                  dash: [7, 5],
                  paths: uPlot.paths.stepped!({ align: 1 }),
                  points: { show: false },
                  spanGaps: false,
                },
              ]),
        ]),
      ],
      // colour and name of every series, no values: without a cursor they were empty, and the tooltip names them
      legend: {
        show: legend,
        live: false,
        markers: {
          fill: (_plot, index) => {
            const line = ahead ? (index - 1) >> 1 : index - 1;
            return seriesMark(stroke(line), dash(line));
          },
        },
      },
      // in the preview the cursor stands on the step it is in, not on the nearest point
      cursor: {
        dataIdx: (plot, _series, closest, seconds) => pointIndex(plot.data[0], seconds, latest.current, closest),
      },
      axes: [
        {
          ...axisColors,
          // no vertical gridlines; the first, the middle and the last time stand in the 24 px gutter below the plot,
          // drawn at the plot's edges (`edgeLabelsPlugin`), so the axis itself writes none
          grid: { show: false },
          size: 24,
          font: Y_AXIS_FONT,
          splits: (_plot, _axis, min, max) => threeSplits(min, max),
          values: (_plot, ticks) => ticks.map(() => ''),
        },
        {
          ...axisColors,
          // as wide as its widest label (`yAxisSize`), so no label is cut
          font: Y_AXIS_FONT,
          size: (plot, labels) => {
            const { ctx } = plot;
            ctx.save();
            // `Y_AXIS_FONT` in canvas pixels, as uPlot draws it
            ctx.font = axisFont();
            const room = yAxisSize(labels, (text) => ctx.measureText(text).width, uPlot.pxRatio);
            ctx.restore();
            // beside the chart it shares its time axis with, as wide as the wider one of both (`ChartAxis.gutter`)
            const gutter = latest.current.axis?.gutter;
            if (gutter !== joined) joined?.leave(plot);
            joined = gutter;
            if (gutter === undefined) return room;
            if (labels === null) return gutter.least(room);
            return gutter.fit(plot, room, () => plot.setSize({ width: plot.width, height }));
          },
          // three hairlines - 0, the middle and the top -, written only at the top (the largest value) and at 0
          splits: (_plot, _axis, min, max) => threeSplits(min, max),
          values: (_plot, values) =>
            values.map((value, index) =>
              index === 1 ? '' : (latest.current.formatAxis ?? latest.current.format)(value),
            ),
        },
      ],
      scales: {
        // the time axis of the preview (`span`: "now" in its middle), of the bars up to the end of the last, else the
        // points'
        x: {
          time: true,
          range: (_plot, min, max) => {
            const { preview, bars: width, axis } = latest.current;
            return xRange(preview, min, max, width, axis);
          },
        },
        // from zero to the largest value, as the design's charts (or up to the fixed top); at least one unit high (an
        // all-zero series still gets an axis)
        y: { range: (_plot, _min, max) => [0, yMax ?? (max > 0 ? max : 1)] },
      },
      plugins: [
        tooltipPlugin(latest, tooltip),
        ...(ahead ? [previewPlugin(latest, colors, stroke), legendPlugin] : [aheadPlugin(latest, colors)]),
        edgeLabelsPlugin(latest, colors),
        ...(bars === undefined ? [lastDotPlugin(stroke, ahead)] : []),
      ],
    };
    const plot = new uPlot(options, aligned(latest.current), element);
    built.current = plot;
    plot.over.append(tooltip);
    const observer = new ResizeObserver(() => plot.setSize({ width: Math.max(element.clientWidth, 200), height }));
    observer.observe(element);
    return () => {
      observer.disconnect();
      joined?.leave(plot);
      plot.destroy();
      built.current = null;
    };
  }, [labels, yMax, ahead, texts, bars, colors, height, legend]);
  // new points, a new start or a new time axis of the preview: into the chart as it is (built just before when it was
  // built again); setting the data sets the time axis again (`xRange`)
  const span = props.preview?.span?.join(' ') ?? null;
  const shared =
    props.axis === undefined ? null : [...props.axis.span, props.axis.ahead?.from, props.axis.ahead?.now].join(' ');
  useEffect(() => {
    built.current!.setData(aligned(latest.current));
  }, [data, from, span, shared]);
  if (bars === undefined) {
    return (
      <div data-testid="monitoring.chart.canvas">
        <div ref={host} aria-hidden="true" />
      </div>
    );
  }
  // a bar chart: the chart takes the focus, the arrow keys (Home, End) choose a bar, and its tooltip – its time and
  // value – shows as it does under the mouse and is read out (the live region; a bar under the mouse is not read
  // out); leaving the chart hides it
  // the bars on the time axis (`shownBars`): on an axis shared with the chart above the first and the last can be
  // cut or lie beside it; the keys choose among the shown ones, the cursor stands in the middle of the shown part
  const axisOf = (x: ArrayLike<number>): [number, number] =>
    xRange(latest.current.preview, x[0]!, x[x.length - 1]!, bars, latest.current.axis);
  // without points the axis has no bars and none is shown
  const shown = (): [number, number] | null => {
    const x = built.current!.data[0];
    return shownBars(x, ...axisOf(x), bars);
  };
  const show = (index: number) => {
    const plot = built.current!;
    const x = plot.data[0];
    const [min, max] = axisOf(x);
    chosen.current = index;
    plot.setCursor({
      left: plot.valToPos((Math.max(x[index]!, min) + Math.min(x[index]! + bars, max)) / 2, 'x'),
      top: plot.bbox.height / uPlot.pxRatio / 2,
    });
    live.current!.textContent = plot.over.querySelector('[role="tooltip"]')!.textContent;
  };
  const keys = (event: KeyboardEvent<HTMLDivElement>) => {
    const range = shown();
    if (range === null) return;
    const [first, last] = range;
    const next = barKey(event.key, chosen.current === null ? null : chosen.current - first, last - first + 1);
    if (next === null) return;
    event.preventDefault();
    show(first + next);
  };
  return (
    <div
      data-testid="monitoring.chart.canvas"
      // the chart is reached with the keyboard, named by its title
      tabIndex={0}
      role="group"
      aria-label={props.title}
      className="rounded focus:outline focus:outline-2 focus:outline-blue-700"
      onKeyDown={keys}
      // a click focuses the chart too: the mouse keeps its own cursor, only the keyboard's focus chooses the newest bar
      onMouseDown={() => {
        pointer.current = true;
      }}
      onFocus={() => {
        const range = shown();
        if (!pointer.current && range !== null) show(range[1]);
        pointer.current = false;
      }}
      onBlur={() => {
        chosen.current = null;
        // a click on the chart while it had the focus focuses nothing: the next focus starts unmarked
        pointer.current = false;
        built.current!.setCursor({ left: -10, top: -10 });
      }}
    >
      <div ref={host} aria-hidden="true" />
      <p ref={live} className="sr-only" aria-live="polite" data-testid="monitoring.chart.live" />
    </div>
  );
}
