// U-WEB-ui-subscriptions (SUB-HISTORY, ADR-091 section 3c): the course of "net free" at the very top of
// `/subscriptions` – one line per provider (uPlot replaced here, drawn in the browser specs), the data table with the
// exact values, the range switch (1 h, 5 h, 24 h, 7, 30, 90 days), the switch "Fable" of the page, loading, failure and reload,
// the refresh, and answers that arrive after the page was left. The data come from the fake hub routes.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { seriesWindow } from '../../src/core/monitoring/series';
import { HubError } from '../../src/core/net/signedFetch';
import { setPhase } from '../../src/core/store/slices/session';
import { historyRange } from '../../src/core/subscriptions/history';
import { KIND } from '../../src/core/subscriptions/subscriptions';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import { REFRESH_MS } from '../../src/ui/subscriptions/useSubscriptions';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { T0 } from '../core/log/world';
import { mount } from './chat-world';

vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: { title: string; labels: readonly string[] }) => (
    <p data-testid="uplot">{`${props.title}: ${props.labels.join(', ')}`}</p>
  ),
}));

const NOW = T0 + 10 * 60_000;
const iso = (at: number) => new Date(at).toISOString();
const HISTORY = 'GET /v1/me/subscriptions/history';
const SUB = '0190f000-0000-7000-8000-000000000501';
/** The range read at the time of the app's clock (`T0` in the test world). */
const DAY = seriesWindow(historyRange('24h'), T0);
/** In the step before the newest: it counts there and, half an hour at most, in the newest one too. */
const MEASURED = DAY.to - 2 * DAY.step * 1000 + 60_000;

const win = (name: string, used: number) => ({
  window: name,
  used_percent: used,
  resets_at: iso(NOW + 3 * 3600_000),
  severity: null,
});

const course = () => ({
  since: iso(DAY.from),
  until: iso(DAY.to),
  step: DAY.step,
  subscriptions: [
    {
      id: SUB,
      samples: [
        {
          at: iso(MEASURED),
          // 5 hours 40 % × week 10 % used: 54 % left; for Fable 5 hours × the fuller week (of Fable, 75 % used): 15 %
          reading: {
            fetched_at: iso(MEASURED),
            device_id: SUB,
            unreadable: false,
            windows: [win('five_hour', 40), win('seven_day', 10), win('weekly:Fable', 75)],
          },
          state: { usable: true, binding: 'five_hour', release: null },
          fable_state: { usable: true, binding: 'weekly:Fable', release: null },
        },
      ],
    },
  ],
  operator: [],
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
  it('stands at the top with a line per provider, its exact values, the ranges and the switch "Fable"', async () => {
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
      `/v1/me/subscriptions/history?since=${encodeURIComponent(iso(DAY.from))}` +
        `&until=${encodeURIComponent(iso(DAY.to))}&step=300`,
    );
    fireEvent.click(within(section).getByTestId('monitoring.chart.table-toggle'));
    const rows = within(section).getAllByTestId('monitoring.chart.table.row');
    expect(rows).toHaveLength(288);
    // newest first: the newest two steps carry the measurement, the one before has none (a gap)
    expect(rows.slice(0, 3).map((row) => row.textContent!.endsWith('54%'))).toEqual([true, true, false]);
    expect(rows[2]).toHaveTextContent('–');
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

  it('offers 1 and 5 hours in 5-minute steps before the four ranges, by click and by arrow key', async () => {
    const t = await world();
    t.client.on(HISTORY, () => course());
    page(t);
    const section = await screen.findByTestId('subscriptions.history');
    await within(section).findByTestId('uplot');
    const switcher = within(section).getByRole('radiogroup');
    expect(within(switcher).getAllByRole('radio').map((button) => button.textContent)).toEqual([
      '1 h',
      '5 h',
      '24 h',
      '7 days',
      '30 days',
      '90 days',
    ]);
    // the default stays 24 h
    expect(section).toHaveAttribute('data-range', '24h');
    const hour = seriesWindow(historyRange('1h'), T0);
    fireEvent.click(within(section).getByTestId('subscriptions.history.range.1h'));
    await waitFor(() =>
      expect(t.client.of(HISTORY).at(-1)!.target).toBe(
        `/v1/me/subscriptions/history?since=${encodeURIComponent(iso(hour.from))}` +
          `&until=${encodeURIComponent(iso(hour.to))}&step=300`,
      ),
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
    const five = seriesWindow(historyRange('5h'), T0);
    await waitFor(() =>
      expect(t.client.of(HISTORY).at(-1)!.target).toBe(
        `/v1/me/subscriptions/history?since=${encodeURIComponent(iso(five.from))}` +
          `&until=${encodeURIComponent(iso(five.to))}&step=300`,
      ),
    );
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
