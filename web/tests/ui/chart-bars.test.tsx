// U-WEB-ui-charts (SUB-HOURS, ADR-896): a bar chart – every point a bar from its time for `bars` seconds, several series
// stacked. The shared parts (`bars.ts`: the time axis up to the end of the last bar, the bar the cursor stands in, the
// keys that move from bar to bar, the rectangles of the narrow drawing, the stacking), the uPlot chart as bars whose
// tooltip names the bar under the cursor and that takes the focus – the arrow keys, Home and End choose a bar, its
// tooltip is read out, leaving hides it – and the drawing below the wide breakpoint across the card (ADR-3670). uPlot
// itself is replaced here (drawn in the browser specs).
import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { ChartData } from '../../src/core/monitoring/series';
import {
  axisPlace,
  BAR_PAGE,
  barAt,
  barIndex,
  barKey,
  barRange,
  shownBars,
  sparkBars,
  stacked,
} from '../../src/ui/charts/bars';
import { Sparkline } from '../../src/ui/charts/Sparkline';
import type { ChartProps } from '../../src/ui/charts/types';
import UPlotChart, { aligned, pointIndex, xRange } from '../../src/ui/charts/UPlotChart';

interface Series {
  label?: string;
  fill?: string;
  paths?: unknown;
  points?: { show: boolean };
}

interface Options {
  series: Series[];
  axes: { label?: string }[];
  cursor: { dataIdx: (plot: unknown, series: number, closest: number, seconds: number) => number };
  scales: { x: { range: (plot: unknown, min: number, max: number) => [number, number] } };
  plugins: { hooks: { setCursor?: (plot: unknown) => void } }[];
}

const { plots } = vi.hoisted(() => ({
  plots: [] as {
    options: Options;
    data: number[][];
    cursors: { left: number; top: number }[];
    over: HTMLDivElement;
    plot: unknown;
  }[],
}));

vi.mock('uplot', () => {
  class Plot {
    static pxRatio = 2;
    static paths = { stepped: () => () => null, bars: (options: unknown) => ({ bars: options }) };
    readonly over = document.createElement('div');
    readonly bbox = { left: 0, top: 0, width: 400, height: 300 };
    readonly cursor: { idx: number | null; left: number; top: number } = { idx: null, left: -10, top: -10 };
    data: number[][];
    readonly record;
    constructor(options: Options, data: number[][]) {
      this.data = data;
      this.record = { options, data, cursors: [] as { left: number; top: number }[], over: this.over, plot: this };
      plots.push(this.record);
    }
    valToPos(value: number) {
      return value / 10;
    }
    posToVal(position: number) {
      return position * 10;
    }
    setCursor(cursor: { left: number; top: number }) {
      this.record.cursors.push(cursor);
      this.cursor.left = cursor.left;
      this.cursor.top = cursor.top;
      this.cursor.idx = cursor.left < 0 ? null : this.record.options.cursor.dataIdx(this, 1, 0, cursor.left * 10);
      for (const plugin of this.record.options.plugins) plugin.hooks.setCursor?.(this);
    }
    setData(data: number[][]) {
      this.data = data;
    }
    setSize() {}
    destroy() {}
  }
  return { default: Plot };
});

/** Three hours: 1250 tokens, none, 37. */
const DATA: ChartData = { x: [0, 3600, 7200], series: [{ metric: 'tokens', values: [1250, 0, 37] }] };

const props = (overrides: Partial<ChartProps> = {}): ChartProps => ({
  title: 'Token use per hour',
  data: DATA,
  labels: ['Tokens'],
  format: (value) => `${value} tokens`,
  formatTime: (seconds) => `hour ${seconds}`,
  formatTick: (seconds) => String(seconds),
  bars: 3600,
  ...overrides,
});

/** Three hours of two lines: the workspace's and the user's own use of other subscriptions. */
const TWO: ChartData = {
  x: [0, 3600, 7200],
  series: [
    { metric: 'workspace:claude', values: [1000, 0, 30] },
    { metric: 'other:claude', values: [250, 5, 7] },
  ],
};
const two = () => props({ data: TWO, labels: ['DFX Workspace · Claude', 'Other subscriptions (your use) · Claude'] });

describe('the parts of a bar chart', () => {
  it('spans the axis to the end of the last bar and finds the bar under the cursor', () => {
    expect(barRange(0, 7200, 3600)).toEqual([0, 10_800]);
    expect(xRange(undefined, 0, 7200, 3600)).toEqual([0, 10_800]);
    expect(xRange(undefined, 0, 7200)).toEqual([0, 7200]);
    // a preview's span wins
    const preview = { from: 0, caption: '', short: '', now: '', mark: '', top: 100, span: [1, 2] as const };
    expect(xRange(preview, 0, 7200, 3600)).toEqual([1, 2]);
    // the time axis shared with the chart above wins over the bars' own
    expect(xRange(undefined, 0, 7200, 3600, { span: [5, 6] })).toEqual([5, 6]);
    // in the right half of a bar the nearest point is the next bar's: the bar it is in counts
    expect(barIndex(DATA.x, 3000, 1)).toBe(0);
    // where no bar is, none: before the first and after the end of the last
    expect(barAt(DATA.x, 3000, 3600)).toBe(0);
    expect(barAt(DATA.x, -1, 3600)).toBeNull();
    expect(barAt(DATA.x, 10_800, 3600)).toBeNull();
    // the bars on an axis: a bar cut by an end counts, one beside the axis does not
    expect(shownBars(DATA.x, 1800, 9000, 3600)).toEqual([0, 2]);
    expect(shownBars(DATA.x, 3600, 7200, 3600)).toEqual([1, 1]);
    expect(shownBars(DATA.x, 20_000, 30_000, 3600)).toBeNull();
    expect(barIndex(DATA.x, 3600, 0)).toBe(1);
    expect(barIndex(DATA.x, 99_999, 0)).toBe(2);
    expect(barIndex(DATA.x, -5, 0)).toBe(0);
    expect(pointIndex(DATA.x, 3000, { bars: 3600 }, 1)).toBe(0);
    expect(pointIndex(DATA.x, 3000, {}, 1)).toBe(1);
  });

  it('moves from bar to bar with the keys', () => {
    expect(barKey('ArrowLeft', null, 3)).toBe(2);
    expect(barKey('Home', null, 3)).toBe(2);
    expect(barKey('Enter', null, 3)).toBeNull();
    expect(barKey('ArrowLeft', 1, 3)).toBe(0);
    expect(barKey('ArrowLeft', 0, 3)).toBe(0);
    expect(barKey('ArrowRight', 1, 3)).toBe(2);
    expect(barKey('ArrowRight', 2, 3)).toBe(2);
    expect(barKey('Home', 2, 3)).toBe(0);
    expect(barKey('End', 0, 3)).toBe(2);
    expect(barKey('a', 0, 3)).toBeNull();
    expect(barKey('toString', null, 3)).toBeNull();
    expect(barKey('toString', 1, 3)).toBeNull();
    // a day of hours with Page Up and Page Down, within the bars
    expect(barKey('PageDown', null, 100)).toBe(99);
    expect(barKey('PageUp', 99, 100)).toBe(99 - BAR_PAGE);
    expect(barKey('PageUp', 10, 100)).toBe(0);
    expect(barKey('PageDown', 10, 100)).toBe(10 + BAR_PAGE);
    expect(barKey('PageDown', 90, 100)).toBe(99);
  });

  it('draws the used bars of the narrow drawing as one path', () => {
    expect(sparkBars([10, 0, 5, null], 10, 120, 32)).toBe('M0.0 32 V0.0 H30.0 V32 Z M60.0 32 V16.0 H90.0 V32 Z');
    expect(sparkBars([], 1, 120, 32)).toBe('');
  });

  it('places the bars of the narrow drawing on a shared time axis, cut at its ends', () => {
    // the axis from 1800 to 5400 in a box of 120: a third of it is 1200 seconds
    expect([1800, 3600, 5400, 0, 9000].map((at) => axisPlace(at, [1800, 5400], 120))).toEqual([0, 60, 120, 0, 120]);
    // an axis without a length (one point) puts every time in the middle, never at a place that is no number
    expect(axisPlace(1800, [1800, 1800], 120)).toBe(60);
    const place = (index: number) =>
      [axisPlace(DATA.x[index]!, [1800, 5400], 120), axisPlace(DATA.x[index]! + 3600, [1800, 5400], 120)] as const;
    // the first bar is cut by the start of the axis, the second by its end, the third lies beside it
    expect(sparkBars([10, 5, 10], 10, 120, 32, place)).toBe('M0.0 32 V0.0 H60.0 V32 Z M60.0 32 V16.0 H120.0 V32 Z');
  });

  it('stacks several series: each top the sum of its value and those of the later series', () => {
    // ADR-896: one part per line of the course, the first line on top, the whole bar the sum of all
    expect(
      stacked([
        [3, 0, null, 1],
        [2, 4, 1, null],
        [1, 0, 0, 5],
      ]),
    ).toEqual([
      [6, 4, 1, 6],
      [3, 4, 1, 5],
      [1, 0, 0, 5],
    ]);
    // one series keeps its values (a missing one counts 0); a series shorter than the others counts 0 after its end
    expect(stacked([[1, null, 3]])).toEqual([[1, 0, 3]]);
    expect(stacked([[1], [2, 2]])).toEqual([
      [3, 2],
      [2, 2],
    ]);
    expect(stacked([])).toEqual([]);
  });
});

describe('the bars of several series', () => {
  it('are stacked in uPlot, the tooltip with the value of each series', () => {
    plots.length = 0;
    render(<UPlotChart {...two()} />);
    const [{ options, data, over, plot }] = plots as [(typeof plots)[number]];
    // the tops of the stacked bars: the first series over the second, its top the sum of both
    expect(data).toEqual([
      [0, 3600, 7200],
      [1250, 5, 37],
      [250, 5, 7],
    ]);
    expect(aligned(two())).toEqual(data);
    // each in the colour of its position, as the course draws its lines
    expect(options.series.slice(1).map((series) => series.fill)).toEqual(['#1d4ed8', '#b45309']);
    act(() => (plot as { setCursor: (cursor: object) => void }).setCursor({ left: 300, top: 50 }));
    const tooltip = over.querySelector('[role="tooltip"]') as HTMLDivElement;
    expect(tooltip.textContent).toBe(
      'hour 0\nDFX Workspace · Claude: 1000 tokens\nOther subscriptions (your use) · Claude: 250 tokens',
    );
    // the values of a chart of lines are not stacked
    expect(aligned({ ...two(), bars: undefined })).toEqual([TWO.x, TWO.series[0]!.values, TWO.series[1]!.values]);
  });

  it('name the hub\'s total of the bar after its series (ADR-896 section 8), "–" where the hub sent none', () => {
    plots.length = 0;
    render(<UPlotChart {...two()} totals={{ label: 'Total', values: [1250, 5] }} />);
    const [{ over, plot }] = plots as [(typeof plots)[number]];
    const tooltip = over.querySelector('[role="tooltip"]') as HTMLDivElement;
    act(() => (plot as { setCursor: (cursor: object) => void }).setCursor({ left: 300, top: 50 }));
    expect(tooltip.textContent).toBe(
      'hour 0\nDFX Workspace · Claude: 1000 tokens\nOther subscriptions (your use) · Claude: 250 tokens\nTotal: 1250 tokens',
    );
    act(() => (plot as { setCursor: (cursor: object) => void }).setCursor({ left: 1000, top: 50 }));
    expect(tooltip.textContent!.split('\n').at(-1)).toBe('Total: –');
  });

  it('are stacked in the narrow drawing on the scale of the highest bar', () => {
    render(<Sparkline {...two()} emptyLabel="–" />);
    const bars = screen.getByTestId('monitoring.chart.sparkline').querySelectorAll('[data-part="bars"]');
    expect([...bars].map((bar) => bar.getAttribute('fill'))).toEqual(['#1d4ed8', '#b45309']);
    // 1250 tokens fill the box; the second series' part of it is the lower fifth; three hours on an axis up to the end
    // of the last bar: thirds of the drawing
    expect(bars[0]).toHaveAttribute('d', sparkBars([1250, 5, 37], 1250, 1200, 320));
    expect(bars[1]).toHaveAttribute('d', sparkBars([250, 5, 7], 1250, 1200, 320));
    expect(bars[0]!.getAttribute('d')).toMatch(/^M0\.0 320 V0\.0 H400\.0 V320 Z/);
    // named with the newest value of each series, not with the tops, and with the scale of the highest stack
    expect(screen.getByRole('img')).toHaveAccessibleName(
      'DFX Workspace · Claude: 30 tokens · Other subscriptions (your use) · Claude: 7 tokens · 0 tokens–1250 tokens · 0 – 10800',
    );
  });
});

describe('the uPlot chart as bars', () => {
  it('on a time axis shared with the chart above: no tooltip beside the bars, the keys choose a shown bar', () => {
    plots.length = 0;
    render(<UPlotChart {...props({ axis: { span: [4000, 9000] } })} />);
    const [record] = plots as [(typeof plots)[number]];
    const tooltip = record.over.querySelector('[role="tooltip"]') as HTMLDivElement;
    const setCursor = (left: number) =>
      act(() => (record.plot as { setCursor: (cursor: object) => void }).setCursor({ left, top: 50 }));
    // the mouse right of the last bar's end: no bar, no tooltip
    setCursor(1100);
    expect(tooltip.hidden).toBe(true);
    setCursor(800);
    expect(tooltip.textContent).toBe('hour 7200\nTokens: 37 tokens');
    // the first bar lies before the axis: the newest is cut by its end, Home chooses the second; each in the middle of
    // its shown part
    const chart = screen.getByRole('group', { name: 'Token use per hour' });
    act(() => chart.focus());
    expect(record.cursors.at(-1)).toEqual({ left: (7200 + 9000) / 2 / 10, top: 75 });
    fireEvent.keyDown(chart, { key: 'Home' });
    expect(record.cursors.at(-1)).toEqual({ left: (4000 + 7200) / 2 / 10, top: 75 });
    expect(screen.getByTestId('monitoring.chart.live')).toHaveTextContent('hour 3600 Tokens: 0 tokens');
    fireEvent.keyDown(chart, { key: 'ArrowLeft' });
    expect(record.cursors.at(-1)).toEqual({ left: (4000 + 7200) / 2 / 10, top: 75 });
  });

  it('on an axis beside every bar: the keys choose nothing', () => {
    plots.length = 0;
    render(<UPlotChart {...props({ axis: { span: [20_000, 30_000] } })} />);
    const [record] = plots as [(typeof plots)[number]];
    const chart = screen.getByRole('group', { name: 'Token use per hour' });
    act(() => chart.focus());
    expect(fireEvent.keyDown(chart, { key: 'Home' })).toBe(true);
    expect(record.cursors).toEqual([]);
  });

  it('draws filled bars, its tooltip names the bar under the cursor', () => {
    plots.length = 0;
    render(<UPlotChart {...props()} />);
    const [{ options, over, plot }] = plots as [(typeof plots)[number]];
    expect(options.series[1]).toMatchObject({
      label: 'Tokens',
      fill: '#1d4ed8',
      paths: { bars: { size: [0.8, Infinity], align: 1 } },
      points: { show: false },
    });
    expect(options.scales.x.range(null, 0, 7200)).toEqual([0, 10_800]);
    expect(options.cursor.dataIdx({ data: [DATA.x] }, 1, 1, 3000)).toBe(0);
    // the mouse in the right half of the first bar: its hour and its value
    act(() => (plot as { setCursor: (cursor: object) => void }).setCursor({ left: 300, top: 50 }));
    const tooltip = over.querySelector('[role="tooltip"]') as HTMLDivElement;
    expect(tooltip.hidden).toBe(false);
    expect(tooltip.textContent).toBe('hour 0\nTokens: 1250 tokens');
    // the mouse alone is not read out
    expect(screen.getByTestId('monitoring.chart.live')).toHaveTextContent('');
  });

  it('takes the focus: the keys choose a bar, its tooltip is read out, leaving hides it', () => {
    plots.length = 0;
    const view = render(<UPlotChart {...props()} />);
    const [record] = plots as [(typeof plots)[number]];
    const chart = screen.getByRole('group', { name: 'Token use per hour' });
    const live = screen.getByTestId('monitoring.chart.live');
    const tooltip = record.over.querySelector('[role="tooltip"]') as HTMLDivElement;
    // the focus chooses the newest bar, in the middle of the bar and of the plot
    act(() => chart.focus());
    expect(record.cursors.at(-1)).toEqual({ left: (7200 + 1800) / 10, top: 300 / 2 / 2 });
    expect(live).toHaveTextContent('hour 7200 Tokens: 37 tokens');
    fireEvent.keyDown(chart, { key: 'ArrowLeft' });
    expect(live).toHaveTextContent('hour 3600 Tokens: 0 tokens');
    fireEvent.keyDown(chart, { key: 'Home' });
    expect(tooltip.textContent).toBe('hour 0\nTokens: 1250 tokens');
    // another key moves nothing and is left to the page
    const cursors = record.cursors.length;
    expect(fireEvent.keyDown(chart, { key: 'Tab' })).toBe(true);
    expect(record.cursors).toHaveLength(cursors);
    fireEvent.keyDown(chart, { key: 'End' });
    expect(live).toHaveTextContent('hour 7200 Tokens: 37 tokens');
    // leaving the chart hides the tooltip; coming back starts at the newest bar again
    act(() => chart.blur());
    expect(record.cursors.at(-1)).toEqual({ left: -10, top: -10 });
    expect(tooltip.hidden).toBe(true);
    fireEvent.keyDown(chart, { key: 'ArrowRight' });
    expect(record.cursors.at(-1)).toEqual({ left: (7200 + 1800) / 10, top: 75 });
    act(() => chart.blur());
    // a click focuses the chart without moving the cursor to a bar; the next focus by the keyboard does again
    const before = record.cursors.length;
    fireEvent.mouseDown(chart);
    act(() => chart.focus());
    expect(record.cursors).toHaveLength(before);
    // the mouse over a bar of the focused chart shows its tooltip, but only a bar chosen with the keys is read out
    act(() => (record.plot as { setCursor: (cursor: object) => void }).setCursor({ left: 300, top: 50 }));
    expect(tooltip.textContent).toBe('hour 0\nTokens: 1250 tokens');
    expect(live).toHaveTextContent('hour 7200 Tokens: 37 tokens');
    act(() => chart.blur());
    act(() => chart.focus());
    expect(record.cursors.at(-1)).toEqual({ left: (7200 + 1800) / 10, top: 75 });
    // a click while the chart has the focus: leaving and coming back by the keyboard still chooses a bar
    fireEvent.keyDown(chart, { key: 'Home' });
    fireEvent.mouseDown(chart);
    act(() => chart.blur());
    act(() => chart.focus());
    expect(record.cursors.at(-1)).toEqual({ left: (7200 + 1800) / 10, top: 75 });
    // a chart of lines takes no focus
    view.rerender(<UPlotChart {...props({ bars: undefined })} />);
    expect(screen.queryByRole('group')).toBeNull();
    expect(screen.queryByTestId('monitoring.chart.live')).toBeNull();
    const lines = plots.at(-1)!.options;
    expect(lines.series[1]).toMatchObject({ label: 'Tokens', width: 2 });
    expect(lines.series[1]!.fill).toBeUndefined();
  });
});

describe('the narrow drawing of a bar chart', () => {
  it('draws the bars of each series as one path across the card, named with the newest value and the scale', () => {
    render(<Sparkline {...props()} emptyLabel="–" />);
    const bars = screen.getByTestId('monitoring.chart.sparkline').querySelectorAll('[data-part="bars"]');
    expect(bars).toHaveLength(1);
    expect(bars[0]).toHaveAttribute('fill', '#1d4ed8');
    // the hour of 1250 tokens fills the box, the hour without use has no bar, 37 tokens a low one; each bar from its
    // time to its end on the axis up to the end of the last bar
    expect(bars[0]).toHaveAttribute('d', 'M0.0 320 V0.0 H400.0 V320 Z M800.0 320 V310.5 H1200.0 V320 Z');
    expect(screen.getByRole('img')).toHaveAccessibleName('Tokens: 37 tokens · 0 tokens–1250 tokens · 0 – 10800');
    // the one form of every chart: stretched to the width of its card, never a size in pixels
    expect(screen.getByRole('img')).toHaveClass('block', 'w-full', 'h-32');
    expect(screen.getByRole('img')).not.toHaveAttribute('width');
    expect(screen.getByRole('img')).toHaveAttribute('preserveAspectRatio', 'none');
    expect(screen.getByTestId('monitoring.chart.scale.values')).toHaveTextContent('0 tokens–1250 tokens');
    expect(screen.getByTestId('monitoring.chart.scale.times')).toHaveTextContent('010800');
    expect(document.querySelector('[data-part="now"]')).toBeNull();
  });

  it('stands on the time axis of the chart above it, with its preview and its line "now"', () => {
    const axis = { span: [0, 21_600] as const, ahead: { from: 10_800, now: 'now' } };
    const view = render(<Sparkline {...props({ axis })} emptyLabel="–" />);
    const part = (name: string) => view.container.querySelector(`[data-part="${name}"]`);
    // three hours of six: the left half of the box; "now" in its middle, the preview's background right of it
    expect(part('bars')).toHaveAttribute('d', 'M0.0 320 V0.0 H200.0 V320 Z M400.0 320 V310.5 H600.0 V320 Z');
    expect(part('now')).toHaveAttribute('x1', '600');
    expect(part('ahead')).toHaveAttribute('x', '600');
    expect(part('ahead')).toHaveAttribute('width', '600');
    // the ends of the shared axis are named
    expect(part('start')).toHaveTextContent('0');
    expect(part('end')).toHaveTextContent('21600');
    // the preview switched off: the bars on the axis alone
    view.rerender(<Sparkline {...props({ axis: { span: [0, 10_800] } })} emptyLabel="–" />);
    expect(part('bars')).toHaveAttribute('d', 'M0.0 320 V0.0 H400.0 V320 Z M800.0 320 V310.5 H1200.0 V320 Z');
    expect(part('now')).toBeNull();
    expect(part('ahead')).toBeNull();
  });

  it('places a line at the times of its points on the shared axis, else on the axis of its own points', () => {
    // three points of an hour each on an axis that ends one hour after the last: thirds of the box, as the bars
    const line = props({ bars: undefined, isolated: true, axis: { span: [0, 10_800] } });
    const gap: ChartData = { x: DATA.x, series: [{ metric: 'tokens', values: [100, null, 50] }] };
    const view = render(<Sparkline {...line} emptyLabel="–" />);
    const path = () => view.container.querySelector('path[stroke-width="2"]');
    expect(path()?.getAttribute('d')).toMatch(/^M0\.0 0\.0 L400\.0 320\.0 L800\.0 /);
    // a point between two gaps stands on the axis as well
    view.rerender(<Sparkline {...line} data={gap} emptyLabel="–" />);
    const dots = [...view.container.querySelectorAll('[data-part="isolated"]')];
    expect(dots.map((dot) => dot.getAttribute('d'))).toEqual(['M0.0 0.0 h0.01', 'M800.0 160.0 h0.01']);
    // without an axis the first point stands at the left end and the last at the right end
    view.rerender(<Sparkline {...line} axis={undefined} emptyLabel="–" />);
    expect(path()?.getAttribute('d')).toMatch(/^M0\.0 0\.0 L600\.0 320\.0 L1200\.0 /);
    // unevenly spaced points stand at their times, not evenly by their index
    const uneven: ChartData = { x: [0, 1000, 4000], series: [{ metric: 'tokens', values: [10, 10, 10] }] };
    view.rerender(<Sparkline {...line} axis={undefined} data={uneven} emptyLabel="–" />);
    expect(path()?.getAttribute('d')).toBe('M0.0 0.0 L300.0 0.0 L1200.0 0.0');
  });

  it('spans the content width, the names with their values and colours below it', () => {
    const axis = { span: [0, 21_600] as const, ahead: { from: 10_800, now: 'now' } };
    const view = render(<Sparkline {...two()} axis={axis} emptyLabel="–" />);
    const svg = screen.getByRole('img');
    // stretched to the width of its card, whatever its label: no width in pixels
    expect(svg).toHaveClass('block', 'w-full', 'h-32');
    expect(svg).not.toHaveAttribute('width');
    expect(svg).toHaveAttribute('preserveAspectRatio', 'none');
    expect(svg).toHaveAttribute('viewBox', '0 -8 1200 336');
    // "now" in the middle of the shared axis, over the full height of the drawing, its stroke not stretched
    const now = view.container.querySelector('[data-part="now"]')!;
    expect(['x1', 'x2', 'y1', 'y2'].map((name) => now.getAttribute(name))).toEqual(['600', '600', '-8', '328']);
    expect(now).toHaveAttribute('vector-effect', 'non-scaling-stroke');
    const label = 'DFX Workspace · Claude: 30 tokens · Other subscriptions (your use) · Claude: 7 tokens';
    expect(svg).toHaveAccessibleName(`${label} · 0 tokens–1250 tokens · 0 – 21600`);
    const names = screen.getByTestId('monitoring.chart.names');
    expect(names).toHaveTextContent(label);
    // the visible rows are hidden from a screen reader, which hears the drawing's name once
    expect(names).toHaveAttribute('aria-hidden', 'true');
    expect([...names.querySelectorAll('span')].map((swatch) => swatch.style.backgroundColor)).toEqual([
      'rgb(29, 78, 216)',
      'rgb(180, 83, 9)',
    ]);
  });
});
