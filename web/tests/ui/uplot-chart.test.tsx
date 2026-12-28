// U-WEB-ui-charts (06-web.md section 9.1, ADR-091 section 3d): the uPlot chart is built once and takes new points as
// they come – a new read, or a preview whose start moves with the page's clock – without being built again (a tooltip,
// the series hidden in the legend and the canvas stay); it is built again when its labels, its top or its preview's
// presence or texts change. uPlot itself is replaced here (drawn in the browser specs).
import { act, render, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { ChartData } from '../../src/core/monitoring/series';
import { LIGHT } from '../../src/ui/charts/colors';
import { axisGutter } from '../../src/ui/charts/gutter';
import { type ChartPreview, type ChartProps, NOW_STROKE, PREVIEW_FILL, PREVIEW_TEXT } from '../../src/ui/charts/types';
import UPlotChart, {
  HEIGHT,
  TICK_SPACE,
  tickSpace,
  xRange,
  Y_AXIS_FONT,
  Y_AXIS_ROOM,
  Y_AXIS_SIZE,
  yAxisSize,
} from '../../src/ui/charts/UPlotChart';

const { plots } = vi.hoisted(() => ({
  plots: [] as {
    options: { series: { label?: string }[] };
    data: unknown[];
    set: unknown[][];
    gone: boolean;
    over: HTMLDivElement;
    sizes: { width: number; height: number }[];
    instance: unknown;
  }[],
}));

vi.mock('uplot', () => {
  class Plot {
    static pxRatio = 1;
    static paths = { stepped: () => () => null };
    readonly over = document.createElement('div');
    readonly width = 640;
    readonly record;
    constructor(options: { series: { label?: string }[] }, data: unknown[]) {
      this.record = {
        options,
        data,
        set: [] as unknown[][],
        gone: false,
        over: this.over,
        sizes: [] as { width: number; height: number }[],
        instance: this as unknown,
      };
      plots.push(this.record);
    }
    setData(data: unknown[]) {
      this.record.set.push(data);
    }
    setSize(size: { width: number; height: number }) {
      this.record.sizes.push(size);
    }
    destroy() {
      this.record.gone = true;
    }
  }
  return { default: Plot };
});

const data = (x: number[]): ChartData => ({ x, series: [{ metric: 'workspace:claude', values: x.map(() => 50) }] });

const ahead = (from: number, caption = 'Preview · without further use'): ChartPreview => ({
  from,
  caption,
  short: 'Preview',
  now: 'now',
  mark: 'preview',
  top: 100,
});

const props = (found: ChartData, preview?: ChartPreview): ChartProps => ({
  title: 'Net free over time',
  data: found,
  labels: ['DFX Workspace · Claude'],
  format: (value) => `${value}%`,
  formatTime: (seconds) => String(seconds),
  formatTick: (seconds) => String(seconds),
  yMax: 100,
  preview,
});

describe('the uPlot chart', () => {
  it('takes a preview that moves with the clock as new points and is built again only for new texts', () => {
    plots.length = 0;
    const view = render(<UPlotChart {...props(data([0, 60, 120]), ahead(60))} />);
    expect(plots).toHaveLength(1);
    // the measured and the foreseen part of the line, named as the preview
    expect(plots[0]!.options.series.map((series) => series.label)).toEqual([
      undefined,
      'DFX Workspace · Claude',
      'DFX Workspace · Claude · preview',
    ]);
    expect(plots[0]!.data).toEqual([
      [0, 60, 120],
      [50, 50, null],
      [null, 50, 50],
    ]);
    // a tick of the page's clock: the preview starts 30 seconds later – the same chart, its new points set into it
    view.rerender(<UPlotChart {...props(data([0, 90, 150]), ahead(90))} />);
    expect(plots).toHaveLength(1);
    expect(plots[0]!.set.at(-1)).toEqual([
      [0, 90, 150],
      [50, 50, null],
      [null, 50, 50],
    ]);
    // another language: built again with the new texts
    view.rerender(<UPlotChart {...props(data([0, 90, 150]), ahead(90, 'Vorschau · ohne weiteren Verbrauch'))} />);
    expect(plots).toHaveLength(2);
    expect(plots[0]!.gone).toBe(true);
    // the preview switched off: built again without the foreseen part
    view.rerender(<UPlotChart {...props(data([0, 60]))} />);
    expect(plots).toHaveLength(3);
    expect(plots[2]!.options.series).toHaveLength(2);
    expect(plots[2]!.data).toEqual([
      [0, 60],
      [50, 50],
    ]);
    view.unmount();
    expect(plots[2]!.gone).toBe(true);
  });

  it('draws a point between two gaps as a dot only with isolated', () => {
    type Points = { series: { points?: { show: boolean; size?: number; filter?: unknown } }[] };
    plots.length = 0;
    const gaps: ChartData = { x: [0, 60, 120, 180, 240], series: [{ metric: 'open', values: [3, null, 4, 5, null] }] };
    const plain = render(<UPlotChart {...props(gaps)} />);
    // without isolated: no points, as every other chart
    expect((plots[0]!.options as unknown as Points).series[1]!.points).toEqual({ show: false });
    plain.unmount();
    const view = render(<UPlotChart {...props(gaps)} isolated />);
    const points = (plots.at(-1)!.options as unknown as Points).series[1]!.points!;
    expect(points.show).toBe(true);
    expect(points.size).toBe(5);
    // the filter names the indices of the points that stand alone, read from the plot's own data
    const filter = points.filter as (plot: { data: readonly (readonly unknown[])[] }, seriesIndex: number) => number[];
    expect(filter({ data: [gaps.x, gaps.series[0]!.values] }, 1)).toEqual([0]);
    view.unmount();
  });

  it('is built again in the colours of the theme when the look of the page changes', async () => {
    type Drawn = {
      series: { stroke?: string }[];
      axes: { stroke: string; grid: { stroke?: string; show?: boolean }; ticks: { show: boolean } }[];
    };
    plots.length = 0;
    const view = render(<UPlotChart {...props(data([0, 60, 120]))} />);
    expect(plots).toHaveLength(1);
    const light = plots[0]!.options as unknown as Drawn;
    // the design's line style: the one line in the primary colour, the axis text in the tertiary colour, hairlines
    // only across (three, `threeSplits`), no ticks
    expect(light.series[1]!.stroke).toBe(LIGHT.line[0]);
    expect(light.axes.map((axis) => [axis.stroke, axis.grid.stroke ?? null, axis.ticks.show])).toEqual([
      [LIGHT.label, null, false],
      [LIGHT.label, LIGHT.hairline, false],
    ]);
    expect(light.axes[0]!.grid.show).toBe(false);
    const dark: Readonly<Record<string, string>> = {
      '--theme-accent-border-strong': '#7aa7ff',
      '--theme-text-subtle': '#c9d3e1',
      '--theme-border': '#26354d',
    };
    vi.spyOn(window, 'getComputedStyle').mockReturnValue({
      getPropertyValue: (name: string) => dark[name] ?? '',
    } as CSSStyleDeclaration);
    act(() => {
      document.documentElement.dataset.theme = 'dark';
    });
    await waitFor(() => expect(plots).toHaveLength(2));
    expect(plots[0]!.gone).toBe(true);
    const drawn = plots[1]!.options as unknown as Drawn;
    expect(drawn.series[1]!.stroke).toBe('#7aa7ff');
    expect(drawn.axes.map((axis) => [axis.stroke, axis.grid.stroke ?? null])).toEqual([
      ['#c9d3e1', null],
      ['#c9d3e1', '#26354d'],
    ]);
    view.unmount();
    delete document.documentElement.dataset.theme;
  });

  it('spans the axis of the preview with "now" in the middle and moves it with the clock without a new build', () => {
    plots.length = 0;
    const centred = (from: number, half: number): ChartPreview => ({
      ...ahead(from),
      span: [from - half, from + half],
    });
    const view = render(<UPlotChart {...props(data([20, 60, 100]), centred(60, 40))} />);
    const range = (plots[0]!.options as unknown as Options).scales.x.range;
    // the axis of the preview, whatever the points
    expect(range(null, 20, 100)).toEqual([20, 100]);
    expect(range(null, 30, 90)).toEqual([20, 100]);
    // a tick of the clock: the same chart, the axis 30 seconds later
    view.rerender(<UPlotChart {...props(data([50, 90, 130]), centred(90, 40))} />);
    expect(plots).toHaveLength(1);
    expect(plots[0]!.set.at(-1)![0]).toEqual([50, 90, 130]);
    expect(range(null, 50, 130)).toEqual([50, 130]);
    // a new axis alone (the same points and start) is set as well
    const sets = plots[0]!.set.length;
    view.rerender(<UPlotChart {...props(data([50, 90, 130]), centred(90, 60))} />);
    expect(plots[0]!.set).toHaveLength(sets + 1);
    expect(range(null, 50, 130)).toEqual([30, 150]);
    // without an axis of the preview, or without a preview: the points'
    view.rerender(<UPlotChart {...props(data([50, 90, 130]), ahead(90))} />);
    expect(range(null, 50, 130)).toEqual([50, 130]);
    view.rerender(<UPlotChart {...props(data([50, 90]))} />);
    const plain = (plots.at(-1)!.options as unknown as Options).scales.x.range;
    expect(plain(null, 50, 90)).toEqual([50, 90]);
    view.unmount();
  });

  it('gives every tick of the time axis the room of its label, so labels never overlap', () => {
    // 7 canvas pixels per character at a pixel ratio of 1
    const measure = (text: string) => text.length * 7;
    // a short label gets uPlot's least room (4 × 7 + 16 = 44 < 50)
    expect(tickSpace('1:00', measure, 1)).toBe(TICK_SPACE);
    expect(tickSpace('04.12., 12:00', measure, 1)).toBe(13 * 7 + 16);
    // on a screen with 2 canvas pixels per CSS pixel the same label needs the same CSS room
    expect(tickSpace('04.12., 12:00', (text) => text.length * 14, 2)).toBe(13 * 7 + 16);
    expect(xRange(undefined, 1, 2)).toEqual([1, 2]);
    plots.length = 0;
    // the design's time axis: only the first, the middle and the last time, drawn at the plot's edges in the format of
    // the span (`edgeLabelsPlugin`), so they never overlap; the axis itself writes none
    const spans: number[] = [];
    const tick = (seconds: number, span: number) => {
      spans.push(span);
      return span > 86_400 ? `long ${seconds}` : String(seconds);
    };
    render(<UPlotChart {...props(data([0, 60]))} formatTick={tick} />);
    const options = plots[0]!.options as unknown as Options;
    const axis = options.axes[0]!;
    expect(axis.splits(null, 0, 0, 3600)).toEqual([0, 1800, 3600]);
    expect(axis.values(null, [0, 1800, 3600])).toEqual(['', '', '']);
    const texts: [string, string, number][] = [];
    const ctx = {
      font: '',
      fillStyle: '',
      textAlign: '',
      textBaseline: '',
      save: () => undefined,
      restore: () => undefined,
      fillText(text: string, x: number) {
        texts.push([text, this.textAlign, x]);
      },
    };
    const draw = options.plugins
      .map((plugin) => (plugin as { hooks: { draw?: (plot: unknown) => void } }).hooks.draw)
      .filter((hook) => hook !== undefined);
    const plot = {
      ctx,
      bbox: { left: 40, top: 0, width: 200, height: 100 },
      scales: { x: { min: 0, max: 2 * 86_400 } },
      series: [{}, { show: true }],
      data: [[], []],
    };
    for (const hook of draw) hook!(plot);
    expect(texts).toEqual([
      ['long 0', 'left', 40],
      ['long 86400', 'center', 140],
      ['long 172800', 'right', 240],
    ]);
    expect(spans.at(-1)).toBe(2 * 86_400);
  });

  it('makes the value axis as wide as its widest label, so no label is cut', () => {
    // 7 canvas pixels per character at a pixel ratio of 1
    const measure = (text: string) => text.length * 7;
    // short labels: as wide as the widest of them (the design's gutter), never below the least width
    expect(yAxisSize(['0 %', '100 %'], measure, 1)).toBe(5 * 7 + Y_AXIS_ROOM);
    expect(yAxisSize(['0', '1'], measure, 1)).toBe(Y_AXIS_SIZE);
    expect(yAxisSize(null, measure, 1)).toBe(Y_AXIS_SIZE);
    expect(yAxisSize([null], measure, 1)).toBe(Y_AXIS_SIZE);
    // billions with thousands separators: the widest label and the room beside it
    expect(yAxisSize(['0', '2.000.000.000', '4.000.000.000'], measure, 1)).toBe(13 * 7 + Y_AXIS_ROOM);
    // 2 canvas pixels per CSS pixel: the same CSS width
    expect(yAxisSize(['4.000.000.000'], (text) => text.length * 14, 2)).toBe(13 * 7 + Y_AXIS_ROOM);
    plots.length = 0;
    render(<UPlotChart {...props(data([0, 60]))} />);
    const axis = (plots[0]!.options as unknown as Options).axes[1]!;
    expect(axis.font).toBe(Y_AXIS_FONT);
    const fonts: string[] = [];
    const plot = {
      ctx: {
        font: '',
        save: () => fonts.push('save'),
        restore: () => fonts.push('restore'),
        measureText: (text: string) => ({ width: text.length * 7 }),
      },
    };
    const labels = ['0', '2.000.000.000', '4.000.000.000'];
    const size = typeof axis.size === 'function' ? axis.size(plot, labels, 1, 0) : axis.size;
    // uPlot draws a label right-aligned at tick (10) and gap (5) from the plot: the whole label lies inside the axis
    expect(size - 10 - 5).toBeGreaterThanOrEqual(13 * 7);
    expect(fonts).toEqual(['save', 'restore']);
    // written only at the top and at 0, the middle hairline without a label
    expect(axis.values(null, [0, 50, 100])).toEqual(['0%', '', '100%']);
    expect(axis.splits(null, 1, 0, 100)).toEqual([0, 50, 100]);
  });

  it('shares the width of the value axis with the chart it stands below, so both plots begin at the same x', () => {
    plots.length = 0;
    const gutter = axisGutter();
    const axis = { span: [0, 60] as const, gutter };
    const above = render(<UPlotChart {...props(data([0, 60]))} axis={axis} />);
    const below = render(<UPlotChart {...props(data([0, 60]))} axis={axis} />);
    const ctx = {
      font: '',
      save: () => undefined,
      restore: () => undefined,
      measureText: (text: string) => ({ width: text.length * 7 }),
    };
    // the plot itself, as uPlot hands it to the axis: its record knows how often it was laid out again
    const size = (index: number, labels: string[] | null) => {
      const { options, instance } = plots[index]!;
      const width = (options as unknown as Options).axes[1]!.size as (...args: unknown[]) => number;
      return width(Object.assign(instance as object, { ctx }), labels, 1, 0);
    };
    const narrow = 5 * 7 + Y_AXIS_ROOM;
    const wide = 9 * 7 + Y_AXIS_ROOM;
    expect(size(0, ['0 %', '100 %'])).toBe(narrow);
    // the chart below needs more: it gets it, and the one above is laid out again with the same width
    expect(size(1, ['0', '22,2 Mrd.'])).toBe(wide);
    expect(plots[0]!.sizes).toEqual([{ width: 640, height: HEIGHT }]);
    expect(size(0, ['0 %', '100 %'])).toBe(wide);
    // before its labels are known an axis takes the shared width, and nothing is laid out again for the same one
    expect(size(0, null)).toBe(wide);
    expect(plots.map((plot) => plot.sizes.length)).toEqual([1, 0]);
    // the chart below is gone: the one above needs only its own width again
    below.unmount();
    expect(plots[0]!.sizes).toHaveLength(2);
    expect(size(0, ['0 %', '100 %'])).toBe(narrow);
    // without a shared axis it leaves the gutter and keeps its own width
    above.rerender(<UPlotChart {...props(data([0, 60]))} />);
    expect(size(0, ['0 %', '100 %'])).toBe(narrow);
    expect(gutter.least(0)).toBe(0);
    above.unmount();
  });
});

describe('what the chart draws and names', () => {
  /** A canvas context that records what is drawn, with the style each step was drawn in. */
  function canvas() {
    const drawn: unknown[][] = [];
    const ctx = {
      fillStyle: '',
      strokeStyle: '',
      lineWidth: 0,
      font: '',
      textAlign: '',
      textBaseline: '',
      save: () => drawn.push(['save']),
      restore: () => drawn.push(['restore']),
      beginPath: () => undefined,
      fill: () => undefined,
      fillRect(x: number, y: number, width: number, height: number) {
        drawn.push(['rect', this.fillStyle, x, y, width, height]);
      },
      moveTo: (x: number, y: number) => drawn.push(['move', x, y]),
      lineTo: (x: number, y: number) => drawn.push(['line', x, y]),
      stroke() {
        drawn.push(['stroke', this.strokeStyle, this.lineWidth]);
      },
      fillText(text: string, x: number, y: number) {
        drawn.push(['text', this.font, this.fillStyle, this.textAlign, text, x, y]);
      },
      arc(x: number, y: number, radius: number) {
        drawn.push(['dot', this.fillStyle, x, y, radius]);
      },
      measureText: (text: string) => ({ width: text.length * 7 }),
    };
    return { ctx, drawn };
  }

  /** The plot as the preview's hooks read it: 1 CSS pixel per second, the value 100 at the top (y 0). */
  const plotOf = (ctx: unknown, width: number) => ({
    ctx,
    bbox: { left: 0, top: 0, width, height: 200 },
    valToPos: (value: number, axis: string) => (axis === 'x' ? value : 200 - 2 * value),
  });

  const hooks = (index: number) =>
    (plots.at(-1)!.options as unknown as Options).plugins[index]!.hooks as Record<string, (plot: unknown) => void>;

  it("draws the preview's area, the line now with its texts and a dot where a series reaches the top", () => {
    plots.length = 0;
    const found: ChartData = { x: [0, 60, 120], series: [{ metric: 'workspace:claude', values: [50, 50, 100] }] };
    render(<UPlotChart {...props(found, ahead(60))} />);
    const { ctx, drawn } = canvas();
    hooks(1).drawClear!(plotOf(ctx, 400));
    hooks(1).draw!(plotOf(ctx, 400));
    expect(drawn).toEqual([
      // the area from now (x 60) to the right end
      ['rect', PREVIEW_FILL, 60, 0, 340, 200],
      ['save'],
      ['move', 60, 0],
      ['line', 60, 200],
      ['stroke', NOW_STROKE, 1.5],
      // "now" in bold and the caption, both right of the line
      ['text', '600 12px system-ui, sans-serif', NOW_STROKE, 'left', 'now', 66, 14],
      ['text', '400 12px system-ui, sans-serif', PREVIEW_TEXT, 'left', 'Preview · without further use', 66, 30],
      // the series reaches the top of the axis (100) at 120
      ['dot', LIGHT.line[0], 120, 0, 4.5],
      ['restore'],
    ]);
    // a narrow area: "now" fits, neither the caption nor its short form – no caption at all
    const narrow = canvas();
    hooks(1).draw!(plotOf(narrow.ctx, 100));
    expect(narrow.drawn.filter((step) => step[0] === 'text').map((step) => step[4])).toEqual(['now', '']);
  });

  it('names the values under the cursor in the tooltip, a missing one as a dash, and hides it off the points', () => {
    plots.length = 0;
    const found: ChartData = { x: [0, 60, 120], series: [{ metric: 'workspace:claude', values: [50, null, 70] }] };
    render(<UPlotChart {...props(found)} />);
    const tooltip = plots[0]!.over.querySelector<HTMLElement>('[role="tooltip"]')!;
    const cursor = (idx: number | null) => ({
      cursor: { idx, left: 60, top: 30 },
      data: [found.x],
      posToVal: (left: number) => left,
    });
    hooks(0).setCursor!(cursor(1));
    expect(tooltip.hidden).toBe(false);
    expect(tooltip.textContent).toBe('60\nDFX Workspace · Claude: –');
    expect([tooltip.style.left, tooltip.style.top]).toEqual(['68px', '38px']);
    hooks(0).setCursor!(cursor(2));
    expect(tooltip.textContent).toBe('120\nDFX Workspace · Claude: 70%');
    hooks(0).setCursor!(cursor(null));
    expect(tooltip.hidden).toBe(true);
  });

  it('follows the width of its container, never narrower than 200 pixels, until it is gone', () => {
    plots.length = 0;
    const observed: { callback: () => void; disconnected: boolean }[] = [];
    vi.stubGlobal(
      'ResizeObserver',
      class {
        readonly entry;
        constructor(callback: () => void) {
          this.entry = { callback, disconnected: false };
          observed.push(this.entry);
        }
        observe() {}
        disconnect() {
          this.entry.disconnected = true;
        }
      },
    );
    try {
      const view = render(<UPlotChart {...props(data([0, 60]))} />);
      const host = view.container.querySelector<HTMLElement>('[aria-hidden="true"]')!;
      Object.defineProperty(host, 'clientWidth', { configurable: true, value: 640 });
      observed[0]!.callback();
      Object.defineProperty(host, 'clientWidth', { configurable: true, value: 120 });
      observed[0]!.callback();
      expect(plots[0]!.sizes).toEqual([
        { width: 640, height: HEIGHT },
        { width: 200, height: HEIGHT },
      ]);
      view.unmount();
      expect(observed[0]!.disconnected).toBe(true);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('draws a compact plot at the height its page names, kept when it follows the width, and is built again for a new one', () => {
    plots.length = 0;
    const observed: (() => void)[] = [];
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(callback: () => void) {
          observed.push(callback);
        }
        observe() {}
        disconnect() {}
      },
    );
    try {
      const view = render(<UPlotChart {...props(data([0, 60]))} height={120} />);
      expect((plots[0]!.options as unknown as Options).height).toBe(120);
      const host = view.container.querySelector<HTMLElement>('[aria-hidden="true"]')!;
      Object.defineProperty(host, 'clientWidth', { configurable: true, value: 640 });
      observed[0]!();
      expect(plots[0]!.sizes).toEqual([{ width: 640, height: 120 }]);
      // without a height of its own the chart is as high as every other one
      view.rerender(<UPlotChart {...props(data([0, 60]))} />);
      expect(plots[0]!.gone).toBe(true);
      expect((plots[1]!.options as unknown as Options).height).toBe(HEIGHT);
      view.unmount();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('draws no legend when its page asks for none, and is built again when that changes', () => {
    plots.length = 0;
    const view = render(<UPlotChart {...props(data([0, 60]))} legend={false} />);
    expect((plots[0]!.options as unknown as Options).legend.show).toBe(false);
    view.rerender(<UPlotChart {...props(data([0, 60]))} />);
    expect(plots[0]!.gone).toBe(true);
    expect((plots[1]!.options as unknown as Options).legend.show).toBe(true);
    view.unmount();
  });

  it('lists every series once in the legend, without values, and hides its foreseen part with it', () => {
    plots.length = 0;
    const view = render(<UPlotChart {...props(data([0, 60, 120]), ahead(60))} />);
    const { legend } = plots[0]!.options as unknown as Options;
    // without a cursor the values were empty and the time read 1970: the tooltip names them
    expect(legend.live).toBe(false);
    // a filled mark in the colour of the series, measured (1, 3) and foreseen (2, 4) alike
    expect([1, 2, 3, 4].map((index) => legend.markers.fill(null, index))).toEqual([
      LIGHT.line[0],
      LIGHT.line[0],
      LIGHT.line[1],
      LIGHT.line[1],
    ]);
    const root = document.createElement('div');
    root.innerHTML = `<table class="u-legend">${['a', 'a · preview', 'b', 'b · preview'].map((name) => `<tr class="u-series"><td>${name}</td></tr>`).join('')}</table>`;
    const set: unknown[] = [];
    // the shown state of each series (uPlot sets it before it calls the hook)
    const series = [{}, { show: true }, { show: true }, { show: true }, { show: true }];
    const plot = {
      root,
      series,
      batch: (run: () => void) => run(),
      setSeries: (index: number, options: { show?: boolean }) => {
        set.push([index, options]);
        Object.assign(series[index]!, options);
      },
    };
    hooks(2).ready!(plot as never);
    expect([...root.querySelectorAll('.u-series')].map((entry) => entry.textContent)).toEqual(['a', 'b']);
    const changed = hooks(2).setSeries as unknown as (plot: unknown, index: number | null, options: object) => void;
    changed(plot, 1, { show: false });
    // the foreseen part itself, a focus and no series change nothing further
    changed(plot, 2, { show: false });
    changed(plot, 3, { focus: true });
    changed(plot, null, { show: true });
    expect(set).toEqual([[2, { show: false }]]);
    // Ctrl or Cmd and a click: the line alone (its foreseen part follows through the hook above), then every line
    // again; a plain click and a click beside the entries are left to uPlot
    Object.assign(series[1]!, { show: true });
    Object.assign(series[2]!, { show: true });
    set.length = 0;
    const entries = root.querySelectorAll('.u-series');
    const click = (target: Element, keys: MouseEventInit = {}) =>
      target.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, ...keys }));
    expect(click(entries[1]!)).toBe(true);
    expect(click(root.querySelector('.u-legend')!, { ctrlKey: true })).toBe(true);
    expect(set).toEqual([]);
    expect(click(entries[1]!, { ctrlKey: true })).toBe(false);
    expect(set).toEqual([
      [1, { show: false }],
      [3, { show: true }],
    ]);
    set.length = 0;
    click(entries[1]!, { metaKey: true });
    expect(set).toEqual([
      [1, { show: true }],
      [3, { show: true }],
    ]);
    // without a preview every entry is a series of its own
    view.rerender(<UPlotChart {...props(data([0, 60]))} />);
    const plain = plots.at(-1)!.options as unknown as Options;
    expect([1, 2].map((index) => plain.legend.markers.fill(null, index))).toEqual([LIGHT.line[0], LIGHT.line[1]]);
  });

  it('dashes the lines past the end of its own palette, in the drawing and in the legend', () => {
    plots.length = 0;
    const palette = [{ name: 'none', light: '#123456' }];
    const [line] = data([0, 60]).series;
    const two = { x: [0, 60], series: [line!, { ...line!, metric: 'workspace:other' }] };
    render(<UPlotChart {...props(two)} labels={['First', 'Second']} palette={palette} />);
    const { legend, series } = plots[0]!.options as unknown as Options & { series: { dash?: number[] }[] };
    expect(series.map((line) => line.dash)).toEqual([undefined, undefined, [8, 4]]);
    expect(legend.markers.fill(null, 1)).toBe('#123456');
    expect(legend.markers.fill(null, 2)).toMatch(/^linear-gradient\(90deg, #123456 /);
  });

  it('draws the preview of the chart above on the time axis it shares, and nothing without one', () => {
    plots.length = 0;
    const found = props(data([0, 60]));
    const axis = { span: [0, 120] as const, ahead: { from: 60, now: 'now' } };
    const view = render(<UPlotChart {...found} axis={axis} formatAxis={(value) => `~${value}`} />);
    const options = plots[0]!.options as unknown as Options;
    expect(options.scales.x.range(null, 0, 60)).toEqual([0, 120]);
    expect(options.axes[1]!.values(null, [50])).toEqual(['~50']);
    const { ctx, drawn } = canvas();
    hooks(1).drawClear!(plotOf(ctx, 400));
    hooks(1).draw!(plotOf(ctx, 400));
    expect(drawn).toEqual([
      ['rect', PREVIEW_FILL, 60, 0, 340, 200],
      ['save'],
      ['move', 60, 0],
      ['line', 60, 200],
      ['stroke', NOW_STROKE, 1.5],
      ['text', '600 12px system-ui, sans-serif', NOW_STROKE, 'left', 'now', 66, 14],
      ['restore'],
    ]);
    // the preview switched off: the same chart on the new axis, drawn again without it
    const sets = plots[0]!.set.length;
    view.rerender(<UPlotChart {...found} axis={{ span: [0, 60] }} />);
    expect(plots).toHaveLength(1);
    expect(plots[0]!.set).toHaveLength(sets + 1);
    const off = canvas();
    hooks(1).drawClear!(plotOf(off.ctx, 400));
    hooks(1).draw!(plotOf(off.ctx, 400));
    expect(off.drawn).toEqual([]);
  });

  it('writes the first, middle and last time below the plot, and none while the axis has no range', () => {
    plots.length = 0;
    render(<UPlotChart {...props(data([0, 60, 120]))} />);
    const { ctx, drawn } = canvas();
    hooks(2).draw!({ ...plotOf(ctx, 400), scales: { x: {} } });
    expect(drawn).toEqual([]);
    hooks(2).draw!({ ...plotOf(ctx, 400), scales: { x: { min: 0, max: 120 } } });
    expect(drawn.filter((step) => step[0] === 'text').map((step) => step.slice(3))).toEqual([
      ['left', '0', 0, 206],
      ['center', '60', 200, 206],
      ['right', '120', 400, 206],
    ]);
  });

  it('marks the last measured point of every shown line, with a preview only of its measured part', () => {
    plots.length = 0;
    const x = [0, 60, 120];
    const view = render(<UPlotChart {...props(data(x))} />);
    const plain = canvas();
    hooks(3).draw!({
      ...plotOf(plain.ctx, 400),
      series: [{}, {}, { show: false }, {}],
      data: [x, [50, 40, null], [1, 2, 3], [null, null, null]],
    });
    // the second line is hidden and the third has no value: neither has a dot
    expect(plain.drawn).toEqual([['save'], ['dot', LIGHT.line[0], 60, 120, 2], ['restore']]);
    view.unmount();
    render(<UPlotChart {...props(data(x), ahead(60))} />);
    const foreseen = canvas();
    hooks(4).draw!({
      ...plotOf(foreseen.ctx, 400),
      series: [{}, {}, {}, {}, {}],
      data: [x, [50, null, null], [50, 60, 70], [10, 20, null], [20, 30, 40]],
    });
    expect(foreseen.drawn).toEqual([
      ['save'],
      ['dot', LIGHT.line[0], 0, 100, 2],
      ['dot', LIGHT.line[1], 60, 160, 2],
      ['restore'],
    ]);
  });

  it('spans the value axis from zero', () => {
    plots.length = 0;
    const view = render(<UPlotChart {...props(data([0, 60]))} />);
    const options = plots[0]!.options as unknown as Options;
    // a fixed top (100 %)
    expect(options.scales.y.range(null, 0, 40)).toEqual([0, 100]);
    // without one: the largest value is the top (the design's charts), at least one unit high
    const { yMax: _top, ...free } = props(data([0, 60]));
    view.rerender(<UPlotChart {...free} />);
    const range = (plots.at(-1)!.options as unknown as Options).scales.y.range;
    expect(range(null, 0, 40)).toEqual([0, 40]);
    expect(range(null, 0, 0)).toEqual([0, 1]);
  });
});

interface Options {
  height: number;
  legend: { show: boolean; live: boolean; markers: { fill: (plot: unknown, index: number) => string } };
  plugins: { hooks: Record<string, unknown> }[];
  scales: {
    x: { range: (plot: unknown, min: number, max: number) => [number, number] };
    y: { range: (plot: unknown, min: number, max: number) => [number, number] };
  };
  axes: {
    font?: string;
    size: number | ((plot: unknown, labels: string[], axis: number, cycle: number) => number);
    splits: (plot: unknown, axis: number, min: number, max: number) => number[];
    values: (plot: unknown, ticks: number[]) => string[];
  }[];
}
