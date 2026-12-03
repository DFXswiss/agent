// U-WEB-ui-charts (06-web.md section 9.1, ADR-091 section 3d): the uPlot chart is built once and takes new points as
// they come – a new read, or a preview whose start moves with the page's clock – without being built again (a tooltip,
// the series hidden in the legend and the canvas stay); it is built again when its labels, its top or its preview's
// presence or texts change. uPlot itself is replaced here (drawn in the browser specs).
import { render } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { ChartData } from '../../src/core/monitoring/series';
import type { ChartPreview, ChartProps } from '../../src/ui/charts/types';
import UPlotChart from '../../src/ui/charts/UPlotChart';

const { plots } = vi.hoisted(() => ({
  plots: [] as { options: { series: { label?: string }[] }; data: unknown[]; set: unknown[][]; gone: boolean }[],
}));

vi.mock('uplot', () => {
  class Plot {
    static pxRatio = 1;
    static paths = { stepped: () => () => null };
    readonly over = document.createElement('div');
    readonly record;
    constructor(options: { series: { label?: string }[] }, data: unknown[]) {
      this.record = { options, data, set: [] as unknown[][], gone: false };
      plots.push(this.record);
    }
    setData(data: unknown[]) {
      this.record.set.push(data);
    }
    setSize() {}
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
});
