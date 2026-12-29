// U-WEB-ui-charts (ADR-3670, CONTRIBUTING.md "Every chart spans its card"): below the wide breakpoint the shared chart
// draws every chart across the content width of its card, at a readable height, with a row that names its value range
// and a row that names its time range - for lines, bars, a preview and a point between two gaps alike -, and the compact
// card of the platform overview a lower drawing with the name and its value beside the value range. uPlot is replaced
// here (drawn in the browser specs).
import { render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import type { ChartData } from '../../src/core/monitoring/series';
import { ResponsiveTable } from '../../src/ui/calm/ResponsiveTable';
import { Chart } from '../../src/ui/charts/Chart';
import { DRAWING_HEIGHT, range, scaleTexts, Sparkline } from '../../src/ui/charts/Sparkline';
import type { ChartProps } from '../../src/ui/charts/types';
import { I18nProvider } from '../../src/ui/i18n';

vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: { title: string }) => <p data-testid="uplot">{props.title}</p>,
}));

beforeEach(() => {
  // a phone: below the wide breakpoint
  window.matchMedia = vi.fn(() => ({
    matches: false,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  })) as never;
});

afterEach(() => {
  delete (window as { matchMedia?: unknown }).matchMedia;
});

const wrap = (node: React.ReactNode) => <I18nProvider value={createI18n('en')}>{node}</I18nProvider>;

/** Four points an hour apart, the third a gap. */
const DATA: ChartData = { x: [0, 3600, 7200, 10_800], series: [{ metric: 'open', values: [3, 5, null, 8] }] };

const base: ChartProps = {
  title: 'Open pull requests',
  data: DATA,
  labels: ['Open'],
  format: (value) => `${value} open`,
  formatTime: (seconds) => `t${seconds}`,
  formatTick: (seconds, span) => `${seconds}/${span}`,
};

/** The kinds of chart the shared chart draws, each with what its scale must name. */
const KINDS: readonly {
  readonly kind: string;
  readonly props: Partial<ChartProps>;
  readonly values: string;
  readonly times: readonly [string, string];
}[] = [
  { kind: 'lines', props: {}, values: '0–8 open', times: ['0/10800', '10800/10800'] },
  // a bar chart: its axis reaches the end of the last bar, its top is the highest stack
  {
    kind: 'bars',
    props: {
      bars: 3600,
      data: {
        x: DATA.x,
        series: [
          { metric: 'a', values: [3, 5, null, 8] },
          { metric: 'b', values: [1, 1, 1, 4] },
        ],
      },
      labels: ['A', 'B'],
    },
    values: '0–12 open',
    times: ['0/14400', '14400/14400'],
  },
  // a preview on its own axis, its top the fixed one
  {
    kind: 'preview',
    props: {
      yMax: 10,
      preview: {
        from: 7200,
        caption: 'Preview',
        short: 'P',
        now: 'now',
        mark: 'preview',
        top: 10,
        span: [-3600, 18_000],
      },
    },
    values: '0–10 open',
    times: ['-3600/21600', '18000/21600'],
  },
  // a point between two gaps, on the axis shared with the chart above; no `isolated`: a narrow line dots it by itself
  {
    kind: 'isolated points',
    props: {
      axis: { span: [0, 14_400] },
      data: { x: DATA.x, series: [{ metric: 'open', values: [null, 5, null, 8] }] },
    },
    values: '0–8 open',
    times: ['0/14400', '14400/14400'],
  },
];

describe('every chart spans its card below the wide breakpoint (ADR-3670)', () => {
  it.each(KINDS)('draws $kind across the content width with its value range and its time range', (item) => {
    render(wrap(<Chart id="open" {...base} {...item.props} />));
    const card = screen.getByTestId('monitoring.chart');
    const drawing = within(card).getByTestId('monitoring.chart.sparkline');
    // no small form: the drawing is the full width of the card's content and 128 px high
    expect(drawing).toHaveClass('flex', 'flex-col', 'min-w-0');
    const svg = within(drawing).getByRole('img');
    expect(svg).toHaveClass('block', 'w-full', DRAWING_HEIGHT.full);
    expect(svg).not.toHaveAttribute('width');
    expect(svg).not.toHaveAttribute('height');
    expect(svg).toHaveAttribute('preserveAspectRatio', 'none');
    // the hairlines of the top and of 0
    expect([...svg.querySelectorAll('[data-part="hairline"]')].map((line) => line.getAttribute('y1'))).toEqual([
      '0',
      '320',
    ]);
    // the value range above the drawing, the start and the end of the time axis below it: the real ends of the scale
    const values = within(drawing).getByTestId('monitoring.chart.scale.values');
    const times = within(drawing).getByTestId('monitoring.chart.scale.times');
    expect(values.compareDocumentPosition(svg) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(svg.compareDocumentPosition(times) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(values).toHaveTextContent(item.values);
    expect(within(times).getByText(item.times[0])).toHaveAttribute('data-part', 'start');
    expect(within(times).getByText(item.times[1])).toHaveAttribute('data-part', 'end');
    // a screen reader hears every text once: in the drawing's name, while the visible rows are hidden from it
    for (const row of [values, times, within(drawing).getByTestId('monitoring.chart.names')])
      expect(row).toHaveAttribute('aria-hidden', 'true');
    expect(svg.getAttribute('aria-label')).toContain(` · ${item.values} · ${item.times[0]} – ${item.times[1]}`);
  });

  it('draws the hairlines on the background of a preview, never below it', () => {
    render(wrap(<Chart id="open" {...base} {...KINDS[2]!.props} />));
    const svg = screen.getByRole('img');
    const background = svg.querySelector('[data-part="ahead"]')!;
    const lines = [...svg.querySelectorAll('[data-part="hairline"]')];
    expect(lines).toHaveLength(2);
    for (const line of lines)
      expect(background.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('draws a point between two gaps as a dot at its time', () => {
    render(wrap(<Chart id="open" {...base} {...KINDS[3]!.props} />));
    const dots = [...screen.getByRole('img').querySelectorAll('[data-part="isolated"]')];
    // 3600 s of an axis of 14400 s: a quarter of 1200; 8 at the top, 5 at five eighths of its height
    expect(dots.map((dot) => dot.getAttribute('d'))).toEqual(['M300.0 120.0 h0.01', 'M900.0 0.0 h0.01']);
  });

  it('draws a line with one value as a dot, as the CPU of a job with one sample, without asking for it', () => {
    // memory with three samples, CPU with one: the CPU line stays visible as a dot in its colour at its time
    const job: ChartData = {
      x: [0, 30, 60],
      series: [
        { metric: 'memory', values: [2, 3, 4] },
        { metric: 'cpu', values: [null, 1, null] },
      ],
    };
    render(wrap(<Chart id="job" {...base} data={job} labels={['Memory', 'CPU']} />));
    const svg = screen.getByRole('img');
    const dots = [...svg.querySelectorAll('[data-part="isolated"]')];
    // 30 s of an axis of 60 s: the middle; 1 of a top of 4: three quarters down
    expect(dots.map((dot) => dot.getAttribute('d'))).toEqual(['M600.0 240.0 h0.01']);
    expect(dots[0]).toHaveAttribute('stroke', svg.querySelectorAll('path')[1]!.getAttribute('stroke'));
    // the line of three samples needs none
    expect(dots).toHaveLength(1);
  });

  it('dots a point between two gaps in the measured and in the foreseen part of a preview', () => {
    const preview = { from: 7200, caption: 'Preview', short: 'P', now: 'now', mark: 'preview', top: 10 };
    // measured: 3 alone before a gap; now (7200) joined to the foreseen 6; foreseen: 8 alone after a gap
    const data: ChartData = {
      x: [0, 3600, 7200, 10_800, 14_400, 18_000],
      series: [{ metric: 'open', values: [3, null, 5, 6, null, 8] }],
    };
    render(wrap(<Chart id="open" {...base} data={data} yMax={10} preview={preview} />));
    const dots = [...screen.getByRole('img').querySelectorAll('[data-part="isolated"]')];
    // an axis of 18000 s over 1200: 0 at the left, 18000 at the right; 3 and 8 of a top of 10
    expect(dots.map((dot) => dot.getAttribute('d'))).toEqual(['M0.0 224.0 h0.01', 'M1200.0 64.0 h0.01']);
  });

  it('draws the compact card lower, its value beside the value range', () => {
    render(wrap(<Chart id="load" {...base} compact legend={false} height={80} />));
    const drawing = screen.getByTestId('monitoring.chart.sparkline');
    expect(drawing).toHaveAttribute('data-compact', 'true');
    // its rows directly against the drawing, so the platform overview keeps the height of C2 on a phone
    expect(drawing).toHaveClass('gap-0');
    expect(screen.getByRole('img')).toHaveClass('block', 'w-full', DRAWING_HEIGHT.compact);
    expect(screen.queryByTestId('monitoring.chart.names')).toBeNull();
    const values = screen.getByTestId('monitoring.chart.scale.values');
    // the value only: the name of the line repeats the card's title; the screen reader hears the name
    expect(values).toHaveTextContent(/^0–8 open8 open$/);
    expect(screen.getByRole('img')).toHaveAccessibleName('Open: 8 open · 0–8 open · 0/10800 – 10800/10800');
    // where the range and the value do not fit one line the value wraps below it, never cut off
    expect(values).toHaveClass('flex-wrap');
    expect(values.innerHTML).not.toContain('truncate');
    expect(screen.getByTestId('monitoring.chart.scale.times')).toHaveTextContent('0/1080010800/10800');
  });

  it('says on the compact card that its line has no value', () => {
    const data: ChartData = { x: [0, 3600], series: [{ metric: 'open', values: [null, null] }] };
    render(wrap(<Sparkline {...base} compact data={data} emptyLabel="none" />));
    expect(screen.getByTestId('monitoring.chart.scale.values')).toHaveTextContent(/none$/);
    expect(screen.getByTestId('monitoring.chart.scale.values')).not.toHaveTextContent('Open');
  });

  it('names the value range with the axis format, and with the value format where that one names nothing', () => {
    const props = { ...base, formatAxis: (value: number) => (Number.isInteger(value) ? `${value}` : '') };
    expect(scaleTexts(props, 8, [0, 60])).toEqual({ values: '0–8', start: '0/60', end: '60/60' });
    expect(scaleTexts(props, 2.5, [0, 60]).values).toBe('0–2.5 open');
  });

  it('writes the unit of the value range once where both ends name the same one', () => {
    expect(range('0 %', '100 %')).toBe('0–100 %');
    expect(range('0.00 core hours', '4.50 core hours')).toBe('0.00–4.50 core hours');
    expect(range('0', '698,346')).toBe('0–698,346');
    expect(range('0 B', '1.6 GB')).toBe('0 B–1.6 GB');
    expect(range('CHF 0', 'CHF 12')).toBe('CHF 0–CHF 12');
  });

  it('names the date of both ends of an axis longer than half a day, so a day back never reads backwards', () => {
    // the tick of the wide chart's axis: the date beyond a day, else hours and minutes
    const formatTick = (seconds: number, span: number) => `${span > 86_400 ? 'date ' : ''}${seconds}`;
    const props = { ...base, formatTick };
    expect(scaleTexts(props, 8, [0, 86_100])).toMatchObject({ start: 'date 0', end: 'date 86100' });
    expect(scaleTexts(props, 8, [0, 43_200])).toMatchObject({ start: '0', end: '43200' });
  });

  it('names the one end of an axis without a length once, also for a drawing without points', () => {
    render(wrap(<Sparkline {...base} data={{ x: [], series: [{ metric: 'open', values: [] }] }} emptyLabel="none" />));
    expect(screen.getByRole('img')).toHaveAccessibleName('Open: none · 0–1 open · 0/0');
  });

  it('gives a cell of the card table a line of its own on a phone, where a chart opens across the card', () => {
    render(
      wrap(
        <ResponsiveTable
          label="Checks"
          columns={[
            { id: 'check', header: 'Check', kind: 'title', cell: (row: string) => row },
            { id: 'log', header: 'Log', line: true, cell: (row: string) => `log of ${row}` },
            { id: 'state', header: 'State', kind: 'status', cell: () => 'passed' },
          ]}
          rows={['lint']}
          getKey={(row) => row}
          testId="checks"
        />,
      ),
    );
    const cells = screen.getAllByTestId('checks.cell');
    expect(cells[1]).toHaveClass('basis-full');
    expect(cells[2]).not.toHaveClass('basis-full');
  });
});
