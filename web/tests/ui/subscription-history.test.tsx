// U-WEB-ui-subscriptions (SUB-HISTORY, ADR-091 sections 3c and 3d): the course of "net free" at the very top of
// `/subscriptions` – one line per category and provider (uPlot replaced here, drawn in the browser specs), the data
// table with the exact values, the range switch (1 h, 5 h, 24 h, 7, 30, 90 days), the switch "Fable" of the page,
// loading, failure and reload, the refresh, and answers that arrive after the page was left; the preview as long as
// the range ("now" in the middle of the axis, also as the clock goes on) with its switch, its sentence, its rows in the
// data table and its milestones of the next 7 days. The data come from the fake hub routes.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { setPhase } from '../../src/core/store/slices/session';
import { historyRange, historyTarget, historyWindow } from '../../src/core/subscriptions/history';
import { leadRange, PREVIEW_MS } from '../../src/core/subscriptions/preview';
import { KIND } from '../../src/core/subscriptions/subscriptions';
import { I18nProvider } from '../../src/ui/i18n';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import { PreviewMilestones } from '../../src/ui/subscriptions/FreePreview';
import { TICK_MS } from '../../src/ui/subscriptions/texts';
import { REFRESH_MS } from '../../src/ui/subscriptions/useSubscriptions';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { T0 } from '../core/log/world';
import { mount } from './chat-world';

/** Every data object the chart was drawn with, in order (`drawn`): a new object is a new `setData` of the real chart. */
const { drawn } = vi.hoisted(() => ({ drawn: [] as unknown[] }));

vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: {
    title: string;
    labels: readonly string[];
    data: { x: readonly number[] };
    preview?: {
      from: number;
      caption: string;
      short: string;
      now: string;
      mark: string;
      top: number;
      span?: readonly [number, number];
    };
  }) => {
    drawn.push(props.data);
    return (
      <p
        data-testid="uplot"
        data-points={props.data.x.length}
        data-from={props.preview?.from}
        data-span={props.preview?.span?.join(' ')}
        data-first={props.data.x[0]}
        data-last={props.data.x.at(-1)}
      >
        {`${props.title}: ${props.labels.join(', ')}`}
        {props.preview !== undefined &&
          ` | ${[props.preview.caption, props.preview.short, props.preview.now, props.preview.mark, props.preview.top].join(' | ')}`}
      </p>
    );
  },
}));

const NOW = T0 + 10 * 60_000;
const DAY_MS = 24 * 3600_000;
const iso = (at: number) => new Date(at).toISOString();
const HISTORY = 'GET /v1/me/subscriptions/history';
const SUB = '0190f000-0000-7000-8000-000000000501';
/** The range at the time of the app's clock (`T0` in the test world). */
const DAY = historyWindow(historyRange('24h'), T0);
/** The window the chart reads: the range and the lead step before it (`leadRange`). */
const READ = historyWindow(leadRange(historyRange('24h')), T0);
/** In the step before the newest: it counts there and, half an hour at most, in the newest one too. */
const MEASURED = DAY.to - 2 * DAY.step * 1000 + 60_000;

const win = (name: string, used: number, resets: number) => ({
  window: name,
  used_percent: used,
  resets_at: iso(resets),
  severity: null,
});

/** The measurement of the subscription, its windows resetting at `resets`: in the course and, as its newest reading,
 *  in the list of the page. */
const measure = (resets = NOW + 3 * 3600_000) => ({
  // 5 hours 40 % × week 10 % used: 54 % left; for Fable 5 hours × the fuller week (of Fable, 75 % used): 15 %
  reading: {
    fetched_at: iso(MEASURED),
    device_id: SUB,
    unreadable: false,
    windows: [win('five_hour', 40, resets), win('seven_day', 10, resets), win('weekly:Fable', 75, resets)],
  },
  state: { usable: true, binding: 'five_hour', release: null },
  fable_state: { usable: true, binding: 'weekly:Fable', release: null },
});
const measurement = measure();

const course = (found = measurement) => ({
  since: iso(DAY.from),
  until: iso(DAY.to),
  step: DAY.step,
  subscriptions: [{ id: SUB, samples: [{ at: iso(MEASURED), ...found }] }],
  operator: [],
});

async function world(measured = true, found = measurement): Promise<CredWorld> {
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
        ...(measured ? found : { reading: null }),
      },
    ],
  }));
  const body = { ...SUBSCRIPTION, name: 'Team', use: { pool: true, orgs: [] } };
  const record = await storedRecord(t, KIND, body, { id: SUB });
  t.client.on(`GET /v1/subscriptions/${SUB}`, () => ({ owner_id: t.me.id, primary: false, record }));
  return t;
}

const page = (t: CredWorld) =>
  mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');

beforeEach(() => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('the course of "net free"', () => {
  it('stands at the top with a line per category and provider, its values, the ranges and "Fable"', async () => {
    const t = await world();
    t.client.on(HISTORY, () => course());
    page(t);
    const section = await screen.findByTestId('subscriptions.history');
    // one line per category and provider: the subscription the pool uses is in "DFX Workspace"
    expect(await within(section).findByTestId('uplot')).toHaveTextContent('Net free over time: DFX Workspace · Claude');
    // above the categories, which follow unchanged
    const categories = await screen.findByTestId('subscriptions.sections');
    expect(section.compareDocumentPosition(categories) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(t.client.of(HISTORY)[0]!.target).toBe(
      // the range and one step more at its start (`leadRange`), its first page
      `/v1/me/subscriptions/history?since=${encodeURIComponent(iso(DAY.from - DAY.step * 1000))}` +
        `&until=${encodeURIComponent(iso(DAY.to))}&step=300&cursor=start`,
    );
    // the course alone (the switch "Preview" off): 288 steps
    fireEvent.click(within(section).getByTestId('subscriptions.preview.switch'));
    fireEvent.click(within(section).getByTestId('monitoring.chart.table-toggle'));
    const rows = within(section).getAllByTestId('monitoring.chart.table.row');
    expect(rows).toHaveLength(288);
    // newest first: the newest two steps carry the measurement, the one before has none (a gap)
    expect(rows.slice(0, 3).map((row) => row.textContent!.endsWith('54%'))).toEqual([true, true, false]);
    expect(rows[2]).toHaveTextContent('–');
    fireEvent.click(within(section).getByTestId('subscriptions.preview.switch'));
    // the range switch reads the week in half-hour steps
    fireEvent.click(within(section).getByTestId('subscriptions.history.range.7d'));
    expect(section).toHaveAttribute('data-range', '7d');
    await waitFor(() => expect(t.client.of(HISTORY).at(-1)!.target).toContain('step=1800'));
    expect(within(section).getByTestId('subscriptions.history.range.7d')).toHaveAttribute('aria-checked', 'true');
    // the switch "Fable" of the page: the course of what is left for Fable
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(await within(section).findByTestId('uplot')).toHaveTextContent(
      'Net free for Fable over time: DFX Workspace · Claude',
    );
  });

  it('previews as far as the range: the recovery without further use, its milestones, and the switch', async () => {
    const t = await world();
    t.client.on(HISTORY, () => course());
    page(t);
    const section = await screen.findByTestId('subscriptions.history');
    const chart = await within(section).findByTestId('uplot');
    // on by default, next to the range switch, with its sentence above the chart
    const toggle = within(section).getByTestId('subscriptions.preview.switch');
    expect(toggle).toBeChecked();
    // its name is "Preview" alone (2026-12-07: "Vorschau" instead of "Vorschau gleich lang wie der Zeitraum")
    expect(within(section).getByRole('checkbox', { name: 'Preview' })).toBe(toggle);
    expect(within(section).getByTestId('subscriptions.preview.note')).toHaveTextContent(
      'Right of “now”: how net free recovers if nothing more is used from now on – every step is the reset of a window or a release.',
    );
    // the chart continues from the page's clock (10 minutes after the read at the app's clock, T0) with the preview's
    // texts
    expect(chart).toHaveAttribute('data-from', String(NOW / 1000));
    expect(chart).toHaveTextContent('| Preview · without further use | Preview | now | preview | 100');
    // the steps of the last 24 hours before now, then now, the resets of the windows (all three in 3 h) and the end of
    // the preview 24 hours after now: "now" in the middle of the axis
    const steps = Array.from({ length: 289 }, (_, index) => READ.from + index * READ.step * 1000);
    const kept = steps.filter((at) => at > NOW - DAY_MS && at < NOW);
    expect(kept.length).toBeLessThan(288);
    // and before them the one step that holds the left end of the axis (here it starts exactly there)
    expect(chart).toHaveAttribute('data-points', String(1 + kept.length + 3));
    const first = Number(chart.getAttribute('data-first')) * 1000;
    expect(first).toBeLessThanOrEqual(NOW - DAY_MS);
    expect(first + READ.step * 1000).toBeGreaterThan(NOW - DAY_MS);
    expect(chart).toHaveAttribute('data-span', `${(NOW - DAY_MS) / 1000} ${(NOW + DAY_MS) / 1000}`);
    expect(chart).toHaveAttribute('data-last', String((NOW + DAY_MS) / 1000));
    fireEvent.click(within(section).getByTestId('monitoring.chart.table-toggle'));
    const rows = within(section).getAllByTestId('monitoring.chart.table.row');
    expect(rows.slice(0, 4).map((row) => row.getAttribute('data-kind'))).toEqual([
      'preview',
      'preview',
      'now',
      'measured',
    ]);
    expect(rows[0]).toHaveTextContent(/· preview100%$/);
    expect(rows[1]).toHaveTextContent(/· preview100%$/);
    // now: the figure the list shows
    expect(rows[2]).toHaveTextContent(/· now54%$/);
    expect(screen.getByTestId('subscriptions.section.free')).toHaveTextContent('net 54% free');
    // the milestones of the line below the chart, written as the page writes a release
    const milestones = within(section).getByTestId('subscriptions.preview.milestones');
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
    // "Fable" of the page: the preview of what is left for Fable (15 % now)
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    await waitFor(() =>
      expect(within(section).getAllByTestId('subscriptions.preview.mark')[0]).toHaveTextContent(
        /^50% freefrom .+ \(in 3 h 0 min\)$/,
      ),
    );
    expect(within(section).getAllByTestId('monitoring.chart.table.row')[2]).toHaveTextContent(/· now15%$/);
    // off: the chart is the course alone, without the sentence and the milestones
    fireEvent.click(toggle);
    expect(toggle).not.toBeChecked();
    expect(within(section).queryByTestId('subscriptions.preview.note')).toBeNull();
    expect(within(section).queryByTestId('subscriptions.preview.milestones')).toBeNull();
    expect(within(section).getByTestId('uplot')).not.toHaveAttribute('data-from');
    // as before: the course alone, "now" at the right end, no axis of its own
    expect(within(section).getByTestId('uplot')).not.toHaveAttribute('data-span');
    expect(within(section).getByTestId('uplot')).toHaveAttribute('data-points', '288');
    expect(within(section).getByTestId('uplot')).toHaveAttribute('data-first', String(DAY.from / 1000));
    expect(within(section).getAllByTestId('monitoring.chart.table.row')).toHaveLength(288);
  });

  it.each([
    { id: '1h', seconds: 3600, step: 300 },
    { id: '5h', seconds: 18_000, step: 300 },
    { id: '24h', seconds: 86_400, step: 300 },
    { id: '7d', seconds: 7 * 86_400, step: 1800 },
    { id: '30d', seconds: 30 * 86_400, step: 7200 },
    { id: '90d', seconds: 90 * 86_400, step: 21_600 },
  ])('puts "now" in the middle for $id: as much before it as after it', async ({ id, seconds, step }) => {
    const t = await world();
    t.client.on(HISTORY, () => course());
    page(t);
    const section = await screen.findByTestId('subscriptions.history');
    await within(section).findByTestId('uplot');
    fireEvent.click(within(section).getByTestId(`subscriptions.history.range.${id}`));
    const now = NOW / 1000;
    await waitFor(() =>
      expect(within(section).getByTestId('uplot')).toHaveAttribute('data-span', `${now - seconds} ${now + seconds}`),
    );
    const chart = within(section).getByTestId('uplot');
    // the preview runs to the right end of the axis, never beyond it; the course reaches the left end: its first step
    // is the one that holds it
    expect(chart).toHaveAttribute('data-from', String(now));
    expect(chart).toHaveAttribute('data-last', String(now + seconds));
    const first = Number(chart.getAttribute('data-first'));
    expect(first).toBeLessThanOrEqual(now - seconds);
    expect(first + step).toBeGreaterThan(now - seconds);
    // the read asks for the range and the step that holds the left end
    const target = new URL(t.client.of(HISTORY).at(-1)!.target, 'https://hub.invalid');
    const since = Date.parse(target.searchParams.get('since')!) / 1000;
    const until = Date.parse(target.searchParams.get('until')!) / 1000;
    expect(until - since).toBe(seconds + step);
    expect(target.searchParams.get('step')).toBe(String(step));
    // the milestones keep the next 7 days, whatever the range: both marks in 3 hours
    const marks = within(section).getAllByTestId('subscriptions.preview.mark');
    expect(marks[2]).toHaveTextContent(/^100% freefrom .+ \(in 3 h 0 min\)$/);
  });

  it('gives the chart no new data on a tick of the clock while the preview is off', async () => {
    vi.useFakeTimers({ now: NOW, shouldAdvanceTime: true });
    const t = await world();
    t.client.on(HISTORY, () => course());
    page(t);
    const section = await screen.findByTestId('subscriptions.history');
    await within(section).findByTestId('uplot');
    fireEvent.click(within(section).getByTestId('subscriptions.preview.switch'));
    expect(within(section).getByTestId('uplot')).not.toHaveAttribute('data-span');
    const before = drawn.length;
    const alone = drawn.at(-1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(TICK_MS);
    });
    // the page drew again with the new clock, the chart kept the same course (no `setData`, no reset of its scales)
    expect(drawn.length).toBeGreaterThan(before);
    expect(drawn.slice(before).every((data) => data === alone)).toBe(true);
  });

  it('keeps "now" in the middle as the clock of the page goes on', async () => {
    vi.useFakeTimers({ now: NOW, shouldAdvanceTime: true });
    const t = await world();
    t.client.on(HISTORY, () => course());
    page(t);
    const section = await screen.findByTestId('subscriptions.history');
    // the axis of the chart: as much before "now" (`data-from`) as after it, a day each
    const expectCentred = () => {
      const chart = within(section).getByTestId('uplot');
      const from = Number(chart.getAttribute('data-from'));
      const [start, end] = chart.getAttribute('data-span')!.split(' ').map(Number);
      expect(start).toBeCloseTo(from - DAY_MS / 1000, 6);
      expect(end).toBeCloseTo(from + DAY_MS / 1000, 6);
      expect(Number(chart.getAttribute('data-last'))).toBeCloseTo(end!, 6);
      return from;
    };
    await within(section).findByTestId('uplot');
    const before = expectCentred();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(TICK_MS);
    });
    // a tick of the page's clock: "now" and both ends of the axis move on together
    await waitFor(() =>
      expect(Number(within(section).getByTestId('uplot').getAttribute('data-from'))).toBeGreaterThanOrEqual(
        before + TICK_MS / 1000,
      ),
    );
    expect(expectCentred()).toBeGreaterThanOrEqual(before + TICK_MS / 1000);
  });

  it('keeps the milestones of the next 7 days for a short range', async () => {
    // the windows reset in 3 days: beyond the 5 hours of the chart, within the 7 days of the milestones
    const far = measure(NOW + 3 * DAY_MS);
    const t = await world(true, far);
    t.client.on(HISTORY, () => course(far));
    page(t);
    const section = await screen.findByTestId('subscriptions.history');
    await within(section).findByTestId('uplot');
    fireEvent.click(within(section).getByTestId('subscriptions.history.range.5h'));
    await waitFor(() =>
      expect(within(section).getByTestId('uplot')).toHaveAttribute('data-last', String((NOW + 5 * 3600_000) / 1000)),
    );
    const marks = within(section).getAllByTestId('subscriptions.preview.mark');
    expect(marks[2]).toHaveTextContent(/^100% freefrom .+ \(in 3 d 0 h\)$/);
  });

  it('names no milestones while no line has a figure now', async () => {
    const t = await world(false);
    t.client.on(HISTORY, () => course());
    page(t);
    const section = await screen.findByTestId('subscriptions.history');
    expect(await within(section).findByTestId('uplot')).toHaveAttribute('data-from', String(NOW / 1000));
    expect(within(section).getByTestId('subscriptions.preview.note')).toBeVisible();
    expect(within(section).queryByTestId('subscriptions.preview.milestones')).toBeNull();
  });

  it('starts at the figure the list shows when a window reset between the read and the clock of the page', async () => {
    // the windows reset 5 minutes after the read (the app's clock, T0) and 5 minutes before the page's clock (NOW)
    const reset = measure(T0 + 5 * 60_000);
    const t = await world(true, reset);
    t.client.on(HISTORY, () => course(reset));
    page(t);
    const section = await screen.findByTestId('subscriptions.history');
    expect(await within(section).findByTestId('uplot')).toHaveAttribute('data-from', String(NOW / 1000));
    expect(screen.getByTestId('subscriptions.section.free')).toHaveTextContent('net 100% free');
    fireEvent.click(within(section).getByTestId('monitoring.chart.table-toggle'));
    const now = within(section)
      .getAllByTestId('monitoring.chart.table.row')
      .filter((row) => row.getAttribute('data-kind') === 'now');
    expect(now).toHaveLength(1);
    expect(now[0]).toHaveTextContent(/· now100%$/);
    expect(within(section).getAllByTestId('subscriptions.preview.mark')[2]).toHaveTextContent('100% freealready now');
  });

  it('says "not within 7 days" for a mark a line does not reach', () => {
    const ahead = {
      from: T0,
      to: T0 + PREVIEW_MS,
      x: [T0, T0 + PREVIEW_MS],
      lines: new Map([['view:claude', [0, 60]]]),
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

  it('offers 1 and 5 hours in 5-minute steps before the four ranges, by click and by arrow key', async () => {
    const t = await world();
    t.client.on(HISTORY, () => course());
    page(t);
    const section = await screen.findByTestId('subscriptions.history');
    await within(section).findByTestId('uplot');
    // the course alone (the switch "Preview" off): the table holds the measured steps only
    fireEvent.click(within(section).getByTestId('subscriptions.preview.switch'));
    const switcher = within(section).getByRole('radiogroup');
    expect(
      within(switcher)
        .getAllByRole('radio')
        .map((button) => button.textContent),
    ).toEqual(['1 h', '5 h', '24 h', '7 days', '30 days', '90 days']);
    // the default stays 24 h
    expect(section).toHaveAttribute('data-range', '24h');
    expect(historyTarget(historyWindow(historyRange('1h'), T0))).toContain('&step=300');
    fireEvent.click(within(section).getByTestId('subscriptions.history.range.1h'));
    // read with the lead step; without the preview the chart shows exactly the steps of the range
    await waitFor(() =>
      expect(t.client.of(HISTORY).at(-1)!.target).toBe(historyTarget(historyWindow(leadRange(historyRange('1h')), T0))),
    );
    await within(section).findByTestId('uplot');
    fireEvent.click(within(section).getByTestId('monitoring.chart.table-toggle'));
    const rows = within(section).getAllByTestId('monitoring.chart.table.row');
    // 12 steps of 5 minutes; the newest two carry the measurement, the one before is a gap
    expect(rows).toHaveLength(12);
    expect(rows.slice(0, 3).map((row) => row.textContent!.endsWith('54%'))).toEqual([true, true, false]);
    // the arrow keys: to 5 hours (60 steps), back past 1 hour to 90 days
    fireEvent.keyDown(switcher, { key: 'ArrowRight' });
    expect(section).toHaveAttribute('data-range', '5h');
    expect(within(section).getByTestId('subscriptions.history.range.5h')).toHaveFocus();
    const five = historyWindow(leadRange(historyRange('5h')), T0);
    await waitFor(() => expect(t.client.of(HISTORY).at(-1)!.target).toBe(historyTarget(five)));
    fireEvent.click(await within(section).findByTestId('monitoring.chart.table-toggle'));
    expect(within(section).getAllByTestId('monitoring.chart.table.row')).toHaveLength(60);
    fireEvent.keyDown(switcher, { key: 'ArrowLeft' });
    fireEvent.keyDown(switcher, { key: 'ArrowLeft' });
    expect(section).toHaveAttribute('data-range', '90d');
  });

  it('shows loading and failure, reloads, refreshes and drops answers after the page was left', async () => {
    vi.useFakeTimers({ now: NOW, shouldAdvanceTime: true });
    const t = await world();
    let answer: () => unknown = () => new Promise(() => undefined);
    t.client.on(HISTORY, () => answer());
    page(t);
    expect(await screen.findByTestId('subscriptions.history.loading')).toHaveTextContent('Loading chart…');
    answer = () => {
      throw new HubError('forbidden', 403);
    };
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REFRESH_MS);
    });
    const failed = await screen.findByTestId('subscriptions.history.failed');
    expect(failed).toHaveAttribute('data-code', 'forbidden');
    expect(failed).toHaveTextContent('Net free over time: the series could not be loaded (forbidden).');
    expect(screen.queryByTestId('subscriptions.history.loading')).toBeNull();
    answer = () => course();
    fireEvent.click(screen.getByTestId('subscriptions.history.reload'));
    expect(await screen.findByTestId('uplot')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.history.failed')).toBeNull();
    // answers that arrive after the page was left change nothing
    let resolve: (value: unknown) => void = () => undefined;
    let reject: (error: unknown) => void = () => undefined;
    answer = () => new Promise((done) => (resolve = done));
    fireEvent.click(screen.getByTestId('subscriptions.history.range.30d'));
    await waitFor(() => expect(t.client.of(HISTORY).at(-1)!.target).toContain('step=7200'));
    const first = resolve;
    answer = () => new Promise((_done, fail) => (reject = fail));
    fireEvent.click(screen.getByTestId('subscriptions.history.range.90d'));
    await waitFor(() => expect(t.client.of(HISTORY).at(-1)!.target).toContain('step=21600'));
    cleanup();
    await act(async () => {
      first(course());
      reject(new HubError('not_found', 404));
    });
    expect(screen.queryByTestId('subscriptions.history')).toBeNull();
  });
});
