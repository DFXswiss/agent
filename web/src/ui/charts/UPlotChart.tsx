// A uPlot time-series chart (06-web.md sections 2.1 and 9.1), loaded lazily with its own chunk. uPlot draws on a
// canvas and sets sizes through the CSSOM (allowed by the CSP of 03-api.md section 1); its stylesheet is a static file
// of this chunk (section 10.2, no runtime `<style>`). The legend is uPlot's (live values under the cursor); the tooltip
// (an element of uPlot's cursor layer, so its position is the cursor's) follows the cursor with the bucket time and the
// values; axis ticks use the active locale (24-hour times). The chart follows the width of its container and is built
// again only when its labels, its top or its preview's presence or texts change (the formatters are read from the newest
// props); new points – a new read, or a preview that moves with the page's clock – are set into it (`setData`), so the
// tooltip, the series hidden in the legend and the canvas stay. With a preview
// (`ChartPreview`, ADR-091 section 3d) every series has a second, dashed and stepped part from now on (named with the
// preview's mark in the legend), the preview's area its background, caption and the line "now", and the time axis the
// preview's `span` when it has one ("now" in its middle, set again with the points). Every tick of the time axis gets
// the room of its label (`tickSpace`), so labels never overlap.
import { useEffect, useLayoutEffect, useRef } from 'react';
import uPlot from 'uplot';
import 'uplot/dist/uPlot.min.css';
import { fitting, pointTime, splitAt, stepIndex, topPoints } from './preview';
import { colorOf, type ChartProps, NOW_STROKE, PREVIEW_FILL, PREVIEW_TEXT } from './types';

export const HEIGHT = 200;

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
        // in the preview the step the cursor is in (a value holds until the next point), else the nearest point
        const index = stepIndex(plot.data[0], plot.posToVal(plot.cursor.left!, 'x'), props.preview, closest);
        const seconds = plot.data[0][index]!;
        const lines = [pointTime(seconds, props.preview, props.formatTime(seconds))];
        props.data.series.forEach((series, position) => {
          const value = series.values[index];
          lines.push(`${props.labels[position]}: ${typeof value === 'number' ? props.format(value) : '–'}`);
        });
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

/**
 * The preview's area (`ChartPreview`): before the series its light background from now to the right end; after them
 * the line "now" with its label, the caption (its short form, or none, where the area is too narrow) and a dot where a
 * series first reaches the top of the axis.
 */
function previewPlugin(current: { readonly current: ChartProps }): uPlot.Plugin {
  const edge = (plot: uPlot) => plot.valToPos(current.current.preview!.from, 'x', true);
  return {
    hooks: {
      drawClear: (plot) => {
        const { left, top, width, height } = plot.bbox;
        const x = edge(plot);
        plot.ctx.fillStyle = PREVIEW_FILL;
        plot.ctx.fillRect(x, top, left + width - x, height);
      },
      draw: (plot) => {
        const { data } = current.current;
        const preview = current.current.preview!;
        const { ctx } = plot;
        const { left, top, width, height } = plot.bbox;
        const ratio = uPlot.pxRatio;
        const x = edge(plot);
        const room = left + width - x - 12 * ratio;
        const measure = (text: string) => ctx.measureText(text).width;
        ctx.save();
        ctx.strokeStyle = NOW_STROKE;
        ctx.lineWidth = 1.5 * ratio;
        ctx.beginPath();
        ctx.moveTo(x, top);
        ctx.lineTo(x, top + height);
        ctx.stroke();
        // both texts start right of the line "now" (uPlot leaves the alignment of the last axis it drew)
        ctx.textAlign = 'left';
        ctx.textBaseline = 'middle';
        ctx.font = font(true);
        ctx.fillStyle = NOW_STROKE;
        ctx.fillText(fitting([preview.now], room, measure), x + 6 * ratio, top + 14 * ratio);
        ctx.font = font(false);
        ctx.fillStyle = PREVIEW_TEXT;
        ctx.fillText(fitting([preview.caption, preview.short], room, measure), x + 6 * ratio, top + 30 * ratio);
        for (const point of topPoints(data, preview)) {
          ctx.fillStyle = colorOf(point.position);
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

/** The time axis: the preview's `span` when it has one (`ChartPreview`), else the first to the last point. */
export const xRange = (preview: ChartProps['preview'], min: number, max: number): [number, number] =>
  preview?.span === undefined ? [min, max] : [preview.span[0], preview.span[1]];

/** The series of `props` as uPlot takes them: the times, then per series its values – with a preview its measured and
 *  its foreseen part (`splitAt`). */
function aligned({ data, preview }: ChartProps): uPlot.AlignedData {
  const series = data.series.flatMap((item) => {
    if (preview === undefined) return [item.values];
    const parts = splitAt(data.x, item.values, preview.from);
    return [parts.measured, parts.foreseen];
  });
  return [data.x, ...series] as uPlot.AlignedData;
}

export default function UPlotChart(props: ChartProps) {
  const host = useRef<HTMLDivElement>(null);
  const latest = useRef(props);
  const built = useRef<uPlot | null>(null);
  useLayoutEffect(() => {
    latest.current = props;
  });
  const { data, yMax } = props;
  const labels = props.labels.join('\n');
  // the chart is built again when a preview comes or goes or one of its texts changes (a new language): the legend
  // names the foreseen part when it is built, the canvas draws the caption and "now"; its start (`from`) is new data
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
    const value = (_plot: uPlot, found: number | null) => (found === null ? '–' : latest.current.format(found));
    const options: uPlot.Options = {
      width: Math.max(element.clientWidth, 200),
      height: HEIGHT,
      series: [
        { value: (_plot, seconds) => latest.current.formatTime(seconds) },
        ...names.flatMap((label, index) => [
          { label, stroke: colorOf(index), width: 2, spanGaps: false, value },
          // the foreseen part: dashed, as steps (a value holds until the next point), named as the preview
          ...(!ahead
            ? []
            : [
                {
                  label: `${label} · ${latest.current.preview!.mark}`,
                  stroke: colorOf(index),
                  width: 2,
                  dash: [7, 5],
                  paths: uPlot.paths.stepped!({ align: 1 }),
                  points: { show: false },
                  spanGaps: false,
                  value,
                },
              ]),
        ]),
      ],
      // in the preview the cursor (and with it the legend's values) stands on the step it is in, not on the nearest point
      cursor: {
        dataIdx: (plot, _series, closest, seconds) => stepIndex(plot.data[0], seconds, latest.current.preview, closest),
      },
      axes: [
        {
          // as much room per tick as its widest label (the one of the end of the axis, in the format of the span)
          space: (plot, _axis, min, max) => {
            const { ctx } = plot;
            ctx.save();
            ctx.font = font(false);
            const label = latest.current.formatTick(max, max - min);
            const room = tickSpace(label, (text) => ctx.measureText(text).width, uPlot.pxRatio);
            ctx.restore();
            return room;
          },
          values: (plot, ticks) => {
            const span = plot.scales.x!.max! - plot.scales.x!.min!;
            return ticks.map((tick) => latest.current.formatTick(tick, span));
          },
        },
        { size: 80, values: (_plot, values) => values.map((value) => latest.current.format(value)) },
      ],
      scales: {
        // the time axis of the preview (`span`: "now" in its middle), else the points'
        x: { time: true, range: (_plot, min, max) => xRange(latest.current.preview, min, max) },
        // from zero, with headroom (or up to the fixed top); at least one unit high (an all-zero series still gets an
        // axis)
        y: { range: (_plot, _min, max) => [0, yMax ?? Math.max(max * 1.1, 1)] },
      },
      plugins: [tooltipPlugin(latest, tooltip), ...(ahead ? [previewPlugin(latest)] : [])],
    };
    const plot = new uPlot(options, aligned(latest.current), element);
    built.current = plot;
    plot.over.append(tooltip);
    const observer = new ResizeObserver(() =>
      plot.setSize({ width: Math.max(element.clientWidth, 200), height: HEIGHT }),
    );
    observer.observe(element);
    return () => {
      observer.disconnect();
      plot.destroy();
      built.current = null;
    };
  }, [labels, yMax, ahead, texts]);
  // new points, a new start or a new time axis of the preview: into the chart as it is (built just before when it was
  // built again); setting the data sets the time axis again (`xRange`)
  const span = props.preview?.span?.join(' ') ?? null;
  useEffect(() => {
    built.current!.setData(aligned(latest.current));
  }, [data, from, span]);
  return (
    <div data-testid="monitoring.chart.canvas">
      <div ref={host} aria-hidden="true" />
    </div>
  );
}
