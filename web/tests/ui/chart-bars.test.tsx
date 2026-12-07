// U-WEB-ui-charts (SUB-HOURS): a bar chart – every point a bar from its time for `bars` seconds. The shared parts
// (`bars.ts`: the time axis up to the end of the last bar, the bar the cursor stands in, the keys that move from bar to
// bar, the rectangles of a sparkline), the uPlot chart as bars with named axes whose tooltip names the bar under the
// cursor and that takes the focus – the arrow keys, Home and End choose a bar, its tooltip is read out, leaving hides it
// – and the sparkline of a phone. uPlot itself is replaced here (drawn in the browser specs).
import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { ChartData } from '../../src/core/monitoring/series';
import { BAR_PAGE, barIndex, barKey, barRange, sparkBars } from '../../src/ui/charts/bars';
import { Sparkline } from '../../src/ui/charts/Sparkline';
import type { ChartProps } from '../../src/ui/charts/types';
import UPlotChart, { pointIndex, xRange } from '../../src/ui/charts/UPlotChart';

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
  axes: { x: 'Hour (your time)', y: 'Tokens per hour' },
  ...overrides,
});

describe('the parts of a bar chart', () => {
  it('spans the axis to the end of the last bar and finds the bar under the cursor', () => {
    expect(barRange(0, 7200, 3600)).toEqual([0, 10_800]);
    expect(xRange(undefined, 0, 7200, 3600)).toEqual([0, 10_800]);
    expect(xRange(undefined, 0, 7200)).toEqual([0, 7200]);
    // a preview's span wins
    const preview = { from: 0, caption: '', short: '', now: '', mark: '', top: 100, span: [1, 2] as const };
    expect(xRange(preview, 0, 7200, 3600)).toEqual([1, 2]);
    // in the right half of a bar the nearest point is the next bar's: the bar it is in counts
    expect(barIndex(DATA.x, 3000, 1)).toBe(0);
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

  it('draws the used bars of a sparkline as one path', () => {
    expect(sparkBars([10, 0, 5, null], 10, 120, 32)).toBe('M0.0 32 V0.0 H30.0 V32 Z M60.0 32 V16.0 H90.0 V32 Z');
    expect(sparkBars([], 1, 120, 32)).toBe('');
  });
});

describe('the uPlot chart as bars', () => {
  it('draws filled bars with named axes, its tooltip names the bar under the cursor', () => {
    plots.length = 0;
    render(<UPlotChart {...props()} />);
    const [{ options, over, plot }] = plots as [(typeof plots)[number]];
    expect(options.series[1]).toMatchObject({
      label: 'Tokens',
      fill: '#1d4ed8',
      paths: { bars: { size: [0.8, Infinity], align: 1 } },
      points: { show: false },
    });
    expect(options.axes.map((axis) => axis.label)).toEqual(['Hour (your time)', 'Tokens per hour']);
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
    view.rerender(<UPlotChart {...props({ bars: undefined, axes: undefined })} />);
    expect(screen.queryByRole('group')).toBeNull();
    expect(screen.queryByTestId('monitoring.chart.live')).toBeNull();
    const lines = plots.at(-1)!.options;
    expect(lines.series[1]).toMatchObject({ label: 'Tokens', width: 2 });
    expect(lines.series[1]!.fill).toBeUndefined();
    expect(lines.axes.map((axis) => axis.label)).toEqual([undefined, undefined]);
  });
});

describe('the sparkline of a bar chart', () => {
  it('draws the bars of each series as one path with the newest value as its label', () => {
    render(<Sparkline {...props()} emptyLabel="–" />);
    const bars = screen.getByTestId('monitoring.chart.sparkline').querySelectorAll('[data-part="bars"]');
    expect(bars).toHaveLength(1);
    expect(bars[0]).toHaveAttribute('fill', '#1d4ed8');
    // the hour of 1250 tokens fills the box, the hour without use has no bar, 37 tokens a low one
    expect(bars[0]).toHaveAttribute('d', 'M0.0 32 V0.0 H40.0 V32 Z M80.0 32 V31.1 H120.0 V32 Z');
    expect(screen.getByRole('img')).toHaveAccessibleName('Tokens: 37 tokens');
  });
});
