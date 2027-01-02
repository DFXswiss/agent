// U-WEB-ui-platform-fleet (screen; calm pages ADR-796): the routes only for verified platform admins (loading, not
// available), the category "Platform" of the main navigation only for them (ADR-765); the landing page with the four
// state figures and one row per device (name with its model, exactly one state with its reasons as the hint, its
// free capacity with one bar, active work, VMs), filtered and ordered by the hub, which gives it ten devices and no VM; every
// device on its full list with search, order and filters; one device on its page with its state, free capacity and resources,
// its values and the first VMs of its groups, which are closed unless they need attention, filtered by state; states in
// words, names only where the admin decrypts them ("Private – <name>" for a known member's private org, else what the
// thing is in words with the copy control of its ID – no ID is ever on the page), shares only between values that fit
// together, the live reads every 15 s and a failed read without its code in the sentence – in jsdom against the org
// world.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import figures from '../../../contracts/fixtures/api/platform-fleet.response/valid/figures.json';
import { Prefs } from '../../src/core/account/prefs';
import { deviceSection, prefsCollapseLocks } from '../../src/core/calm/collapse';
import { createI18n } from '../../src/core/i18n';
import { VerifiedPlatformLog } from '../../src/core/log/platform';
import { pairKey } from '../../src/core/log/state';
import { applyFrame } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import { VM_STATES } from '../../src/core/platform/fleet-view';
import { putEvents } from '../../src/core/store/slices/events';
import { orgEntry, setPlatform } from '../../src/core/store/slices/orgs';
import { setProfile } from '../../src/core/store/slices/me';
import { setActiveOrg } from '../../src/core/store/slices/session';
import {
  LANDING_ROWS,
  PlatformFleetAllScreen,
  PlatformFleetDeviceScreen,
  PlatformFleetScreen,
  PlatformFleetOrgsScreen,
  PlatformFleetVmsScreen,
  POLL_MS,
  VM_FIRST,
} from '../../src/ui/screens/platform-fleet/PlatformFleetScreen';
import { routes } from '../../src/ui/screens/platform-fleet/routes';
import {
  BUILDING_READS,
  buildingWait,
  OUTDATED_READS,
  OUTDATED_RETRY_MS,
  REBUILT_MS,
} from '../../src/ui/screens/platform-fleet/useFleet';
import { Nav } from '../../src/ui/shell/Nav';
import { orgWorld as bareWorld, type OrgWorld } from '../core/org/world';
import type { PlatformConfig } from '../../src/core/config/check';
import { setConfig } from '../../src/core/store/slices/config';
import {
  cutFleet,
  DEVICE,
  deviceJson,
  freeJson,
  loadJson,
  NO_GROUPS,
  retiredJson,
  sample,
  statusJson,
  vmJson,
} from '../core/platform/fleet-fixtures';
import { infoTexts } from './explained';
import { choices, choose } from './lists/choose';
import { mount, names } from './org-world';
import { readOn } from './reach';

const at = [
  {
    path: '/platform/fleet',
    element: (
      <>
        <Nav />
        <PlatformFleetScreen />
      </>
    ),
  },
  { path: '/platform/fleet/all', element: <PlatformFleetAllScreen /> },
  { path: '/platform/fleet/:device', element: <PlatformFleetDeviceScreen /> },
  { path: '/platform/fleet/:device/vms', element: <PlatformFleetVmsScreen /> },
  { path: '/platform/fleet/:device/orgs', element: <PlatformFleetOrgsScreen /> },
];

const GIB = 2 ** 30;
const PRIVATE = '01930001-0000-7000-8000-000000000002';
const TEAM = '01930001-0000-7000-8000-000000000003';
const OWNER = '01930003-0000-7000-8000-000000000001';
const OTHER_DEVICE = '01930014-0000-7000-8000-000000000015';
const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-/;
const GET = 'GET /v1/platform/fleet';
const SERIES = 'GET /v1/platform/fleet/series';

/** The org world of these suites. The charts of the overview stand open at load (06-web.md section 7.6), so every
 *  overview also reads the platform's series: the world answers it as the hub does before its first pass (no step
 *  computed yet), and a failed or missing series never stands in for what a test says about the devices. The charts
 *  themselves are tested in platform-fleet-charts.test.tsx. A test names one whole overview, and each page is answered
 *  the part of it that it asks for, as the hub cuts it (`cutFleet`). */
async function orgWorld(options?: Parameters<typeof bareWorld>[0]): Promise<OrgWorld> {
  const w = await bareWorld(options);
  cutFleet(w.client);
  w.client.on(SERIES, () => ({
    range: '24h',
    from: '2026-12-25T12:00:00.000Z',
    to: '2026-12-26T12:00:00.000Z',
    step: 300,
    computed_through: null,
    points: [],
  }));
  return w;
}

/** Grants a platform role to the world's user in the browser's verified platform log. */
function role(w: OrgWorld, granted: string) {
  const current = w.store.getState().orgs.platform!;
  const roles = new Map([[pairKey(w.me.id, granted), 1]]);
  setPlatform(w.store, new VerifiedPlatformLog(current.entries, [...current.states, current.state.with({ roles })]));
}

/** The verified name of the world's org (`org.profile`), as the pulled profiles give it. */
function orgProfile(w: OrgWorld, name: string) {
  putEvents(w.store, w.org, [
    {
      org: w.org,
      scopeId: w.org,
      scopeSeq: 100,
      receivedAt: null,
      event: {},
      status: 'verified' as const,
      code: null,
      header: { kind: 'org.profile', ref: '', author: w.me.id, wg: '', id: 'org-name' },
      body: { name },
    },
  ]);
}

const EMPTY_SUMMARY = { devices: 0, online: 0, vms: 0, memory_alarms: 0 };

/** A platform operator closed the device for new sessions (the operator's ID is never shown). */
const PAUSE = { at: '2026-12-16T08:00:00.000Z', by: OWNER, reason: 'firmware update' };

function fleetBody(w: OrgWorld, extra: Record<string, unknown> = {}) {
  return {
    devices: [
      deviceJson({
        org_ids: [w.org, PRIVATE, TEAM],
        org_ids_truncated: true,
        // the hub's counts of the device's VMs per group, and the work they carry now
        group_counts: { agent: 2, pool: 1, work: 1, ci: 0, stopped: 0, broken: 1 },
        active: { sessions: 3, vms: 2 },
      }),
      deviceJson({
        device_id: OTHER_DEVICE,
        kind: 'org',
        state: 'pending_certification',
        owner_org: PRIVATE,
        org_ids: [],
        online: false,
        last_seen_at: null,
        capacity_low: true,
        capacity_reasons: ['unreported'],
        name_hint: undefined,
        latest: null,
        stale: true,
        cpu_share: null,
        active: { sessions: 0, vms: 0 },
        pause: PAUSE,
        // its one state: offline wins over the pause, the certification and the low capacity, which are its reasons
        status: statusJson('offline', ['offline', { code: 'paused', since: PAUSE.at }, 'not_active', 'capacity_low']),
        load_use: null,
      }),
    ],
    vms: [
      vmJson('vm-00000001', {
        org_id: w.org,
        wg_id: w.org,
        // the case of 2026-12-01: the host shows the VM full, inside 1.0 of 7.7 GiB are available, some pressure
        // the hub gives no share of values that do not fit together (the footprint above the RAM)
        memory_share: null,
        latest: {
          ...sample(new Date().toISOString(), { mem_used_bytes: 8.2 * GIB, mem_limit_bytes: 8 * GIB, mem_share: null }),
          guest_mem_total_bytes: 8 * GIB,
          guest_mem_available_bytes: GIB,
          guest_mem_available_share: 0.125,
          mem_reserve_bytes: 820 * 2 ** 20,
          swap_total_bytes: 0,
          mem_psi_some_avg10: 0.42,
          mem_psi_some_avg60: 0.13,
          mem_psi_full_avg10: 0,
          mem_psi_full_avg60: 0,
          oom_kills: 0,
          mem_state: 'tight',
          mem_alarms: ['pressure'],
        },
      }),
      vmJson('vm-00000002', {
        kind: 'pool',
        state: 'pool',
        org_id: null,
        wg_id: null,
        sessions: 0,
        latest: null,
        group: 'pool',
      }),
      vmJson('wvm-00000003', {
        kind: 'work',
        org_id: PRIVATE,
        wg_id: TEAM,
        sessions: null,
        session_id: OWNER,
        group: 'work',
      }),
      vmJson('vm-00000005', { state: 'stopped', broken: true, org_id: TEAM, wg_id: TEAM, group: 'broken' }),
      vmJson('vm-00000006', {
        size: { cpus: null, memory_bytes: 4 * GIB, disk_bytes: null },
        memory_share: 0.25, // the hub's share of 1 of 4 GiB
        latest: sample(new Date().toISOString(), { mem_used_bytes: GIB }),
      }),
    ],
    orgs: [
      { org_id: w.org, private: false, owner_id: null },
      { org_id: PRIVATE, private: true, owner_id: OWNER },
      { org_id: TEAM, private: false, owner_id: null },
    ],
    // the hub's counts of the whole platform, before any cap: the inventory apart from the active work
    summary: {
      devices: 2,
      online: 1,
      paused: 1,
      vms: 5,
      memory_alarms: 1,
      active_vms: 2,
      active_sessions: 3,
      states: { offline: 1, paused: 0, restricted: 0, online: 1 },
    },
    ...extra,
  };
}

/** An admin's world with the names it decrypts and the overview of `fleetBody`. */
async function adminWorld(): Promise<OrgWorld> {
  const w = await orgWorld();
  role(w, 'operator');
  setProfile(w.store, { orgs: [{ org_id: w.org, default_wg: w.org, private: false }] });
  names(w, { [OWNER]: 'Grace Hopper' }, { [w.org]: 'Research' });
  orgProfile(w, 'DFX');
  w.client.on(GET, () => fleetBody(w));
  return w;
}

const tile = (name: string) => screen.getByTestId(`platform-fleet.tile.${name}`);
/** The chevron of the values of a device (a collapsible section). */
const valuesToggle = () => screen.getByTestId('platform-fleet.device.values.toggle');
/** Opens the values of the device unless they are open: a calm host keeps them closed (#1526), a VM's alarm or a VM
 *  set aside does not open them (08-monitoring.md section 1.2). */
const openDeviceValues = () => {
  if (valuesToggle().getAttribute('aria-expanded') === 'false') fireEvent.click(valuesToggle());
};
const devices = () => screen.getAllByTestId('platform-fleet.device');
const group = (name: string) =>
  screen.getAllByTestId('platform-fleet.group').find((node) => node.dataset.group === name)!;
const openGroup = (name: string) => fireEvent.click(within(group(name)).getByTestId('platform-fleet.group.vms.toggle'));
/** Opens the values of a VM (size, CPU, memory, organization, …), which are a detail of its row. */
const openValues = (vm: HTMLElement) => fireEvent.click(within(vm).getByTestId('platform-fleet.vm.details.toggle'));
/** The query of the newest read of the overview. */
const asked = (w: OrgWorld) =>
  Object.fromEntries(new URL(w.client.of(GET).at(-1)!.target, 'https://hub.invalid').searchParams);
const address = (router: ReturnType<typeof mount>['router']) =>
  `${router.state.location.pathname}${router.state.location.search}${router.state.location.hash}`;

afterEach(() => {
  vi.useRealTimers();
});

describe('platform overview: the gate', () => {
  it('waits for the platform log and is not available without an admin role, on every page', async () => {
    const none = await orgWorld({ noPlatform: true });
    none.context.refreshLog.mockRejectedValueOnce(new Error('offline'));
    mount(none, at, '/platform/fleet');
    expect(screen.getByTestId('platform-fleet.loading')).toBeVisible();
    expect(none.context.refreshLog).not.toHaveBeenCalled();
    act(() => setActiveOrg(none.store, none.org));
    await waitFor(() => expect(none.context.refreshLog).toHaveBeenCalledWith(none.org));
    expect(screen.queryByTestId('shell.nav.platform')).toBeNull();
    const one = `/platform/fleet/${DEVICE}`;
    for (const path of ['/platform/fleet', '/platform/fleet/all', one, `${one}/vms`, `${one}/orgs`]) {
      const w = await orgWorld();
      role(w, 'support');
      const view = mount(w, at, path);
      expect(screen.getAllByTestId('platform-fleet.forbidden').at(-1)).toBeVisible();
      // neither an admin nor an inviter: no category "Platform" in the main navigation
      expect(screen.queryByTestId('shell.nav.platform')).toBeNull();
      expect(w.client.of(GET)).toHaveLength(0);
      expect(view.router.state.location.pathname).toBe(path);
    }
    const waiting = await orgWorld({ noPlatform: true });
    mount(waiting, at, '/platform/fleet/all');
    expect(screen.getAllByTestId('platform-fleet.loading').length).toBeGreaterThan(0);
  });
});

describe('platform overview: the landing page', () => {
  it('opens with the figures and one row per device, its state in words, without any ID', async () => {
    const w = await adminWorld();
    mount(w, at, '/platform/fleet');
    // the category "Platform" of the main navigation leads an admin to its first page and is current on it (ADR-765)
    const platform = screen.getByTestId('shell.nav.platform');
    expect(platform).toHaveAttribute('href', '/platform/fleet');
    expect(platform).toHaveAttribute('aria-current', 'page');
    expect(platform).toHaveTextContent('Platform');
    await waitFor(() => expect(devices()).toHaveLength(2));
    expect(screen.getByTestId('platform-fleet.live')).toHaveTextContent('every 15 s');
    // the summary first: the hub's counts of devices and VMs; its count of VMs with a memory alarm (1 here) is VM
    // monitoring and no figure of this device list (08-monitoring.md section 1.2)
    // the four states of the hub, adding up to its devices, which stand once below the first of them
    expect(tile('offline')).toHaveTextContent(/^Offline1of 2 devices$/);
    expect(within(tile('offline')).getByText('1')).toHaveAttribute('data-tone', 'bad');
    expect(tile('paused')).toHaveTextContent(/^Paused0$/);
    expect(within(tile('paused')).getByText('0')).toHaveAttribute('data-tone', 'neutral');
    expect(tile('restricted')).toHaveTextContent(/^Restricted0$/);
    expect(tile('online')).toHaveTextContent(/^Online1$/);
    expect(within(tile('online')).getByText('1')).toHaveAttribute('data-tone', 'neutral');
    // the work the devices carry now, apart from the inventory of every VM
    expect(tile('active')).toHaveTextContent(/^Active sessions32 active VMs$/);
    expect(screen.getByTestId('platform-fleet.tile.active.hint')).toHaveTextContent(/^2 active VMs$/);
    // what the total also counts stands behind the (i) of the page
    expect(tile('vms')).toHaveTextContent(/^VMs in total5$/);
    expect(tile('vms').children).toHaveLength(2);
    expect(infoTexts('platform-fleet.info').at(-1)).toMatch(/also counts reserve, stopped and set-aside VMs\.$/);
    // a tile's hint takes a line of its own across the tile below `md`, so the label keeps its track (label, figure and
    // hint are the tile's three grid items); below the figure from `md` on
    const hint = screen.getByTestId('platform-fleet.tile.active.hint');
    expect(hint.parentElement).toBe(tile('active'));
    expect(tile('active').children).toHaveLength(3);
    expect(hint).toHaveClass('col-span-2', 'md:col-span-1');
    // from `lg` every tile in one row, one column per tile the hub sends (#2269); below it they wrap
    const row = tile('offline').parentElement!;
    expect(row.parentElement).toBe(screen.getByTestId('platform-fleet.tiles'));
    expect(row).toHaveClass('grid', 'lg:grid-flow-col', 'lg:grid-cols-none', 'lg:auto-cols-fr');
    // the filters stand inside the card of the devices they filter, no card of their own (#2269)
    expect(screen.getByTestId('platform-fleet.filters').closest('section')).toBe(
      screen.getByTestId('platform-fleet.devices.section'),
    );
    // six figures of the hub (C14): the four states, the work and the inventory; no tile of low capacity, of test VMs
    // or of "VMs that need attention"
    expect(
      within(screen.getByTestId('platform-fleet.tiles'))
        .getAllByTestId(/^platform-fleet\.tile\.[a-z]+$/)
        .map((item) => item.dataset.testid),
    ).toEqual([
      'platform-fleet.tile.offline',
      'platform-fleet.tile.paused',
      'platform-fleet.tile.restricted',
      'platform-fleet.tile.online',
      'platform-fleet.tile.active',
      'platform-fleet.tile.vms',
    ]);
    expect(screen.queryByTestId('platform-fleet.tile.attention')).toBeNull();
    // a healthy host with an alarming guest: no banner, no sentence about VM alarms on the device list
    expect(screen.queryByTestId('platform-fleet.memory-warning')).toBeNull();
    expect(screen.getByTestId('platform-fleet.screen').textContent).not.toMatch(/need attention|memory pressure/);
    const table = screen.getByRole('table', { name: 'Devices of the platform' });
    // the name, one state, the free capacity, the last contact, the work and the inventory: no column of RAM, CPU, disk,
    // cores, installed sizes or a notice
    const headers = within(table).getAllByRole('columnheader');
    expect(headers.map((header) => header.dataset.column)).toEqual([
      'name',
      'state',
      'load',
      'seen',
      'active',
      'vms',
      'menu',
    ]);
    expect(headers.map((header) => header.textContent)).toEqual([
      'Device',
      'State',
      'Free capacity',
      'Last seen',
      'Active work',
      'All VMs',
      'Actions',
    ]);
    expect(within(table).queryByRole('columnheader', { name: /RAM|CPU|Disk|memory|cores|Notice|Capacity/ })).toBeNull();
    // the head of the free capacity says in one sentence behind its i symbol what the figure is (C15)
    const loadInfo = within(headers[2]!).getByTestId('platform-fleet.col.load.info');
    expect(loadInfo).toHaveAccessibleName('About “Free capacity”');
    fireEvent.click(loadInfo);
    expect(screen.getByTestId('platform-fleet.col.load.info.text')).toHaveTextContent(
      'The free share of the device, by the resource it has least of left: CPU, memory or disk.',
    );
    fireEvent.click(screen.getByTestId('platform-fleet.col.load.info.close'));
    // the list names where its values come from
    expect(infoTexts('platform-fleet.devices.info')).toEqual([
      expect.stringMatching(/^Each row is a physical host with its one state and its free capacity/),
    ]);
    // at a phone's width the table has no head row and so no (i) of that column (`hidden` below `md`): the (i)
    // beside the devices' heading says the same sentence there, and only there (`md:hidden`; Review 2 of #3035)
    expect(table.querySelector('thead')).toHaveClass('hidden', 'md:table-header-group');
    fireEvent.click(screen.getByTestId('platform-fleet.devices.info'));
    const phone = within(screen.getByTestId('platform-fleet.devices.info.text')).getByTestId(
      'platform-fleet.devices.info.load',
    );
    expect(phone).toHaveTextContent(
      /^The free share of the device, by the resource it has least of left: CPU, memory or disk\.$/,
    );
    expect(phone).toHaveClass('md:hidden');
    expect(phone).not.toHaveClass('hidden');
    fireEvent.click(screen.getByTestId('platform-fleet.devices.info.close'));
    const [studio, other] = devices() as [HTMLElement, HTMLElement];
    const link = within(studio).getByTestId('platform-fleet.device.link');
    expect(link).toHaveTextContent(/^Mac Studio M5 Ultra$/);
    expect(link).toHaveAttribute('href', `/platform/fleet/${DEVICE}`);
    // the name is plain (no underline, no copy control beside it); "Copy ID" is an item of the row menu
    expect(link).not.toHaveClass('underline');
    expect(within(studio).queryByRole('button', { name: 'Copy the ID of Mac Studio M5 Ultra' })).toBeNull();
    fireEvent.click(within(studio).getByTestId('platform-fleet.device.menu.more'));
    expect(within(studio).getByTestId('platform-fleet.device.copy-id')).toHaveTextContent('Copy ID');
    fireEvent.click(within(studio).getByTestId('platform-fleet.device.menu.more'));
    // exactly one state label, the hub's, with no reason as its hint while nothing limits the device
    expect(within(studio).getAllByTestId('platform-fleet.device.status.label')).toHaveLength(1);
    expect(within(studio).getByTestId('platform-fleet.device.status.label')).toHaveTextContent(/^Online$/);
    expect(within(studio).getByTestId('platform-fleet.device.status.label')).toHaveAttribute('data-tone', 'good');
    expect(within(studio).queryByTestId('platform-fleet.device.status.hint')).toBeNull();
    expect(studio).toHaveAttribute('data-state', 'online');
    // the name is the hardware name itself: no model below it
    expect(within(studio).queryByTestId('platform-fleet.device.model')).toBeNull();
    // the free capacity: the hub's free percentage with one bar, the resource that binds in its hint
    const load = within(studio).getByTestId('platform-fleet.device.load-use');
    expect(load).toHaveAttribute('data-free', '25');
    expect(load).toHaveAttribute('data-binding', 'memory');
    expect(load).toHaveAttribute('title', expect.stringMatching(/^Bound by memory, measured /));
    expect(within(load).getByTestId('platform-fleet.device.load-use.bar')).toHaveAccessibleName(
      'Free capacity of Mac Studio M5 Ultra: 25% free',
    );
    expect(within(load).getAllByRole('img')).toHaveLength(1);
    // its active work apart from its inventory, which keeps every group the hub counts
    expect(within(studio).getByTestId('platform-fleet.device.active')).toHaveTextContent(/^3 sessions2 active VMs$/);
    expect(within(studio).getByTestId('platform-fleet.device.vms')).toHaveAttribute('data-total', '5');
    // a phone's row has no head: the number says what it counts below `md`
    const vmsWord = within(studio).getByTestId('platform-fleet.device.vms.word');
    expect(vmsWord).toHaveTextContent(/^VMs$/);
    expect(vmsWord).toHaveClass('md:hidden');
    expect(within(studio).getByTestId('platform-fleet.device.vms.groups')).toHaveTextContent(
      /^2 agent VMs · 1 reserve VM · 1 work VM · 1 set aside$/,
    );
    // its hardware name is no other listed device's: no number
    expect(within(studio).getByTestId('platform-fleet.device.link')).toHaveAttribute('data-source', 'hint');
    expect(within(studio).getByTestId('platform-fleet.device.link')).not.toHaveAttribute('data-number');
    // the VM set aside is VM inventory in the neutral words of the groups above, no notice of the host: the row of a
    // healthy host has no notice at all
    expect(within(studio).queryByTestId('platform-fleet.device.broken')).toBeNull();
    expect(within(studio).queryByTestId('platform-fleet.device.warnings')).toBeNull();
    expect(within(studio).getByTestId('platform-fleet.device.vms.groups')).toHaveClass('text-gray-600');
    expect(within(studio).queryByTestId('platform-fleet.device.cpu')).toBeNull();
    // the second device: no name the admin reads (its number among the unnamed devices tells it apart, never its ID);
    // offline is its one state, and the pause, the certification and the low capacity are the reasons in its hint
    const unnamed = within(other).getByTestId('platform-fleet.device.link');
    expect(unnamed).toHaveTextContent(/^Device without a readable name · no. 1$/);
    expect(unnamed).toHaveAttribute('data-source', 'none');
    expect(unnamed).toHaveAttribute('data-number', '1');
    expect(
      within(other).getByRole('button', { name: /Actions for Device without a readable name · no. 1/ }),
    ).toBeVisible();
    expect(within(other).getAllByTestId('platform-fleet.device.status.label')).toHaveLength(1);
    expect(within(other).getByTestId('platform-fleet.device.status.label')).toHaveTextContent(/^Offline$/);
    expect(within(other).getByTestId('platform-fleet.device.status.label')).toHaveAttribute('data-tone', 'bad');
    expect(other).toHaveAttribute('data-state', 'offline');
    const status = within(other).getByTestId('platform-fleet.device.status');
    expect(status).toHaveAttribute('data-reasons', 'offline paused not_active capacity_low');
    expect(status).toHaveAttribute(
      'title',
      expect.stringMatching(
        /^The device does not report to the hub · Paused for new sessions, since .+ · Its device state is not active: Waiting for certification · Free memory not reported$/,
      ),
    );
    expect(within(other).getByTestId('platform-fleet.device.status.hint')).toHaveTextContent(
      /^: The device does not report to the hub · Paused/,
    );
    // no second label: no paused, certification, outdated or capacity badge beside the state
    for (const gone of ['paused', 'state', 'online', 'capacity-low', 'outdated', 'starts-failing']) {
      expect(within(other).queryByTestId(`platform-fleet.device.${gone}`)).toBeNull();
    }
    expect(within(other).getByTestId('platform-fleet.device.active')).toHaveTextContent(/^0 sessions0 active VMs$/);
    // no figure of the free capacity from the hub: a dash
    expect(within(other).getByTestId('platform-fleet.device.load-use')).toHaveTextContent(/^–$/);
    expect(within(other).queryByTestId('platform-fleet.device.broken')).toBeNull();
    // no VM, no group and no ID on the landing page
    expect(screen.queryByTestId('platform-fleet.vm')).toBeNull();
    expect(screen.queryByTestId('platform-fleet.group')).toBeNull();
    expect(screen.getByTestId('platform-fleet.screen').textContent).not.toMatch(UUID);
    // two devices, both on the page: no "Show all", but the plain way to the full list with its filter "needs
    // attention" and its orders by hardware (Review 2 of #3035), which takes the chosen filters along as well
    expect(screen.queryByTestId('platform-fleet.show-all')).toBeNull();
    const full = screen.getByTestId('platform-fleet.full-list');
    expect(full).toHaveTextContent(/^Open the full list$/);
    expect(full).toHaveAttribute('href', '/platform/fleet/all');
    fireEvent.change(screen.getByTestId('platform-fleet.filter.state'), { target: { value: 'offline' } });
    expect(screen.getByTestId('platform-fleet.full-list')).toHaveAttribute('href', '/platform/fleet/all?state=offline');
    fireEvent.change(screen.getByTestId('platform-fleet.filter.state'), { target: { value: '' } });
    // no task, no title, no text of another org is read: the only hub reads are the overview and the own org's names
    const reads = w.client.calls.map((call) => call.target);
    expect(reads.filter((target) => target.includes('/tasks'))).toEqual([]);
  });

  it('copies the ID of a device from its menu, also where the browser refuses the clipboard', async () => {
    const w = await adminWorld();
    const writeText = vi.fn<(text: string) => Promise<void>>();
    writeText.mockRejectedValueOnce(new Error('denied')).mockResolvedValueOnce(undefined);
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    try {
      mount(w, at, '/platform/fleet');
      await waitFor(() => expect(devices()).toHaveLength(2));
      const copy = async (index: number) => {
        fireEvent.click(within(devices()[index]!).getByTestId('platform-fleet.device.menu.more'));
        await act(async () => {
          fireEvent.click(within(devices()[index]!).getByTestId('platform-fleet.device.copy-id'));
        });
      };
      // a refusal of the browser changes nothing on the page
      await copy(0);
      expect(devices()).toHaveLength(2);
      await copy(1);
      expect(writeText.mock.calls).toEqual([[DEVICE], [OTHER_DEVICE]]);
    } finally {
      delete (navigator as { clipboard?: unknown }).clipboard;
    }
  });

  it('orders the devices by a click on a column: a number with the most first, the free capacity with the least, a second click turns it', async () => {
    const w = await adminWorld();
    w.client.on(GET, () =>
      fleetBody(w, {
        devices: [
          deviceJson({ group_counts: { ...NO_GROUPS, agent: 2 }, load_use: loadJson(80, 'cpu') }),
          deviceJson({
            device_id: OTHER_DEVICE,
            name_hint: 'Alpha',
            group_counts: { ...NO_GROUPS, agent: 7 },
            load_use: loadJson(20),
            status: statusJson('restricted', ['below_minimum_version']),
          }),
        ],
        summary: {
          devices: 2,
          online: 2,
          vms: 9,
          memory_alarms: 0,
          states: { offline: 0, paused: 0, restricted: 1, online: 1 },
        },
      }),
    );
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(2));
    const order = () => devices().map((row) => row.dataset.device);
    const sortBy = (column: string) =>
      fireEvent.click(
        screen.getAllByTestId('platform-fleet.devices.sort').find((button) => button.dataset.column === column)!,
      );
    const header = (column: string) =>
      screen.getAllByRole('columnheader').find((cell) => cell.dataset.column === column)!;
    const ordered = (...expected: string[]) => waitFor(() => expect(order()).toEqual(expected));
    // the hub's order until a column is chosen
    expect(order()).toEqual([DEVICE, OTHER_DEVICE]);
    expect(asked(w)).toEqual({ part: 'overview', limit: '10' });
    // the hub cannot open a label, so it orders by no name: that head has no button
    expect(screen.getAllByTestId('platform-fleet.devices.sort').map((button) => button.dataset.column)).toEqual([
      'state',
      'load',
      'active',
      'vms',
    ]);
    expect(within(tile('restricted')).getByText('1')).toHaveAttribute('data-tone', 'warn');
    expect(within(tile('online')).getByText('1')).toHaveAttribute('data-tone', 'neutral');
    sortBy('vms');
    // the hub orders every device it lists, so the first rows are the first of all of them
    expect(asked(w)).toEqual({ part: 'overview', limit: '10', sort: 'vms', dir: 'desc' });
    await ordered(OTHER_DEVICE, DEVICE);
    expect(header('vms')).toHaveAttribute('aria-sort', 'descending');
    sortBy('vms');
    expect(asked(w)).toMatchObject({ sort: 'vms', dir: 'asc' });
    await ordered(DEVICE, OTHER_DEVICE);
    expect(header('vms')).toHaveAttribute('aria-sort', 'ascending');
    sortBy('vms');
    await ordered(OTHER_DEVICE, DEVICE);
    expect(header('vms')).toHaveAttribute('aria-sort', 'descending');
    // the free capacity orders the rows, the least free first (the hub orders by the use: the most used first), a
    // second click turns it
    sortBy('load');
    expect(asked(w)).toMatchObject({ sort: 'load', dir: 'desc' });
    await ordered(DEVICE, OTHER_DEVICE);
    expect(header('load')).toHaveAttribute('aria-sort', 'ascending');
    sortBy('load');
    expect(asked(w)).toMatchObject({ sort: 'load', dir: 'asc' });
    await ordered(OTHER_DEVICE, DEVICE);
    expect(header('load')).toHaveAttribute('aria-sort', 'descending');
    sortBy('active');
    expect(header('active')).toHaveAttribute('aria-sort', 'descending');
    await ordered(DEVICE, OTHER_DEVICE);
    // the state in the hub's precedence: restricted before online
    sortBy('state');
    expect(header('state')).toHaveAttribute('aria-sort', 'ascending');
    expect(asked(w)).toMatchObject({ sort: 'status', dir: 'asc' });
    await ordered(OTHER_DEVICE, DEVICE);
    // the filter card: the order, the state and the kind apply on change to every device of the hub
    choose(screen.getByTestId('platform-fleet.filter.sort'), 'Least free');
    await ordered(DEVICE, OTHER_DEVICE);
    // five orders, at most ten: the field is the native select
    expect(
      within(screen.getByTestId('platform-fleet.filter.sort'))
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual([
      'Newest first',
      // every sortable head has its option (Review 2 of 0ec109e), none of RAM, CPU, disk or the hardware
      'State',
      'Least free',
      'Active work',
      'Most VMs',
    ]);
    // "most VMs": the inventory decides, the most first
    choose(screen.getByTestId('platform-fleet.filter.sort'), 'Most VMs');
    await ordered(OTHER_DEVICE, DEVICE);
    expect(header('vms')).toHaveAttribute('aria-sort', 'descending');
    fireEvent.click(screen.getByTestId('platform-fleet.filter.reset'));
    await ordered(DEVICE, OTHER_DEVICE);
    fireEvent.change(screen.getByTestId('platform-fleet.filter.kind'), { target: { value: 'org' } });
    expect(asked(w)).toEqual({ part: 'overview', limit: '10', kind: 'org' });
    expect(await screen.findByTestId('platform-fleet.devices.empty')).toHaveTextContent(
      'No device matches the filters.',
    );
    fireEvent.click(screen.getByTestId('platform-fleet.filter.reset'));
    await ordered(DEVICE, OTHER_DEVICE);
    // the state of the filter card offers exactly the four states and shows only the devices of one, without a count
    // of them
    const state = screen.getByTestId('platform-fleet.filter.state');
    expect(
      within(state)
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['All', 'Offline', 'Paused', 'Restricted', 'Online']);
    fireEvent.change(state, { target: { value: 'offline' } });
    await waitFor(() => expect(screen.queryAllByTestId('platform-fleet.device')).toHaveLength(0));
    fireEvent.change(state, { target: { value: 'restricted' } });
    expect(asked(w)).toEqual({ part: 'overview', limit: '10', state: 'restricted' });
    await ordered(OTHER_DEVICE);
    fireEvent.click(screen.getByTestId('platform-fleet.filter.reset'));
    await waitFor(() => expect(order()).toHaveLength(2));
  });

  it('names the hub’s devices low on capacity and its test VMs together in the hints of their tiles, in English and German', async () => {
    // FLEET-SUMMARY-TOTALS: two figures the page had as tiles of their own before the one state; now lines of the
    // tiles "Restricted" and "VMs in total", from the hub alone (3 low on capacity, more than the 2 restricted: one is
    // paused), never a tile of their own and never added up from the per-kind counts (2 + 1)
    const before = {
      devices: 6,
      online: 5,
      paused: 1,
      vms: 9,
      memory_alarms: 0,
      active_vms: 0,
      active_sessions: 0,
      states: { offline: 1, paused: 1, restricted: 2, online: 2 },
      test_vms: { ci: 2, test_run: 1 },
      active_test_vms: { ci: 0, test_run: 0 },
    };
    const summary = { ...before, capacity_low: 3, test_vms_total: 3 };
    for (const [locale, low, tests] of [
      ['en', '3 devices low on capacity', '3 test VMs · CI: 2 · test run: 1 · active: 0 / 0'],
      ['de', '3 Geräte mit knapper Kapazität', '3 Test-VMs · CI: 2 · Testlauf: 1 · aktiv: 0 / 0'],
    ] as const) {
      cleanup();
      const w = await adminWorld();
      w.client.on(GET, () => fleetBody(w, { devices: [deviceJson()], vms: [], summary }));
      mount(w, at, '/platform/fleet', {}, locale);
      await waitFor(() => expect(devices()).toHaveLength(1));
      expect(screen.getByTestId('platform-fleet.tile.restricted.hint').textContent).toBe(low);
      expect(screen.getByTestId('platform-fleet.tile.vms.hint').textContent).toBe(tests);
      expect(screen.queryByTestId('platform-fleet.tile.low')).toBeNull();
      expect(screen.queryByTestId('platform-fleet.tile.tests')).toBeNull();
    }
    // one of each in the singular; an older hub without them: no line of either
    cleanup();
    const one = await adminWorld();
    one.client.on(GET, () =>
      fleetBody(one, { devices: [deviceJson()], vms: [], summary: { ...summary, capacity_low: 1, test_vms_total: 1 } }),
    );
    mount(one, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(1));
    expect(screen.getByTestId('platform-fleet.tile.restricted.hint').textContent).toBe('1 device low on capacity');
    expect(screen.getByTestId('platform-fleet.tile.vms.hint').textContent).toMatch(/^1 test VM · /);
    cleanup();
    const older = await adminWorld();
    older.client.on(GET, () => fleetBody(older, { devices: [deviceJson()], vms: [], summary: before }));
    mount(older, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(1));
    expect(screen.queryByTestId('platform-fleet.tile.restricted.hint')).toBeNull();
    expect(screen.getByTestId('platform-fleet.tile.vms.hint').textContent).toBe('CI: 2 · test run: 1 · active: 0 / 0');
  });

  it('shows the test VMs per kind (ADR-1836) and sets the sort and the state back to their first option', async () => {
    const summary = { devices: 1, online: 1, paused: 0, vms: 3, memory_alarms: 0, active_vms: 0, active_sessions: 0 };
    for (const [extra, hint] of [
      [
        { test_vms: { ci: 2, test_run: 1 }, active_test_vms: { ci: 1, test_run: 0 } },
        'CI: 2 · test run: 1 · active: 1 / 0',
      ],
      // a hub that counts the test VMs but sends no active ones: none active, never a guess
      [{ test_vms: { ci: 2, test_run: 1 } }, 'CI: 2 · test run: 1 · active: 0 / 0'],
    ] as const) {
      const w = await adminWorld();
      w.client.on(GET, () => fleetBody(w, { devices: [deviceJson()], vms: [], summary: { ...summary, ...extra } }));
      mount(w, at, '/platform/fleet');
      await waitFor(() => expect(devices()).toHaveLength(1));
      // a line of the tile of every VM, no tile of their own (C14: six figures)
      expect(screen.queryByTestId('platform-fleet.tile.tests')).toBeNull();
      expect(screen.getByTestId('platform-fleet.tile.vms.hint')).toHaveTextContent(new RegExp(`^${hint}$`));
      cleanup();
    }
    const w = await adminWorld();
    w.client.on(GET, () =>
      fleetBody(w, {
        devices: [
          deviceJson(),
          deviceJson({ device_id: OTHER_DEVICE, name_hint: 'Alpha', online: false, status: statusJson('offline') }),
        ],
        vms: [],
        summary: { ...summary, devices: 2 },
      }),
    );
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(2));
    // no test VMs from this hub: the tile has no line of them
    expect(screen.queryByTestId('platform-fleet.tile.vms.hint')).toBeNull();
    const order = () => devices().map((row) => row.dataset.device);
    const sort = screen.getByTestId('platform-fleet.filter.sort');
    choose(sort, 'State');
    await waitFor(() => expect(order()).toEqual([OTHER_DEVICE, DEVICE]));
    // back to the first option: the hub's order, nothing chosen, no reset
    choose(sort, 'Newest first');
    await waitFor(() => expect(order()).toEqual([DEVICE, OTHER_DEVICE]));
    expect(screen.queryByTestId('platform-fleet.filter.reset')).toBeNull();
    const state = screen.getByTestId('platform-fleet.filter.state');
    fireEvent.change(state, { target: { value: 'offline' } });
    await waitFor(() => expect(order()).toEqual([OTHER_DEVICE]));
    // "All" again: every listed device
    fireEvent.change(state, { target: { value: '' } });
    await waitFor(() => expect(order()).toEqual([DEVICE, OTHER_DEVICE]));
    expect(screen.queryByTestId('platform-fleet.filter.reset')).toBeNull();
  });

  it('marks the rows of the choice before while the hub answers another filter slowly', async () => {
    const w = await adminWorld();
    const answer = w.client.routes.get(GET)!;
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(2));
    const body = screen.getByTestId('platform-fleet.devices.body');
    expect(body).toHaveAttribute('aria-busy', 'false');
    expect(screen.queryByTestId('platform-fleet.devices.pending')).toBeNull();
    let release: () => void = () => undefined;
    const slow = () => {
      const wait = new Promise<void>((resolve) => (release = resolve));
      w.client.on(GET, async (...sent) => {
        await wait;
        return answer(...sent);
      });
    };
    slow();
    const state = screen.getByTestId('platform-fleet.filter.state');
    fireEvent.change(state, { target: { value: 'restricted' } });
    // the rows stay readable, said to be those of the choice before, outside of the busy part
    expect(body).toHaveAttribute('aria-busy', 'true');
    expect(within(body).queryByTestId('platform-fleet.devices.pending')).toBeNull();
    expect(screen.getByTestId('platform-fleet.devices.pending')).toHaveTextContent(
      'These devices still belong to the previous selection.',
    );
    expect(devices()).toHaveLength(2);
    release();
    await waitFor(() => expect(body).toHaveAttribute('aria-busy', 'false'));
    expect(screen.queryByTestId('platform-fleet.devices.pending')).toBeNull();
    expect(screen.getByTestId('platform-fleet.devices.empty')).toHaveTextContent('No device matches the filters.');
    // from no row to another choice: nothing is said of its matches before the hub answered
    slow();
    fireEvent.change(state, { target: { value: 'offline' } });
    expect(body).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByTestId('platform-fleet.devices.empty')).toHaveTextContent('Loading');
    expect(screen.queryByTestId('platform-fleet.devices.pending')).toBeNull();
    release();
    await waitFor(() => expect(devices().map((row) => row.dataset.device)).toEqual([OTHER_DEVICE]));
    expect(body).toHaveAttribute('aria-busy', 'false');
  });

  it('keeps the rows of the choice before marked when the read of another filter fails', async () => {
    const w = await adminWorld();
    const answer = w.client.routes.get(GET)!;
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(2));
    const body = screen.getByTestId('platform-fleet.devices.body');
    w.client.on(GET, () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.change(screen.getByTestId('platform-fleet.filter.state'), { target: { value: 'offline' } });
    expect(await screen.findByTestId('platform-fleet.error')).toBeVisible();
    expect(body).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByTestId('platform-fleet.devices.pending')).toBeVisible();
    expect(devices()).toHaveLength(2);
    // back to the choice the rows belong to: they are current again, whatever the read says
    fireEvent.change(screen.getByTestId('platform-fleet.filter.state'), { target: { value: '' } });
    expect(body).toHaveAttribute('aria-busy', 'false');
    expect(screen.queryByTestId('platform-fleet.devices.pending')).toBeNull();
    // the next answer brings the rows of the filter
    w.client.on(GET, answer);
    fireEvent.change(screen.getByTestId('platform-fleet.filter.state'), { target: { value: 'offline' } });
    await waitFor(() => expect(devices().map((row) => row.dataset.device)).toEqual([OTHER_DEVICE]));
    expect(body).toHaveAttribute('aria-busy', 'false');
    expect(screen.queryByTestId('platform-fleet.error')).toBeNull();
  });

  it('says only the error where no row is shown and the read of another filter fails', async () => {
    const w = await adminWorld();
    const answer = w.client.routes.get(GET)!;
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(2));
    const state = screen.getByTestId('platform-fleet.filter.state');
    fireEvent.change(state, { target: { value: 'restricted' } });
    expect(await screen.findByTestId('platform-fleet.devices.empty')).toHaveTextContent('No device matches');
    w.client.on(GET, () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.change(state, { target: { value: 'offline' } });
    expect(await screen.findByTestId('platform-fleet.error')).toBeVisible();
    // neither "Loading" beside the error nor a word on the matches
    expect(screen.queryByTestId('platform-fleet.devices.empty')).toBeNull();
    w.client.on(GET, answer);
    fireEvent.change(state, { target: { value: 'restricted' } });
    expect(await screen.findByTestId('platform-fleet.devices.empty')).toHaveTextContent('No device matches');
  });

  it('shows the first LANDING_ROWS of more devices and leads to all of them; says what the hub cut', async () => {
    const w = await adminWorld();
    const many = Array.from({ length: 12 }, (_, index) =>
      deviceJson({
        device_id: `01930014-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`,
        name_hint: `Device ${String(index).padStart(2, '0')}`,
        online: index !== 3,
        kind: index === 5 ? 'org' : 'platform',
        ...(index === 3 && { status: statusJson('offline', ['offline']) }),
      }),
    );
    w.client.on(GET, () => ({
      devices: many,
      vms: [],
      orgs: [],
      // the hub counts the whole platform, also beyond its caps
      summary: {
        devices: 12_000,
        online: 11_000,
        vms: 30_000,
        memory_alarms: 2,
        states: { offline: 900, paused: 60, restricted: 40, online: 11_000 },
      },
      devices_truncated: true,
      vms_truncated: true,
      orgs_truncated: true,
    }));
    const { router } = mount(w, at, '/platform/fleet');
    // the table renders the first `LANDING_ROWS` rows and no more (Review 2 of #3035)
    await waitFor(() => expect(devices()).toHaveLength(LANDING_ROWS));
    // the hub counts the devices per state and the VMs of the whole platform, not the listed rows: the four counts
    // add up to its number of devices
    expect(tile('offline')).toHaveTextContent(/^Offline900of 12,000 devices$/);
    expect(tile('paused')).toHaveTextContent(/^Paused60$/);
    expect(tile('restricted')).toHaveTextContent(/^Restricted40$/);
    expect(tile('online')).toHaveTextContent(/^Online11,000$/);
    expect(tile('vms')).toHaveTextContent('VMs in total30,000');
    // an older hub counts no active work: not known, never zero
    expect(tile('active')).toHaveTextContent(/^Active sessions–$/);
    // the hub counts 2 VMs with a memory alarm: VM monitoring, not said on the device list
    expect(screen.queryByTestId('platform-fleet.memory-warning')).toBeNull();
    expect(screen.getByTestId('platform-fleet.devices-truncated')).toHaveTextContent('newest 12 devices');
    expect(screen.getByTestId('platform-fleet.vms-truncated')).toBeVisible();
    expect(screen.getByTestId('platform-fleet.orgs-truncated')).toHaveTextContent('without a readable name');
    // "Show all" names the hub's number of devices, not the twelve the cut list holds; the card names no number of rows
    const all = screen.getByTestId('platform-fleet.show-all');
    expect(all).toHaveTextContent('Show all 12,000');
    expect(screen.queryByTestId('platform-fleet.devices.section.count')).toBeNull();
    fireEvent.click(all);
    expect(address(router)).toBe('/platform/fleet/all');
    // every device with search, order and filters in the address
    await waitFor(() => expect(screen.getByTestId('platform-fleet.all.rows')).toHaveAttribute('data-total', '12'));
    expect(screen.getByRole('main')).toHaveAttribute('data-calm-page', 'full-list');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('All devices of the platform');
    expect(screen.getByTestId('platform-fleet.all.back')).toHaveAttribute('href', '/platform/fleet');
    expect(screen.getByTestId('platform-fleet.all.rows').closest('[data-list]')).toHaveAttribute(
      'data-list',
      'platform.fleet',
    );
    expect(screen.getByTestId('platform-fleet.live')).toBeVisible();
    expect(screen.getByTestId('platform-fleet.devices-truncated')).toBeVisible();
    // the default order is the hub's, the newest enrolment first (C4, 06-web.md section 7.6), and leaves the address
    const sort = screen.getByTestId('platform-fleet.all.sort');
    expect(sort).toHaveAttribute('data-value', 'newest');
    expect(sort).toHaveValue('newest first');
    expect(
      devices()
        .slice(0, 4)
        .map((row) => within(row).getByTestId('platform-fleet.device.link').textContent),
    ).toEqual(['Device 00', 'Device 01', 'Device 02', 'Device 03']);
    // the further orders: by state (offline first), name, least free, most active sessions and most VMs, then the
    // orders the list had before the one state, by the hardware and by what is free of CPU, memory and disk; sixteen
    // orders, more than ten: the opened field shows the first ten, its search finds every other one
    const named = () => choices(sort).map((option) => [option.textContent, option.dataset.value]);
    fireEvent.click(sort);
    expect(named()).toEqual([
      ['newest first', 'newest'],
      ['by state, offline first', 'state'],
      ['name', 'name'],
      ['least free', 'load'],
      ['most active sessions', 'active'],
      ['most VMs', 'vms'],
      ['type', 'type'],
      ['model', 'model'],
      ['chip', 'chip'],
      ['variant', 'variant'],
    ]);
    expect(screen.getByTestId('platform-fleet.all.sort.more')).toHaveTextContent('Showing 10 of 16');
    for (const [name, value] of [
      ['most CPU cores', 'cores'],
      ['most memory', 'ram'],
      ['largest disk', 'disk'],
      ['least CPU free', 'cpu'],
      ['least memory free', 'memory'],
      ['least disk free', 'disk_use'],
    ] as const) {
      fireEvent.change(sort, { target: { value: name } });
      expect(named()).toEqual([[name, value]]);
    }
    choose(sort, 'by state, offline first');
    expect(address(router)).toBe('/platform/fleet/all?sort=state');
    expect(devices()[0]).toHaveAttribute('data-state', 'offline');
    expect(within(devices()[0]!).getByTestId('platform-fleet.device.link')).toHaveTextContent('Device 03');
    choose(sort, 'newest first');
    expect(address(router)).toBe('/platform/fleet/all');
    expect(within(devices()[0]!).getByTestId('platform-fleet.device.link')).toHaveTextContent('Device 00');
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search devices' }), { target: { value: 'device 07' } });
    expect(devices()).toHaveLength(1);
    expect(address(router)).toBe('/platform/fleet/all#q=device+07');
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    // the filter state offers exactly the four states of the hub
    expect(
      within(screen.getByLabelText('State'))
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['All', 'Offline', 'Paused', 'Restricted', 'Online']);
    fireEvent.change(screen.getByLabelText('State'), { target: { value: 'offline' } });
    expect(devices().map((row) => row.dataset.state)).toEqual(['offline']);
    expect(address(router)).toBe('/platform/fleet/all?state=offline');
    fireEvent.change(screen.getByLabelText('State'), { target: { value: 'online' } });
    expect(devices()).toHaveLength(11);
    fireEvent.change(screen.getByLabelText('State'), { target: { value: 'paused' } });
    expect(screen.queryAllByTestId('platform-fleet.device')).toHaveLength(0);
    fireEvent.change(screen.getByLabelText('State'), { target: { value: '' } });
    // the search, the state, "More filters" (`VISIBLE_CONTROLS`): the kind and "needs attention" stand behind it
    fireEvent.click(screen.getByTestId('calm.filter.more'));
    const sheet = screen.getByRole('dialog', { name: 'More filters' });
    fireEvent.change(within(sheet).getByLabelText('Kind'), { target: { value: 'org' } });
    expect(devices().map((row) => row.dataset.kind)).toEqual(['org']);
    expect(address(router)).toBe('/platform/fleet/all?kind=org');
    fireEvent.change(within(sheet).getByLabelText('Kind'), { target: { value: '' } });
    // "needs attention" as before the one state (`?attention=yes`): the device whose host needs it, here the offline one
    expect(
      within(within(sheet).getByLabelText('Notice'))
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['All', 'needs attention']);
    fireEvent.change(within(sheet).getByLabelText('Notice'), { target: { value: 'yes' } });
    expect(devices().map((row) => row.dataset.device)).toEqual(['01930014-0000-7000-8000-000000000103']);
    expect(address(router)).toBe('/platform/fleet/all?attention=yes');
    fireEvent.change(within(sheet).getByLabelText('Notice'), { target: { value: '' } });
    fireEvent.click(screen.getByTestId('calm.filter.done'));
    // no filter is set any more, so the bar offers no reset
    expect(screen.queryByTestId('calm.filter.reset')).toBeNull();
    choose(screen.getByTestId('platform-fleet.all.sort'), 'name');
    expect(within(devices()[0]!).getByTestId('platform-fleet.device.link')).toHaveTextContent('Device 00');
    for (const name of ['most active sessions', 'most VMs', 'least free', 'by state, offline first'])
      choose(screen.getByTestId('platform-fleet.all.sort'), name);
    expect(devices()[0]).toHaveAttribute('data-state', 'offline');
    // a row is what a row of the landing page shows
    const row = devices()[1]!;
    // the number alone: the row names it with its own label "All VMs", so no second word
    expect(row).toHaveTextContent('All VMs: 0');
    expect(within(row).getByTestId('platform-fleet.device.vms')).toHaveTextContent(/^0$/);
    expect(within(row).queryByTestId('platform-fleet.device.vms.word')).toBeNull();
    // one state and its free capacity, as on the landing page; no CPU, RAM or disk and no hardware line
    expect(within(row).getAllByTestId('platform-fleet.device.status.label')).toHaveLength(1);
    expect(within(row).getByTestId('platform-fleet.device.status.label')).toHaveTextContent(/^Online$/);
    expect(row).toHaveTextContent(/Free capacity25% free/);
    expect(within(row).queryByTestId('platform-fleet.device.cpu')).toBeNull();
    expect(within(row).queryByTestId('platform-fleet.device.hardware')).toBeNull();
  });

  it('takes the state, the kind and the order along to every device, and searches there', async () => {
    const w = await adminWorld();
    const many = Array.from({ length: 12 }, (_, index) =>
      deviceJson({
        device_id: `01930014-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`,
        name_hint: `Device ${String(index).padStart(2, '0')}`,
        online: index !== 3,
        kind: index === 5 ? 'org' : 'platform',
        ...(index === 3 && { status: statusJson('offline', ['offline']) }),
      }),
    );
    w.client.on(GET, () => ({
      devices: many,
      vms: [],
      orgs: [],
      summary: {
        ...EMPTY_SUMMARY,
        devices: 12,
        online: 11,
        states: { offline: 1, paused: 0, restricted: 0, online: 11 },
      },
    }));
    const { router } = mount(w, at, '/platform/fleet');
    // the page holds the hub's first ten; its table renders the first `LANDING_ROWS` of them and no more
    await waitFor(() => expect(devices()).toHaveLength(LANDING_ROWS));
    // without a filter the link names the full list alone
    expect(screen.getByTestId('platform-fleet.show-all')).toHaveAttribute('href', '/platform/fleet/all');
    // ten of the twelve devices match here: five stand on the page, every match on the full list
    fireEvent.change(screen.getByTestId('platform-fleet.filter.state'), { target: { value: 'online' } });
    fireEvent.change(screen.getByTestId('platform-fleet.filter.kind'), { target: { value: 'platform' } });
    fireEvent.change(screen.getByTestId('platform-fleet.filter.sort'), { target: { value: 'vms' } });
    const all = await screen.findByTestId('platform-fleet.show-all');
    expect(devices()).toHaveLength(LANDING_ROWS);
    expect(all).toHaveAttribute('href', '/platform/fleet/all?state=online&kind=platform&sort=vms');
    fireEvent.click(all);
    expect(address(router)).toBe('/platform/fleet/all?state=online&kind=platform&sort=vms');
    // the full list opens with the same filters and order: all ten matches of the twelve devices
    await waitFor(() => expect(devices()).toHaveLength(10));
    const shown = () =>
      devices()
        .map((row) => within(row).getByTestId('platform-fleet.device.link').textContent)
        .sort();
    expect(shown()).toEqual(
      [0, 1, 2, 4, 6, 7, 8, 9, 10, 11].map((index) => `Device ${String(index).padStart(2, '0')}`),
    );
    expect(screen.getByLabelText('State')).toHaveValue('online');
    expect(screen.getByTestId('platform-fleet.all.sort')).toHaveValue('most VMs');
    // the kind behind "More filters", chosen there as well
    expect(screen.getByTestId('calm.filter.more')).toHaveAttribute('data-active', '1');
    // the hub cannot open the labels, so the search of the landing page opens the full list with its text: typing
    // reads nothing, and the text goes into the fragment, which a browser never sends (D-796-4)
    await act(() => router.navigate('/platform/fleet'));
    await waitFor(() => expect(devices()).toHaveLength(LANDING_ROWS));
    fireEvent.change(screen.getByTestId('platform-fleet.filter.state'), { target: { value: 'online' } });
    await screen.findByText('Show all 11 matches');
    const reads = w.client.of(GET).length;
    fireEvent.change(screen.getByTestId('platform-fleet.filter.search'), { target: { value: 'device 07' } });
    expect(w.client.of(GET)).toHaveLength(reads);
    expect(devices()).toHaveLength(LANDING_ROWS);
    // "Show all" keeps the typed text as well
    expect(screen.getByTestId('platform-fleet.show-all')).toHaveAttribute(
      'href',
      '/platform/fleet/all?state=online#q=device+07',
    );
    fireEvent.click(screen.getByTestId('platform-fleet.filter.search-open'));
    await waitFor(() => expect(address(router)).toBe('/platform/fleet/all?state=online#q=device+07'));
    await waitFor(() => expect(shown()).toEqual(['Device 07']));
    expect(screen.getByRole('searchbox', { name: 'Search devices' })).toHaveValue('device 07');
    expect(w.client.of(GET).some((call) => /07|q=/.test(call.target))).toBe(false);
  });

  it('reads the first ten devices and no VM, whatever the number of devices and VMs', async () => {
    const w = await adminWorld();
    const many = Array.from({ length: 12 }, (_, index) =>
      deviceJson({
        device_id: `01930014-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`,
        name_hint: 'Mac mini M4',
      }),
    );
    w.client.on(GET, () => fleetBody(w, { devices: many, summary: { ...EMPTY_SUMMARY, devices: 12, online: 12 } }));
    const { router } = mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(LANDING_ROWS));
    expect(w.client.of(GET).map((call) => call.target)).toEqual(['/v1/platform/fleet?part=overview&limit=10']);
    // the hub numbers the devices of one name over all of them, so a row reads as on the full list
    const names = () => devices().map((row) => within(row).getByTestId('platform-fleet.device.link').textContent);
    expect(names().slice(0, 2)).toEqual(['Mac mini M4 · no. 12', 'Mac mini M4 · no. 11']);
    await act(() => router.navigate('/platform/fleet/all'));
    await waitFor(() => expect(devices()).toHaveLength(12));
    expect(names()[0]).toBe('Mac mini M4 · no. 12');
    // the page of one device asks for that device and the first VMs of its groups
    await act(() => router.navigate(`/platform/fleet/${DEVICE}?state=running`));
    await screen.findByTestId('platform-fleet.device.gone');
    expect(asked(w)).toEqual({ part: 'device', device: DEVICE, limit: String(VM_FIRST), state: 'running' });
    // a state the hub has no VM in is no filter
    await act(() => router.navigate(`/platform/fleet/${DEVICE}?state=hibernating`));
    await waitFor(() => expect(asked(w)).toEqual({ part: 'device', device: DEVICE, limit: String(VM_FIRST) }));
  });

  // Review 2 of #3523, point 2: "Show all" names only a number the hub counted (CONTRIBUTING.md: the client computes no
  // count) - its devices without a filter, its count of the state while the state alone is chosen, and else its number
  // of the listed devices under the filters, which is none while it cut its list
  it.each([
    {
      locale: 'en',
      truncated: false,
      older: false,
      all: 'Show all 12',
      state: 'Show all 11 matches',
      narrowed: 'Show all 10 matches',
    },
    {
      locale: 'de',
      truncated: false,
      older: false,
      all: 'Alle 12 anzeigen',
      state: 'Alle 11 Treffer anzeigen',
      narrowed: 'Alle 10 Treffer anzeigen',
    },
    {
      locale: 'en',
      truncated: true,
      older: false,
      all: 'Show all 12,000',
      state: 'Show all 11,000 matches',
      narrowed: 'Show all matches',
    },
    {
      locale: 'de',
      truncated: true,
      older: false,
      all: 'Alle 12.000 anzeigen',
      state: 'Alle 11.000 Treffer anzeigen',
      narrowed: 'Alle Treffer anzeigen',
    },
    {
      locale: 'en',
      truncated: false,
      older: true,
      all: 'Show all 12',
      state: 'Show all 11 matches',
      narrowed: 'Show all 10 matches',
    },
    {
      locale: 'de',
      truncated: false,
      older: true,
      all: 'Alle 12 anzeigen',
      state: 'Alle 11 Treffer anzeigen',
      narrowed: 'Alle 10 Treffer anzeigen',
    },
  ] as const)(
    'names only the hub\'s count in "Show all" ($locale, cut list $truncated, older hub $older)',
    async ({ locale, truncated, older, all, state, narrowed }) => {
      const w = await adminWorld();
      const many = Array.from({ length: 12 }, (_, index) =>
        deviceJson({
          device_id: `01930014-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`,
          name_hint: `Device ${String(index).padStart(2, '0')}`,
          online: index !== 3,
          kind: index === 5 ? 'org' : 'platform',
          ...(index === 3 && { status: statusJson('offline', ['offline']) }),
        }),
      );
      w.client.on(GET, () => ({
        devices: many,
        vms: [],
        orgs: [],
        summary: truncated
          ? {
              ...EMPTY_SUMMARY,
              devices: 12_000,
              online: 11_000,
              states: { offline: 900, paused: 60, restricted: 40, online: 11_000 },
            }
          : {
              ...EMPTY_SUMMARY,
              devices: 12,
              online: 11,
              ...(!older && { states: { offline: 1, paused: 0, restricted: 0, online: 11 } }),
            },
        ...(truncated && { devices_truncated: true }),
      }));
      mount(w, at, '/platform/fleet', {}, locale);
      await waitFor(() => expect(devices()).toHaveLength(LANDING_ROWS));
      const link = () => screen.getByTestId('platform-fleet.show-all').textContent;
      expect(link()).toBe(all);
      // an order alone changes no count
      fireEvent.change(screen.getByTestId('platform-fleet.filter.sort'), { target: { value: 'vms' } });
      await waitFor(() => expect(asked(w)).toMatchObject({ sort: 'vms' }));
      expect(link()).toBe(all);
      // the state alone: the hub counts it, whether or not it cut the list
      fireEvent.change(screen.getByTestId('platform-fleet.filter.state'), { target: { value: 'online' } });
      await waitFor(() => expect(link()).toBe(state));
      // a kind as well: the hub counts the listed devices under both, and names no number while it cut the list
      fireEvent.change(screen.getByTestId('platform-fleet.filter.kind'), { target: { value: 'platform' } });
      await waitFor(() => expect(link()).toBe(narrowed));
    },
  );

  it('says that the hub listed only the newest device', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => ({
      devices: [deviceJson({ org_ids: [] })],
      vms: [],
      orgs: [],
      summary: { ...EMPTY_SUMMARY, devices: 9, online: 9 },
      devices_truncated: true,
    }));
    mount(w, at, '/platform/fleet');
    expect(await screen.findByTestId('platform-fleet.devices-truncated')).toHaveTextContent(
      'Showing the newest device; the hub has more.',
    );
    expect(screen.queryByTestId('platform-fleet.vms-truncated')).toBeNull();
    expect(screen.queryByTestId('platform-fleet.orgs-truncated')).toBeNull();
  });

  it('says when the first read fails – the sentence without its code – and when there is no device', async () => {
    const w = await orgWorld();
    role(w, 'operator');
    let fail = true;
    w.client.on(GET, () => {
      if (fail) throw new HubError('forbidden', 403);
      return { devices: [], vms: [], orgs: [], summary: EMPTY_SUMMARY };
    });
    mount(w, at, '/platform/fleet');
    expect(screen.getByTestId('platform-fleet.loading-list')).toBeVisible();
    const failed = await screen.findByTestId('platform-fleet.error');
    expect(failed).toHaveAttribute('data-code', 'forbidden');
    expect(failed).toHaveTextContent(/^The overview could not be loaded\.Technical detail$/);
    fireEvent.click(within(failed).getByTestId('platform-fleet.error.detail.toggle'));
    expect(within(failed).getByTestId('platform-fleet.error.detail.panel')).toHaveTextContent(/^forbidden$/);
    expect(screen.queryByTestId('platform-fleet.loading-list')).toBeNull();
    fail = false;
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(await screen.findByTestId('platform-fleet.devices.empty')).toHaveTextContent('No devices yet.');
  });

  it('shows the full list while it loads and when there is no device', async () => {
    const w = await orgWorld();
    role(w, 'operator');
    let answer: () => unknown = () => new Promise(() => undefined);
    w.client.on(GET, () => answer());
    mount(w, at, '/platform/fleet/all');
    expect(await screen.findByTestId('platform-fleet.loading-list')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.all.count')).toBeNull();
    answer = () => ({ devices: [], vms: [], orgs: [], summary: EMPTY_SUMMARY });
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(await screen.findByTestId('platform-fleet.empty')).toBeVisible();
    expect(screen.getByTestId('platform-fleet.all.count')).toHaveTextContent(/^0 entries$/);
  });
});

describe('platform overview: the free capacity of the platform', () => {
  const FREE = 'platform-fleet.free';
  const page = async (extra: Record<string, unknown>, locale: 'de' | 'en' = 'en') => {
    cleanup();
    const w = await adminWorld();
    const { summary, ...rest } = extra;
    const body = fleetBody(w);
    w.client.on(GET, () => ({ ...body, ...rest, summary: { ...body.summary, ...(summary as object | undefined) } }));
    mount(w, at, '/platform/fleet', {}, locale);
    return screen.findByTestId(FREE);
  };
  const measured = () => {
    fireEvent.click(screen.getByTestId(`${FREE}.info`));
    const text = screen.getByTestId(`${FREE}.info.text`);
    const line = within(text).queryByTestId(`${FREE}.info.measured`)?.textContent ?? null;
    const words = text.textContent;
    fireEvent.click(screen.getByTestId(`${FREE}.info.close`));
    return { line, words };
  };

  it('opens the page with the hub’s free share, its bar and the usable devices, before the tiles', async () => {
    const free = await page({ free: freeJson(38.1), summary: { devices: 14, usable: 10 } });
    const pct = within(free).getByTestId(`${FREE}.pct`);
    expect(pct).toHaveTextContent(/^38\.1% free$/);
    // the look of "Model availability" (`calm/FreeShare.tsx`): the large figure and the free part of a short bar
    expect(pct.tagName).toBe('STRONG');
    expect(pct).toHaveClass('text-[26px]', 'font-bold');
    const bar = within(free).getByTestId(`${FREE}.pct.bar`);
    expect(bar).toHaveAttribute('aria-hidden', 'true');
    expect(bar.firstElementChild).toHaveStyle({ width: '38.1%' });
    expect(bar.firstElementChild).toHaveClass('bg-blue-700');
    expect(within(free).getByTestId(`${FREE}.usable`)).toHaveTextContent(/^10 of 14 devices usable$/);
    // the first thing in the card, before the tiles
    expect(screen.getByTestId('platform-fleet.tiles')).toContainElement(free);
    expect(free.compareDocumentPosition(tile('offline'))).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    // on a phone the count stands beside the figure and the bar below both in the full width (the height C2)
    expect(bar).toHaveClass('order-last', 'w-full', 'md:order-none', 'md:w-60');
    // the line names the number of devices, so the first tile does not name it again (the height C2)
    expect(tile('offline')).toHaveTextContent(/^Offline1$/);
    expect(screen.queryByTestId('platform-fleet.tile.offline.hint')).toBeNull();
    // the (i) of the card's heading names what decides, that the state alone makes a device usable - not its failed
    // starts - and the measurements behind the figure
    expect(screen.getByTestId('platform-fleet.tiles.head')).toContainElement(screen.getByTestId(`${FREE}.info`));
    const info = measured();
    expect(info.words).toMatch(
      /^This much of the platform is still free\. .*\(CPU, memory or disk\).* online or restricted by low capacity alone, even if starts on it keep failing\./,
    );
    expect(info.line).toMatch(/^As of .+, from the measurements of 2 devices\.$/);
  });

  it('writes the figure in German, one device in the singular and a platform with nothing free in red', async () => {
    let free = await page({ free: freeJson(38.1, { measured: 1 }), summary: { devices: 14, usable: 10 } }, 'de');
    expect(within(free).getByTestId(`${FREE}.pct`)).toHaveTextContent(/^38,1\s?% frei$/);
    expect(within(free).getByTestId(`${FREE}.usable`)).toHaveTextContent(/^10 von 14 Geräten nutzbar$/);
    expect(measured().line).toMatch(/^Stand .+, aus den Messungen von 1 Gerät\.$/);
    free = await page({ free: freeJson(0), summary: { devices: 1, usable: 0 } });
    // measured and nothing free: 0 % is a figure here
    expect(within(free).getByTestId(`${FREE}.pct`)).toHaveTextContent(/^0\.0% free$/);
    // red where it is seen: the figure, since the bar has nothing to fill
    expect(within(free).getByTestId(`${FREE}.pct`)).toHaveClass('text-red-800');
    expect(within(free).getByTestId(`${FREE}.pct.bar`).firstElementChild).toHaveStyle({ width: '0%' });
    expect(within(free).getByTestId(`${FREE}.usable`)).toHaveTextContent(/^0 of 1 device usable$/);
  });

  it.each([
    ['de', 38, /^38,0\s?% frei$/],
    ['de', 0, /^0,0\s?% frei$/],
    ['en', 100, /^100\.0% free$/],
  ] as const)('always shows the one decimal place of the figure (%s, %d)', async (locale, pct, text) => {
    const free = await page({ free: freeJson(pct) }, locale);
    expect(within(free).getByTestId(`${FREE}.pct`)).toHaveTextContent(text);
  });

  it('says plainly that there is no measurement: no bar, no 0 % and no older value', async () => {
    for (const [free, summary, usable] of [
      // no current step, a step nobody was measured in, and a hub before FLEET-FREE-CAPACITY that names neither
      [null, { usable: 1 }, '1 of 2 devices usable'],
      [freeJson(null, { measured: 0 }), { usable: 0 }, '0 of 2 devices usable'],
      [undefined, {}, null],
    ] as const) {
      const head = await page({ free, summary });
      expect(within(head).getByTestId(`${FREE}.none`)).toHaveTextContent(
        /^No measurement of the free capacity right now\.$/,
      );
      expect(within(head).queryByTestId(`${FREE}.pct`)).toBeNull();
      expect(within(head).queryByTestId(`${FREE}.pct.bar`)).toBeNull();
      expect(head).not.toHaveTextContent('%');
      expect(within(head).queryByTestId(`${FREE}.usable`)?.textContent ?? null).toBe(usable);
      // the number of devices stands once on the card: in that line, else below the first state
      expect(screen.queryByTestId('platform-fleet.tile.offline.hint')?.textContent ?? null).toBe(
        usable === null ? 'of 2 devices' : null,
      );
      expect(measured().line).toBeNull();
    }
    const german = await page({ free: null }, 'de');
    expect(german).toHaveTextContent('Zurzeit keine Messung der freien Kapazität.');
  });
});

describe('platform overview: one device', () => {
  it('shows the values of the device and its VMs in seven groups, closed unless they need attention', async () => {
    const w = await adminWorld();
    mount(w, at, `/platform/fleet/${DEVICE}`);
    const studio = await screen.findByTestId('platform-fleet.device');
    // a healthy host whose VM was set aside and whose VM raised a memory alarm: its own values stay closed (host only)
    expect(valuesToggle()).toHaveAttribute('aria-expanded', 'false');
    openDeviceValues();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^Mac Studio M5 Ultra$/);
    expect(screen.getByTestId('platform-fleet.back')).toHaveAttribute('href', '/platform/fleet');
    expect(screen.getByTestId('platform-fleet.live')).toHaveTextContent('every 15 s');
    expect(within(studio).getByRole('button', { name: 'Copy the ID of Mac Studio M5 Ultra' })).toBeInTheDocument();
    expect(within(studio).getByTestId('platform-fleet.device.kind')).toHaveTextContent('Platform device');
    // its one state, the hub's, without reasons while nothing limits it
    expect(within(studio).getAllByTestId('platform-fleet.device.status.label')).toHaveLength(1);
    expect(within(studio).getByTestId('platform-fleet.device.status.label')).toHaveTextContent(/^Online$/);
    expect(screen.queryByTestId('platform-fleet.device.reasons')).toBeNull();
    // the reachability is a value of its sample with the time of the sample, no second state
    expect(within(studio).getByTestId('platform-fleet.device.reachable.value')).toHaveTextContent(/^Reachable$/);
    expect(within(studio).getByTestId('platform-fleet.device.reachable.at')).toHaveTextContent(/^measured .+$/);
    expect(within(studio).getAllByTestId('platform-fleet.device.status.label')).toHaveLength(1);
    expect(within(studio).getByTestId('platform-fleet.device.version')).toHaveTextContent('0.1.0');
    expect(within(studio).getByTestId('platform-fleet.device.uptime')).toHaveTextContent('1 h');
    // the free capacity and the three resources with their absolute values, the time of the measurement and the hardware
    const resources = screen.getByTestId('platform-fleet.device.resources');
    expect(within(resources).getByTestId('platform-fleet.device.load.pct')).toHaveTextContent(/^25% free$/);
    expect(within(resources).getByTestId('platform-fleet.device.load.hint')).toHaveTextContent(
      /^Bound by memory, measured /,
    );
    expect(within(resources).getByTestId('platform-fleet.device.cpu')).toHaveTextContent('1.5 of 24 cores93.8% free');
    // what is free stands in a small line of its own, so the value keeps to one line
    expect(within(resources).getByTestId('platform-fleet.device.cpu.free')).toHaveTextContent(/^93\.8% free$/);
    expect(within(resources).getByTestId('platform-fleet.device.memory')).toHaveTextContent(
      '6.0 GiB of 8.0 GiB25% free',
    );
    expect(within(resources).getByTestId('platform-fleet.device.disk')).toHaveTextContent('10 GiB of 100 GiB90% free');
    expect(within(resources).getByTestId('platform-fleet.device.measured.time')).toBeInTheDocument();
    expect(within(resources).getByTestId('platform-fleet.device.cores')).toHaveTextContent('24');
    expect(within(studio).getByTestId('platform-fleet.device.network')).toHaveTextContent('total');
    // the last contact as a time for people: relative, the exact time on demand, never milliseconds
    expect(within(studio).getByTestId('platform-fleet.device.last-seen.time')).toHaveAttribute(
      'data-variant',
      'relative',
    );
    // org names are the admin's own: the hub sent none; any other is named by what it is, its ID on demand
    const orgs = within(within(studio).getByTestId('platform-fleet.device.orgs')).getAllByTestId('platform-fleet.org');
    expect(orgs.map((node) => node.dataset.kind)).toEqual(['named', 'private-of', 'team']);
    expect(orgs[0]).toHaveTextContent('DFX');
    expect(orgs[1]).toHaveTextContent('Private – Grace Hopper');
    expect(orgs[2]).toHaveTextContent(/^an organization without a readable name$/);
    expect(
      within(orgs[2]!).getByRole('button', { name: 'Copy the ID of an organization without a readable name' }),
    ).toBeInTheDocument();
    // the hub cut the orgs this device serves: the list says so
    expect(within(studio).getByTestId('platform-fleet.device.orgs-list.show-all')).toHaveAttribute(
      'href',
      `/platform/fleet/${DEVICE}/orgs`,
    );
    // the hub cut neither its VMs nor the descriptions of the organizations: no note
    expect(screen.queryByTestId('platform-fleet.vms-truncated')).toBeNull();
    expect(screen.queryByTestId('platform-fleet.orgs-truncated')).toBeNull();
    const groups = screen.getAllByTestId('platform-fleet.group');
    expect(groups.map((node) => [node.dataset.group, node.dataset.count, node.dataset.attention])).toEqual([
      ['agent', '2', 'true'],
      ['pool', '1', 'false'],
      ['work', '1', 'false'],
      ['ci', '0', 'false'],
      ['test_run', '0', 'false'],
      ['stopped', '0', 'false'],
      ['broken', '1', 'true'],
    ]);
    // the plural and the count are not "VM(s)": a name and a number
    expect(within(group('agent')).getByTestId('platform-fleet.group.vms.toggle')).toHaveTextContent(/^Agent VMs2$/);
    expect(within(group('pool')).getByTestId('platform-fleet.group.vms.toggle')).toHaveTextContent(
      /^Reserve \(pool\)1$/,
    );
    // open: the groups that need attention (a memory alarm, a VM set aside); closed: the others
    expect(
      groups.map((node) => within(node).getByTestId('platform-fleet.group.vms').getAttribute('data-open')),
    ).toEqual(['true', 'false', 'false', 'false', 'false', 'false', 'true']);
    // from `lg` the groups stand two by two, and an opened one (its disclosure `data-open` true) takes the whole width
    // of its row (#2269); jsdom applies no `:has`, so the classes and the attribute they read are checked
    const grid = screen.getByTestId('platform-fleet.groups');
    expect(grid).toHaveClass('grid', 'lg:grid-cols-2');
    expect(grid).not.toHaveClass('grid-cols-2');
    for (const node of groups) {
      expect(node.parentElement).toBe(grid);
      expect(node).toHaveClass('lg:has-[[data-open=true]]:col-span-2');
      expect(node).not.toHaveClass('col-span-2');
    }
    expect(screen.getAllByTestId('platform-fleet.vm')).toHaveLength(3);
    const vm = within(group('agent')).getAllByTestId('platform-fleet.vm')[0]!;
    // a VM is named by what it is; its state is a word, never the code; its ID is behind the copy control
    expect(within(vm).getByTestId('platform-fleet.vm.id')).toHaveTextContent(/^Agent VM$/);
    expect(within(vm).getByRole('button', { name: 'Copy the ID of Agent VM' })).toBeInTheDocument();
    expect(within(vm).getByTestId('platform-fleet.vm.state')).toHaveTextContent(/^Running$/);
    expect(within(vm).getByTestId('platform-fleet.vm.state')).toHaveAttribute('data-state', 'running');
    expect(within(vm).getByTestId('platform-fleet.vm.state')).toHaveAttribute('data-tone', 'good');
    // the memory inside the VM decides the light, not the host value; it stands on the row
    expect(within(vm).getByTestId('platform-fleet.vm.memory-state')).toHaveTextContent('Memory tight: memory pressure');
    // its values are a detail of the row
    expect(within(vm).queryByTestId('platform-fleet.vm.size')).toBeNull();
    openValues(vm);
    expect(within(vm).getByTestId('platform-fleet.vm.size')).toHaveTextContent('4 vCPU · 8.0 GiB memory · 50 GiB disk');
    // the footprint lies a little above the configured RAM: no share of values that do not fit together
    expect(within(vm).getByTestId('platform-fleet.vm.memory')).toHaveTextContent(
      /^Host \(VM process\)8\.2 GiB of 8\.0 GiB$/,
    );
    expect(within(vm).getByTestId('platform-fleet.vm.memory-state')).toHaveAttribute('data-alarms', 'pressure');
    expect(within(vm).getByTestId('platform-fleet.vm.memory.inside')).toHaveTextContent('1.0 GiB of 8.0 GiB (12.5%)');
    expect(within(vm).getByTestId('platform-fleet.vm.memory.reserve')).toHaveTextContent('820 MiB always stay free');
    expect(within(vm).getByTestId('platform-fleet.vm.memory.pressure')).toHaveTextContent('some 0.13 % · full 0 %');
    expect(within(vm).getByTestId('platform-fleet.vm.memory.oom')).toHaveTextContent('0');
    expect(within(vm).getByTestId('platform-fleet.vm.memory.swap')).toHaveTextContent('none set up');
    expect(within(vm).getByTestId('platform-fleet.vm.org')).toHaveTextContent('DFX');
    expect(within(vm).getByTestId('platform-fleet.vm.wg')).toHaveTextContent('Research');
    expect(within(vm).getByTestId('platform-fleet.vm.sessions')).toHaveTextContent('2');
    expect(within(vm).getByTestId('platform-fleet.vm.uptime')).toHaveTextContent('1 h');
    const small = within(group('agent')).getAllByTestId('platform-fleet.vm')[1]!;
    openValues(small);
    expect(within(small).getByTestId('platform-fleet.vm.size')).toHaveTextContent('– vCPU · 4.0 GiB memory · – disk');
    expect(within(small).getByTestId('platform-fleet.vm.memory')).toHaveTextContent('1.0 GiB of 4.0 GiB (25%)');
    // without values from inside the VM: no light, and it says so
    expect(within(small).queryByTestId('platform-fleet.vm.memory-state')).toBeNull();
    expect(within(small).getByTestId('platform-fleet.vm.memory.inside')).toHaveTextContent('not measured');
    const broken = within(group('broken')).getByTestId('platform-fleet.vm');
    expect(within(broken).getByTestId('platform-fleet.vm.broken')).toBeVisible();
    expect(within(broken).getByTestId('platform-fleet.vm.state')).toHaveTextContent(/^Stopped$/);
    expect(within(broken).getByTestId('platform-fleet.vm.state')).toHaveAttribute('data-tone', 'bad');
    openValues(broken);
    // an organization and a workgroup the admin cannot read: what they are in words
    expect(within(broken).getByTestId('platform-fleet.vm.org')).toHaveTextContent(
      /^Organizationan organization without a readable name$/,
    );
    expect(within(broken).getByTestId('platform-fleet.vm.wg')).toHaveTextContent(
      /^WorkgroupWorkgroup without a readable name$/,
    );
    // a closed group opens on request, and the address says so
    openGroup('pool');
    const pool = within(group('pool')).getByTestId('platform-fleet.vm');
    expect(within(pool).getByTestId('platform-fleet.vm.id')).toHaveTextContent(/^Reserve VM$/);
    expect(within(pool).getByTestId('platform-fleet.vm.state')).toHaveTextContent(/^Pool$/);
    expect(within(pool).getByTestId('platform-fleet.vm.state')).toHaveAttribute('data-tone', 'neutral');
    openValues(pool);
    expect(within(pool).getByTestId('platform-fleet.vm.org')).toHaveTextContent('none');
    expect(within(pool).getByTestId('platform-fleet.vm.wg')).toHaveTextContent('none');
    openGroup('work');
    const work = within(group('work')).getByTestId('platform-fleet.vm');
    expect(within(work).getByTestId('platform-fleet.vm.id')).toHaveTextContent(/^Work VM$/);
    openValues(work);
    // the session of a work VM: its ID only behind the copy control
    expect(within(work).getByTestId('platform-fleet.vm.session')).toHaveTextContent(/^Sessionone session$/);
    expect(within(work).getByRole('button', { name: 'Copy the ID of one session' })).toBeInTheDocument();
    expect(within(work).getByTestId('platform-fleet.vm.org')).toHaveTextContent('Private – Grace Hopper');
    openGroup('ci');
    expect(within(group('ci')).getByTestId('platform-fleet.group.empty')).toHaveTextContent('as soon as a runner');
    openGroup('stopped');
    expect(within(group('stopped')).getByTestId('platform-fleet.group.empty')).toHaveTextContent('None.');
    // no ID anywhere on the page, and no raw state
    expect(screen.getByTestId('platform-fleet.device.screen').textContent).not.toMatch(UUID);
    // (the group "Reserve (pool)" is named so by the catalog; the state of its VM reads "Pool")
    expect(screen.getByTestId('platform-fleet.device.screen').textContent).not.toMatch(/vm-0000|\brunning\b/);
  });

  it('names what each CI and test VM carries, why work waits, and counts tests apart from work', async () => {
    const w = await orgWorld();
    role(w, 'operator');
    setProfile(w.store, { orgs: [{ org_id: w.org, default_wg: w.org, private: false }] });
    const check = { check: 'light', check_id: 'ck-0123456789ab' };
    // as the hub sends it: the image an index into `images`, the core cap once in `assignment_cap`
    const assignment = (role: string, activity: string, ci: unknown = null) => ({
      role,
      image: 0,
      activity,
      reported_at: new Date().toISOString(),
      ci,
    });
    const counts = { starting: 0, executing: 0, idle: 0, unknown: 0 };
    const body = fleetBody(w, {
      devices: [
        deviceJson({
          org_ids: [w.org],
          group_counts: { agent: 0, pool: 0, work: 2, ci: 2, test_run: 1, stopped: 0, broken: 0 },
          vm_queue: {
            waiting: { session: 0, work: 2, ci: 1 },
            reasons: { memory: 2, none: 1 },
            oldest_since: new Date().toISOString(),
            reported_at: new Date().toISOString(),
          },
        }),
      ],
      vms: [
        vmJson('wvm-c1000003', {
          kind: 'work',
          group: 'work',
          session_id: OWNER,
          task_id: OWNER,
          assignment: assignment('task', 'idle'),
        }),
        // a VM of an older runner: it reported no assignment, so neither role, image nor activity is known
        vmJson('wvm-c1000005', {
          kind: 'work',
          group: 'work',
          session_id: OWNER,
          task_id: OWNER,
          assignment: { role: null, image: null, activity: 'unknown', reported_at: null, ci: null },
        }),
        vmJson('wvm-c1000001', {
          kind: 'ci',
          group: 'ci',
          session_id: OWNER,
          task_id: OWNER,
          assignment: assignment('ci', 'executing', check),
        }),
        vmJson('wvm-c1000004', {
          kind: 'ci',
          group: 'ci',
          session_id: OWNER,
          task_id: OWNER,
          assignment: assignment('ci', 'starting', check),
        }),
        vmJson('wvm-c1000002', {
          kind: 'test_run',
          group: 'test_run',
          session_id: OWNER,
          task_id: OWNER,
          assignment: assignment('run', 'executing'),
        }),
      ],
      summary: {
        devices: 1,
        online: 1,
        paused: 0,
        vms: 5,
        memory_alarms: 0,
        active_vms: 4,
        active_sessions: 0,
        test_vms: { ci: 2, test_run: 1 },
        active_test_vms: { ci: 2, test_run: 1 },
      },
      images: ['work-2026.12.20'],
      assignment_cap: { cpus_max: 1, roles: ['browser', 'session', 'task'] },
      // the hub names the pull request of one check for the reader's own organization; the other it keeps none for;
      // the third belongs to a VM of another session that drew the same ID as the starting one: never shown on it
      ci_pulls: [
        { vm_id: 'wvm-c1000001', session_id: OWNER, sha: 'c'.repeat(40), repo: 'dfxswiss/agent', number: 1888 },
        { vm_id: 'wvm-c1000004', session_id: OWNER, sha: 'd'.repeat(40), repo: null, number: null },
        {
          vm_id: 'wvm-c1000004',
          session_id: '01930099-0000-7000-8000-000000000099',
          sha: 'e'.repeat(40),
          repo: 'dfxswiss/other',
          number: 7,
        },
      ],
      work_state: {
        queued: 4,
        waiting_for_vm: { session: 0, work: 2, ci: 1 },
        queues_unknown: 0,
        vms: {
          work: { ...counts, idle: 1, unknown: 1 },
          ci: { ...counts, executing: 1, starting: 1 },
          test_run: { ...counts, executing: 1 },
        },
      },
      hardware_total: {
        devices: 1,
        cpus: 24,
        cpus_devices: 1,
        memory_total_mib: 8192,
        memory_devices: 1,
        pool_ready: 2,
      },
    });
    w.client.on(GET, () => body);
    // the overview keeps its six figures (C14); what the work does now stands in the lines of their tiles: executing
    // work, queued at the hub, waiting for a VM; the warm pool; the tests apart, never counted as work
    const { router } = mount(w, at, '/platform/fleet');
    await screen.findByTestId('platform-fleet.tile.active.hint');
    // every listed device has a fresh queue: the counts stand alone
    expect(screen.getByTestId('platform-fleet.tile.active.hint')).toHaveTextContent(
      /work executing: 0 · queued: 4 · waiting for a VM - work: 2, CI: 1, sessions: 0$/,
    );
    expect(screen.getByTestId('platform-fleet.tile.vms.hint')).toHaveTextContent(
      /^warm pool ready: 2 · CI: 2 · test run: 1 · active: 2 \/ 1 · executing - CI: 1 · test run: 1$/,
    );
    for (const gone of ['queued', 'executing', 'pool-ready'])
      expect(screen.queryByTestId(`platform-fleet.tile.${gone}`)).toBeNull();
    expect(
      within(screen.getByTestId('platform-fleet.tiles')).getAllByTestId(/^platform-fleet\.tile\.[a-z-]+$/),
    ).toHaveLength(6);
    // the device: which VM carries which check of which pull request, and why work waits there - in the one place of
    // its queue, beside the VMs waiting (E-61)
    await act(() => router.navigate(`/platform/fleet/${DEVICE}`));
    await screen.findByTestId('platform-fleet.device');
    openDeviceValues();
    expect(screen.queryByTestId('platform-fleet.device.vm-queue')).toBeNull();
    expect(screen.getByTestId('platform-fleet.device.room.queued.kinds')).toHaveTextContent(
      'waiting for a VM - work: 2, CI: 1, sessions: 0 · reasons - memory: 2, no reason yet: 1',
    );
    // the queue's two times as the hub sends them
    expect(screen.getByTestId('platform-fleet.device.room.queued.oldest')).toHaveTextContent('oldest waiting since');
    expect(screen.getByTestId('platform-fleet.device.room.queued.oldest.time')).toBeInTheDocument();
    expect(screen.getByTestId('platform-fleet.device.room.queued.reported')).toHaveTextContent('queue reported');
    expect(screen.getByTestId('platform-fleet.device.room.queued.reported.time')).toBeInTheDocument();
    openGroup('ci');
    const [running, starting] = within(group('ci')).getAllByTestId('platform-fleet.vm');
    expect(within(running!).getByTestId('platform-fleet.vm.activity')).toHaveTextContent(/^Executing$/);
    expect(within(running!).getByTestId('platform-fleet.vm.check')).toHaveTextContent('dfxswiss/agent #1888 · light');
    // the hub knows no pull request with that head: the check alone, never a guess
    expect(within(starting!).getByTestId('platform-fleet.vm.activity')).toHaveTextContent(/^Starting$/);
    expect(within(starting!).getByTestId('platform-fleet.vm.check')).toHaveTextContent(/^Check light$/);
    openValues(running!);
    expect(within(running!).getByTestId('platform-fleet.vm.role')).toHaveTextContent('CI check');
    expect(within(running!).getByTestId('platform-fleet.vm.image')).toHaveTextContent('work-2026.12.20');
    expect(within(running!).getByTestId('platform-fleet.vm.task')).toHaveTextContent('Task');
    // the time of the report the values come from
    expect(within(running!).getByTestId('platform-fleet.vm.reported')).toHaveTextContent('Reported');
    expect(within(running!).getByTestId('platform-fleet.vm.reported.time')).toBeInTheDocument();
    openGroup('work');
    const [work, older] = within(group('work')).getAllByTestId('platform-fleet.vm');
    expect(within(work!).getByTestId('platform-fleet.vm.activity')).toHaveTextContent(/^Idle$/);
    openValues(work!);
    expect(within(work!).getByTestId('platform-fleet.vm.cpus-max')).toHaveTextContent('1');
    // the older runner's VM: what it does is not known, shown neutral; no role and no image, never a guess
    const unknown = within(older!).getByTestId('platform-fleet.vm.activity');
    expect(unknown).toHaveTextContent(/^Not known$/);
    expect(unknown).toHaveAttribute('data-tone', 'neutral');
    openValues(older!);
    expect(within(older!).getByTestId('platform-fleet.vm.role')).toHaveTextContent('Not known');
    expect(within(older!).getByTestId('platform-fleet.vm.image')).toHaveTextContent('Not known');
    expect(within(older!).getByTestId('platform-fleet.vm.reported')).toHaveTextContent('Not known');
    expect(within(older!).queryByTestId('platform-fleet.vm.reported.time')).toBeNull();
  });

  it('names the devices without a fresh queue in the line of waiting starts, never a complete count or zero', async () => {
    const w = await adminWorld();
    const counts = { starting: 0, executing: 0, idle: 0, unknown: 0 };
    const state = (unknown: number) => ({
      queued: 0,
      waiting_for_vm: { session: 0, work: 0, ci: 0 },
      queues_unknown: unknown,
      vms: { work: counts, ci: counts, test_run: counts },
    });
    const summary = { ...EMPTY_SUMMARY, devices: 3, online: 3, active_sessions: 0 };
    w.client.on(GET, () => fleetBody(w, { summary, work_state: state(1) }));
    mount(w, at, '/platform/fleet');
    await screen.findByTestId('platform-fleet.tile.active.hint');
    expect(screen.getByTestId('platform-fleet.tile.active.hint')).toHaveTextContent(
      /waiting for a VM - work: 0, CI: 0, sessions: 0 · VM queue not known on 1 device$/,
    );
    cleanup();
    w.client.on(GET, () => fleetBody(w, { summary, work_state: state(3) }));
    mount(w, at, '/platform/fleet');
    await screen.findByTestId('platform-fleet.tile.active.hint');
    expect(screen.getByTestId('platform-fleet.tile.active.hint')).toHaveTextContent(
      /· VM queue not known on 3 devices$/,
    );
  });

  it('keeps the lines of an older hub without the work state to what it sends', async () => {
    const w = await adminWorld();
    // test VMs but no active ones and no work state: the tests line alone, the active tile names its one active VM
    const summary = {
      ...EMPTY_SUMMARY,
      devices: 1,
      online: 1,
      active_sessions: 2,
      active_vms: 1,
      test_vms: { ci: 1, test_run: 0 },
    };
    w.client.on(GET, () => fleetBody(w, { summary }));
    mount(w, at, '/platform/fleet');
    await screen.findByTestId('platform-fleet.tile.vms.hint');
    // no warm pool figure from an older hub, never "warm pool ready: 0": the line of the VMs tile names only the tests
    expect(screen.getByTestId('platform-fleet.tile.vms.hint')).toHaveTextContent(
      /^CI: 1 · test run: 0 · active: 0 \/ 0$/,
    );
    expect(screen.getByTestId('platform-fleet.tile.active.hint')).toHaveTextContent(/^1 active VM$/);
    // an older hub without `states`: each state tile is not known, never a zero it did not count
    for (const state of ['offline', 'paused', 'restricted', 'online']) {
      expect(within(tile(state)).getByText('–')).toBeInTheDocument();
    }
    cleanup();
    // no active VMs sent either: the active tile has no line at all
    w.client.on(GET, () => fleetBody(w, { summary: { ...summary, active_vms: undefined } }));
    mount(w, at, '/platform/fleet');
    await screen.findByTestId('platform-fleet.tile.active');
    expect(screen.queryByTestId('platform-fleet.tile.active.hint')).toBeNull();
  });

  it('shows a fresh device queue without a reason as its counts alone', async () => {
    const w = await adminWorld();
    const queue = {
      waiting: { session: 1, work: 0, ci: 0 },
      reasons: {},
      oldest_since: null,
      reported_at: new Date().toISOString(),
    };
    w.client.on(GET, () => fleetBody(w, { devices: [deviceJson({ org_ids: [w.org], vm_queue: queue })] }));
    mount(w, at, `/platform/fleet/${DEVICE}`);
    await screen.findByTestId('platform-fleet.device');
    openDeviceValues();
    expect(screen.getByTestId('platform-fleet.device.room.queued.kinds')).toHaveTextContent(
      /^waiting for a VM - work: 0, CI: 0, sessions: 1$/,
    );
    // no start waits long enough to have an oldest time: only the report time
    expect(screen.queryByTestId('platform-fleet.device.room.queued.oldest')).toBeNull();
    expect(screen.getByTestId('platform-fleet.device.room.queued.reported.time')).toBeInTheDocument();
  });

  it('opens a group by its address and filters the VMs by state', async () => {
    const w = await adminWorld();
    const { router } = mount(w, at, `/platform/fleet/${DEVICE}?pool=1&broken=0`);
    await screen.findByTestId('platform-fleet.device');
    const open = () =>
      screen
        .getAllByTestId('platform-fleet.group')
        .filter((node) => within(node).getByTestId('platform-fleet.group.vms').getAttribute('data-open') === 'true')
        .map((node) => node.dataset.group);
    expect(open()).toEqual(['agent', 'pool']);
    // the filter by state names every state of a VM in words, also one no VM of the page has
    const state = screen.getByLabelText('State');
    expect(
      within(state)
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['All', ...VM_STATES.map((name) => createI18n('en').t(`monitoring.vm-state.${name}`))]);
    fireEvent.change(state, { target: { value: 'stopped' } });
    expect(address(router)).toBe(`/platform/fleet/${DEVICE}?pool=1&broken=0&state=stopped`);
    // a group with a match opens unless the address closes it; its count says how many of its VMs match, as the hub
    // counts them
    await waitFor(() =>
      expect(within(group('broken')).getByTestId('platform-fleet.group.vms.toggle')).toHaveTextContent(
        /^Set aside1 of 1$/,
      ),
    );
    expect(within(group('agent')).getByTestId('platform-fleet.group.vms.toggle')).toHaveTextContent('0 of 2');
    expect(within(group('agent')).getByTestId('platform-fleet.group.none')).toHaveTextContent(
      'No entry matches this selection.',
    );
    fireEvent.click(screen.getByTestId('platform-fleet.vms.filter.reset'));
    await waitFor(() => expect(open()).toEqual(['agent', 'pool']));
    // the page reads the first VMs of each group alone: the search over all of them is on their list page, with the
    // state taken along
    expect(screen.queryByRole('searchbox', { name: 'Search VMs' })).toBeNull();
    const search = screen.getByTestId('platform-fleet.vms.search-all');
    expect(search).toHaveTextContent('Search VMs');
    // on the line of the filter, not on one of its own (the height C2)
    expect(search.parentElement).toBe(screen.getByTestId('platform-fleet.vms.tools'));
    expect(search.previousElementSibling).toBe(screen.getByTestId('platform-fleet.vms.filter'));
    expect(search).toHaveAttribute('href', `/platform/fleet/${DEVICE}/vms`);
    fireEvent.change(state, { target: { value: 'running' } });
    expect(search).toHaveAttribute('href', `/platform/fleet/${DEVICE}/vms?state=running`);
    await waitFor(() => expect(open()).toEqual(['agent', 'pool', 'work']));
  });

  it('marks the groups while the hub answers another state, and names no number of the state before', async () => {
    const w = await adminWorld();
    const answer = w.client.routes.get(GET)!;
    mount(w, at, `/platform/fleet/${DEVICE}?state=stopped`);
    await screen.findByTestId('platform-fleet.device');
    const line = (name: string) => within(group(name)).getByTestId('platform-fleet.group.vms.toggle');
    expect(line('broken')).toHaveTextContent('1 of 1');
    expect(group('broken')).toHaveAttribute('aria-busy', 'false');
    let release: () => void = () => undefined;
    const wait = new Promise<void>((resolve) => (release = resolve));
    w.client.on(GET, async (...sent) => {
      await wait;
      return answer(...sent);
    });
    fireEvent.change(screen.getByLabelText('State'), { target: { value: 'running' } });
    await waitFor(() => expect(group('broken')).toHaveAttribute('aria-busy', 'true'));
    // the group itself has one VM, whatever the state; how many match is not known yet
    expect(line('broken')).toHaveTextContent(/^Set aside1$/);
    // a group with a warning is open: it shows no VM of the state before
    expect(within(group('agent')).getByTestId('platform-fleet.group.pending')).toHaveTextContent('Loading');
    expect(within(group('agent')).queryByTestId('platform-fleet.group.none')).toBeNull();
    expect(within(group('agent')).queryAllByTestId('platform-fleet.vm')).toHaveLength(0);
    release();
    await waitFor(() => expect(group('broken')).toHaveAttribute('aria-busy', 'false'));
    expect(line('broken')).toHaveTextContent('0 of 1');
    expect(screen.queryByTestId('platform-fleet.group.pending')).toBeNull();
  });

  it('says above the device which VMs and organizations the hub cut, never which devices', async () => {
    const w = await adminWorld();
    // the VMs and the organizations a cut concerns are listed only on this page: it says so, as the lists of the
    // devices do
    w.client.on(GET, () => fleetBody(w, { devices_truncated: true, vms_truncated: true, orgs_truncated: true }));
    mount(w, at, `/platform/fleet/${DEVICE}`);
    const studio = await screen.findByTestId('platform-fleet.device');
    const vms = screen.getByTestId('platform-fleet.vms-truncated');
    const orgs = screen.getByTestId('platform-fleet.orgs-truncated');
    expect(vms).toHaveTextContent(/^The hub did not send every VM\.$/);
    expect(orgs).toHaveTextContent('without a readable name');
    // the notes stand above the values and the groups they explain
    for (const note of [vms, orgs])
      expect(note.compareDocumentPosition(studio) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // the cut of the device list is a note of the lists of devices, not of one device
    expect(screen.queryByTestId('platform-fleet.devices-truncated')).toBeNull();
  });

  it('shows the first VMs of a group and leads to all of them; a state it does not know in words', async () => {
    const w = await adminWorld();
    const vms = Array.from({ length: VM_FIRST + 9 }, (_, index) =>
      vmJson(`vm-${String(index).padStart(8, '0')}`, { state: index === 0 ? 'hibernating' : 'assigning' }),
    );
    w.client.on(GET, () => ({
      devices: [deviceJson({ group_counts: { ...NO_GROUPS, agent: vms.length } })],
      vms,
      orgs: [],
      summary: { ...EMPTY_SUMMARY, devices: 1, online: 1, vms: vms.length },
    }));
    mount(w, at, `/platform/fleet/${DEVICE}?agent=1`);
    await screen.findByTestId('platform-fleet.device');
    const agents = () => within(group('agent'));
    // few rows, so a device whose groups need attention still fits a calm page, and one way to the rest
    expect(agents().getAllByTestId('platform-fleet.vm')).toHaveLength(VM_FIRST);
    const all = () => agents().getByTestId('platform-fleet.vms.agent.show-all');
    expect(all()).toHaveTextContent(`Show all ${VM_FIRST + 9}`);
    expect(all()).toHaveAttribute('href', `/platform/fleet/${DEVICE}/vms?group=agent`);
    const [odd, busy] = agents().getAllByTestId('platform-fleet.vm.state');
    expect(odd).toHaveTextContent(/^Another state$/);
    expect(odd).toHaveAttribute('data-tone', 'neutral');
    expect(busy).toHaveTextContent(/^Assigning$/);
    expect(busy).toHaveAttribute('data-tone', 'busy');
    // the organization of the fixture is not the admin's and the hub did not describe it
    openValues(agents().getAllByTestId('platform-fleet.vm')[0]!);
    expect(agents().getAllByTestId('platform-fleet.org')[0]).toHaveAttribute('data-kind', 'team');
    // the state chosen goes along, and the link names the hub's number of the VMs in it
    fireEvent.change(screen.getByLabelText('State'), { target: { value: 'assigning' } });
    await waitFor(() => expect(all()).toHaveTextContent(`Show all ${VM_FIRST + 8}`));
    expect(agents().getAllByTestId('platform-fleet.vm')).toHaveLength(VM_FIRST);
    const target = new URL(all().getAttribute('href')!, 'https://hub.invalid');
    expect(target.pathname).toBe(`/platform/fleet/${DEVICE}/vms`);
    expect(Object.fromEntries(target.searchParams)).toEqual({ group: 'agent', state: 'assigning' });
  });

  it('lists every VM of a device page by page under the group and the state, searched by what a row says', async () => {
    const w = await adminWorld();
    const page = (vms: unknown[], next: string | null) => ({
      part: 'vms',
      vms,
      orgs: [{ org_id: w.org, private: false, owner_id: null }],
      images: [],
      ci_pulls: [],
      next_before: next,
      total: 3,
    });
    w.client.on(GET, (_body, target) => {
      const query = new URL(`https://hub.invalid${target}`).searchParams;
      return query.has('before')
        ? page([vmJson('vm-00000003', { org_id: null, wg_id: null })], null)
        : page(
            [vmJson('vm-00000001', { org_id: w.org }), vmJson('vm-00000002', { org_id: null, wg_id: null })],
            'next',
          );
    });
    const { router } = mount(w, at, `/platform/fleet/${DEVICE}/vms?group=agent&state=running`);
    expect(await screen.findAllByTestId('platform-fleet.vm')).toHaveLength(2);
    // the hub filters the device's VMs; the whole overview is not read for them
    const asked = () => w.client.of(GET).map((call) => new URL(`https://hub.invalid${call.target}`).searchParams);
    expect(Object.fromEntries(asked()[0]!)).toEqual({
      part: 'vms',
      device: DEVICE,
      limit: '100',
      group: 'agent',
      state: 'running',
      sort: 'kind',
    });
    expect(screen.getByTestId('platform-fleet.vms.all.back')).toHaveAttribute('href', `/platform/fleet/${DEVICE}`);
    readOn('platform-fleet.vms.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('platform-fleet.vm')).toHaveLength(3));
    expect(asked().at(-1)!.get('before')).toBe('next');
    // the search matches the name of the organization, which only the client reads
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search VMs' }), { target: { value: 'dfx' } });
    await waitFor(() => expect(screen.getAllByTestId('platform-fleet.vm')).toHaveLength(1));
    expect(address(router)).toContain('group=agent');
  });

  it('shows the core limit of a VM the page of its device does not list', async () => {
    const w = await adminWorld();
    const assignment = { role: 'task', image: 0, activity: 'idle', reported_at: new Date().toISOString(), ci: null };
    w.client.on(GET, () => ({
      part: 'vms',
      vms: [vmJson('wvm-c1000011', { kind: 'work', group: 'work', session_id: OWNER, task_id: OWNER, assignment })],
      orgs: [],
      images: ['work-2026.12.20'],
      ci_pulls: [],
      assignment_cap: { cpus_max: 1, roles: ['browser', 'session', 'task'] },
      next_before: null,
      total: 1,
    }));
    mount(w, at, `/platform/fleet/${DEVICE}/vms?group=work`);
    openValues(await screen.findByTestId('platform-fleet.vm'));
    expect(screen.getByTestId('platform-fleet.vm.cpus-max')).toHaveTextContent(/1$/);
  });

  it('shows ten organizations of a device and leads to the page of all, read page by page', async () => {
    const w = await adminWorld();
    const id = (index: number) => `01930001-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`;
    const org = (index: number) => ({ org_id: index === 0 ? w.org : id(index), private: false, owner_id: null });
    const all = Array.from({ length: 12 }, (_, index) => org(index));
    w.client.on(GET, (_body, target) => {
      const query = new URL(`https://hub.invalid${target}`).searchParams;
      if (query.get('part') !== 'orgs')
        return {
          devices: [
            deviceJson({
              org_ids: all.slice(0, 10).map((item) => item.org_id),
              org_ids_truncated: true,
              orgs_total: 12,
            }),
          ],
          vms: [],
          orgs: all.slice(0, 10),
          summary: { ...EMPTY_SUMMARY, devices: 1, online: 1 },
        };
      const page = { part: 'orgs', total: 12 };
      return query.has('before')
        ? { ...page, orgs: all.slice(10), next_before: null }
        : { ...page, orgs: all.slice(0, 10), next_before: 'next' };
    });
    mount(w, at, `/platform/fleet/${DEVICE}`);
    await screen.findByTestId('platform-fleet.device.values.toggle');
    openDeviceValues();
    const orgs = within(screen.getByTestId('platform-fleet.device.orgs'));
    expect(orgs.getAllByTestId('platform-fleet.org')).toHaveLength(10);
    const link = orgs.getByTestId('platform-fleet.device.orgs-list.show-all');
    expect(link).toHaveTextContent('Show all 12');
    fireEvent.click(link);
    await waitFor(() => expect(screen.getAllByTestId('platform-fleet.org-row')).toHaveLength(10));
    readOn('platform-fleet.orgs.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('platform-fleet.org-row')).toHaveLength(12));
    // the search matches the name this admin reads
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search organizations' }), { target: { value: 'dfx' } });
    await waitFor(() => expect(screen.getAllByTestId('platform-fleet.org-row')).toHaveLength(1));
    expect(screen.getByTestId('platform-fleet.orgs.all.back')).toHaveAttribute('href', `/platform/fleet/${DEVICE}`);
  });

  /** The pages of the VMs and the organizations of a device as the hub orders them; `knows` false: a hub of before. */
  const orderedPages = (knows: boolean) => (_body: unknown, target: string) => {
    const query = new URL(`https://hub.invalid${target}`).searchParams;
    const sort = query.get('sort');
    if (!knows && sort !== null) throw new HubError('request_invalid', 400, { pointers: ['/sort'] });
    const none = { org_id: null, wg_id: null };
    const vms = [vmJson('vm-00000001', none), vmJson('vm-00000002', none)];
    const orgs = [
      { org_id: PRIVATE, private: true, owner_id: OWNER },
      { org_id: TEAM, private: false, owner_id: null },
    ];
    if (sort === 'memory') vms.reverse();
    if (sort === 'newest') orgs.reverse();
    return query.get('part') === 'vms'
      ? { part: 'vms', vms, orgs: [], images: [], ci_pulls: [], next_before: null, total: 2 }
      : { part: 'orgs', orgs, next_before: null, total: 2 };
  };

  it('orders the VMs of a device by their stored use of memory, and its organizations from both ends', async () => {
    const w = await adminWorld();
    w.client.on(GET, orderedPages(true));
    const { router } = mount(w, at, `/platform/fleet/${DEVICE}/vms`);
    const vms = () => screen.queryAllByTestId('platform-fleet.vm').map((node) => node.dataset.vm);
    await waitFor(() => expect(vms()).toEqual(['vm-00000001', 'vm-00000002']));
    fireEvent.change(await screen.findByTestId('platform-fleet.vms.all.sort'), { target: { value: 'memory' } });
    await waitFor(() => expect(vms()).toEqual(['vm-00000002', 'vm-00000001']));
    const last = () => new URL(`https://hub.invalid${w.client.of(GET).at(-1)!.target}`).searchParams;
    expect([last().get('sort'), last().get('dir')]).toEqual(['memory', 'desc']);
    await act(async () => router.navigate(`/platform/fleet/${DEVICE}/orgs`));
    const sort = await screen.findByTestId('platform-fleet.orgs.all.sort');
    expect(last().get('sort')).toBe('oldest');
    // the private organization is named by its person
    const named = () => screen.getAllByTestId('platform-fleet.org-row').map((row) => /grace/i.test(row.textContent!));
    await waitFor(() => expect(named()).toEqual([true, false]));
    fireEvent.change(sort, { target: { value: 'newest' } });
    await waitFor(() => expect(named()).toEqual([false, true]));
    expect(last().get('sort')).toBe('newest');
  });

  it('lists the VMs and the organizations of an older hub and offers no order then', async () => {
    const w = await adminWorld();
    w.client.on(GET, orderedPages(false));
    const { router } = mount(w, at, `/platform/fleet/${DEVICE}/vms?sort=memory`);
    expect(await screen.findAllByTestId('platform-fleet.vm')).toHaveLength(2);
    expect(screen.queryByTestId('platform-fleet.vms.all.sort')).toBeNull();
    await act(async () => router.navigate(`/platform/fleet/${DEVICE}/orgs`));
    expect(await screen.findAllByTestId('platform-fleet.org-row')).toHaveLength(2);
    expect(screen.queryByTestId('platform-fleet.orgs.all.sort')).toBeNull();
  });

  it('says that a device has no such VM, and names a failed read of them with its code on request', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => ({ part: 'vms', vms: [], orgs: [], images: [], ci_pulls: [], next_before: null, total: 0 }));
    mount(w, at, `/platform/fleet/${DEVICE}/vms`);
    expect(await screen.findByTestId('platform-fleet.vms.none')).toHaveTextContent('None.');
    cleanup();
    const failing = await adminWorld();
    failing.client.on(GET, () => {
      throw new HubError('unavailable', 503);
    });
    mount(failing, at, `/platform/fleet/${DEVICE}/vms`);
    expect(await screen.findByTestId('platform-fleet.vms.failed')).toHaveTextContent('could not be read');
    expect(screen.queryByTestId('platform-fleet.vms.none')).toBeNull();
    // the read can be tried again in place
    failing.client.on(GET, () => ({
      part: 'vms',
      vms: [vmJson('vm-00000001', { org_id: null, wg_id: null })],
      orgs: [],
      images: [],
      ci_pulls: [],
      next_before: null,
      total: 1,
    }));
    fireEvent.click(screen.getByTestId('platform-fleet.vms.reload'));
    expect(await screen.findByTestId('platform-fleet.vm')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.vms.failed')).toBeNull();
  });

  it('finds a VM by the person of its private organization, and reads the VMs again once the page is shown', async () => {
    const w = await adminWorld();
    const vms = [vmJson('vm-00000001', { org_id: PRIVATE }), vmJson('vm-00000002', { org_id: TEAM })];
    w.client.on(GET, () => ({
      part: 'vms',
      vms: [...vms],
      orgs: [
        { org_id: PRIVATE, private: true, owner_id: OWNER },
        { org_id: TEAM, private: false, owner_id: null },
      ],
      images: [],
      ci_pulls: [],
      next_before: null,
      total: vms.length,
    }));
    mount(w, at, `/platform/fleet/${DEVICE}/vms`);
    const shown = () => screen.getAllByTestId('platform-fleet.vm').map((node) => node.dataset.vm);
    await waitFor(() => expect(shown()).toEqual(['vm-00000001', 'vm-00000002']));
    // a VM started meanwhile
    vms.push(vmJson('vm-00000003', { org_id: PRIVATE }));
    act(() => void document.dispatchEvent(new Event('visibilitychange')));
    await waitFor(() => expect(shown()).toEqual(['vm-00000001', 'vm-00000002', 'vm-00000003']));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search VMs' }), { target: { value: 'grace' } });
    await waitFor(() => expect(shown()).toEqual(['vm-00000001', 'vm-00000003']));
  });

  it('reads the organizations again after a failure, and finds one by its person or by its ID', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => {
      throw new HubError('unavailable', 503);
    });
    mount(w, at, `/platform/fleet/${DEVICE}/orgs`);
    expect(await screen.findByTestId('platform-fleet.orgs.failed')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.orgs.none')).toBeNull();
    w.client.on(GET, () => ({
      part: 'orgs',
      orgs: [
        { org_id: PRIVATE, private: true, owner_id: OWNER },
        { org_id: TEAM, private: false, owner_id: null },
      ],
      next_before: null,
      total: 2,
    }));
    fireEvent.click(screen.getByTestId('platform-fleet.orgs.reload'));
    const rows = () => screen.getAllByTestId('platform-fleet.org-row');
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(screen.queryByTestId('platform-fleet.orgs.failed')).toBeNull();
    const search = screen.getByRole('searchbox', { name: 'Search organizations' });
    fireEvent.change(search, { target: { value: 'grace' } });
    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(rows()[0]).toHaveTextContent('Private – Grace Hopper');
    // an organization without a name for this admin is found by its ID alone
    fireEvent.change(search, { target: { value: TEAM } });
    await waitFor(() => expect(rows()[0]).not.toHaveTextContent('Grace Hopper'));
    expect(rows()).toHaveLength(1);
  });

  it('shows a device the admin cannot name, owned by a private organization, never seen and without values', async () => {
    const w = await adminWorld();
    w.client.on(GET, () =>
      fleetBody(w, {
        orgs: [{ org_id: PRIVATE, private: true, owner_id: null }],
      }),
    );
    mount(w, at, `/platform/fleet/${OTHER_DEVICE}`);
    const other = await screen.findByTestId('platform-fleet.device');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Device without a readable name');
    expect(within(other).getByTestId('platform-fleet.device.kind')).toHaveTextContent('Device of an organization');
    // one state, offline; its reasons in words, each on a line, since when where the hub names it
    expect(within(other).getAllByTestId('platform-fleet.device.status.label')).toHaveLength(1);
    expect(within(other).getByTestId('platform-fleet.device.status.label')).toHaveTextContent(/^Offline$/);
    const reasons = within(other).getByRole('list', { name: 'Why the device has this state' });
    expect(
      within(reasons)
        .getAllByRole('listitem')
        .map((item) => item.dataset.code),
    ).toEqual(['offline', 'paused', 'not_active', 'capacity_low']);
    expect(within(reasons).getAllByRole('listitem')[1]).toHaveTextContent(/^Paused for new sessions, since .+$/);
    // the device state behind `not_active`: waiting for certification, apart from decertified
    expect(within(reasons).getAllByRole('listitem')[2]).toHaveTextContent(
      /^Its device state is not active: Waiting for certification$/,
    );
    for (const gone of ['state', 'online', 'capacity-low']) {
      expect(within(other).queryByTestId(`platform-fleet.device.${gone}`)).toBeNull();
    }
    // without a sample its reachability is not known, never reachable or unreachable
    expect(within(other).getByTestId('platform-fleet.device.reachable')).toHaveTextContent(/^ReachabilityNot known$/);
    // no figure and no sample: not known and dashes, never a figure of the page's own
    expect(within(other).getByTestId('platform-fleet.device.load')).toHaveTextContent(/^Free capacityNot known$/);
    expect(within(other).getByTestId('platform-fleet.device.measured')).toHaveTextContent(/^MeasuredNot known$/);
    expect(within(other).getByTestId('platform-fleet.device.last-seen')).toHaveTextContent('Never seen');
    expect(within(other).getByTestId('platform-fleet.device.cpu')).toHaveTextContent('– of 24 cores');
    expect(within(other).getByTestId('platform-fleet.device.orgs')).toHaveTextContent('Belongs to');
    // a private organization whose owner the admin does not know
    expect(within(other).getByTestId('platform-fleet.org')).toHaveAttribute('data-kind', 'private');
    expect(within(other).getByTestId('platform-fleet.org')).toHaveTextContent(
      /^a private organization of another person$/,
    );
    expect(screen.getAllByTestId('platform-fleet.group.vms').map((node) => node.dataset.open)).toEqual(
      Array.from({ length: 7 }, () => 'false'),
    );
    expect(screen.getByTestId('platform-fleet.device.screen').textContent).not.toMatch(UUID);
  });

  it('shows what is free of the CPU by the load measurement where the sample has none, the free disk and the features that differ', async () => {
    const now = new Date().toISOString();
    const old = new Date(Date.now() - 3_600_000).toISOString();
    // the hub's load measurement of the device (`load`, E-71): 17 % of its CPU in use
    const load = (measured_at: string, fresh: boolean) => ({
      score_pct: 40,
      cpu_pct: 17,
      memory_pct: 40,
      measured_at,
      fresh,
    });
    const page = async (extra: Record<string, unknown>, locale: 'de' | 'en' = 'en') => {
      cleanup();
      const w = await orgWorld();
      role(w, 'operator');
      w.client.on(GET, () => ({
        devices: [deviceJson({ org_ids: [], ...extra })],
        vms: [],
        orgs: [],
        summary: { ...EMPTY_SUMMARY, devices: 1, online: 1 },
      }));
      mount(w, at, `/platform/fleet/${DEVICE}`, {}, locale);
      return screen.findByTestId('platform-fleet.device');
    };
    const noCpu = (ts: string) => sample(ts, { cpu_ratio: null });
    // a current sample without CPU and a fresh load measurement: its CPU with the time of that measurement, current
    let device = await page({
      latest: noCpu(now),
      cpu_share: null,
      load: load(now, true),
      disk_free_bytes: 90 * GIB,
      feature_difference: { extra: ['ci.checks'], missing: ['vnc'] },
    });
    const cpu = () => within(device).getByTestId('platform-fleet.device.cpu');
    expect(within(cpu()).getByTestId('platform-fleet.device.cpu.load')).toHaveTextContent(
      /^83% of the whole device freecapacity measured .+$/,
    );
    expect(within(cpu()).getByTestId('platform-fleet.device.cpu.load.at')).toHaveTextContent(/^capacity measured .+$/);
    expect(within(cpu()).getByTestId('platform-fleet.host-value')).toHaveAttribute('data-stale', 'false');
    // the free disk of the same sample below the disk
    const disk = within(device).getByTestId('platform-fleet.device.disk');
    expect(within(disk).getByTestId('platform-fleet.device.disk.free')).toHaveTextContent(/^90 GiB free \(90%\)$/);
    expect(disk).toHaveTextContent(/^Disk10 GiB of 100 GiB90 GiB free \(90%\)$/);
    // the features that differ below the name, apart from the one state (rule E-78)
    const differs = within(device).getByTestId('platform-fleet.device.features-differ');
    expect(differs).toHaveTextContent(/^Differs from the other devicesonly here: ci\.checks · missing here: vnc$/);
    expect(within(device).getByTestId('platform-fleet.device.status')).not.toContainElement(differs);
    expect(within(device).getAllByTestId('platform-fleet.device.status.label')).toHaveLength(1);
    // a load measurement that is no longer fresh: greyed with "(last report)"
    device = await page({ latest: noCpu(now), cpu_share: null, load: load(old, false) });
    expect(cpu()).toHaveTextContent(/^CPU83% of the whole device freecapacity measured .+\(last report\)$/);
    expect(within(cpu()).getByTestId('platform-fleet.host-value')).toHaveAttribute('data-stale', 'true');
    // of an offline device as well, though the measurement was fresh
    device = await page({
      online: false,
      latest: noCpu(now),
      cpu_share: null,
      load: load(now, true),
      status: statusJson('offline', ['offline']),
    });
    expect(within(cpu()).getByTestId('platform-fleet.host-value')).toHaveAttribute('data-stale', 'true');
    // a sample with CPU: the cores of the sample, never the load measurement's figure
    device = await page({ latest: sample(now), load: load(now, true) });
    expect(cpu()).toHaveTextContent(/^CPU1\.5 of 24 cores93\.8% free$/);
    expect(within(device).queryByTestId('platform-fleet.device.cpu.load')).toBeNull();
    // neither: a dash as before
    device = await page({ latest: noCpu(now), cpu_share: null, load: null });
    expect(cpu()).toHaveTextContent(/^CPU– of 24 cores$/);
    // in German
    device = await page(
      { latest: noCpu(now), cpu_share: null, load: load(now, true), disk_free_bytes: 90 * GIB },
      'de',
    );
    expect(within(device).getByTestId('platform-fleet.device.cpu.load')).toHaveTextContent(
      /^83\s?% des ganzen Geräts freiKapazität gemessen .+$/,
    );
    expect(within(device).getByTestId('platform-fleet.device.disk.free')).toHaveTextContent(/^90 GiB frei \(90\s?%\)$/);
    expect(within(device).getByTestId('platform-fleet.device.reachable')).toHaveTextContent(
      /^ErreichbarkeitErreichbar/,
    );
  });

  it('shows a device without its cores that the hub cannot reach, and a reason it does not know, in words', async () => {
    const w = await orgWorld();
    role(w, 'operator');
    const { cpus: _cores, ...noCores } = deviceJson().capacity as Record<string, unknown>;
    w.client.on(GET, () => ({
      devices: [
        deviceJson({
          org_ids: [],
          capacity: noCores,
          cpu_share: null,
          latest: sample(new Date().toISOString(), { reachable: false }),
          status: statusJson('restricted', ['not_reachable', 'quarantined']),
        }),
      ],
      vms: [],
      orgs: [],
      summary: { ...EMPTY_SUMMARY, devices: 1, online: 1 },
    }));
    const view = mount(w, at, `/platform/fleet/${DEVICE}`);
    const device = await screen.findByTestId('platform-fleet.device');
    expect(within(device).getByTestId('platform-fleet.device.status.label')).toHaveTextContent(/^Restricted$/);
    expect(within(device).getByTestId('platform-fleet.device.status.label')).toHaveAttribute('data-tone', 'warn');
    // the hub's reasons in words; one the page does not know reads "Another reason", never its code
    expect(
      within(screen.getByTestId('platform-fleet.device.reasons'))
        .getAllByRole('listitem')
        .map((item) => item.textContent),
    ).toEqual(['Its newest report says it cannot be reached', 'Another reason']);
    expect(screen.getByTestId('platform-fleet.device.screen').textContent).not.toMatch(/quarantined/);
    // the current sample says it is unreachable: a value in red with the time of the sample, beside the reason
    const reachable = within(device).getByTestId('platform-fleet.device.reachable');
    expect(within(reachable).getByTestId('platform-fleet.device.reachable.value')).toHaveTextContent(/^Unreachable$/);
    expect(within(reachable).getByTestId('platform-fleet.host-value')).toHaveAttribute('data-stale', 'false');
    expect(within(reachable).getByTestId('platform-fleet.host-value')).toHaveClass('text-red-800');
    expect(within(device).getAllByTestId('platform-fleet.device.status.label')).toHaveLength(1);
    expect(within(device).getByTestId('platform-fleet.device.orgs')).toHaveTextContent('None');
    // no cores reported: the total is none and there is no share
    expect(within(device).getByTestId('platform-fleet.device.cpu')).toHaveTextContent(/^CPU1\.5 of – cores$/);
    expect(within(device).getByTestId('platform-fleet.device.cores')).toHaveTextContent(/–$/);
    expect(screen.getAllByTestId('platform-fleet.group.vms')).toHaveLength(7);
    // the landing page names it in the hint of the one state of its row, no notice of its own
    void view.router.navigate('/platform/fleet');
    expect(await screen.findByTestId('platform-fleet.tiles')).toBeVisible();
    const row = await screen.findByTestId('platform-fleet.device');
    expect(within(row).getByTestId('platform-fleet.device.status.hint')).toHaveTextContent(
      /^: Its newest report says it cannot be reached · Another reason$/,
    );
    expect(screen.queryByTestId('platform-fleet.device.unreachable')).toBeNull();
    // and so does the full list
    void view.router.navigate('/platform/fleet/all');
    expect(await screen.findByTestId('platform-fleet.all.rows')).toBeVisible();
    expect(await screen.findByTestId('platform-fleet.device.status.hint')).toHaveTextContent('cannot be reached');
    expect(screen.queryByTestId('platform-fleet.device.unreachable')).toBeNull();
  });

  it('names what the hub found short as a reason of the one state, and greys a free capacity that is not fresh', async () => {
    const w = await orgWorld();
    role(w, 'operator');
    const queued = deviceJson({
      capacity: {
        vm_memory_budget_mib: 28_672,
        vm_memory_used_mib: 16_853,
        pool_ready: 0,
        vms_queued: 2,
      },
      capacity_low: true,
      capacity_reasons: ['queued'],
      // the load score of ADR-819 is the device card's; this page reads `load_use` alone
      load: { score_pct: 59, cpu_pct: 17, memory_pct: 59, measured_at: '2026-12-04T17:58:00.000Z', fresh: true },
      load_use: loadJson(59, 'memory', { measured_at: '2026-12-04T17:58:00.000Z' }),
      status: statusJson('restricted', ['capacity_low']),
      group_counts: { ...NO_GROUPS, broken: 3 },
    });
    const short = deviceJson({
      device_id: OTHER_DEVICE,
      capacity_low: true,
      capacity_reasons: ['memory'],
      load_use: loadJson(95, 'cpu', { measured_at: '2026-12-04T17:00:00.000Z', fresh: false }),
      status: statusJson('restricted', ['capacity_low']),
    });
    w.client.on(GET, () => ({
      devices: [queued, short],
      vms: [],
      orgs: [],
      summary: {
        ...EMPTY_SUMMARY,
        devices: 2,
        online: 2,
        states: { offline: 0, paused: 0, restricted: 2, online: 0 },
      },
    }));
    const view = mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(2));
    const [m6, other] = devices() as [HTMLElement, HTMLElement];
    // low capacity is a reason of the one state, no badge of its own and no tile; its words name what is short
    expect(within(m6).getByTestId('platform-fleet.device.status.label')).toHaveTextContent(/^Restricted$/);
    expect(within(m6).getByTestId('platform-fleet.device.status.hint')).toHaveTextContent(/^: VM starts queued: 2$/);
    expect(screen.queryByTestId('platform-fleet.device.capacity-low')).toBeNull();
    expect(screen.queryByTestId('platform-fleet.tile.low')).toBeNull();
    expect(tile('restricted')).toHaveTextContent(/^Restricted2$/);
    // its three VMs set aside are no notice of the host
    expect(within(m6).queryByTestId('platform-fleet.device.broken')).toBeNull();
    expect(within(m6).getByTestId('platform-fleet.device.vms.groups')).toHaveTextContent(/^3 set aside$/);
    // the figure of a fresh measurement as it is; one the hub does not count as fresh greyed as the last report
    const fresh = within(m6).getByTestId('platform-fleet.load.value');
    expect(fresh).toHaveAttribute('data-stale', 'false');
    expect(fresh).not.toHaveTextContent('(last report)');
    const old = within(other).getByTestId('platform-fleet.load.value');
    expect(old).toHaveAttribute('data-stale', 'true');
    expect(old).toHaveTextContent(/5% free.*\(last report\)$/);
    expect(old).toHaveClass('text-gray-600');
    expect(within(other).getByTestId('platform-fleet.device.load-use')).toHaveAttribute('data-binding', 'cpu');
    void view.router.navigate(`/platform/fleet/${DEVICE}`);
    const device = await screen.findByTestId('platform-fleet.device');
    expect(within(device).queryByTestId('platform-fleet.device.capacity-low')).toBeNull();
    // the page of the device names what is short in the same words
    expect(within(device).getByTestId('platform-fleet.device.reasons')).toHaveTextContent(/^VM starts queued: 2$/);
    // the hub counts VMs set aside it did not list: the group needs attention and is open
    expect(within(group('broken')).getByTestId('platform-fleet.group.vms')).toHaveAttribute('data-open', 'true');
    expect(within(group('broken')).getByTestId('platform-fleet.group.none')).toBeVisible();
    // the page of the device names the hub's figure with what binds; never the score of the device card
    expect(within(device).getByTestId('platform-fleet.device.load.pct')).toHaveTextContent(/^41% free$/);
    expect(within(device).getByTestId('platform-fleet.device.load.hint')).toHaveTextContent(
      /^Bound by memory, measured /,
    );
    expect(within(device).queryByTestId('devices.item.load')).toBeNull();
    void view.router.navigate(`/platform/fleet/${OTHER_DEVICE}`);
    await waitFor(() =>
      expect(screen.getByTestId('platform-fleet.device')).toHaveAttribute('data-device', OTHER_DEVICE),
    );
    const stale = within(screen.getByTestId('platform-fleet.device.load')).getByTestId('platform-fleet.load.value');
    expect(stale).toHaveAttribute('data-stale', 'true');
    expect(stale).toHaveTextContent(/^5% freeBound by CPU, measured .+\(last report\)$/);
  });

  it('says when the overview does not hold the device, and waits for the first read', async () => {
    const w = await adminWorld();
    let answer: () => unknown = () => new Promise(() => undefined);
    w.client.on(GET, () => answer());
    mount(w, at, '/platform/fleet/01930014-0000-7000-8000-0000000000ff');
    expect(await screen.findByTestId('platform-fleet.loading-list')).toBeVisible();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Device of the platform');
    expect(screen.queryByTestId('platform-fleet.device.gone')).toBeNull();
    answer = () => fleetBody(w);
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(await screen.findByTestId('platform-fleet.device.gone')).toHaveTextContent('not (or no longer)');
    expect(screen.queryByTestId('platform-fleet.device')).toBeNull();
  });

  it('shows the hub’s free shares of the shared fixture as they came', async () => {
    // contracts/fixtures/api/platform-fleet.response/valid/figures.json: the hub tests produce it
    const w = await orgWorld();
    role(w, 'operator');
    w.client.on(GET, () => figures);
    const id = (figures as { devices: { device_id: string }[] }).devices[0]!.device_id;
    mount(w, at, `/platform/fleet/${id}?agent=1`);
    const device = await screen.findByTestId('platform-fleet.device');
    openDeviceValues();
    expect(within(device).getByTestId('platform-fleet.device.cpu.free')).toHaveTextContent(/^75% free$/);
    expect(within(device).getByTestId('platform-fleet.device.memory.free')).toHaveTextContent(/^75% free$/);
    expect(within(device).getByTestId('platform-fleet.device.disk.free')).toHaveTextContent('75%');
    const agent = within(group('agent')).getByTestId('platform-fleet.vm');
    openValues(agent);
    expect(within(agent).getByTestId('platform-fleet.vm.memory')).toHaveTextContent('4.0 GiB of 8.0 GiB (50%)');
    expect(within(agent).getByTestId('platform-fleet.vm.memory.inside')).toHaveTextContent(
      '1.0 GiB of 8.0 GiB (12.5%)',
    );
  });
});

describe('platform overview: retiring a device (ADR-1006)', () => {
  const RETIRE = `POST /v1/platform/devices/${OTHER_DEVICE}/retire`;
  const switchedOn = (w: OrgWorld, on = true) =>
    setConfig(w.store, { features: { device_retirement: on } } as unknown as PlatformConfig);
  const reason = () => screen.getByTestId('platform-fleet.retire.reason');
  const understood = () => screen.getByTestId('platform-fleet.retire.understood');
  const confirm = () => screen.getByTestId('platform-fleet.retire.dialog.confirm');

  /** An operator on the page of the offline org device, the dialog open, reason and box filled. */
  async function readyToRetire(answer: () => unknown) {
    const w = await adminWorld();
    switchedOn(w);
    w.client.on(RETIRE, answer);
    const mounted = mount(w, at, `/platform/fleet/${OTHER_DEVICE}`);
    fireEvent.click(await screen.findByTestId('platform-fleet.retire.open'));
    fireEvent.change(reason(), { target: { value: 'Mac mini in office 2 is broken for good' } });
    fireEvent.click(understood());
    return { w, ...mounted };
  }

  it('is not offered while the feature is off, to an inviter, or on the landing page and the full list', async () => {
    const off = await adminWorld();
    switchedOn(off, false);
    mount(off, at, `/platform/fleet/${OTHER_DEVICE}`);
    await screen.findByTestId('platform-fleet.device');
    expect(screen.queryByTestId('platform-fleet.retire')).toBeNull();
    cleanup();
    // an older hub without `features`: off
    const none = await adminWorld();
    mount(none, at, `/platform/fleet/${OTHER_DEVICE}`);
    await screen.findByTestId('platform-fleet.device');
    expect(screen.queryByTestId('platform-fleet.retire')).toBeNull();
    cleanup();
    const inviter = await orgWorld();
    role(inviter, 'inviter');
    switchedOn(inviter);
    inviter.client.on(GET, () => fleetBody(inviter));
    mount(inviter, at, `/platform/fleet/${OTHER_DEVICE}`);
    await screen.findByTestId('platform-fleet.device');
    expect(screen.queryByTestId('platform-fleet.retire')).toBeNull();
    cleanup();
    // without a verified platform log the page waits and offers nothing
    const unverified = await orgWorld({ noPlatform: true });
    switchedOn(unverified);
    mount(unverified, at, `/platform/fleet/${OTHER_DEVICE}`);
    expect(screen.getByTestId('platform-fleet.loading')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.retire')).toBeNull();
    cleanup();
    for (const path of ['/platform/fleet', '/platform/fleet/all']) {
      const w = await adminWorld();
      switchedOn(w);
      mount(w, at, path);
      await waitFor(() => expect(screen.queryAllByTestId('platform-fleet.device').length).toBeGreaterThan(0));
      expect(screen.queryByTestId('platform-fleet.retire')).toBeNull();
      cleanup();
    }
  });

  it('stands at the end of the page, disabled with its reason for an online device', async () => {
    const w = await adminWorld();
    switchedOn(w);
    mount(w, at, `/platform/fleet/${DEVICE}`);
    const section = await screen.findByTestId('platform-fleet.retire');
    // after every value and every group of VMs: the last part of the page
    expect(section.parentElement!.lastElementChild).toBe(section);
    expect(section.compareDocumentPosition(screen.getByTestId('platform-fleet.groups'))).toBe(
      Node.DOCUMENT_POSITION_PRECEDING,
    );
    const open = within(section).getByTestId('platform-fleet.retire.open');
    expect(open).toBeDisabled();
    expect(open).toHaveAccessibleDescription('Only an offline device can be retired. This device is online.');
    fireEvent.click(open);
    expect(screen.queryByTestId('platform-fleet.retire.dialog')).toBeNull();
  });

  it('asks for a valid reason and the box before it retires, and says what stays owed for the kind', async () => {
    const w = await adminWorld();
    switchedOn(w);
    w.client.on(RETIRE, () => retiredJson({ device_id: OTHER_DEVICE }));
    mount(w, at, `/platform/fleet/${OTHER_DEVICE}`);
    const open = await screen.findByTestId('platform-fleet.retire.open');
    expect(open).toBeEnabled();
    expect(screen.queryByTestId('platform-fleet.retire.online')).toBeNull();
    fireEvent.click(open);
    const dialog = screen.getByTestId('platform-fleet.retire.dialog');
    expect(dialog).toHaveTextContent('Retire Device without a readable name · no. 1 for good');
    expect(dialog).toHaveTextContent('disappears from every list, its sessions end and it can never connect again');
    expect(dialog).toHaveTextContent('Nothing is deleted');
    expect(screen.getByTestId('platform-fleet.retire.owed')).toHaveTextContent(
      'an admin of its organization must still remove it',
    );
    expect(confirm()).toBeDisabled();
    // the destructive confirmation, in the danger tone (§12.3c C13)
    expect(confirm()).toHaveTextContent('Retire for good');
    expect(confirm()).toHaveClass('bg-red-800');
    // the box alone is not enough
    fireEvent.click(understood());
    expect(confirm()).toBeDisabled();
    // a reason of spaces only, or of two lines, is refused with the rule
    fireEvent.change(reason(), { target: { value: '   ' } });
    expect(screen.getByTestId('platform-fleet.retire.reason.invalid')).toHaveTextContent('1 to 200 characters');
    expect(reason()).toHaveAttribute('aria-invalid', 'true');
    expect(confirm()).toBeDisabled();
    fireEvent.change(reason(), { target: { value: 'x'.repeat(201) } });
    expect(confirm()).toBeDisabled();
    // the reason alone is not enough either
    fireEvent.change(reason(), { target: { value: 'broken for good' } });
    expect(screen.queryByTestId('platform-fleet.retire.reason.invalid')).toBeNull();
    fireEvent.click(understood());
    expect(confirm()).toBeDisabled();
    fireEvent.click(understood());
    expect(confirm()).toBeEnabled();
    // cancel closes the dialog and sends nothing
    fireEvent.click(screen.getByTestId('platform-fleet.retire.dialog.cancel'));
    expect(screen.queryByTestId('platform-fleet.retire.dialog')).toBeNull();
    expect(w.client.of(RETIRE)).toHaveLength(0);
  });

  it('says for a platform device that the platform root must still decertify it', async () => {
    const w = await adminWorld();
    switchedOn(w);
    w.client.on(GET, () => fleetBody(w, { devices: [deviceJson({ online: false })] }));
    mount(w, at, `/platform/fleet/${DEVICE}`);
    fireEvent.click(await screen.findByTestId('platform-fleet.retire.open'));
    expect(screen.getByTestId('platform-fleet.retire.owed')).toHaveTextContent(
      'the platform root must still decertify it in the platform log',
    );
  });

  it('retires an org device and goes to the landing page with the removal its organization owes', async () => {
    const { w, router } = await readyToRetire(() => retiredJson({ device_id: OTHER_DEVICE }));
    fireEvent.click(confirm());
    await waitFor(() => expect(router.state.location.pathname).toBe('/platform/fleet'));
    expect(w.client.of(RETIRE)).toEqual([
      {
        method: 'POST',
        target: `/v1/platform/devices/${OTHER_DEVICE}/retire`,
        body: { reason: 'Mac mini in office 2 is broken for good', confirm: OTHER_DEVICE },
      },
    ]);
    const notice = await screen.findByTestId('platform-fleet.retired');
    expect(notice).toHaveAttribute('data-device', OTHER_DEVICE);
    expect(notice).toHaveTextContent('Device without a readable name · no. 1 is retired.');
    expect(within(notice).getByTestId('platform-fleet.retired.org')).toHaveTextContent(
      'An admin of its organization must still remove the device',
    );
    expect(within(notice).queryByTestId('platform-fleet.retired.decertify')).toBeNull();
    expect(within(notice).queryByTestId('platform-fleet.retired.nothing')).toBeNull();
    // no ID on the landing page (§12.3c C9)
    expect(notice.textContent).not.toMatch(UUID);
    fireEvent.click(within(notice).getByTestId('platform-fleet.retired.close'));
    await waitFor(() => expect(screen.queryByTestId('platform-fleet.retired')).toBeNull());
    expect(screen.getByTestId('platform-fleet.screen')).toBeVisible();
  });

  it('names the root command for a platform device, collapsed and copyable', async () => {
    const answer = retiredJson({
      device_id: OTHER_DEVICE,
      kind: 'platform',
      owner_org: null,
      owed: { platform_decertify: true, org_removal: [] },
    });
    const { router } = await readyToRetire(() => answer);
    fireEvent.click(confirm());
    await waitFor(() => expect(router.state.location.pathname).toBe('/platform/fleet'));
    const notice = await screen.findByTestId('platform-fleet.retired');
    expect(within(notice).getByTestId('platform-fleet.retired.decertify')).toHaveTextContent(
      'The platform root must still decertify the device',
    );
    expect(within(notice).queryByTestId('platform-fleet.retired.org')).toBeNull();
    // the command is an addition to the sentence, collapsed (§12.3c C11)
    expect(within(notice).queryByTestId('platform-fleet.retired.command.text')).toBeNull();
    fireEvent.click(within(notice).getByTestId('platform-fleet.retired.command.toggle'));
    expect(within(notice).getByTestId('platform-fleet.retired.command.text')).toHaveTextContent(
      `agent-hub platform decertify --key-file <root-key-file> --hub https://hub.example --device ${OTHER_DEVICE}`,
    );
    expect(within(notice).getByTestId('platform-fleet.retired.copy')).toHaveTextContent('Copy command');
  });

  it('says when the device was retired already and nothing more is owed', async () => {
    const answer = retiredJson({
      device_id: OTHER_DEVICE,
      changed: false,
      owed: { platform_decertify: false, org_removal: [] },
    });
    const { router } = await readyToRetire(() => answer);
    fireEvent.click(confirm());
    await waitFor(() => expect(router.state.location.pathname).toBe('/platform/fleet'));
    const notice = await screen.findByTestId('platform-fleet.retired');
    expect(notice).toHaveAttribute('data-changed', 'false');
    expect(notice).toHaveTextContent('Device without a readable name · no. 1 was already retired.');
    expect(within(notice).getByTestId('platform-fleet.retired.nothing')).toBeVisible();
  });

  it('says every refusal in a sentence, its code on request, and stays on the page', async () => {
    const cases: [HubError, string, string][] = [
      [new HubError('forbidden', 403), 'forbidden', 'Only a platform operator can retire a device.'],
      [new HubError('not_found', 404), 'not_found', 'The hub does not know this device'],
      [
        new HubError('conflict', 409, { reason: 'device_online' }),
        'device_online',
        'The device is online again. Only an offline device can be retired.',
      ],
      [new HubError('request_invalid', 400), 'request_invalid', 'did not accept the reason or the confirmation'],
      [new HubError('unavailable', 503), 'unavailable', 'The device could not be retired. Try again later.'],
    ];
    for (const [failure, code, sentence] of cases) {
      const { router } = await readyToRetire(() => {
        throw failure;
      });
      fireEvent.click(confirm());
      const alert = await screen.findByTestId('platform-fleet.retire.dialog.error');
      expect(alert).toHaveAttribute('data-code', code);
      expect(alert).toHaveTextContent(sentence);
      // the code is a detail on request
      expect(within(alert).queryByText(code, { selector: 'code' })).toBeNull();
      fireEvent.click(within(alert).getByTestId('platform-fleet.retire.error.detail.toggle'));
      expect(within(alert).getByText(code, { selector: 'code' })).toBeVisible();
      // the dialog stays and may try again
      expect(confirm()).toBeEnabled();
      expect(router.state.location.pathname).toBe(`/platform/fleet/${OTHER_DEVICE}`);
      cleanup();
    }
  });

  it('says that it saves while the hub answers and locks the dialog (the shared confirmation dialog)', async () => {
    let finish: (value: unknown) => void = () => undefined;
    await readyToRetire(() => new Promise((resolve) => (finish = resolve)));
    fireEvent.click(confirm());
    expect(await screen.findByTestId('platform-fleet.retire.dialog.progress')).toBeVisible();
    expect(confirm()).toBeDisabled();
    expect(screen.getByTestId('platform-fleet.retire.dialog.cancel')).toBeDisabled();
    await act(async () => finish(retiredJson({ device_id: OTHER_DEVICE })));
    expect(await screen.findByTestId('platform-fleet.retired')).toBeVisible();
  });

  it('keeps no copy of the answer in the history: a reload, Back or Forward shows no notice', async () => {
    const { router } = await readyToRetire(() => retiredJson({ device_id: OTHER_DEVICE }));
    fireEvent.click(confirm());
    expect(await screen.findByTestId('platform-fleet.retired')).toBeVisible();
    // the landing page took the answer into its own state and dropped it from its history entry at once
    await waitFor(() => expect(router.state.location.state).toBeNull());
    expect(router.state.location.pathname).toBe('/platform/fleet');
    // Back to the device page and Forward again: the entry holds nothing, the notice is gone
    await act(async () => router.navigate(-1));
    expect(router.state.location.pathname).toBe(`/platform/fleet/${OTHER_DEVICE}`);
    await act(async () => router.navigate(1));
    expect(router.state.location.pathname).toBe('/platform/fleet');
    expect(router.state.location.state).toBeNull();
    expect(await screen.findByTestId('platform-fleet.screen')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.retired')).toBeNull();
    // a reload opens the same entry anew: nothing either
    const entry = router.state.location;
    cleanup();
    const again = await adminWorld();
    const reloaded = mount(again, at, entry.pathname);
    await screen.findByTestId('platform-fleet.tiles');
    expect(reloaded.router.state.location.state).toBeNull();
    expect(screen.queryByTestId('platform-fleet.retired')).toBeNull();
  });

  it('shows no notice for a navigation that hands over none or a malformed one, and drops it from the history', async () => {
    const w = await adminWorld();
    const { router } = mount(w, at, '/platform/fleet');
    await screen.findByTestId('platform-fleet.tiles');
    const good = { name: 'Old Mac', result: retiredJson() };
    for (const state of [
      'not a notice',
      { retired: null },
      { retired: { ...good, name: 7 } },
      { retired: { ...good, result: { ...retiredJson(), owed: null } } },
    ]) {
      await act(async () => router.navigate('/platform/fleet', { state }));
      await waitFor(() => expect(router.state.location.state).toBeNull());
      expect(screen.queryByTestId('platform-fleet.retired')).toBeNull();
    }
    await act(async () => router.navigate('/platform/fleet', { state: { retired: good } }));
    expect(await screen.findByTestId('platform-fleet.retired')).toHaveTextContent('Old Mac is retired.');
    await waitFor(() => expect(router.state.location.state).toBeNull());
    // a later navigation without a notice keeps the one that is shown until it is closed
    await act(async () => router.navigate('/platform/fleet'));
    expect(screen.getByTestId('platform-fleet.retired')).toBeVisible();
    fireEvent.click(screen.getByTestId('platform-fleet.retired.close'));
    expect(screen.queryByTestId('platform-fleet.retired')).toBeNull();
  });
});

describe('platform overview: an answer being built or outdated', () => {
  const BUILT = '2026-12-26T20:00:00.000Z';
  /** One device (`devices` of them) as the hub answers; `extra` adds `built_at` and `outdated`. */
  const answer = (extra: Record<string, unknown> = {}, count = 1) => ({
    devices: Array.from({ length: count }, (_, i) =>
      deviceJson({ device_id: `01930014-0000-7000-8000-0000000000${String(20 + i)}`, org_ids: [] }),
    ),
    vms: [],
    orgs: [],
    summary: { ...EMPTY_SUMMARY, devices: count, online: count },
    ...extra,
  });
  const OUTDATED = { built_at: BUILT, outdated: true };
  const FRESH = { built_at: BUILT, outdated: false };
  /** `503 unavailable` with `Retry-After` (the hub has no answer stored yet). */
  const building = (seconds = 1) => new HubError('unavailable', 503, null, seconds);
  /** Runs the fake clock `ms` on and lets the answers arrive. */
  const run = async (ms = 0) => {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  };
  const reads = (w: OrgWorld) => w.client.of(GET).length;
  /** A read that answers when the test says so. */
  const held = () => {
    let settle: { resolve: (value: unknown) => void; reject: (error: unknown) => void } = {
      resolve: () => undefined,
      reject: () => undefined,
    };
    const promise = new Promise((resolve, reject) => {
      settle = { resolve, reject };
    });
    return { promise, ...settle };
  };
  async function admin(): Promise<OrgWorld> {
    const w = await orgWorld();
    role(w, 'operator');
    vi.useFakeTimers();
    return w;
  }

  it('shows the waiting operations of a device, follows their frame and reads twice after a reconnect', async () => {
    const w = await admin();
    const waiting = (count: number, second: number) => ({
      count,
      oldest_seconds: count === 0 ? null : 600,
      limit_seconds: 120,
      at: `2026-12-31T10:06:0${String(second)}.000Z`,
    });
    let stored = waiting(57, 1);
    w.client.on(GET, () => ({
      ...answer(FRESH),
      devices: [deviceJson({ org_ids: [], operations_waiting: stored })],
    }));
    mount(w, at, `/platform/fleet/${DEVICE}`);
    await run();
    const badge = () => screen.queryByTestId('platform-fleet.device.operations-waiting');
    expect(badge()).toHaveTextContent(/^Operations waitingStart not reported: 57, longest wait 10 min$/);
    const before = reads(w);
    act(() => {
      applyFrame(w.store, 'device_waiting', { device_id: DEVICE, operations_waiting: waiting(0, 2) }, 0);
    });
    expect(badge()).toBeNull();
    expect(reads(w)).toBe(before);
    // the first read after the reconnect may bring the answer built before it, the second one brings the new one
    act(() => {
      applyFrame(w.store, 'resync', { reason: 'buffer_overflow' }, 0);
    });
    await run();
    expect(reads(w)).toBe(before + 1);
    expect(badge()).toBeNull();
    stored = waiting(8, 3);
    await run(REBUILT_MS);
    expect(reads(w)).toBe(before + 2);
    expect(badge()!.dataset.count).toBe('8');
  });

  it('names the wait of a 503 with Retry-After only, within 1 s and the poll', () => {
    expect(buildingWait(building(2))).toBe(2000);
    expect(buildingWait(building(0))).toBe(1000);
    expect(buildingWait(building(600))).toBe(POLL_MS);
    expect(buildingWait(new HubError('unavailable', 503))).toBeNull();
    expect(buildingWait(new HubError('rate_limited', 429, null, 2))).toBeNull();
    expect(buildingWait(new Error('offline'))).toBeNull();
  });

  it('keeps the quiet loading line while the hub builds its first answer and reads again after its Retry-After', async () => {
    const w = await admin();
    let ready = false;
    w.client.on(GET, () => {
      if (!ready) throw building(2);
      return answer(FRESH);
    });
    mount(w, at, '/platform/fleet');
    await run();
    expect(reads(w)).toBe(1);
    expect(screen.getByTestId('platform-fleet.loading-list')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.error')).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    await run(1999);
    expect(reads(w)).toBe(1);
    ready = true;
    await run(1);
    expect(reads(w)).toBe(2);
    expect(devices()).toHaveLength(1);
    expect(screen.queryByTestId('platform-fleet.loading-list')).toBeNull();
    expect(screen.getByTestId('platform-fleet.live')).toHaveTextContent('every 15 s');
    expect(screen.queryByTestId('platform-fleet.outdated')).toBeNull();
    // a later answer that is being built keeps the page and reads again after its Retry-After
    ready = false;
    await run(POLL_MS - 2000);
    expect(reads(w)).toBe(3);
    expect(devices()).toHaveLength(1);
    expect(screen.queryByRole('alert')).toBeNull();
    ready = true;
    await run(2000);
    expect(reads(w)).toBe(4);
    expect(screen.getByTestId('platform-fleet.live')).toBeVisible();
  });

  it('no longer shows an answer as live once the hub has none stored, also after the failure', async () => {
    const w = await admin();
    let ready = true;
    w.client.on(GET, () => {
      if (!ready) throw building(2);
      return answer(FRESH);
    });
    mount(w, at, '/platform/fleet');
    await run();
    expect(screen.getByTestId('platform-fleet.live')).toBeVisible();
    // the hub's stored answer is gone: the data stays, with its time and not as live
    ready = false;
    await run(POLL_MS);
    expect(reads(w)).toBe(2);
    expect(devices()).toHaveLength(1);
    const line = screen.getByTestId('platform-fleet.outdated');
    expect(line).toHaveTextContent(/^Updating\. Data as of /);
    expect(within(line).getByTestId('platform-fleet.outdated.time').querySelector('time')).toHaveAttribute(
      'datetime',
      expect.stringContaining('2026-12-26T20:00:00'),
    );
    expect(screen.queryByTestId('platform-fleet.live')).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    // a current answer brings the live line back
    ready = true;
    await run(2000);
    expect(reads(w)).toBe(3);
    expect(screen.getByTestId('platform-fleet.live')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.outdated')).toBeNull();
    // the last of such answers in a row shows the failure, and the data still does not read as live
    ready = false;
    await run(POLL_MS - 2000);
    expect(reads(w)).toBe(4);
    await run((BUILDING_READS - 1) * 2000);
    expect(reads(w)).toBe(3 + BUILDING_READS);
    expect(screen.getByTestId('platform-fleet.error')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('platform-fleet.outdated')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.live')).toBeNull();
    expect(devices()).toHaveLength(1);
  });

  it(`shows the failure with its code after ${BUILDING_READS} such answers in a row, and the poll goes on`, async () => {
    const w = await admin();
    w.client.on(GET, () => {
      throw building(1);
    });
    mount(w, at, '/platform/fleet');
    await run();
    await run((BUILDING_READS - 2) * 1000);
    expect(reads(w)).toBe(BUILDING_READS - 1);
    expect(screen.queryByTestId('platform-fleet.error')).toBeNull();
    expect(screen.getByTestId('platform-fleet.loading-list')).toBeVisible();
    await run(1000);
    expect(reads(w)).toBe(BUILDING_READS);
    expect(screen.getByTestId('platform-fleet.error')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('platform-fleet.loading-list')).toBeNull();
    // no further read after a second: the poll reads again
    await run(POLL_MS - BUILDING_READS * 1000);
    expect(reads(w)).toBe(BUILDING_READS);
    await run(1000);
    expect(reads(w)).toBe(BUILDING_READS + 1);
    await run(1000);
    expect(reads(w)).toBe(BUILDING_READS + 1);
    expect(screen.getByTestId('platform-fleet.error')).toHaveAttribute('data-code', 'unavailable');
  });

  it.each([
    ['orgs', 'platform-fleet.org-row', { part: 'orgs', orgs: [{ org_id: TEAM, private: false, owner_id: null }] }],
    [
      'vms',
      'platform-fleet.vm',
      { part: 'vms', vms: [vmJson('vm-00000001', { org_id: null, wg_id: null })], orgs: [], images: [], ci_pulls: [] },
    ],
  ])('waits on the %s of a device while the hub builds, and recovers by itself', async (part, row, page) => {
    const w = await admin();
    let ready = false;
    w.client.on(GET, () => {
      if (!ready) throw building(1);
      return { ...page, next_before: null, total: 1 };
    });
    mount(w, at, `/platform/fleet/${DEVICE}/${part}`);
    await run();
    expect(reads(w)).toBe(1);
    expect(screen.getByTestId(`platform-fleet.${part}.loading`)).toBeVisible();
    expect(screen.queryByRole('alert')).toBeNull();
    ready = true;
    await run(1000);
    expect(reads(w)).toBe(2);
    expect(screen.getAllByTestId(row)).toHaveLength(1);
    // such refusals without end: the rows stay, the last one in a row names the failure, and the poll ends it
    ready = false;
    await run(POLL_MS - 1000);
    expect(reads(w)).toBe(3);
    await run((BUILDING_READS - 2) * 1000);
    expect(reads(w)).toBe(1 + BUILDING_READS);
    expect(screen.queryByRole('alert')).toBeNull();
    await run(1000);
    expect(screen.getByTestId(`platform-fleet.${part}.failed`)).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getAllByTestId(row)).toHaveLength(1);
    ready = true;
    await run(POLL_MS);
    expect(screen.queryByRole('alert')).toBeNull();
    // a page that is gone sends no waiting read again: the next poll is refused, then the page closes
    const before = reads(w);
    ready = false;
    await run(POLL_MS - BUILDING_READS * 1000 + 1000);
    const sent = reads(w);
    expect(sent).toBe(before + 1);
    cleanup();
    await run(POLL_MS);
    expect(reads(w)).toBe(sent);
  });

  it('shows forbidden, a network failure and a 503 without Retry-After at once, with their code', async () => {
    for (const [failure, code] of [
      [new HubError('forbidden', 403), 'forbidden'],
      [new HubError('unavailable', 0), 'unavailable'],
      [new HubError('unavailable', 503), 'unavailable'],
    ] as const) {
      cleanup();
      vi.useRealTimers();
      const w = await admin();
      w.client.on(GET, () => {
        throw failure;
      });
      mount(w, at, '/platform/fleet');
      await run();
      expect(screen.getByTestId('platform-fleet.error')).toHaveAttribute('data-code', code);
      expect(screen.queryByTestId('platform-fleet.loading-list')).toBeNull();
      await run(POLL_MS - 1);
      expect(reads(w)).toBe(1);
    }
  });

  it('shows an outdated answer with its time and not as live, and reads it again after 1 s', async () => {
    const w = await admin();
    let current = false;
    w.client.on(GET, () => answer(current ? FRESH : OUTDATED));
    mount(w, at, '/platform/fleet');
    await run();
    expect(devices()).toHaveLength(1);
    const line = screen.getByTestId('platform-fleet.outdated');
    expect(line).toHaveAttribute('role', 'status');
    expect(line).toHaveTextContent(/^Updating\. Data as of /);
    expect(within(line).getByTestId('platform-fleet.outdated.time').querySelector('time')).toHaveAttribute(
      'datetime',
      expect.stringContaining('2026-12-26T20:00:00'),
    );
    expect(screen.queryByTestId('platform-fleet.live')).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    await run(OUTDATED_RETRY_MS - 1);
    expect(reads(w)).toBe(1);
    current = true;
    await run(1);
    expect(reads(w)).toBe(2);
    expect(screen.getByTestId('platform-fleet.live')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.outdated')).toBeNull();
    // a fresh answer is read again only by the poll
    await run(OUTDATED_RETRY_MS);
    expect(reads(w)).toBe(2);
  });

  it(`reads an outdated answer again at most ${OUTDATED_READS} times in a row, then with the poll`, async () => {
    const w = await admin();
    w.client.on(GET, () => answer(OUTDATED));
    mount(w, at, '/platform/fleet/all');
    await run();
    await run(OUTDATED_READS * OUTDATED_RETRY_MS);
    expect(reads(w)).toBe(1 + OUTDATED_READS);
    await run(OUTDATED_RETRY_MS);
    expect(reads(w)).toBe(1 + OUTDATED_READS);
    // the line stays while the answer is outdated; the poll reads on, without a further quick read
    expect(screen.getByTestId('platform-fleet.outdated')).toBeVisible();
    await run(POLL_MS - (OUTDATED_READS + 1) * OUTDATED_RETRY_MS);
    expect(reads(w)).toBe(2 + OUTDATED_READS);
    await run(OUTDATED_RETRY_MS);
    expect(reads(w)).toBe(2 + OUTDATED_READS);
    expect(screen.getByTestId('platform-fleet.outdated')).toBeVisible();
    // back on the page after a pause: read at once, and again soon while it is outdated
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await run();
    expect(reads(w)).toBe(3 + OUTDATED_READS);
    await run(OUTDATED_RETRY_MS);
    expect(reads(w)).toBe(4 + OUTDATED_READS);
  });

  it('reads nothing again while the page is hidden, and at once when it is shown', async () => {
    const w = await admin();
    let ready = false;
    w.client.on(GET, () => {
      if (!ready) throw building(1);
      return answer(FRESH);
    });
    mount(w, at, '/platform/fleet');
    await run();
    const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    await run(POLL_MS);
    expect(reads(w)).toBe(1);
    expect(screen.queryByRole('alert')).toBeNull();
    hidden.mockRestore();
    ready = true;
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await run();
    expect(reads(w)).toBe(2);
    expect(devices()).toHaveLength(1);
  });

  it('keeps one timer: a read when the page is shown replaces the waiting one', async () => {
    const w = await admin();
    let ready = false;
    w.client.on(GET, () => {
      if (!ready) throw building(5);
      return answer(FRESH);
    });
    mount(w, at, '/platform/fleet');
    await run();
    ready = true;
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await run();
    expect(reads(w)).toBe(2);
    // the read after the Retry-After of the first answer does not come any more
    await run(5000);
    expect(reads(w)).toBe(2);
  });

  it('changes nothing once the page is gone', async () => {
    const w = await admin();
    w.client.on(GET, () => {
      throw building(1);
    });
    mount(w, at, '/platform/fleet');
    await run();
    // a read waits for its Retry-After: leaving the page drops it
    cleanup();
    await run(POLL_MS);
    expect(reads(w)).toBe(1);
    // answers that arrive after the page is gone change nothing
    for (const late of ['answer', 'failure'] as const) {
      const pending = held();
      w.client.on(GET, () => pending.promise);
      mount(w, at, '/platform/fleet');
      await run();
      cleanup();
      if (late === 'answer') pending.resolve(answer(OUTDATED));
      else pending.reject(building(1));
      await run(POLL_MS);
      expect(screen.queryByTestId('platform-fleet.screen')).toBeNull();
    }
    expect(reads(w)).toBe(3);
  });

  it('never lets an older read’s late answer replace a newer one', async () => {
    const w = await admin();
    const first = held();
    let next: () => unknown = () => first.promise;
    w.client.on(GET, () => next());
    mount(w, at, '/platform/fleet');
    await run();
    // shown again: a second read leaves and answers first, with two devices
    next = () => answer(FRESH, 2);
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await run();
    expect(devices()).toHaveLength(2);
    // the first read answers late, outdated and with one device: dropped, and no quick read follows
    first.resolve(answer(OUTDATED));
    await run();
    expect(devices()).toHaveLength(2);
    expect(screen.getByTestId('platform-fleet.live')).toBeVisible();
    await run(OUTDATED_RETRY_MS);
    expect(reads(w)).toBe(2);
    // a late failure is dropped as well
    const third = held();
    next = () => third.promise;
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    next = () => answer(FRESH, 2);
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await run();
    third.reject(new HubError('forbidden', 403));
    await run();
    expect(screen.queryByTestId('platform-fleet.error')).toBeNull();
    expect(reads(w)).toBe(4);
  });

  it('takes an older answer while a newer read is out, but leaves the next read to the newer one', async () => {
    const w = await admin();
    const first = held();
    const second = held();
    const answers = [first.promise, second.promise];
    w.client.on(GET, () => answers.shift() ?? answer(FRESH));
    mount(w, at, '/platform/fleet');
    await run();
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await run();
    expect(reads(w)).toBe(2);
    // the older read answers outdated while the newer one is out: shown, without a quick read of its own
    first.resolve(answer(OUTDATED));
    await run(OUTDATED_RETRY_MS);
    expect(screen.getByTestId('platform-fleet.outdated')).toBeVisible();
    expect(reads(w)).toBe(2);
    // the newer read answers "being built": the page stays, the newer read decides the next one
    second.reject(building(1));
    await run();
    expect(screen.getByTestId('platform-fleet.outdated')).toBeVisible();
    expect(screen.queryByRole('alert')).toBeNull();
    await run(1000);
    expect(reads(w)).toBe(3);
    expect(screen.getByTestId('platform-fleet.live')).toBeVisible();
  });

  it('skips the poll while a younger read is out, not behind a read that hangs', async () => {
    const w = await admin();
    const hanging = held();
    const answers: (() => unknown)[] = [
      () => {
        throw building(14);
      },
      () => hanging.promise,
    ];
    w.client.on(GET, () => (answers.shift() ?? (() => answer(FRESH)))());
    mount(w, at, '/platform/fleet');
    await run();
    // the read after 14 s is out when the poll comes at 15 s: the poll skips
    await run(POLL_MS);
    expect(reads(w)).toBe(2);
    // that read hangs: the next poll, 16 s after it left, reads anyway
    await run(POLL_MS);
    expect(reads(w)).toBe(3);
    expect(devices()).toHaveLength(1);
  });

  it('lets the poll leave a scheduled read alone: a wait across the poll ends when the hub asked', async () => {
    const w = await admin();
    const answers: (() => unknown)[] = [
      () => {
        throw building(14);
      },
      () => {
        throw building(5);
      },
    ];
    w.client.on(GET, () => (answers.shift() ?? (() => answer(FRESH)))());
    mount(w, at, '/platform/fleet');
    await run();
    // the answer at 14 s asks for 5 s: the poll at 15 s reads nothing
    await run(14_000);
    expect(reads(w)).toBe(2);
    await run(1000);
    expect(reads(w)).toBe(2);
    await run(3999);
    expect(reads(w)).toBe(2);
    // the read comes exactly at 19 s, and the poll goes on after it
    await run(1);
    expect(reads(w)).toBe(3);
    expect(devices()).toHaveLength(1);
    expect(screen.getByTestId('platform-fleet.live')).toBeVisible();
    await run(2 * POLL_MS - 19_000);
    expect(reads(w)).toBe(4);
  });

  it('no longer shows the answer as live once the page is shown again, while its read is slow', async () => {
    const w = await admin();
    const slow = held();
    let next: () => unknown = () => answer(FRESH);
    w.client.on(GET, () => next());
    mount(w, at, '/platform/fleet');
    await run();
    expect(screen.getByTestId('platform-fleet.live')).toBeVisible();
    // shown again after a pause: at once not live, with the answer's time, before the read answers
    next = () => slow.promise;
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(screen.getByTestId('platform-fleet.outdated')).toHaveTextContent(/^Updating\. Data as of /);
    expect(screen.queryByTestId('platform-fleet.live')).toBeNull();
    await run();
    expect(reads(w)).toBe(2);
    expect(devices()).toHaveLength(1);
    // the read stays out: the line stays
    await run(POLL_MS - 1000);
    expect(reads(w)).toBe(2);
    expect(screen.getByTestId('platform-fleet.outdated')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.live')).toBeNull();
    // its current answer brings the live line back
    slow.resolve(answer(FRESH, 2));
    await run();
    expect(devices()).toHaveLength(2);
    expect(screen.getByTestId('platform-fleet.live')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.outdated')).toBeNull();
  });

  it('keeps the answer not live when a read fails, after a pause or with the poll, until a current answer', async () => {
    const w = await admin();
    let fail = false;
    w.client.on(GET, () => {
      if (fail) throw new HubError('unavailable', 0);
      return answer(FRESH);
    });
    mount(w, at, '/platform/fleet');
    await run();
    expect(screen.getByTestId('platform-fleet.live')).toBeVisible();
    // the read after a pause fails: the failure with its code, and the data not as live
    fail = true;
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await run();
    expect(reads(w)).toBe(2);
    expect(screen.getByTestId('platform-fleet.error')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('platform-fleet.outdated')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.live')).toBeNull();
    expect(devices()).toHaveLength(1);
    // a current answer of the poll brings the live line back
    fail = false;
    await run(POLL_MS);
    expect(reads(w)).toBe(3);
    expect(screen.queryByTestId('platform-fleet.error')).toBeNull();
    expect(screen.getByTestId('platform-fleet.live')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.outdated')).toBeNull();
    // a failed poll without a pause takes the live line as well, until the next current answer
    fail = true;
    await run(POLL_MS);
    expect(reads(w)).toBe(4);
    expect(screen.getByTestId('platform-fleet.error')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('platform-fleet.outdated')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.live')).toBeNull();
    fail = false;
    await run(POLL_MS);
    expect(reads(w)).toBe(5);
    expect(screen.getByTestId('platform-fleet.live')).toBeVisible();
  });

  it('never shows the late answer of a read from before the pause as live, and a hidden page changes nothing', async () => {
    const w = await admin();
    const early = held();
    const late = held();
    const answers: (() => unknown)[] = [() => answer(FRESH), () => early.promise, () => late.promise];
    w.client.on(GET, () => (answers.shift() ?? (() => answer(FRESH)))());
    mount(w, at, '/platform/fleet');
    await run();
    // the poll's read leaves and is still out when the page is hidden
    await run(POLL_MS);
    expect(reads(w)).toBe(2);
    const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await run();
    expect(reads(w)).toBe(2);
    expect(screen.getByTestId('platform-fleet.live')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.outdated')).toBeNull();
    // shown again: a new read leaves, and the answer from before the pause arrives first
    hidden.mockRestore();
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await run();
    expect(reads(w)).toBe(3);
    early.resolve(answer(FRESH, 2));
    await run();
    expect(devices()).toHaveLength(2);
    expect(screen.getByTestId('platform-fleet.outdated')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.live')).toBeNull();
    // the read after the pause brings the live line back
    late.resolve(answer(FRESH, 3));
    await run();
    expect(devices()).toHaveLength(3);
    expect(screen.getByTestId('platform-fleet.live')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.outdated')).toBeNull();
  });
});

describe('platform overview: live', () => {
  it('reads the overview again every 15 s while visible, with the network rate and the age', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const w = await orgWorld();
    role(w, 'inviter');
    let reads = 0;
    let answer: 'ok' | 'fail' = 'ok';
    w.client.on(GET, () => {
      if (answer === 'fail') throw new HubError('unavailable', 503);
      reads += 1;
      const ts = new Date().toISOString();
      // the hub's rates of the newest sample: none yet at the first read, then bytes per second
      const rates = reads === 1 ? {} : { net_rx_rate: 1000, net_tx_rate: 0 };
      return {
        devices: [deviceJson({ org_ids: [], latest: sample(ts, rates) })],
        vms: [],
        orgs: [],
        summary: { ...EMPTY_SUMMARY, devices: 1, online: 1 },
      };
    });
    mount(w, at, `/platform/fleet/${DEVICE}`);
    await screen.findByTestId('platform-fleet.device');
    // a calm device: its values are a closed section until asked for, the age of its sample in sight
    expect(valuesToggle()).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('platform-fleet.device.network')).toBeNull();
    expect(screen.getByTestId('platform-fleet.device.age')).toBeVisible();
    fireEvent.click(valuesToggle());
    expect(screen.getByTestId('platform-fleet.device.network')).toHaveTextContent('total');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    // the second read gives the hub's rate (the first one only the totals); the person's choice stays open over it
    await waitFor(() => expect(screen.getByTestId('platform-fleet.device.network')).not.toHaveTextContent('total'));
    expect(screen.getByTestId('platform-fleet.device.network')).toHaveTextContent('/s');
    expect(valuesToggle()).toHaveAttribute('aria-expanded', 'true');
    expect(w.client.of(GET).length).toBeGreaterThanOrEqual(2);
    // a hidden page reads nothing; a failed read keeps the last overview and says so
    const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    const before = w.client.of(GET).length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    expect(w.client.of(GET)).toHaveLength(before);
    hidden.mockRestore();
    answer = 'fail';
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await waitFor(() => expect(screen.getByTestId('platform-fleet.error')).toHaveAttribute('data-code', 'unavailable'));
    expect(screen.getByTestId('platform-fleet.device')).toBeVisible();
  });

  it('opens a group that needs attention with a later read, keeps the locked ones as pinned, per device', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const w = await orgWorld();
    role(w, 'inviter');
    let broken = false;
    w.client.on(GET, () => {
      const ts = new Date().toISOString();
      return {
        devices: [deviceJson({ org_ids: [], group_counts: { ...NO_GROUPS, agent: 1, broken: broken ? 1 : 0 } })],
        vms: [
          vmJson('vm-00000001', { org_id: null, wg_id: null, latest: sample(ts) }),
          ...(broken
            ? [vmJson('vm-00000005', { state: 'stopped', broken: true, org_id: null, wg_id: null, group: 'broken' })]
            : []),
        ],
        orgs: [],
        summary: { ...EMPTY_SUMMARY, devices: 1, online: 1, vms: broken ? 2 : 1 },
      };
    });
    const storage = new Map<string, string>();
    // the preferences of this browser: a reload makes new ones over the same storage
    const page = () =>
      new Prefs({
        getItem: (key) => storage.get(key) ?? null,
        setItem: (key, value) => void storage.set(key, value),
        removeItem: (key) => void storage.delete(key),
      });
    const locks = prefsCollapseLocks(page(), w.me.id);
    mount(w, at, `/platform/fleet/${DEVICE}`, {}, 'en', locks);
    await screen.findByTestId('platform-fleet.device');
    const shown = (name: string) => within(group(name)).getByTestId('platform-fleet.group.vms');
    const lockOf = (name: string) => within(group(name)).getByTestId('platform-fleet.group.vms.lock');
    // calm: every group closed, each with its own lock
    expect(shown('agent')).toHaveAttribute('data-open', 'false');
    expect(shown('broken')).toHaveAttribute('data-open', 'false');
    expect(lockOf('agent')).toHaveAttribute('aria-pressed', 'false');
    // the agent VMs opened and locked open, the set-aside ones locked closed
    openGroup('agent');
    fireEvent.click(lockOf('agent'));
    fireEvent.click(lockOf('broken'));
    expect(locks.pin(deviceSection(DEVICE, 'group.agent'))).toBe('open');
    expect(locks.pin(deviceSection(DEVICE, 'group.broken'))).toBe('closed');
    // a later read sets a VM aside: the locked group stays closed although it needs attention now
    broken = true;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(group('broken')).toHaveAttribute('data-attention', 'true'));
    expect(shown('broken')).toHaveAttribute('data-open', 'false');
    fireEvent.click(within(group('broken')).getByTestId('platform-fleet.group.vms.toggle'));
    expect(shown('broken')).toHaveAttribute('data-open', 'false');
    expect(shown('agent')).toHaveAttribute('data-open', 'true');
    // unlocked, it opens by itself
    fireEvent.click(lockOf('broken'));
    expect(shown('broken')).toHaveAttribute('data-open', 'true');
    expect(within(group('broken')).getByTestId('platform-fleet.vm')).toHaveAttribute('data-broken', 'true');
    // leaving the page and coming back: the pin of the agent VMs holds, the other device's groups are not locked
    cleanup();
    mount(w, at, `/platform/fleet/${DEVICE}`, {}, 'en', prefsCollapseLocks(page(), w.me.id));
    await screen.findByTestId('platform-fleet.device');
    expect(shown('agent')).toHaveAttribute('data-open', 'true');
    expect(lockOf('agent')).toHaveAttribute('aria-pressed', 'true');
    expect(locks.pin(deviceSection(OTHER_DEVICE, 'group.agent'))).toBeNull();
  });

  it('verifies the log of an own org that is not verified yet before it reads its names', async () => {
    const w = await orgWorld();
    role(w, 'operator');
    const unverified = '01930001-0000-7000-8000-0000000000aa';
    setProfile(w.store, {
      orgs: [
        { org_id: w.org, default_wg: w.org, private: false },
        { org_id: unverified, default_wg: unverified, private: true },
      ],
    });
    expect(orgEntry(w.store.getState().orgs, unverified).log).toBeNull();
    w.context.refreshLog.mockRejectedValueOnce(new Error('offline'));
    w.client.on(GET, () => fleetBody(w));
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(2));
    await waitFor(() => expect(w.context.refreshLog).toHaveBeenCalledWith(unverified));
    // the verified org reads its names (profiles and device labels) once, the other one is never read
    await waitFor(() => expect(w.client.calls.some((call) => call.target.includes(w.org))).toBe(true));
    expect(w.client.calls.some((call) => call.target.includes(unverified))).toBe(false);
  });

  it('reads the whole device list of an org, to label its devices, on the full list alone (ADR-796, ADR-3033)', async () => {
    const reads = (w: OrgWorld) => w.client.of(`GET /v1/orgs/${w.org}/devices`);
    const world = async () => {
      const w = await adminWorld();
      w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_before: null, head: 0 }));
      w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [], next_before: null }));
      return w;
    };
    for (const path of ['/platform/fleet', `/platform/fleet/${DEVICE}`]) {
      const w = await world();
      mount(w, at, path);
      // the names are read here as well
      await waitFor(() => expect(w.client.calls.some((call) => call.target.includes(w.org))).toBe(true));
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 20));
      });
      expect(reads(w)).toHaveLength(0);
      cleanup();
    }
    const all = await world();
    mount(all, at, '/platform/fleet/all');
    await waitFor(() => expect(reads(all)).toHaveLength(1));
  });

  it('opens every page through its lazy route', async () => {
    const w = await adminWorld();
    mount(w, routes as never, '/platform/fleet');
    expect(await screen.findByTestId('platform-fleet.screen')).toBeVisible();
    const all = await adminWorld();
    mount(all, routes as never, '/platform/fleet/all');
    expect(await screen.findByTestId('platform-fleet.all')).toBeVisible();
    const one = await adminWorld();
    mount(one, routes as never, `/platform/fleet/${DEVICE}`);
    expect(await screen.findByTestId('platform-fleet.device.screen')).toBeVisible();
  });
});

describe('platform overview: devices of one model and their work', () => {
  const THIRD = '01930014-0000-7000-8000-000000000016';
  const FOURTH = '01930014-0000-7000-8000-000000000017';

  /** A verified label of a device in the world's org (`device.profile`), as the pulled device profiles give it. */
  function deviceLabel(w: OrgWorld, device: string, label: string, seq: number) {
    putEvents(w.store, w.org, [
      {
        org: w.org,
        scopeId: w.org,
        scopeSeq: seq,
        receivedAt: null,
        event: {},
        status: 'verified' as const,
        code: null,
        header: { kind: 'device.profile', ref: device, author: w.me.id, wg: '', id: `label-${seq}` },
        body: { label },
      },
    ]);
  }

  /** Three devices of one model (the runner's hardware name), one without a name, and their work. */
  function model(w: OrgWorld) {
    return fleetBody(w, {
      devices: [
        deviceJson({
          name_hint: 'Mac mini M4',
          group_counts: { ...NO_GROUPS, agent: 1, pool: 4, stopped: 2, broken: 1 },
          active: { sessions: 2, vms: 1 },
        }),
        deviceJson({
          device_id: OTHER_DEVICE,
          name_hint: 'Mac mini M4',
          group_counts: { ...NO_GROUPS, agent: 3 },
          active: { sessions: 5, vms: 3 },
        }),
        deviceJson({
          device_id: THIRD,
          name_hint: 'Mac mini M4',
          group_counts: { ...NO_GROUPS, pool: 6, work: 1 },
          // its one running work VM is active work: a work VM runs no session of its own
          active: { sessions: 0, vms: 1 },
          pause: PAUSE,
          status: statusJson('paused', [{ code: 'paused', since: PAUSE.at }]),
        }),
        deviceJson({
          device_id: FOURTH,
          name_hint: undefined,
          online: false,
          latest: null,
          stale: true,
          status: statusJson('offline', ['offline']),
          load_use: null,
        }),
      ],
      vms: [],
      summary: {
        devices: 4,
        online: 3,
        paused: 1,
        vms: 17,
        memory_alarms: 0,
        active_vms: 4,
        active_sessions: 7,
        states: { offline: 1, paused: 1, restricted: 0, online: 2 },
      },
    });
  }

  const link = (device: string) =>
    within(devices().find((row) => row.dataset.device === device)!).getByTestId('platform-fleet.device.link');

  it('tells devices of one model and a device without a name apart by their number in the order of enrolment, never by an ID, and follows a label', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => model(w));
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(4));
    expect(devices().map((row) => within(row).getByTestId('platform-fleet.device.link').textContent)).toEqual([
      'Mac mini M4 · no. 3',
      'Mac mini M4 · no. 2',
      'Mac mini M4 · no. 1',
      'Device without a readable name · no. 1',
    ]);
    // each name is also the accessible name of its load bar and of its row menu ("Copy ID" is an item of it)
    expect(screen.getByRole('img', { name: /^Free capacity of Mac mini M4 · no. 2/ })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Actions for Mac mini M4 · no. 1' })).toBeVisible();
    // the label its organization gives a device comes first, as soon as the admin's client verified it
    act(() => deviceLabel(w, DEVICE, 'Rack A', 300));
    await waitFor(() => expect(link(DEVICE)).toHaveTextContent(/^Rack A$/));
    expect(link(DEVICE)).toHaveAttribute('data-source', 'label');
    // the other two keep the numbers the hub gives the devices of their hardware name
    expect(link(OTHER_DEVICE)).toHaveTextContent(/^Mac mini M4 · no. 2$/);
    // a second label the same as the first: both tell themselves apart again
    act(() => deviceLabel(w, OTHER_DEVICE, 'rack a', 301));
    await waitFor(() => expect(link(OTHER_DEVICE)).toHaveTextContent(/^rack a · no. 1$/));
    expect(link(DEVICE)).toHaveTextContent(/^Rack A · no. 2$/);
    // the label changes: the newest verified one counts, and the numbers go
    act(() => deviceLabel(w, OTHER_DEVICE, 'Rack B', 302));
    await waitFor(() => expect(link(OTHER_DEVICE)).toHaveTextContent(/^Rack B$/));
    expect(link(DEVICE)).toHaveTextContent(/^Rack A$/);
    // the last device with its hardware name keeps its number: the hub cannot open the labels of the others
    expect(link(THIRD)).toHaveTextContent(/^Mac mini M4 · no. 1$/);
    expect(screen.getByTestId('platform-fleet.screen').textContent).not.toMatch(UUID);
    // no part of an ID either (calm pages C9)
    expect(screen.getByTestId('platform-fleet.screen').textContent).not.toMatch(/001[4-7]/);
  });

  it('names a platform device whose label is missing or only its hardware by its host name at the first visit, without writing a label (ADR-3033)', async () => {
    const w = await adminWorld();
    // DEVICE: the hardware name as its label (an earlier proposal); OTHER_DEVICE: no label; THIRD: a person's label
    deviceLabel(w, DEVICE, 'Mac mini M4', 300);
    deviceLabel(w, THIRD, 'Build machine', 301);
    w.client.on(GET, () =>
      fleetBody(w, {
        devices: [
          deviceJson({ name_hint: 'Mac mini M4', host_name: 'runner-07' }),
          deviceJson({ device_id: OTHER_DEVICE, name_hint: 'Mac mini M4', host_name: 'runner-08' }),
          deviceJson({ device_id: THIRD, name_hint: 'Mac mini M4', host_name: 'runner-09' }),
        ],
        vms: [],
        summary: { devices: 3, online: 3, paused: 0, vms: 0, memory_alarms: 0, active_vms: 0, active_sessions: 0 },
      }),
    );
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(3));
    expect(link(DEVICE)).toHaveTextContent(/^runner-07$/);
    expect(link(DEVICE)).toHaveAttribute('data-source', 'host');
    // column 1: the host name with the hardware model as its second line (06-web.md section 7.6)
    const nameCell = (id: string) => link(id).closest('[data-testid="platform-fleet.device.name"]') as HTMLElement;
    expect(within(nameCell(DEVICE)).getByTestId('platform-fleet.device.model')).toHaveTextContent(/^Mac mini M4$/);
    expect(link(OTHER_DEVICE)).toHaveTextContent(/^runner-08$/);
    expect(link(OTHER_DEVICE)).toHaveAttribute('data-source', 'host');
    // a person's label stays the name
    expect(link(THIRD)).toHaveTextContent(/^Build machine$/);
    expect(link(THIRD)).toHaveAttribute('data-source', 'label');
    // the names come from the hub's answer and the labels the client holds: no label is written for them
    expect((w.hub.events as { header: { kind: string } }[]).filter((e) => e.header.kind === 'device.profile')).toEqual(
      [],
    );
  });

  it('shows the active work apart from the inventory and orders by it; a paused device is paused alone', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => model(w));
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(4));
    // the owner's case: the first device holds 8 VMs, but only one carries work
    expect(tile('active')).toHaveTextContent(/^Active sessions74 active VMs$/);
    expect(tile('vms')).toHaveTextContent(/^VMs in total17/);
    // the four state counts of the hub add up to its devices
    expect(tile('offline')).toHaveTextContent(/^Offline1of 4 devices$/);
    expect(tile('paused')).toHaveTextContent(/^Paused1$/);
    expect(within(tile('paused')).getByText('1')).toHaveAttribute('data-tone', 'warn');
    expect(tile('online')).toHaveTextContent(/^Online2$/);
    const row = (device: string) => devices().find((item) => item.dataset.device === device)!;
    expect(within(row(DEVICE)).getByTestId('platform-fleet.device.vms')).toHaveAttribute('data-total', '8');
    expect(within(row(DEVICE)).getByTestId('platform-fleet.device.vms.groups')).toHaveTextContent(
      /^1 agent VM · 4 reserve VMs · 2 stopped · 1 set aside$/,
    );
    expect(within(row(DEVICE)).getByTestId('platform-fleet.device.active')).toHaveTextContent(
      /^2 sessions1 active VM$/,
    );
    // a pool of six VMs is no work; its running work VM is, and it runs no session: the two figures stand apart
    expect(within(row(THIRD)).getByTestId('platform-fleet.device.active')).toHaveTextContent(/^0 sessions1 active VM$/);
    expect(within(row(THIRD)).getByTestId('platform-fleet.device.vms')).toHaveAttribute('data-total', '7');
    expect(within(row(THIRD)).getByTestId('platform-fleet.device.vms.groups')).toHaveTextContent(
      /^6 reserve VMs · 1 work VM$/,
    );
    // paused is its one state, online or not: no second label beside it
    expect(within(row(THIRD)).getAllByTestId('platform-fleet.device.status.label')).toHaveLength(1);
    expect(within(row(THIRD)).getByTestId('platform-fleet.device.status.label')).toHaveTextContent(/^Paused$/);
    expect(within(row(THIRD)).getByTestId('platform-fleet.device.status.label')).toHaveAttribute('data-tone', 'warn');
    expect(within(row(THIRD)).queryByTestId('platform-fleet.device.paused')).toBeNull();
    // a device of an older hub: its work is not known, never zero
    expect(within(row(FOURTH)).getByTestId('platform-fleet.device.active')).toHaveTextContent(/^–$/);
    const order = () => devices().map((item) => item.dataset.device);
    const sortBy = (column: string) =>
      fireEvent.click(
        screen.getAllByTestId('platform-fleet.devices.sort').find((button) => button.dataset.column === column)!,
      );
    sortBy('active');
    await waitFor(() => expect(order()).toEqual([OTHER_DEVICE, DEVICE, THIRD, FOURTH]));
    sortBy('active');
    await waitFor(() => expect(order()).toEqual([FOURTH, THIRD, DEVICE, OTHER_DEVICE]));
    // by VMs the inventory decides: the reserve of six counts there
    sortBy('vms');
    await waitFor(() => expect(order()).toEqual([DEVICE, THIRD, OTHER_DEVICE, FOURTH]));
    cleanup();
    // the full list orders by the active work, the most first, and by its VMs
    const all = await adminWorld();
    all.client.on(GET, () => model(all));
    mount(all, at, '/platform/fleet/all');
    await waitFor(() => expect(devices()).toHaveLength(4));
    choose(screen.getByTestId('platform-fleet.all.sort'), 'most active sessions');
    expect(order()).toEqual([OTHER_DEVICE, DEVICE, THIRD, FOURTH]);
    choose(screen.getByTestId('platform-fleet.all.sort'), 'most VMs');
    expect(order()).toEqual([DEVICE, THIRD, OTHER_DEVICE, FOURTH]);
  });

  it('finds a device by its ID and filters the paused ones on the full list', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => model(w));
    mount(w, at, '/platform/fleet/all');
    await waitFor(() => expect(devices()).toHaveLength(4));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search devices' }), { target: { value: '0016' } });
    expect(devices().map((row) => row.dataset.device)).toEqual([THIRD]);
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    fireEvent.change(screen.getByLabelText('State'), { target: { value: 'paused' } });
    expect(devices().map((row) => row.dataset.device)).toEqual([THIRD]);
    choose(screen.getByTestId('platform-fleet.all.sort'), 'most active sessions');
    fireEvent.change(screen.getByLabelText('State'), { target: { value: '' } });
    expect(devices().map((row) => row.dataset.device)).toEqual([OTHER_DEVICE, DEVICE, THIRD, FOURTH]);
    expect(within(devices()[0]!).getByTestId('platform-fleet.device.active')).toHaveTextContent('5 sessions');
  });

  it('shows on the page of a device its hardware name, its pause and its work beside its inventory', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => model(w));
    deviceLabel(w, THIRD, 'Spare', 300);
    mount(w, at, `/platform/fleet/${THIRD}`);
    expect(await screen.findByTestId('platform-fleet.device.title')).toHaveTextContent(/^Spare$/);
    // its hardware model among its resources, in sight; its one state paused, the pause in words with since when
    expect(screen.getByTestId('platform-fleet.device.hardware-model')).toHaveTextContent(/^HardwareMac mini M4$/);
    expect(screen.getByTestId('platform-fleet.device.status.label')).toHaveTextContent(/^Paused$/);
    expect(screen.getByTestId('platform-fleet.device.reasons')).toHaveTextContent(
      /^Paused for new sessions, since .+$/,
    );
    // paused, nothing wrong: its values are closed until asked for
    expect(valuesToggle()).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(valuesToggle());
    const pause = screen.getByTestId('platform-fleet.device.pause');
    expect(pause).toHaveTextContent('Paused');
    expect(within(pause).getByTestId('platform-fleet.device.pause.reason')).toHaveTextContent(/^firmware update$/);
    // the operator who paused it is never named by an ID
    expect(pause.textContent).not.toContain(OWNER);
    expect(screen.getByTestId('platform-fleet.device.work')).toHaveTextContent('0 sessions');
    // the number of all its VMs, without the groups: its group disclosures below count them (one level only)
    expect(screen.getByTestId('platform-fleet.device.inventory')).toHaveTextContent(/^All VMs7$/);
    expect(screen.queryByTestId('platform-fleet.device.vms.groups')).toBeNull();
    cleanup();
    // a device named by its hardware name keeps the hardware model among its resources as well
    const hinted = await adminWorld();
    hinted.client.on(GET, () => model(hinted));
    mount(hinted, at, `/platform/fleet/${OTHER_DEVICE}`);
    expect(await screen.findByTestId('platform-fleet.device.title')).toHaveTextContent(/^Mac mini M4 · no. 2$/);
    expect(screen.getByTestId('platform-fleet.device.hardware-model')).toHaveTextContent(/^HardwareMac mini M4$/);
    cleanup();
    // a device without a hardware name and without a pause: a dash and no pause
    const other = await adminWorld();
    other.client.on(GET, () => model(other));
    mount(other, at, `/platform/fleet/${FOURTH}`);
    expect(await screen.findByTestId('platform-fleet.device.title')).toHaveTextContent(
      /^Device without a readable name · no. 1$/,
    );
    expect(screen.getByTestId('platform-fleet.device.hardware-model')).toHaveTextContent(/^Hardware–$/);
    if (valuesToggle().getAttribute('aria-expanded') === 'false') fireEvent.click(valuesToggle());
    expect(screen.getByTestId('platform-fleet.device.version')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.device.pause')).toBeNull();
    cleanup();
    // a hardware name that is not of a Mac's form stands whole
    const linux = await adminWorld();
    linux.client.on(GET, () => {
      const body = model(linux);
      const named = (device: Record<string, unknown>) =>
        device.device_id === FOURTH ? { ...device, name_hint: 'ThinkCentre M90q Gen 4' } : device;
      return { ...body, devices: (body.devices as Record<string, unknown>[]).map(named) };
    });
    mount(linux, at, `/platform/fleet/${FOURTH}`);
    expect(await screen.findByTestId('platform-fleet.device.hardware-model')).toHaveTextContent(
      /^HardwareThinkCentre M90q Gen 4$/,
    );
  });

  it('speaks German', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => model(w));
    mount(w, at, '/platform/fleet', {}, 'de');
    await waitFor(() => expect(devices()).toHaveLength(4));
    expect(tile('active')).toHaveTextContent(/^Aktive Sessions74 aktive VMs$/);
    expect(tile('vms')).toHaveTextContent(/^VMs insgesamt17$/);
    expect(tile('offline')).toHaveTextContent(/^Offline1von 4 Geräten$/);
    expect(tile('paused')).toHaveTextContent(/^Pausiert1$/);
    expect(tile('restricted')).toHaveTextContent(/^Eingeschränkt0$/);
    expect(tile('online')).toHaveTextContent(/^Online2$/);
    // four devices, all on the page: the plain way to the full list
    expect(screen.getByTestId('platform-fleet.full-list')).toHaveTextContent(/^Vollständige Liste öffnen$/);
    expect(link(FOURTH)).toHaveTextContent(/^Gerät ohne lesbaren Namen · Nr. 1$/);
    expect(
      within(screen.getByRole('table'))
        .getAllByRole('columnheader')
        .map((header) => header.textContent),
    ).toEqual(['Gerät', 'Zustand', 'Freie Kapazität', 'Zuletzt gesehen', 'Aktive Arbeit', 'Alle VMs', 'Aktionen']);
    const landingRow = devices().find((item) => item.dataset.device === DEVICE)!;
    expect(within(landingRow).getByTestId('platform-fleet.device.active')).toHaveTextContent(/^2 Sessions1 aktive VM$/);
    expect(within(landingRow).getByTestId('platform-fleet.device.vms.groups')).toHaveTextContent(
      /^1 Agenten-VM · 4 Reserve-VMs · 2 gestoppt · 1 beiseitegestellt$/,
    );
    const third = devices().find((item) => item.dataset.device === THIRD)!;
    expect(within(third).getByTestId('platform-fleet.device.status.label')).toHaveTextContent(/^Pausiert$/);
    expect(within(third).getByTestId('platform-fleet.device.status')).toHaveAttribute(
      'title',
      expect.stringMatching(/^Für neue Sessions pausiert, seit .+$/),
    );
    expect(
      within(screen.getByTestId('platform-fleet.filter.state'))
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['Alle', 'Offline', 'Pausiert', 'Eingeschränkt', 'Online']);
    expect(
      within(screen.getByTestId('platform-fleet.filter.sort'))
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toContain('Meiste VMs');
    cleanup();
    // the full list keeps the active work and the groups of the VMs in German
    const all = await adminWorld();
    all.client.on(GET, () => model(all));
    mount(all, at, '/platform/fleet/all', {}, 'de');
    await waitFor(() => expect(devices()).toHaveLength(4));
    const row = devices().find((item) => item.dataset.device === DEVICE)!;
    expect(within(row).getByTestId('platform-fleet.device.active')).toHaveTextContent(/^2 Sessions1 aktive VM$/);
    expect(within(row).getByTestId('platform-fleet.device.vms.groups')).toHaveTextContent(
      /^1 Agenten-VM · 4 Reserve-VMs · 2 gestoppt · 1 beiseitegestellt$/,
    );
  });

  it('says one session and one active VM in the singular, in English and German', async () => {
    const single = (w: OrgWorld) =>
      fleetBody(w, {
        devices: [
          deviceJson({
            group_counts: { ...NO_GROUPS, agent: 3, pool: 2, work: 1, ci: 1, stopped: 1 },
            active: { sessions: 1, vms: 1 },
          }),
        ],
        vms: [],
        summary: { devices: 1, online: 1, paused: 0, vms: 8, memory_alarms: 0, active_vms: 1, active_sessions: 1 },
      });
    for (const [locale, figureText, cell, groups] of [
      [
        'en',
        /^Active sessions11 active VM$/,
        /^1 session1 active VM$/,
        /^3 agent VMs · 2 reserve VMs · 1 work VM · 1 CI VM · 1 stopped$/,
      ],
      [
        'de',
        /^Aktive Sessions11 aktive VM$/,
        /^1 Session1 aktive VM$/,
        /^3 Agenten-VMs · 2 Reserve-VMs · 1 Work-VM · 1 CI-VM · 1 gestoppt$/,
      ],
    ] as const) {
      const w = await adminWorld();
      w.client.on(GET, () => single(w));
      mount(w, at, '/platform/fleet', {}, locale);
      await waitFor(() => expect(devices()).toHaveLength(1));
      expect(tile('active')).toHaveTextContent(figureText);
      expect(within(devices()[0]!).getByTestId('platform-fleet.device.active')).toHaveTextContent(cell);
      expect(within(devices()[0]!).getByTestId('platform-fleet.device.vms.groups')).toHaveTextContent(groups);
      // eight VMs: the word of a phone's row in the plural
      expect(within(devices()[0]!).getByTestId('platform-fleet.device.vms.word')).toHaveTextContent(/^VMs$/);
      cleanup();
      // one VM: the word in the singular, "1 VM"
      const one = await adminWorld();
      one.client.on(GET, () =>
        fleetBody(one, {
          devices: [deviceJson({ group_counts: { ...NO_GROUPS, agent: 1 } })],
          vms: [],
          summary: { devices: 1, online: 1, paused: 0, vms: 1, memory_alarms: 0, active_vms: 0, active_sessions: 0 },
        }),
      );
      mount(one, at, '/platform/fleet', {}, locale);
      await waitFor(() => expect(devices()).toHaveLength(1));
      const vms = within(devices()[0]!).getByTestId('platform-fleet.device.vms');
      expect(vms.firstElementChild).toHaveTextContent(/^1 VM$/);
      expect(within(vms).getByTestId('platform-fleet.device.vms.word')).toHaveTextContent(/^VM$/);
      cleanup();
    }
  });
});

describe('platform overview: short names, the model below them and the rows of a phone', () => {
  const BASE = { vm_memory_budget_mib: 1, vm_memory_used_mib: 0, pool_ready: 1 };
  const id = (index: number) => `01930014-0000-7000-8000-0000000003${String(index).padStart(2, '0')}`;
  /** Nine devices with their hardware names and the labels their owners gave them. */
  const PAIRS = [
    ['Mac Studio M3 Ultra', 'runner-02 Mac Studio M3 Ultra'],
    ['Mac Studio M3 Ultra', 'runner-03 · Mac Studio M3 Ultra · 96 GB'],
    ['Mac mini M4 Pro', 'Mac mini M4 Pro (runner-256)'],
    ['Mac mini M4 Pro', 'runner-04 - Mac mini M4 Pro - 18 cores - 64 GB RAM'],
    ['Mac Studio M4 Max', 'RUNNER-05 | mac studio m4 max'],
    ['Mac Studio M4 Max', 'runner-06'],
    ['Mac mini M4', 'runner-07 Mac mini M4'],
    // a label that is only the hardware name, and a device without a label: the hardware name with its number
    ['Mac Studio M3 Ultra', 'Mac Studio M3 Ultra'],
    ['Mac Studio M3 Ultra', null],
  ] as const;

  function label(w: OrgWorld, device: string, text: string, seq: number) {
    putEvents(w.store, w.org, [
      {
        org: w.org,
        scopeId: w.org,
        scopeSeq: seq,
        receivedAt: null,
        event: {},
        status: 'verified' as const,
        code: null,
        header: { kind: 'device.profile', ref: device, author: w.me.id, wg: '', id: `short-label-${seq}` },
        body: { label: text },
      },
    ]);
  }

  /** The overview of the nine devices, each with its own free capacity (the first the most). */
  function nine(w: OrgWorld) {
    return fleetBody(w, {
      devices: PAIRS.map(([hint], index) =>
        deviceJson({
          device_id: id(index),
          name_hint: hint,
          capacity: { ...BASE, cpus: 12, memory_total_mib: 32 * 1024 },
          load_use: loadJson((index + 1) * 10),
          latest: sample(new Date().toISOString(), { mem_share: 0.5, disk_share: 0.25 }),
        }),
      ),
      vms: [],
      summary: {
        devices: 9,
        online: 9,
        paused: 0,
        vms: 0,
        memory_alarms: 0,
        active_vms: 0,
        active_sessions: 0,
        states: { offline: 0, paused: 0, restricted: 0, online: 9 },
      },
    });
  }

  async function landing(locale: 'en' | 'de' = 'en') {
    const w = await adminWorld();
    w.client.on(GET, () => nine(w));
    PAIRS.forEach(([, text], index) => {
      if (text !== null) label(w, id(index), text, 500 + index);
    });
    mount(w, at, '/platform/fleet', {}, locale);
    // the table renders the first `LANDING_ROWS` of the nine, the hub's order
    await waitFor(() => expect(devices()).toHaveLength(LANDING_ROWS));
    await waitFor(() => expect(link(0)).toHaveTextContent(/^runner-02$/));
    return w;
  }

  const row = (index: number) => devices().find((item) => item.dataset.device === id(index))!;
  const link = (index: number) => within(row(index)).getByTestId('platform-fleet.device.link');
  const model = (index: number) => within(row(index)).queryByTestId('platform-fleet.device.model');
  const sortBy = (column: string) =>
    fireEvent.click(
      screen.getAllByTestId('platform-fleet.devices.sort').find((button) => button.dataset.column === column)!,
    );

  it('names each device by its own name in the first column, with its hardware model smaller below it', async () => {
    await landing();
    expect([0, 1, 2, 3, 4].map((index) => link(index).textContent)).toEqual([
      'runner-02',
      'runner-03',
      'runner-256',
      'runner-04',
      'RUNNER-05',
    ]);
    // the whole label stays the title of the link
    expect(link(1)).toHaveAttribute('title', 'runner-03 · Mac Studio M3 Ultra · 96 GB');
    // the hardware model in one place, below the name; no columns of type, model, chip or variant
    expect(model(0)).toHaveTextContent(/^Mac Studio M3 Ultra$/);
    expect(model(0)).toHaveClass('text-xs');
    expect(link(0).closest('td, [data-column]')).toContainElement(model(0));
    expect(row(0).querySelector('[data-column="chip"]')).toBeNull();
    // the menu, the way to the device and the load bar are named by the short name
    expect(within(row(0)).getByRole('button', { name: 'Actions for runner-02' })).toBeInTheDocument();
    expect(link(0)).toHaveAttribute('href', `/platform/fleet/${id(0)}`);
    expect(within(row(0)).getByRole('img', { name: 'Free capacity of runner-02: 90% free' })).toBeInTheDocument();
    // the other four come onto the page with the least free first
    sortBy('load');
    await waitFor(() => expect([5, 6].map((index) => link(index).textContent)).toEqual(['runner-06', 'runner-07']));
    // a label without hardware has no title
    expect(link(5)).not.toHaveAttribute('title');
    expect(model(5)).toHaveTextContent(/^Mac Studio M4 Max$/);
    // a label that is only hardware and a device without a label: the hardware name, told apart by the number, and
    // no second line of the same words
    expect(link(7)).toHaveTextContent(/^Mac Studio M3 Ultra · no\. 2$/);
    expect(link(8)).toHaveTextContent(/^Mac Studio M3 Ultra · no\. 1$/);
    expect([link(7).dataset.source, link(8).dataset.source]).toEqual(['label', 'hint']);
    expect(model(7)).toBeNull();
    expect(model(8)).toBeNull();
    // still no ID on the page
    expect(screen.getByTestId('platform-fleet.screen').textContent).not.toMatch(UUID);
  });

  it('orders by the free capacity, and shows the first LANDING_ROWS rows of the chosen order at every size', async () => {
    await landing();
    const order = () => devices().map((item) => item.dataset.device);
    sortBy('load');
    // the first five of the order stand on the page, as cards on a phone and as table rows from `md` on: the table
    // renders them and no more (its `limit`, Review 2 of #3035), so the page with its charts open stays as low as the
    // rows can (06-web.md §12.3c, ADR-3035; above C2 on the desktop by ADR-3757 point 9) and no hidden row is in the page
    await waitFor(() => expect(order()).toEqual([8, 7, 6, 5, 4].map(id)));
    expect(devices()).toHaveLength(LANDING_ROWS);
    for (const item of devices()) expect(item).not.toHaveClass('hidden');
    // a new order brings other devices into the five
    sortBy('load');
    await waitFor(() => expect(order()).toEqual([0, 1, 2, 3, 4].map(id)));
    // every device stays reachable through the full list, at every size (there is no total row any more), which opens
    // in the order chosen here
    const footer = screen.getByTestId('platform-fleet.devices.footer');
    expect(footer).toContainElement(screen.getByTestId('platform-fleet.show-all'));
    expect(screen.getByTestId('platform-fleet.show-all')).toHaveAttribute('href', '/platform/fleet/all?sort=load');
    expect(footer).not.toHaveClass('md:hidden');
    expect(screen.queryByTestId('platform-fleet.total')).toBeNull();
  });

  it('speaks German and keeps the whole label on the device page and in the search', async () => {
    await landing('de');
    expect(within(row(0)).getByTestId('platform-fleet.device.status.label')).toHaveTextContent(/^Online$/);
    expect(tile('restricted')).toHaveTextContent(/^Eingeschränkt0$/);
    expect(tile('paused')).toHaveTextContent(/^Pausiert0$/);
    expect(tile('offline')).toHaveTextContent(/^Offline0von 9 Geräten$/);
    expect(screen.getAllByRole('columnheader').find((cell) => cell.dataset.column === 'load')).toHaveTextContent(
      /^Freie Kapazität$/,
    );
    expect(
      within(row(0)).getByRole('img', { name: /^Freie Kapazität von runner-02: 90\s?% frei$/ }),
    ).toBeInTheDocument();
    expect(within(row(0)).getByTestId('platform-fleet.device.load-use')).toHaveAttribute(
      'title',
      expect.stringMatching(/^Begrenzt durch Arbeitsspeicher, gemessen /),
    );
    cleanup();
    const w = await adminWorld();
    w.client.on(GET, () => nine(w));
    label(w, id(1), 'runner-03 · Mac Studio M3 Ultra · 96 GB', 600);
    mount(w, at, `/platform/fleet/${id(1)}`);
    await waitFor(() => expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^runner-03$/));
    fireEvent.click(valuesToggle());
    expect(screen.getByTestId('platform-fleet.device.label')).toHaveTextContent(
      'runner-03 · Mac Studio M3 Ultra · 96 GB',
    );
    cleanup();
    const all = await adminWorld();
    all.client.on(GET, () => nine(all));
    label(all, id(1), 'runner-03 · Mac Studio M3 Ultra · 96 GB', 600);
    mount(all, at, '/platform/fleet/all');
    await waitFor(() => expect(devices()).toHaveLength(9));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search devices' }), { target: { value: '96 GB' } });
    await waitFor(() => expect(devices().map((item) => item.dataset.device)).toEqual([id(1)]));
    expect(within(devices()[0]!).getByTestId('platform-fleet.device.link')).toHaveTextContent(/^runner-03$/);
  });
});

describe('platform overview: device monitoring judges the physical host only (08-monitoring.md section 1.2)', () => {
  /** The memory inside a VM as its guest reports it: `alarms` raised, or calm. */
  const guest = (alarms: readonly string[]) => ({
    ...sample(new Date().toISOString(), { state: 'running' }),
    guest_mem_total_bytes: 8 * GIB,
    guest_mem_available_bytes: alarms.length > 0 ? GIB / 2 : 6 * GIB,
    guest_mem_available_share: alarms.length > 0 ? 0.0625 : 0.75,
    mem_reserve_bytes: 820 * 2 ** 20,
    swap_total_bytes: 0,
    mem_psi_some_avg10: alarms.length > 0 ? 12 : 0,
    mem_psi_some_avg60: alarms.length > 0 ? 9 : 0,
    mem_psi_full_avg10: 0,
    mem_psi_full_avg60: 0,
    oom_kills: alarms.includes('oom') ? 1 : 0,
    mem_state: alarms.length > 0 ? 'full' : 'ok',
    mem_alarms: alarms,
  });
  /** The three base counters of a capacity. */
  const CAPACITY_BASE = {
    vm_memory_budget_mib: 28_672,
    vm_memory_used_mib: 12_288,
    pool_ready: 1,
  };
  /** The room for VMs a current runner reports (CAPACITY-STATE), with the free disk of its VM volume. */
  const ROOM = {
    vm_memory_budget_mib: 28_672,
    vm_memory_used_mib: 12_288,
    pool_ready: 1,
    cpus: 24,
    disk_free_mib: 92_160,
    memory_free_mib: 8192,
    memory_measured_free_mib: 12_288,
    memory_promised_mib: 16_384,
    memory_promise_max_mib: 24_576,
    memory_queued_mib: 16_384,
    vms_queued: 2,
  };
  /** A healthy host whose guest alarms (reserve, pressure, OOM) and a VM set aside after a failed restart, beside a
   *  host under pressure whose guests are calm. */
  const world = (w: OrgWorld) => ({
    devices: [
      deviceJson({
        latest: sample(new Date().toISOString()),
        capacity: ROOM,
        group_counts: { ...NO_GROUPS, agent: 1, broken: 1 },
      }),
      deviceJson({
        device_id: OTHER_DEVICE,
        name_hint: 'Mac mini M4',
        latest: sample(new Date().toISOString(), { mem_used_bytes: 7.6 * GIB, mem_share: 0.95 }),
        capacity_low: true,
        capacity_reasons: ['memory'],
        group_counts: { ...NO_GROUPS, agent: 1 },
        load_use: loadJson(95),
        status: statusJson('restricted', ['capacity_low']),
      }),
    ],
    vms: [
      vmJson('vm-00000011', { org_id: w.org, wg_id: w.org, latest: guest(['reserve', 'pressure', 'oom']) }),
      vmJson('vm-00000012', { state: 'stopped', broken: true, group: 'broken', latest: null }),
      vmJson('vm-00000013', { device_id: OTHER_DEVICE, latest: guest([]) }),
    ],
    orgs: [{ org_id: w.org, private: false, owner_id: null }],
    summary: {
      devices: 2,
      online: 2,
      paused: 0,
      vms: 3,
      memory_alarms: 1,
      active_vms: 2,
      active_sessions: 2,
      states: { offline: 0, paused: 0, restricted: 1, online: 1 },
    },
  });
  const rowOf = (id: string) => devices().find((item) => item.dataset.device === id)!;

  it('keeps a healthy host with an alarming guest calm on the landing page and the full list', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => world(w));
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(2));
    // no VM alarm banner, no figure "VMs that need attention" – also not labelled as a VM figure
    expect(screen.queryByTestId('platform-fleet.memory-warning')).toBeNull();
    // the healthy host is online, the host under pressure restricted by the hub: the one state says so, nothing about
    // its guests
    expect(within(rowOf(DEVICE)).getByTestId('platform-fleet.device.status.label')).toHaveTextContent(/^Online$/);
    expect(within(rowOf(OTHER_DEVICE)).getByTestId('platform-fleet.device.status.label')).toHaveTextContent(
      /^Restricted$/,
    );
    expect(screen.queryByTestId('platform-fleet.tile.limited')).toBeNull();
    // the healthy host: no notice and no column of one, its VM set aside only in neutral words
    const healthy = rowOf(DEVICE);
    expect(within(healthy).queryByTestId('platform-fleet.device.warnings')).toBeNull();
    expect(healthy.querySelector('[data-column="warning"]')).toBeNull();
    const groups = within(healthy).getByTestId('platform-fleet.device.vms.groups');
    expect(groups).toHaveTextContent(/^1 agent VM · 1 set aside$/);
    expect(groups).toHaveClass('text-gray-600');
    expect(groups.querySelector('.text-red-800')).toBeNull();
    // the inventory count and the way to the VMs stay
    expect(within(healthy).getByTestId('platform-fleet.device.vms')).toHaveAttribute('data-total', '2');
    expect(within(healthy).getByTestId('platform-fleet.device.link')).toHaveAttribute(
      'href',
      `/platform/fleet/${DEVICE}`,
    );
    // the list names where its values come from
    expect(infoTexts('platform-fleet.devices.info')).toEqual([
      expect.stringMatching(/^Each row is a physical host with its one state and its free capacity/),
    ]);
    // the host under pressure with calm guests: its low capacity is the reason of its state, and the tile counts it
    expect(within(rowOf(OTHER_DEVICE)).getByTestId('platform-fleet.device.status.hint')).toHaveTextContent(
      /^: Capacity low: memory$/,
    );
    expect(within(rowOf(OTHER_DEVICE)).queryByTestId('platform-fleet.device.capacity-low')).toBeNull();
    expect(tile('restricted')).toHaveTextContent(/^Restricted1$/);
    // the state of the filter card keeps the host under pressure alone
    fireEvent.change(screen.getByTestId('platform-fleet.filter.state'), { target: { value: 'restricted' } });
    await waitFor(() => expect(devices().map((item) => item.dataset.device)).toEqual([OTHER_DEVICE]));
    cleanup();
    // the full list: the state holds the host under pressure alone, and orders it first
    const all = await adminWorld();
    all.client.on(GET, () => world(all));
    const { router } = mount(all, at, '/platform/fleet/all?sort=state');
    await waitFor(() => expect(devices()).toHaveLength(2));
    expect(devices().map((item) => item.dataset.device)).toEqual([OTHER_DEVICE, DEVICE]);
    expect(within(rowOf(DEVICE)).queryByTestId('platform-fleet.device.warnings')).toBeNull();
    fireEvent.change(screen.getByLabelText('State'), { target: { value: 'restricted' } });
    expect(address(router)).toBe('/platform/fleet/all?sort=state&state=restricted');
    expect(devices().map((item) => item.dataset.device)).toEqual([OTHER_DEVICE]);
    expect(screen.queryByTestId('platform-fleet.memory-warning')).toBeNull();
  });

  it('shows the VM alarms, the VM set aside and every VM diagnostic after the drill-down, apart from the host', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => world(w));
    mount(w, at, `/platform/fleet/${DEVICE}`);
    const device = await screen.findByTestId('platform-fleet.device');
    openDeviceValues();
    // the device itself: no capacity warning, no notice of its VMs
    expect(within(device).queryByTestId('platform-fleet.device.capacity-low')).toBeNull();
    expect(within(device).queryByTestId('platform-fleet.device.broken')).toBeNull();
    expect(infoTexts('platform-fleet.device.values.info', device)[0]).toMatch(/^Values of the physical host/);
    // the VM groups are the VM context: the alarming VM's group and the group "Set aside" open by themselves
    expect(group('agent')).toHaveAttribute('data-attention', 'true');
    expect(group('broken')).toHaveAttribute('data-attention', 'true');
    expect(within(group('broken')).getByTestId('platform-fleet.group.vms')).toHaveAttribute('data-open', 'true');
    const broken = within(group('broken')).getByTestId('platform-fleet.vm');
    expect(within(broken).getByTestId('platform-fleet.vm.broken')).toHaveTextContent(
      'Set aside after a failed restart',
    );
    expect(within(broken).getByTestId('platform-fleet.vm.state')).toHaveAttribute('data-tone', 'bad');
    // the guest's diagnostics stay complete at the VM: light with its alarms, memory inside, reserve, pressure, OOM
    const vm = within(group('agent')).getByTestId('platform-fleet.vm');
    const light = within(vm).getByTestId('platform-fleet.vm.memory-state');
    expect(light).toHaveTextContent(/^Memory at the limit/);
    expect(light).toHaveAttribute('data-alarms', 'reserve,pressure,oom');
    openValues(vm);
    expect(within(vm).getByTestId('platform-fleet.vm.memory.inside')).toHaveTextContent('512 MiB of 8.0 GiB');
    expect(within(vm).getByTestId('platform-fleet.vm.memory.pressure')).toHaveTextContent('some 9 %');
    expect(within(vm).getByTestId('platform-fleet.vm.memory.oom')).toHaveTextContent('1');
    expect(within(vm).getByTestId('platform-fleet.vm.memory.swap')).toHaveTextContent('none set up');
    // the host's pressure and swap are not measured: never the guest's 9 % or its swap in their place
    for (const id of ['platform-fleet.device.pressure', 'platform-fleet.device.swap']) {
      const value = within(device).getByTestId(id);
      expect(value).toHaveTextContent(/Not measured$/);
      expect(value).not.toHaveTextContent(/%|none set up/);
    }
  });

  it('shows the host values measured on the host apart from the room the hub reserved', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => world(w));
    mount(w, at, `/platform/fleet/${DEVICE}`);
    const device = await screen.findByTestId('platform-fleet.device');
    openDeviceValues();
    // a fresh sample of an online host: current values, nothing greyed
    expect(within(device).getByTestId('platform-fleet.device.cpu')).toHaveTextContent(
      /^CPU1\.5 of 24 cores93\.8% free$/,
    );
    expect(within(device).getByTestId('platform-fleet.device.memory')).toHaveTextContent(
      /^Memory6\.0 GiB of 8\.0 GiB25% free$/,
    );
    expect(within(device).getByTestId('platform-fleet.device.disk')).toHaveTextContent('10 GiB of 100 GiB90% free');
    for (const value of within(device).getAllByTestId('platform-fleet.host-value'))
      expect(value).toHaveAttribute('data-stale', 'false');
    // the sample names the disk: the runner's free disk of the same volume is not shown a second time (§12.3b)
    expect(within(device).queryByTestId('platform-fleet.device.disk-free')).toBeNull();
    expect(within(device).getByTestId('platform-fleet.device.pressure')).toHaveTextContent(
      /^macOS memory pressureNot measured$/,
    );
    expect(within(device).getByTestId('platform-fleet.device.swap')).toHaveTextContent(
      /^Swap of the hostNot measured$/,
    );
    // the room for VMs: a measurement apart from two reservations, a named region of its own
    const room = screen.getByRole('region', { name: 'Room for VMs' });
    expect(within(room).getByTestId('platform-fleet.device.room.free')).toHaveTextContent(
      /^Memory really free for VMs \(measured\)12 GiB$/,
    );
    expect(within(room).getByText('12 GiB')).toHaveAttribute('data-kind', 'measured');
    expect(within(room).getByTestId('platform-fleet.device.room.promised')).toHaveTextContent(
      /^Memory promised to VMs \(reserved\)16 GiB of 24 GiB$/,
    );
    expect(within(room).getByTestId('platform-fleet.device.room.queued')).toHaveTextContent(
      /^VMs waiting \(reserved\)2 with 16 GiB$/,
    );
    for (const id of ['platform-fleet.device.room.promised', 'platform-fleet.device.room.queued'])
      expect(within(room).getByTestId(id).querySelector('[data-kind]')).toHaveAttribute('data-kind', 'reserved');
    expect(screen.queryByTestId('platform-fleet.device.room.offline')).toBeNull();
  });

  it('names the one room figure of a runner before CAPACITY-STATE as room less its queue, never as measured', async () => {
    const w = await adminWorld();
    // such a runner reports `memory_free_mib` (the room for new VMs already less its queue) without the measured free RAM
    const older = { ...CAPACITY_BASE, cpus: 24, memory_free_mib: 6144 };
    w.client.on(GET, () => ({
      devices: [deviceJson({ latest: sample(new Date().toISOString()), capacity: older })],
      vms: [],
      orgs: [],
      summary: { ...EMPTY_SUMMARY, devices: 1, online: 1 },
    }));
    for (const [locale, label] of [
      ['en', /^Room for new VMs \(less its queue\)6\.0 GiB$/],
      ['de', /^Platz für neue VMs \(abzüglich der Warteschlange\)6,0 GiB$/],
    ] as const) {
      mount(w, at, `/platform/fleet/${DEVICE}`, {}, locale);
      await screen.findByTestId('platform-fleet.device');
      openDeviceValues();
      const left = screen.getByTestId('platform-fleet.device.room.left');
      expect(left).toHaveTextContent(label);
      expect(left.querySelector('[data-kind]')).toHaveAttribute('data-kind', 'room');
      expect(screen.queryByTestId('platform-fleet.device.room.free')).toBeNull();
      expect(screen.getByTestId('platform-fleet.device.room').querySelector('[data-kind="measured"]')).toBeNull();
      cleanup();
    }
  });

  it('says honestly what is missing: an old runner, an offline device and a stale sample', async () => {
    const w = await adminWorld();
    const old = new Date(Date.now() - 3_600_000).toISOString();
    w.client.on(GET, () => ({
      devices: [
        // an older runner: no free disk, no room figures; its newest sample is an hour old, and so is its free capacity
        deviceJson({
          latest: sample(old, { reachable: false }),
          stale: true,
          load_use: loadJson(40, 'disk', { measured_at: old, fresh: false }),
          status: statusJson('restricted', ['not_reachable']),
        }),
        // offline, with the room and the free disk of its last report, and the free capacity of its last report
        deviceJson({
          device_id: OTHER_DEVICE,
          online: false,
          latest: null,
          stale: true,
          capacity: ROOM,
          status: statusJson('offline', ['offline']),
        }),
      ],
      vms: [],
      orgs: [],
      summary: { ...EMPTY_SUMMARY, devices: 2, online: 1 },
    }));
    mount(w, at, '/platform/fleet/all');
    // the free capacity of a measurement that is not fresh, and of an offline device, is greyed as the last report,
    // never shown as current
    await waitFor(() => expect(devices().length).toBe(2));
    for (const row of devices()) {
      const bar = within(row).getByTestId('platform-fleet.load.value');
      expect(bar).toHaveAttribute('data-stale', 'true');
      expect(bar).toHaveTextContent('(last report)');
      // greyed by colour, never by opacity: the words keep their contrast (06-web.md §12.3)
      expect(bar).toHaveClass('text-gray-600');
      expect(bar.className).not.toMatch(/opacity/);
    }
    expect(screen.queryByTestId('platform-fleet.device.unreachable')).toBeNull();
    cleanup();
    const view = mount(w, at, `/platform/fleet/${DEVICE}`);
    const device = await screen.findByTestId('platform-fleet.device');
    openDeviceValues();
    expect(within(device).getByTestId('platform-fleet.device.age')).toHaveAttribute('data-stale', 'true');
    // every host value of the hour-old sample: greyed, "last report"
    for (const id of [
      'platform-fleet.device.cpu',
      'platform-fleet.device.memory',
      'platform-fleet.device.disk',
      'platform-fleet.device.uptime',
      'platform-fleet.device.network',
    ]) {
      expect(within(device).getByTestId(id)).toHaveTextContent(/\(last report\)$/);
      expect(within(within(device).getByTestId(id)).getByTestId('platform-fleet.host-value')).toHaveAttribute(
        'data-stale',
        'true',
      );
    }
    // its reachability is the value of the old sample: greyed as the last report and no longer red
    const reach = within(device).getByTestId('platform-fleet.device.reachable');
    expect(reach).toHaveTextContent(/^ReachabilityUnreachablemeasured .+\(last report\)$/);
    expect(within(reach).getByTestId('platform-fleet.host-value')).toHaveAttribute('data-stale', 'true');
    expect(within(reach).getByTestId('platform-fleet.host-value')).not.toHaveClass('text-red-800');
    // the runner reports no free disk: no line for it, the disk of the sample stands
    expect(within(device).queryByTestId('platform-fleet.device.disk-free')).toBeNull();
    expect(within(device).getByTestId('platform-fleet.device.pressure')).toHaveTextContent(/Not measured$/);
    expect(within(device).getByTestId('platform-fleet.device.swap')).toHaveTextContent(/Not measured$/);
    expect(screen.queryByTestId('platform-fleet.device.room')).toBeNull();
    void view.router.navigate(`/platform/fleet/${OTHER_DEVICE}`);
    await waitFor(() =>
      expect(screen.getByTestId('platform-fleet.device')).toHaveAttribute('data-device', OTHER_DEVICE),
    );
    openDeviceValues();
    // no sample at all: dashes, never zero, and nothing marked as a last report
    expect(screen.getByTestId('platform-fleet.device.memory')).toHaveTextContent(/^Memory– of –$/);
    // the free disk of an offline device's last heartbeat: greyed as its last report, never as current
    const free = screen.getByTestId('platform-fleet.device.disk-free');
    expect(free).toHaveTextContent(/^Free disk \(VM volume\)90 GiB\(last report\)$/);
    expect(within(free).getByTestId('platform-fleet.host-value')).toHaveAttribute('data-stale', 'true');
    expect(screen.getByTestId('platform-fleet.device.room.offline')).toHaveTextContent(
      'The device is offline: this is its last report.',
    );
    expect(screen.getByTestId('platform-fleet.device.age')).toHaveTextContent('No data');
  });

  it('adds no "last report" to a value the old sample does not carry, and greys the free disk of an offline device', async () => {
    const w = await adminWorld();
    const old = new Date(Date.now() - 3_600_000).toISOString();
    w.client.on(GET, () => ({
      devices: [
        deviceJson({
          online: false,
          stale: true,
          // the runner sent no disk with this sample (`device.py`: no `df` answer) and no memory (no `vm_stat` answer)
          latest: sample(old, {
            disk_used_bytes: null,
            disk_limit_bytes: null,
            disk_share: null,
            mem_used_bytes: null,
            mem_limit_bytes: null,
            mem_share: null,
          }),
          capacity: ROOM,
        }),
      ],
      vms: [],
      orgs: [],
      summary: { ...EMPTY_SUMMARY, devices: 1, online: 0 },
    }));
    mount(w, at, `/platform/fleet/${DEVICE}`);
    const device = await screen.findByTestId('platform-fleet.device');
    openDeviceValues();
    const disk = within(device).getByTestId('platform-fleet.device.disk');
    expect(disk).toHaveTextContent(/^Disk– of –$/);
    expect(within(disk).getByTestId('platform-fleet.host-value')).toHaveAttribute('data-stale', 'false');
    // the sample names no disk: the free disk of the last heartbeat stands, greyed as the device is offline
    expect(within(device).getByTestId('platform-fleet.device.disk-free')).toHaveTextContent(
      /^Free disk \(VM volume\)90 GiB\(last report\)$/,
    );
    // the memory the sample lacks stays a plain dash as well
    const memory = within(device).getByTestId('platform-fleet.device.memory');
    expect(memory).toHaveTextContent(/^Memory– of –$/);
    expect(within(memory).getByTestId('platform-fleet.host-value')).toHaveAttribute('data-stale', 'false');
    // the values the old sample does carry are greyed
    expect(within(device).getByTestId('platform-fleet.device.cpu')).toHaveTextContent(/\(last report\)$/);
    expect(within(device).getByTestId('platform-fleet.device.uptime')).toHaveTextContent(/\(last report\)$/);
  });

  it('greys a memory of an old sample that names its total without the bytes in use', async () => {
    const w = await adminWorld();
    const old = new Date(Date.now() - 3_600_000).toISOString();
    w.client.on(GET, () => ({
      devices: [
        deviceJson({
          stale: true,
          latest: sample(old, { mem_used_bytes: null, mem_limit_bytes: 8 * GIB, mem_share: null }),
        }),
      ],
      vms: [],
      orgs: [],
      summary: { ...EMPTY_SUMMARY, devices: 1, online: 1 },
    }));
    mount(w, at, `/platform/fleet/${DEVICE}`);
    const device = await screen.findByTestId('platform-fleet.device');
    openDeviceValues();
    const memory = within(device).getByTestId('platform-fleet.device.memory');
    expect(memory).toHaveTextContent(/^Memory– of 8\.0 GiB\(last report\)$/);
    expect(within(memory).getByTestId('platform-fleet.host-value')).toHaveAttribute('data-stale', 'true');
  });

  it('shows the values alone where an older hub names no free shares, never a share of its own', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => ({
      devices: [
        deviceJson({
          latest: sample(new Date().toISOString()),
          free_shares: undefined,
          disk_free_bytes: 90 * GIB,
        }),
      ],
      vms: [],
      orgs: [],
      summary: { ...EMPTY_SUMMARY, devices: 1, online: 1 },
    }));
    mount(w, at, `/platform/fleet/${DEVICE}`);
    const device = await screen.findByTestId('platform-fleet.device');
    openDeviceValues();
    expect(within(device).getByTestId('platform-fleet.device.cpu')).toHaveTextContent(/^CPU1\.5 of 24 cores$/);
    expect(within(device).getByTestId('platform-fleet.device.memory')).toHaveTextContent(
      /^Memory6\.0 GiB of 8\.0 GiB$/,
    );
    // the free space is the hub's own figure and stays, without a share
    expect(within(device).getByTestId('platform-fleet.device.disk')).toHaveTextContent(
      /^Disk10 GiB of 100 GiB90 GiB free$/,
    );
  });

  it('opens no device-only section for guest signals alone, only the VM groups', async () => {
    const w = await adminWorld();
    // one healthy host: a VM with memory alarms and a VM set aside, nothing wrong with the host itself
    w.client.on(GET, () => ({ ...world(w), devices: [world(w).devices[0]], vms: world(w).vms.slice(0, 2) }));
    const view = mount(w, at, '/platform/fleet');
    // the healthy host stays online: the guests' signals are no state of the device
    await waitFor(() => expect(devices()).toHaveLength(1));
    expect(within(devices()[0]!).getByTestId('platform-fleet.device.status.label')).toHaveTextContent(/^Online$/);
    void view.router.navigate(`/platform/fleet/${DEVICE}`);
    await screen.findByTestId('platform-fleet.device');
    expect(valuesToggle()).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('platform-fleet.device.network')).toBeNull();
    expect(screen.queryByTestId('platform-fleet.device.reasons')).toBeNull();
    // the VM context opens instead
    expect(group('agent')).toHaveAttribute('data-attention', 'true');
    expect(group('broken')).toHaveAttribute('data-attention', 'true');
  });

  it('speaks German on the landing page and on the page of the device', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => world(w));
    const view = mount(w, at, '/platform/fleet', {}, 'de');
    await waitFor(() => expect(devices()).toHaveLength(2));
    // the page says nothing of attention: the state says what limits a device
    expect(screen.getByTestId('platform-fleet.screen').textContent).not.toMatch(/Handlungsbedarf|Aufmerksamkeit/);
    expect(within(rowOf(OTHER_DEVICE)).getByTestId('platform-fleet.device.status.label')).toHaveTextContent(
      /^Eingeschränkt$/,
    );
    expect(within(rowOf(OTHER_DEVICE)).getByTestId('platform-fleet.device.status.hint')).toHaveTextContent(
      /^: Kapazität knapp: Arbeitsspeicher$/,
    );
    expect(infoTexts('platform-fleet.devices.info')).toEqual([
      expect.stringMatching(/^Jede Zeile ist ein physischer Host mit seinem einen Zustand und seiner freien Kapazität/),
    ]);
    expect(within(rowOf(DEVICE)).getByTestId('platform-fleet.device.vms.groups')).toHaveTextContent(
      /^1 Agenten-VM · 1 beiseitegestellt$/,
    );
    void view.router.navigate(`/platform/fleet/${DEVICE}`);
    const device = await screen.findByTestId('platform-fleet.device');
    openDeviceValues();
    expect(within(device).getByTestId('platform-fleet.device.pressure')).toHaveTextContent(
      /^Speicherdruck von macOSNicht gemessen$/,
    );
    expect(within(device).getByTestId('platform-fleet.device.swap')).toHaveTextContent(
      /^Auslagerung des HostsNicht gemessen$/,
    );
    // the sample names the disk: the free disk is not shown a second time
    expect(within(device).queryByTestId('platform-fleet.device.disk-free')).toBeNull();
    const room = screen.getByRole('region', { name: 'Platz für VMs' });
    expect(within(room).getByTestId('platform-fleet.device.room.free')).toHaveTextContent(
      /^Arbeitsspeicher wirklich frei für VMs \(gemessen\)12 GiB$/,
    );
    expect(within(room).getByTestId('platform-fleet.device.room.promised')).toHaveTextContent(
      /^Arbeitsspeicher den VMs zugesagt \(reserviert\)16 GiB von 24 GiB$/,
    );
  });
});

describe('platform overview: a device that differs from the other runner devices (rule E-78)', () => {
  const UNKNOWN = '01930014-0000-7000-8000-000000000017';
  const OLDER_HUB = '01930014-0000-7000-8000-000000000018';
  const row = (device: string) => devices().find((item) => item.dataset.device === device)!;

  it('names the features by which a device differs below its name, never beside its one state', async () => {
    for (const path of ['/platform/fleet', '/platform/fleet/all']) {
      const w = await adminWorld();
      w.client.on(GET, () =>
        fleetBody(w, {
          devices: [
            deviceJson({ feature_difference: { extra: ['ci.checks', 'github.operator'], missing: ['vnc'] } }),
            deviceJson({ device_id: OTHER_DEVICE, feature_difference: { extra: [], missing: ['vnc'] } }),
            deviceJson({ device_id: UNKNOWN, feature_difference: null }),
            deviceJson({ device_id: OLDER_HUB }),
          ],
          vms: [],
          summary: { devices: 4, online: 4, paused: 0, vms: 0, memory_alarms: 0, active_vms: 0, active_sessions: 0 },
        }),
      );
      mount(w, at, path);
      await waitFor(() => expect(devices()).toHaveLength(4));
      const badge = (device: string) => within(row(device)).queryByTestId('platform-fleet.device.features-differ');
      expect(badge(DEVICE)).toHaveTextContent(
        /^Differs from the other devicesonly here: ci\.checks, github\.operator · missing here: vnc$/,
      );
      expect(within(row(DEVICE)).getByTestId('platform-fleet.device.features-differ.state')).toHaveAttribute(
        'data-tone',
        'warn',
      );
      // with the name, below the model: the row keeps exactly one state
      expect(within(row(DEVICE)).getByTestId('platform-fleet.device.name')).toContainElement(badge(DEVICE));
      expect(within(row(DEVICE)).getAllByTestId('platform-fleet.device.status')).toHaveLength(1);
      expect(badge(OTHER_DEVICE)).toHaveTextContent(/^Differs from the other devicesmissing here: vnc$/);
      for (const device of [UNKNOWN, OLDER_HUB]) expect(badge(device)).toBeNull();
      cleanup();
    }
  });
});

describe('platform overview: what fills the disk of a device (STORAGE-NOTICE)', () => {
  const NOTICE = {
    held_vms: {
      count: 3,
      bytes: 30 * 1024 ** 3,
      after_seconds: 86400,
      reasons: [
        { reason: 'subagent', count: 2, since: '2026-11-27T08:00:00.000Z' },
        { reason: 'workspace_incomplete', count: 1, since: '2026-11-24T08:00:00.000Z' },
      ],
    },
    low_disk: { need: 'start', free_bytes: 30 * 1024 ** 3, needed_bytes: 36 * 1024 ** 3 },
  };

  it('says it in short with the name in the list and names each cause on the page of the device', async () => {
    const answer = (w: Awaited<ReturnType<typeof adminWorld>>) =>
      fleetBody(w, {
        devices: [
          deviceJson({ storage_notice: NOTICE }),
          deviceJson({ device_id: OTHER_DEVICE, storage_notice: null }),
        ],
        vms: [],
      });
    const w = await adminWorld();
    w.client.on(GET, () => answer(w));
    mount(w, at, '/platform/fleet/all');
    await waitFor(() => expect(devices()).toHaveLength(2));
    const row = (device: string) => devices().find((item) => item.dataset.device === device)!;
    const shown = within(row(DEVICE)).getByTestId('platform-fleet.device.storage');
    expect(within(shown).getByTestId('platform-fleet.device.storage.low')).toHaveTextContent(
      /^Disk too full for another VM30 GiB free, 36 GiB needed$/,
    );
    expect(within(shown).getByTestId('platform-fleet.device.storage.held')).toHaveTextContent(
      /^Stopped VMs held for long3 · 30 GiB$/,
    );
    expect(within(shown).queryAllByTestId('platform-fleet.device.storage.reason')).toHaveLength(0);
    expect(within(row(DEVICE)).getAllByTestId('platform-fleet.device.status')).toHaveLength(1);
    expect(within(row(OTHER_DEVICE)).queryByTestId('platform-fleet.device.storage')).toBeNull();
    cleanup();

    const page = await adminWorld();
    page.client.on(GET, () => answer(page));
    mount(page, at, `/platform/fleet/${DEVICE}`);
    const causes = await screen.findAllByTestId('platform-fleet.device.storage.reason');
    expect(causes.map((item) => item.textContent)).toEqual([
      expect.stringMatching(/^Subagent not ended: 2 · oldest since ./),
      expect.stringMatching(/^Unsaved work in the workspace: 1 · oldest since ./),
    ]);
  });
});

describe('platform overview: what keeps a VM and a golden image on a device (VM-STAND)', () => {
  const STAND = {
    golden_version: '2026.12.20-1',
    outdated: true,
    sessions: { suspended: 3 },
    stopped_at: '2026-12-28T09:30:00.000Z',
    disk_used_bytes: 40 * GIB,
    holds: [{ reason: 'subagent', count: 2, since: '2026-12-28T10:00:00.000Z' }],
  };
  const KEPT = 'vm-00000001';
  const GOLDENS = {
    reported_at: '2027-01-02T15:58:00.000Z',
    items: [
      {
        version: '2027.01.02-1',
        state: 'ready',
        built_at: '2027-01-02T04:00:00.000Z',
        allocated_bytes: 12 * GIB,
        kept_by: [],
        kept_by_total: 0,
        set_aside_total: 0,
      },
      {
        version: '2026.12.20-1',
        state: 'retired',
        built_at: '2026-12-20T04:00:00.000Z',
        allocated_bytes: 11 * GIB,
        kept_by: [KEPT],
        kept_by_total: 1,
        set_aside_total: 1,
      },
    ],
  };
  const stopped = (stand: unknown) =>
    vmJson(KEPT, { state: 'stopped', sessions: 0, group: 'stopped', latest: null, stand });
  const answer = (w: OrgWorld, stand: unknown, goldens: unknown) =>
    fleetBody(w, {
      devices: [deviceJson({ goldens, group_counts: { ...NO_GROUPS, stopped: 1 } })],
      vms: [stopped(stand)],
    });

  it('names the suspended sessions, the image, the disk and the holds of a stopped VM, and the images of the device', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => answer(w, STAND, GOLDENS));
    mount(w, at, `/platform/fleet/${DEVICE}`);
    await screen.findByTestId('platform-fleet.device');
    openGroup('stopped');
    const vm = screen.getByTestId('platform-fleet.vm');
    expect(within(vm).getByTestId('platform-fleet.vm.outdated')).toHaveTextContent('Older image');
    openValues(vm);
    expect(within(vm).getByTestId('platform-fleet.vm.sessions')).toHaveTextContent('Suspended: 3');
    expect(within(vm).getByTestId('platform-fleet.vm.golden')).toHaveTextContent('2026.12.20-1');
    expect(within(vm).getByTestId('platform-fleet.vm.disk-used')).toHaveTextContent('40 GiB');
    expect(within(vm).getByTestId('platform-fleet.vm.stopped-at.time')).toBeVisible();
    expect(within(vm).getByTestId('platform-fleet.vm.hold')).toHaveTextContent(
      /^Subagent not ended: 2 · oldest since ./,
    );

    openDeviceValues();
    const images = screen.getAllByTestId('platform-fleet.golden');
    expect(images.map((item) => item.dataset.state)).toEqual(['ready', 'retired']);
    expect(images[0]).toHaveTextContent('0 VMs copied from it');
    expect(images[1]).toHaveTextContent('Disk: 11 GiB');
    expect(images[1]).toHaveTextContent('1 VM copied from it');
    expect(within(images[0]!).queryByTestId('platform-fleet.golden.set-aside')).toBeNull();
    expect(within(images[1]!).getByTestId('platform-fleet.golden.set-aside')).toHaveTextContent(
      '1 set aside after a failed restart',
    );
    // the VM that keeps it is named with the copy control of its ID, never by the ID itself
    expect(within(images[1]!).getAllByTestId(/^platform-fleet\.golden\.vm/).length).toBeGreaterThan(0);
    expect(images[1]!.textContent).not.toContain(KEPT);
  });

  it('keeps the count of an older hub and shows no image section then', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => answer(w, undefined, undefined));
    mount(w, at, `/platform/fleet/${DEVICE}`);
    await screen.findByTestId('platform-fleet.device');
    openGroup('stopped');
    const vm = screen.getByTestId('platform-fleet.vm');
    openValues(vm);
    expect(within(vm).getByTestId('platform-fleet.vm.sessions')).toHaveTextContent('0');
    expect(within(vm).queryByTestId('platform-fleet.vm.golden')).toBeNull();
    openDeviceValues();
    expect(screen.queryByTestId('platform-fleet.device.goldens')).toBeNull();
  });

  it('reads again on the frame of a changed VM, without the poll, and not while the page is hidden', async () => {
    const w = await adminWorld();
    let stand = { ...STAND, sessions: { working: 1 } as Record<string, number> };
    w.client.on(GET, () => answer(w, stand, GOLDENS));
    mount(w, at, `/platform/fleet/${DEVICE}`);
    await screen.findByTestId('platform-fleet.device');
    openGroup('stopped');
    openValues(screen.getByTestId('platform-fleet.vm'));
    const before = w.client.of(GET).length;
    stand = STAND;
    act(() => {
      applyFrame(w.store, 'platform_fleet', {}, 0);
    });
    await waitFor(() => expect(screen.getByTestId('platform-fleet.vm.sessions')).toHaveTextContent('Suspended: 3'));
    expect(w.client.of(GET)).toHaveLength(before + 1);
    const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    act(() => {
      applyFrame(w.store, 'platform_fleet', {}, 0);
    });
    expect(w.client.of(GET)).toHaveLength(before + 1);
    hidden.mockRestore();
  });

  it('speaks German', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => answer(w, STAND, GOLDENS));
    mount(w, at, `/platform/fleet/${DEVICE}`, {}, 'de');
    await screen.findByTestId('platform-fleet.device');
    openGroup('stopped');
    const vm = screen.getByTestId('platform-fleet.vm');
    openValues(vm);
    expect(within(vm).getByTestId('platform-fleet.vm.sessions')).toHaveTextContent('Pausiert: 3');
    openDeviceValues();
    expect(screen.getByTestId('platform-fleet.device.goldens')).toHaveTextContent('VM-Images auf diesem Gerät');
  });
});

describe('platform overview: the installed hardware in the information of the device list', () => {
  /** The hub's sums of the listed devices: not every device reported its CPUs and its RAM, two of three a disk. */
  const TOTAL = {
    devices: 3,
    cpus: 48,
    cpus_devices: 2,
    memory_total_mib: 196608,
    memory_devices: 3,
    pool_ready: 2,
    disk_total_bytes: 4 * 1024 ** 4,
    disk_free_bytes: 1024 ** 4,
    disk_devices: 2,
  };

  /** The totals as the open (i) of the devices' heading shows them: its title and one line per sum. */
  function totals(where: HTMLElement = document.body): { title: string; lines: Record<string, string> } {
    fireEvent.click(within(where).getByTestId('platform-fleet.devices.info'));
    const text = screen.getByTestId('platform-fleet.devices.info.text');
    const total = within(text).getByTestId('platform-fleet.total');
    const shown = {
      title: total.querySelector('p')!.textContent!,
      lines: Object.fromEntries(
        within(total)
          .getAllByRole('listitem')
          .map((item) => [item.dataset.testid!.replace('platform-fleet.total.', ''), item.textContent!]),
      ),
    };
    fireEvent.click(screen.getByTestId('platform-fleet.devices.info.close'));
    return shown;
  }

  it('names the hub\'s cores, RAM and free disk with "reported by n of m" beside the heading of the landing page only', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => fleetBody(w, { hardware_total: TOTAL }));
    const view = mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(2));
    // no row and no tile of their own: the sums stand in the information beside the heading of the list
    expect(screen.queryByTestId('platform-fleet.total')).toBeNull();
    const section = screen.getByTestId('platform-fleet.devices.section');
    const shown = totals(section);
    expect(shown.title).toBe('Installed hardware (3 listed devices), as the hub sums it:');
    expect(shown.lines.cores).toBe('48 logical CPU cores (reported by 2 of 3 devices)');
    // every device reported its RAM: no count beside it
    expect(shown.lines.ram).toBe('192 GiB RAM');
    expect(shown.lines.disk).toMatch(/^1(\.0)? TiB free of 4(\.0)? TiB disk \(reported by 2 of 3 devices\)$/);
    // the full list names the source of the values alone: each sum stands in one place only (rule E-61)
    await act(() => view.router.navigate('/platform/fleet/all'));
    fireEvent.click(await screen.findByTestId('platform-fleet.devices.info'));
    const text = screen.getByTestId('platform-fleet.devices.info.text');
    // the source, then what the free capacity is, for a phone, where the table has no head with its (i)
    expect(text).toHaveTextContent(
      /Each row is a physical host with its one state and its free capacity, .* of its device\. ?The free share of the device, by the resource it has least of left: CPU, memory or disk\.$/,
    );
    expect(text).not.toHaveTextContent('Installed hardware');
    expect(within(text).queryByTestId('platform-fleet.total')).toBeNull();
    expect(screen.queryByTestId('platform-fleet.total')).toBeNull();
  });

  it("speaks German, leaves out a sum no device reported and shows nothing without the hub's sums", async () => {
    const w = await adminWorld();
    const sums = { ...TOTAL, devices: 1, cpus: null, cpus_devices: 0, memory_devices: 1, disk_total_bytes: null };
    w.client.on(GET, () => fleetBody(w, { hardware_total: { ...sums, disk_free_bytes: null, disk_devices: 0 } }));
    mount(w, at, '/platform/fleet', {}, 'de');
    await waitFor(() => expect(devices()).toHaveLength(2));
    const shown = totals(screen.getByTestId('platform-fleet.devices.section'));
    expect(shown.title).toBe('Eingebaute Hardware (1 aufgeführtes Gerät), wie der Hub sie summiert:');
    expect(shown.lines).toEqual({ ram: '192 GiB RAM' });
    cleanup();
    // the RAM left out as well while another sum is known, and no list at all when no device reported any
    const nothing = { ...sums, memory_total_mib: null, memory_devices: 0, disk_free_bytes: null, disk_devices: 0 };
    const cores = await adminWorld();
    cores.client.on(GET, () => fleetBody(cores, { hardware_total: { ...nothing, cpus: 48, cpus_devices: 1 } }));
    mount(cores, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(2));
    expect(totals(screen.getByTestId('platform-fleet.devices.section')).lines).toEqual({
      cores: '48 logical CPU cores',
    });
    cleanup();
    const silent = await adminWorld();
    silent.client.on(GET, () => fleetBody(silent, { hardware_total: nothing }));
    mount(silent, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(2));
    fireEvent.click(screen.getByTestId('platform-fleet.devices.info'));
    expect(
      within(screen.getByTestId('platform-fleet.devices.info.text')).queryByTestId('platform-fleet.total'),
    ).toBeNull();
    cleanup();
    // an older hub without sums: the information names where the values come from and what the free capacity is, nothing more
    const older = await adminWorld();
    mount(older, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(2));
    fireEvent.click(screen.getByTestId('platform-fleet.devices.info'));
    const text = screen.getByTestId('platform-fleet.devices.info.text');
    expect(within(text).queryByTestId('platform-fleet.total')).toBeNull();
  });
});
