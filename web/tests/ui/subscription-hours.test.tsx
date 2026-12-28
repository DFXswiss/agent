// U-WEB-ui-subscriptions (SUB-HOURS, ADR-896): the token use per hour on `/subscriptions` – below the course of "net
// free", per hour of the range of its switch one bar per line of the course (and the user's own use of other
// subscriptions) with the hub's sums, named as the course names its lines (uPlot replaced here, drawn in the browser
// specs), the data table with every hour and one column per line with its exact value, the short
// numbers of its value axis, the time axis it shares with the course, the empty state, loading, failure and reload, the refresh, and answers that arrive after the page was left. The data come from
// the fake hub routes.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { setPhase } from '../../src/core/store/slices/session';
import { HISTORY_RANGES, historyRange } from '../../src/core/subscriptions/summary';
import { HOUR_MS, hoursTarget, hoursWindow, zoneMinute } from '../../src/core/subscriptions/hours';
import { KIND } from '../../src/core/credentials/subscriptions';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import { COMPUTED_PALETTE } from '../../src/ui/screens/costs/palette';
import { HoursChart } from '../../src/ui/subscriptions/HoursChart';
import { REFRESH_MS } from '../../src/ui/subscriptions/useSubscriptions';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import {
  account,
  answer,
  assertServedOrder,
  assertServedPair,
  part,
  preview,
  section,
  SUMMARY,
  unchecked,
  variant,
} from '../core/subscriptions/answer';
import { T0 } from '../core/log/world';
import { mount } from './chat-world';

vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: {
    title: string;
    labels: readonly string[];
    data: { x: readonly number[]; series: readonly { values: readonly (number | null)[] }[] };
    bars?: number;
    formatAxis?: (value: number) => string;
    axis?: { span: readonly [number, number]; ahead?: { from: number; now: string } };
    palette?: readonly { name: string }[];
  }) => (
    <p
      data-testid="uplot"
      data-bars={props.bars}
      data-palette={props.palette?.map((token) => token.name).join(' ')}
      data-span={props.axis?.span.join(' ')}
      data-ahead={props.axis?.ahead === undefined ? undefined : `${props.axis.ahead.from} ${props.axis.ahead.now}`}
      data-points={props.data.x.length}
      data-values={props.data.series.map((series) => series.values.join(',')).join(';')}
    >
      {`${props.title}: ${props.labels.join(', ')} | ${props.formatAxis?.(2e9) ?? ''}`}
    </p>
  ),
}));

const NOW = T0 + 10 * 60_000;
const iso = (at: number) => new Date(at).toISOString();
const HOURS = 'GET /v1/me/subscriptions/usage/hours';
const SUB = '0190f000-0000-7000-8000-000000000501';
/** The span of the default range (24 h) at the app's clock (`NOW`, ten minutes into an hour: 24 hours and the one
 *  that holds now). */
const DAY = hoursWindow(historyRange('24h'), NOW, zoneMinute(NOW));
/** The order the hub names while it makes the hours (SUB-HOURS-ORDER). */
const ORDER = 'b'.repeat(22);

/** The span a request of the hours names in its query. */
function spanOf(target: string) {
  const query = new URL(target, 'https://hub.invalid').searchParams;
  return {
    since: Date.parse(query.get('since')!),
    until: Date.parse(query.get('until')!),
    minute: Number(query.get('minute')),
  };
}

/** The hub's hours of `span`: per line of the course (the page lists one subscription, in "DFX Workspace") the tokens
 *  of the hour at each index, 0 for the others, and, when it has any, the user's own use of other subscriptions; every
 *  hour the sum of its lines; all of `provider`. */
function hours(
  span = DAY,
  used: Record<number, number> = { 0: 1250, 2: 37 },
  other: Record<number, number> = {},
  provider = 'claude',
) {
  const count = Math.ceil((span.until - span.since) / HOUR_MS);
  const values = (found: Record<number, number>) => Array.from({ length: count }, (_, index) => found[index] ?? 0);
  return {
    since: iso(span.since),
    until: iso(span.until),
    minute: span.minute,
    hours: Array.from({ length: count }, (_, index) => ({
      start: iso(span.since + index * HOUR_MS),
      tokens: (used[index] ?? 0) + (other[index] ?? 0),
    })),
    lines: [
      ...(Object.keys(used).length > 0 || Object.keys(other).length === 0
        ? [{ category: 'workspace', provider, tokens: values(used) }]
        : []),
      ...(Object.keys(other).length > 0 ? [{ category: 'other', provider, tokens: values(other) }] : []),
    ],
  };
}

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
  const body = { ...SUBSCRIPTION, name: 'Team', use: { pool: true, orgs: [] } };
  const record = await storedRecord(t, KIND, body, { id: SUB });
  t.client.on(`GET /v1/subscriptions/${SUB}`, () => ({ owner_id: t.me.id, primary: false, record }));
  // the hub's figures of the page: the one subscription, not measured yet
  const figures = variant(NOW, [account(SUB)], { sections: [section('workspace', [part(SUB, null, 'unmeasured')])] });
  // kept as it was, no answer the hub sends (`unchecked`): the section counts the verified record not (`counted` 0),
  // which these charts of the course and the hours do not read; written before the check of `answer`
  t.client.on(SUMMARY, () => unchecked(NOW, figures));
  // its one record in the hub's order (the rest of the pair is kept as it was, see above)
  await assertServedOrder(t.client);
  // the app's clock within an hour, so the span holds a started hour
  t.clock.now = NOW;
  return t;
}

/** The landing page: its charts are open at the top (owner, 2026-12-11), no parameter needed. */
const page = (t: CredWorld) =>
  mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');

beforeEach(() => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('the token use per hour', () => {
  it('stands below the course of "net free" with a bar per hour and line, its exact values and the range of the switch', async () => {
    const t = await world();
    t.client.on(HOURS, (_body, target) => {
      const query = new URL(target, 'https://hub.invalid').searchParams;
      const since = Date.parse(query.get('since')!);
      const span = { since, until: Date.parse(query.get('until')!), minute: Number(query.get('minute')) };
      return hours(span, { 0: 1250, 2: 37 }, { 1: 5 });
    });
    page(t);
    const section = await screen.findByTestId('subscriptions.hours');
    const course = screen.getByTestId('subscriptions.history');
    expect(course.compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(section).toHaveAttribute('data-range', '24h');
    fireEvent.click(await within(section).findByTestId('subscriptions.hours.note'));
    expect(screen.getByTestId('subscriptions.hours.note.text')).toHaveTextContent(
      "Every bar is one hour of your clock in the range above, one part per line of the course: the tokens of everybody's use of the subscriptions listed here – your own and your workspace's – and of your own use of other people's.",
    );
    // the hub is asked for the hours of the viewer's zone from the hour that holds now minus 24 hours (the chart
    // asks in an effect, which runs after the section is in the page: wait for the request as the later checks do)
    await waitFor(() => expect(t.client.of(HOURS)[0]?.target).toBe(hoursTarget(DAY)));
    const chart = await within(section).findByTestId('uplot');
    // one series per line, named as the course names its lines, the user's use of other subscriptions last
    expect(chart).toHaveTextContent(
      'Token use per hour: DFX Workspace · Claude, Other subscriptions (your use) · Claude | 2B',
    );
    expect(chart).toHaveAttribute('data-bars', '3600');
    // 24 hours and the one that holds now: every hour, also those without use
    expect(chart).toHaveAttribute('data-points', '25');
    const [workspace, other] = chart.getAttribute('data-values')!.split(';');
    const zeros = (count: number) => Array.from({ length: count }, () => 0);
    expect(workspace!.split(',').map(Number)).toEqual([1250, 0, 37, ...zeros(22)]);
    expect(other!.split(',').map(Number)).toEqual([0, 5, 0, ...zeros(22)]);
    // the data table: every hour with the exact value of each line, newest first
    fireEvent.click(within(section).getByTestId('monitoring.chart.table-toggle'));
    expect(
      within(section)
        .getAllByRole('columnheader')
        .map((cell) => cell.textContent),
    ).toEqual([expect.any(String), 'DFX Workspace · Claude', 'Other subscriptions (your use) · Claude']);
    const rows = within(section).getAllByTestId('monitoring.chart.table.row');
    expect(rows).toHaveLength(25);
    const value = (row: HTMLElement | undefined) => [...row!.querySelectorAll('td')].map((cell) => cell.textContent);
    expect([value(rows.at(-1)), value(rows.at(-2)), value(rows.at(-3)), value(rows[0])]).toEqual([
      ['1,250', '0'],
      ['0', '5'],
      ['37', '0'],
      ['0', '0'],
    ]);
    // each hour named by its start with the date and its end, in the viewer's zone
    expect(rows.at(-1)!.querySelector('th')).toHaveTextContent(/^\d\d\/\d\d, \d\d:\d\d–\d\d:\d\d$/);
    // the range switch of the course: the bars follow it
    fireEvent.click(screen.getByTestId('subscriptions.history.range.7d'));
    await waitFor(() => expect(section).toHaveAttribute('data-range', '7d'));
    const week = hoursWindow(historyRange('7d'), NOW, zoneMinute(NOW));
    await waitFor(() => expect(t.client.of(HOURS).at(-1)!.target).toBe(hoursTarget(week)));
    await waitFor(() => expect(within(section).getByTestId('uplot')).toHaveAttribute('data-points', '169'));
    // 30 days: 721 bars; the data table shows the newest 360 hours and says so
    fireEvent.click(screen.getByTestId('subscriptions.history.range.30d'));
    await waitFor(() => expect(within(section).getByTestId('uplot')).toHaveAttribute('data-points', '721'));
    fireEvent.click(within(section).getByTestId('monitoring.chart.table-toggle'));
    expect(within(section).getAllByTestId('monitoring.chart.table.row')).toHaveLength(360);
    expect(within(section).getByTestId('monitoring.chart.table.cut')).toHaveTextContent(/360.*721/);
  });

  it('stands on the time axis of the course above it, with its preview while the switch is on', async () => {
    const t = await world();
    const day = historyRange('24h');
    const from = NOW - (day.seconds + day.step) * 1000;
    const line = { category: 'workspace', provider: 'claude' };
    const times = Array.from({ length: 289 }, (_, index) => from + index * day.step * 1000);
    const to = NOW + day.seconds * 1000;
    const figures = variant(NOW, [account(SUB)], {
      sections: [section('workspace', [part(SUB, null, 'unmeasured')])],
      ahead: preview(NOW, [{ ...line, values: [50, 50], milestones: null }], [NOW, to], day.seconds * 1000),
      history: {
        since: iso(from),
        until: iso(NOW),
        step: day.step,
        x: times.map(iso),
        lines: [{ ...line, values: times.map(() => 50) }],
      },
    });
    // kept as it was (`unchecked`, see `world`)
    t.client.on(SUMMARY, () => unchecked(NOW, figures));
    t.client.on(HOURS, () => hours());
    page(t);
    const chart = await within(await screen.findByTestId('subscriptions.hours')).findByTestId('uplot');
    const now = NOW / 1000;
    await waitFor(() => expect(chart).toHaveAttribute('data-span', `${now - day.seconds} ${now + day.seconds}`));
    expect(chart).toHaveAttribute('data-ahead', `${now} now`);
    // off: the time of the course alone, from its first step to the end of its last one (the one that holds now, so
    // the bar of the current hour stays on the axis), without the preview's background
    fireEvent.click(screen.getByTestId('subscriptions.preview.switch'));
    expect(chart).toHaveAttribute('data-span', `${times[1]! / 1000} ${times.at(-1)! / 1000 + day.step}`);
    expect(chart).not.toHaveAttribute('data-ahead');
  });

  it('keeps the axis of its own bars below a course of the lead step alone', async () => {
    const t = await world();
    const day = historyRange('24h');
    const from = NOW - day.step * 1000;
    const line = { category: 'workspace', provider: 'claude' };
    const figures = variant(NOW, [account(SUB)], {
      sections: [section('workspace', [part(SUB, null, 'unmeasured')])],
      ahead: preview(
        NOW,
        [{ ...line, values: [50, 50], milestones: null }],
        [NOW, NOW + day.seconds * 1000],
        day.seconds * 1000,
      ),
      history: {
        since: iso(from),
        until: iso(NOW),
        step: day.step,
        x: [iso(from)],
        lines: [{ ...line, values: [50] }],
      },
    });
    // kept as it was (`unchecked`, see `world`)
    t.client.on(SUMMARY, () => unchecked(NOW, figures));
    t.client.on(HOURS, () => hours());
    page(t);
    const chart = await within(await screen.findByTestId('subscriptions.hours')).findByTestId('uplot');
    await waitFor(() => expect(chart).toHaveAttribute('data-ahead'));
    // off: the course has no step of the range yet, so the bars span their own hours
    fireEvent.click(screen.getByTestId('subscriptions.preview.switch'));
    expect(chart).not.toHaveAttribute('data-span');
  });

  it('stands alone with its own range switch for a person without a subscription of their own', async () => {
    const t = await world();
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [] }));
    t.client.on(SUMMARY, () => answer(NOW, variant(NOW, [])));
    await assertServedPair(t.client);
    t.client.on(HOURS, (_body, target) => {
      const query = new URL(target, 'https://hub.invalid').searchParams;
      const since = Date.parse(query.get('since')!);
      return hours(
        { since, until: Date.parse(query.get('until')!), minute: Number(query.get('minute')) },
        {},
        { 3: 9 },
      );
    });
    page(t);
    const section = await screen.findByTestId('subscriptions.hours');
    expect(screen.getByTestId('subscriptions.empty')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.history')).toBeNull();
    fireEvent.click(await within(section).findByTestId('subscriptions.hours.note'));
    expect(screen.getByTestId('subscriptions.hours.note.text')).toHaveTextContent(
      "Every bar is one hour of your clock in the chosen range: the tokens of your own use of other people's subscriptions.",
    );
    const chart = await within(section).findByTestId('uplot');
    expect(chart).toHaveAttribute('data-points', '25');
    // no course above it: the time axis of its own bars
    expect(chart).not.toHaveAttribute('data-span');
    expect(chart).toHaveTextContent('Token use per hour: Other subscriptions (your use) · Claude |');
    fireEvent.click(within(section).getByTestId('subscriptions.hours.range.5h'));
    await waitFor(() => expect(section).toHaveAttribute('data-range', '5h'));
    const five = hoursWindow(historyRange('5h'), NOW, zoneMinute(NOW));
    await waitFor(() => expect(t.client.of(HOURS).at(-1)!.target).toBe(hoursTarget(five)));
    expect(within(section).getByTestId('subscriptions.hours.range.5h')).toHaveAttribute('aria-checked', 'true');
  });

  it('shows the empty state of the chart for a range without use', async () => {
    const t = await world();
    t.client.on(HOURS, () => hours(DAY, {}));
    page(t);
    const section = await screen.findByTestId('subscriptions.hours');
    expect(await within(section).findByTestId('monitoring.chart.empty')).toHaveTextContent('No data');
    expect(within(section).queryByTestId('uplot')).toBeNull();
    // its data table lists the hours alone: no column of values without a series
    fireEvent.click(within(section).getByTestId('monitoring.chart.table-toggle'));
    expect(within(section).getAllByRole('columnheader')).toHaveLength(1);
    const rows = within(section).getAllByTestId('monitoring.chart.table.row');
    expect(rows).toHaveLength(25);
    expect(rows[0]!.querySelector('td')).toBeNull();
  });

  it('shows loading and failure, reloads, refreshes and drops answers after the page was left', async () => {
    vi.useFakeTimers({ now: NOW, shouldAdvanceTime: true });
    const t = await world();
    let answer: () => unknown = () => new Promise(() => undefined);
    t.client.on(HOURS, () => answer());
    page(t);
    expect(await screen.findByTestId('subscriptions.hours.loading')).toHaveTextContent('Loading chart…');
    answer = () => {
      throw new HubError('forbidden', 403);
    };
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REFRESH_MS);
    });
    const failed = await screen.findByTestId('subscriptions.hours.failed');
    expect(failed).toHaveAttribute('data-code', 'forbidden');
    expect(failed).toHaveTextContent('Token use per hour: the series could not be loaded (forbidden).');
    expect(screen.queryByTestId('subscriptions.hours.loading')).toBeNull();
    // a malformed answer is a failure too
    answer = () => ({ hours: 'noise' });
    fireEvent.click(screen.getByTestId('subscriptions.hours.reload'));
    await waitFor(() =>
      expect(screen.getByTestId('subscriptions.hours.failed')).toHaveAttribute('data-code', 'unavailable'),
    );
    answer = () => hours();
    fireEvent.click(screen.getByTestId('subscriptions.hours.reload'));
    const section = screen.getByTestId('subscriptions.hours');
    expect(await within(section).findByTestId('uplot')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.hours.failed')).toBeNull();
    // answers that arrive after the page was left change nothing
    let resolve: (value: unknown) => void = () => undefined;
    let reject: (error: unknown) => void = () => undefined;
    answer = () => new Promise((done) => (resolve = done));
    fireEvent.click(screen.getByTestId('subscriptions.history.range.30d'));
    await waitFor(() => expect(screen.getByTestId('subscriptions.hours')).toHaveAttribute('data-range', '30d'));
    await waitFor(() => expect(t.client.of(HOURS)).toHaveLength(5));
    const first = resolve;
    answer = () => new Promise((_done, fail) => (reject = fail));
    fireEvent.click(screen.getByTestId('subscriptions.history.range.90d'));
    await waitFor(() => expect(t.client.of(HOURS)).toHaveLength(6));
    cleanup();
    await act(async () => {
      first(hours());
      reject(new HubError('not_found', 404));
    });
    expect(screen.queryByTestId('subscriptions.hours')).toBeNull();
  });

  it.each(['result', 'failure'])('keeps the newer bars when the %s of the read before comes later', async (late) => {
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setInterval', 'clearInterval'] });
    const t = await world();
    const open: { resolve: (value: unknown) => void; reject: (failure: unknown) => void }[] = [];
    t.client.on(HOURS, () => new Promise((resolve, reject) => open.push({ resolve, reject })));
    mount(t, [{ path: '/subscriptions', element: <HoursChart range={historyRange('24h')} /> }], '/subscriptions');
    const section = await screen.findByTestId('subscriptions.hours');
    await waitFor(() => expect(open).toHaveLength(1));
    act(() => vi.advanceTimersByTime(REFRESH_MS));
    await waitFor(() => expect(open).toHaveLength(2));
    await act(async () => open[1]!.resolve(hours(DAY, { 0: 99 })));
    const first = async () => (await within(section).findByTestId('uplot')).getAttribute('data-values')!.split(',')[0];
    expect(await first()).toBe('99');
    await act(async () =>
      late === 'result' ? open[0]!.resolve(hours(DAY, { 0: 11 })) : open[0]!.reject(new HubError('unavailable', 503)),
    );
    expect(await first()).toBe('99');
    expect(within(section).queryByTestId('subscriptions.hours.failed')).toBeNull();
  });

  it.each(HISTORY_RANGES.map((range) => range.id))(
    'ends with the bars of %s after one passing failure of its first request',
    async (id) => {
      const t = await world();
      const range = historyRange(id);
      const span = hoursWindow(range, NOW, zoneMinute(NOW));
      let failed = false;
      t.client.on(HOURS, (_body, target) => {
        if (!failed) {
          failed = true;
          throw new HubError('unavailable', 503);
        }
        return hours(spanOf(target));
      });
      mount(t, [{ path: '/subscriptions', element: <HoursChart range={range} /> }], '/subscriptions');
      const section = await screen.findByTestId('subscriptions.hours');
      const chart = await within(section).findByTestId('uplot');
      expect(chart).toHaveAttribute('data-points', String(Math.ceil((span.until - span.since) / HOUR_MS)));
      expect(chart.getAttribute('data-values')!.split(',')[0]).toBe('1250');
      expect(within(section).queryByTestId('subscriptions.hours.failed')).toBeNull();
      expect(t.client.of(HOURS).map((call) => call.target)).toEqual([hoursTarget(span), hoursTarget(span)]);
    },
  );

  it('asks again with the same order after a failure of the network on a later request', async () => {
    const t = await world();
    const answers: unknown[] = [{ order: { id: ORDER, state: 'waiting' } }, new HubError('unavailable', 0), hours()];
    t.client.on(HOURS, () => {
      const next = answers.shift();
      if (next instanceof Error) throw next;
      return next;
    });
    mount(t, [{ path: '/subscriptions', element: <HoursChart range={historyRange('24h')} /> }], '/subscriptions');
    const section = await screen.findByTestId('subscriptions.hours');
    expect(await within(section).findByTestId('uplot')).toHaveAttribute('data-points', '25');
    expect(within(section).queryByTestId('subscriptions.hours.failed')).toBeNull();
    const named = `${hoursTarget(DAY)}&order=${ORDER}`;
    expect(t.client.of(HOURS).map((call) => call.target)).toEqual([hoursTarget(DAY), named, named]);
  });

  it('goes on after a pause that ends long after its time, as in a tab in the background', async () => {
    const t = await world();
    t.client.on(HOURS, () => {
      if (t.client.of(HOURS).length > 1) return hours();
      // the read pauses 100 ms for its order; meanwhile the page does not run for 90 s
      setTimeout(() => vi.setSystemTime(Date.now() + 90_000), 20);
      return { order: { id: ORDER, state: 'waiting' } };
    });
    mount(t, [{ path: '/subscriptions', element: <HoursChart range={historyRange('24h')} /> }], '/subscriptions');
    const section = await screen.findByTestId('subscriptions.hours');
    expect(await within(section).findByTestId('uplot')).toHaveAttribute('data-points', '25');
    expect(within(section).queryByTestId('subscriptions.hours.failed')).toBeNull();
    expect(t.client.of(HOURS).map((call) => call.target)).toEqual([
      hoursTarget(DAY),
      `${hoursTarget(DAY)}&order=${ORDER}`,
    ]);
  });

  it('shows nothing of the read of the range before when the range changes while that read waits for its order', async () => {
    const t = await world();
    const ofDay = (target: string) => target.startsWith(hoursTarget(DAY));
    t.client.on(HOURS, (_body, target) =>
      ofDay(target) ? { order: { id: ORDER, state: 'waiting' } } : hours(spanOf(target)),
    );
    page(t);
    const section = await screen.findByTestId('subscriptions.hours');
    await waitFor(() => expect(t.client.of(HOURS).length).toBeGreaterThan(1)); // the read of 24 h asks by its order
    fireEvent.click(screen.getByTestId('subscriptions.history.range.7d'));
    await waitFor(() => expect(section).toHaveAttribute('data-range', '7d'));
    expect(await within(section).findByTestId('uplot')).toBeVisible();
    // the read of 24 h was replaced: it asks for nothing more, and its end (`unavailable`) is not shown
    const day = () => t.client.of(HOURS).filter((call) => ofDay(call.target)).length;
    const asked = day();
    await act(() => new Promise((resolve) => setTimeout(resolve, 700)));
    expect(day()).toBe(asked);
    expect(within(section).queryByTestId('subscriptions.hours.failed')).toBeNull();
    expect(within(section).getByTestId('uplot')).toBeVisible();
  });

  it('shows the failure of work that fails every time with its code, though the hub follows each one with a new order', async () => {
    vi.useFakeTimers({ now: NOW, shouldAdvanceTime: true });
    const t = await world();
    // the hub hands a failed order out once and answers the next request that names it with a new order
    t.client.on(HOURS, () => {
      const asked = t.client.of(HOURS).length;
      if (asked % 2 === 0) throw new HubError('internal_error', 500);
      return { order: { id: `order-${asked}`, state: 'waiting' } };
    });
    mount(t, [{ path: '/subscriptions', element: <HoursChart range={historyRange('24h')} /> }], '/subscriptions');
    const section = await screen.findByTestId('subscriptions.hours');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500); // five orders and their pauses, and four times 250 ms
    });
    const failed = await within(section).findByTestId('subscriptions.hours.failed');
    expect(failed).toHaveAttribute('data-code', 'internal_error');
    expect(t.client.of(HOURS)).toHaveLength(10); // five orders and five failures, the last one shown
  });

  it('shows a failure that lasts with its code and the reload, and keeps the bars read before', async () => {
    vi.useFakeTimers({ now: NOW, shouldAdvanceTime: true });
    const t = await world();
    let down = false;
    t.client.on(HOURS, () => {
      if (down) throw new HubError('unavailable', 503);
      return hours();
    });
    mount(t, [{ path: '/subscriptions', element: <HoursChart range={historyRange('24h')} /> }], '/subscriptions');
    const section = await screen.findByTestId('subscriptions.hours');
    expect(await within(section).findByTestId('uplot')).toBeVisible();
    // the hub fails from the next refresh on: its read asks again for some seconds before it says so
    down = true;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REFRESH_MS + 2000);
    });
    expect(within(section).queryByTestId('subscriptions.hours.failed')).toBeNull();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3500);
    });
    const failed = await within(section).findByTestId('subscriptions.hours.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent('Token use per hour: the series could not be loaded (unavailable).');
    expect(t.client.of(HOURS)).toHaveLength(6); // the first read, then the refresh and its four repeats
    expect(within(section).getByTestId('uplot')).toBeVisible();
    down = false;
    fireEvent.click(within(section).getByTestId('subscriptions.hours.reload'));
    await waitFor(() => expect(within(section).queryByTestId('subscriptions.hours.failed')).toBeNull());
    expect(within(section).getByTestId('uplot')).toBeVisible();
  });

  it('keeps the positions and colours of the lines of the course', async () => {
    const t = await world();
    t.client.on(HOURS, () => hours(DAY, { 0: 1250 }, { 1: 5 }));
    // the course holds "view only" first and "DFX Workspace" second; the hours hold no use of "view only"
    const course = ['view:claude', 'workspace:claude'];
    const element = <HoursChart range={historyRange('24h')} course={course} />;
    mount(t, [{ path: '/subscriptions', element }], '/subscriptions');
    const chart = await within(await screen.findByTestId('subscriptions.hours')).findByTestId('uplot');
    expect(chart).toHaveTextContent(
      'Token use per hour: View only · Claude, DFX Workspace · Claude, Other subscriptions (your use) · Claude |',
    );
    const [view, workspace, other] = chart.getAttribute('data-values')!.split(';');
    const zeros = (count: number) => Array.from({ length: count }, () => 0);
    expect(view!.split(',').map(Number)).toEqual(zeros(25));
    expect(workspace!.split(',').map(Number)).toEqual([1250, ...zeros(24)]);
    expect(other!.split(',').map(Number)).toEqual([0, 5, ...zeros(23)]);
  });

  it.each([
    ['claude', 'Claude'],
    ['openai', 'ChatGPT'],
    ['another', 'another'], // a provider the page does not know yet: by its ID
  ])('names the provider %s on the lines the hub sends for it', async (provider, name) => {
    const t = await world();
    t.client.on(HOURS, () => hours(DAY, { 0: 1250 }, { 1: 5 }, provider));
    mount(t, [{ path: '/subscriptions', element: <HoursChart range={historyRange('24h')} /> }], '/subscriptions');
    const chart = await within(await screen.findByTestId('subscriptions.hours')).findByTestId('uplot');
    expect(chart).toHaveTextContent(
      `Token use per hour: DFX Workspace · ${name}, Other subscriptions (your use) · ${name} |`,
    );
  });

  it('draws a line of its own for each provider of a category, each in a colour of its own', async () => {
    const t = await world();
    const found = hours(DAY, { 0: 21 }, {});
    const tokens = (first: number) => found.hours.map((_hour, index) => (index === 0 ? first : 0));
    const lines = ['workspace', 'view', 'other'].flatMap((category, place) => [
      { category, provider: 'claude', tokens: tokens(2 * place + 1) },
      { category, provider: 'openai', tokens: tokens(2 * place + 2) },
    ]);
    t.client.on(HOURS, () => ({ ...found, lines }));
    const course = ['workspace:claude', 'workspace:openai', 'view:claude', 'view:openai'];
    const element = <HoursChart range={historyRange('24h')} course={course} />;
    mount(t, [{ path: '/subscriptions', element }], '/subscriptions');
    const section = await screen.findByTestId('subscriptions.hours');
    const chart = await within(section).findByTestId('uplot');
    const names = [
      'DFX Workspace · Claude',
      'DFX Workspace · ChatGPT',
      'View only · Claude',
      'View only · ChatGPT',
      'Other subscriptions (your use) · Claude',
      'Other subscriptions (your use) · ChatGPT',
    ];
    expect(chart).toHaveTextContent(`Token use per hour: ${names.join(', ')} |`);
    const values = chart.getAttribute('data-values')!.split(';');
    expect(values.map((line) => Number(line.split(',')[0]))).toEqual([1, 2, 3, 4, 5, 6]);
    // six parts, six colours
    const palette = chart.getAttribute('data-palette')!.split(' ');
    expect(palette).toEqual(COMPUTED_PALETTE.map((token) => token.name));
    expect(new Set(palette).size).toBe(names.length);
    fireEvent.click(within(section).getByTestId('monitoring.chart.table-toggle'));
    const headers = within(section).getAllByRole('columnheader');
    expect(headers.map((cell) => cell.textContent)).toEqual([expect.any(String), ...names]);
  });

  it('writes the hours in the language of the page', async () => {
    const t = await world();
    t.client.on(HOURS, () => hours());
    mount(t, [{ path: '/subscriptions', element: <HoursChart range={historyRange('24h')} /> }], '/subscriptions', 'de');
    const section = await screen.findByTestId('subscriptions.hours');
    expect(await within(section).findByTestId('uplot')).toHaveTextContent(
      'Tokenverbrauch pro Stunde: DFX Workspace · Claude | 2 Mrd.',
    );
    expect(within(section).queryByTestId('subscriptions.hours.incomplete')).toBeNull();
  });

  it('names the bars incomplete while the hub still sums hours of the range', async () => {
    const t = await world();
    t.client.on(HOURS, () => ({ ...hours(), prepared: false }));
    mount(t, [{ path: '/subscriptions', element: <HoursChart range={historyRange('24h')} /> }], '/subscriptions', 'de');
    const section = await screen.findByTestId('subscriptions.hours');
    expect(await within(section).findByTestId('subscriptions.hours.incomplete')).toHaveTextContent(
      'Der Tokenverbrauch wird noch zusammengezählt: Ältere Stunden können fehlen.',
    );
    expect(within(section).getByTestId('uplot')).toBeInTheDocument();
  });
});
