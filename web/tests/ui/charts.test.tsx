// U-WEB-ui-charts: the chart frame (uPlot on wide screens – replaced here, drawn in the browser specs –, below the wide
// breakpoint the drawing across the card, ADR-3670), the media query hook, the path of the narrow drawing and a chart
// with a preview (ADR-091 section 3d).
import { act, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { Chart } from '../../src/ui/charts/Chart';
import { DataTable, TABLE_ROWS } from '../../src/ui/charts/DataTable';
import { fitting, nowValues, pointKind, pointTime, splitAt, stepIndex, topPoints } from '../../src/ui/charts/preview';
import { BOX, Sparkline, sparkAhead, sparkMax, sparkPath } from '../../src/ui/charts/Sparkline';
import { LIGHT, seriesColor, seriesDash, seriesMark } from '../../src/ui/charts/colors';
import { PREVIEW_FILL, SERIES_COLORS } from '../../src/ui/charts/types';
import { I18nProvider } from '../../src/ui/i18n';

vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: { title: string }) => <p data-testid="uplot">{props.title}</p>,
}));

afterEach(() => {
  delete (window as { matchMedia?: unknown }).matchMedia;
});

const props = {
  title: 'CPU',
  data: { x: [1, 2, 3], series: [{ metric: 'cpu_ratio' as const, values: [1, null, 2] }] },
  labels: ['CPU'],
  format: (value: number) => `${value} c`,
  formatTime: (seconds: number) => `t${seconds}`,
  formatTick: (seconds: number) => `k${seconds}`,
};

const wrap = (node: React.ReactNode) => <I18nProvider value={createI18n('en')}>{node}</I18nProvider>;

/** The row of the narrow drawing that names every line with its value (not the scale rows beside it). */
const names = () => screen.getByTestId('monitoring.chart.names').textContent;

describe('chart frame', () => {
  it('loads the uPlot chart on wide screens and without matchMedia', async () => {
    render(wrap(<Chart id="cpu" {...props} />));
    expect(await screen.findByTestId('uplot')).toHaveTextContent('CPU');
  });

  it('follows the media query', async () => {
    let listener: () => void = () => undefined;
    const list = {
      matches: true,
      addEventListener: vi.fn((_type: string, change: () => void) => (listener = change)),
      removeEventListener: vi.fn(),
    };
    window.matchMedia = vi.fn(() => list) as never;
    const view = render(wrap(<Chart id="cpu" {...props} />));
    expect(await screen.findByTestId('uplot')).toBeInTheDocument();
    list.matches = false;
    act(() => listener());
    expect(names()).toBe('CPU: 2 c');
    view.unmount();
    expect(list.removeEventListener).toHaveBeenCalledWith('change', listener);
  });
});

/** The x of an index when `count` points stand evenly over the drawing's width. */
const evenly = (count: number) => (index: number) => (count > 1 ? (index * BOX.width) / (count - 1) : 0);

describe('the narrow drawing', () => {
  it('draws segments, breaks at gaps and scales to the maximum', () => {
    expect(sparkPath([1, null, 2], 2, BOX, evenly(3))).toBe('M0.0 160.0 M1200.0 0.0');
    expect(sparkPath([0, 0], 1, BOX, evenly(2))).toBe('M0.0 320.0 L1200.0 320.0');
    expect(sparkPath([5], 5, BOX, evenly(1))).toBe('M0.0 0.0');
    expect(sparkPath([], 1, BOX, evenly(0))).toBe('');
  });

  it('labels the newest value or none', () => {
    render(
      wrap(
        <Sparkline
          {...props}
          data={{ x: [1], series: [{ metric: 'cpu_ratio', values: [null] }] }}
          emptyLabel="no data"
        />,
      ),
    );
    expect(names()).toBe('CPU: no data');
  });

  it('draws every series on one scale (or up to a fixed top) and labels the newest of each', () => {
    expect(sparkMax([[1, null], [4]])).toBe(4);
    expect(sparkMax([[null], []])).toBe(1);
    expect(sparkPath([1, 2], 4, BOX, evenly(2))).toBe('M0.0 240.0 L1200.0 160.0');
    const two = {
      x: [1, 2],
      series: [
        { metric: 'claude', values: [50, 25] },
        { metric: 'openai', values: [100, null] },
      ],
    };
    // a point between two gaps is a dot in every line, with `isolated` (which only the wide chart reads) and without
    const alone = { x: [1, 2, 3], series: [{ metric: 'open', values: [null, 4, null] }] };
    for (const isolated of [true, undefined]) {
      const dotted = render(
        wrap(<Sparkline {...props} data={alone} labels={['Open']} emptyLabel="none" isolated={isolated} />),
      );
      // at its time on the axis from 1 to 3 s: the middle of the drawing
      expect(dotted.container.querySelector('[data-part="isolated"]')).toHaveAttribute('d', 'M600.0 0.0 h0.01');
      dotted.unmount();
    }
    // one point: an axis without a length, the point in the middle and its one time named once
    const single = { x: [1], series: [{ metric: 'open', values: [2] }] };
    const one = render(wrap(<Sparkline {...props} data={single} labels={['Open']} emptyLabel="none" />));
    expect(one.container.querySelector('[data-part="isolated"]')).toHaveAttribute('d', 'M600.0 0.0 h0.01');
    expect(screen.getByTestId('monitoring.chart.scale.times')).toHaveTextContent(/^k1$/);
    one.unmount();
    // a point beside another is no dot: the line draws it
    const joined = { x: [1, 2, 3], series: [{ metric: 'open', values: [3, 4, null] }] };
    const plain = render(wrap(<Sparkline {...props} data={joined} labels={['Open']} emptyLabel="none" />));
    expect(plain.container.querySelector('[data-part="isolated"]')).toBeNull();
    plain.unmount();
    const none = { x: [1], series: [{ metric: 'claude', values: [null] }] };
    const empty = render(wrap(<Sparkline {...props} data={none} labels={['Claude']} emptyLabel="none" />));
    expect(names()).toBe('Claude: none');
    empty.unmount();
    const view = render(wrap(<Sparkline {...props} data={two} labels={['Claude', 'ChatGPT']} emptyLabel="none" />));
    const paths = view.container.querySelectorAll('path:not([data-part])');
    expect([...paths].map((path) => path.getAttribute('d'))).toEqual(['M0.0 160.0 L1200.0 240.0', 'M0.0 0.0']);
    expect([...paths].map((path) => path.getAttribute('stroke'))).toEqual([
      seriesColor(LIGHT, 0),
      seriesColor(LIGHT, 1),
    ]);
    // the second line's one value before its gap is a dot in its colour
    const dot = view.container.querySelector('[data-part="isolated"]');
    expect(dot).toHaveAttribute('d', 'M0.0 0.0 h0.01');
    expect(dot).toHaveAttribute('stroke', seriesColor(LIGHT, 1));
    expect(names()).toBe('Claude: 25 c · ChatGPT: 100 c');
    view.unmount();
    render(wrap(<Sparkline {...props} data={two} labels={['Claude', 'ChatGPT']} emptyLabel="none" yMax={200} />));
    expect(document.querySelector('path')!.getAttribute('d')).toBe('M0.0 240.0 L1200.0 280.0');
    // the scale names the fixed top
    expect(screen.getByTestId('monitoring.chart.scale.values')).toHaveTextContent('0–200 c');
  });

  it('cycles the series colors', () => {
    expect(seriesColor(LIGHT, 0)).toBe(SERIES_COLORS[0]);
    expect(seriesColor(LIGHT, SERIES_COLORS.length + 1)).toBe(SERIES_COLORS[1]);
  });

  it('tells the lines past the end of a palette apart by their dashes, in the drawing and beside the name', () => {
    const size = LIGHT.series.length;
    const looks = Array.from({ length: 10 * size }, (_, index) =>
      seriesMark(seriesColor(LIGHT, index), seriesDash(LIGHT, index)),
    );
    expect(new Set(looks).size).toBe(10 * size);
    expect(seriesDash(LIGHT, size - 1)).toBeUndefined();
    expect(seriesDash(LIGHT, size)).toEqual([8, 4]);
    expect(seriesDash(LIGHT, 4 * size)).toEqual([10, 3, 2, 3, 2, 3]);
    expect(seriesMark('red', undefined)).toBe('red');
    expect(seriesMark('red', [8, 4])).toBe(
      'linear-gradient(90deg, red 0.0% 33.3%, transparent 33.3% 50.0%, red 50.0% 83.3%, transparent 83.3% 100.0%)',
    );
    const lines = {
      x: [1, 2],
      series: [0, 1, 2].map((id) => ({ metric: `line ${id}`, values: [id, id] })),
    };
    const palette = LIGHT.series.slice(0, 2).map((light, index) => ({ name: `none-${index}`, light }));
    const labels = ['A', 'B', 'C'];
    const dashes = () =>
      [...document.querySelectorAll('svg path')].map((path) => path.getAttribute('stroke-dasharray'));
    const own = render(wrap(<Sparkline {...props} data={lines} labels={labels} emptyLabel="none" palette={palette} />));
    expect(dashes()).toEqual([null, null, '8 4']);
    own.unmount();
    // the chart tokens in turn stay as they are
    render(wrap(<Sparkline {...props} data={lines} labels={labels} emptyLabel="none" />));
    expect(dashes()).toEqual([null, null, null]);
  });
});

const preview = { from: 2, caption: 'Preview · long', short: 'Preview', now: 'now', mark: 'preview', top: 100 };

describe('a chart with a preview', () => {
  const data = {
    x: [1, 2, 5, 9],
    series: [
      { metric: 'a', values: [40, 50, 100, 100] },
      { metric: 'b', values: [null, 20, 60, 80] },
    ],
  };

  it('tells measured points, now and foreseen points apart, also in their time', () => {
    expect([1, 2, 3].map((seconds) => pointKind(seconds, preview))).toEqual(['measured', 'now', 'preview']);
    expect(pointKind(3, undefined)).toBe('measured');
    expect([1, 2, 3].map((seconds) => pointTime(seconds, preview, `t${seconds}`))).toEqual([
      't1',
      't2 · now',
      't3 · preview',
    ]);
    expect(pointTime(3, undefined, 't3')).toBe('t3');
  });

  it('reads the values at now for the sparkline and splits a series into its measured and foreseen part', () => {
    expect(nowValues(data, preview)).toEqual([50, 20]);
    // a line without a figure at now has none there, even with an older measured value
    expect(nowValues({ x: [1, 2, 9], series: [{ metric: 'a', values: [40, null, 100] }] }, preview)).toEqual([null]);
    // a chart without the point of now has no value at now
    expect(nowValues({ x: [1, 9], series: [{ metric: 'a', values: [40, 100] }] }, preview)).toEqual([null]);
    expect(splitAt(data.x, data.series[1]!.values, 2)).toEqual({
      measured: [null, 20, null, null],
      foreseen: [null, 20, 60, 80],
    });
  });

  it('stands the cursor on the step it is in, dots the first full point and fits the caption', () => {
    // before now (and without a preview) the nearest point; in the preview the last point at or before the cursor
    expect(stepIndex(data.x, 1.6, preview, 1)).toBe(1);
    expect(stepIndex(data.x, 8, undefined, 3)).toBe(3);
    expect(stepIndex(data.x, 4.9, preview, 2)).toBe(1);
    expect(stepIndex(data.x, 8, preview, 3)).toBe(2);
    expect(stepIndex(data.x, 9, preview, 3)).toBe(3);
    // a series that reaches the top in the preview is dotted at its first such point; one before now does not count
    expect(topPoints(data, preview)).toEqual([{ x: 5, position: 0 }]);
    expect(topPoints({ x: [1, 2], series: [{ metric: 'a', values: [100, 50] }] }, preview)).toEqual([]);
    const measure = (text: string) => text.length;
    expect(fitting(['Preview · long', 'Preview'], 20, measure)).toBe('Preview · long');
    expect(fitting(['Preview · long', 'Preview'], 10, measure)).toBe('Preview');
    expect(fitting(['Preview · long', 'Preview'], 3, measure)).toBe('');
  });

  it('draws the preview below the wide breakpoint, and marks the foreseen rows of the data table', async () => {
    const list = { matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() };
    window.matchMedia = vi.fn(() => list) as never;
    const view = render(wrap(<Chart id="free" {...props} data={data} labels={['A', 'B']} preview={preview} />));
    // named with the value of each line at now (never an older or a foreseen one) and the preview's caption; a screen
    // reader hears them once, with the value range and the time range
    const spark = screen.getByTestId('monitoring.chart.sparkline');
    expect(names()).toBe('A: 50 c · B: 20 c (now) · Preview · long');
    expect(spark.querySelector('svg')).toHaveAttribute(
      'aria-label',
      'A: 50 c · B: 20 c (now) · Preview · long · 0–100 c · k1 – k9',
    );
    // one time axis from 1 to 9 s over 1200: now (2 s) at 150; measured solid up to now, foreseen dashed as steps, a
    // dot where A reaches the top (5 s)
    expect(sparkAhead(data, preview, 100)).toEqual({
      now: 150,
      measured: ['M0.0 192.0 L150.0 160.0', 'M150.0 256.0'],
      foreseen: ['M150.0 160.0 H600.0 V0.0 H1200.0 V0.0', 'M150.0 256.0 H600.0 V128.0 H1200.0 V64.0'],
      dots: [{ x: 600, y: 0, position: 0 }],
    });
    // with the preview's axis (-2 to 6 s, now in its middle): now at 600 of 1200, whatever the first and last point
    expect(sparkAhead(data, { ...preview, span: [-2, 6] }, 100)).toEqual({
      now: 600,
      measured: ['M450.0 192.0 L600.0 160.0', 'M600.0 256.0'],
      foreseen: ['M600.0 160.0 H1050.0 V0.0 H1650.0 V0.0', 'M600.0 256.0 H1050.0 V128.0 H1650.0 V64.0'],
      dots: [{ x: 1050, y: 0, position: 0 }],
    });
    const paths = [...view.container.querySelectorAll('svg path')];
    expect(paths.map((path) => [path.getAttribute('d'), path.getAttribute('data-part')])).toEqual([
      ['M0.0 192.0 L150.0 160.0', null],
      ['M150.0 160.0 H600.0 V0.0 H1200.0 V0.0', 'preview'],
      ['M150.0 256.0', null],
      ['M150.0 256.0 H600.0 V128.0 H1200.0 V64.0', 'preview'],
      // the dot: the round end of a line without a length, which keeps its size in the stretched drawing
      ['M600 0 h0.01', 'dot'],
    ]);
    expect(paths[1]).toHaveAttribute('stroke-dasharray', '4 3');
    expect(paths[4]).toHaveAttribute('stroke', seriesColor(LIGHT, 0));
    for (const path of paths) expect(path).toHaveAttribute('vector-effect', 'non-scaling-stroke');
    expect(view.container.querySelector('svg circle')).toBeNull();
    expect(view.container.querySelector('svg rect')).toHaveAttribute('fill', PREVIEW_FILL);
    expect(view.container.querySelector('[data-part="now"]')).toHaveAttribute('x1', '150');
    await act(async () => screen.getByTestId('monitoring.chart.table-toggle').click());
    const rows = screen.getAllByTestId('monitoring.chart.table.row');
    expect(rows.map((row) => row.getAttribute('data-kind'))).toEqual(['preview', 'preview', 'now', 'measured']);
    expect(rows.map((row) => row.textContent)).toEqual([
      't9 · preview100 c80 c',
      't5 · preview100 c60 c',
      't2 · now50 c20 c',
      't140 c–',
    ]);
  });
});

describe('data table', () => {
  it('shows every bucket of a range, newest first', () => {
    render(wrap(<DataTable {...props} timeLabel="Time" />));
    const rows = screen.getAllByTestId('monitoring.chart.table.row');
    expect(rows.map((row) => row.textContent)).toEqual(['t32 c', 't2–', 't11 c']);
    expect(rows.every((row) => row.getAttribute('data-kind') === 'measured')).toBe(true);
    expect(screen.queryByTestId('monitoring.chart.table.cut')).toBeNull();
  });

  it('names the hub\'s total of every bucket in a column of its own, "–" where the hub sent none', () => {
    render(wrap(<DataTable {...props} totals={{ label: 'Total', values: [5, 2] }} timeLabel="Time" />));
    expect(screen.getByTestId('monitoring.chart.table.total')).toHaveTextContent('Total');
    const totals = screen.getAllByTestId('monitoring.chart.table.total.value');
    expect(totals.map((cell) => cell.textContent)).toEqual(['–', '2 c', '5 c']);
  });

  it('shows the points of a preview on top of the measured buckets of the longest range', () => {
    // 360 measured steps (90 days), then now and two foreseen points: nothing is cut
    const x = Array.from({ length: TABLE_ROWS + 3 }, (_, index) => index);
    const data = { x, series: [{ metric: 'free', values: x.map(() => 50) }] };
    render(wrap(<DataTable {...props} data={data} preview={{ ...preview, from: TABLE_ROWS }} timeLabel="Time" />));
    const rows = screen.getAllByTestId('monitoring.chart.table.row');
    expect(rows).toHaveLength(TABLE_ROWS + 3);
    expect(rows.at(-1)).toHaveAttribute('data-kind', 'measured');
    expect(screen.queryByTestId('monitoring.chart.table.cut')).toBeNull();
  });

  it('shows the step that holds the left end of a centred axis on top of the longest range', () => {
    // 361 measured steps (90 days and the step before them), then now and two foreseen points
    const x = Array.from({ length: TABLE_ROWS + 4 }, (_, index) => index);
    const data = { x, series: [{ metric: 'free', values: x.map(() => 50) }] };
    const from = TABLE_ROWS + 1;
    const centred = { ...preview, from, span: [from - TABLE_ROWS, from + TABLE_ROWS] as const };
    const view = render(wrap(<DataTable {...props} data={data} preview={centred} timeLabel="Time" />));
    expect(screen.getAllByTestId('monitoring.chart.table.row')).toHaveLength(TABLE_ROWS + 4);
    expect(screen.queryByTestId('monitoring.chart.table.cut')).toBeNull();
    view.unmount();
    // without a centred axis the bound stays the longest range: the oldest step is cut
    render(wrap(<DataTable {...props} data={data} preview={{ ...preview, from }} timeLabel="Time" />));
    expect(screen.getAllByTestId('monitoring.chart.table.row')).toHaveLength(TABLE_ROWS + 3);
    expect(screen.getByTestId('monitoring.chart.table.cut')).toBeVisible();
  });

  it('renders at most the buckets of the longest range', () => {
    expect(TABLE_ROWS).toBe(360);
    const x = Array.from({ length: 20_000 }, (_, index) => index);
    const data = { x, series: [{ metric: 'cpu_ratio' as const, values: x.map((value) => value) }] };
    render(wrap(<DataTable {...props} data={data} timeLabel="Time" />));
    const rows = screen.getAllByTestId('monitoring.chart.table.row');
    expect(rows).toHaveLength(TABLE_ROWS);
    expect(rows[0]).toHaveTextContent('t19999');
    expect(screen.getByTestId('monitoring.chart.table.cut')).toHaveTextContent(
      'Showing the newest 360 of 20,000 points.',
    );
  });
});
