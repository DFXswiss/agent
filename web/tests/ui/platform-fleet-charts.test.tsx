// U-WEB-ui-platform-fleet-charts (calm pages ADR-796): the charts of the platform overview and of one device's page
// (06-web.md section 7.6) - open at load on the overview (a C6 exception by the owner's order of 2026-12-26) and closed
// until asked for on the device's page (C6), read only once open, one range switch for the charts of a page (on the
// overview on the heading's line while open), two compact charts on the overview with the devices behind the free capacity in
// the data table of its chart,
// loading, "No data", a failed read with "Reload" and a step without a figure as a gap; and the one state of a device
// for every state and reason the hub sends, what is short behind a low capacity in words (EN, DE), an older hub's missing state and free capacity as "not known", and a runner below
// the minimum version on the device's page - in jsdom against the org world.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { pairKey } from '../../src/core/log/state';
import { VerifiedPlatformLog } from '../../src/core/log/platform';
import { STATES } from '../../src/core/platform/fleet-status';
import { setPlatform } from '../../src/core/store/slices/orgs';
import { setProfile } from '../../src/core/store/slices/me';
import {
  PlatformFleetAllScreen,
  PlatformFleetDeviceScreen,
  PlatformFleetScreen,
} from '../../src/ui/screens/platform-fleet/PlatformFleetScreen';
import { OVERVIEW_HEIGHT } from '../../src/ui/screens/platform-fleet/FleetCharts';
import { orgWorld, type OrgWorld } from '../core/org/world';
import { cutFleet, DEVICE, deviceJson, loadJson, statusJson } from '../core/platform/fleet-fixtures';
import { mount } from './org-world';

// uPlot draws in the browser specs; here it is replaced by the lines it is given
vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: {
    title: string;
    labels: readonly string[];
    data: { series: { values: (number | null)[] }[] };
    height?: number;
    legend?: boolean;
  }) => (
    <p
      data-testid="uplot"
      data-height={String(props.height ?? '')}
      data-legend={String(props.legend ?? '')}
      data-labels={JSON.stringify(props.labels)}
      data-values={JSON.stringify(props.data.series.map((line) => line.values))}
    >
      {props.title}
    </p>
  ),
}));

const at = [
  { path: '/platform/fleet', element: <PlatformFleetScreen /> },
  { path: '/platform/fleet/all', element: <PlatformFleetAllScreen /> },
  { path: '/platform/fleet/:device', element: <PlatformFleetDeviceScreen /> },
];

const GET = 'GET /v1/platform/fleet';
const SERIES = 'GET /v1/platform/fleet/series';
const DEVICE_SERIES = `GET /v1/platform/fleet/${DEVICE}/series`;
const FROM = '2026-12-01T09:00:00.000Z';
const TO = '2026-12-01T10:00:00.000Z';
const step = (minute: number) => `2026-12-01T09:${String(minute).padStart(2, '0')}:00.000Z`;

/** The hub's overview: one device of `extra`, with the summary of the states as the hub counts them. */
function fleetBody(
  devices: Record<string, unknown>[],
  states: unknown = { offline: 0, paused: 0, restricted: 0, online: 1 },
) {
  return {
    devices: devices.map((extra, index) =>
      deviceJson({ device_id: `01930014-0000-7000-8000-0000000003${String(index).padStart(2, '0')}`, ...extra }),
    ),
    vms: [],
    orgs: [],
    summary: { devices: devices.length, online: devices.length, paused: 0, vms: 0, memory_alarms: 0, states },
  };
}

async function adminWorld(body: () => unknown = () => fleetBody([{ device_id: DEVICE }])): Promise<OrgWorld> {
  const w = await orgWorld();
  const current = w.store.getState().orgs.platform!;
  const roles = new Map([[pairKey(w.me.id, 'operator'), 1]]);
  setPlatform(w.store, new VerifiedPlatformLog(current.entries, [...current.states, current.state.with({ roles })]));
  setProfile(w.store, { orgs: [{ org_id: w.org, default_wg: w.org, private: false }] });
  cutFleet(w.client);
  w.client.on(GET, body);
  return w;
}

const platformSeries = (points: unknown[]) => ({
  range: '24h',
  from: FROM,
  to: TO,
  step: 300,
  computed_through: TO,
  points,
});
/** One computed step of the platform's series (FLEET-STATE). */
const platformStep = (minute: number, figures: Record<string, unknown>) => ({
  ts: step(minute),
  computed: true,
  free_pct: null,
  devices: 0,
  measured: 0,
  cores: 0,
  core_hours: null,
  ...figures,
});

afterEach(() => {
  vi.useRealTimers();
});

describe('the charts of the platform overview', () => {
  it('stand open at load on the overview and closed on the page of one device (C6 exception of 2026-12-26)', async () => {
    const w = await adminWorld();
    w.client.on(SERIES, () => platformSeries([platformStep(0, { free_pct: 60, devices: 1, measured: 1 })]));
    w.client.on(DEVICE_SERIES, () => platformSeries([]));
    const { router } = mount(w, at, '/platform/fleet');
    // the overview: open without a click and without `?charts=1`, its series read at once
    const toggle = await screen.findByTestId('platform-fleet.charts.disclosure.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(router.state.location.search).not.toContain('charts=');
    await waitFor(() => expect(w.client.of(SERIES)).toHaveLength(1));
    expect(await screen.findByTestId('platform-fleet.charts')).toBeInTheDocument();
    // the page of one device: closed, its series unread
    await act(async () => {
      await router.navigate(`/platform/fleet/${DEVICE}`);
    });
    const device = await screen.findByTestId('platform-fleet.device.charts.disclosure.toggle');
    expect(device).toHaveAttribute('aria-expanded', 'false');
    expect(w.client.of(DEVICE_SERIES)).toHaveLength(0);
  });

  it('stand open at load, close on a click and stay closed by the address, then read the range of the switch', async () => {
    const w = await adminWorld();
    w.client.on(SERIES, () =>
      platformSeries([
        platformStep(0, { free_pct: 60, devices: 3, measured: 2, cores: 24, core_hours: 1.5 }),
        // a step without a figure: a gap, never a zero
        platformStep(5, { free_pct: null, devices: 2, measured: 0 }),
        // a step the hub's pass has not computed yet: gaps, also for its counts
        { ...platformStep(10, {}), computed: false },
      ]),
    );
    const { router } = mount(w, at, '/platform/fleet');
    await waitFor(() => expect(screen.getAllByTestId('platform-fleet.device')).toHaveLength(1));
    // open at load (the owner's order of 2026-12-26, a C6 exception): the charts read their range at once
    const toggle = screen.getByTestId('platform-fleet.charts.disclosure.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(toggle).toHaveTextContent('Capacity over time');
    await waitFor(() => expect(screen.getAllByTestId('uplot')).toHaveLength(2));
    expect(w.client.of(SERIES).at(-1)!.target).toBe('/v1/platform/fleet/series?range=24h');
    // the range switch stands on the line of the heading while the charts are open
    const heading = screen.getByRole('heading', { level: 2, name: 'Capacity over time' });
    expect(heading.parentElement).toContainElement(screen.getByTestId('platform-fleet.charts.range.24h'));
    // a person can close them: the choice stands in the address, so a reload or a link keeps them closed
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('platform-fleet.charts')).toBeNull();
    expect(screen.queryByTestId('platform-fleet.charts.range.24h')).toBeNull();
    await waitFor(() => expect(router.state.location.search).toContain('charts=0'));
    cleanup();
    const reads = w.client.of(SERIES).length;
    const again = mount(w, at, '/platform/fleet?charts=0');
    const closed = await screen.findByTestId('platform-fleet.charts.disclosure.toggle');
    expect(closed).toHaveAttribute('aria-expanded', 'false');
    expect(w.client.of(SERIES)).toHaveLength(reads);
    fireEvent.click(closed);
    await waitFor(() => expect(screen.getAllByTestId('uplot')).toHaveLength(2));
    const [load, work] = screen.getAllByTestId('uplot') as [HTMLElement, HTMLElement];
    expect(JSON.parse(load.dataset.values!)).toEqual([[60, null, null]]);
    expect(JSON.parse(load.dataset.labels!)).toEqual(['Free capacity of the platform']);
    expect(JSON.parse(work.dataset.values!)).toEqual([[1.5, null, null]]);
    expect(JSON.parse(work.dataset.labels!)).toEqual(['Core hours']);
    // two compact charts: lower than a chart of the monitoring page, so the overview stays as low as it can (C2; one
    // below the other it is an accepted exception on the desktop, ADR-3757 point 9)
    expect([load.dataset.height, work.dataset.height]).toEqual([String(OVERVIEW_HEIGHT), String(OVERVIEW_HEIGHT)]);
    // one line each, whose name repeats the title: no legend, and compact cards
    expect([load.dataset.legend, work.dataset.legend]).toEqual(['false', 'false']);
    const charts = screen.getAllByTestId('monitoring.chart');
    expect(charts.map((chart) => chart.dataset.chart)).toEqual(['platform-fleet-load', 'platform-fleet-work']);
    // below 861 px (`md`) less room above and below, so the overview with the drawings across its cards keeps the height
    // of C2 (ADR-3670)
    for (const chart of charts) expect(chart).toHaveClass('px-3', 'py-2', 'md:py-3', 'gap-1');
    // the devices behind the free capacity stand in its data table: a device without a figure is told, never hidden in the
    // line of the chart; newest step first
    fireEvent.click(within(charts[0]!).getByTestId('monitoring.chart.table-toggle'));
    const table = within(charts[0]!).getByTestId('monitoring.chart.table');
    expect(
      within(table)
        .getAllByRole('columnheader')
        .map((cell) => cell.textContent),
    ).toEqual(['Time', 'Free capacity of the platform', 'Reporting', 'With a figure']);
    expect(
      within(table)
        .getAllByTestId('monitoring.chart.table.row')
        .map((row) =>
          within(row)
            .getAllByTestId('monitoring.chart.table.column')
            .map((cell) => cell.textContent),
        ),
    ).toEqual([
      ['–', '–'],
      ['2', '0'],
      ['3', '2'],
    ]);
    // the work stands in core hours, a step without a figure as a dash
    fireEvent.click(within(charts[1]!).getByTestId('monitoring.chart.table-toggle'));
    const hours = within(charts[1]!)
      .getAllByTestId('monitoring.chart.table.row')
      .map((row) => within(row).getAllByRole('cell').at(-1)!.textContent);
    expect(hours).toEqual(['–', '–', '1.50 core hours']);
    // the range switch reads its range and keeps it in the address
    fireEvent.click(screen.getByTestId('platform-fleet.charts.range.7d'));
    await waitFor(() => expect(w.client.of(SERIES).at(-1)!.target).toBe('/v1/platform/fleet/series?range=7d'));
    expect(again.router.state.location.search).toContain('fleet_range=7d');
    expect(screen.getByTestId('platform-fleet.charts')).toHaveAttribute('data-range', '7d');
  });

  it('opens from the address and says "No data" before the hub\'s first pass', async () => {
    const w = await adminWorld();
    w.client.on(SERIES, (_body, target) =>
      target.includes('range=1h')
        ? { ...platformSeries([]), computed_through: null }
        : platformSeries([platformStep(0, { free_pct: 90, devices: 1, measured: 1, cores: 8, core_hours: 2 })]),
    );
    mount(w, at, '/platform/fleet?charts=1');
    await waitFor(() => expect(screen.getAllByTestId('uplot')).toHaveLength(2));
    expect(JSON.parse(screen.getAllByTestId('uplot')[1]!.dataset.values!)).toEqual([[2]]);
    fireEvent.click(screen.getByTestId('platform-fleet.charts.range.1h'));
    await waitFor(() => expect(screen.getAllByTestId('monitoring.chart.empty')).toHaveLength(2));
    expect(screen.queryByTestId('uplot')).toBeNull();
  });

  it('shows loading, then a failed read with its reason and "Reload", never a chart of its own', async () => {
    const w = await adminWorld();
    let answer: (value: unknown) => void = () => undefined;
    let reads = 0;
    w.client.on(SERIES, () => {
      reads += 1;
      if (reads === 1) return new Promise((resolve) => (answer = resolve));
      throw new HubError('unavailable', 503);
    });
    mount(w, at, '/platform/fleet?charts=1');
    expect(await screen.findByTestId('platform-fleet.charts.loading')).toHaveTextContent(/./);
    await act(async () => answer({ from: 'never' }));
    // a malformed answer is unavailable: the failure with "Reload", no chart
    const failed = await screen.findByTestId('platform-fleet.charts.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('monitoring.chart')).toBeNull();
    fireEvent.click(screen.getByTestId('platform-fleet.charts.reload'));
    await waitFor(() => expect(reads).toBe(2));
    expect(await screen.findByTestId('platform-fleet.charts.failed')).toHaveAttribute('data-code', 'unavailable');
  });
});

describe('the charts of one device', () => {
  it('read its own series once open: what is free of it, of its CPU, memory and disk, a missing figure a gap', async () => {
    const w = await adminWorld();
    w.client.on(DEVICE_SERIES, () =>
      platformSeries([
        {
          ts: step(0),
          computed: true,
          measurements: 12,
          figures: 12,
          free_cpu_pct: 90,
          free_memory_pct: 40,
          free_disk_pct: 70,
          free_pct: 40,
        },
        {
          ts: step(5),
          computed: true,
          measurements: 12,
          figures: 0,
          free_cpu_pct: null,
          free_memory_pct: 38,
          free_disk_pct: null,
          free_pct: null,
        },
      ]),
    );
    mount(w, at, `/platform/fleet/${DEVICE}`);
    const toggle = await screen.findByTestId('platform-fleet.device.charts.disclosure.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(w.client.of(DEVICE_SERIES)).toHaveLength(0);
    fireEvent.click(toggle);
    const chart = await screen.findByTestId('uplot');
    // four lines: the chart of the monitoring page's size, with its legend
    expect([chart.dataset.height, chart.dataset.legend]).toEqual(['', '']);
    expect(screen.getByTestId('monitoring.chart')).toHaveClass('p-4', 'gap-2');
    expect(w.client.of(DEVICE_SERIES).at(-1)!.target).toBe(`/v1/platform/fleet/${DEVICE}/series?range=24h`);
    // the legend names each line with a capital; the hint "Bound by memory" keeps the resource in lower case
    expect(JSON.parse(chart.dataset.labels!)).toEqual(['Free capacity', 'CPU free', 'Memory free', 'Disk free']);
    expect(screen.getByTestId('platform-fleet.device.load.hint')).toHaveTextContent(/^Bound by memory, measured /);
    expect(JSON.parse(chart.dataset.values!)).toEqual([
      [40, null],
      [90, null],
      [40, 38],
      [70, null],
    ]);
    // the data table writes the shares in percent, newest step first
    fireEvent.click(screen.getByTestId('monitoring.chart.table-toggle'));
    const shares = screen.getAllByTestId('monitoring.chart.table.row').map((row) =>
      within(row)
        .getAllByRole('cell')
        .slice(-4)
        .map((cell) => cell.textContent),
    );
    expect(shares).toEqual([
      ['–', '–', '38%', '–'],
      ['40%', '90%', '40%', '70%'],
    ]);
    fireEvent.click(screen.getByTestId('platform-fleet.device.charts.range.30d'));
    await waitFor(() =>
      expect(w.client.of(DEVICE_SERIES).at(-1)!.target).toBe(`/v1/platform/fleet/${DEVICE}/series?range=30d`),
    );
  });
});

describe('the one state of a device', () => {
  // the codes of `$defs/status_reason` of contracts/api/platform-fleet.response.json, one of a newer hub and
  // `start_failures`, which a hub before FLEET-STATE-STARTS sent
  const REASONS = [
    'offline',
    'paused',
    'capacity_low',
    'below_minimum_version',
    'not_active',
    'not_reachable',
    'a_reason_of_a_newer_hub',
    'start_failures',
  ];

  it('is exactly one label per row for every state with any of its reasons, the reasons in its hint', async () => {
    const LABEL = { offline: 'Offline', paused: 'Paused', restricted: 'Restricted', online: 'Online' } as const;
    for (const state of STATES) {
      cleanup();
      // eight devices of one state, each with another reason: all of them rows of the full list (the landing page
      // renders the first five)
      const devices = REASONS.map((code) => ({ status: statusJson(state, [code]) }));
      const counts = { offline: 0, paused: 0, restricted: 0, online: 0, [state]: REASONS.length };
      const w = await adminWorld(() => fleetBody(devices, counts));
      mount(w, at, '/platform/fleet/all');
      await waitFor(() => expect(screen.getAllByTestId('platform-fleet.device')).toHaveLength(REASONS.length));
      for (const row of screen.getAllByTestId('platform-fleet.device')) {
        const labels = within(row).getAllByTestId('platform-fleet.device.status.label');
        expect(labels).toHaveLength(1);
        expect(labels[0]).toHaveTextContent(new RegExp(`^${LABEL[state]}$`));
        // no second badge beside the state
        for (const gone of ['paused', 'online', 'capacity-low', 'outdated', 'starts-failing']) {
          expect(within(row).queryByTestId(`platform-fleet.device.${gone}`)).toBeNull();
        }
      }
      const cells = screen.getAllByTestId('platform-fleet.device.status');
      expect(cells.map((cell) => cell.dataset.reasons).sort()).toEqual([...REASONS].sort());
      // a reason this page does not know reads as one, never as its code: of a newer hub, and the failed starts an
      // older hub named, which are no reason of a state any more
      for (const code of ['a_reason_of_a_newer_hub', 'start_failures']) {
        const other = cells.find((cell) => cell.dataset.reasons === code)!;
        expect(within(other).getByTestId('platform-fleet.device.status.hint')).toHaveTextContent(/^: Another reason$/);
        expect(other).not.toHaveTextContent(code);
      }
      const offline = cells.find((cell) => cell.dataset.reasons === 'offline')!;
      expect(within(offline).getByTestId('platform-fleet.device.status.hint')).toHaveTextContent(
        /^: The device does not report to the hub$/,
      );
    }
  });

  it('names what is short behind a low capacity in the hint and on the page of the device, in English and German', async () => {
    // the hub's capacity reasons (CAPACITY-STATE) with the number of queued VMs, and an older hub that names none
    const low = {
      status: statusJson('restricted', ['capacity_low']),
      capacity_low: true,
      capacity_reasons: ['memory', 'promised', 'queued'],
      capacity: {
        vm_memory_budget_mib: 1,
        vm_memory_used_mib: 0,
        pool_ready: 0,
        cpus: 24,
        vms_queued: 3,
      },
    };
    for (const [locale, words, plain] of [
      [
        'en',
        'Capacity low: memory · All memory for VMs promised · VM starts queued: 3',
        'Little room left for new VMs',
      ],
      [
        'de',
        'Kapazität knapp: Arbeitsspeicher · Arbeitsspeicher für VMs ganz zugesagt · VM-Starts in der Warteschlange: 3',
        'Wenig Platz für neue VMs',
      ],
    ] as const) {
      cleanup();
      const w = await adminWorld(() =>
        fleetBody(
          [
            { device_id: DEVICE, ...low },
            { ...low, capacity_reasons: undefined },
          ],
          { offline: 0, paused: 0, restricted: 2, online: 0 },
        ),
      );
      const { router } = mount(w, at, '/platform/fleet', {}, locale);
      await waitFor(() => expect(screen.getAllByTestId('platform-fleet.device')).toHaveLength(2));
      const hints = screen.getAllByTestId('platform-fleet.device.status.hint').map((hint) => hint.textContent);
      expect(hints.sort()).toEqual([`: ${words}`, `: ${plain}`].sort());
      const titles = screen.getAllByTestId('platform-fleet.device.status').map((cell) => cell.title);
      expect(titles.sort()).toEqual([words, plain].sort());
      // the page of the device says the same in words
      await act(async () => {
        await router.navigate(`/platform/fleet/${DEVICE}`);
      });
      const reasons = await screen.findByTestId('platform-fleet.device.reasons');
      expect(
        within(reasons)
          .getAllByRole('listitem')
          .map((item) => item.textContent),
      ).toEqual([words]);
    }
  });

  it('names the device state behind its reasons, in English and German', async () => {
    const DECERTIFIED = '01930014-0000-7000-8000-000000000399';
    // one device waits for its certification, another was decertified (both `not_active`)
    const devices = [
      { status: statusJson('restricted', ['not_active']), state: 'pending_certification' },
      { device_id: DECERTIFIED, status: statusJson('offline', ['offline', 'not_active']), state: 'decertified' },
      // a device state the page does not know reads as one, never as its code
      { status: statusJson('restricted', ['not_active']), state: 'a_state_of_a_newer_hub' },
    ];
    for (const [locale, pending, decertified, other] of [
      [
        'en',
        'Its device state is not active: Waiting for certification',
        'Its device state is not active: Decertified',
        'Its device state is not active: Another state',
      ],
      [
        'de',
        'Sein Gerätezustand ist nicht aktiv: Wartet auf Zertifizierung',
        'Sein Gerätezustand ist nicht aktiv: Dezertifiziert',
        'Sein Gerätezustand ist nicht aktiv: Anderer Zustand',
      ],
    ] as const) {
      cleanup();
      const w = await adminWorld(() => fleetBody(devices, { offline: 1, paused: 0, restricted: 2, online: 0 }));
      const { router } = mount(w, at, '/platform/fleet', {}, locale);
      await waitFor(() => expect(screen.getAllByTestId('platform-fleet.device')).toHaveLength(3));
      // the hint of the one state, as its title and for a screen reader
      const titles = screen.getAllByTestId('platform-fleet.device.status').map((cell) => cell.title);
      expect(titles).toEqual([pending, expect.stringMatching(new RegExp(` · ${decertified}$`)), other]);
      expect(titles[1]).not.toContain(pending);
      expect(screen.getAllByTestId('platform-fleet.device.status.hint')[0]).toHaveTextContent(`: ${pending}`);
      // the page of the device says the same in words, one reason per line
      await act(async () => {
        await router.navigate(`/platform/fleet/${DECERTIFIED}`);
      });
      await waitFor(() =>
        expect(
          within(screen.getByTestId('platform-fleet.device.reasons'))
            .getAllByRole('listitem')
            .map((item) => item.textContent)
            .at(-1),
        ).toBe(decertified),
      );
    }
  });

  it('shows the starts that did not come up as a detail of the scheduling, never as a state, in English and German', async () => {
    // 08-monitoring.md section 1.2: failed starts are no host health. The hub takes the first device out of the
    // placement for 4 starts in its 30 minutes (rule E-78 point 6), counted 1 on the second, none on the third; each
    // is online, and none needs attention
    const failing = { count: 4, failing: true, threshold: 3, window_seconds: 1800 };
    const counted = { count: 1, failing: false, threshold: 3, window_seconds: 1800 };
    const none = { count: 0, failing: false, threshold: 3, window_seconds: 1800 };
    const devices = [
      { device_id: DEVICE, status: statusJson('online'), start_failures: failing },
      { status: statusJson('online'), start_failures: counted },
      { status: statusJson('online'), start_failures: none },
    ];
    for (const [locale, failingText, countedText] of [
      [
        'en',
        '4 starts did not come up in the last 30 minutes – new sessions go to another device while one can take them',
        '1 start did not come up in the last 30 minutes – it keeps getting new sessions below 3',
      ],
      [
        'de',
        '4 Starts kamen in den letzten 30 Minuten nicht zustande – neue Sessions gehen an ein anderes Gerät, solange eines sie übernehmen kann',
        '1 Start kam in den letzten 30 Minuten nicht zustande – unter 3 bekommt es weiter neue Sessions',
      ],
    ] as const) {
      cleanup();
      const w = await adminWorld(() => fleetBody(devices, { offline: 0, paused: 0, restricted: 0, online: 3 }));
      const { router } = mount(w, at, '/platform/fleet', {}, locale);
      await waitFor(() => expect(screen.getAllByTestId('platform-fleet.device')).toHaveLength(3));
      const rows = screen.getAllByTestId('platform-fleet.device');
      // the state stays online with no hint; the info beside the active work says it, only where the hub counted any
      for (const row of rows) {
        expect(within(row).getByTestId('platform-fleet.device.status')).toHaveAttribute('data-state', 'online');
        expect(within(row).queryByTestId('platform-fleet.device.status.hint')).toBeNull();
      }
      expect(within(rows[2]!).queryByTestId('platform-fleet.device.starts')).toBeNull();
      for (const [row, text, failed] of [
        [rows[0]!, failingText, 'true'],
        [rows[1]!, countedText, 'false'],
      ] as const) {
        const info = within(row).getByTestId('platform-fleet.device.starts');
        expect(info).toHaveAttribute('data-failing', failed);
        expect(within(row).getByTestId('platform-fleet.device.active')).toContainElement(info);
        const button = within(row).getByTestId('platform-fleet.device.starts.info');
        fireEvent.click(button);
        expect(screen.getByTestId('platform-fleet.device.starts.info.text')).toHaveTextContent(text);
        fireEvent.click(screen.getByTestId('platform-fleet.device.starts.info.close'));
      }
      // the page of the device: a value of its own beside the work in its further values, no reason of the state, and
      // those values not opened as attention: they stay closed until asked for, as for every calm device
      await act(async () => {
        await router.navigate(`/platform/fleet/${DEVICE}`);
      });
      const values = await screen.findByTestId('platform-fleet.device.values');
      // the attribute stands only where the section has its lock (`calm/Disclosure.tsx`); never 'true' here
      expect(values).not.toHaveAttribute('data-attention', 'true');
      // opened unless the choice of the first language keeps them open
      if (values.dataset.open !== 'true') fireEvent.click(screen.getByTestId('platform-fleet.device.values.toggle'));
      const detail = await screen.findByTestId('platform-fleet.device.starts.detail');
      expect(detail).toHaveTextContent(failingText);
      expect(screen.queryByTestId('platform-fleet.device.reasons')).toBeNull();
    }
  });

  it.each([
    ['en', 'None in the last 30 minutes'],
    ['de', 'Keine in den letzten 30 Minuten'],
  ] as const)('says on the page of a device that every start came up (%s)', async (locale, text) => {
    const none = { count: 0, failing: false, threshold: 3, window_seconds: 1800 };
    const devices = [{ device_id: DEVICE, status: statusJson('online'), start_failures: none }];
    const w = await adminWorld(() => fleetBody(devices, { offline: 0, paused: 0, restricted: 0, online: 1 }));
    mount(w, at, `/platform/fleet/${DEVICE}`, {}, locale);
    const values = await screen.findByTestId('platform-fleet.device.values');
    if (values.dataset.open !== 'true') fireEvent.click(screen.getByTestId('platform-fleet.device.values.toggle'));
    expect(await screen.findByTestId('platform-fleet.device.starts.detail')).toHaveTextContent(text);
  });

  it('says exactly one failing start and several starts that are not failing, in English and German', async () => {
    // Review 2 of #3523, point 5: the two texts the test above leaves out (`useStartsText`): the hub takes the first
    // device out of the placement for its one start (threshold 1), and counted five on the second below its threshold
    const one = { count: 1, failing: true, threshold: 1, window_seconds: 1800 };
    const several = { count: 5, failing: false, threshold: 6, window_seconds: 1800 };
    const second = '01930014-0000-7000-8000-000000000777';
    const devices = [
      { device_id: DEVICE, status: statusJson('online'), start_failures: one },
      { device_id: second, status: statusJson('online'), start_failures: several },
    ];
    for (const [locale, oneText, severalText] of [
      [
        'en',
        '1 start did not come up in the last 30 minutes – new sessions go to another device while one can take them',
        '5 starts did not come up in the last 30 minutes – it keeps getting new sessions below 6',
      ],
      [
        'de',
        '1 Start kam in den letzten 30 Minuten nicht zustande – neue Sessions gehen an ein anderes Gerät, solange eines sie übernehmen kann',
        '5 Starts kamen in den letzten 30 Minuten nicht zustande – unter 6 bekommt es weiter neue Sessions',
      ],
    ] as const) {
      cleanup();
      const w = await adminWorld(() => fleetBody(devices, { offline: 0, paused: 0, restricted: 0, online: 2 }));
      const { router } = mount(w, at, '/platform/fleet', {}, locale);
      await waitFor(() => expect(screen.getAllByTestId('platform-fleet.device')).toHaveLength(2));
      const rows = screen.getAllByTestId('platform-fleet.device');
      for (const [row, text, failed] of [
        [rows[0]!, oneText, 'true'],
        [rows[1]!, severalText, 'false'],
      ] as const) {
        expect(within(row).getByTestId('platform-fleet.device.starts')).toHaveAttribute('data-failing', failed);
        fireEvent.click(within(row).getByTestId('platform-fleet.device.starts.info'));
        expect(screen.getByTestId('platform-fleet.device.starts.info.text')).toHaveTextContent(text);
        fireEvent.click(screen.getByTestId('platform-fleet.device.starts.info.close'));
      }
      // the page of each device says the same as a value of its own
      for (const [device, text] of [
        [DEVICE, oneText],
        [second, severalText],
      ] as const) {
        await act(async () => {
          await router.navigate(`/platform/fleet/${device}`);
        });
        const values = await screen.findByTestId('platform-fleet.device.values');
        if (values.dataset.open !== 'true') fireEvent.click(screen.getByTestId('platform-fleet.device.values.toggle'));
        expect(await screen.findByTestId('platform-fleet.device.starts.detail')).toHaveTextContent(text);
      }
    }
  });

  it('counts the tiles from the hub and filters to exactly one of its four states', async () => {
    const w = await adminWorld(() =>
      fleetBody(
        [
          { status: statusJson('offline', ['offline']), load_use: null },
          { status: statusJson('paused', ['paused']) },
          { status: statusJson('restricted', ['below_minimum_version']) },
          { status: statusJson('online') },
        ],
        // the hub's counts over all its devices, more than it listed: the tiles show them, never a count of the rows
        { offline: 3, paused: 1, restricted: 2, online: 6 },
      ),
    );
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(screen.getAllByTestId('platform-fleet.device')).toHaveLength(4));
    expect(screen.getByTestId('platform-fleet.tile.offline')).toHaveTextContent(/^Offline3of 4 devices$/);
    expect(screen.getByTestId('platform-fleet.tile.restricted')).toHaveTextContent(/^Restricted2$/);
    expect(screen.getByTestId('platform-fleet.tile.online')).toHaveTextContent(/^Online6$/);
    const filter = screen.getByTestId('platform-fleet.filter.state');
    expect(
      within(filter)
        .getAllByRole('option')
        .map((option) => option.getAttribute('value')),
    ).toEqual(['', 'offline', 'paused', 'restricted', 'online']);
    for (const state of STATES) {
      fireEvent.change(filter, { target: { value: state } });
      await waitFor(() => {
        const shown = screen.getAllByTestId('platform-fleet.device.status').map((cell) => cell.dataset.state);
        expect(shown).toEqual([state]);
      });
    }
  });

  it('opens an older address of the full list (?online=) with the matching filter of the one state', async () => {
    const body = () =>
      fleetBody(
        [
          { status: statusJson('offline', ['offline']) },
          { status: statusJson('paused', ['paused']) },
          { status: statusJson('online') },
        ],
        { offline: 1, paused: 1, restricted: 0, online: 1 },
      );
    for (const state of ['online', 'offline', 'paused'] as const) {
      cleanup();
      const w = await adminWorld(body);
      const { router } = mount(w, at, `/platform/fleet/all?online=${state}`);
      await waitFor(() => expect(router.state.location.search).toBe(`?state=${state}`));
      await waitFor(() =>
        expect(screen.getAllByTestId('platform-fleet.device.status').map((cell) => cell.dataset.state)).toEqual([
          state,
        ]),
      );
    }
    // a word the old filter did not have only leaves the address
    cleanup();
    const w = await adminWorld(body);
    const { router } = mount(w, at, '/platform/fleet/all?online=limited');
    await waitFor(() => expect(router.state.location.search).toBe(''));
    await waitFor(() => expect(screen.getAllByTestId('platform-fleet.device')).toHaveLength(3));
  });

  it('reads "not known" and a dash from an older hub that sends no state, no free capacity and no counts', async () => {
    const w = await adminWorld(() => fleetBody([{ device_id: DEVICE, status: undefined, load_use: undefined }], null));
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(screen.getAllByTestId('platform-fleet.device')).toHaveLength(1));
    const row = screen.getByTestId('platform-fleet.device');
    expect(within(row).getByTestId('platform-fleet.device.status')).toHaveAttribute('data-state', 'unknown');
    expect(within(row).getByTestId('platform-fleet.device.status.label')).toHaveTextContent('Not known');
    expect(within(row).getByTestId('platform-fleet.device.load-use')).toHaveTextContent(/^–$/);
    for (const state of STATES) expect(screen.getByTestId(`platform-fleet.tile.${state}`)).toHaveTextContent('–');
  });

  it('names the binding resource and greys a figure that is not fresh', async () => {
    const w = await adminWorld(() =>
      fleetBody([{ device_id: DEVICE, load_use: loadJson(82, 'disk', { fresh: false }) }]),
    );
    mount(w, at, '/platform/fleet');
    const load = await screen.findByTestId('platform-fleet.device.load-use');
    expect(load).toHaveAttribute('data-binding', 'disk');
    expect(load).toHaveAttribute('data-free', '18');
    expect(load.title).toMatch(/^Bound by disk, measured /);
    expect(within(load).getByTestId('platform-fleet.load.value')).toHaveAttribute('data-stale', 'true');
  });
});

describe("a device's runner below the minimum version", () => {
  it('is a reason of its state on the overview and stands in words on its page', async () => {
    const w = await adminWorld(() =>
      fleetBody([
        {
          device_id: DEVICE,
          status: statusJson('restricted', ['below_minimum_version']),
          runner_version: { state: 'below_minimum_version', running: 4, expected: 5 },
        },
      ]),
    );
    mount(w, at, `/platform/fleet/${DEVICE}`);
    const reasons = await screen.findByTestId('platform-fleet.device.reasons');
    expect(
      within(reasons)
        .getAllByRole('listitem')
        .map((item) => item.dataset.code),
    ).toEqual(['below_minimum_version']);
    const toggle = screen.getByTestId('platform-fleet.device.values.toggle');
    if (toggle.getAttribute('aria-expanded') === 'false') fireEvent.click(toggle);
    expect(screen.getByTestId('platform-fleet.device.outdated')).toHaveTextContent(
      'Runs 4, below the minimum version 5',
    );
  });

  it('is told without a running version the hub does not know, and a current one with its two numbers', async () => {
    const page = async (runner: Record<string, unknown>) => {
      const w = await adminWorld(() => fleetBody([{ device_id: DEVICE, runner_version: runner }]));
      mount(w, at, `/platform/fleet/${DEVICE}`);
      const toggle = await screen.findByTestId('platform-fleet.device.values.toggle');
      if (toggle.getAttribute('aria-expanded') === 'false') fireEvent.click(toggle);
      return screen.getByTestId('platform-fleet.device.runner-version');
    };
    await page({ state: 'below_minimum_version', running: null, expected: 5 });
    const outdated = screen.getByTestId('platform-fleet.device.outdated');
    expect(outdated).toHaveTextContent(/^Runner version not known, minimum version 5$/);
    expect(outdated).toHaveAttribute('data-running', '');
    cleanup();
    expect(await page({ state: 'ok', running: 6, expected: 5 })).toHaveTextContent('Runs 6, minimum version 5');
    expect(screen.queryByTestId('platform-fleet.device.outdated')).toBeNull();
  });
});
