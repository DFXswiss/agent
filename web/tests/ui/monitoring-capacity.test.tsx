// U-WEB-ui-monitoring-capacity (08-monitoring.md section 6.3, 06-web.md section 9.1): the device capacity charts of the
// monitoring page - only while the hub has `device_capacity_charts` on, each closed until asked for -: "Net free over
// time" with the range switch, its legend labels and data table, gaps, the note of a cut or long device list, the
// sentence why the window has no total (the hub's `total_missing`) in place of "no data" or below the chart; "Who used
// how much" with the hub's figures, the ten people who used most and "Show all"; the full list on its sub-page with the
// range kept, search and order; loading, failure with its reason and "Reload", empty answers, a new read per range and the
// refresh - in jsdom over a fake hub (phone layout: sparklines; the uPlot chart itself is covered in the browser).
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Prefs } from '../../src/core/account/prefs';
import { type CollapseLocks, orgSection, prefsCollapseLocks } from '../../src/core/calm/collapse';
import type { PlatformConfig } from '../../src/core/config/check';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { createStore } from '../../src/core/store';
import { setConfig } from '../../src/core/store/slices/config';
import { putEvents } from '../../src/core/store/slices/events';
import { DEVICE_CAPACITY_CHARTS } from '../../src/core/work/features';
import { I18nProvider } from '../../src/ui/i18n';
import { CollapseLocksProvider } from '../../src/ui/calm/collapse';
import { MonitoringScreen } from '../../src/ui/screens/monitoring/MonitoringScreen';
import { RunnerUsageScreen } from '../../src/ui/screens/monitoring/RunnerUsageScreen';
import { POLL_MS } from '../../src/ui/screens/monitoring/view';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { CONFIG } from '../core/account/hub';
import {
  CAPACITY,
  capacityWithoutDevicePoints,
  capacityWithoutTotal,
  DEV_A,
  ORG,
  PENDING,
  RUNNER_USAGE,
  T2,
  totalMissing,
  USER_A,
  USER_B,
} from '../core/monitoring/capacity-fixtures';
import { appStandIn } from './app-stand-in';
import { infoTexts } from './explained';
import { readOn, toEnd } from './reach';

const OVERVIEW = {
  devices: [],
  vms: [],
  sessions: [],
  workvms: [],
  summary: { capacity_low: 0, memory_alarms: 0, unassigned: 0 },
};

/** The hub's answer to a request target: a body, a promise or a thrown refusal. */
type Answer = (target: string) => unknown;

const hub =
  (capacity: Answer = () => CAPACITY, runners: Answer = () => RUNNER_USAGE): Answer =>
  (target) => {
    if (target.startsWith('/v1/monitoring/capacity')) return capacity(target);
    if (target.startsWith('/v1/monitoring/runner-usage')) return runners(target);
    if (target.startsWith('/v1/monitoring/overview')) return OVERVIEW;
    return { events: [], next_after: null, head: 0 };
  };

function open(
  path: string,
  answer: Answer = hub(),
  options: { on?: boolean; locale?: 'en' | 'de'; locks?: CollapseLocks } = {},
) {
  const store = createStore();
  setConfig(store, {
    ...CONFIG,
    features: { [DEVICE_CAPACITY_CHARTS]: options.on ?? true },
  } as PlatformConfig);
  store.update('me', (me) => ({ ...me, userId: USER_A }));
  putEvents(store, ORG, [
    {
      org: ORG,
      scopeId: ORG,
      scopeSeq: 1,
      receivedAt: null,
      event: {},
      status: 'verified' as const,
      code: null,
      header: { kind: 'member.profile', ref: USER_B, author: USER_B, wg: '', id: 'e1' },
      body: { display_name: 'Bob Builder' },
    },
  ]);
  const request = vi.fn(async (_method: string, target: string) => answer(target));
  const app = {
    store,
    get tasks() {
      return { store, client: { request }, now: () => Date.now() };
    },
    watchMonitoring: () => () => undefined,
  };
  const router = createMemoryRouter(
    [
      { path: '/o/:org/monitoring', element: <MonitoringScreen /> },
      { path: '/o/:org/monitoring/runner-usage', element: <RunnerUsageScreen /> },
      { path: '/o/:org/devices', element: <p>devices</p> },
    ],
    { initialEntries: [path] },
  );
  const view = render(
    <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(options.locale ?? 'en')}>
        <CollapseLocksProvider value={options.locks ?? null}>
          <RouterProvider router={router} />
        </CollapseLocksProvider>
      </I18nProvider>
    </AppEnvProvider>,
  );
  const reads = (route: string) =>
    request.mock.calls.map((call) => call[1]).filter((target) => target.startsWith(`/v1/monitoring/${route}`));
  const search = () => router.state.location.search;
  return { router, request, reads, search, view };
}

const MONITORING = `/o/${ORG}/monitoring`;
const FULL = `/o/${ORG}/monitoring/runner-usage`;

beforeEach(() => {
  window.matchMedia = vi.fn(() => ({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })) as never;
});
afterEach(() => {
  vi.useRealTimers();
  delete (window as { matchMedia?: unknown }).matchMedia;
});

/** A promise the test settles itself. */
function deferred() {
  let resolve: (value: unknown) => void = () => undefined;
  let reject: (error: unknown) => void = () => undefined;
  const promise = new Promise((done, fail) => {
    resolve = done;
    reject = fail;
  });
  return { promise, resolve, reject };
}

describe('the charts as collapsible monitoring sections (06-web.md section 12.3c)', () => {
  it('open the net free chart by itself while the hub reports low capacity, each with its own lock', async () => {
    const storage = new Map<string, string>();
    const locks = prefsCollapseLocks(
      new Prefs({
        getItem: (key) => storage.get(key) ?? null,
        setItem: (key, value) => void storage.set(key, value),
        removeItem: (key) => void storage.delete(key),
      }),
      USER_A,
    );
    let low = 1;
    const answer: Answer = (target) =>
      target.startsWith('/v1/monitoring/overview')
        ? { ...OVERVIEW, summary: { ...OVERVIEW.summary, capacity_low: low } }
        : hub()(target);
    const t = open(MONITORING, answer, { locks });
    await screen.findByTestId('monitoring.capacity-warning');
    const capacity = screen.getByTestId('monitoring.capacity.disclosure');
    const runners = screen.getByTestId('monitoring.runners.disclosure');
    await waitFor(() => expect(capacity).toHaveAttribute('data-open', 'true'));
    expect(capacity).toHaveAttribute('data-attention', 'true');
    expect(runners).toHaveAttribute('data-open', 'false');
    // the warning stays in sight above, each section has a lock of its own
    // each section is headed one level below the page (the design's card titles), its charts below it
    expect(screen.getAllByRole('heading', { level: 2 }).map((heading) => heading.textContent)).toEqual(
      expect.arrayContaining(['Net free over time', 'Who used how much']),
    );
    await waitFor(() => expect(t.reads('capacity').length).toBeGreaterThan(0));
    expect(t.reads('runner-usage')).toEqual([]);
    // locked closed: the chart stays closed, its address key does not reopen it
    fireEvent.click(screen.getByTestId('monitoring.capacity.disclosure.toggle'));
    fireEvent.click(screen.getByTestId('monitoring.capacity.disclosure.lock'));
    expect(locks.pin(orgSection(ORG, 'monitoring.capacity'))).toBe('closed');
    expect(locks.pin(orgSection(ORG, 'monitoring.runners'))).toBeNull();
    fireEvent.click(screen.getByTestId('monitoring.capacity.disclosure.toggle'));
    expect(capacity).toHaveAttribute('data-open', 'false');
    low = 0;
  });
});

describe('the switch', () => {
  it('shows neither chart and reads nothing while the hub has the feature off', async () => {
    const t = open(MONITORING, hub(), { on: false });
    await screen.findByTestId('monitoring.calm');
    expect(screen.queryByTestId('monitoring.capacity-charts')).toBeNull();
    expect(t.reads('capacity')).toEqual([]);
    expect(t.reads('runner-usage')).toEqual([]);
  });

  it('shows both charts closed while it is on, and reads an answer only when its chart is opened', async () => {
    const t = open(MONITORING);
    const charts = await screen.findByTestId('monitoring.capacity-charts');
    expect(within(charts).getByTestId('monitoring.capacity.disclosure.toggle')).toHaveTextContent('Net free over time');
    expect(within(charts).getByTestId('monitoring.runners.disclosure.toggle')).toHaveTextContent('Who used how much');
    expect(screen.getByTestId('monitoring.capacity.disclosure')).toHaveAttribute('data-open', 'false');
    expect(t.reads('capacity')).toEqual([]);
    fireEvent.click(screen.getByTestId('monitoring.capacity.disclosure.toggle'));
    await screen.findByTestId('monitoring.chart');
    expect(t.reads('capacity')).toEqual([`/v1/monitoring/capacity?org=${ORG}&range=24h`]);
    expect(t.search()).toBe('?capacity=1');
    expect(t.reads('runner-usage')).toEqual([]);
  });
});

describe('Net free over time', () => {
  it('draws the total and each device with its name, gaps as dashes in the data table', async () => {
    open(`${MONITORING}?capacity=1`);
    const chart = await screen.findByTestId('monitoring.chart');
    expect(chart).toHaveAttribute('data-chart', 'monitoring-capacity');
    expect(screen.getByTestId('monitoring.capacity')).toHaveAttribute('data-range', '24h');
    fireEvent.click(within(chart).getByTestId('monitoring.chart.table-toggle'));
    const table = screen.getByTestId('monitoring.chart.table');
    const heads = within(table)
      .getAllByRole('columnheader')
      .map((cell) => cell.textContent);
    // the total is the hub's average of the devices weighted by their cores, and its column says so
    expect(heads).toEqual(['Time', 'All devices (weighted by cores)', 'Mac Studio M5 Ultra', 'Device 2']);
    const [intro, headroom, ...rest] = infoTexts('monitoring.capacity.info', chart);
    expect(intro).toContain('In total: the average of the devices with measurements, each weighted by its CPU cores.');
    expect(intro).not.toContain('product');
    // measured headroom, told apart from what the scheduler can still place
    expect(headroom).toContain('This is measured headroom, not schedulable capacity');
    expect(rest).toEqual([]);
    // newest first: the gap step of the total and the first device, then the measured one
    const rows = within(table).getAllByTestId('monitoring.chart.table.row');
    expect(
      within(rows[0]!)
        .getAllByRole('cell')
        .map((cell) => cell.textContent),
    ).toEqual(['–', '–', '12.5%']);
    expect(
      within(rows[1]!)
        .getAllByRole('cell')
        .map((cell) => cell.textContent),
    ).toEqual(['41.3%', '63%', '–']);
    expect(screen.queryByTestId('monitoring.capacity.devices-hidden')).toBeNull();
    expect(screen.queryByTestId('monitoring.capacity.truncated')).toBeNull();
  });

  it('reads the range a button chooses again, keeps it in the address and drops it for the default', async () => {
    const t = open(`${MONITORING}?capacity=1`);
    await screen.findByTestId('monitoring.chart');
    const later = deferred();
    t.request.mockImplementationOnce(() => later.promise);
    fireEvent.click(screen.getByTestId('monitoring.capacity.range.7d'));
    expect(await screen.findByTestId('monitoring.capacity.loading')).toHaveTextContent('Loading chart');
    expect(screen.queryByTestId('monitoring.chart')).toBeNull();
    expect(t.search()).toBe('?capacity=1&capacity_range=7d');
    expect(t.reads('capacity').at(-1)).toBe(`/v1/monitoring/capacity?org=${ORG}&range=7d`);
    await act(async () => later.resolve({ ...CAPACITY, step: 1800, rollup: true }));
    expect(await screen.findByTestId('monitoring.chart')).toBeInTheDocument();
    expect(screen.getByTestId('monitoring.capacity.range.7d')).toHaveAttribute('aria-checked', 'true');
    fireEvent.click(screen.getByTestId('monitoring.capacity.range.24h'));
    await waitFor(() => expect(t.search()).toBe('?capacity=1'));
    expect(t.reads('capacity').at(-1)).toBe(`/v1/monitoring/capacity?org=${ORG}&range=24h`);
  });

  it('draws the total alone for more devices and says when the hub cut them', async () => {
    // the hub's answer above the device lines: every device without points (`device_points` false)
    open(
      `${MONITORING}?capacity=1`,
      hub(() => capacityWithoutDevicePoints(4, true)),
    );
    expect(await screen.findByTestId('monitoring.capacity.devices-hidden')).toHaveTextContent(
      'With more than 3 devices the chart shows the total line only',
    );
    expect(screen.getByTestId('monitoring.capacity.truncated')).toHaveTextContent('the list of the devices is cut');
    fireEvent.click(screen.getByTestId('monitoring.chart.table-toggle'));
    expect(within(screen.getByTestId('monitoring.chart.table')).getAllByRole('columnheader')).toHaveLength(2);
  });

  it('says "no data" for a range without any figure', async () => {
    open(
      `${MONITORING}?capacity=1`,
      hub(() => ({ ...CAPACITY, points: [], devices: [] })),
    );
    expect(await screen.findByTestId('monitoring.chart.empty')).toHaveTextContent('No data in this time range.');
    expect(screen.queryByTestId('monitoring.capacity.total-missing')).toBeNull();
  });

  it('keeps "no data" when no device was available and the hub names nothing missing', async () => {
    // a step without a device has no total, and the hub's account stays null (or absent from an older hub)
    const { total_missing: _, ...older } = CAPACITY;
    for (const body of [
      { ...CAPACITY, points: [[T2, null]], available: [[T2, 0]], devices: [] },
      { ...older, points: [[T2, null]], available: [[T2, 0]], devices: [] },
    ]) {
      const t = open(
        `${MONITORING}?capacity=1`,
        hub(() => body),
      );
      expect(await screen.findByTestId('monitoring.chart.empty')).toHaveTextContent('No data in this time range.');
      expect(screen.queryByTestId('monitoring.capacity.total-missing')).toBeNull();
      t.view.unmount();
    }
  });

  it('draws the total with its gaps and says nothing more while the total has values', async () => {
    open(
      `${MONITORING}?capacity=1`,
      hub(() => ({ ...CAPACITY, total_missing: { ...totalMissing(), steps: 1, all: false } })),
    );
    await screen.findByTestId('monitoring.chart');
    expect(screen.queryByTestId('monitoring.chart.empty')).toBeNull();
    expect(screen.queryByTestId('monitoring.capacity.total-missing')).toBeNull();
  });

  it('says why there is no total in place of "no data" when nothing is drawn', async () => {
    const cases: [unknown, string][] = [
      [totalMissing('no_cores'), 'No total in this time range: Mac Studio M5 Ultra reports no CPU cores.'],
      [
        totalMissing('no_measurement'),
        'No total in this time range: Mac Studio M5 Ultra gives no usable measurements of CPU or memory.',
      ],
      [
        totalMissing('no_cores', 12),
        'No total in this time range: 12 devices give no figure, first Mac Studio M5 Ultra, which reports no CPU cores.',
      ],
      [
        totalMissing('no_measurement', 2, false),
        'No total in this time range: 2 devices give no figure, first a device without a name, which gives no ' +
          'usable measurements of CPU or memory.',
      ],
      [
        totalMissing('no_cores', 1, false),
        'No total in this time range: a device without a name reports no CPU cores.',
      ],
    ];
    for (const [missing, text] of cases) {
      const t = open(
        `${MONITORING}?capacity=1`,
        hub(() => capacityWithoutTotal(missing, false)),
      );
      const chart = await screen.findByTestId('monitoring.chart');
      expect(within(chart).getByTestId('monitoring.capacity.total-missing')).toHaveTextContent(text);
      expect(screen.getAllByTestId('monitoring.capacity.total-missing')).toHaveLength(1);
      expect(screen.queryByTestId('monitoring.chart.empty')).toBeNull();
      // never the raw ID of a device
      expect(chart).not.toHaveTextContent(DEV_A);
      t.view.unmount();
    }
  });

  it('says it once below the chart when the device lines are drawn and the total has no value', async () => {
    open(
      `${MONITORING}?capacity=1`,
      hub(() => capacityWithoutTotal()),
    );
    const chart = await screen.findByTestId('monitoring.chart');
    const notes = screen.getAllByTestId('monitoring.capacity.total-missing');
    expect(notes).toHaveLength(1);
    expect(chart).not.toContainElement(notes[0]!);
    expect(notes[0]).toHaveTextContent('No total in this time range: Mac Studio M5 Ultra reports no CPU cores.');
    expect(screen.queryByTestId('monitoring.chart.empty')).toBeNull();
    fireEvent.click(within(chart).getByTestId('monitoring.chart.table-toggle'));
    expect(within(screen.getByTestId('monitoring.chart.table')).getAllByRole('columnheader')).toHaveLength(4);
  });

  it('says why there is no total in German', async () => {
    const cases: [unknown, string][] = [
      [totalMissing('no_cores'), 'Kein Gesamtwert in diesem Zeitraum: Mac Studio M5 Ultra meldet keine CPU-Kerne.'],
      [
        totalMissing('no_measurement', 1, false),
        'Kein Gesamtwert in diesem Zeitraum: ein Gerät ohne Namen liefert keine brauchbaren Messwerte für CPU oder ' +
          'Speicher.',
      ],
      [
        totalMissing('no_cores', 3),
        'Kein Gesamtwert in diesem Zeitraum: 3 Geräte liefern keinen Wert, zuerst Mac Studio M5 Ultra, das keine ' +
          'CPU-Kerne meldet.',
      ],
      [
        totalMissing('no_measurement', 2),
        'Kein Gesamtwert in diesem Zeitraum: 2 Geräte liefern keinen Wert, zuerst Mac Studio M5 Ultra, das keine ' +
          'brauchbaren Messwerte für CPU oder Speicher liefert.',
      ],
    ];
    for (const [missing, text] of cases) {
      const t = open(
        `${MONITORING}?capacity=1`,
        hub(() => capacityWithoutTotal(missing, false)),
        { locale: 'de' },
      );
      expect(await screen.findByTestId('monitoring.capacity.total-missing')).toHaveTextContent(text);
      t.view.unmount();
    }
  });

  it('names a malformed account of the missing total as a failed read', async () => {
    open(
      `${MONITORING}?capacity=1`,
      hub(() => capacityWithoutTotal({ ...totalMissing(), all: 'yes' })),
    );
    expect(await screen.findByTestId('monitoring.capacity.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('monitoring.capacity.total-missing')).toBeNull();
  });

  it('names a failed read with its reason, reads again on "Reload" and forgets it for another range', async () => {
    let fail = true;
    const t = open(
      `${MONITORING}?capacity=1`,
      hub(() => {
        if (fail) throw new HubError('forbidden', 403);
        return CAPACITY;
      }),
    );
    const error = await screen.findByTestId('monitoring.capacity.failed');
    expect(error).toHaveAttribute('data-code', 'forbidden');
    // the reason in words (never the raw code) and the shared "Reload"
    expect(error.textContent).toMatch(/^The free device capacity could not be read: \S.* Reload$/);
    expect(error).not.toHaveTextContent('(forbidden)');
    expect(screen.getByTestId('monitoring.capacity.reload')).toHaveTextContent(/^Reload$/);
    fail = false;
    fireEvent.click(screen.getByTestId('monitoring.capacity.reload'));
    expect(await screen.findByTestId('monitoring.chart')).toBeInTheDocument();
    expect(t.reads('capacity')).toHaveLength(2);
    fail = true;
    const later = deferred();
    t.request.mockImplementationOnce(() => later.promise);
    fireEvent.click(screen.getByTestId('monitoring.capacity.range.1h'));
    expect(await screen.findByTestId('monitoring.capacity.loading')).toBeInTheDocument();
    await act(async () => later.reject(new HubError('unavailable', 503)));
    expect(await screen.findByTestId('monitoring.capacity.failed')).toHaveAttribute('data-code', 'unavailable');
    // the failure belongs to its range: another range starts with "loading"
    t.request.mockImplementationOnce(() => deferred().promise);
    fireEvent.click(screen.getByTestId('monitoring.capacity.range.5h'));
    expect(await screen.findByTestId('monitoring.capacity.loading')).toBeInTheDocument();
    expect(screen.queryByTestId('monitoring.capacity.failed')).toBeNull();
  });

  it('reads the open chart again every poll and drops an answer that arrives after it was closed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const pending: (() => unknown)[] = [];
    const t = open(
      `${MONITORING}?capacity=1`,
      hub(() => pending.shift()?.() ?? CAPACITY),
    );
    await screen.findByTestId('monitoring.chart');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    expect(t.reads('capacity')).toHaveLength(2);
    const late = deferred();
    const failed = deferred();
    pending.push(
      () => late.promise,
      () => failed.promise,
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    expect(t.reads('capacity')).toHaveLength(3);
    fireEvent.click(screen.getByTestId('monitoring.capacity.range.90d'));
    await waitFor(() => expect(t.reads('capacity')).toHaveLength(4));
    fireEvent.click(screen.getByTestId('monitoring.capacity.disclosure.toggle'));
    await act(async () => {
      late.resolve(CAPACITY);
      failed.reject(new HubError('unavailable', 503));
    });
    expect(screen.getByTestId('monitoring.capacity.disclosure')).toHaveAttribute('data-open', 'false');
    expect(screen.queryByTestId('monitoring.capacity.failed')).toBeNull();
  });

  it('speaks German like the page', async () => {
    open(`${MONITORING}?capacity=1`, hub(), { locale: 'de' });
    expect(await screen.findByTestId('monitoring.capacity.disclosure.toggle')).toHaveTextContent(
      'Netto frei im Verlauf',
    );
    fireEvent.click(await screen.findByTestId('monitoring.chart.table-toggle'));
    expect(
      within(screen.getByTestId('monitoring.chart.table'))
        .getAllByRole('columnheader')
        .map((cell) => cell.textContent),
    ).toEqual(['Zeit', 'Alle Geräte (nach Kernen gewichtet)', 'Mac Studio M5 Ultra', 'Gerät 2']);
    const [intro, headroom] = infoTexts('monitoring.capacity.info');
    expect(intro).toContain('jedes nach seinen CPU-Kernen gewichtet');
    expect(intro).not.toContain('Produkt');
    expect(headroom).toContain('Das ist gemessener Spielraum, keine planbare Kapazität');
  });
});

/** `count` people of the hub's order, the first with one session and one work VM. */
const people = (count: number) =>
  Array.from({ length: count }, (_, index) => ({
    ...RUNNER_USAGE.people[1]!,
    user_id: `0193002d-0000-7000-8000-${String(index).padStart(12, '0')}`,
    sessions: index === 0 ? 1 : 2,
    workvms: index === 0 ? 1 : 0,
  }));

/** The hub's pages of `count` people: the cursor is the place in its order. */
const pagesOf =
  (count: number): Answer =>
  (target) => {
    const query = new URL(target, 'https://hub.example').searchParams;
    const from = Number(query.get('before') ?? 0);
    const to = from + Number(query.get('limit'));
    return {
      ...RUNNER_USAGE,
      people: people(count).slice(from, to),
      total: { ...RUNNER_USAGE.total, people: count },
      next_before: to < count ? String(to) : null,
    };
  };

describe('Who used how much', () => {
  it('shows the hub figures and the people in its order, named by the member list', async () => {
    const t = open(`${MONITORING}?runners=1`);
    const overview = await screen.findByTestId('monitoring.runners.overview');
    expect(t.reads('runner-usage')).toEqual([`/v1/monitoring/runner-usage?org=${ORG}&range=24h&limit=10`]);
    expect(infoTexts('monitoring.runners.info')).toEqual([
      expect.stringContaining('one fully used CPU core for one hour'),
    ]);
    const figure = (id: string) => within(overview).getByTestId(`monitoring.runners.overview.figure.${id}`);
    expect(figure('people')).toHaveTextContent('2');
    expect(figure('core-hours')).toHaveTextContent('30.00 core hours');
    expect(figure('mean')).toHaveTextContent('0.18 cores');
    expect(figure('sessions')).toHaveTextContent('5');
    expect(figure('workvms')).toHaveTextContent('2');
    expect(figure('top')).toHaveTextContent('you');
    const rows = screen.getAllByTestId('monitoring.runners.row');
    expect(rows.map((row) => row.dataset.user)).toEqual([USER_A, USER_B]);
    expect(within(rows[0]!).getByTestId('monitoring.runners.name')).toHaveTextContent('you');
    expect(within(rows[0]!).getByTestId('monitoring.runners.core-hours')).toHaveTextContent('24.00 core hours');
    expect(within(rows[0]!).getByTestId('monitoring.runners.secondary')).toHaveTextContent('3 sessions · 2 work VMs');
    expect(within(rows[0]!).getByTestId('monitoring.runners.share')).toHaveAccessibleName(/: 80 %$/);
    expect(within(rows[1]!).getByTestId('monitoring.runners.name')).toHaveTextContent('Bob Builder');
    expect(within(rows[1]!).getByTestId('monitoring.runners.secondary')).toHaveTextContent('2 sessions · 0 work VMs');
    expect(screen.queryByTestId('monitoring.runners.overview.show-all')).toBeNull();
  });

  it('shows ten people and the way to all of them with the range kept', async () => {
    // the hub gives the first ten and the number of everybody
    const t = open(`${MONITORING}?runners=1&runners_range=30d`, hub(undefined, pagesOf(11)));
    await screen.findByTestId('monitoring.runners.overview');
    expect(screen.getAllByTestId('monitoring.runners.row')).toHaveLength(10);
    expect(screen.getAllByTestId('monitoring.runners.secondary')[0]).toHaveTextContent('1 session · 1 work VM');
    const all = screen.getByTestId('monitoring.runners.overview.show-all');
    expect(all).toHaveTextContent('Show all 11');
    expect(t.reads('runner-usage')).toEqual([`/v1/monitoring/runner-usage?org=${ORG}&range=30d&limit=10`]);
    expect(all).toHaveAttribute('href', `${FULL}?runners_range=30d`);
  });

  it('links the default range without a query', async () => {
    open(`${MONITORING}?runners=1`, hub(undefined, pagesOf(11)));
    expect(await screen.findByTestId('monitoring.runners.overview.show-all')).toHaveAttribute('href', FULL);
  });

  it('says so when nobody used measurable capacity, and reads another range', async () => {
    const t = open(
      `${MONITORING}?runners=1`,
      hub(undefined, () => ({
        ...RUNNER_USAGE,
        people: [],
        total: { people: 0, core_seconds: null, measured_seconds: 0, sessions: 0, workvms: 0, mean_cores: null },
      })),
    );
    expect(await screen.findByTestId('monitoring.runners.empty')).toHaveTextContent(
      'Nobody used measurable runner capacity in this range.',
    );
    expect(screen.queryByTestId('monitoring.runners.overview')).toBeNull();
    fireEvent.click(screen.getByTestId('monitoring.runners.range.1h'));
    await waitFor(() =>
      expect(t.reads('runner-usage').at(-1)).toBe(`/v1/monitoring/runner-usage?org=${ORG}&range=1h&limit=10`),
    );
    expect(t.search()).toBe('?runners=1&runners_range=1h');
  });

  it('says the span the hub has not computed yet above the figures', async () => {
    open(
      `${MONITORING}?runners=1`,
      hub(undefined, () => ({ ...RUNNER_USAGE, pending: PENDING })),
    );
    const note = await screen.findByTestId('monitoring.runners.pending');
    expect(note.textContent).toMatch(
      /^The use from \S.* to \S.* is still being computed and is not yet in these figures\.$/,
    );
    // the figures stay the hub's
    expect(screen.getByTestId('monitoring.runners.overview.figure.people')).toHaveTextContent('2');
  });

  it('says the pending span in German', async () => {
    open(
      `${MONITORING}?runners=1`,
      hub(undefined, () => ({ ...RUNNER_USAGE, pending: PENDING })),
      { locale: 'de' },
    );
    expect((await screen.findByTestId('monitoring.runners.pending')).textContent).toMatch(
      /^Die Nutzung von \S.* bis \S.* wird noch berechnet und ist in diesen Zahlen noch nicht enthalten\.$/,
    );
  });

  it('says nothing is pending when the hub counted the whole window', async () => {
    open(`${MONITORING}?runners=1`);
    await screen.findByTestId('monitoring.runners.overview');
    expect(screen.queryByTestId('monitoring.runners.pending')).toBeNull();
  });

  it('shows a dash for totals the hub could not measure', async () => {
    open(
      `${MONITORING}?runners=1`,
      hub(undefined, () => ({
        ...RUNNER_USAGE,
        total: { ...RUNNER_USAGE.total, core_seconds: null, mean_cores: null },
      })),
    );
    const overview = await screen.findByTestId('monitoring.runners.overview');
    expect(within(overview).getByTestId('monitoring.runners.overview.figure.core-hours')).toHaveTextContent('–');
    expect(within(overview).getByTestId('monitoring.runners.overview.figure.mean')).toHaveTextContent('–');
  });

  it('names a failed read', async () => {
    open(
      `${MONITORING}?runners=1`,
      hub(undefined, () => {
        throw new HubError('forbidden', 403);
      }),
    );
    const error = await screen.findByTestId('monitoring.runners.failed');
    expect(error).toHaveAttribute('data-code', 'forbidden');
    expect(error.textContent).toMatch(/^The use of the runner capacity could not be read: \S.* Reload$/);
    expect(error).not.toHaveTextContent('(forbidden)');
  });

  it('says a failed read in German with "Neu laden"', async () => {
    open(
      `${MONITORING}?runners=1`,
      hub(undefined, () => {
        throw new HubError('forbidden', 403);
      }),
      { locale: 'de' },
    );
    const error = await screen.findByTestId('monitoring.runners.failed');
    expect(error.textContent).toMatch(/^Die Nutzung der Runner-Kapazität konnte nicht gelesen werden: \S.* Neu laden$/);
    expect(screen.getByTestId('monitoring.runners.reload')).toHaveTextContent(/^Neu laden$/);
  });
});

describe('the full list of the runner usage', () => {
  it('lists every person for the range of its address, searches and orders them and leads back', async () => {
    const t = open(`${FULL}?runners_range=7d`);
    expect(await screen.findByTestId('monitoring.runners.page.title')).toHaveTextContent(
      'Who used how much – every person',
    );
    await waitFor(() => expect(screen.getAllByTestId('monitoring.runners.row')).toHaveLength(2));
    expect(t.reads('runner-usage')).toEqual([`/v1/monitoring/runner-usage?org=${ORG}&range=7d&limit=100`]);
    expect(infoTexts('monitoring.runners.info')).toEqual([
      expect.stringContaining('one fully used CPU core for one hour'),
    ]);
    expect(screen.getByTestId('monitoring.runners.range.7d')).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByTestId('monitoring.runners.page.back')).toHaveAttribute(
      'href',
      `${MONITORING}?runners=1&runners_range=7d`,
    );
    const names = () => screen.getAllByTestId('monitoring.runners.name').map((node) => node.textContent);
    expect(names()).toEqual(['you', 'Bob Builder']);
    fireEvent.change(screen.getByTestId('monitoring.runners.page.sort'), { target: { value: 'name' } });
    await waitFor(() => expect(names()).toEqual(['Bob Builder', 'you']));
    fireEvent.change(screen.getByTestId('monitoring.runners.page.sort'), { target: { value: 'consumed' } });
    await waitFor(() => expect(names()).toEqual(['you', 'Bob Builder']));
  });

  const PAGES = [
    `/v1/monitoring/runner-usage?org=${ORG}&range=24h&limit=100`,
    `/v1/monitoring/runner-usage?org=${ORG}&range=24h&before=100&limit=100`,
  ];
  const everybody = () =>
    waitFor(() => expect(screen.getByTestId('monitoring.runners.page.count')).toHaveAttribute('data-count', '120'));

  it('reads on while it is scrolled', async () => {
    const t = open(FULL, hub(undefined, pagesOf(120)));
    const ROWS = 'monitoring.runners.page.rows';
    await screen.findByTestId(ROWS);
    // a part of the list has no number
    expect(screen.queryByTestId('monitoring.runners.page.count')).toBeNull();
    toEnd(ROWS);
    readOn(ROWS);
    await everybody();
    expect(t.reads('runner-usage')).toEqual(PAGES);
  });

  it('takes what is still being computed from the answer of the rows, never from one that comes late', async () => {
    let late!: (value: unknown) => void;
    const first = new Promise((resolve) => (late = resolve));
    let calls = 0;
    open(
      FULL,
      hub(undefined, () => {
        calls += 1;
        return calls === 1 ? first : { ...RUNNER_USAGE, next_before: null };
      }),
    );
    await waitFor(() => expect(calls).toBe(1));
    act(() => void document.dispatchEvent(new Event('visibilitychange')));
    await screen.findByTestId('monitoring.runners.page.rows');
    expect(calls).toBe(2);
    await act(async () => late({ ...RUNNER_USAGE, people: [], next_before: null, pending: PENDING }));
    expect(screen.queryByTestId('monitoring.runners.pending')).toBeNull();
    expect(screen.getAllByTestId('monitoring.runners.row')).toHaveLength(2);
  });

  it('offers the order by name while the hub has more, and reads everybody for it', async () => {
    const t = open(FULL, hub(undefined, pagesOf(120)));
    await screen.findByTestId('monitoring.runners.page.rows');
    expect(t.reads('runner-usage')).toEqual(PAGES.slice(0, 1));
    fireEvent.change(screen.getByTestId('monitoring.runners.page.sort'), { target: { value: 'name' } });
    await everybody();
    expect(t.reads('runner-usage')).toEqual(PAGES);
  });

  it('says the span the hub has not computed yet above the list', async () => {
    open(
      `${FULL}?runners_range=5h`,
      hub(undefined, () => ({ ...RUNNER_USAGE, pending: PENDING })),
    );
    await waitFor(() => expect(screen.getAllByTestId('monitoring.runners.row')).toHaveLength(2));
    expect(screen.getByTestId('monitoring.runners.pending')).toHaveTextContent('is still being computed');
  });

  it('keeps the hub order among people of the same name', async () => {
    const [first, second] = people(2);
    open(
      `${FULL}?sort=name`,
      hub(undefined, () => ({ ...RUNNER_USAGE, people: [second, first] })),
    );
    await waitFor(() => expect(screen.getAllByTestId('monitoring.runners.row')).toHaveLength(2));
    expect(screen.getAllByTestId('monitoring.runners.row').map((row) => row.dataset.user)).toEqual([
      second!.user_id,
      first!.user_id,
    ]);
  });

  it('leads back to the default range without a query, shows loading, failure and an empty answer', async () => {
    const later = deferred();
    let answer: () => unknown = () => later.promise;
    const t = open(
      FULL,
      hub(undefined, () => answer()),
    );
    expect(await screen.findByTestId('monitoring.runners.loading')).toBeInTheDocument();
    expect(screen.getByTestId('monitoring.runners.page.back')).toHaveAttribute('href', `${MONITORING}?runners=1`);
    await act(async () => later.reject(new HubError('forbidden', 403)));
    expect(await screen.findByTestId('monitoring.runners.failed')).toHaveAttribute('data-code', 'forbidden');
    answer = () => ({
      ...RUNNER_USAGE,
      people: [],
      total: { people: 0, core_seconds: null, measured_seconds: 0, sessions: 0, workvms: 0, mean_cores: null },
    });
    fireEvent.click(screen.getByTestId('monitoring.runners.reload'));
    expect(await screen.findByTestId('monitoring.runners.empty')).toBeInTheDocument();
    expect(t.reads('runner-usage')).toHaveLength(2);
  });

  it('says a failed re-read above the kept rows with its reason and "Reload"', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let fail = false;
    const t = open(
      FULL,
      hub(undefined, () => {
        if (fail) throw new HubError('unavailable', 503);
        return RUNNER_USAGE;
      }),
    );
    await waitFor(() => expect(screen.getAllByTestId('monitoring.runners.row')).toHaveLength(2));
    expect(screen.queryByTestId('monitoring.runners.failed')).toBeNull();
    fail = true;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    const error = await screen.findByTestId('monitoring.runners.failed');
    expect(error).toHaveAttribute('data-code', 'unavailable');
    expect(error.textContent).toMatch(/^The use of the runner capacity could not be read: \S.* Reload$/);
    // the rows of the last answer stay, below the failure
    expect(screen.getAllByTestId('monitoring.runners.row')).toHaveLength(2);
    expect(screen.queryByTestId('monitoring.runners.loading')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('monitoring.runners.reload'));
    await waitFor(() => expect(screen.queryByTestId('monitoring.runners.failed')).toBeNull());
    expect(t.reads('runner-usage')).toHaveLength(3);
    expect(screen.getAllByTestId('monitoring.runners.row')).toHaveLength(2);
  });
});

describe('a failed re-read of the open charts', () => {
  it('names the failure above the kept chart and the kept list of people, each with "Reload"', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let fail = false;
    const refuse = (body: unknown) => () => {
      if (fail) throw new HubError('unavailable', 503);
      return body;
    };
    const t = open(`${MONITORING}?capacity=1&runners=1`, hub(refuse(CAPACITY), refuse(RUNNER_USAGE)));
    await screen.findByTestId('monitoring.chart');
    await screen.findByTestId('monitoring.runners.overview');
    fail = true;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    expect(await screen.findByTestId('monitoring.capacity.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(await screen.findByTestId('monitoring.runners.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('monitoring.chart')).toBeInTheDocument();
    expect(screen.getByTestId('monitoring.runners.overview')).toBeInTheDocument();
    fail = false;
    fireEvent.click(screen.getByTestId('monitoring.capacity.reload'));
    fireEvent.click(screen.getByTestId('monitoring.runners.reload'));
    await waitFor(() => expect(screen.queryByTestId('monitoring.capacity.failed')).toBeNull());
    await waitFor(() => expect(screen.queryByTestId('monitoring.runners.failed')).toBeNull());
    expect(t.reads('capacity')).toHaveLength(3);
    expect(t.reads('runner-usage')).toHaveLength(3);
  });
});
