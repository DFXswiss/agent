// U-WEB-ui-subscriptions (SUB-HISTORY, ADR-091 sections 3c and 3d as of 2026-12-04): the course of "net free" at the
// very top of `/subscriptions` – one line per category and provider (uPlot replaced here, drawn in the browser specs),
// the data table with the exact values, the range switch (1 h, 5 h, 24 h, 7, 30, 90 days), the switch "Fable" of the
// page, loading while the course of a new range is read, and answers that arrive after the page was left; the preview
// of the next 7 days with its switch, its sentence, its rows in the data table and its milestones. Course, preview and
// milestones are the hub's (`history` and `preview` of `GET /v1/me/subscriptions/summary`, read with the window of the
// chosen range): the chart shows exactly those values.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { formatTime } from '../../src/core/encoding/time';
import { seriesWindow } from '../../src/core/monitoring/series';
import { setPhase } from '../../src/core/store/slices/session';
import { KIND } from '../../src/core/subscriptions/subscriptions';
import { historyRange } from '../../src/core/subscriptions/summary';
import { I18nProvider } from '../../src/ui/i18n';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import { PreviewMilestones } from '../../src/ui/subscriptions/FreePreview';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import {
  account,
  answer,
  figure,
  headline,
  iso,
  part,
  preview,
  section,
  SUMMARY,
  variant,
} from '../core/subscriptions/answer';
import { T0 } from '../core/log/world';
import { mount } from './chat-world';

vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: {
    title: string;
    labels: readonly string[];
    data: { x: readonly number[] };
    preview?: { from: number; caption: string; short: string; now: string; mark: string; top: number };
  }) => (
    <p data-testid="uplot" data-points={props.data.x.length} data-from={props.preview?.from}>
      {`${props.title}: ${props.labels.join(', ')}`}
      {props.preview !== undefined &&
        ` | ${[props.preview.caption, props.preview.short, props.preview.now, props.preview.mark, props.preview.top].join(' | ')}`}
    </p>
  ),
}));

const NOW = T0 + 10 * 60_000;
const H = 3600_000;
const STEP = 5 * 60_000;
const SUB = '0190f000-0000-7000-8000-000000000501';

/** A course of three steps before now: a gap, then two measured values. */
const course = (step: number, values: readonly (number | null)[] = [null, 30, 54]) => ({
  since: iso(NOW - 3 * step),
  until: iso(NOW),
  step: step / 1000,
  x: [NOW - 3 * step, NOW - 2 * step, NOW - step].map(iso),
  lines: [{ category: 'workspace', provider: 'claude', values }],
});

const MILESTONES = [
  { mark: 50, at: iso(NOW) },
  { mark: 75, at: iso(NOW + 3 * H) },
  { mark: 100, at: iso(NOW + 3 * H) },
];

/** The figures of the one subscription: `free` now, recovering to 100 % in 3 hours. */
const figures = (free: number, step = STEP, milestones: unknown = MILESTONES) =>
  variant(NOW, [account(SUB, { measured_at: iso(NOW - STEP), state: 'usable', figure: figure(free, true) })], {
    sections: [
      section('workspace', [part(SUB, free)], { headline: headline(free, 1, NOW - STEP), counted: 1, usable: 1 }),
    ],
    preview: preview(
      NOW,
      [{ category: 'workspace', provider: 'claude', values: [free, 100, 100], milestones }],
      [NOW, NOW + 3 * H, NOW + 7 * 24 * H],
    ),
    history: course(step, [null, 30, free]),
  });

async function world(): Promise<CredWorld> {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  t.client.on('GET /v1/me/subscriptions', () => ({
    subscriptions: [
      {
        id: SUB,
        owner_id: t.me.id,
        primary: false,
        version: 1,
        epoch: 1,
        created_at: iso(NOW),
        updated_at: iso(NOW),
        reading: null,
      },
    ],
  }));
  const record = await storedRecord(
    t,
    KIND,
    { ...SUBSCRIPTION, name: 'Team', use: { pool: true, orgs: [] } },
    { id: SUB },
  );
  t.client.on(`GET /v1/subscriptions/${SUB}`, () => ({ owner_id: t.me.id, primary: false, record }));
  // the course of the range asked for (by its step), the general figures 54 %, for Fable 15 %
  t.client.on(SUMMARY, (_body, target) => {
    const step = Number(new URLSearchParams(target.split('?')[1]).get('step')) * 1000;
    return answer(
      NOW,
      figures(54, step),
      figures(
        15,
        step,
        MILESTONES.map((found) => ({ ...found, at: iso(NOW + 3 * H) })),
      ),
    );
  });
  return t;
}

const page = (t: CredWorld) =>
  mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');

/** The query of the newest read of the summary. */
const lastQuery = (t: CredWorld) => new URLSearchParams(t.client.of(SUMMARY).at(-1)!.target.split('?')[1]);

beforeEach(() => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('the course of "net free"', () => {
  it('stands at the top with a line per category and provider, the values of the hub, and "Fable"', async () => {
    const t = await world();
    page(t);
    const section_ = await screen.findByTestId('subscriptions.history');
    expect(await within(section_).findByTestId('uplot')).toHaveTextContent(
      'Net free over time: DFX Workspace · Claude',
    );
    // above the categories, which follow unchanged
    const categories = await screen.findByTestId('subscriptions.sections');
    expect(section_.compareDocumentPosition(categories) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // the summary is read with the window of 24 hours at the app's clock
    const day = seriesWindow(historyRange('24h'), T0);
    expect(Object.fromEntries(lastQuery(t))).toMatchObject({
      since: formatTime(day.from),
      until: formatTime(day.to),
      step: '300',
    });
    // the course alone (the switch "Preview next 7 days" off): the hub's steps, newest first, a gap as "–"
    fireEvent.click(within(section_).getByTestId('subscriptions.preview.switch'));
    fireEvent.click(within(section_).getByTestId('monitoring.chart.table-toggle'));
    const rows = within(section_).getAllByTestId('monitoring.chart.table.row');
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent(/54%$/);
    expect(rows[1]).toHaveTextContent(/30%$/);
    expect(rows[2]).toHaveTextContent('–');
    // the switch "Fable" of the page: the course of what is left for Fable, from the same read
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(await within(section_).findByTestId('uplot')).toHaveTextContent(
      'Net free for Fable over time: DFX Workspace · Claude',
    );
    expect(within(section_).getAllByTestId('monitoring.chart.table.row')[0]).toHaveTextContent(/15%$/);
    expect(t.client.of(SUMMARY)).toHaveLength(1);
  });

  it('previews the next 7 days: the recovery without further use, its milestones, and the switch', async () => {
    const t = await world();
    page(t);
    const section_ = await screen.findByTestId('subscriptions.history');
    const chart = await within(section_).findByTestId('uplot');
    const toggle = within(section_).getByTestId('subscriptions.preview.switch');
    expect(toggle).toBeChecked();
    expect(within(section_).getByRole('checkbox', { name: 'Preview next 7 days' })).toBe(toggle);
    expect(within(section_).getByTestId('subscriptions.preview.note')).toHaveTextContent(
      'Right of “now”: how net free recovers if nothing more is used from now on – every step is the reset of a window or a release.',
    );
    // the chart continues from the hub's now with the preview's texts: 3 steps before it, then its 3 points
    expect(chart).toHaveAttribute('data-from', String(NOW / 1000));
    expect(chart).toHaveTextContent('| Preview · without further use | Preview | now | preview | 100');
    expect(chart).toHaveAttribute('data-points', '6');
    fireEvent.click(within(section_).getByTestId('monitoring.chart.table-toggle'));
    const rows = within(section_).getAllByTestId('monitoring.chart.table.row');
    expect(rows.slice(0, 4).map((row) => row.getAttribute('data-kind'))).toEqual([
      'preview',
      'preview',
      'now',
      'measured',
    ]);
    expect(rows[0]).toHaveTextContent(/· preview100%$/);
    expect(rows[2]).toHaveTextContent(/· now54%$/);
    // now: the figure the list shows, both the hub's
    expect(screen.getByTestId('subscriptions.section.free')).toHaveTextContent('net 54% free');
    const milestones = within(section_).getByTestId('subscriptions.preview.milestones');
    expect(milestones).toHaveTextContent('When free again – without further use');
    const line = within(milestones).getByTestId('subscriptions.preview.line');
    expect(line).toHaveAttribute('data-line', 'workspace:claude');
    expect(within(milestones).getByRole('table', { name: 'DFX Workspace · Claude' })).toBe(line);
    const marks = within(line).getAllByTestId('subscriptions.preview.mark');
    expect(marks.map((mark) => mark.getAttribute('data-mark'))).toEqual(['50', '75', '100']);
    expect(marks[0]).toHaveTextContent('50% freealready now');
    // the time to it from the page's clock, as the page writes a release
    expect(marks[1]).toHaveTextContent(/^75% freefrom .+ \(in 3 h 0 min\)$/);
    expect(marks[2]).toHaveTextContent(/^100% freefrom .+ \(in 3 h 0 min\)$/);
    // "Fable" of the page: the preview of what is left for Fable
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(within(section_).getAllByTestId('subscriptions.preview.mark')[0]).toHaveTextContent(
      /^50% freefrom .+ \(in 3 h 0 min\)$/,
    );
    expect(within(section_).getAllByTestId('monitoring.chart.table.row')[2]).toHaveTextContent(/· now15%$/);
    // off: the chart is the course alone, without the sentence and the milestones
    fireEvent.click(toggle);
    expect(toggle).not.toBeChecked();
    expect(within(section_).queryByTestId('subscriptions.preview.note')).toBeNull();
    expect(within(section_).queryByTestId('subscriptions.preview.milestones')).toBeNull();
    expect(within(section_).getByTestId('uplot')).not.toHaveAttribute('data-from');
    expect(within(section_).getByTestId('uplot')).toHaveAttribute('data-points', '3');
  });

  it('names no milestones while no line has a figure in the preview', async () => {
    const t = await world();
    t.client.on(SUMMARY, () => answer(NOW, figures(54, STEP, null)));
    page(t);
    const section_ = await screen.findByTestId('subscriptions.history');
    expect(await within(section_).findByTestId('uplot')).toHaveAttribute('data-from', String(NOW / 1000));
    expect(within(section_).getByTestId('subscriptions.preview.note')).toBeVisible();
    expect(within(section_).queryByTestId('subscriptions.preview.milestones')).toBeNull();
  });

  it('says "not within 7 days" for a mark a line does not reach', () => {
    const ahead = {
      from: T0,
      to: T0 + 7 * 24 * H,
      x: [T0, T0 + 7 * 24 * H],
      lines: new Map([['view:claude', [0, 60]]]),
      milestones: new Map([
        [
          'view:claude',
          [
            { mark: 50, at: T0 + 7 * 24 * H },
            { mark: 75, at: null },
            { mark: 100, at: null },
          ],
        ],
      ]),
    };
    render(
      <I18nProvider value={createI18n('de')}>
        <PreviewMilestones preview={ahead} labels={['Nur Ansicht · Claude']} now={NOW} />
      </I18nProvider>,
    );
    const marks = screen.getAllByTestId('subscriptions.preview.mark');
    // from the page's clock, 10 minutes after the start of the preview
    expect(marks[0]).toHaveTextContent(/^50% freiab .+ \(in 6 T 23 h\)$/);
    expect(marks[1]).toHaveTextContent('75% freinicht innerhalb von 7 Tagen');
    expect(screen.getByTestId('subscriptions.preview.milestones')).toHaveTextContent(
      'Wann wieder frei – ohne weiteren Verbrauch',
    );
  });

  it('reads the summary again with the window of a new range, by click and by arrow key, the chart loading meanwhile', async () => {
    const t = await world();
    page(t);
    const section_ = await screen.findByTestId('subscriptions.history');
    await within(section_).findByTestId('uplot');
    const switcher = within(section_).getByRole('radiogroup');
    expect(
      within(switcher)
        .getAllByRole('radio')
        .map((button) => button.textContent),
    ).toEqual(['1 h', '5 h', '24 h', '7 days', '30 days', '90 days']);
    expect(section_).toHaveAttribute('data-range', '24h');
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => (release = done));
    const served = t.client.routes.get(SUMMARY)!;
    t.client.on(SUMMARY, async (body, target) => {
      await held;
      return served(body, target);
    });
    fireEvent.click(within(section_).getByTestId('subscriptions.history.range.1h'));
    await waitFor(() => expect(t.client.of(SUMMARY)).toHaveLength(2));
    const hour = seriesWindow(historyRange('1h'), T0);
    expect(lastQuery(t).get('since')).toBe(formatTime(hour.from));
    expect(lastQuery(t).get('step')).toBe('300');
    // the course of the new range is not there yet: loading; the list keeps its figures
    expect(within(section_).getByTestId('subscriptions.history.loading')).toHaveTextContent('Loading chart…');
    expect(screen.getByTestId('subscriptions.section.free')).toHaveTextContent('net 54% free');
    await act(async () => release());
    expect(await within(section_).findByTestId('uplot')).toBeVisible();
    // the arrow keys: to 5 hours, back past 1 hour to 90 days
    t.client.on(SUMMARY, served);
    fireEvent.keyDown(switcher, { key: 'ArrowRight' });
    expect(section_).toHaveAttribute('data-range', '5h');
    expect(within(section_).getByTestId('subscriptions.history.range.5h')).toHaveFocus();
    await waitFor(() => expect(lastQuery(t).get('since')).toBe(formatTime(seriesWindow(historyRange('5h'), T0).from)));
    fireEvent.keyDown(switcher, { key: 'ArrowLeft' });
    fireEvent.keyDown(switcher, { key: 'ArrowLeft' });
    expect(section_).toHaveAttribute('data-range', '90d');
    await waitFor(() => expect(lastQuery(t).get('step')).toBe('21600'));
  });

  it('drops answers that arrive after the page was left', async () => {
    const t = await world();
    page(t);
    await screen.findByTestId('uplot');
    let resolve: (value: unknown) => void = () => undefined;
    t.client.on(SUMMARY, () => new Promise((done) => (resolve = done)));
    fireEvent.click(screen.getByTestId('subscriptions.history.range.30d'));
    await waitFor(() => expect(lastQuery(t).get('step')).toBe('7200'));
    const errors = vi.spyOn(console, 'error');
    cleanup();
    await act(async () => resolve(answer(NOW, figures(54, 7_200_000))));
    expect(screen.queryByTestId('subscriptions.history')).toBeNull();
    expect(errors).not.toHaveBeenCalled();
  });
});
