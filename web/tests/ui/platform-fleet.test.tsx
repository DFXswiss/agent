// U-WEB-ui-platform-fleet (screen; calm pages ADR-796): the routes only for verified platform admins (loading, not
// available), the category "Platform" of the main navigation only for them (ADR-765); the landing page with its
// figures and one row per device (name, state in words, VMs, warning, CPU and memory as bars), ordered by a column;
// every device on its full list with search, order and filters; one device on its page with its values and its VMs in
// six groups that are closed unless they need attention, searched and filtered by state; states in words, names only
// where the admin decrypts them ("Private – <name>" for a known member's private org, else what the thing is in words
// with the copy control of its ID – no ID is ever on the page), shares only between values that fit together, the
// live reads every 15 s and a failed read without its code in the sentence – in jsdom against the org world.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import figures from '../../../contracts/fixtures/api/platform-fleet.response/valid/figures.json';
import { Prefs } from '../../src/core/account/prefs';
import { deviceSection, prefsCollapseLocks } from '../../src/core/calm/collapse';
import { VerifiedPlatformLog } from '../../src/core/log/platform';
import { pairKey } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { orgEntry, setPlatform } from '../../src/core/store/slices/orgs';
import { setProfile } from '../../src/core/store/slices/me';
import { setActiveOrg } from '../../src/core/store/slices/session';
import {
  PlatformFleetAllScreen,
  PlatformFleetDeviceScreen,
  PlatformFleetScreen,
  PHONE_ROWS,
  POLL_MS,
  VM_FIRST,
  VM_PAGE,
} from '../../src/ui/screens/platform-fleet/PlatformFleetScreen';
import { routes } from '../../src/ui/screens/platform-fleet/routes';
import {
  BUILDING_READS,
  buildingWait,
  OUTDATED_READS,
  OUTDATED_RETRY_MS,
} from '../../src/ui/screens/platform-fleet/useFleet';
import { Nav } from '../../src/ui/shell/Nav';
import { orgWorld, type OrgWorld } from '../core/org/world';
import type { PlatformConfig } from '../../src/core/config/check';
import { setConfig } from '../../src/core/store/slices/config';
import { DEVICE, deviceJson, NO_GROUPS, retiredJson, sample, vmJson } from '../core/platform/fleet-fixtures';
import { infoTexts } from './explained';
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
];

const GIB = 2 ** 30;
const PRIVATE = '01930001-0000-7000-8000-000000000002';
const TEAM = '01930001-0000-7000-8000-000000000003';
const OWNER = '01930003-0000-7000-8000-000000000001';
const OTHER_DEVICE = '01930014-0000-7000-8000-000000000015';
const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-/;
const GET = 'GET /v1/platform/fleet';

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
        capacity_reasons: ['slots'],
        name_hint: undefined,
        latest: null,
        stale: true,
        cpu_share: null,
        active: { sessions: 0, vms: 0 },
        pause: PAUSE,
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
    summary: { devices: 2, online: 1, paused: 1, vms: 5, memory_alarms: 1, active_vms: 2, active_sessions: 3 },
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
    for (const path of ['/platform/fleet', '/platform/fleet/all', `/platform/fleet/${DEVICE}`]) {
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
    expect(tile('devices')).toHaveTextContent('Devices2');
    // the paused device beside the presence: it may be online or not, it only takes no new sessions
    expect(tile('online')).toHaveTextContent(/^Online11 paused for new sessions$/);
    expect(within(tile('online')).getByText('1')).toHaveAttribute('data-tone', 'warn');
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
    expect(tile('low')).toHaveTextContent(/^Devices with low capacity1$/);
    expect(within(tile('low')).getByText('1')).toHaveAttribute('data-tone', 'warn');
    // from `lg` every tile in one row, one column per tile the hub sends (#2269); below it they wrap
    const row = tile('devices').parentElement!;
    expect(row.parentElement).toBe(screen.getByTestId('platform-fleet.tiles'));
    expect(row).toHaveClass('grid', 'lg:grid-flow-col', 'lg:grid-cols-none', 'lg:auto-cols-fr');
    // the filters stand inside the card of the devices they filter, no card of their own (#2269)
    expect(screen.getByTestId('platform-fleet.filters').closest('section')).toBe(
      screen.getByTestId('platform-fleet.devices.section'),
    );
    // the figures of the hub (and the listed devices it flags as low on capacity); no tile of a paused count apart
    // from the online one and no figure "VMs that need attention"
    expect(
      within(screen.getByTestId('platform-fleet.tiles'))
        .getAllByTestId(/^platform-fleet\.tile\.[a-z]+$/)
        .map((item) => item.dataset.testid),
    ).toEqual([
      'platform-fleet.tile.devices',
      'platform-fleet.tile.online',
      'platform-fleet.tile.active',
      'platform-fleet.tile.vms',
      'platform-fleet.tile.low',
    ]);
    expect(screen.queryByTestId('platform-fleet.tile.attention')).toBeNull();
    // a healthy host with an alarming guest: no banner, no sentence about VM alarms on the device list
    expect(screen.queryByTestId('platform-fleet.memory-warning')).toBeNull();
    expect(screen.getByTestId('platform-fleet.screen').textContent).not.toMatch(/need attention|memory pressure/);
    const table = screen.getByRole('table', { name: 'Devices of the platform' });
    expect(
      within(table)
        .getAllByRole('columnheader')
        .map((header) => header.textContent),
    ).toEqual([
      // the live values first, then the work, the inventory and the notice, the hardware after them
      'Device',
      'State',
      'Capacity',
      'CPU',
      'Last seen',
      'Active work',
      'All VMs',
      'Notice',
      'Type',
      'Model',
      'Chip',
      'Variant',
      'CPU cores (logical)',
      'Total memory',
      'Total disk',
      'Actions',
    ]);
    // the list names where its values come from
    expect(infoTexts('platform-fleet.devices.info')).toEqual([
      expect.stringMatching(/^Each row shows the physical host, measured by its runner\./),
    ]);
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
    expect(within(studio).getByTestId('platform-fleet.device.online')).toHaveTextContent(/^Online$/);
    expect(within(studio).getByTestId('platform-fleet.device.online')).toHaveAttribute('data-tone', 'good');
    expect(within(studio).queryByTestId('platform-fleet.device.state')).toBeNull();
    expect(within(studio).queryByTestId('platform-fleet.device.paused')).toBeNull();
    expect(studio).toHaveAttribute('data-paused', 'false');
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
    expect(within(studio).getByTestId('platform-fleet.device.cpu')).toHaveAccessibleName(
      'CPU use of Mac Studio M5 Ultra: 6 %',
    );
    // the second device: no name the admin reads (its number among the unnamed devices tells it apart, never its ID), waiting for certification,
    // offline and paused, low capacity, no values, no active work
    const unnamed = within(other).getByTestId('platform-fleet.device.link');
    expect(unnamed).toHaveTextContent(/^Device without a readable name · no. 1$/);
    expect(unnamed).toHaveAttribute('data-source', 'none');
    expect(unnamed).toHaveAttribute('data-number', '1');
    expect(
      within(other).getByRole('button', { name: /Actions for Device without a readable name · no. 1/ }),
    ).toBeVisible();
    expect(within(other).getByTestId('platform-fleet.device.paused')).toHaveTextContent(/^Paused$/);
    expect(within(other).getByTestId('platform-fleet.device.paused')).toHaveAttribute('data-tone', 'warn');
    expect(other).toHaveAttribute('data-paused', 'true');
    expect(within(other).getByTestId('platform-fleet.device.online')).toHaveTextContent(/^Offline$/);
    expect(within(other).getByTestId('platform-fleet.device.online')).toHaveAttribute('data-tone', 'bad');
    expect(within(other).getByTestId('platform-fleet.device.state')).toHaveTextContent('Waiting for certification');
    // offline wins over low capacity in the ring; the notice of the row still names the low capacity
    expect(within(other).getByTestId('platform-fleet.device.active')).toHaveTextContent(/^0 sessions0 active VMs$/);
    expect(within(other).getByTestId('platform-fleet.device.capacity-low')).toBeVisible();
    expect(within(other).getByTestId('platform-fleet.device.cpu')).toHaveTextContent(/^–$/);
    expect(within(other).queryByTestId('platform-fleet.device.broken')).toBeNull();
    // no VM, no group and no ID on the landing page
    expect(screen.queryByTestId('platform-fleet.vm')).toBeNull();
    expect(screen.queryByTestId('platform-fleet.group')).toBeNull();
    expect(screen.getByTestId('platform-fleet.screen').textContent).not.toMatch(UUID);
    expect(screen.queryByTestId('platform-fleet.show-all')).toBeNull();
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

  it('orders the devices by a click on a column: a number with the most first, a second click turns it', async () => {
    const w = await adminWorld();
    w.client.on(GET, () =>
      fleetBody(w, {
        devices: [
          deviceJson({ group_counts: { ...NO_GROUPS, agent: 2 }, cpu_share: 0.2 }),
          deviceJson({ device_id: OTHER_DEVICE, name_hint: 'Alpha', group_counts: { ...NO_GROUPS, agent: 7 } }),
        ],
        summary: { devices: 2, online: 2, vms: 9, memory_alarms: 0 },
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
    // the hub's order until a column is chosen
    expect(order()).toEqual([DEVICE, OTHER_DEVICE]);
    expect(within(tile('online')).getByText('2')).toHaveAttribute('data-tone', 'neutral');
    // a device nothing is wrong with has no notice: its cell is empty, so its card on a phone has no such line
    const quiet = devices().filter((row) => within(row).queryByTestId('platform-fleet.device.warnings') === null);
    expect(quiet.length).toBeGreaterThan(0);
    expect(quiet[0]!.querySelector('[data-column="warning"]')).toBeEmptyDOMElement();
    sortBy('vms');
    expect(order()).toEqual([OTHER_DEVICE, DEVICE]);
    expect(header('vms')).toHaveAttribute('aria-sort', 'descending');
    sortBy('vms');
    expect(order()).toEqual([DEVICE, OTHER_DEVICE]);
    expect(header('vms')).toHaveAttribute('aria-sort', 'ascending');
    sortBy('vms');
    expect(header('vms')).toHaveAttribute('aria-sort', 'descending');
    sortBy('name');
    expect(order()).toEqual([OTHER_DEVICE, DEVICE]);
    expect(header('name')).toHaveAttribute('aria-sort', 'ascending');
    sortBy('name');
    expect(order()).toEqual([DEVICE, OTHER_DEVICE]);
    expect(header('name')).toHaveAttribute('aria-sort', 'descending');
    sortBy('cpu');
    expect(order()).toEqual([DEVICE, OTHER_DEVICE]);
    sortBy('active');
    expect(header('active')).toHaveAttribute('aria-sort', 'descending');
    sortBy('state');
    expect(header('state')).toHaveAttribute('aria-sort', 'ascending');
    // the filter card: the sort, the search, the kind and "needs attention" apply on change to the listed rows
    fireEvent.change(screen.getByTestId('platform-fleet.filter.sort'), { target: { value: 'name' } });
    expect(order()).toEqual([OTHER_DEVICE, DEVICE]);
    expect(
      within(screen.getByTestId('platform-fleet.filter.sort'))
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual([
      'Newest first',
      'Name',
      'State',
      'CPU',
      'Active work',
      'Most VMs',
      // every sortable head has its option (Review 2 of 0ec109e)
      'Type',
      'Model',
      'Chip',
      'Variant',
      'CPU cores (logical)',
      'Total memory',
      'Total disk',
    ]);
    // "most VMs": the inventory decides, the most first
    fireEvent.change(screen.getByTestId('platform-fleet.filter.sort'), { target: { value: 'vms' } });
    expect(order()).toEqual([OTHER_DEVICE, DEVICE]);
    expect(header('vms')).toHaveAttribute('aria-sort', 'descending');
    fireEvent.change(screen.getByTestId('platform-fleet.filter.search'), { target: { value: 'alpha' } });
    expect(order()).toEqual([OTHER_DEVICE]);
    fireEvent.click(screen.getByTestId('platform-fleet.filter.reset'));
    expect(order()).toHaveLength(2);
    fireEvent.change(screen.getByTestId('platform-fleet.filter.kind'), { target: { value: 'org' } });
    expect(screen.getByTestId('platform-fleet.devices.empty')).toHaveTextContent('No device matches the filters.');
    fireEvent.click(screen.getByTestId('platform-fleet.filter.reset'));
    // the state of the filter card shows only the listed devices of a presence, without a count of them
    fireEvent.change(screen.getByTestId('platform-fleet.filter.presence'), { target: { value: 'offline' } });
    expect(screen.queryAllByTestId('platform-fleet.device')).toHaveLength(0);
    fireEvent.click(screen.getByTestId('platform-fleet.filter.reset'));
    expect(order()).toHaveLength(2);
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
      expect(tile('tests')).toHaveTextContent(new RegExp(`^Test VMs3${hint}$`));
      cleanup();
    }
    const w = await adminWorld();
    w.client.on(GET, () =>
      fleetBody(w, {
        devices: [deviceJson(), deviceJson({ device_id: OTHER_DEVICE, name_hint: 'Alpha', online: false })],
        vms: [],
        summary: { ...summary, devices: 2 },
      }),
    );
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(2));
    // no test VMs from this hub: no tile of them
    expect(screen.queryByTestId('platform-fleet.tile.tests')).toBeNull();
    const order = () => devices().map((row) => row.dataset.device);
    const sort = screen.getByTestId('platform-fleet.filter.sort');
    fireEvent.change(sort, { target: { value: 'name' } });
    expect(order()).toEqual([OTHER_DEVICE, DEVICE]);
    // back to the first option: the hub's order, nothing chosen, no reset
    fireEvent.change(sort, { target: { value: '' } });
    expect(order()).toEqual([DEVICE, OTHER_DEVICE]);
    expect(screen.queryByTestId('platform-fleet.filter.reset')).toBeNull();
    const state = screen.getByTestId('platform-fleet.filter.presence');
    fireEvent.change(state, { target: { value: 'offline' } });
    expect(order()).toEqual([OTHER_DEVICE]);
    // "All" again: every listed device
    fireEvent.change(state, { target: { value: '' } });
    expect(order()).toEqual([DEVICE, OTHER_DEVICE]);
    expect(screen.queryByTestId('platform-fleet.filter.reset')).toBeNull();
  });

  it('shows ten of more devices and leads to all of them; says what the hub cut', async () => {
    const w = await adminWorld();
    const many = Array.from({ length: 12 }, (_, index) =>
      deviceJson({
        device_id: `01930014-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`,
        name_hint: `Device ${String(index).padStart(2, '0')}`,
        online: index !== 3,
        kind: index === 5 ? 'org' : 'platform',
      }),
    );
    w.client.on(GET, () => ({
      devices: many,
      vms: [],
      orgs: [],
      // the hub counts the whole platform, also beyond its caps
      summary: { devices: 12_000, online: 11_000, vms: 30_000, memory_alarms: 2 },
      devices_truncated: true,
      vms_truncated: true,
      orgs_truncated: true,
    }));
    const { router } = mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(10));
    // the hub counts the devices, the online ones and the VMs of the whole platform, not the ten listed rows; an older
    // hub without `paused` gets no paused hint
    expect(tile('devices')).toHaveTextContent('Devices12,000');
    expect(tile('vms')).toHaveTextContent('VMs in total30,000');
    expect(tile('online')).toHaveTextContent(/^Online11,000$/);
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
    expect(sort).toHaveValue('newest');
    expect(within(sort).getAllByRole('option')[0]).toHaveTextContent(/^newest first$/);
    expect(
      devices()
        .slice(0, 4)
        .map((row) => within(row).getByTestId('platform-fleet.device.link').textContent),
    ).toEqual(['Device 00', 'Device 01', 'Device 02', 'Device 03']);
    // "needs attention first" is a choice
    fireEvent.change(sort, { target: { value: 'state' } });
    expect(address(router)).toBe('/platform/fleet/all?sort=state');
    expect(devices()[0]).toHaveAttribute('data-online', 'false');
    expect(within(devices()[0]!).getByTestId('platform-fleet.device.link')).toHaveTextContent('Device 03');
    fireEvent.change(sort, { target: { value: 'newest' } });
    expect(address(router)).toBe('/platform/fleet/all');
    expect(within(devices()[0]!).getByTestId('platform-fleet.device.link')).toHaveTextContent('Device 00');
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search devices' }), { target: { value: 'device 07' } });
    expect(devices()).toHaveLength(1);
    expect(address(router)).toBe('/platform/fleet/all#q=device+07');
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    fireEvent.change(screen.getByLabelText('State'), { target: { value: 'offline' } });
    expect(devices().map((row) => row.dataset.online)).toEqual(['false']);
    fireEvent.change(screen.getByLabelText('State'), { target: { value: 'online' } });
    expect(devices()).toHaveLength(11);
    fireEvent.click(screen.getByTestId('calm.filter.more'));
    fireEvent.change(screen.getByLabelText('Kind'), { target: { value: 'org' } });
    expect(devices().map((row) => row.dataset.kind)).toEqual(['org']);
    fireEvent.change(screen.getByLabelText('Kind'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('State'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Notice'), { target: { value: 'yes' } });
    expect(devices()).toHaveLength(1);
    expect(address(router)).toBe('/platform/fleet/all?attention=yes');
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    fireEvent.change(screen.getByTestId('platform-fleet.all.sort'), { target: { value: 'name' } });
    expect(within(devices()[0]!).getByTestId('platform-fleet.device.link')).toHaveTextContent('Device 00');
    for (const column of ['active', 'vms', 'cpu', 'memory', 'state'])
      fireEvent.change(screen.getByTestId('platform-fleet.all.sort'), { target: { value: column } });
    expect(devices()[0]).toHaveAttribute('data-online', 'false');
    // a row is what a row of the landing page shows
    const row = devices()[1]!;
    // the number alone: the row names it with its own label "All VMs", so no second word
    expect(row).toHaveTextContent('All VMs: 0');
    expect(within(row).getByTestId('platform-fleet.device.vms')).toHaveTextContent(/^0$/);
    expect(within(row).queryByTestId('platform-fleet.device.vms.word')).toBeNull();
    expect(within(row).getByTestId('platform-fleet.device.online')).toHaveTextContent('Online');
  });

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
    expect(within(studio).getByTestId('platform-fleet.device.online')).toHaveTextContent('Online');
    expect(within(studio).getByTestId('platform-fleet.device.reachable')).toHaveAttribute('data-reachable', 'true');
    expect(within(studio).getByTestId('platform-fleet.device.version')).toHaveTextContent('0.1.0');
    expect(within(studio).getByTestId('platform-fleet.device.uptime')).toHaveTextContent('1 h');
    expect(within(studio).getByTestId('platform-fleet.device.cpu')).toHaveTextContent('1.5 of 24 cores (6.3%)');
    // a device that never reported a load measurement: a dash, never a guessed figure
    expect(within(studio).getByTestId('platform-fleet.device.load')).toHaveTextContent(/^Load –$/);
    expect(within(studio).getByTestId('platform-fleet.device.load')).toHaveAttribute('data-load', 'none');
    expect(within(studio).getByTestId('platform-fleet.device.memory')).toHaveTextContent('6.0 GiB of 8.0 GiB (75%)');
    expect(within(studio).getByTestId('platform-fleet.device.disk')).toHaveTextContent('10 GiB of 100 GiB (10%)');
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
    expect(within(studio).getByTestId('platform-fleet.device.orgs-truncated')).toHaveTextContent('and more');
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
    expect(screen.getByTestId('platform-fleet.tile.vms.hint')).toHaveTextContent('warm pool ready: 2');
    expect(screen.getByTestId('platform-fleet.tile.tests.hint')).toHaveTextContent('executing - CI: 1 · test run: 1');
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
    await screen.findByTestId('platform-fleet.tile.tests.hint');
    expect(screen.getByTestId('platform-fleet.tile.tests.hint')).toHaveTextContent(
      /^CI: 1 · test run: 0 · active: 0 \/ 0$/,
    );
    expect(screen.getByTestId('platform-fleet.tile.active.hint')).toHaveTextContent(/^1 active VM$/);
    // no warm pool figure from an older hub: the VMs tile has no line, never "warm pool ready: 0"
    expect(screen.queryByTestId('platform-fleet.tile.vms.hint')).toBeNull();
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

  it('opens a group by its address, searches the VMs and filters them by state', async () => {
    const w = await adminWorld();
    const { router } = mount(w, at, `/platform/fleet/${DEVICE}?pool=1&broken=0`);
    await screen.findByTestId('platform-fleet.device');
    const open = () =>
      screen
        .getAllByTestId('platform-fleet.group')
        .filter((node) => within(node).getByTestId('platform-fleet.group.vms').getAttribute('data-open') === 'true')
        .map((node) => node.dataset.group);
    expect(open()).toEqual(['agent', 'pool']);
    // the filter by state names the states of this device's VMs in words
    const state = screen.getByLabelText('State');
    expect(
      within(state)
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['All', 'Pool', 'Running', 'Stopped']);
    fireEvent.change(state, { target: { value: 'stopped' } });
    expect(address(router)).toBe(`/platform/fleet/${DEVICE}?pool=1&broken=0&state=stopped`);
    // a group with a match opens unless the address closes it; its count says how many of its VMs match
    expect(within(group('broken')).getByTestId('platform-fleet.group.vms.toggle')).toHaveTextContent(
      /^Set aside1 of 1$/,
    );
    expect(within(group('agent')).getByTestId('platform-fleet.group.vms.toggle')).toHaveTextContent('0 of 2');
    expect(within(group('agent')).getByTestId('platform-fleet.group.none')).toHaveTextContent(
      'No entry matches this selection.',
    );
    fireEvent.click(screen.getByTestId('platform-fleet.vms.filter.reset'));
    // the search matches what a row says: its kind, its state, its organization and its workgroup
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search VMs' }), { target: { value: 'grace' } });
    expect(open()).toEqual(['agent', 'pool', 'work']);
    expect(within(group('work')).getAllByTestId('platform-fleet.vm')).toHaveLength(1);
    expect(within(group('agent')).queryByTestId('platform-fleet.vm')).toBeNull();
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search VMs' }), { target: { value: 'research' } });
    expect(within(group('agent')).getAllByTestId('platform-fleet.vm')).toHaveLength(1);
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search VMs' }), { target: { value: 'reserve' } });
    expect(within(group('pool')).getAllByTestId('platform-fleet.vm')).toHaveLength(1);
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

  it('shows the first VMs of a group and more on request; a state it does not know in words', async () => {
    const w = await adminWorld();
    const vms = Array.from({ length: VM_FIRST + VM_PAGE - 1 }, (_, index) =>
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
    const list = within(group('agent')).getByTestId('platform-fleet.vms.agent');
    expect(list.closest('[data-list]')).toHaveAttribute('data-list', 'platform.fleet.vms');
    // few rows at first, so a device whose groups need attention still fits a calm page
    expect(list).toHaveAttribute('data-shown', String(VM_FIRST));
    expect(list).toHaveAttribute('data-total', String(VM_FIRST + VM_PAGE - 1));
    const [odd, busy] = within(list).getAllByTestId('platform-fleet.vm.state');
    expect(odd).toHaveTextContent(/^Another state$/);
    expect(odd).toHaveAttribute('data-tone', 'neutral');
    expect(busy).toHaveTextContent(/^Assigning$/);
    expect(busy).toHaveAttribute('data-tone', 'busy');
    readOn('platform-fleet.vms.agent', group('agent'));
    expect(list).toHaveAttribute('data-shown', String(VM_FIRST + VM_PAGE - 1));
    // the organization of the fixture is not the admin's and the hub did not describe it
    openValues(within(list).getAllByTestId('platform-fleet.vm')[0]!);
    expect(within(list).getAllByTestId('platform-fleet.org')[0]).toHaveAttribute('data-kind', 'team');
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
    expect(within(other).getByTestId('platform-fleet.device.state')).toHaveTextContent('Waiting for certification');
    expect(within(other).getByTestId('platform-fleet.device.online')).toHaveTextContent('Offline');
    expect(within(other).queryByTestId('platform-fleet.device.reachable')).toBeNull();
    expect(within(other).getByTestId('platform-fleet.device.capacity-low')).toBeVisible();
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

  it('shows a device without its cores, with an unreachable newest sample and a certification state it does not know', async () => {
    const w = await orgWorld();
    role(w, 'operator');
    const { cpus: _cores, ...noCores } = deviceJson().capacity as Record<string, unknown>;
    w.client.on(GET, () => ({
      devices: [
        deviceJson({
          org_ids: [],
          state: 'quarantined',
          capacity: noCores,
          cpu_share: null,
          latest: sample(new Date().toISOString(), { reachable: false }),
        }),
      ],
      vms: [],
      orgs: [],
      summary: { ...EMPTY_SUMMARY, devices: 1, online: 1 },
    }));
    const view = mount(w, at, `/platform/fleet/${DEVICE}`);
    const device = await screen.findByTestId('platform-fleet.device');
    const reachable = within(device).getByTestId('platform-fleet.device.reachable');
    expect(reachable).toHaveAttribute('data-reachable', 'false');
    expect(reachable).toHaveTextContent('Unreachable');
    expect(within(device).getByTestId('platform-fleet.device.state')).toHaveTextContent(/^Another state$/);
    expect(within(device).getByTestId('platform-fleet.device.orgs')).toHaveTextContent('None');
    // no cores reported: the total is none and there is no share
    expect(within(device).getByTestId('platform-fleet.device.cpu')).toHaveTextContent(/^CPU1\.5 of – cores$/);
    expect(screen.getAllByTestId('platform-fleet.group.vms')).toHaveLength(7);
    // the landing page says that its hub cannot reach it, in the notice of its row
    void view.router.navigate('/platform/fleet');
    expect(await screen.findByTestId('platform-fleet.tiles')).toBeVisible();
    expect(await screen.findByTestId('platform-fleet.device.unreachable')).toHaveTextContent('Unreachable');
    // and so does the full list
    void view.router.navigate('/platform/fleet/all');
    expect(await screen.findByTestId('platform-fleet.all.rows')).toBeVisible();
    expect(await screen.findByTestId('platform-fleet.device.unreachable')).toHaveTextContent('Unreachable');
  });

  it('names what the hub found short (CAPACITY-STATE) on the landing page and on the device', async () => {
    const w = await orgWorld();
    role(w, 'operator');
    const queued = deviceJson({
      capacity: {
        vm_memory_budget_mib: 28_672,
        vm_memory_used_mib: 16_853,
        vm_slots_total: 3,
        vm_slots_free: 1,
        pool_ready: 0,
        vms_queued: 2,
      },
      capacity_low: true,
      capacity_reasons: ['queued'],
      load: { score_pct: 59, cpu_pct: 17, memory_pct: 59, measured_at: '2026-12-04T17:58:00.000Z', fresh: true },
      group_counts: { ...NO_GROUPS, broken: 3 },
    });
    // a hub that still names the removed reason `cpu` is read without it (E-71)
    const short = deviceJson({
      device_id: OTHER_DEVICE,
      capacity_low: true,
      capacity_reasons: ['cpu', 'memory'],
      load: { score_pct: 95, cpu_pct: 95, memory_pct: 94, measured_at: '2026-12-04T17:00:00.000Z', fresh: false },
    });
    w.client.on(GET, () => ({
      devices: [queued, short],
      vms: [],
      orgs: [],
      summary: { ...EMPTY_SUMMARY, devices: 2, online: 2 },
    }));
    const view = mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(2));
    const [m6, other] = devices() as [HTMLElement, HTMLElement];
    const badge = within(m6).getByTestId('platform-fleet.device.capacity-low');
    // the fleet has no queue line: its badge gives the number
    expect(badge).toHaveTextContent(/^VM starts queued: 2$/);
    expect(badge).toHaveAttribute('data-tone', 'amber');
    // its three VMs set aside are no notice of the host: the badge is its only notice
    expect(within(m6).queryByTestId('platform-fleet.device.broken')).toBeNull();
    expect(within(m6).getByTestId('platform-fleet.device.vms.groups')).toHaveTextContent(/^3 set aside$/);
    const red = within(other).getByTestId('platform-fleet.device.capacity-low');
    expect(red).toHaveTextContent(/^Capacity low: memory$/);
    expect(red).toHaveAttribute('data-tone', 'red');
    // the rows of the landing page do not show the load score: the page of the device does (below)
    expect(screen.queryByTestId('platform-fleet.device.load')).toBeNull();
    expect(tile('low')).toHaveTextContent('Devices with low capacity2');
    void view.router.navigate(`/platform/fleet/${DEVICE}`);
    const device = await screen.findByTestId('platform-fleet.device');
    expect(within(device).getByTestId('platform-fleet.device.capacity-low')).toHaveTextContent(/^VM starts queued: 2$/);
    // the hub counts VMs set aside it did not list: the group needs attention and is open
    expect(within(group('broken')).getByTestId('platform-fleet.group.vms')).toHaveAttribute('data-open', 'true');
    expect(within(group('broken')).getByTestId('platform-fleet.group.none')).toBeVisible();
    // the page of the device names its load score beside the warning (ADR-819 section 10): the hub's `load`, through
    // the component of the device card; greyed with its note while the hub does not count the score as fresh
    const load = within(device).getByTestId('platform-fleet.device.load');
    expect(load).toHaveTextContent(/^Load 59%$/);
    expect(load).toHaveAttribute('data-load', 'fresh');
    void view.router.navigate(`/platform/fleet/${OTHER_DEVICE}`);
    await waitFor(() =>
      expect(screen.getByTestId('platform-fleet.device')).toHaveAttribute('data-device', OTHER_DEVICE),
    );
    const stale = screen.getByTestId('platform-fleet.device.load');
    expect(stale).toHaveTextContent(/^Load 95% · no current measurement$/);
    expect(stale).toHaveAttribute('data-load', 'stale');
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

  it('shows the hub’s shares of the shared fixture as they came', async () => {
    // contracts/fixtures/api/platform-fleet.response/valid/figures.json: the hub tests produce it
    const w = await orgWorld();
    role(w, 'operator');
    w.client.on(GET, () => figures);
    const id = (figures as { devices: { device_id: string }[] }).devices[0]!.device_id;
    mount(w, at, `/platform/fleet/${id}?agent=1`);
    const device = await screen.findByTestId('platform-fleet.device');
    openDeviceValues();
    expect(within(device).getByTestId('platform-fleet.device.cpu')).toHaveTextContent('(25%)');
    expect(within(device).getByTestId('platform-fleet.device.memory')).toHaveTextContent('(25%)');
    expect(within(device).getByTestId('platform-fleet.device.disk')).toHaveTextContent('(25%)');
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
        }),
        deviceJson({ device_id: FOURTH, name_hint: undefined, online: false, latest: null, stale: true }),
      ],
      vms: [],
      summary: { devices: 4, online: 3, paused: 1, vms: 17, memory_alarms: 0, active_vms: 4, active_sessions: 7 },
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
    // each name is also the accessible name of its bars and of its row menu ("Copy ID" is an item of it)
    expect(screen.getByRole('img', { name: /^CPU use of Mac mini M4 · no. 2/ })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Actions for Mac mini M4 · no. 1' })).toBeVisible();
    // the label its organization gives a device comes first, as soon as the admin's client verified it
    act(() => deviceLabel(w, DEVICE, 'Rack A', 300));
    await waitFor(() => expect(link(DEVICE)).toHaveTextContent(/^Rack A$/));
    expect(link(DEVICE)).toHaveAttribute('data-source', 'label');
    // the other two still share the hardware name, numbered anew
    expect(link(OTHER_DEVICE)).toHaveTextContent(/^Mac mini M4 · no. 2$/);
    // a second label the same as the first: both tell themselves apart again
    act(() => deviceLabel(w, OTHER_DEVICE, 'rack a', 301));
    await waitFor(() => expect(link(OTHER_DEVICE)).toHaveTextContent(/^rack a · no. 1$/));
    expect(link(DEVICE)).toHaveTextContent(/^Rack A · no. 2$/);
    // the label changes: the newest verified one counts, and the numbers go
    act(() => deviceLabel(w, OTHER_DEVICE, 'Rack B', 302));
    await waitFor(() => expect(link(OTHER_DEVICE)).toHaveTextContent(/^Rack B$/));
    expect(link(DEVICE)).toHaveTextContent(/^Rack A$/);
    // now one device of the model is left with its hardware name: no number needed
    expect(link(THIRD)).toHaveTextContent(/^Mac mini M4$/);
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

  it('shows the active work apart from the inventory and orders by it; paused beside online', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => model(w));
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(4));
    // the owner's case: the first device holds 8 VMs, but only one carries work
    expect(tile('active')).toHaveTextContent(/^Active sessions74 active VMs$/);
    expect(tile('vms')).toHaveTextContent(/^VMs in total17/);
    expect(tile('online')).toHaveTextContent(/^Online31 paused for new sessions$/);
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
    expect(within(row(THIRD)).getByTestId('platform-fleet.device.online')).toHaveTextContent(/^Online$/);
    expect(within(row(THIRD)).getByTestId('platform-fleet.device.paused')).toHaveTextContent(/^Paused$/);
    // a device of an older hub: its work is not known, never zero
    expect(within(row(FOURTH)).getByTestId('platform-fleet.device.active')).toHaveTextContent(/^–$/);
    const order = () => devices().map((item) => item.dataset.device);
    const sortBy = (column: string) =>
      fireEvent.click(
        screen.getAllByTestId('platform-fleet.devices.sort').find((button) => button.dataset.column === column)!,
      );
    sortBy('active');
    expect(order()).toEqual([OTHER_DEVICE, DEVICE, THIRD, FOURTH]);
    sortBy('active');
    expect(order()).toEqual([FOURTH, THIRD, DEVICE, OTHER_DEVICE]);
    // by VMs the inventory decides: the reserve of six counts there
    sortBy('vms');
    expect(order()).toEqual([DEVICE, THIRD, OTHER_DEVICE, FOURTH]);
    // by name the shown names, with their numbers
    sortBy('name');
    expect(order()).toEqual([FOURTH, THIRD, OTHER_DEVICE, DEVICE]);
    cleanup();
    // the full list orders by the active work, the most first, and by its VMs
    const all = await adminWorld();
    all.client.on(GET, () => model(all));
    mount(all, at, '/platform/fleet/all');
    await waitFor(() => expect(devices()).toHaveLength(4));
    fireEvent.change(screen.getByTestId('platform-fleet.all.sort'), { target: { value: 'active' } });
    expect(order()).toEqual([OTHER_DEVICE, DEVICE, THIRD, FOURTH]);
    fireEvent.change(screen.getByTestId('platform-fleet.all.sort'), { target: { value: 'vms' } });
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
    fireEvent.change(screen.getByTestId('platform-fleet.all.sort'), { target: { value: 'active' } });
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
    // paused, nothing wrong: its values are closed until asked for
    expect(valuesToggle()).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(valuesToggle());
    expect(screen.getByTestId('platform-fleet.device.hardware')).toHaveTextContent(/^HardwareMac mini M4$/);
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
    // a device named by its hardware name shows no "Hardware": the name is the page's title already
    const hinted = await adminWorld();
    hinted.client.on(GET, () => model(hinted));
    mount(hinted, at, `/platform/fleet/${OTHER_DEVICE}`);
    expect(await screen.findByTestId('platform-fleet.device.title')).toHaveTextContent(/^Mac mini M4 · no. 2$/);
    if (valuesToggle().getAttribute('aria-expanded') === 'false') fireEvent.click(valuesToggle());
    expect(screen.getByTestId('platform-fleet.device.version')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.device.hardware')).toBeNull();
    cleanup();
    // a device without a hardware name and without a pause shows neither
    const other = await adminWorld();
    other.client.on(GET, () => model(other));
    mount(other, at, `/platform/fleet/${FOURTH}`);
    expect(await screen.findByTestId('platform-fleet.device.title')).toHaveTextContent(
      /^Device without a readable name · no. 1$/,
    );
    if (valuesToggle().getAttribute('aria-expanded') === 'false') fireEvent.click(valuesToggle());
    expect(screen.getByTestId('platform-fleet.device.version')).toBeVisible();
    expect(screen.queryByTestId('platform-fleet.device.hardware')).toBeNull();
    expect(screen.queryByTestId('platform-fleet.device.pause')).toBeNull();
  });

  it('speaks German', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => model(w));
    mount(w, at, '/platform/fleet', {}, 'de');
    await waitFor(() => expect(devices()).toHaveLength(4));
    expect(tile('active')).toHaveTextContent(/^Aktive Sessions74 aktive VMs$/);
    expect(tile('vms')).toHaveTextContent(/^VMs insgesamt17$/);
    expect(tile('online')).toHaveTextContent(/^Online31 für neue Sessions pausiert$/);
    expect(tile('low')).toHaveTextContent(/^Geräte mit knapper Kapazität/);
    expect(link(FOURTH)).toHaveTextContent(/^Gerät ohne lesbaren Namen · Nr. 1$/);
    expect(
      within(screen.getByRole('table'))
        .getAllByRole('columnheader')
        .map((header) => header.textContent),
    ).toEqual([
      'Gerät',
      'Zustand',
      'Kapazität',
      'CPU',
      'Zuletzt gesehen',
      'Aktive Arbeit',
      'Alle VMs',
      'Hinweis',
      'Typ',
      'Modell',
      'Chip',
      'Variante',
      'CPU-Kerne (logisch)',
      'Arbeitsspeicher gesamt',
      'Platte gesamt',
      'Aktionen',
    ]);
    const landingRow = devices().find((item) => item.dataset.device === DEVICE)!;
    expect(within(landingRow).getByTestId('platform-fleet.device.active')).toHaveTextContent(/^2 Sessions1 aktive VM$/);
    expect(within(landingRow).getByTestId('platform-fleet.device.vms.groups')).toHaveTextContent(
      /^1 Agenten-VM · 4 Reserve-VMs · 2 gestoppt · 1 beiseitegestellt$/,
    );
    // the parts and the figures in the German number format
    expect(within(landingRow).getByTestId('platform-fleet.device.model')).toHaveTextContent(/^mini$/);
    expect(landingRow.querySelector('[data-column="disk"]')).toHaveTextContent(/^100 GiB$/);
    expect(
      within(screen.getByTestId('platform-fleet.filter.presence'))
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['Alle', 'Online', 'Eingeschränkt', 'Offline']);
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

describe('platform overview: the hardware of every device', () => {
  const THIRD = '01930014-0000-7000-8000-000000000016';
  const FOURTH = '01930014-0000-7000-8000-000000000017';
  const FIFTH = '01930014-0000-7000-8000-000000000018';
  const BASE = { vm_memory_budget_mib: 1, vm_memory_used_mib: 0, vm_slots_total: 4, vm_slots_free: 4, pool_ready: 1 };
  const TIB = 1024 * GIB;

  /** A verified label of a device in the world's org (`device.profile`). */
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
        header: { kind: 'device.profile', ref: device, author: w.me.id, wg: '', id: `hw-label-${seq}` },
        body: { label: text },
      },
    ]);
  }

  /** The owner's example (a Mac Studio named dfx05), a MacBook Pro named by its hardware name, a Linux model under a
   *  custom name, a device that reported nothing and one named by its host name. */
  function hardware(w: OrgWorld) {
    return fleetBody(w, {
      devices: [
        deviceJson({
          name_hint: 'Mac Studio M3 Ultra',
          capacity: { ...BASE, cpus: 28, memory_total_mib: 96 * 1024 },
          latest: sample(new Date().toISOString(), { disk_limit_bytes: 2 * TIB }),
        }),
        deviceJson({
          device_id: OTHER_DEVICE,
          name_hint: 'MacBook Pro M4 Max',
          capacity: { ...BASE, cpus: 14, memory_total_mib: 36 * 1024 },
        }),
        deviceJson({ device_id: THIRD, name_hint: 'Dell PowerEdge R640' }),
        deviceJson({ device_id: FOURTH, name_hint: undefined, capacity: BASE, latest: null, stale: true }),
        deviceJson({ device_id: FIFTH, name_hint: 'dfx-host', capacity: { ...BASE, cpus: 8 } }),
      ],
      vms: [],
      summary: { devices: 5, online: 5, paused: 0, vms: 0, memory_alarms: 0, active_vms: 0, active_sessions: 0 },
    });
  }

  const row = (device: string) => devices().find((item) => item.dataset.device === device)!;
  const cell = (device: string, column: string) => row(device).querySelector(`[data-column="${column}"]`)!;
  const hardwareCells = (device: string) =>
    ['type', 'model', 'chip', 'variant', 'cores', 'ram', 'disk'].map((column) => cell(device, column).textContent);

  async function landing() {
    const w = await adminWorld();
    w.client.on(GET, () => hardware(w));
    label(w, DEVICE, 'dfx05', 400);
    label(w, THIRD, 'builder', 401);
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(5));
    await waitFor(() =>
      expect(within(row(DEVICE)).getByTestId('platform-fleet.device.link')).toHaveTextContent('dfx05'),
    );
    return w;
  }

  it('splits the hardware name into its columns beside the custom name, with the figures in readable units', async () => {
    await landing();
    // the owner's example: dfx05 | Mac | Studio | M3 | Ultra, and the figures apart from the use
    expect(within(row(DEVICE)).getByTestId('platform-fleet.device.link')).toHaveTextContent(/^dfx05$/);
    expect(hardwareCells(DEVICE)).toEqual(['Mac', 'Studio', 'M3', 'Ultra', '28', '96 GiB', '2.0 TiB']);
    // named by its hardware name: the name stays whole and its parts stand in their columns too
    expect(within(row(OTHER_DEVICE)).getByTestId('platform-fleet.device.link')).toHaveTextContent(
      /^MacBook Pro M4 Max$/,
    );
    expect(hardwareCells(OTHER_DEVICE)).toEqual(['MacBook', 'Pro', 'M4', 'Max', '14', '36 GiB', '100 GiB']);
    // a name that is no Mac's is never guessed apart: under a custom name it stands whole as the model
    expect(within(row(THIRD)).getByTestId('platform-fleet.device.link')).toHaveTextContent(/^builder$/);
    expect(hardwareCells(THIRD)).toEqual(['–', 'Dell PowerEdge R640', '–', '–', '24', '–', '100 GiB']);
    expect(within(row(THIRD)).getByTestId('platform-fleet.device.model')).toHaveAttribute('data-raw');
    // a device that reported nothing: a dash in every column, never a zero
    expect(hardwareCells(FOURTH)).toEqual(['–', '–', '–', '–', '–', '–', '–']);
    // named by its host name already: not repeated as a model
    expect(within(row(FIFTH)).getByTestId('platform-fleet.device.link')).toHaveTextContent(/^dfx-host$/);
    expect(hardwareCells(FIFTH)).toEqual(['–', '–', '–', '–', '8', '–', '100 GiB']);
    expect(within(row(FIFTH)).getByTestId('platform-fleet.device.model')).not.toHaveAttribute('data-raw');
    // the figures in the monospace of numbers
    expect(cell(DEVICE, 'cores').firstElementChild).toHaveClass('font-mono');
    // the link and the row's "Copy ID" stay, and still no ID on the page
    expect(within(row(DEVICE)).getByTestId('platform-fleet.device.link')).toHaveAttribute(
      'href',
      `/platform/fleet/${DEVICE}`,
    );
    expect(within(row(DEVICE)).getByRole('button', { name: 'Actions for dfx05' })).toBeInTheDocument();
    expect(screen.getByTestId('platform-fleet.screen').textContent).not.toMatch(UUID);
  });

  it('scrolls sideways inside its card from md on, a phone keeps its cards, and orders by the new columns', async () => {
    await landing();
    const frame = screen.getByRole('region', { name: 'Devices of the platform' });
    expect(frame).toBe(screen.getByTestId('platform-fleet.devices.frame'));
    expect(frame).toHaveAttribute('data-scroll-ok');
    expect(frame).toHaveAttribute('tabindex', '0');
    expect(frame.className).toContain('md:overflow-x-auto');
    expect(within(frame).getByRole('table').className).toContain('md:w-max');
    // the name is never cut: it keeps its line from md on
    expect(cell(DEVICE, 'name').firstElementChild).toHaveClass('whitespace-nowrap');
    // the hardware stands in the table from md on; the card of a phone has its "Hardware" disclosure instead
    expect(cell(DEVICE, 'chip').className).toContain('hidden md:table-cell');
    expect(cell(DEVICE, 'name').classList.contains('hidden')).toBe(false);
    // the calm disclosure: closed, its toggle above the row's link, the line of the full list once opened
    const more = within(row(DEVICE)).getByTestId('platform-fleet.device.hardware-more');
    expect(more.parentElement).toHaveClass('md:hidden', 'relative', 'z-[1]');
    const toggle = within(row(DEVICE)).getByTestId('platform-fleet.device.hardware-more.toggle');
    expect(toggle).toHaveTextContent('Hardware');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(within(row(DEVICE)).queryByTestId('platform-fleet.device.hardware-line')).toBeNull();
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(within(row(DEVICE)).getByTestId('platform-fleet.device.hardware-line')).toHaveTextContent(
      /^Type: Mac · Model: Studio · Chip: M3 · Variant: Ultra · CPU cores \(logical\): 28/,
    );
    // a device that reported no hardware has no disclosure
    expect(within(row(FOURTH)).queryByTestId('platform-fleet.device.hardware-more')).toBeNull();
    const order = () => devices().map((item) => item.dataset.device);
    const sortBy = (column: string) =>
      fireEvent.click(
        screen.getAllByTestId('platform-fleet.devices.sort').find((button) => button.dataset.column === column)!,
      );
    const header = (column: string) =>
      screen.getAllByRole('columnheader').find((item) => item.dataset.column === column)!;
    // a figure with the most first, a device without it last
    sortBy('cores');
    expect(header('cores')).toHaveAttribute('aria-sort', 'descending');
    // the sort select names the order a head chose, and its first option leads back to the hub's order
    const select = screen.getByTestId('platform-fleet.filter.sort');
    expect(select).toHaveValue('cores');
    sortBy('chip');
    expect(select).toHaveValue('chip');
    fireEvent.change(select, { target: { value: '' } });
    expect(select).toHaveValue('');
    expect(order()).toEqual([DEVICE, OTHER_DEVICE, THIRD, FOURTH, FIFTH]);
    sortBy('cores');
    expect(order()).toEqual([DEVICE, THIRD, OTHER_DEVICE, FIFTH, FOURTH]);
    sortBy('ram');
    expect(order().slice(0, 2)).toEqual([DEVICE, OTHER_DEVICE]);
    sortBy('disk');
    expect(order()[0]).toBe(DEVICE);
    expect(order().at(-1)).toBe(FOURTH);
    // a part from its start: a device without it first, the chips by their number
    sortBy('chip');
    expect(header('chip')).toHaveAttribute('aria-sort', 'ascending');
    expect(order().slice(-2)).toEqual([DEVICE, OTHER_DEVICE]);
    sortBy('chip');
    expect(order().slice(0, 2)).toEqual([OTHER_DEVICE, DEVICE]);
    // the model by what its column shows: the whole Linux model sorts among the Mac models
    await waitFor(() =>
      expect(within(row(THIRD)).getByTestId('platform-fleet.device.model')).toHaveAttribute('data-raw'),
    );
    sortBy('model');
    expect(order()).toEqual([FOURTH, FIFTH, THIRD, OTHER_DEVICE, DEVICE]);
    for (const column of ['type', 'variant']) {
      sortBy(column);
      expect(header(column)).toHaveAttribute('aria-sort', 'ascending');
    }
  });

  it('shows the hardware in a line of every row of the full list, finds a device by it and orders by it', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => hardware(w));
    label(w, DEVICE, 'dfx05', 400);
    label(w, THIRD, 'builder', 401);
    mount(w, at, '/platform/fleet/all');
    await waitFor(() => expect(devices()).toHaveLength(5));
    const line = (device: string) => within(row(device)).queryByTestId('platform-fleet.device.hardware-line');
    await waitFor(() =>
      expect(line(DEVICE)).toHaveTextContent(
        /^Type: Mac · Model: Studio · Chip: M3 · Variant: Ultra · CPU cores \(logical\): 28 · Total memory: 96 GiB · Total disk: 2\.0 TiB$/,
      ),
    );
    expect(line(THIRD)).toHaveTextContent(
      /^Model: Dell PowerEdge R640 · CPU cores \(logical\): 24 · Total disk: 100 GiB$/,
    );
    expect(line(FIFTH)).toHaveTextContent(/^CPU cores \(logical\): 8 · Total disk: 100 GiB$/);
    // a device that reported nothing has no line
    expect(line(FOURTH)).toBeNull();
    // the search finds a device by its hardware name, also under a custom name
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search devices' }), { target: { value: 'studio' } });
    expect(devices().map((item) => item.dataset.device)).toEqual([DEVICE]);
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    const sort = screen.getByTestId('platform-fleet.all.sort');
    expect(within(sort).getByRole('option', { name: 'most CPU cores' })).toBeInTheDocument();
    fireEvent.change(sort, { target: { value: 'cores' } });
    expect(devices().map((item) => item.dataset.device)).toEqual([DEVICE, THIRD, OTHER_DEVICE, FIFTH, FOURTH]);
    fireEvent.change(sort, { target: { value: 'chip' } });
    expect(
      devices()
        .map((item) => item.dataset.device)
        .slice(-2),
    ).toEqual([DEVICE, OTHER_DEVICE]);
  });

  it('speaks German in the line of the full list', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => hardware(w));
    mount(w, at, '/platform/fleet/all', {}, 'de');
    await waitFor(() => expect(devices()).toHaveLength(5));
    expect(within(row(OTHER_DEVICE)).getByTestId('platform-fleet.device.hardware-line')).toHaveTextContent(
      /^Typ: MacBook · Modell: Pro · Chip: M4 · Variante: Max · CPU-Kerne \(logisch\): 14 · Arbeitsspeicher gesamt: 36 GiB · Platte gesamt: 100 GiB$/,
    );
    expect(
      within(screen.getByTestId('platform-fleet.all.sort')).getByRole('option', { name: 'grösste Platte' }),
    ).toBeInTheDocument();
  });
});

describe('platform overview: live values first, short names and the total (after #1529)', () => {
  const BASE = { vm_memory_budget_mib: 1, vm_memory_used_mib: 0, vm_slots_total: 4, vm_slots_free: 4, pool_ready: 1 };
  const id = (index: number) => `01930014-0000-7000-8000-0000000003${String(index).padStart(2, '0')}`;
  /** The owner's nine devices (cores / GiB as in the report): 212 logical cores and 1376 GiB together. */
  const PAIRS = [
    [28, 96, 'Mac Studio M3 Ultra', 'dfx02 Mac Studio M3 Ultra'],
    [28, 96, 'Mac Studio M3 Ultra', 'dfx03 · Mac Studio M3 Ultra · 96 GB'],
    [18, 64, 'Mac mini M4 Pro', 'Mac mini M4 Pro (dfx256)'],
    [18, 64, 'Mac mini M4 Pro', 'dfx04 - Mac mini M4 Pro - 18 cores - 64 GB RAM'],
    [18, 128, 'Mac Studio M4 Max', 'DFX05 | mac studio m4 max'],
    [18, 128, 'Mac Studio M4 Max', 'dfx06'],
    [12, 32, 'Mac mini M4', 'dfx07 Mac mini M4'],
    // a label that is only the hardware name, and a device without a label: the hardware name with its number
    [36, 256, 'Mac Studio M3 Ultra', 'Mac Studio M3 Ultra'],
    [36, 512, 'Mac Studio M3 Ultra', null],
  ] as const;
  const TOTAL = { devices: 9, cpus: 212, cpus_devices: 9, memory_total_mib: 1376 * 1024, memory_devices: 9 };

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

  /** The overview of the nine devices with the hub's `hardware_total` (null: an older hub that sends none). */
  function nine(w: OrgWorld, total: Record<string, unknown> | null = TOTAL) {
    return fleetBody(w, {
      devices: PAIRS.map(([cpus, gib, hint], index) =>
        deviceJson({
          device_id: id(index),
          name_hint: hint,
          capacity: { ...BASE, cpus, memory_total_mib: gib * 1024 },
          cpu_share: (index + 1) / 10,
          latest: sample(new Date().toISOString(), { mem_share: 0.5, disk_share: 0.25 }),
        }),
      ),
      vms: [],
      summary: { devices: 9, online: 9, paused: 0, vms: 0, memory_alarms: 0, active_vms: 0, active_sessions: 0 },
      ...(total !== null && { hardware_total: total }),
    });
  }

  async function landing(answer: (w: OrgWorld) => unknown = (w) => nine(w), locale: 'en' | 'de' = 'en') {
    const w = await adminWorld();
    w.client.on(GET, () => answer(w));
    PAIRS.forEach(([, , , text], index) => {
      if (text !== null) label(w, id(index), text, 500 + index);
    });
    mount(w, at, '/platform/fleet', {}, locale);
    await waitFor(() => expect(devices()).toHaveLength(9));
    await waitFor(() => expect(link(0)).toHaveTextContent(/^dfx02$/));
    return w;
  }

  const row = (index: number) => devices().find((item) => item.dataset.device === id(index))!;
  const link = (index: number) => within(row(index)).getByTestId('platform-fleet.device.link');
  const total = () => screen.getByTestId('platform-fleet.total');
  const sortBy = (column: string) =>
    fireEvent.click(
      screen.getAllByTestId('platform-fleet.devices.sort').find((button) => button.dataset.column === column)!,
    );

  it('names each device by its own name only, also from a label that writes the hardware too', async () => {
    await landing();
    expect([0, 1, 2, 3, 4, 5, 6].map((index) => link(index).textContent)).toEqual([
      'dfx02',
      'dfx03',
      'dfx256',
      'dfx04',
      'DFX05',
      'dfx06',
      'dfx07',
    ]);
    // the whole label stays the title of the link; a label without hardware has none
    expect(link(1)).toHaveAttribute('title', 'dfx03 · Mac Studio M3 Ultra · 96 GB');
    expect(link(5)).not.toHaveAttribute('title');
    // a label that is only hardware and a device without a label: the hardware name, told apart by the number
    expect(link(7)).toHaveTextContent(/^Mac Studio M3 Ultra · no\. 2$/);
    expect(link(8)).toHaveTextContent(/^Mac Studio M3 Ultra · no\. 1$/);
    expect([link(7).dataset.source, link(8).dataset.source]).toEqual(['label', 'hint']);
    // the copy control, the way to the device and the bars are named by the short name; still no ID on the page
    expect(within(row(0)).getByRole('button', { name: 'Actions for dfx02' })).toBeInTheDocument();
    expect(link(0)).toHaveAttribute('href', `/platform/fleet/${id(0)}`);
    expect(within(row(0)).getByRole('img', { name: 'CPU use of dfx02: 10 %' })).toBeInTheDocument();
    // the hardware keeps its own columns
    expect(row(0).querySelector('[data-column="chip"]')).toHaveTextContent(/^M3$/);
    expect(screen.getByTestId('platform-fleet.screen').textContent).not.toMatch(UUID);
  });

  it('shows a phone the first PHONE_ROWS rows of the landing page and every row of it from md on', async () => {
    await landing();
    // below `md` a row is a card: the first five stand on a phone, the others from `md` on (06-web.md §12.3c C2)
    const phone = devices().map((item) => item.dataset.phone);
    expect(phone).toEqual([...Array<string>(PHONE_ROWS).fill('true'), ...Array<string>(9 - PHONE_ROWS).fill('false')]);
    for (const item of devices().slice(0, PHONE_ROWS)) expect(item).not.toHaveClass('max-md:hidden');
    for (const item of devices().slice(PHONE_ROWS)) expect(item).toHaveClass('max-md:hidden', 'md:table-row');
    // the order decides which rows a phone shows: the first five of the order chosen
    sortBy('cpu');
    const shownOnPhone = devices()
      .filter((item) => item.dataset.phone === 'true')
      .map((item) => item.dataset.device);
    expect(shownOnPhone).toEqual(
      devices()
        .slice(0, PHONE_ROWS)
        .map((item) => item.dataset.device),
    );
    // every device stays reachable on a phone through the full list; from md on all nine rows stand in the table
    const all = screen.getByTestId('platform-fleet.show-all');
    expect(all).toHaveAttribute('href', '/platform/fleet/all');
    // the link shares the line of the hub's total, so the link itself leaves from `md`
    expect(all).toHaveClass('md:hidden');
    // the line itself stays from `md`: it holds the hub's total
    expect(screen.getByTestId('platform-fleet.devices.footer')).not.toHaveClass('md:hidden');
  });

  it('leaves no empty line below the table from md when an older hub sends no total and every row is shown', async () => {
    // nine devices, no `hardware_total`: on a phone the line holds "Show all", from `md` it would hold nothing
    await landing((w) => nine(w, null));
    expect(screen.queryByTestId('platform-fleet.total')).toBeNull();
    const footer = screen.getByTestId('platform-fleet.devices.footer');
    expect(footer).toContainElement(screen.getByTestId('platform-fleet.show-all'));
    expect(footer).toHaveClass('md:hidden');
  });

  it('shows the live values first, then the work, the inventory and the notice, and the hardware after them', async () => {
    await landing();
    expect(screen.getAllByRole('columnheader').map((cell) => cell.dataset.column)).toEqual([
      'name',
      'state',
      'capacity',
      'cpu',
      'seen',
      'active',
      'vms',
      'warning',
      'type',
      'model',
      'chip',
      'variant',
      'cores',
      'ram',
      'disk',
      'menu',
    ]);
    sortBy('cores');
    expect(screen.getAllByRole('columnheader').find((cell) => cell.dataset.column === 'cores')).toHaveAttribute(
      'aria-sort',
      'descending',
    );
  });

  it("ends the table with the hub's total of the logical cores and the RAM, last in every order", async () => {
    await landing();
    expect(within(total()).getByTestId('platform-fleet.total.name')).toHaveTextContent(
      /^Total9 listed devices212 logical CPU cores1,376 GiB RAM$/,
    );
    expect(within(total()).queryByTestId('platform-fleet.total.glance.cores.reported')).toBeNull();
    // sums only: no share, no bar, no percentage in the row
    expect(within(total()).queryByRole('img')).toBeNull();
    expect(total().textContent).not.toMatch(/%/);
    // a quiet line below the table (the prototype's table has no total row), whatever the order
    const table = screen.getByRole('table', { name: 'Devices of the platform' });
    expect(table).not.toContainElement(total());
    expect(table.compareDocumentPosition(total()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    for (const column of ['name', 'name', 'cpu', 'state']) {
      sortBy(column);
      expect(table.compareDocumentPosition(total()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    expect(total()).toHaveAttribute('aria-label', 'Total');
  });

  it('names how many devices reported a figure, and shows no total from an older hub', async () => {
    await landing((w) =>
      nine(w, { devices: 9, cpus: 184, cpus_devices: 8, memory_total_mib: null, memory_devices: 0 }),
    );
    expect(within(total()).getByTestId('platform-fleet.total.glance')).toHaveTextContent(
      /^184 logical CPU coresreported by 8 of 9 devices$/,
    );
    cleanup();
    await landing((w) => nine(w, null));
    expect(screen.queryByTestId('platform-fleet.total')).toBeNull();
    cleanup();
    // no device reported its CPUs: no sum of them, never a zero
    await landing((w) =>
      nine(w, { devices: 9, cpus: null, cpus_devices: 0, memory_total_mib: 1376 * 1024, memory_devices: 9 }),
    );
    expect(within(total()).getByTestId('platform-fleet.total.glance')).toHaveTextContent(/^1,376 GiB RAM$/);
    expect(within(total()).queryByTestId('platform-fleet.total.glance.cores')).toBeNull();
  });

  it('names a single listed device in the total', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => ({
      ...nine(w),
      devices: [deviceJson({ capacity: { ...BASE, cpus: 28, memory_total_mib: 96 * 1024 } })],
      hardware_total: { devices: 1, cpus: 28, cpus_devices: 1, memory_total_mib: 96 * 1024, memory_devices: 1 },
    }));
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(total()).toBeInTheDocument());
    expect(within(total()).getByTestId('platform-fleet.total.name')).toHaveTextContent(
      /^Total1 listed device28 logical CPU cores96 GiB RAM$/,
    );
  });

  it('reads the total again with every refresh of the overview', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let reads = 0;
    await landing((w) => {
      reads += 1;
      return reads === 1 ? nine(w) : nine(w, { ...TOTAL, cpus: 224, memory_total_mib: 1408 * 1024 });
    });
    expect(within(total()).getByTestId('platform-fleet.total.glance')).toHaveTextContent('212 logical CPU cores');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() =>
      expect(within(total()).getByTestId('platform-fleet.total.glance')).toHaveTextContent('224 logical CPU cores'),
    );
    expect(within(total()).getByTestId('platform-fleet.total.glance')).toHaveTextContent('1,408 GiB RAM');
  });

  it('speaks German in the total and keeps the whole label on the device page and in the search', async () => {
    await landing((w) => nine(w), 'de');
    expect(within(total()).getByTestId('platform-fleet.total.name')).toHaveTextContent(
      /^Total9 aufgeführte Geräte212 logische CPU-Kerne1.376 GiB RAM$/,
    );
    cleanup();
    const w = await adminWorld();
    w.client.on(GET, () => nine(w));
    label(w, id(1), 'dfx03 · Mac Studio M3 Ultra · 96 GB', 600);
    mount(w, at, `/platform/fleet/${id(1)}`);
    await waitFor(() => expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^dfx03$/));
    fireEvent.click(valuesToggle());
    expect(screen.getByTestId('platform-fleet.device.label')).toHaveTextContent('dfx03 · Mac Studio M3 Ultra · 96 GB');
    cleanup();
    const all = await adminWorld();
    all.client.on(GET, () => nine(all));
    label(all, id(1), 'dfx03 · Mac Studio M3 Ultra · 96 GB', 600);
    mount(all, at, '/platform/fleet/all');
    await waitFor(() => expect(devices()).toHaveLength(9));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search devices' }), { target: { value: '96 GB' } });
    await waitFor(() => expect(devices().map((item) => item.dataset.device)).toEqual([id(1)]));
    expect(within(devices()[0]!).getByTestId('platform-fleet.device.link')).toHaveTextContent(/^dfx03$/);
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
  /** The five base counters of a capacity. */
  const CAPACITY_BASE = {
    vm_memory_budget_mib: 28_672,
    vm_memory_used_mib: 12_288,
    vm_slots_total: 0,
    vm_slots_free: 0,
    pool_ready: 1,
  };
  /** The room for VMs a current runner reports (CAPACITY-STATE), with the free disk of its VM volume. */
  const ROOM = {
    vm_memory_budget_mib: 28_672,
    vm_memory_used_mib: 12_288,
    vm_slots_total: 0,
    vm_slots_free: 0,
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
      }),
    ],
    vms: [
      vmJson('vm-00000011', { org_id: w.org, wg_id: w.org, latest: guest(['reserve', 'pressure', 'oom']) }),
      vmJson('vm-00000012', { state: 'stopped', broken: true, group: 'broken', latest: null }),
      vmJson('vm-00000013', { device_id: OTHER_DEVICE, latest: guest([]) }),
    ],
    orgs: [{ org_id: w.org, private: false, owner_id: null }],
    summary: { devices: 2, online: 2, paused: 0, vms: 3, memory_alarms: 1, active_vms: 2, active_sessions: 2 },
  });
  const rowOf = (id: string) => devices().find((item) => item.dataset.device === id)!;

  it('keeps a healthy host with an alarming guest calm on the landing page and the full list', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => world(w));
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(devices()).toHaveLength(2));
    // no VM alarm banner, no figure "VMs that need attention" – also not labelled as a VM figure
    expect(screen.queryByTestId('platform-fleet.memory-warning')).toBeNull();
    // the healthy host is online, the host under pressure limited: the rings say so, nothing about its guests
    expect(within(rowOf(DEVICE)).getByTestId('platform-fleet.device.online')).toHaveTextContent(/^Online$/);
    expect(within(rowOf(OTHER_DEVICE)).getByTestId('platform-fleet.device.online')).toHaveTextContent(/^Limited$/);
    expect(screen.queryByTestId('platform-fleet.tile.limited')).toBeNull();
    // the healthy host: no notice (so a phone's card has no line "Notice"), its VM set aside only in neutral words
    const healthy = rowOf(DEVICE);
    expect(within(healthy).queryByTestId('platform-fleet.device.warnings')).toBeNull();
    expect(healthy.querySelector('[data-column="warning"]')).toBeEmptyDOMElement();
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
      expect.stringMatching(/^Each row shows the physical host, measured by its runner\./),
    ]);
    // the host under pressure with calm guests keeps its red capacity warning, and the figure counts it
    const pressed = within(rowOf(OTHER_DEVICE)).getByTestId('platform-fleet.device.capacity-low');
    expect(pressed).toHaveTextContent(/^Capacity low: memory$/);
    expect(pressed).toHaveAttribute('data-tone', 'red');
    expect(tile('low')).toHaveTextContent('Devices with low capacity1');
    // "needs attention" of the filter card keeps the host under pressure alone
    fireEvent.change(screen.getByTestId('platform-fleet.filter.attention'), { target: { value: 'yes' } });
    expect(devices().map((item) => item.dataset.device)).toEqual([OTHER_DEVICE]);
    cleanup();
    // the full list: "needs attention" holds the host under pressure alone, and orders it first
    const all = await adminWorld();
    all.client.on(GET, () => world(all));
    const { router } = mount(all, at, '/platform/fleet/all?sort=state');
    await waitFor(() => expect(devices()).toHaveLength(2));
    expect(devices().map((item) => item.dataset.device)).toEqual([OTHER_DEVICE, DEVICE]);
    expect(within(rowOf(DEVICE)).queryByTestId('platform-fleet.device.warnings')).toBeNull();
    fireEvent.click(screen.getByTestId('calm.filter.more'));
    fireEvent.change(screen.getByLabelText('Notice'), { target: { value: 'yes' } });
    expect(address(router)).toBe('/platform/fleet/all?sort=state&attention=yes');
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
      /^CPU1\.5 of 24 cores \(6\.3%\)$/,
    );
    expect(within(device).getByTestId('platform-fleet.device.memory')).toHaveTextContent(
      /^Memory6\.0 GiB of 8\.0 GiB \(75%\)$/,
    );
    expect(within(device).getByTestId('platform-fleet.device.disk')).toHaveTextContent('10 GiB of 100 GiB (10%)');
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
        // an older runner: no free disk, no room figures; its newest sample is an hour old
        // ... and it reported the device unreachable then
        deviceJson({ latest: sample(old, { reachable: false }), stale: true }),
        // offline, with the room and the free disk of its last report
        deviceJson({ device_id: OTHER_DEVICE, online: false, latest: null, stale: true, capacity: ROOM }),
      ],
      vms: [],
      orgs: [],
      summary: { ...EMPTY_SUMMARY, devices: 2, online: 1 },
    }));
    mount(w, at, '/platform/fleet/all');
    // the devices section opens by itself (a device needs attention for its host); the stale sample's bars and its
    // notice "Unreachable" are greyed as the last report, never shown as current
    await waitFor(() => expect(devices().length).toBe(2));
    const row = devices().find((item) => item.dataset.device === DEVICE)!;
    const unreachable = within(row).getByTestId('platform-fleet.device.unreachable');
    expect(unreachable).toHaveTextContent(/^Unreachable\(last report\)$/);
    expect(within(unreachable).getByTestId('platform-fleet.host-value')).not.toHaveClass('text-red-800');
    const bars = within(row).getAllByTestId('platform-fleet.host-value');
    expect(bars.length).toBeGreaterThan(1);
    for (const bar of bars) {
      expect(bar).toHaveAttribute('data-stale', 'true');
      expect(bar).toHaveTextContent('(last report)');
      // greyed by colour, never by opacity: the words keep their contrast (06-web.md §12.3)
      expect(bar).toHaveClass('text-gray-600');
      expect(bar.className).not.toMatch(/opacity/);
    }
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
      'platform-fleet.device.reachable',
    ]) {
      expect(within(device).getByTestId(id)).toHaveTextContent(/\(last report\)$/);
      expect(within(within(device).getByTestId(id)).getByTestId('platform-fleet.host-value')).toHaveAttribute(
        'data-stale',
        'true',
      );
    }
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

  it('opens no device-only section for guest signals alone, only the VM groups', async () => {
    const w = await adminWorld();
    // one healthy host: a VM with memory alarms and a VM set aside, nothing wrong with the host itself
    w.client.on(GET, () => ({ ...world(w), devices: [world(w).devices[0]], vms: world(w).vms.slice(0, 2) }));
    const view = mount(w, at, '/platform/fleet');
    // the healthy host stays online: the guests' signals are no state of the device
    await waitFor(() => expect(devices()).toHaveLength(1));
    expect(within(devices()[0]!).getByTestId('platform-fleet.device.online')).toHaveTextContent(/^Online$/);
    void view.router.navigate(`/platform/fleet/${DEVICE}`);
    await screen.findByTestId('platform-fleet.device');
    expect(valuesToggle()).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('platform-fleet.device.cpu')).toBeNull();
    // the VM context opens instead
    expect(group('agent')).toHaveAttribute('data-attention', 'true');
    expect(group('broken')).toHaveAttribute('data-attention', 'true');
  });

  it('speaks German on the landing page and on the page of the device', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => world(w));
    const view = mount(w, at, '/platform/fleet', {}, 'de');
    await waitFor(() => expect(devices()).toHaveLength(2));
    // the table says nothing of attention: only the filter's control above it is named so
    expect(screen.getByTestId('platform-fleet.devices').textContent).not.toMatch(/Handlungsbedarf|Aufmerksamkeit/);
    expect(screen.getByTestId('platform-fleet.filters')).toHaveTextContent(/Handlungsbedarf|Aufmerksamkeit/);
    expect(infoTexts('platform-fleet.devices.info')).toEqual([
      expect.stringMatching(/^Jede Zeile zeigt den physischen Host, gemessen von seinem Runner\./),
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

describe('platform overview: the minimum runner version (KONZEPT E-89, ADR-1299)', () => {
  // every device online: "Outdated" stands beside the presence, never instead of it
  const EQUAL = DEVICE;
  const GREATER = OTHER_DEVICE;
  const LOWER = '01930014-0000-7000-8000-000000000016';
  const UNKNOWN = '01930014-0000-7000-8000-000000000017';
  const OLDER_HUB = '01930014-0000-7000-8000-000000000018';
  const MALFORMED = '01930014-0000-7000-8000-000000000019';

  /** The hub's judgement of each device (the client compares no numbers): equal to, above and below the minimum, a
   *  runner that reported no valid version (unknown, below), a hub that sent none and a malformed value. */
  function versions(w: OrgWorld) {
    return fleetBody(w, {
      devices: [
        deviceJson({ name_hint: 'Mac mini M4', runner_version: { state: 'ok', running: 5, expected: 5 } }),
        deviceJson({
          device_id: GREATER,
          name_hint: 'Mac mini M5',
          runner_version: { state: 'ok', running: 6, expected: 5 },
        }),
        deviceJson({
          device_id: LOWER,
          name_hint: 'Mac mini M6',
          runner_version: { state: 'below_minimum_version', running: 4, expected: 5 },
        }),
        deviceJson({
          device_id: UNKNOWN,
          name_hint: 'Mac Studio M4',
          runner_version: { state: 'below_minimum_version', running: null, expected: 5 },
        }),
        deviceJson({ device_id: OLDER_HUB, name_hint: 'Mac Studio M5' }),
        deviceJson({
          device_id: MALFORMED,
          name_hint: 'Mac Studio M6',
          runner_version: { state: 'unknown', running: 4, expected: 5 },
        }),
      ],
      vms: [],
      summary: { devices: 6, online: 6, paused: 0, vms: 0, memory_alarms: 0, active_vms: 0, active_sessions: 0 },
    });
  }

  const row = (device: string) => devices().find((item) => item.dataset.device === device)!;
  const outdated = (device: string) => within(row(device)).queryByTestId('platform-fleet.device.outdated');

  it('marks every device below the minimum "Outdated" with its running and minimum version, also while online', async () => {
    for (const path of ['/platform/fleet', '/platform/fleet/all']) {
      const w = await adminWorld();
      w.client.on(GET, () => versions(w));
      mount(w, at, path);
      await waitFor(() => expect(devices()).toHaveLength(6));
      // lower: the badge in words with both versions, read together, beside "Online"
      const lower = outdated(LOWER)!;
      expect(lower).toHaveTextContent(/^OutdatedRunner 4, minimum version 5 – gets no new work$/);
      expect(lower).toHaveAttribute('data-running', '4');
      expect(lower).toHaveAttribute('data-expected', '5');
      const state = within(lower).getByTestId('platform-fleet.device.outdated.state');
      expect(state).toHaveAttribute('data-tone', 'bad');
      expect(state).toHaveAttribute('data-state', 'below_minimum_version');
      expect(within(row(LOWER)).getByTestId('platform-fleet.device.online')).toHaveTextContent(/^Online$/);
      expect(row(LOWER)).toHaveAttribute('data-outdated', 'true');
      // a runner that reported no valid version: unknown, outdated, while online
      expect(outdated(UNKNOWN)).toHaveTextContent(
        /^OutdatedRunner version unknown, minimum version 5 – gets no new work$/,
      );
      expect(outdated(UNKNOWN)).toHaveAttribute('data-running', '');
      expect(within(row(UNKNOWN)).getByTestId('platform-fleet.device.online')).toHaveTextContent(/^Online$/);
      // equal and greater meet the minimum; a hub that sent none and a malformed value make no judgement here
      for (const device of [EQUAL, GREATER, OLDER_HUB, MALFORMED]) {
        expect(outdated(device)).toBeNull();
        expect(row(device)).toHaveAttribute('data-outdated', 'false');
      }
      cleanup();
    }
  });

  it('marks a device whose starts keep failing with the badge of the device card (task 01a29cae)', async () => {
    const w = await adminWorld();
    w.client.on(GET, () =>
      fleetBody(w, {
        devices: [
          deviceJson({ start_failures: { count: 17, failing: true, threshold: 3, window_seconds: 1800 } }),
          deviceJson({
            device_id: GREATER,
            start_failures: { count: 2, failing: false, threshold: 3, window_seconds: 1800 },
          }),
          deviceJson({ device_id: OLDER_HUB }),
        ],
        vms: [],
        summary: { devices: 3, online: 3, paused: 0, vms: 0, memory_alarms: 0, active_vms: 0, active_sessions: 0 },
      }),
    );
    mount(w, at, '/platform/fleet/all');
    await waitFor(() => expect(devices()).toHaveLength(3));
    const failing = within(row(EQUAL)).getByTestId('platform-fleet.device.start-failing');
    expect(failing).toHaveTextContent(
      /^Starts failing17 failed starts in the last 30 minutes – gets no new sessions while another device can take them$/,
    );
    expect(failing).toHaveAttribute('data-count', '17');
    expect(within(failing).getByTestId('platform-fleet.device.start-failing.state')).toHaveAttribute(
      'data-tone',
      'bad',
    );
    for (const device of [GREATER, OLDER_HUB]) {
      expect(within(row(device)).queryByTestId('platform-fleet.device.start-failing')).toBeNull();
    }
  });

  it('names the features by which a device differs from the other runner devices (rule E-78)', async () => {
    const w = await adminWorld();
    w.client.on(GET, () =>
      fleetBody(w, {
        devices: [
          deviceJson({ feature_difference: { extra: ['ci.checks', 'github.operator'], missing: ['vnc'] } }),
          deviceJson({ device_id: GREATER, feature_difference: { extra: [], missing: ['vnc'] } }),
          deviceJson({ device_id: UNKNOWN, feature_difference: null }),
          deviceJson({ device_id: OLDER_HUB }),
        ],
        vms: [],
        summary: { devices: 4, online: 4, paused: 0, vms: 0, memory_alarms: 0, active_vms: 0, active_sessions: 0 },
      }),
    );
    mount(w, at, '/platform/fleet/all');
    await waitFor(() => expect(devices()).toHaveLength(4));
    const badge = (device: string) => within(row(device)).queryByTestId('platform-fleet.device.features-differ');
    expect(badge(EQUAL)).toHaveTextContent(
      /^Differs from the other devicesonly here: ci\.checks, github\.operator · missing here: vnc$/,
    );
    expect(within(row(EQUAL)).getByTestId('platform-fleet.device.features-differ.state')).toHaveAttribute(
      'data-tone',
      'warn',
    );
    expect(badge(GREATER)).toHaveTextContent(/^Differs from the other devicesmissing here: vnc$/);
    for (const device of [UNKNOWN, OLDER_HUB]) expect(badge(device)).toBeNull();
  });

  it('puts an outdated device among those that need attention and orders it first by its state', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => versions(w));
    mount(w, at, '/platform/fleet/all');
    await waitFor(() => expect(devices()).toHaveLength(6));
    fireEvent.change(screen.getByTestId('platform-fleet.all.sort'), { target: { value: 'state' } });
    expect(
      devices()
        .map((item) => item.dataset.device)
        .slice(0, 2),
    ).toEqual([LOWER, UNKNOWN]);
  });

  it('names the runner version on the page of every device once: in the badge or as its value', async () => {
    // an outdated device: both numbers stand in its badge only, never a second time among its values
    const badges: readonly (readonly [string, RegExp])[] = [
      [LOWER, /^OutdatedRunner 4, minimum version 5 – gets no new work$/],
      [UNKNOWN, /^OutdatedRunner version unknown, minimum version 5 – gets no new work$/],
    ];
    for (const [device, shown] of badges) {
      const w = await adminWorld();
      w.client.on(GET, () => versions(w));
      mount(w, at, `/platform/fleet/${device}`);
      await screen.findByTestId('platform-fleet.device.title');
      // an outdated device needs attention: its values open by themselves
      expect(valuesToggle()).toHaveAttribute('aria-expanded', 'true');
      expect(screen.getAllByTestId('platform-fleet.device.outdated')).toHaveLength(1);
      expect(screen.getByTestId('platform-fleet.device.outdated')).toHaveTextContent(shown);
      expect(screen.queryByTestId('platform-fleet.device.runner-version')).toBeNull();
      expect(screen.getAllByText(/minimum version 5/)).toHaveLength(1);
      cleanup();
    }
    const values: readonly (readonly [string, RegExp])[] = [
      [EQUAL, /^Runner versionRuns 5, minimum version 5$/],
      [GREATER, /^Runner versionRuns 6, minimum version 5$/],
      [OLDER_HUB, /^Runner versionNot known \(the hub sent no runner version\)$/],
      [MALFORMED, /^Runner versionNot known \(the hub sent no runner version\)$/],
    ];
    for (const [device, shown] of values) {
      const w = await adminWorld();
      w.client.on(GET, () => versions(w));
      mount(w, at, `/platform/fleet/${device}`);
      await screen.findByTestId('platform-fleet.device.title');
      openDeviceValues();
      expect(screen.queryByTestId('platform-fleet.device.outdated')).toBeNull();
      expect(screen.getByTestId('platform-fleet.device.runner-version')).toHaveTextContent(shown);
      cleanup();
    }
  });

  it('speaks German: "Veraltet" with both versions, also on the page of the device', async () => {
    const w = await adminWorld();
    w.client.on(GET, () => versions(w));
    mount(w, at, '/platform/fleet', {}, 'de');
    await waitFor(() => expect(devices()).toHaveLength(6));
    expect(outdated(LOWER)).toHaveTextContent(/^VeraltetRunner 4, Mindestversion 5 – bekommt keine neuen Aufträge$/);
    expect(outdated(UNKNOWN)).toHaveTextContent(
      /^VeraltetRunner-Version unbekannt, Mindestversion 5 – bekommt keine neuen Aufträge$/,
    );
    cleanup();
    const page = await adminWorld();
    page.client.on(GET, () => versions(page));
    mount(page, at, `/platform/fleet/${UNKNOWN}`, {}, 'de');
    await screen.findByTestId('platform-fleet.device.title');
    expect(screen.getByTestId('platform-fleet.device.outdated')).toHaveTextContent(
      /^VeraltetRunner-Version unbekannt, Mindestversion 5 – bekommt keine neuen Aufträge$/,
    );
    cleanup();
    const current = await adminWorld();
    current.client.on(GET, () => versions(current));
    mount(current, at, `/platform/fleet/${GREATER}`, {}, 'de');
    await screen.findByTestId('platform-fleet.device.title');
    openDeviceValues();
    expect(screen.getByTestId('platform-fleet.device.runner-version')).toHaveTextContent(
      /^Runner-VersionLäuft 6, Mindestversion 5$/,
    );
  });

  it('follows the hub: a device whose runner was updated is no longer outdated with the next read', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const w = await adminWorld();
    let current = { state: 'below_minimum_version', running: 4, expected: 5 };
    w.client.on(GET, () =>
      fleetBody(w, {
        devices: [deviceJson({ runner_version: current })],
        vms: [],
        summary: { devices: 1, online: 1, paused: 0, vms: 0, memory_alarms: 0, active_vms: 0, active_sessions: 0 },
      }),
    );
    mount(w, at, '/platform/fleet');
    await waitFor(() => expect(outdated(DEVICE)).not.toBeNull());
    // the runner reconnected with the version of the release: the hub judges it again, the badge goes
    current = { state: 'ok', running: 5, expected: 5 };
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(outdated(DEVICE)).toBeNull());
    expect(row(DEVICE)).toHaveAttribute('data-outdated', 'false');
  });
});

describe('platform overview: the real RAM and disk of every device (FLEET-HARDWARE)', () => {
  const BARE = '01930014-0000-7000-8000-000000000020';
  /** The hub's total of the three devices: the first two reported their disk. */
  const HARDWARE_TOTAL = {
    devices: 3,
    cpus: 48,
    cpus_devices: 2,
    memory_total_mib: 64 * 1024,
    memory_devices: 2,
    disk_total_bytes: 1024 * GIB,
    disk_free_bytes: 300 * GIB,
    disk_devices: 2,
  };

  /** A 32 GiB Mac mini with 17 GiB in use and 90 of 100 GiB free, a Mac Studio with 30 of 64 GiB and 210 of 924 GiB,
   *  and a device whose sample names no RAM size and a disk of size zero (the hub gives no share and no free space). */
  function hardware(w: OrgWorld, extra: Record<string, unknown> = {}) {
    const now = new Date().toISOString();
    return fleetBody(w, {
      devices: [
        deviceJson({
          name_hint: 'Mac mini M4',
          memory_use: { used_mib: 17 * 1024, budget_mib: 28 * 1024, share: 0.6, short: false, low_below_mib: 1 },
          disk_free_bytes: 90 * GIB,
          latest: sample(now, {
            mem_used_bytes: 17 * GIB,
            mem_limit_bytes: 32 * GIB,
            mem_share: 17 / 32,
            disk_used_bytes: 10 * GIB,
            disk_limit_bytes: 100 * GIB,
            disk_share: 0.1,
          }),
        }),
        deviceJson({
          device_id: OTHER_DEVICE,
          name_hint: 'Mac Studio M4 Max',
          disk_free_bytes: 210 * GIB,
          latest: sample(now, {
            mem_used_bytes: 30 * GIB,
            mem_limit_bytes: 64 * GIB,
            mem_share: 30 / 64,
            disk_used_bytes: 714 * GIB,
            disk_limit_bytes: 924 * GIB,
            disk_share: 714 / 924,
          }),
        }),
        deviceJson({
          device_id: BARE,
          name_hint: 'Mac mini M5',
          disk_free_bytes: null,
          latest: sample(now, {
            mem_limit_bytes: null,
            mem_share: null,
            disk_used_bytes: 0,
            disk_limit_bytes: 0,
            disk_share: null,
          }),
        }),
      ],
      vms: [],
      summary: { devices: 3, online: 3, paused: 0, vms: 0, memory_alarms: 0, active_vms: 0, active_sessions: 0 },
      hardware_total: HARDWARE_TOTAL,
      ...extra,
    });
  }

  const switched = (w: OrgWorld, on: boolean) =>
    setConfig(w.store, { features: { fleet_device_hardware: on } } as unknown as PlatformConfig);

  /** The landing page with the switch (`null`: an older hub without `features`). */
  async function landing(
    on: boolean | null,
    locale: 'en' | 'de' = 'en',
    answer: (w: OrgWorld) => unknown = hardware,
    count = 3,
  ) {
    const w = await adminWorld();
    if (on !== null) switched(w, on);
    w.client.on(GET, () => answer(w));
    mount(w, at, '/platform/fleet', {}, locale);
    await waitFor(() => expect(devices()).toHaveLength(count));
    return w;
  }

  const row = (device: string) => devices().find((item) => item.dataset.device === device)!;
  const headers = () =>
    within(screen.getByTestId('platform-fleet.devices'))
      .getAllByRole('columnheader')
      .map((cell) => cell.textContent);
  const sortBy = (column: string) =>
    fireEvent.click(
      screen.getAllByTestId('platform-fleet.devices.sort').find((button) => button.dataset.column === column)!,
    );
  const order = () => devices().map((item) => item.dataset.device);

  it('shows the table as before while the switch is off or the hub sends none', async () => {
    for (const on of [false, null]) {
      await landing(on);
      expect(within(row(DEVICE)).getByTestId('platform-fleet.device.capacity')).toHaveTextContent('17 / 28');
      expect(screen.queryByTestId('platform-fleet.device.ram')).toBeNull();
      expect(screen.queryByTestId('platform-fleet.device.disk')).toBeNull();
      expect(headers().some((text) => /^Capacity/.test(text ?? ''))).toBe(true);
      expect(headers().some((text) => /^(RAM|Disk)/.test(text ?? ''))).toBe(false);
      expect(screen.queryByTestId('platform-fleet.total.glance.disk')).toBeNull();
      expect(screen.queryByRole('option', { name: 'Disk' })).toBeNull();
      cleanup();
    }
  });

  it('shows the physical RAM in use and the disk with its free space, a dash where the hub has none', async () => {
    await landing(true);
    expect(headers().some((text) => /^RAM/.test(text ?? ''))).toBe(true);
    expect(headers().some((text) => /^Disk/.test(text ?? ''))).toBe(true);
    expect(headers().some((text) => /^Capacity/.test(text ?? ''))).toBe(false);
    expect(screen.queryByTestId('platform-fleet.device.capacity')).toBeNull();
    // the 32 GiB Mac mini: 17 GiB in use measured on the host, never the 17 / 28 of the VM budget
    const mini = row(DEVICE);
    expect(within(mini).getByTestId('platform-fleet.device.ram.value')).toHaveTextContent(/^17 GiB of 32 GiB in use$/);
    expect(within(mini).getByRole('img', { name: 'Memory use of Mac mini M4: 53 %' })).toBeInTheDocument();
    expect(within(mini).getByTestId('platform-fleet.device.disk.free')).toHaveTextContent(/^90 GiB free$/);
    expect(within(mini).getByRole('img', { name: 'Disk use of Mac mini M4: 10 %' })).toBeInTheDocument();
    expect(within(mini).getByTestId('platform-fleet.device.disk')).toHaveAttribute(
      'title',
      '90 GiB free of 100 GiB disk',
    );
    // no size, no share: a dash, never a full disk
    const bare = row(BARE);
    expect(within(bare).getByTestId('platform-fleet.device.ram')).toHaveTextContent(/^–$/);
    expect(within(bare).getByTestId('platform-fleet.device.disk')).toHaveTextContent(/^–$/);
    expect(within(bare).queryByRole('img', { name: /Disk use/ })).toBeNull();
  });

  it("orders by the hub's RAM and disk shares, the most first, a device without a share last", async () => {
    await landing(true);
    sortBy('memory');
    expect(order()).toEqual([DEVICE, OTHER_DEVICE, BARE]);
    sortBy('memory');
    expect(order()).toEqual([BARE, OTHER_DEVICE, DEVICE]);
    sortBy('disk_use');
    expect(order()).toEqual([OTHER_DEVICE, DEVICE, BARE]);
    fireEvent.change(screen.getByTestId('platform-fleet.filter.sort'), { target: { value: 'memory' } });
    expect(order()).toEqual([DEVICE, OTHER_DEVICE, BARE]);
    fireEvent.change(screen.getByTestId('platform-fleet.filter.sort'), { target: { value: 'disk_use' } });
    expect(order()).toEqual([OTHER_DEVICE, DEVICE, BARE]);
  });

  it('shows a dash for a device without a sample and orders it last by RAM and by disk', async () => {
    const SILENT = '01930014-0000-7000-8000-000000000021';
    // without a sample the hub gives no share of it: no CPU share and no free disk
    const silent = deviceJson({
      device_id: SILENT,
      name_hint: 'Mac mini M2',
      latest: null,
      cpu_share: null,
      disk_free_bytes: null,
    });
    await landing(
      true,
      'en',
      (w) => {
        const body = hardware(w) as unknown as { devices: unknown[] };
        return { ...body, devices: [...body.devices, silent] };
      },
      4,
    );
    // no sample at all: a dash in both columns, never a bar of a value the device did not report
    for (const id of ['platform-fleet.device.ram', 'platform-fleet.device.disk', 'platform-fleet.device.cpu']) {
      const cell = within(row(SILENT)).getByTestId(id);
      expect(cell).toHaveTextContent(/^–$/);
      expect(within(cell).queryByTestId('platform-fleet.host-value')).toBeNull();
    }
    sortBy('memory');
    expect(order().at(-1)).toBe(SILENT);
    sortBy('disk_use');
    expect(order().at(-1)).toBe(SILENT);
  });

  /** The landing page with the Mac mini of `hardware` changed by `extra` (offline, or an old sample). */
  async function oldMini(extra: Record<string, unknown>) {
    await landing(true, 'en', (w) => {
      const body = hardware(w) as unknown as { devices: Record<string, unknown>[] };
      return { ...body, devices: body.devices.map((item, index) => (index === 0 ? { ...item, ...extra } : item)) };
    });
    return row(DEVICE);
  }

  /** The RAM, the disk and the CPU of a row are each greyed with "(last report)". */
  function expectLastReport(mini: HTMLElement) {
    for (const id of ['platform-fleet.device.ram', 'platform-fleet.device.disk']) {
      const cell = within(mini).getByTestId(id);
      expect(within(cell).getByTestId('platform-fleet.host-value')).toHaveAttribute('data-stale', 'true');
      expect(cell).toHaveTextContent(/\(last report\)$/);
    }
    const cpu = within(mini)
      .getByTestId('platform-fleet.device.cpu')
      .closest('[data-testid="platform-fleet.host-value"]');
    expect(cpu).toHaveAttribute('data-stale', 'true');
    expect(cpu).toHaveTextContent(/\(last report\)$/);
  }

  it('greys the RAM, the disk and the CPU of an offline device as its last report', async () => {
    expectLastReport(await oldMini({ online: false }));
    // the other devices are online with a fresh sample: shown as current
    const studio = row(OTHER_DEVICE);
    for (const value of within(studio).getAllByTestId('platform-fleet.host-value')) {
      expect(value).toHaveAttribute('data-stale', 'false');
    }
    expect(studio).not.toHaveTextContent('(last report)');
  });

  it('greys the RAM, the disk and the CPU of an old sample as its last report', async () => {
    const old = new Date(Date.now() - 3_600_000).toISOString();
    const mini = await oldMini({
      stale: true,
      latest: sample(old, {
        mem_used_bytes: 17 * GIB,
        mem_limit_bytes: 32 * GIB,
        mem_share: 17 / 32,
        disk_used_bytes: 10 * GIB,
        disk_limit_bytes: 100 * GIB,
        disk_share: 0.1,
      }),
    });
    expectLastReport(mini);
    // the values stay readable beside the words
    expect(within(mini).getByTestId('platform-fleet.device.ram.value')).toHaveTextContent(/^17 GiB of 32 GiB in use$/);
    expect(within(mini).getByTestId('platform-fleet.device.disk.free')).toHaveTextContent(/^90 GiB free$/);
  });

  it("greys the CPU of the hub's load measurement only while the device is offline", async () => {
    const load = { score_pct: 20, cpu_pct: 17, memory_pct: 59, measured_at: new Date().toISOString(), fresh: true };
    // no share of a sample: the CPU is the load measurement, which no old sample makes old
    const stale = await oldMini({ cpu_share: null, load, stale: true });
    const value = () =>
      within(row(DEVICE)).getByTestId('platform-fleet.device.cpu').closest('[data-testid="platform-fleet.host-value"]');
    expect(within(stale).getByRole('img', { name: /CPU .*: 17 %/ })).toBeInTheDocument();
    expect(value()).toHaveAttribute('data-stale', 'false');
    cleanup();
    await oldMini({ cpu_share: null, load, online: false });
    expect(value()).toHaveAttribute('data-stale', 'true');
  });

  it("adds the hub's disk total with the devices that reported it", async () => {
    await landing(true);
    const glance = screen.getByTestId('platform-fleet.total.glance.disk');
    expect(glance).toHaveTextContent(/^300 GiB free of 1.0 TiB diskreported by 2 of 3 devices$/);
    cleanup();
    // every device reported it: no count below the sum
    await landing(true, 'en', (w) => hardware(w, { hardware_total: { ...HARDWARE_TOTAL, disk_devices: 3 } }));
    expect(screen.getByTestId('platform-fleet.total.glance.disk')).toHaveTextContent(/^300 GiB free of 1.0 TiB disk$/);
    cleanup();
    // no device reported it, or an older hub without disk sums: no disk total
    for (const total of [
      { ...HARDWARE_TOTAL, disk_total_bytes: null, disk_free_bytes: null, disk_devices: 0 },
      { devices: 3, cpus: 48, cpus_devices: 2, memory_total_mib: 64 * 1024, memory_devices: 2 },
    ]) {
      await landing(true, 'en', (w) => hardware(w, { hardware_total: total }));
      expect(screen.getByTestId('platform-fleet.total.glance')).toHaveTextContent(/^48 logical CPU cores/);
      expect(screen.queryByTestId('platform-fleet.total.glance.disk')).toBeNull();
      cleanup();
    }
  });

  it('speaks German in the columns, the cells and the total', async () => {
    await landing(true, 'de');
    expect(headers().some((text) => /^RAM/.test(text ?? ''))).toBe(true);
    expect(headers().some((text) => /^Speicherplatz/.test(text ?? ''))).toBe(true);
    const mini = row(DEVICE);
    expect(within(mini).getByTestId('platform-fleet.device.ram.value')).toHaveTextContent(/^17 GiB von 32 GiB belegt$/);
    expect(within(mini).getByTestId('platform-fleet.device.disk.free')).toHaveTextContent(/^90 GiB frei$/);
    expect(screen.getByTestId('platform-fleet.total.glance.disk')).toHaveTextContent(
      /^300 GiB frei von 1,0 TiB Speicherplatzgemeldet von 2 der 3 Geräte$/,
    );
  });
});
