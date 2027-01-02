// U-WEB-ui-monitoring (screen): the monitoring page with its warnings, the link to the devices and the entries not
// assigned to a listed device or VM on their own subpage (the link with their number, the subpage with the same rows,
// charts and live values); the tree below the one card of a device on the page "Devices" (ADR-760): VM → session →
// work VM with names, units and freshness, the measured values of the card; live frames, the overview reload for
// unknown entities, load and error states, and the chart panel (range switch, data table, failed and loading series) –
// in jsdom against the org world, phone layout (sparklines; the uPlot chart itself is covered in the browser).
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import figures from '../../../contracts/fixtures/api/monitoring-overview.response/valid/figures.json';
import { putEvents } from '../../src/core/store/slices/events';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { frames, RELOAD_MS } from '../../src/core/store/slices/monitoring';
import { applyFrame } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import type { HubDevice } from '../../src/core/org/devices';
import { DevicesScreen } from '../../src/ui/screens/devices/DevicesScreen';
import { DeviceScreen } from '../../src/ui/screens/devices/DeviceScreen';
import { DeviceVmsScreen } from '../../src/ui/screens/devices/DeviceVmsScreen';
import { MonitoringScreen } from '../../src/ui/screens/monitoring/MonitoringScreen';
import { UnassignedScreen } from '../../src/ui/screens/monitoring/UnassignedScreen';
import { POLL_MS, selectTitles } from '../../src/ui/screens/monitoring/view';
import { SECOND_MS } from '../../src/ui/screens/monitoring/clock';
import {
  deviceChildren,
  entryTexts,
  nextStaleAt,
  sameRow,
  treeBuilder,
  type TreeInput,
  type TreeRow,
  unassignedRows,
} from '../../src/ui/screens/monitoring/tree';
import {
  buildTree,
  type MonitoredSession,
  type Overview,
  parseOverview,
  type Sampled,
} from '../../src/core/monitoring/overview';
import { orgWorld, type OrgWorld } from '../core/org/world';
import { CAPACITY, FIGURES, iso, sample, usage } from '../core/monitoring/fixtures';
import { labelDevice } from './device-labels';
import { Prefs } from '../../src/core/account/prefs';
import { type CollapseLocks, deviceSection, prefsCollapseLocks } from '../../src/core/calm/collapse';
import { deviceCard, deviceRow } from './device-detail';
import { infoTexts } from './explained';
import { cardValuesOpen, mount, names } from './org-world';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { taskRow } from '../core/tasks/world';
import { names as workNames, putSealed, setSwitch, TOPIC as WORK_TOPIC } from '../core/work/fixtures';
import { readOn, toEnd } from './reach';

/** The org devices dev1 and dev2 of the world (their IDs come with the world, `setup`). */
let DEV = '';
let DEV2 = '';
const GONE = '01930000-0000-7000-8000-00000000d0ff';
const TASK = '01930000-0000-7000-8000-00000000c001';
const S1 = '01930000-0000-7000-8000-00000000e001';
const S2 = '01930000-0000-7000-8000-00000000e002';
const S3 = '01930000-0000-7000-8000-00000000e003';
const GIB = 1024 ** 3;

function narrow() {
  window.matchMedia = vi.fn(() => ({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })) as never;
}

beforeEach(narrow);
afterEach(() => {
  vi.useRealTimers();
  delete (window as { matchMedia?: unknown }).matchMedia;
});

function overview(w: OrgWorld, now: number) {
  const wg = w.world.defaultWg;
  return {
    devices: [
      {
        device_id: DEV,
        online: true,
        capacity: { ...CAPACITY },
        capacity_low: true,
        ...FIGURES,
        capacity_reasons: ['memory'],
        latest: sample(now - 5000, {
          reachable: false,
          uptime_seconds: null,
          free_mem_bytes: null,
        }),
        stale: false,
      },
      {
        device_id: DEV2,
        online: false,
        capacity: CAPACITY,
        capacity_low: false,
        ...FIGURES,
        latest: null,
        stale: true,
      },
    ],
    vms: [
      { vm_id: 'vm-00000001', device_id: DEV, wg_id: wg, state: 'running', latest: sample(now - 120_000), stale: true },
      { vm_id: 'vm-00000002', device_id: DEV, wg_id: null, state: 'pool', latest: null },
      { vm_id: 'vm-00000003', device_id: GONE, wg_id: 'unnamed-wg', state: 'stopped', latest: null },
    ],
    sessions: [
      {
        session_id: S1,
        task_id: TASK,
        wg_id: wg,
        state: 'working',
        vm_id: 'vm-00000001',
        // the hub's share of 3 of 100 GiB; no context share without a window
        latest: sample(now, { disk_used_bytes: 3 * GIB, disk_share: 0.03 }),
        usage: usage({ context_window_tokens: 0 }),
        context_share: null,
        stale: false,
      },
      {
        session_id: S2,
        task_id: TASK,
        wg_id: wg,
        state: 'idle',
        vm_id: null,
        latest: null,
        usage: null,
        context_share: null,
        stale: true,
      },
      {
        session_id: S3,
        task_id: TASK,
        wg_id: 'other',
        state: 'idle',
        vm_id: null,
        latest: null,
        usage: usage(),
        context_share: 0.25,
      },
    ],
    // the hub's counts: one device with low capacity; the VM of an unlisted device, S2 and S3 without a listed VM
    summary: { capacity_low: 1, memory_alarms: 0, unassigned: 3 },
  };
}

/** A row of the hub's device list for a device of the world (`GET /v1/orgs/{org}/devices`). */
const hubRow = (id: string, extra: Partial<HubDevice> = {}): HubDevice => ({
  device_id: id,
  kind: 'org',
  state: 'active',
  online: true,
  last_seen_at: null,
  agent_version: '0.1.0',
  capacity: CAPACITY,
  capacity_low: false,
  ...FIGURES,
  capacity_reasons: [],
  assigned_wgs: [],
  ...extra,
});

type Listed = Pick<Overview, 'vms' | 'sessions'> & Partial<Overview>;

/** The entries of one kind in the order the request asks for: a body names them the newest first. */
const ordered = <T,>(items: readonly T[], query: URLSearchParams): readonly T[] =>
  query.get('sort') === 'oldest' ? [...items].reverse() : items;

/** The hub's answer to `part=device` (the device and its first VMs) and to `part=vm` (the first sessions of a VM with
 *  the first work VMs of each), each level with the number of all its entries. */
function partOf(body: Listed, query: URLSearchParams): unknown {
  const limit = Number(query.get('limit'));
  const page = { devices: [], vms: [], sessions: [], workvms: [], truncated: false, next_before: null };
  const on = (vm: string | null) => body.sessions.filter((item) => item.vm_id === vm);
  if (query.get('part') === 'vm') {
    const sessions = ordered(on(query.get('vm')), query);
    const workvms = (id: string) => (body.workvms ?? []).filter((item) => item.session_id === id);
    const shown = sessions.slice(0, limit);
    return {
      ...page,
      sessions: shown.map((item) => ({ ...item, workvms_total: workvms(item.session_id).length })),
      workvms: shown.flatMap((item) => workvms(item.session_id).slice(0, limit)),
      total: sessions.length,
    };
  }
  const id = query.get('device');
  const vms = ordered(
    body.vms.filter((item) => item.device_id === id),
    query,
  );
  return {
    ...page,
    devices: (body.devices ?? [])
      .filter((item) => item.device_id === id)
      .map((item) => ({ ...item, vms_total: vms.length })),
    vms: vms.slice(0, limit).map((item) => ({ ...item, sessions_total: on(item.vm_id).length })),
    total: vms.length,
  };
}

/** The hub's answer to `GET /v1/monitoring/overview`: `body`, the part of one device or VM (`partOf`), or with
 *  `part=unassigned` one page of its entries assigned to no listed device or VM (the cursor is the place in their
 *  order). */
function answerOf(body: Listed, target: string): unknown {
  const query = new URL(target, 'https://hub.example').searchParams;
  if (query.get('part') === 'device' || query.get('part') === 'vm') return partOf(body, query);
  if (query.get('part') !== 'unassigned') return body;
  const devices = new Set((body.devices ?? []).map((item) => item.device_id));
  const listed = new Set(body.vms.map((item) => item.vm_id));
  const vms = body.vms.filter((item) => !devices.has(item.device_id));
  const loose = body.sessions.filter((item) => item.vm_id === null || !listed.has(item.vm_id));
  const from = Number(query.get('before') ?? 0);
  const to = from + Number(query.get('limit'));
  // the VMs stand before the sessions in both orders
  const page = [...ordered(vms, query), ...ordered(loose, query)].slice(from, to);
  const ids = new Set(page.map((item) => ('session_id' in item ? item.session_id : item.vm_id)));
  const sessions = ordered(body.sessions, query).filter(
    (item) => ids.has(item.session_id) || ids.has(item.vm_id ?? ''),
  );
  return {
    devices: [],
    vms: ordered(vms, query).filter((item) => ids.has(item.vm_id)),
    sessions,
    workvms: (body.workvms ?? []).filter((item) => sessions.some((found) => found.session_id === item.session_id)),
    truncated: body.truncated === true,
    total: vms.length + loose.length,
    next_before: to < vms.length + loose.length ? String(to) : null,
  };
}

async function setup(
  options: {
    body?: (w: OrgWorld) => unknown;
    path?: (w: OrgWorld) => string;
    hub?: (w: OrgWorld) => HubDevice[];
    locks?: CollapseLocks;
  } = {},
) {
  const w = await orgWorld({
    setup: async (world, a) => {
      await world.admitDevice(a.ada, a.dev1, [world.defaultWg]);
      await world.admitDevice(a.ada, a.dev2, [world.defaultWg]);
    },
  });
  DEV = w.others.dev1.id;
  DEV2 = w.others.dev2.id;
  const now = Date.now();
  w.hub.now = now;
  names(w, {}, { [w.world.defaultWg]: 'Default' });
  w.client.on('GET /v1/monitoring/overview', async (_body, target) =>
    answerOf((await (options.body ?? ((world) => overview(world, now)))(w)) as Listed, target),
  );
  const rows = options.hub?.(w) ?? [hubRow(DEV), hubRow(DEV2, { online: false })];
  w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [...rows] }));
  w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  const release = vi.fn();
  const watchMonitoring = vi.fn(() => release);
  const at = [
    { path: '/o/:org/monitoring', element: <MonitoringScreen /> },
    { path: '/o/:org/monitoring/unassigned', element: <UnassignedScreen /> },
    { path: '/o/:org/devices', element: <DevicesScreen /> },
    { path: '/o/:org/devices/:device', element: <DeviceScreen /> },
    { path: '/o/:org/devices/:device/vms', element: <DeviceVmsScreen /> },
  ];
  setActiveOrg(w.store, w.org);
  // the measured values of the device cards locked open: the tests read them (their section: `devices.test.tsx`)
  const mounted = mount(
    w,
    at,
    options.path?.(w) ?? `/o/${w.org}/monitoring`,
    { watchMonitoring },
    'en',
    options.locks ?? cardValuesOpen,
  );
  return { w, now, release, watchMonitoring, ...mounted };
}

const unassignedPath = (w: OrgWorld) => `/o/${w.org}/monitoring/unassigned`;
const devicesPath = (w: OrgWorld) => `/o/${w.org}/devices`;
/** The page "Devices" once the hub's values reached the open detail of a device, the first one's by default. */
const cards = (id = DEV) =>
  waitFor(() => expect(within(deviceCard(id)).getByTestId('devices.item.vms-toggle')).toBeInTheDocument());
/** Opens the sessions of a VM and waits for the hub's page of them. */
async function openSessions(id: string) {
  fireEvent.click(within(vm(id)).getByTestId('monitoring.vm.sessions-toggle'));
  await screen.findAllByTestId('monitoring.session');
}
/** The card of a device: its detail, opened from the device table (`device-detail.ts`). */
const device = deviceCard;
const vm = (id: string) => screen.queryAllByTestId('monitoring.vm').find((node) => node.dataset.vm === id)!;
const session = (id: string) =>
  screen.queryAllByTestId('monitoring.session').find((node) => node.dataset.session === id)!;

describe('monitoring screen', () => {
  it('shows the warnings and links to the devices without repeating them (ADR-760)', async () => {
    const t = await setup({
      body: (w) => {
        const body = overview(w, Date.now());
        const [first, second] = body.devices;
        return {
          ...body,
          devices: [
            { ...first, capacity_reasons: ['queued'] },
            { ...second, capacity_low: true, capacity_reasons: ['promised'] },
          ],
          summary: { ...body.summary, capacity_low: 2 },
        };
      },
    });
    // no host is short: the banner is amber and states no cause of its own, the badges of the devices name it
    const banner = await screen.findByTestId('monitoring.capacity-warning');
    expect(banner).toHaveTextContent(
      'Capacity low on 2 device(s): on the page Devices the badge of each device names what is short.',
    );
    expect(banner).toHaveAttribute('data-tone', 'amber');
    // the devices are shown once, on their page: none of them here, the link leads there
    expect(screen.queryByTestId('devices.item')).toBeNull();
    expect(screen.queryByTestId('monitoring.calm')).toBeNull();
    const link = screen.getByTestId('monitoring.devices.link');
    expect(link).toHaveAttribute('href', devicesPath(t.w));
    fireEvent.click(link);
    expect(await screen.findByTestId('devices.screen')).toBeInTheDocument();
    await cards();
  });

  it('reads the overview at once with "Read again" and shows what the hub answers then', async () => {
    let low = 1;
    const t = await setup({
      body: (w) => {
        const body = overview(w, Date.now());
        return { ...body, summary: { ...body.summary, capacity_low: low } };
      },
    });
    expect(await screen.findByTestId('monitoring.capacity-warning')).toHaveTextContent('on 1 device(s)');
    const reads = () => t.w.client.of('GET /v1/monitoring/overview').length;
    const before = reads();
    low = 2;
    fireEvent.click(screen.getByTestId('monitoring.reload'));
    await waitFor(() => expect(screen.getByTestId('monitoring.capacity-warning')).toHaveTextContent('on 2 device(s)'));
    expect(reads()).toBe(before + 1);
  });

  it.each([
    ['device_retired', { device_id: GONE }],
    ['resync', { reason: 'buffer_overflow' }],
  ])('reads the overview again at once on the frame %s, without a timer', async (type, data) => {
    vi.useFakeTimers({ toFake: ['setInterval'] });
    let low = 2;
    const t = await setup({
      body: (w) => {
        const body = overview(w, Date.now());
        return { ...body, summary: { ...body.summary, capacity_low: low } };
      },
    });
    expect(await screen.findByTestId('monitoring.capacity-warning')).toHaveTextContent('on 2 device(s)');
    const reads = () => t.w.client.of('GET /v1/monitoring/overview').length;
    const before = reads();
    low = 1;
    act(() => void applyFrame(t.w.store, type, data, 0));
    await waitFor(() => expect(screen.getByTestId('monitoring.capacity-warning')).toHaveTextContent('on 1 device(s)'));
    expect(reads()).toBe(before + 1);
  });

  it('reads no task titles on the monitoring page, which shows no session, but on the page of the devices', async () => {
    const t = await setup();
    const wg = t.w.world.defaultWg;
    const titleReads = () =>
      t.w.client.of(`GET /v1/scopes/${wg}/events`).filter((call) => String(call.target).includes('task.meta')).length;
    await screen.findByTestId('monitoring.capacity-warning');
    // the overview is read and kept live, but nothing of its sessions is looked up
    expect(t.w.client.of('GET /v1/monitoring/overview').length).toBeGreaterThan(0);
    expect(titleReads()).toBe(0);
    await act(async () => {
      t.router.navigate(devicesPath(t.w));
    });
    await cards();
    // nor of the sessions of a VM nobody opened
    expect(titleReads()).toBe(0);
    fireEvent.click(within(device(DEV)).getByTestId('devices.item.vms-toggle'));
    await openSessions('vm-00000001');
    await waitFor(() => expect(titleReads()).toBeGreaterThan(0));
  });

  it('shows no device: each device is its card on the page "Devices" (ADR-760), the page only the hub figures', async () => {
    await setup({
      body: (w) => ({
        ...overview(w, Date.now()),
        summary: { capacity_low: 1, memory_alarms: 0, unassigned: 3 },
        sessions_total: 7,
      }),
    });
    // the hub's figures with their ways: the low capacity as the warning, the entries not assigned as the quiet link
    expect(await screen.findByTestId('monitoring.capacity-warning')).toHaveTextContent('Capacity low on 1 device(s)');
    expect(screen.getByTestId('monitoring.unassigned.link')).toHaveTextContent('Not assigned (3)');
    expect(screen.getByTestId('monitoring.devices.link')).toHaveAttribute('href', expect.stringContaining('/devices'));
    // no device card, table, row or tile, and no figure the client counts of the listed devices
    expect(screen.queryByTestId('monitoring.devices')).toBeNull();
    expect(screen.queryByTestId('monitoring.devices.table')).toBeNull();
    expect(screen.queryByTestId('monitoring.devices.tiles')).toBeNull();
    expect(screen.queryByRole('table')).toBeNull();
  });

  it('says that nothing needs attention while the hub counts no warning', async () => {
    await setup({
      body: (w) => ({ ...overview(w, Date.now()), summary: { capacity_low: 0, memory_alarms: 0, unassigned: 0 } }),
    });
    expect(await screen.findByTestId('monitoring.calm')).toHaveTextContent('No warnings');
    expect(screen.queryByTestId('monitoring.capacity-warning')).toBeNull();
    expect(screen.queryByTestId('monitoring.unassigned.link')).toBeNull();
  });

  it('shows the measured values on the device card and the tree below it', async () => {
    // the clock stands still: the age shown must not depend on how long the setup takes on a loaded device
    vi.useFakeTimers({ shouldAdvanceTime: false, toFake: ['Date'] });
    const t = await setup({ path: devicesPath });
    await cards();
    expect(t.watchMonitoring).toHaveBeenCalledWith(t.w.org);
    const first = within(device(DEV));
    expect(within(deviceRow(DEV)!).getByTestId('devices.item.name')).toHaveTextContent('Device without a name');
    expect(first.getByTestId('devices.item.reachable')).toHaveTextContent('Unreachable');
    expect(first.getByTestId('devices.item.reachable')).toHaveAttribute('data-reachable', 'false');
    expect(first.queryByTestId('devices.item.state')).toBeNull();
    // no uptime in the sample: no sentence for it; the totals of the network without the hub's rates
    expect(first.queryByTestId('devices.item.uptime')).toBeNull();
    expect(first.getByTestId('devices.item.network')).toHaveTextContent('Network: ↓ 1,000 B ↑ 500 B in total');
    expect(first.getByTestId('devices.item.pool')).toHaveTextContent('Prepared VMs: 1');
    expect(first.getByTestId('devices.item.disk')).toHaveTextContent('10 GiB of 100 GiB disk space in use');
    // one memory figure: the hub's bar, never the sample's "used / limit"
    expect(first.getAllByText(/memory in use/)).toHaveLength(1);
    expect(first.getByTestId('devices.item.age')).toHaveTextContent(/Updated \d s ago/);
    expect(first.getByTestId('devices.item.vms-toggle')).toHaveTextContent('VMs of your workgroups (2)');
    await cards(DEV2);
    const second = within(device(DEV2));
    expect(device(DEV2)).toHaveAttribute('data-stale', 'true');
    expect(second.getByTestId('devices.item.online')).toHaveTextContent('Offline');
    expect(second.getByTestId('devices.item.age')).toHaveTextContent('No data');
    expect(second.queryByTestId('devices.item.state')).toBeNull();
    expect(second.queryByTestId('devices.item.reachable')).toBeNull();
    expect(second.queryByTestId('devices.item.disk')).toBeNull();
    expect(second.queryByTestId('devices.item.network')).toBeNull();
    expect(second.getByTestId('devices.item.pool')).toHaveTextContent('Prepared VMs: 1');
    // a drill-down adds rows after its card (one flat windowed list)
    fireEvent.click(second.getByTestId('devices.item.vms-toggle'));
    expect(second.getByTestId('devices.item.vms-toggle')).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('monitoring.device.no-vms')).toHaveAttribute('data-device', DEV2);
    expect(device(DEV2).nextElementSibling).toBe(screen.getByTestId('monitoring.device.no-vms'));
    fireEvent.click(second.getByTestId('devices.item.vms-toggle'));
    expect(screen.queryByTestId('monitoring.device.no-vms')).toBeNull();

    // VMs of the first device; the session S1 is linked to vm-1 by its row, S2's row names no VM
    await cards();
    fireEvent.click(within(device(DEV)).getByTestId('devices.item.vms-toggle'));
    const vm1 = within(vm('vm-00000001'));
    expect(vm('vm-00000001')).toHaveAttribute('data-stale', 'true');
    expect(vm1.getByTestId('monitoring.vm.wg')).toHaveTextContent('Default');
    expect(vm1.getByTestId('monitoring.vm.age')).toHaveTextContent('Stale – last value 2 min ago');
    expect(within(vm('vm-00000002')).queryByTestId('monitoring.vm.wg')).toBeNull();
    expect(within(vm('vm-00000002')).getByTestId('monitoring.vm.uptime')).toHaveTextContent('–');
    await openSessions('vm-00000001');
    const s1 = within(session(S1));
    expect(s1.getByTestId('monitoring.session.disk')).toHaveTextContent('3.0 GiB / 100 GiB (3%)');
    expect(s1.getByTestId('monitoring.session.tokens')).toHaveTextContent('1,200 in / 300 out');
    expect(s1.getByTestId('monitoring.session.cost')).toHaveTextContent('$0.0123');
    expect(s1.getByTestId('monitoring.session.context')).toHaveTextContent('–');
    expect(s1.getByTestId('monitoring.session.task')).toHaveTextContent('Task without a readable title');
    expect(s1.getByTestId('monitoring.session.task').querySelector('[data-id]')).toHaveAttribute('data-id', TASK);
    expect(vm('vm-00000001').nextElementSibling).toBe(session(S1));
    fireEvent.click(within(vm('vm-00000002')).getByTestId('monitoring.vm.sessions-toggle'));
    expect(screen.getByTestId('monitoring.vm.no-sessions')).toHaveAttribute('data-vm', 'vm-00000002');
    // closing a VM drops its session rows (and their age cells) while the others count on
    fireEvent.click(vm1.getByTestId('monitoring.vm.sessions-toggle'));
    expect(session(S1)).toBeUndefined();

    // the unassigned entries are not on this page: the VM of an unlisted device, S2 and S3 (their rows name no VM)
    expect(vm('vm-00000003')).toBeUndefined();
    expect(session(S2)).toBeUndefined();
    expect(session(S3)).toBeUndefined();
    // the table's two devices and the open detail of the first: its card, its two VMs, "no sessions" under vm-2
    expect(screen.getAllByTestId('devices.item').filter((node) => node.dataset.detail === undefined)).toHaveLength(2);
    expect(screen.getByTestId('devices.list').querySelectorAll(':scope > li')).toHaveLength(4);
    // the monitoring page has one quiet link with the hub's number of them, and no device
    await act(async () => {
      t.router.navigate(`/o/${t.w.org}/monitoring`);
    });
    await waitFor(() => expect(screen.getByTestId('monitoring.unassigned.link')).toHaveTextContent('Not assigned (3)'));
    const link = screen.getByTestId('monitoring.unassigned.link');
    expect(screen.getAllByTestId('monitoring.unassigned.link')).toHaveLength(1);
    expect(link).toHaveAttribute('data-count', '3');
    expect(link).toHaveAttribute('href', `/o/${t.w.org}/monitoring/unassigned`);
    expect(screen.getByTestId('monitoring.capacity-warning')).toHaveTextContent('Capacity low on 1 device(s)');
    // a hub that names no reasons: red, as before
    expect(screen.getByTestId('monitoring.capacity-warning')).toHaveAttribute('data-tone', 'red');
    expect(screen.queryByTestId('monitoring.memory-warning')).toBeNull(); // no VM reports the memory inside
    expect(screen.queryByTestId('devices.item')).toBeNull();
  });

  it('names a stopped synchronisation of a device and the sessions of its VMs without a limit', async () => {
    await setup({
      path: devicesPath,
      // the runner reports its free disk as well
      hub: (w) => [
        hubRow(w.others.dev1.id, { capacity: { ...CAPACITY, disk_free_mib: 75 * 1024 } as HubDevice['capacity'] }),
        hubRow(w.others.dev2.id, { online: false }),
      ],
      body: (w) => {
        const body = overview(w, Date.now());
        const [first, second] = body.devices;
        // a sample without the hub's disk share (its values do not fit together, or an older hub): no disk bar, the
        // client computes no share, and the free disk stays a detail; an unreachable VM without the hub's network
        // rates
        const disk = { disk_used_bytes: 25 * GIB, disk_limit_bytes: 100 * GIB, disk_share: null };
        return {
          ...body,
          devices: [{ ...first, latest: { ...first!.latest, ...disk, state: 'sync_fatal' } }, second],
          vms: body.vms.map((item) =>
            item.vm_id === 'vm-00000001'
              ? { ...item, latest: sample(Date.now(), { reachable: false }), stale: false }
              : item.vm_id === 'vm-00000002'
                ? { ...item, latest: sample(Date.now(), { net_rx_rate: 1000, net_tx_rate: 2048 }), stale: false }
                : item,
          ),
        };
      },
    });
    await cards();
    expect(within(device(DEV)).getByTestId('devices.item.state')).toHaveTextContent('Synchronisation stopped');
    expect(within(device(DEV)).queryByTestId('devices.item.disk')).toBeNull();
    expect(within(device(DEV)).getByTestId('devices.item.details')).toHaveTextContent('Free disk: 75 GiB');
    // a device without any sample has no disk bar either
    await cards(DEV2);
    expect(within(device(DEV2)).queryByTestId('devices.item.disk')).toBeNull();
    await cards();
    fireEvent.click(within(device(DEV)).getByTestId('devices.item.vms-toggle'));
    const vm1 = within(vm('vm-00000001'));
    expect(vm1.getByTestId('monitoring.vm.sessions-toggle')).toHaveTextContent('Sessions (1)');
    expect(vm1.getByTestId('monitoring.vm.reachable')).toHaveTextContent('Unreachable');
    expect(vm1.getByTestId('monitoring.vm.reachable')).toHaveAttribute('data-reachable', 'false');
    expect(vm1.getByTestId('monitoring.vm.network')).toHaveTextContent('↓ 1,000 B ↑ 500 B total');
    // with the hub's rates of the newest sample
    expect(within(vm('vm-00000002')).getByTestId('monitoring.vm.network')).toHaveTextContent('↓ 1,000 B/s ↑ 2.0 KiB/s');
  });

  it('shows the hub figures of the shared overview fixture: warnings and unassigned', async () => {
    // contracts/fixtures/api/monitoring-overview.response/valid/figures.json: the hub tests produce it, the agent tool
    // prints it; its devices are not devices of this world, so the page "Devices" lists none of them
    const t = await setup({ body: () => figures });
    expect(await screen.findByTestId('monitoring.memory-warning')).toHaveTextContent(/^1 VM\(s\) need attention/);
    // the fixture's device has its CPU fully in use: that is its load score, and the hub counts no capacity warning
    // for it (the warning shows room for a new VM, ADR-819)
    expect(figures.devices[0]!.load.score_pct).toBe(100);
    expect(figures.summary.capacity_low).toBe(0);
    expect(screen.queryByTestId('monitoring.capacity-warning')).toBeNull();
    // the hub's count of the unassigned entries, and on the subpage exactly those two
    const link = await screen.findByTestId('monitoring.unassigned.link');
    expect(link).toHaveTextContent('Not assigned (2)');
    fireEvent.click(link);
    await screen.findByTestId('monitoring.unassigned');
    expect(t.router.state.location.pathname).toBe(unassignedPath(t.w));
    await screen.findAllByTestId('monitoring.session');
    expect(screen.getAllByTestId('monitoring.vm').map((node) => node.dataset.vm)).toEqual(['vm-0a000079']);
    expect(screen.getAllByTestId('monitoring.session').map((node) => node.dataset.session)).toEqual([
      figures.sessions[1]!.session_id,
    ]);
  });

  it('shows the unassigned entries on their subpage with the same rows, charts and live values', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false, toFake: ['Date'] });
    const t = await setup();
    fireEvent.click(await screen.findByTestId('monitoring.unassigned.link'));
    expect(await screen.findByTestId('monitoring.unassigned')).toBeInTheDocument();
    expect(t.router.state.location.pathname).toBe(unassignedPath(t.w));
    expect(screen.getByTestId('monitoring.unassigned.title')).toHaveTextContent(
      'Sessions and VMs without a running VM or without a listed device',
    );
    // exactly the unassigned entries, no device and no assigned session; the live view is open here as well
    await screen.findAllByTestId('monitoring.session');
    expect(screen.queryByTestId('devices.item')).toBeNull();
    expect(screen.queryByTestId('monitoring.unassigned.link')).toBeNull();
    expect(screen.getAllByTestId('monitoring.vm').map((node) => node.dataset.vm)).toEqual(['vm-00000003']);
    expect(screen.getAllByTestId('monitoring.session').map((node) => node.dataset.session)).toEqual([S2, S3]);
    // everything is read, and still no number: the rows are VMs with their sessions, no count of the entries
    expect(screen.getByTestId('monitoring.unassigned.rows')).toHaveAttribute('data-total', '3');
    expect(screen.queryByTestId('monitoring.unassigned.count')).toBeNull();
    // the page asks for these entries alone, never for the whole overview again
    const asked = t.w.client.of('GET /v1/monitoring/overview').map((call) => call.target);
    expect(asked.at(-1)).toBe(`/v1/monitoring/overview?org=${t.w.org}&part=unassigned&sort=newest&limit=100`);
    expect(asked).toHaveLength(2);
    expect(t.watchMonitoring).toHaveBeenLastCalledWith(t.w.org);
    expect(within(vm('vm-00000003')).getByTestId('monitoring.vm.wg')).toHaveTextContent('Workgroup');
    expect(within(vm('vm-00000003')).getByTestId('monitoring.vm.state')).toHaveTextContent('Stopped');
    expect(within(session(S2)).getByTestId('monitoring.session.tokens')).toHaveTextContent('–');
    expect(within(session(S2)).getByTestId('monitoring.session.cost')).toHaveTextContent('–');
    expect(within(session(S2)).getByTestId('monitoring.session.age')).toHaveTextContent('No data');
    expect(within(session(S2)).queryByTestId('monitoring.session.workvms')).toBeNull();
    expect(within(session(S3)).getByTestId('monitoring.session.context')).toHaveTextContent('25%');
    // an unassigned VM opens like any other
    fireEvent.click(within(vm('vm-00000003')).getByTestId('monitoring.vm.sessions-toggle'));
    expect(screen.getByTestId('monitoring.vm.no-sessions')).toHaveAttribute('data-vm', 'vm-00000003');
    // a live sample updates the row
    act(() =>
      frames.metrics(t.w.store, {
        samples: [{ entity_kind: 'session', entity_id: S3, sample: sample(t.now, { cpu_ratio: 0.75 }) }],
      }),
    );
    expect(within(session(S3)).getByTestId('monitoring.session.cpu')).toHaveTextContent('0.75 cores');
    expect(within(session(S3)).getByTestId('monitoring.session.age')).toHaveTextContent(/Updated \d s ago/);
    // back to the monitoring page
    fireEvent.click(screen.getByTestId('monitoring.unassigned.back'));
    expect(await screen.findByTestId('monitoring.screen')).toBeInTheDocument();
    expect(t.router.state.location.pathname).toBe(`/o/${t.w.org}/monitoring`);
  });

  it('reads ten entries of each opened level of the detail and leads to all with the hub’s numbers', async () => {
    const sessionId = (index: number) => `01930000-0000-7000-8000-${String(index).padStart(12, '0')}`;
    const vmId = (index: number) => `vm-${String(index).padStart(8, '0')}`;
    const t = await setup({
      path: devicesPath,
      body: (w) => {
        const body = overview(w, Date.now());
        return {
          ...body,
          vms: Array.from({ length: 12 }, (_, index) => ({ ...body.vms[1]!, vm_id: vmId(index) })),
          sessions: Array.from({ length: 11 }, (_, index) => ({
            ...body.sessions[1]!,
            session_id: sessionId(index),
            vm_id: vmId(0),
          })),
          workvms: Array.from({ length: 13 }, (_, index) => ({
            workvm_id: `wvm-${String(index).padStart(8, '0')}`,
            device_id: DEV,
            session_id: sessionId(0),
            task_id: TASK,
            wg_id: w.world.defaultWg,
            state: 'running',
            latest: null,
          })),
        };
      },
    });
    const asked = () => t.w.client.of('GET /v1/monitoring/overview').map((call) => call.target);
    const part = (rest: string) => `/v1/monitoring/overview?org=${t.w.org}&${rest}&limit=10`;
    await waitFor(() => expect(deviceRow(DEV)).toBeDefined());
    // the page alone reads nothing of the monitoring
    expect(asked()).toEqual([]);
    await cards();
    expect(new Set(asked())).toEqual(new Set([part(`part=device&device=${DEV}`)]));
    expect(within(device(DEV)).getByTestId('devices.item.vms-toggle')).toHaveTextContent('VMs of your workgroups (12)');
    fireEvent.click(within(device(DEV)).getByTestId('devices.item.vms-toggle'));
    expect(screen.getAllByTestId('monitoring.vm')).toHaveLength(10);
    await openSessions(vmId(0));
    expect(new Set(asked())).toEqual(new Set([part(`part=device&device=${DEV}`), part(`part=vm&vm=${vmId(0)}`)]));
    expect(screen.getAllByTestId('monitoring.session')).toHaveLength(10);
    expect(screen.getAllByTestId('monitoring.workvm')).toHaveLength(10);
    const links = screen.getAllByTestId('monitoring.all.link').map((node) => [node.dataset.total, node.textContent]);
    expect(links).toEqual([
      ['13', 'Show all 13'],
      ['11', 'Show all 11'],
      ['12', 'Show all 12'],
    ]);
    // a closed detail reads no more
    const before = asked().length;
    fireEvent.click(screen.getByTestId('devices.detail.dismiss'));
    expect(t.w.store.getState().monitoring.shown).toBeNull();
    expect(asked()).toHaveLength(before);
  });

  it('shows ten VMs on the page of the device and leads to the list page of all of them', async () => {
    const t = await setup({
      path: (w) => `${devicesPath(w)}/${w.others.dev1.id}`,
      body: (w) => {
        const body = overview(w, Date.now());
        const vms = Array.from({ length: 12 }, (_, index) => ({
          ...body.vms[1]!,
          vm_id: `vm-${String(index).padStart(8, '0')}`,
        }));
        return { ...body, vms, sessions: [] };
      },
    });
    // in sight without a click, below the card of the device
    await waitFor(() => expect(screen.getAllByTestId('monitoring.vm')).toHaveLength(10));
    expect(screen.getByTestId('devices.item')).toHaveAttribute('data-device', DEV);
    // the page reads the first ten alone
    expect(new Set(t.w.client.of('GET /v1/monitoring/overview').map((call) => call.target))).toEqual(
      new Set([`/v1/monitoring/overview?org=${t.w.org}&part=device&device=${DEV}&limit=10`]),
    );
    const link = screen.getByTestId('monitoring.all.link');
    expect(link).toHaveTextContent('Show all 12');
    expect(link).toHaveAttribute('href', `${devicesPath(t.w)}/${DEV}/vms`);
    fireEvent.click(link);
    expect(await screen.findByTestId('devices.vms.title')).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByTestId('monitoring.vm')).toHaveLength(12));
    expect(screen.getByTestId('devices.vms.back')).toHaveAttribute('href', `${devicesPath(t.w)}/${DEV}`);
  });

  it('says in the detail when its values could not be read', async () => {
    let fail: (part: string | null) => boolean = (part) => part === 'device';
    const t = await setup({ path: devicesPath });
    const answer = overview(t.w, t.now) as unknown as Listed;
    t.w.client.on('GET /v1/monitoring/overview', (_body, target) => {
      if (fail(new URL(target, 'https://hub.example').searchParams.get('part'))) throw new HubError('not_found', 404);
      return answerOf(answer, target);
    });
    await waitFor(() => expect(deviceRow(DEV)).toBeDefined());
    device(DEV);
    expect(await screen.findByTestId('monitoring.error')).toHaveTextContent('could not be loaded (not_found)');
    // the card stands with what the device list says; the VMs are unknown, not none
    expect(within(device(DEV)).queryByTestId('devices.item.vms-toggle')).toBeNull();
    fireEvent.click(screen.getByTestId('devices.detail.dismiss'));
    fail = (part) => part === 'vm';
    await cards();
    expect(screen.queryByTestId('monitoring.error')).toBeNull();
    fireEvent.click(within(device(DEV)).getByTestId('devices.item.vms-toggle'));
    fireEvent.click(within(vm('vm-00000001')).getByTestId('monitoring.vm.sessions-toggle'));
    expect(await screen.findByTestId('monitoring.error')).toHaveTextContent('could not be loaded (not_found)');
    expect(within(vm('vm-00000001')).getByTestId('monitoring.vm.sessions-toggle')).toHaveTextContent('Sessions (1)');
    expect(screen.queryByTestId('monitoring.vm.no-sessions')).toBeNull();
  });

  it('shows the verified task title and live rates', async () => {
    const t = await setup({ path: devicesPath });
    putEvents(t.w.store, t.w.world.defaultWg, [
      {
        org: t.w.org,
        scopeId: t.w.world.defaultWg,
        scopeSeq: 1,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { kind: 'task.meta', id: 'title-1', task: TASK },
        body: { title: 'Build it' },
      },
    ]);
    await cards();
    act(() =>
      frames.metrics(t.w.store, {
        samples: [
          {
            entity_kind: 'device',
            entity_id: DEV,
            // the hub's rates of the sample (bytes per second since the one before)
            sample: sample(t.now + 5000, { net_rx_rate: 1000, net_tx_rate: 500, reachable: true }),
          },
        ],
      }),
    );
    const first = within(device(DEV));
    expect(first.getByTestId('devices.item.network')).toHaveTextContent('Network: ↓ 1,000 B/s ↑ 500 B/s');
    expect(first.queryByTestId('devices.item.reachable')).toBeNull();
    expect(first.getByTestId('devices.item.uptime')).toHaveTextContent('Running for 1 h');
    fireEvent.click(within(device(DEV)).getByTestId('devices.item.vms-toggle'));
    await openSessions('vm-00000001');
    expect(within(session(S1)).getByTestId('monitoring.session.task')).toHaveTextContent('Build it');
    // a device label renames the card
    act(() => labelDevice(t.w.store, t.w.org, DEV, 'Rack 1'));
    expect(within(deviceRow(DEV)!).getByTestId('devices.item.name')).toHaveTextContent('Rack 1');
  });

  it('names a session by the key of its task on a cold start, after a late switch (WM-06)', async () => {
    const t = await setup({ path: devicesPath });
    const wg = t.w.world.defaultWg;
    setSwitch(t.w.store, false);
    putTasks(t.w.store, [
      taskRow(
        { org: t.w.org, wg, me: t.w.me },
        { task_id: TASK, number: 7, key: { topic_id: WORK_TOPIC, number: 12 } },
      ) as TaskRow,
    ]);
    // the names are not in the store: the page pulls them (the hub's answer stands for the opened names)
    t.w.client.on(`GET /v1/scopes/${t.w.org}/events`, (_body, target) => {
      if (decodeURIComponent(target).includes('topic.key')) putSealed(t.w.store, t.w.org, workNames(t.w.org));
      return { events: [], next_after: null, head: 0 };
    });
    putEvents(t.w.store, wg, [
      {
        org: t.w.org,
        scopeId: wg,
        scopeSeq: 1,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { kind: 'task.meta', id: 'title-1', task: TASK },
        body: { title: 'Build it' },
      },
    ]);
    await cards();
    fireEvent.click(within(device(DEV)).getByTestId('devices.item.vms-toggle'));
    await openSessions('vm-00000001');
    const task = () => within(session(S1)).getByTestId('monitoring.session.task');
    expect(task()).toHaveTextContent(/^Build it$/);
    act(() => setSwitch(t.w.store, true));
    await waitFor(() => expect(task()).toHaveTextContent(/^SEC-12 Build it$/));
  });

  it('reads the row of a session task the store does not hold once and names it by its key (WM-06)', async () => {
    const t = await setup({ path: devicesPath });
    const wg = t.w.world.defaultWg;
    setSwitch(t.w.store, true);
    // no row of the task in the store: the page has it read
    t.w.client.on(`GET /v1/tasks/${TASK}`, () => ({
      task: taskRow(
        { org: t.w.org, wg, me: t.w.me },
        { task_id: TASK, number: 7, key: { topic_id: WORK_TOPIC, number: 12 } },
      ),
      sessions: [],
    }));
    t.w.client.on(`GET /v1/scopes/${t.w.org}/events`, (_body, target) => {
      if (decodeURIComponent(target).includes('topic.key')) putSealed(t.w.store, t.w.org, workNames(t.w.org));
      return { events: [], next_after: null, head: 0 };
    });
    putEvents(t.w.store, wg, [
      {
        org: t.w.org,
        scopeId: wg,
        scopeSeq: 1,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { kind: 'task.meta', id: 'title-1', task: TASK },
        body: { title: 'Build it' },
      },
    ]);
    expect(t.w.store.getState().tasks.tasks[TASK]).toBeUndefined();
    await cards();
    fireEvent.click(within(device(DEV)).getByTestId('devices.item.vms-toggle'));
    await openSessions('vm-00000001');
    await waitFor(() =>
      expect(within(session(S1)).getByTestId('monitoring.session.task')).toHaveTextContent(/^SEC-12 Build it$/),
    );
    expect(t.w.client.of(`GET /v1/tasks/${TASK}`)).toHaveLength(1);
  });

  it('reads the overview again for unknown entities and on the poll', async () => {
    const intervals = vi.spyOn(globalThis, 'setInterval');
    const t = await setup();
    await screen.findByTestId('monitoring.capacity-warning');
    const calls = () => t.w.client.of('GET /v1/monitoring/overview').length;
    expect(calls()).toBe(1);
    // the reload waits for RELOAD_MS after the last read
    t.w.hub.now += RELOAD_MS - 50;
    act(() =>
      frames.metrics(t.w.store, {
        samples: [{ entity_kind: 'vm', entity_id: 'vm-0000000f', sample: sample(t.now) }],
      }),
    );
    await waitFor(() => expect(calls()).toBe(2));
    const poll = intervals.mock.calls.find((call) => call[1] === POLL_MS)![0] as () => void;
    await act(async () => poll());
    await waitFor(() => expect(calls()).toBe(3));
  });

  it('shows the load, error and empty states and releases the live view', async () => {
    let answer: () => unknown = () => new Promise(() => undefined);
    const t = await setup({ body: () => answer() });
    expect(screen.getByTestId('monitoring.loading')).toBeInTheDocument();
    answer = () => {
      throw new HubError('not_found', 404);
    };
    await act(async () => {
      t.router.navigate(`/o/${t.w.org}/elsewhere`);
    });
    expect(t.release).toHaveBeenCalled();
    await act(async () => {
      t.router.navigate(`/o/${t.w.org}/monitoring`);
    });
    expect(await screen.findByTestId('monitoring.error')).toHaveTextContent('could not be loaded (not_found)');
    answer = () => ({
      devices: [],
      vms: [],
      sessions: [],
      summary: { capacity_low: 0, memory_alarms: 0, unassigned: 0 },
    });
    await act(async () => {
      t.router.navigate('/elsewhere');
    });
    await act(async () => {
      t.router.navigate(`/o/${t.w.org}/monitoring`);
    });
    expect(await screen.findByTestId('monitoring.calm')).toBeInTheDocument();
    // nothing unassigned: no link, and the subpage says so
    expect(screen.queryByTestId('monitoring.unassigned.link')).toBeNull();
    await act(async () => {
      t.router.navigate(unassignedPath(t.w));
    });
    expect(await screen.findByTestId('monitoring.unassigned.empty')).toHaveTextContent(
      'No unassigned sessions or VMs right now.',
    );
  });

  it('shows the load and error states on the subpage as well', async () => {
    let answer: () => unknown = () => new Promise(() => undefined);
    const t = await setup({ body: () => answer(), path: unassignedPath });
    expect(screen.getByTestId('monitoring.loading')).toBeInTheDocument();
    answer = () => {
      throw new HubError('not_found', 404);
    };
    await act(async () => {
      t.router.navigate('/elsewhere');
    });
    await act(async () => {
      t.router.navigate(unassignedPath(t.w));
    });
    expect(await screen.findByTestId('monitoring.error')).toHaveTextContent('could not be loaded (not_found)');
    expect(screen.getByTestId('monitoring.unassigned.title')).toBeInTheDocument();
    answer = () => overview(t.w, Date.now());
    await act(async () => {
      fireEvent.click(screen.getByTestId('monitoring.error.retry'));
    });
    await waitFor(() => expect(screen.queryByTestId('monitoring.error')).toBeNull());
  });

  it('says when the hub cut the sessions of the listed VMs', async () => {
    const body = (w: OrgWorld) => ({ ...overview(w, Date.now()), truncated: true });
    await setup({ body, path: unassignedPath });
    expect(await screen.findByTestId('monitoring.unassigned.truncated')).toHaveTextContent(
      'Not every session of these VMs is shown.',
    );
  });

  it('lists a session without a VM even when every VM has its device', async () => {
    const t = await setup({
      body: (w) => {
        const body = overview(w, Date.now());
        return {
          ...body,
          vms: body.vms.slice(0, 1),
          sessions: body.sessions.slice(2),
          summary: { ...body.summary, unassigned: 1 },
        };
      },
    });
    expect(await screen.findByTestId('monitoring.unassigned.link')).toHaveTextContent('Not assigned (1)');
    expect(screen.queryByTestId('monitoring.session')).toBeNull();
    await act(async () => {
      t.router.navigate(unassignedPath(t.w));
    });
    await screen.findAllByTestId('monitoring.session');
    expect(screen.getAllByTestId('monitoring.session')).toHaveLength(1);
    expect(session(S3)).toBeDefined();
    expect(screen.queryByTestId('monitoring.vm')).toBeNull();
  });

  it('works before the org log is verified', async () => {
    await setup({ path: () => '/o/unknown-org/monitoring' });
    expect(await screen.findByTestId('monitoring.capacity-warning')).toHaveTextContent('Capacity low on 1 device(s)');
  });
});

describe('the measured values of a device card as a collapsible section (06-web.md section 12.3c)', () => {
  it('stay closed on a calm host whose VM alone raised a memory alarm (08-monitoring.md section 1.2)', async () => {
    const storage = new Map<string, string>();
    const prefs = new Prefs({
      getItem: (key) => storage.get(key) ?? null,
      setItem: (key, value) => void storage.set(key, value),
      removeItem: (key) => void storage.delete(key),
    });
    await setup({
      path: devicesPath,
      body: (w) => {
        const body = overview(w, Date.now());
        return {
          ...body,
          summary: { ...body.summary, memory_alarms: 1, capacity_low: 0 },
          // the host itself is calm: reachable, its capacity not low
          devices: body.devices.map((item) => ({
            ...item,
            capacity_low: false,
            capacity_reasons: [],
            latest: { ...sample(Date.now()), reachable: true },
            stale: false,
          })),
          vms: body.vms.map((item) =>
            item.vm_id === 'vm-00000001'
              ? {
                  ...item,
                  latest: {
                    ...sample(Date.now()),
                    guest_mem_total_bytes: 8 * GIB,
                    guest_mem_available_bytes: 256 * 2 ** 20,
                    guest_mem_available_share: 0.03,
                    mem_reserve_bytes: 820 * 2 ** 20,
                    swap_total_bytes: 0,
                    mem_psi_some_avg10: 30,
                    mem_psi_some_avg60: 20,
                    mem_psi_full_avg10: 5,
                    mem_psi_full_avg60: 4,
                    oom_kills: 3,
                    mem_state: 'full',
                    mem_alarms: ['reserve', 'pressure', 'oom'],
                  },
                  stale: false,
                }
              : item,
          ),
        };
      },
      locks: prefsCollapseLocks(prefs, 'user-test'),
    });
    await cards();
    const values = within(device(DEV)).getByTestId('devices.item.values');
    expect(values).not.toHaveAttribute('data-attention', 'true');
    expect(values).toHaveAttribute('data-open', 'false');
    expect(within(device(DEV)).queryByTestId('devices.item.capacity-low')).toBeNull();
  });

  it('are closed on a calm card, open on a card with a warning, and keep their lock across a reload', async () => {
    const storage = new Map<string, string>();
    const page = () =>
      new Prefs({
        getItem: (key) => storage.get(key) ?? null,
        setItem: (key, value) => void storage.set(key, value),
        removeItem: (key) => void storage.delete(key),
      });
    const values = (id: string) => within(device(id)).getByTestId('devices.item.values');
    const first = await setup({
      path: devicesPath,
      hub: (w) => [
        hubRow(w.others.dev1.id, { capacity_low: true, capacity_reasons: ['memory'] }),
        hubRow(w.others.dev2.id, { online: false }),
      ],
      locks: prefsCollapseLocks(page(), 'user-test'),
    });
    await cards();
    // the card with the capacity-low badge opens its values by itself, the calm card keeps them closed; the name, the
    // states, the drill-downs and the controls stand on both
    await waitFor(() => expect(values(DEV)).toHaveAttribute('data-open', 'true'));
    expect(values(DEV)).toHaveAttribute('data-attention', 'true');
    expect(within(device(DEV)).getByTestId('devices.item.memory')).toBeVisible();
    expect(values(DEV2)).toHaveAttribute('data-open', 'false');
    expect(within(device(DEV2)).queryByTestId('devices.item.facts')).toBeNull();
    expect(within(deviceRow(DEV2)!).getByTestId('devices.item.name')).toBeVisible();
    await cards(DEV2);
    expect(within(device(DEV2)).getByTestId('devices.item.vms-toggle')).toBeVisible();
    // opened by hand, then locked open
    fireEvent.click(within(device(DEV2)).getByTestId('devices.item.values.toggle'));
    expect(within(device(DEV2)).getByTestId('devices.item.facts')).toBeVisible();
    fireEvent.click(within(device(DEV2)).getByTestId('devices.item.values.lock'));
    expect(prefsCollapseLocks(page(), 'user-test').pin(deviceSection(first.w.others.dev2.id, 'card.values'))).toBe(
      'open',
    );
    cleanup();
    // a reload: new preferences over the same storage; the lock holds, the other card is not locked
    mount(
      first.w,
      [{ path: '/o/:org/devices', element: <DevicesScreen /> }],
      devicesPath(first.w),
      { watchMonitoring: vi.fn(() => () => undefined) },
      'en',
      prefsCollapseLocks(page(), 'user-test'),
    );
    await cards();
    expect(values(DEV2)).toHaveAttribute('data-open', 'true');
    expect(within(device(DEV2)).getByTestId('devices.item.values.lock')).toHaveAttribute('aria-pressed', 'true');
    expect(within(device(DEV)).getByTestId('devices.item.values.lock')).toHaveAttribute('aria-pressed', 'false');
  });
});

describe('chart panel', () => {
  it('switches ranges, shows sparklines and the data table, failed and loading series', async () => {
    const t = await setup({ path: devicesPath });
    let failMemory = true;
    // the hub answers the window of the range it was asked for (`agent_hub.monitoring.read.RANGES`)
    const windows: Record<string, { step: number; rollup: boolean }> = {
      '15m': { step: 15, rollup: false },
      '1h': { step: 15, rollup: false },
      '30d': { step: 7200, rollup: true },
      '90d': { step: 21_600, rollup: true },
    };
    t.w.client.on('GET /v1/monitoring/series', (_body, target) => {
      const query = new URL(target, 'https://hub.example').searchParams;
      const metric = query.get('metric');
      const range = query.get('range');
      // a further metric of a chart comes with the window the hub answered for the first one
      const step = Number(query.get('step'));
      const window =
        range === null
          ? { from: query.get('from')!, to: query.get('to')!, step, rollup: step >= 300 }
          : { from: iso(t.now - 3_600_000), to: iso(t.now), ...windows[range]! };
      if (metric === 'mem_used_bytes' && failMemory) throw new HubError('request_invalid', 400);
      if (metric === 'disk_used_bytes') return new Promise(() => undefined);
      if (metric === 'net_rx_rate' || metric === 'net_tx_rate') return { points: [], ...window };
      return {
        points: [
          [iso(t.now - 15_000), 1.5],
          [iso(t.now), null],
        ],
        ...window,
      };
    });
    await cards();
    const first = within(device(DEV));
    fireEvent.click(first.getAllByTestId('monitoring.device.charts-toggle')[0]!);
    const charts = await first.findByTestId('monitoring.charts');
    // the panel takes its own line and may be narrower than the range switch, so no chart runs past the row (ADR-3757)
    expect(charts.parentElement).toHaveClass('min-w-0', 'basis-full');
    const panel = within(charts);
    // what the hub read for the range, once its first chart is loaded
    expect(await panel.findByTestId('monitoring.range.source')).toHaveTextContent('Raw samples, one point per 15 s');
    const cpu = await waitFor(() => panel.getAllByTestId('monitoring.chart').find((n) => n.dataset.chart === 'cpu')!);
    expect(within(cpu).getByTestId('monitoring.chart.names')).toHaveTextContent('CPU: 1.50 cores');
    fireEvent.click(within(cpu).getByTestId('monitoring.chart.table-toggle'));
    const rows = within(cpu).getAllByTestId('monitoring.chart.table.row');
    expect(rows[0]).toHaveTextContent('–');
    expect(rows[1]).toHaveTextContent('1.50 cores');
    expect(panel.getByTestId('monitoring.chart.error')).toHaveTextContent(
      'Memory: the series could not be loaded (request_invalid).',
    );
    expect(panel.getByText('Loading chart…')).toBeInTheDocument();
    const network = panel.getAllByTestId('monitoring.chart').find((n) => n.dataset.chart === 'network')!;
    expect(within(network).getByTestId('monitoring.chart.empty')).toBeInTheDocument();
    failMemory = false;
    // arrow keys move the choice (wrapping) and the focus; other keys do nothing
    const group = panel.getByRole('radiogroup');
    fireEvent.keyDown(group, { key: 'Enter' });
    expect(panel.getByTestId('monitoring.range.1h')).toHaveAttribute('aria-checked', 'true');
    expect(panel.getByTestId('monitoring.range.1h')).toHaveAttribute('tabindex', '0');
    fireEvent.keyDown(group, { key: 'ArrowLeft' });
    fireEvent.keyDown(group, { key: 'ArrowUp' });
    expect(panel.getByTestId('monitoring.range.90d')).toHaveAttribute('aria-checked', 'true');
    expect(document.activeElement).toBe(panel.getByTestId('monitoring.range.90d'));
    fireEvent.keyDown(group, { key: 'ArrowRight' });
    fireEvent.keyDown(group, { key: 'ArrowDown' });
    expect(panel.getByTestId('monitoring.range.1h')).toHaveAttribute('aria-checked', 'true');
    fireEvent.click(panel.getByTestId('monitoring.range.30d'));
    expect(panel.getByTestId('monitoring.range.30d')).toHaveAttribute('aria-checked', 'true');
    await waitFor(() =>
      expect(panel.getByTestId('monitoring.range.source')).toHaveTextContent('5-minute averages, one point per 2 h'),
    );
    await waitFor(() => expect(panel.queryByTestId('monitoring.chart.error')).toBeNull());
    // the client asks for the first metric of a chart by range (the hub chooses the window), a further metric with the
    // window the hub answered for the first one, so both have the same buckets
    const asked = t.w.client.of('GET /v1/monitoring/series').map((call) => {
      const query = new URL(call.target, 'https://hub.example').searchParams;
      return [query.get('metric'), query.get('range'), query.get('from'), query.get('step')];
    });
    const byRange = asked.filter(([, range]) => range !== null);
    const byWindow = asked.filter(([, range]) => range === null);
    // the arrow keys passed 15 min and 90 days on their way: each asked once while it was shown
    expect(new Set(byRange.map(([, range]) => range))).toEqual(new Set(['1h', '15m', '90d', '30d']));
    expect(byRange.every(([, , from, step]) => from === null && step === null)).toBe(true);
    expect(new Set(byRange.map(([metric]) => metric))).toEqual(
      new Set(['cpu_ratio', 'mem_used_bytes', 'disk_used_bytes', 'net_rx_rate']),
    );
    // memory failed or was not read yet, disk never answered: their second metric waits; the network's second metric
    // came with the hub's window of its first
    expect(byWindow).toContainEqual(['net_tx_rate', null, iso(t.now - 3_600_000), '7200']);
    expect(new Set(byWindow.map(([metric]) => metric))).toEqual(new Set(['net_tx_rate', 'mem_limit_bytes']));
    fireEvent.click(first.getAllByTestId('monitoring.device.charts-toggle')[0]!);
    expect(first.queryByTestId('monitoring.charts')).toBeNull();
    expect(Object.keys(t.w.store.getState().monitoring.series).filter((key) => key.includes(DEV))).toEqual([]);
  });

  it('names the disk chart of a session "Workspace" (on the subpage of the unassigned entries)', async () => {
    const t = await setup({ path: unassignedPath });
    t.w.client.on('GET /v1/monitoring/series', () => ({
      points: [[iso(t.now), 3 * GIB]],
      from: iso(t.now - 3_600_000),
      to: iso(t.now),
      step: 15,
      rollup: false,
    }));
    await waitFor(() => expect(session(S3)).toBeDefined());
    const s3 = within(session(S3));
    fireEvent.click(s3.getByTestId('monitoring.session.charts-toggle'));
    // the disk chart once both its series are loaded (the second with the window of the first)
    const disk = await waitFor(() => {
      const found = s3.queryAllByTestId('monitoring.chart').find((n) => n.dataset.chart === 'disk');
      expect(found).toBeDefined();
      return found!;
    });
    expect(within(disk).getByRole('heading')).toHaveTextContent('Workspace');
    expect(within(disk).getByTestId('monitoring.chart.names')).toHaveTextContent('Used: 3.0 GiB');
  });
});

/** A class of a horizontal margin or padding, with or without a variant (ADR-3757 point 6.8); `-0` is none. */
const HORIZONTAL = /(^|\s)([\w[\]&>*-]+:)*-?(m|mx|ml|mr|ms|me|p|px|pl|pr|ps|pe|space-x)-(?!0(\s|$))\S+/;

describe('charts of the tree rows (ADR-3757)', () => {
  it('opens the charts of a VM, a session and a work VM (levels 1 to 3) without a margin or padding around them', async () => {
    const t = await setup({
      path: devicesPath,
      body: (w) => ({
        ...overview(w, Date.now()),
        workvms: [
          {
            workvm_id: 'wvm-0000000a',
            device_id: DEV,
            session_id: S1,
            task_id: TASK,
            wg_id: w.world.defaultWg,
            state: 'running',
            latest: sample(Date.now(), { uptime_seconds: 90 }),
            stale: false,
          },
        ],
      }),
    });
    t.w.client.on('GET /v1/monitoring/series', () => ({
      points: [],
      from: iso(Date.now() - 3_600_000),
      to: iso(Date.now()),
      step: 15,
      rollup: false,
    }));
    await cards();
    fireEvent.click(within(device(DEV)).getByTestId('devices.item.vms-toggle'));
    fireEvent.click(within(vm('vm-00000001')).getByTestId('monitoring.vm.sessions-toggle'));
    const rows = [
      { row: () => vm('vm-00000001'), kind: 'vm', level: '1' },
      { row: () => session(S1), kind: 'session', level: '2' },
      { row: () => screen.getByTestId('monitoring.workvm'), kind: 'workvm', level: '3' },
    ];
    const page = screen.getByTestId('devices.screen');
    for (const { row, kind, level } of rows) {
      const item = within(row());
      // the level stands on the row's head: its indentation and the left border of its kind
      expect(item.getByTestId('monitoring.row.head')).toHaveAttribute('data-level', level);
      fireEvent.click(item.getByTestId(`monitoring.${kind}.charts-toggle`));
      const charts = await within(row()).findByTestId('monitoring.charts');
      expect(within(row()).getByTestId('monitoring.row.head')).not.toContainElement(charts);
      // from the charts up to their row (the row included) no element has a horizontal margin or padding, and up to
      // the page none has a horizontal margin; the own padding of the device card around the tree is allowed
      // (ADR-3757 point 3)
      const between: string[] = [];
      const own = row();
      for (let node = charts.parentElement; node !== null && node !== page; node = node.parentElement) {
        const classes = node.getAttribute('class') ?? '';
        const inRow = own.contains(node);
        const margin = /(^|\s)([\w[\]&>*-]+:)*(m|mx|ml|mr|ms|me|space-x)-(?!0(\s|$)|auto(\s|$))\S+/.test(classes);
        if ((inRow && HORIZONTAL.test(classes)) || margin) between.push(classes);
      }
      expect(between, kind).toEqual([]);
    }
  });
});

describe('work VMs (KOR-29)', () => {
  it('shows the work VMs of a session below it, with resources, runtime, freshness and charts', async () => {
    const t = await setup({
      path: devicesPath,
      body: (w) => {
        const body = overview(w, Date.now());
        const of = (id: string, extra: Record<string, unknown>) => ({
          workvm_id: id,
          device_id: DEV,
          session_id: S1,
          task_id: TASK,
          wg_id: w.world.defaultWg,
          state: 'running',
          latest: sample(Date.now(), { uptime_seconds: 90 }),
          stale: false,
          ...extra,
        });
        return {
          ...body,
          workvms: [of('wvm-0000000a', {}), of('wvm-0000000b', { latest: null, stale: true, state: 'deleted' })],
        };
      },
    });
    const kinds: (string | null)[] = [];
    t.w.client.on('GET /v1/monitoring/series', (_body, target) => {
      kinds.push(new URL(target, 'https://hub.example').searchParams.get('entity_kind'));
      return { points: [], from: iso(Date.now() - 3_600_000), to: iso(Date.now()), step: 15, rollup: false };
    });
    await cards();
    fireEvent.click(within(device(DEV)).getByTestId('devices.item.vms-toggle'));
    await openSessions('vm-00000001');
    // the work VM rows follow their session's row in the flat list
    expect(within(session(S1)).getByTestId('monitoring.session.workvms')).toHaveTextContent('Work VMs (2)');
    const items = screen.getAllByTestId('monitoring.workvm');
    expect(items.map((node) => node.dataset.workvm)).toEqual(['wvm-0000000a', 'wvm-0000000b']);
    expect(items.map((node) => node.dataset.session)).toEqual([S1, S1]);
    expect(session(S1).nextElementSibling).toBe(items[0]);
    expect(items[0]!.nextElementSibling).toBe(items[1]);
    // the level is the indentation of the row's head, never of the row around its charts (ADR-3757 point 6.8)
    expect(within(items[0]!).getByTestId('monitoring.row.head')).toHaveClass('ml-12');
    expect(items[0]!.className).not.toMatch(/(^|\s)(ml|pl)-/);
    const first = within(items[0]!);
    expect(first.getByTestId('monitoring.workvm.name')).toHaveTextContent('Work VMID: wvm-0000000a');
    expect(first.getByTestId('monitoring.workvm.state')).toHaveTextContent('running');
    expect(first.getByTestId('monitoring.workvm.uptime')).toHaveTextContent('1 min');
    expect(first.getByTestId('monitoring.workvm.memory')).toHaveTextContent('2.0 GiB / 8.0 GiB (25%)');
    expect(items[0]).toHaveAttribute('data-stale', 'false');
    expect(items[1]).toHaveAttribute('data-stale', 'true');
    expect(items[1]).toHaveClass('text-gray-600');
    expect(within(items[1]!).getByTestId('monitoring.workvm.age')).toHaveTextContent('No data');
    expect(within(items[1]!).getByTestId('monitoring.workvm.uptime')).toHaveTextContent('–');
    fireEvent.click(first.getByTestId('monitoring.workvm.charts-toggle'));
    expect(first.getByTestId('monitoring.workvm.charts-toggle')).toHaveAttribute('aria-expanded', 'true');
    await waitFor(() => expect(kinds).toContain('workvm'));
    fireEvent.click(first.getByTestId('monitoring.workvm.charts-toggle'));
    expect(first.getByTestId('monitoring.workvm.charts-toggle')).toHaveAttribute('aria-expanded', 'false');
    // S2 has no VM: it is listed on the subpage of the unassigned entries, not here
    expect(session(S2)).toBeUndefined();
    // closing the VM drops the session and its work VM rows
    fireEvent.click(within(vm('vm-00000001')).getByTestId('monitoring.vm.sessions-toggle'));
    expect(screen.queryByTestId('monitoring.workvm')).toBeNull();
  });

  it('shows the memory inside a VM and a work VM with its light, the host value only as an extra', async () => {
    // 08-monitoring.md section 1.1: a workgroup VM at the limit (below its reserve, a process ended, swap set up) and
    // a work VM with enough reserve on a kernel without PSI and an older guest (no OOM counter, swap unknown)
    const inside = (extra: Record<string, unknown>) => ({
      guest_mem_total_bytes: 8 * GIB,
      guest_mem_available_bytes: 4 * GIB,
      mem_reserve_bytes: 820 * 2 ** 20,
      swap_total_bytes: null,
      mem_psi_some_avg10: null,
      mem_psi_some_avg60: null,
      mem_psi_full_avg10: null,
      mem_psi_full_avg60: null,
      oom_kills: null,
      mem_state: 'ok',
      mem_alarms: [],
      guest_mem_available_share: 0.5, // the hub's share of 4 of 8 GiB
      ...extra,
    });
    const t = await setup({
      body: (w) => {
        const body = overview(w, Date.now());
        const full = inside({
          guest_mem_available_bytes: 512 * 2 ** 20,
          guest_mem_available_share: 0.0625,
          swap_total_bytes: 2 * GIB,
          mem_psi_some_avg10: 3.5,
          mem_psi_some_avg60: 1.25,
          mem_psi_full_avg10: 0.5,
          mem_psi_full_avg60: 0.25,
          oom_kills: 2,
          mem_state: 'full',
          mem_alarms: ['reserve', 'pressure', 'oom'],
        });
        return {
          ...body,
          // the hub counts the VM whose fresh memory sample raised an alarm
          summary: { ...body.summary, memory_alarms: 1 },
          vms: body.vms.map((item) =>
            item.vm_id === 'vm-00000001' ? { ...item, latest: { ...sample(Date.now()), ...full }, stale: false } : item,
          ),
          workvms: [
            {
              workvm_id: 'wvm-0000000a',
              device_id: DEV,
              session_id: S1,
              task_id: TASK,
              wg_id: w.world.defaultWg,
              state: 'running',
              latest: { ...sample(Date.now()), ...inside({}) },
              stale: false,
            },
          ],
        };
      },
    });
    // the monitoring page names the alarmed VMs; their device's card opens to them
    expect(await screen.findByTestId('monitoring.memory-warning')).toHaveTextContent(/^1 VM\(s\) need attention/);
    await act(async () => {
      t.router.navigate(devicesPath(t.w));
    });
    await cards();
    // a calm host with an alarming guest (08-monitoring.md section 1.2): the card's own values gain no attention, its
    // values name their source, and the host's pressure and swap read "not measured", never the guest's 1.25 % or swap
    const card = within(device(DEV));
    expect(card.queryByTestId('devices.item.capacity-low')).toBeNull();
    expect(infoTexts('devices.item.values.info', device(DEV))[0]).toBe(
      'Measured on the physical device by its runner. The VMs below have their own values.',
    );
    expect(card.getByTestId('devices.item.pressure')).toHaveTextContent(/^macOS memory pressure: not measured$/);
    expect(card.getByTestId('devices.item.swap')).toHaveTextContent(/^Swap of the host: not measured$/);
    expect(card.getByTestId('devices.item.not-measured')).not.toHaveTextContent(/%|GiB/);
    fireEvent.click(within(device(DEV)).getByTestId('devices.item.vms-toggle'));
    const vm1 = within(vm('vm-00000001'));
    const badge = vm1.getByTestId('monitoring.vm.memory-state');
    expect(badge).toHaveAttribute('data-state', 'full');
    expect(badge).toHaveAttribute('data-alarms', 'reserve,pressure,oom');
    expect(badge).toHaveAttribute('role', 'status');
    expect(badge).toHaveTextContent(
      'Memory at the limit: below the reserve, memory pressure, process ended for lack of memory',
    );
    expect(vm1.getByTestId('monitoring.vm.memory.inside')).toHaveTextContent('512 MiB of 8.0 GiB (6.3%)');
    expect(vm1.getByTestId('monitoring.vm.memory.reserve')).toHaveTextContent('820 MiB always stay free');
    expect(vm1.getByTestId('monitoring.vm.memory.pressure')).toHaveTextContent('some 1.25 % · full 0.25 %');
    expect(vm1.getByTestId('monitoring.vm.memory.oom')).toHaveTextContent('2');
    expect(vm1.getByTestId('monitoring.vm.memory.swap')).toHaveTextContent('2.0 GiB');
    // the host value stays, labelled as the VM process on the host
    expect(vm1.getByText('Host (VM process)')).toBeInTheDocument();
    expect(vm1.getByTestId('monitoring.vm.memory')).toHaveTextContent('2.0 GiB / 8.0 GiB (25%)');
    // a VM without the values inside says so and keeps the plain memory label
    const pool = within(vm('vm-00000002'));
    expect(pool.queryByTestId('monitoring.vm.memory-state')).toBeNull();
    expect(pool.getByTestId('monitoring.vm.memory.inside')).toHaveTextContent('Memory in the VM not measured');
    expect(pool.queryByText('Host (VM process)')).toBeNull();

    fireEvent.click(vm1.getByTestId('monitoring.vm.sessions-toggle'));
    const work = within(await screen.findByTestId('monitoring.workvm'));
    const light = work.getByTestId('monitoring.workvm.memory-state');
    expect(light).toHaveAttribute('data-state', 'ok');
    expect(light).not.toHaveAttribute('role');
    expect(light).toHaveTextContent('Enough reserve');
    expect(work.getByTestId('monitoring.workvm.memory.inside')).toHaveTextContent('4.0 GiB of 8.0 GiB (50%)');
    expect(work.getByTestId('monitoring.workvm.memory.pressure')).toHaveTextContent('not measured');
    expect(work.getByTestId('monitoring.workvm.memory.oom')).toHaveTextContent('not measured');
    expect(work.getByTestId('monitoring.workvm.memory.swap')).toHaveTextContent('unknown');
  });
});

describe('CPU health of VMs and work VMs', () => {
  it('shows the CPU state, the busy shares, the CPU pressure and the load, and the CPU charts', async () => {
    // the device cards with their VMs and work VMs are on the page "Devices" (ADR-760)
    const t = await setup({
      path: devicesPath,
      body: (w) => {
        const body = overview(w, Date.now());
        const of = (id: string, extra: Record<string, unknown>) => ({
          workvm_id: id,
          device_id: DEV,
          session_id: S1,
          task_id: TASK,
          wg_id: w.world.defaultWg,
          state: 'running',
          latest: sample(Date.now(), { cpu_probe: 'unavailable' }),
          stale: false,
          cpu_state: null,
          ...extra,
        });
        const measured = { cpu_busy_ratio: 0.7, cpu_psi_some_avg10: 25.5, load1: 3.25, cpu_probe: 'ok' as const };
        return {
          ...body,
          vms: [
            { ...body.vms[0], latest: sample(Date.now(), measured), stale: false, cpu_state: 'full' },
            { ...body.vms[1], cpu_state: null },
            body.vms[2],
          ],
          workvms: [
            of('wvm-0000000a', {}),
            of('wvm-0000000b', {
              latest: sample(Date.now(), { ...measured, cpu_job_busy_ratio: 0.9333, cpu_psi_some_avg10: 1 }),
              cpu_state: 'tight',
            }),
          ],
        };
      },
    });
    const metrics: (string | null)[] = [];
    t.w.client.on('GET /v1/monitoring/series', (_body, target) => {
      const metric = new URL(target, 'https://hub.example').searchParams.get('metric');
      metrics.push(metric);
      // the hub's window of the range (`from`, `to`, `step`, `rollup`)
      const window = { from: iso(t.now - 3_600_000), to: iso(t.now), step: 15, rollup: false };
      if (metric === 'cpu_psi_some_avg10') return { points: [[iso(t.now), 25]], ...window };
      if (metric === 'cpu_busy_ratio') return { points: [[iso(t.now), 0.5]], ...window };
      if (metric === 'guest_mem_available_bytes') return { points: [[iso(t.now), 2 * 2 ** 30]], ...window };
      return { points: [], ...window };
    });
    await cards();
    fireEvent.click(within(device(DEV)).getByTestId('devices.item.vms-toggle'));
    const first = within(vm('vm-00000001'));
    const badge = first.getByTestId('monitoring.vm.cpu-state');
    expect(badge).toHaveAttribute('data-level', 'full');
    expect(badge).toHaveTextContent('CPU: full');
    // a workgroup VM's busy time stands once, in its "CPU" cell; beside it the CPU pressure and the load
    expect(first.queryByTestId('monitoring.vm.cpu-health')).toBeNull();
    // the CPU pressure in #385's format of the memory pressure on the same row
    expect(first.getByTestId('monitoring.vm.cpu-wait')).toHaveTextContent('25.5 %');
    expect(first.getByTestId('monitoring.vm.load')).toHaveTextContent('3.25');
    // no state, no sample (and an older hub): neither badge nor values
    const pool = within(vm('vm-00000002'));
    expect(pool.queryByTestId('monitoring.vm.cpu-state')).toBeNull();
    expect(pool.queryByTestId('monitoring.vm.cpu-wait')).toBeNull();
    // the CPU charts of the VM: the CPU pressure in percent and the load; its busy time is its "CPU" chart, once
    fireEvent.click(first.getByTestId('monitoring.vm.charts-toggle'));
    const panel = within(await first.findByTestId('monitoring.charts'));
    const chart = (id: string) => panel.getAllByTestId('monitoring.chart').find((node) => node.dataset.chart === id);
    await waitFor(() =>
      expect(panel.getAllByTestId('monitoring.chart').map((node) => node.dataset.chart)).toEqual([
        'cpu',
        'memory',
        'disk',
        'network',
        'inside',
        'wait',
        'load',
      ]),
    );
    // the memory inside the VM over time (available against total), beside the host's footprint in "memory"
    expect(within(chart('inside')!).getByRole('heading')).toHaveTextContent('Memory in the VM');
    // MemAvailable in #385's words, as on the row and in a job's timeline
    expect(await within(chart('inside')!).findByTestId('monitoring.chart.names')).toHaveTextContent(
      /^Available in the VM: 2\.0 GiB · Total: no data$/,
    );
    expect(metrics).toEqual(expect.arrayContaining(['guest_mem_available_bytes', 'guest_mem_total_bytes']));
    expect(within(chart('wait')!).getByRole('heading')).toHaveTextContent('CPU pressure');
    expect(within(chart('wait')!).getByTestId('monitoring.chart.names')).toHaveTextContent('Waiting (10 s): 25 %');
    expect(metrics).toEqual(expect.arrayContaining(['cpu_ratio', 'cpu_psi_some_avg10', 'load1']));
    expect(metrics).not.toContain('cpu_busy_ratio');
    expect(metrics).not.toContain('cpu_job_busy_ratio');
    expect(metrics).not.toContain('cpu_psi_some_total_usec');
    // the work VMs (below the session the hub names under the VM): a probe that did not answer, a measured one with the
    // busy share of its job limit
    await openSessions('vm-00000001');
    const [silent, busy] = screen.getAllByTestId('monitoring.workvm').map((node) => within(node));
    expect(silent!.getByTestId('monitoring.workvm.cpu-health')).toHaveTextContent('not measured');
    expect(silent!.queryByTestId('monitoring.workvm.cpu-state')).toBeNull();
    expect(busy!.getByTestId('monitoring.workvm.cpu-state')).toHaveTextContent('CPU: tight');
    expect(busy!.getByTestId('monitoring.workvm.cpu-health')).toHaveTextContent('70%');
    expect(busy!.getByTestId('monitoring.workvm.job-busy')).toHaveTextContent('93.3%');
    expect(busy!.getByTestId('monitoring.workvm.cpu-wait')).toHaveTextContent('1 %');
  });
});

describe('monitoring tree volume', () => {
  const many = (count: number, unassigned = count) => ({
    devices: [],
    vms: [],
    sessions: Array.from({ length: count }, (_, index) => ({
      session_id: `01930000-0000-7000-8000-${String(index).padStart(12, '0')}`,
      task_id: TASK,
      wg_id: 'other',
      state: 'idle',
      vm_id: null,
      latest: null,
      usage: null,
      context_share: null,
    })),
    summary: { capacity_low: 0, memory_alarms: 0, unassigned },
  });
  /** More entries than one page of the hub (100). */
  const LARGE = 130;

  it('shows the hub’s number of unassigned entries on the monitoring page without rendering them', async () => {
    // the hub counts them before its session cap: more than the overview lists
    await setup({ body: () => many(LARGE, 4812) });
    expect(await screen.findByTestId('monitoring.unassigned.link')).toHaveTextContent('Not assigned (4812)');
    expect(screen.getByTestId('monitoring.calm')).toBeInTheDocument();
    expect(screen.queryByTestId('monitoring.session')).toBeNull();
  });

  it('reads the unassigned entries page by page while the list is scrolled', async () => {
    const t = await setup({ body: () => many(LARGE), path: unassignedPath });
    const ROWS = 'monitoring.unassigned.rows';
    const list = await screen.findByTestId(ROWS);
    expect(list.children).toHaveLength(50);
    toEnd(ROWS);
    readOn(ROWS);
    await waitFor(() => expect(screen.getByTestId(ROWS)).toHaveAttribute('data-total', String(LARGE)));
    // the page states no number of the entries, also once it has read them all
    expect(screen.queryByTestId('monitoring.unassigned.count')).toBeNull();
    toEnd(ROWS);
    expect(screen.getAllByTestId('monitoring.session').at(-1)!.dataset.session).toBe(
      `01930000-0000-7000-8000-${String(LARGE - 1).padStart(12, '0')}`,
    );
    expect(t.w.client.of('GET /v1/monitoring/overview').map((call) => call.target)).toEqual([
      `/v1/monitoring/overview?org=${t.w.org}&part=unassigned&sort=newest&limit=100`,
      `/v1/monitoring/overview?org=${t.w.org}&part=unassigned&sort=newest&before=100&limit=100`,
    ]);
  });

  it('turns the unassigned entries to the oldest first, as the hub gives them, and finds an entry by its ID', async () => {
    const t = await setup({ path: unassignedPath });
    const vmIds = () => screen.queryAllByTestId('monitoring.vm').map((node) => node.dataset.vm);
    const sessions = () => screen.queryAllByTestId('monitoring.session').map((node) => node.dataset.session);
    await waitFor(() => expect(sessions()).toEqual([S2, S3]));
    const sort = await screen.findByTestId('monitoring.unassigned.sort');
    expect(within(sort).getAllByRole('option')).toHaveLength(2);
    fireEvent.change(sort, { target: { value: 'oldest' } });
    // the VM stays before the sessions, each kind turned round by the hub
    await waitFor(() => expect(sessions()).toEqual([S3, S2]));
    expect(vmIds()).toEqual(['vm-00000003']);
    expect(t.router.state.location.search).toBe('?sort=oldest');
    expect(t.w.client.of('GET /v1/monitoring/overview').at(-1)!.target).toContain('&sort=oldest');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'vm-00000003' } });
    await waitFor(() => expect(sessions()).toEqual([]));
    expect(vmIds()).toEqual(['vm-00000003']);
  });

  it('lists the unassigned entries of an older hub and offers no order then', async () => {
    const t = await setup();
    const body = overview(t.w, t.now) as unknown as Listed;
    t.w.client.on('GET /v1/monitoring/overview', (_body, target) => {
      if (target.includes('sort=')) throw new HubError('request_invalid', 400);
      return answerOf(body, target);
    });
    act(() => void t.router.navigate(`${unassignedPath(t.w)}?sort=oldest`));
    await waitFor(() =>
      expect(screen.queryAllByTestId('monitoring.session').map((node) => node.dataset.session)).toEqual([S2, S3]),
    );
    expect(screen.queryByTestId('monitoring.unassigned.sort')).toBeNull();
    expect(screen.getByRole('searchbox')).toBeInTheDocument();
  });

  it('turns the VMs of a device and the sessions of one VM to the oldest first; the work VMs keep one order', async () => {
    const t = await setup({ path: (w) => `${devicesPath(w)}/${w.others.dev1.id}` });
    const body = overview(t.w, t.now) as unknown as Listed;
    const vms = ['vm-00000001', 'vm-0000000a'].map((id) => ({ ...body.vms[0]!, vm_id: id }));
    const sessions = [S1, S2].map((id) => ({ ...body.sessions[0]!, session_id: id, vm_id: 'vm-00000001' }));
    t.w.client.on('GET /v1/monitoring/overview', (_body, target) => {
      const query = new URL(target, 'https://hub.example').searchParams;
      if (query.get('part') !== 'session') return answerOf({ ...body, vms, sessions, workvms: [] }, target);
      const page = { devices: [], vms: [], truncated: false, next_before: null, total: 0 };
      return { ...page, sessions: [sessions[0]!], workvms: [] };
    });
    const all = `${devicesPath(t.w)}/${DEV}/vms`;
    const vmIds = () => screen.queryAllByTestId('monitoring.vm').map((node) => node.dataset.vm);
    const sessionIds = () => screen.queryAllByTestId('monitoring.session').map((node) => node.dataset.session);
    act(() => void t.router.navigate(all));
    await waitFor(() => expect(vmIds()).toEqual(['vm-00000001', 'vm-0000000a']));
    fireEvent.change(await screen.findByTestId('devices.vms.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(vmIds()).toEqual(['vm-0000000a', 'vm-00000001']));
    act(() => void t.router.navigate(`${all}?vm=vm-00000001`));
    await waitFor(() => expect(sessionIds()).toEqual([S1, S2]));
    fireEvent.change(await screen.findByTestId('devices.vms.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(sessionIds()).toEqual([S2, S1]));
    expect(t.w.client.of('GET /v1/monitoring/overview').at(-1)!.target).toContain('part=vm&vm=vm-00000001&sort=oldest');
    // the hub stores no time of creation of a work VM: their list names no order and offers none
    act(() => void t.router.navigate(`${all}?vm=vm-00000001&session=${S1}`));
    await waitFor(() => expect(sessionIds()).toEqual([S1]));
    expect(screen.queryByTestId('devices.vms.sort')).toBeNull();
    expect(t.w.client.of('GET /v1/monitoring/overview').at(-1)!.target).not.toContain('sort=');
  });

  /** The page is shown again: it reads what it shows once more. */
  const showAgain = () => act(() => void document.dispatchEvent(new Event('visibilitychange')));

  it('reads the unassigned entries again when the page becomes visible again', async () => {
    let count = 2;
    await setup({ body: () => many(count), path: unassignedPath });
    await waitFor(() => expect(screen.getAllByTestId('monitoring.session')).toHaveLength(2));
    count = 3;
    showAgain();
    await waitFor(() => expect(screen.getAllByTestId('monitoring.session')).toHaveLength(3));
  });

  it('reads the unassigned entries again at once when a device was retired', async () => {
    vi.useFakeTimers({ toFake: ['setInterval'] });
    let count = 2;
    const t = await setup({ body: () => many(count), path: unassignedPath });
    await waitFor(() => expect(screen.getAllByTestId('monitoring.session')).toHaveLength(2));
    count = 3;
    act(() => void applyFrame(t.w.store, 'device_retired', { device_id: GONE }, 0));
    await waitFor(() => expect(screen.getAllByTestId('monitoring.session')).toHaveLength(3));
  });

  it.each([
    ['becomes visible again', () => showAgain()],
    [
      'hears of a retired device',
      (w: OrgWorld) => act(() => void applyFrame(w.store, 'device_retired', { device_id: GONE }, 0)),
    ],
  ])('reads the open device again when the page %s', async (_when, change) => {
    const t = await setup({ path: devicesPath });
    const body = overview(t.w, t.now) as unknown as Listed;
    let vms = body.vms;
    t.w.client.on('GET /v1/monitoring/overview', (_body, target) => answerOf({ ...body, vms }, target));
    await cards();
    fireEvent.click(within(device(DEV)).getByTestId('devices.item.vms-toggle'));
    expect(vm('vm-00000001')).toBeDefined();
    expect(vm('vm-0000000a')).toBeUndefined();
    vms = [...vms, { ...vms[0]!, vm_id: 'vm-0000000a' }];
    change(t.w);
    await waitFor(() => expect(vm('vm-0000000a')).toBeDefined());
  });

  it('lists each VM of a device once, also one that moved between two pages of the hub', async () => {
    const t = await setup({ path: (w) => `${devicesPath(w)}/${w.others.dev1.id}` });
    const body = overview(t.w, t.now) as unknown as Listed;
    const on = (id: string) => ({ ...body.vms[0]!, vm_id: id, sessions_total: 0 });
    const page = { devices: body.devices!.slice(0, 1), sessions: [], workvms: [], truncated: false, total: 3 };
    t.w.client.on('GET /v1/monitoring/overview', (_body, target) =>
      new URL(target, 'https://hub.example').searchParams.has('before')
        ? { ...page, vms: [on('vm-00000002'), on('vm-00000003')], next_before: null }
        : { ...page, vms: [on('vm-00000001'), on('vm-00000002')], next_before: 'c1' },
    );
    act(() => void t.router.navigate(`${devicesPath(t.w)}/${DEV}/vms`));
    await waitFor(() => expect(screen.getByTestId('devices.vms.rows')).toBeInTheDocument());
    const listed = () => screen.getAllByTestId('monitoring.vm').map((row) => row.dataset.vm);
    expect(listed()).toEqual(['vm-00000001', 'vm-00000002']);
    readOn('devices.vms.rows');
    await waitFor(() => expect(listed()).toEqual(['vm-00000001', 'vm-00000002', 'vm-00000003']));
  });

  it('says why the sessions of an opened VM were not read, then shows ten of them and the link to all', async () => {
    const t = await setup({ path: (w) => `${devicesPath(w)}/${w.others.dev1.id}` });
    const body = overview(t.w, t.now) as unknown as Listed;
    const sessions = Array.from({ length: 12 }, (_, index) => ({
      ...body.sessions[0]!,
      session_id: `01930000-0000-7000-8000-${String(index).padStart(12, '0')}`,
      vm_id: 'vm-00000001',
    }));
    let failing = true;
    t.w.client.on('GET /v1/monitoring/overview', (_body, target) => {
      if (failing && target.includes('part=vm')) throw new HubError('unavailable', 503);
      return answerOf({ ...body, sessions }, target);
    });
    act(() => void t.router.navigate(`${devicesPath(t.w)}/${DEV}/vms`));
    await waitFor(() => expect(vm('vm-00000001')).toBeDefined());
    fireEvent.click(within(vm('vm-00000001')).getByTestId('monitoring.vm.sessions-toggle'));
    expect(await screen.findByTestId('monitoring.error')).toHaveTextContent('unavailable');
    expect(screen.queryByTestId('monitoring.session')).toBeNull();
    failing = false;
    showAgain();
    await waitFor(() => expect(screen.getAllByTestId('monitoring.session')).toHaveLength(10));
    expect(screen.queryByTestId('monitoring.error')).toBeNull();
    const link = screen.getByTestId('monitoring.all.link');
    expect(link).toHaveAttribute('href', `${devicesPath(t.w)}/${DEV}/vms?vm=vm-00000001`);
    expect(link).toHaveAttribute('data-total', '12');
  });

  it('leads from the work VMs of a session back to the VMs of the device when the address names no VM', async () => {
    const t = await setup({ path: (w) => `${devicesPath(w)}/${w.others.dev1.id}` });
    const body = overview(t.w, t.now) as unknown as Listed;
    t.w.client.on('GET /v1/monitoring/overview', () => ({
      devices: [],
      vms: [],
      sessions: [{ ...body.sessions[0]!, workvms_total: 0 }],
      workvms: [],
      truncated: false,
      next_before: null,
      total: 0,
    }));
    act(() => void t.router.navigate(`${devicesPath(t.w)}/${DEV}/vms?session=${S1}`));
    await waitFor(() => expect(session(S1)).toBeDefined());
    const back = screen.getByTestId('devices.vms.back');
    expect(back).toHaveAttribute('href', `${devicesPath(t.w)}/${DEV}/vms`);
    expect(back).toHaveTextContent(/^VMs on /);
  });

  it('reaches every session of a VM and its work VMs, also those outside the overview of the organization', async () => {
    const sessionId = (index: number) => `01930000-0000-7000-8000-${String(index).padStart(12, '0')}`;
    const t = await setup({ path: (w) => `${devicesPath(w)}/${w.others.dev1.id}/vms` });
    const body = overview(t.w, t.now) as unknown as Listed;
    // the overview is cut to the most recently active sessions: of this VM it holds none
    const old = Array.from({ length: 12 }, (_, index) => ({
      ...body.sessions[0]!,
      session_id: sessionId(index),
      vm_id: 'vm-00000001',
    }));
    const work = {
      workvm_id: 'wvm-00000001',
      device_id: DEV,
      session_id: sessionId(11),
      task_id: TASK,
      wg_id: t.w.world.defaultWg,
      state: 'running',
      latest: null,
    };
    const empty = { devices: [], vms: [], sessions: [], workvms: [], truncated: false, next_before: null };
    const whole = { ...body, sessions: old, workvms: [work] } as unknown as Listed;
    t.w.client.on('GET /v1/monitoring/overview', (_body, target) => {
      const query = new URL(target, 'https://hub.example').searchParams;
      if (query.get('part') === null) return { ...body, sessions: [], workvms: [], truncated: true };
      if (query.get('part') !== 'vm' || query.get('limit') === '10') return answerOf(whole, target);
      // the second page of the sessions holds the oldest one
      return query.has('before')
        ? { ...empty, sessions: old.slice(11), workvms: [work], total: 12 }
        : { ...empty, sessions: old.slice(0, 11), next_before: 'c1', total: 12 };
    });
    act(() => void t.router.navigate(`${devicesPath(t.w)}/${DEV}/vms?vm=vm-00000001`));
    await waitFor(() => expect(screen.getAllByTestId('monitoring.session')).toHaveLength(11));
    readOn('devices.vms.rows');
    await waitFor(() => expect(session(sessionId(11))).toBeDefined());
    expect(screen.getByTestId('monitoring.workvm')).toHaveAttribute('data-workvm', 'wvm-00000001');
    expect(screen.getByTestId('devices.vms.title')).toHaveTextContent('Sessions on the VM vm-00000001');
    expect(screen.getByTestId('devices.vms.back')).toHaveAttribute('href', `${devicesPath(t.w)}/${DEV}/vms`);
    const parts = t.w.client
      .of('GET /v1/monitoring/overview')
      .map((call) => new URL(call.target, 'https://hub.example').searchParams.get('part'));
    expect(parts).not.toContain(null);
  });

  it('leads from a session with more work VMs than its page holds to the list of all of them', async () => {
    const t = await setup({ path: (w) => `${devicesPath(w)}/${w.others.dev1.id}/vms` });
    const body = overview(t.w, t.now) as unknown as Listed;
    const id = '01930000-0000-7000-8000-000000000001';
    const one = { ...body.sessions[0]!, session_id: id, vm_id: 'vm-00000001', workvms_total: 101 };
    const work = Array.from({ length: 101 }, (_, index) => ({
      workvm_id: `wvm-${String(index).padStart(8, '0')}`,
      device_id: DEV,
      session_id: id,
      task_id: TASK,
      wg_id: t.w.world.defaultWg,
      state: 'running',
      latest: null,
    }));
    t.w.client.on('GET /v1/monitoring/overview', (_body, target) => {
      const query = new URL(target, 'https://hub.example').searchParams;
      const page = { devices: [], vms: [], sessions: [one], truncated: false, next_before: null };
      if (query.get('part') === 'vm') return { ...page, workvms: work.slice(0, 100), total: 1 };
      return query.has('before')
        ? { ...page, workvms: work.slice(100), total: 101 }
        : { ...page, workvms: work.slice(0, 100), next_before: 'c1', total: 101 };
    });
    act(() => void t.router.navigate(`${devicesPath(t.w)}/${DEV}/vms?vm=vm-00000001`));
    await waitFor(() => expect(session(id)).toBeDefined());
    // the link stands below the 100 work VMs of the page
    toEnd('devices.vms.rows');
    const link = await screen.findByTestId('monitoring.all.link');
    const address = `${devicesPath(t.w)}/${DEV}/vms?vm=vm-00000001&session=${id}`;
    expect([link.getAttribute('href'), link.getAttribute('data-total')]).toEqual([address, '101']);
    act(() => void t.router.navigate(address));
    await waitFor(() =>
      expect(screen.getByTestId('devices.vms.title')).toHaveTextContent('Every work VM of one session'),
    );
    // the title stands before the first page is read
    await waitFor(() => expect(session(id)).toBeDefined());
    expect(screen.getByTestId('devices.vms.back')).toHaveAttribute(
      'href',
      `${devicesPath(t.w)}/${DEV}/vms?vm=vm-00000001`,
    );
    toEnd('devices.vms.rows');
    readOn('devices.vms.rows');
    await waitFor(() =>
      expect(t.w.client.of('GET /v1/monitoring/overview').map((call) => call.target)).toContain(
        `/v1/monitoring/overview?org=${t.w.org}&part=session&session=${id}&before=c1&limit=100`,
      ),
    );
    await waitFor(() => {
      toEnd('devices.vms.rows');
      expect(screen.getAllByTestId('monitoring.workvm').map((row) => row.dataset.workvm)).toContain('wvm-00000100');
    });
  });

  it('keeps the failure of one open VM when the sessions of another are read', async () => {
    const t = await setup({ path: devicesPath });
    const body = overview(t.w, t.now) as unknown as Listed;
    const second = { ...body.vms[0]!, vm_id: 'vm-0000000a', device_id: DEV };
    const answer = { ...body, vms: [...body.vms, second] } as Listed;
    t.w.client.on('GET /v1/monitoring/overview', (_body, target) => {
      if (target.includes('vm=vm-0000000a')) throw new HubError('not_found', 404);
      return answerOf(answer, target);
    });
    await cards();
    fireEvent.click(within(device(DEV)).getByTestId('devices.item.vms-toggle'));
    fireEvent.click(within(vm('vm-0000000a')).getByTestId('monitoring.vm.sessions-toggle'));
    expect(await screen.findByTestId('monitoring.error')).toHaveTextContent('not_found');
    await openSessions('vm-00000001');
    expect(screen.getByTestId('monitoring.error')).toHaveTextContent('not_found');
    // it goes with the VM it is about
    fireEvent.click(within(vm('vm-0000000a')).getByTestId('monitoring.vm.sessions-toggle'));
    expect(screen.queryByTestId('monitoring.error')).toBeNull();
  });

  it('counts the ages in their cells every second', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false, toFake: ['Date'] });
    const intervals = vi.spyOn(globalThis, 'setInterval');
    const t = await setup({ path: devicesPath });
    await cards();
    const age = () => within(device(DEV)).getByTestId('devices.item.age');
    expect(age()).toHaveTextContent('Updated 5 s ago');
    const ticks = intervals.mock.calls.filter((call) => call[1] === SECOND_MS);
    expect(ticks).toHaveLength(1);
    vi.setSystemTime(t.now + 3000);
    act(() => (ticks[0]![0] as () => void)());
    expect(age()).toHaveTextContent('Updated 8 s ago');
    // the clock stops with the screen and starts again with the time of then
    await act(async () => {
      t.router.navigate(`/o/${t.w.org}/elsewhere`);
    });
    vi.setSystemTime(t.now + 10_000);
    await act(async () => {
      t.router.navigate(devicesPath(t.w));
    });
    await cards();
    expect(age()).toHaveTextContent('Updated 15 s ago');
  });

  it('greys an entity when its value turns stale, without a tick per second', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false, toFake: ['Date'] });
    const timeouts = vi.spyOn(globalThis, 'setTimeout');
    const t = await setup({
      path: devicesPath,
      // a stopped synchronisation of the (unreachable) device: both are values of its sample
      body: (w) => {
        const body = overview(w, Date.now());
        const [first, second] = body.devices;
        return { ...body, devices: [{ ...first, latest: { ...first!.latest, state: 'sync_fatal' } }, second] };
      },
    });
    await cards();
    expect(device(DEV)).toHaveAttribute('data-stale', 'false');
    expect(within(device(DEV)).getByTestId('devices.item.disk')).toHaveAttribute('data-stale', 'false');
    expect(within(device(DEV)).getByTestId('devices.item.disk').querySelector('[role="meter"] > div')).toHaveClass(
      'bg-blue-700',
    );
    expect(within(device(DEV)).getByTestId('devices.item.network')).not.toHaveClass('text-gray-600');
    expect(within(device(DEV)).getByTestId('devices.item.reachable')).not.toHaveClass('text-gray-600');
    expect(within(device(DEV)).getByTestId('devices.item.state')).toHaveAttribute('data-tone', 'bad');
    // the device's sample is 5 s old: it turns stale 55 s later
    const timer = timeouts.mock.calls.find((call) => call[1] === 55_001)!;
    vi.setSystemTime(t.now + 55_001);
    act(() => (timer[0] as () => void)());
    expect(device(DEV)).toHaveAttribute('data-stale', 'true');
    // the disk bar of the sample: its text and its fill
    const disk = within(device(DEV)).getByTestId('devices.item.disk');
    expect(disk).toHaveAttribute('data-stale', 'true');
    expect(within(disk).getByText(/disk space in use/)).toHaveClass('text-gray-600');
    expect(disk.querySelector('[role="meter"] > div')).toHaveClass('bg-gray-400');
    // what the sample measured is greyed, not what the hub's device list says (the prepared VMs)
    expect(within(device(DEV)).getByTestId('devices.item.network')).toHaveClass('text-gray-600');
    expect(within(device(DEV)).getByTestId('devices.item.reachable')).toHaveClass('text-gray-600');
    expect(within(device(DEV)).getByTestId('devices.item.state')).toHaveAttribute('data-tone', 'neutral');
    expect(within(device(DEV)).getByTestId('devices.item.pool')).not.toHaveClass('text-gray-600');
  });

  it('reads the task titles with one selector for the list', async () => {
    const w = await orgWorld();
    const wg = w.world.defaultWg;
    const item = { session_id: S1, task_id: TASK, wg_id: wg } as MonitoredSession;
    const select = selectTitles([item, { ...item, session_id: S2 }]);
    const none = select(w.store.getState());
    expect(none.size).toBe(0);
    expect(select(w.store.getState())).toBe(none);
    const put = (id: string, kind: string, body: object) =>
      putEvents(w.store, wg, [
        {
          org: w.org,
          scopeId: wg,
          scopeSeq: Number(id.slice(-1)),
          receivedAt: null,
          event: {},
          status: 'verified',
          code: null,
          header: { kind, id, task: TASK },
          body,
        },
      ]);
    put('e-1', 'whiteboard.entry', {});
    expect(select(w.store.getState())).toBe(none);
    put('e-2', 'task.meta', { title: 'Build it' });
    const titled = select(w.store.getState());
    expect(titled.get(TASK)).toBe('Build it');
    put('e-3', 'whiteboard.entry', {});
    expect(select(w.store.getState())).toBe(titled);
  });

  it("follows the organization's log in a task's key: the handle without it, the key with it (WM-06)", async () => {
    const w = await orgWorld();
    const wg = w.world.defaultWg;
    setSwitch(w.store, true);
    putSealed(w.store, w.org, workNames(w.org));
    putTasks(w.store, [
      taskRow(
        { org: w.org, wg, me: w.me },
        { task_id: TASK, number: 7, key: { topic_id: WORK_TOPIC, number: 12 } },
      ) as TaskRow,
    ]);
    putEvents(w.store, wg, [
      {
        org: w.org,
        scopeId: wg,
        scopeSeq: 1,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { kind: 'task.meta', id: 'title-1', task: TASK },
        body: { title: 'Build it' },
      },
    ]);
    const select = selectTitles([{ session_id: S1, task_id: TASK, wg_id: wg } as MonitoredSession]);
    expect(select(w.store.getState()).get(TASK)).toBe('SEC-12 Build it');
    const log = w.store.getState().orgs.byId[w.org]!.log;
    const withLog = (value: typeof log) =>
      w.store.update('orgs', (orgs) => ({
        ...orgs,
        byId: { ...orgs.byId, [w.org]: { ...orgs.byId[w.org]!, log: value } },
      }));
    // without the log no reader can open the names: the handle (invariant 16), not the text cached before
    withLog(null);
    expect(select(w.store.getState()).get(TASK)).toBe('#7 Build it');
    withLog(log);
    expect(select(w.store.getState()).get(TASK)).toBe('SEC-12 Build it');
  });
});

describe('monitoring tree rows', () => {
  it('compares rows by their content', () => {
    const vmNone: TreeRow = { kind: 'none', key: 'ns v', level: 0, of: 'vm', id: 'v' };
    const none: TreeRow = { kind: 'none', key: 'nv d', level: 1, of: 'device', id: 'd' };
    expect(sameRow(vmNone, { ...vmNone })).toBe(true);
    expect(sameRow(none, { ...none, id: 'e' })).toBe(false);
    expect(sameRow(vmNone, none)).toBe(false);
  });

  describe('the parts of the tree', () => {
    const CARD = '01930000-0000-7000-8000-00000000d001';
    const now = Date.parse('2026-12-01T12:00:00.000Z');
    const wg = 'wg-1';
    const body: Overview = parseOverview({
      devices: [
        { device_id: CARD, online: true, capacity: CAPACITY, capacity_low: false, ...FIGURES, latest: sample(now) },
      ],
      vms: [
        { vm_id: 'vm-0000000a', device_id: CARD, wg_id: wg, state: 'running', latest: sample(now) },
        { vm_id: 'vm-0000000b', device_id: GONE, wg_id: 'wg-2', state: 'stopped', latest: null },
      ],
      sessions: [
        {
          session_id: S1,
          task_id: TASK,
          wg_id: wg,
          state: 'working',
          vm_id: 'vm-0000000a',
          latest: sample(now),
          usage: null,
          context_share: null,
        },
        {
          session_id: S2,
          task_id: TASK,
          wg_id: wg,
          state: 'paused',
          vm_id: null,
          latest: null,
          usage: null,
          context_share: null,
        },
        {
          session_id: S3,
          task_id: TASK,
          wg_id: 'wg-2',
          state: 'idle',
          vm_id: 'vm-0000000b',
          latest: null,
          usage: null,
          context_share: null,
        },
      ],
      summary: { capacity_low: 0, memory_alarms: 0, unassigned: 2 },
      workvms: [
        {
          workvm_id: 'wvm-0000000a',
          device_id: CARD,
          session_id: S2,
          task_id: TASK,
          wg_id: wg,
          state: 'running',
          latest: null,
        },
      ],
    });
    // S1 runs in vm-a; S2 has no VM; S3 belongs to the VM of the unlisted device
    const tree = buildTree(body);
    const input = (opened: string[] = []): TreeInput => ({
      tree,
      workvms: body.workvms,
      opened: new Set(opened),
      workgroups: new Map(),
      titles: new Map([[TASK, 'Build it']]),
      now,
    });
    const keys = (rows: TreeRow[]) => rows.map((row) => `${row.level} ${row.key}`);

    it('gives the VMs of an open device card with their open sessions, or "No VMs"', () => {
      const build = treeBuilder(input(['sessions vm-0000000a']));
      deviceChildren(build, tree.devices[0]!);
      expect(keys(build.rows)).toEqual(['1 v vm-0000000a', `2 s ${S1}`]);
      expect(build.rows[0]).toMatchObject({ kind: 'vm', count: 1, open: true });
      // a VM has no limit of sessions
      expect(build.rows[0]).not.toHaveProperty('limit');
      const empty = treeBuilder(input());
      deviceChildren(empty, { ...tree.devices[0]!, vms: [] });
      expect(empty.rows).toEqual([{ kind: 'none', key: `nv ${CARD}`, level: 1, of: 'device', id: CARD }]);
    });

    it('shows only the unassigned entries on the subpage, a session with its work VMs', () => {
      const rows = unassignedRows(input());
      expect(keys(rows)).toEqual(['0 v vm-0000000b', `0 s ${S2}`, '1 w wvm-0000000a']);
      expect(rows[1]).toMatchObject({ kind: 'session', title: 'Build it', workvms: 1, stale: true, charts: false });
      // an unassigned VM opens to its sessions; a chart panel is a flag of its row
      const opened = unassignedRows(input(['sessions vm-0000000b', `charts session ${S2}`]));
      expect(keys(opened)).toEqual(['0 v vm-0000000b', `1 s ${S3}`, `0 s ${S2}`, '1 w wvm-0000000a']);
      expect(opened[2]).toMatchObject({ kind: 'session', charts: true });
      // no row of a device: a device is its card on the page "Devices"
      expect(opened.some((row) => row.kind === 'none' && row.of === 'device')).toBe(false);
    });

    it('gives every row of an entry the text of the whole entry, so a search keeps it together', () => {
      const texts = entryTexts(unassignedRows(input(['sessions vm-0000000b'])));
      expect([...texts.keys()]).toEqual(['v vm-0000000b', `s ${S3}`, `s ${S2}`, 'w wvm-0000000a']);
      const [vmText, inside, loose, below] = [...texts.values()];
      expect(inside).toBe(vmText);
      expect(below).toBe(loose);
      expect(vmText).toContain('vm-0000000b');
      expect(vmText).toContain(S3);
      expect(vmText).not.toContain(S2);
      expect(loose).toContain('Build it');
      expect(loose).toContain('wvm-0000000a');
      expect(entryTexts([]).size).toBe(0);
    });
  });

  it('finds the next entity to turn stale', () => {
    const now = Date.parse('2026-11-22T12:00:00.000Z');
    const at = (ms: number, stale = false): Sampled => ({ latest: sample(ms), stale });
    const items: Sampled[] = [
      { latest: null, stale: true },
      at(now, true),
      at(now - 120_000),
      at(now - 10_000),
      at(now - 20_000),
      at(now - 5_000),
    ];
    expect(nextStaleAt(items, now)).toBe(now + 40_001);
    expect(nextStaleAt(items.slice(0, 3), now)).toBeNull();
  });
});
