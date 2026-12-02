// U-WEB-ui-device-load (DEVICE-LOAD, 08-monitoring.md section 6): the admin page "Device load" of the monitoring route
// (`?view=load`) and the status badges of a VM on the monitoring tree - the link and the page only for admins, the
// switch RAM | CPU, the stacked bar and the categories of each device with GiB (cores) and percent, the VMs of an open
// category with what they hold, what they were given, the status and the values inside, their task and running job
// or the tasks of their sessions, "unavailable" (never 0) without a fresh sample or a probe, the measurement time and
// the footnote - in jsdom against the org world. All names and IDs are made up.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { MonitoringScreen } from '../../src/ui/screens/monitoring/MonitoringScreen';
import { TREE_MAX_ROWS } from '../../src/ui/screens/monitoring/view';
import { loadRows, sameLoadRow, type LoadRow } from '../../src/ui/screens/monitoring/load';
import { parseOverview } from '../../src/core/monitoring/overview';
import { orgWorld, type OrgWorld } from '../core/org/world';
import { CAPACITY, GIB, LOAD, sample } from '../core/monitoring/fixtures';
import { mount, names } from './org-world';

const DEV = '01930000-0000-7000-8000-00000000d001';
const DEV2 = '01930000-0000-7000-8000-00000000d002';
const DEV3 = '01930000-0000-7000-8000-00000000d003';
const DEV4 = '01930000-0000-7000-8000-00000000d004';
/** A device load without totals: no share. */
const ZERO = {
  ram: Object.fromEntries(Object.keys(LOAD.ram).map((key) => [key, 0])),
  cpu: Object.fromEntries(Object.keys(LOAD.cpu).map((key) => [key, 0])),
} as typeof LOAD;
const TASK = '01930000-0000-7000-8000-00000000c001';
const TASK2 = '01930000-0000-7000-8000-00000000c002';
const S1 = '01930000-0000-7000-8000-00000000e001';
const S2 = '01930000-0000-7000-8000-00000000e002';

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

const IN_VM = {
  mem_total_bytes: 16 * GIB,
  mem_available_bytes: 12 * GIB,
  mem_psi_some_avg10: 0,
  oom_kills_total: 0,
  mem_probe: 'ok' as const,
  cpu_busy_ratio: 0.3,
  cpu_psi_some_avg10: 0.01,
  load1: 1.25,
  vcpus: 4,
  cpu_probe: 'ok' as const,
};

/** Device DEV with its load, a workgroup VM with two sessions, a fresh work VM, a stale one and one without probes. */
function loadOverview(w: OrgWorld, now: number) {
  const wg = w.world.defaultWg;
  const workvm = (id: string, latest: unknown, status: unknown, stale = false) => ({
    workvm_id: id,
    device_id: DEV,
    session_id: S1,
    task_id: TASK,
    wg_id: wg,
    state: 'running',
    latest,
    stale,
    memory_alerts: [],
    status,
  });
  return {
    devices: [
      {
        device_id: DEV,
        online: true,
        capacity: CAPACITY,
        capacity_low: false,
        name_hint: 'Made-up Mac mini',
        latest: sample(now - 5000, { cpu_ratio: 5.5, device_load: LOAD }),
        stale: false,
      },
      {
        device_id: DEV2,
        online: true,
        capacity: CAPACITY,
        capacity_low: false,
        name_hint: 'Made-up Mac Studio',
        latest: sample(now),
        stale: false,
      },
      {
        device_id: DEV3,
        online: true,
        capacity: CAPACITY,
        capacity_low: false,
        latest: sample(now, { device_load: ZERO }),
        stale: false,
      },
      { device_id: DEV4, online: false, capacity: CAPACITY, capacity_low: false, latest: null, stale: true },
    ],
    vms: [
      {
        vm_id: 'vm-0a1b2c3d',
        device_id: DEV,
        wg_id: wg,
        state: 'running',
        latest: sample(now - 5000, {
          ...IN_VM,
          mem_limit_bytes: 16 * GIB,
          host_mem_bytes: 16 * GIB,
          host_cpu_ratio: 1.2,
        }),
        stale: false,
        memory_alerts: [],
        status: { memory: 'ok', cpu: 'ok' },
      },
      // a workgroup VM without a sample and without sessions
      { vm_id: 'vm-0e0e0e0e', device_id: DEV, wg_id: wg, state: 'running', latest: null, stale: true },
    ],
    sessions: [
      { session_id: S1, task_id: TASK, wg_id: wg, state: 'working', latest: null, usage: null, vm_id: 'vm-0a1b2c3d' },
      { session_id: S2, task_id: TASK2, wg_id: wg, state: 'idle', latest: null, usage: null, vm_id: 'vm-0a1b2c3d' },
    ],
    workvms: [
      workvm(
        'wvm-0a1b2c3d',
        sample(now - 5000, {
          ...IN_VM,
          mem_limit_bytes: 8 * GIB,
          mem_total_bytes: 8 * GIB,
          mem_available_bytes: 2 * GIB,
          oom_kills_total: 2,
          cpu_busy_ratio: 0.92,
          cpu_psi_some_avg10: 0.2531,
          load1: 7.5,
          host_mem_bytes: 8 * GIB,
          host_cpu_ratio: 3.6,
          job_id: 'j-0a1b2c3d4e5f',
          job_kind: 'exec',
          job_started_at: new Date(now - 120_000).toISOString(),
        }),
        { memory: 'tight', cpu: 'at_limit', job_busy_ratio: 1 },
      ),
      workvm('wvm-0000000e', sample(now - 120_000, { ...IN_VM, host_mem_bytes: 4 * GIB }), null, true),
      workvm(
        'wvm-0000000f',
        sample(now - 5000, {
          mem_probe: 'unavailable',
          cpu_probe: 'unavailable',
          host_mem_bytes: 3 * GIB,
          job_kind: 'ci',
        }),
        { memory: null, cpu: null },
      ),
    ],
  };
}

async function setup(
  options: {
    as?: 'ada' | 'bob';
    path?: (w: OrgWorld) => string;
    body?: (w: OrgWorld, now: number) => unknown;
  } = {},
) {
  const w = await orgWorld({
    ...(options.as && { as: options.as }),
    setup: async (world, a) => {
      await world.admitUser(a.ada, a.bob, 'member', {});
    },
  });
  const now = Date.now();
  w.hub.now = now;
  names(w, {}, { [w.world.defaultWg]: 'Default' });
  // the verified title of TASK (TASK2 has none: its neutral fallback)
  putEvents(w.store, w.world.defaultWg, [
    {
      org: w.org,
      scopeId: w.world.defaultWg,
      scopeSeq: 1,
      receivedAt: null,
      event: {},
      status: 'verified',
      code: null,
      header: { kind: 'task.meta', id: 'title-1', task: TASK },
      body: { title: 'Build the made-up docs' },
    },
  ]);
  w.client.on('GET /v1/monitoring/overview', () => (options.body ?? loadOverview)(w, now));
  w.client.on(`GET /v1/sessions/${S1}`, () => ({ session: { session_id: S1, vm_id: 'vm-0a1b2c3d' } }));
  w.client.on(`GET /v1/sessions/${S2}`, () => ({ session: { session_id: S2, vm_id: 'vm-0a1b2c3d' } }));
  const watchMonitoring = vi.fn(() => vi.fn());
  setActiveOrg(w.store, w.org);
  const at = [{ path: '/o/:org/monitoring', element: <MonitoringScreen /> }];
  const mounted = mount(w, at, options.path?.(w) ?? `/o/${w.org}/monitoring?view=load`, { watchMonitoring });
  return { w, now, ...mounted };
}

const part = (id: string) => screen.getAllByTestId('load.part').find((node) => node.dataset.part === id)!;
const vmRow = (id: string) => screen.getAllByTestId('load.vm').find((node) => node.dataset.vm === id)!;

describe('device load', () => {
  it('is linked from the monitoring page for admins only', async () => {
    const t = await setup({ path: (w) => `/o/${w.org}/monitoring` });
    const link = await screen.findByTestId('monitoring.load.link');
    expect(link).toHaveTextContent('Device load');
    expect(link).toHaveAttribute('href', `/o/${t.w.org}/monitoring?view=load`);
    fireEvent.click(link);
    expect(await screen.findByTestId('load.title')).toHaveTextContent('Device load');
    fireEvent.click(screen.getByTestId('load.back'));
    expect(await screen.findByTestId('monitoring.title')).toBeInTheDocument();
  });

  it('is neither linked nor shown for a member', async () => {
    await setup({ as: 'bob', path: (w) => `/o/${w.org}/monitoring` });
    await screen.findAllByTestId('monitoring.device');
    expect(screen.queryByTestId('monitoring.load.link')).toBeNull();
    await setup({ as: 'bob' });
    expect(screen.getAllByTestId('load.forbidden').at(-1)).toHaveTextContent(
      'Only admins of the organization see the device load.',
    );
    expect(screen.queryByTestId('load.list')).toBeNull();
  });

  it('waits for the verified log of an organization', async () => {
    await setup({ path: () => '/o/01930000-0000-7000-8000-0000000000ff/monitoring?view=load' });
    expect(screen.getByTestId('load.checking')).toHaveTextContent('The organization is being checked…');
  });

  it('shows the RAM of every device with its categories, VMs and footnote', async () => {
    await setup();
    const device = (await screen.findAllByTestId('load.device')).find((node) => node.dataset.device === DEV)!;
    expect(within(device).getByTestId('load.device.name')).toHaveTextContent('Made-up Mac mini');
    expect(within(device).getByTestId('load.device.total')).toHaveTextContent('64 GiB RAM');
    // the age of the newest sample, as on every row of the monitoring tree
    expect(within(device).getByTestId('load.device.age')).toHaveTextContent(/^Updated .+ ago$/);
    expect(within(device).getByTestId('load.device.age')).toHaveAttribute('data-stale', 'false');
    const bar = within(device).getByTestId('load.bar');
    // the bar is the colour key of the rows: the amounts and shares stand once, on the rows
    expect(bar).toHaveAttribute('aria-label', 'Split of the RAM');
    expect(within(bar).getByTestId('load.bar.workvm').style.width).toBe('37.5%');
    expect(within(bar).getByTestId('load.bar.workvm')).toHaveAttribute('title', 'Work VMs');
    expect(screen.getAllByTestId('load.part').filter((node) => node.dataset.device === DEV)).toHaveLength(9);
    expect(part('wired')).toHaveTextContent('Kernel (wired)4.0 GiB (6.3%)');
    expect(part('cache')).toHaveTextContent('File cache (reclaimable)8.0 GiB (12.5%)');
    expect(part('free')).toHaveTextContent('Free5.8 GiB (9%)');
    expect(within(part('lima')).queryByTestId('load.part.toggle')).toBeNull();
    // a device without a measured load
    const other = screen.getAllByTestId('load.device').find((node) => node.dataset.device === DEV2)!;
    expect(within(other).getByTestId('load.device.unavailable')).toHaveTextContent('No load measured on this device.');
    expect(screen.getByTestId('load.footnote')).toHaveTextContent(
      'A VM holds the host RAM it once used and does not give it back to the device',
    );

    // the work VMs open below their category
    const toggle = within(part('workvm')).getByTestId('load.part.toggle');
    expect(toggle).toHaveTextContent('Show VMs (3)');
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(toggle).toHaveTextContent('Hide VMs (3)');
    const fresh = within(vmRow('wvm-0a1b2c3d'));
    expect(fresh.getByTestId('load.vm.status')).toHaveTextContent('RAM: tight');
    expect(fresh.getByTestId('load.vm.status')).toHaveAttribute('data-level', 'tight');
    expect(fresh.getByTestId('load.vm.host')).toHaveTextContent('8.0 GiB');
    expect(fresh.getByTestId('load.vm.assigned')).toHaveTextContent('8.0 GiB');
    expect(fresh.getByTestId('load.vm.available')).toHaveTextContent('2.0 GiB (25%)');
    expect(fresh.getByTestId('load.vm.oom')).toHaveTextContent('2');
    expect(fresh.getByTestId('load.vm.tasks')).toHaveTextContent('Task');
    expect(fresh.getByTestId('load.vm.task')).toHaveTextContent('Build the made-up docs');
    expect(fresh.getByTestId('load.vm.task')).toHaveAttribute('href', expect.stringMatching(new RegExp(`/t/${TASK}$`)));
    expect(fresh.getByTestId('load.vm.job')).toHaveTextContent(
      /^Running nowCommand since \d{2}:\d{2}:\d{2}\.\d{3}j-0a1b2c3d4e5f$/,
    );
    // a stale sample and a failed probe: "unavailable", never 0
    const stale = within(vmRow('wvm-0000000e'));
    expect(stale.getByTestId('load.vm.status')).toHaveTextContent('RAM: unavailable');
    expect(stale.getByTestId('load.vm.host')).toHaveTextContent('unavailable');
    expect(stale.getByTestId('load.vm.available')).toHaveTextContent('unavailable');
    expect(stale.getByTestId('load.vm.job')).toHaveTextContent('Running nowunavailable'); // not "Nothing runs"
    const unprobed = within(vmRow('wvm-0000000f'));
    expect(unprobed.getByTestId('load.vm.host')).toHaveTextContent('3.0 GiB');
    expect(unprobed.getByTestId('load.vm.available')).toHaveTextContent('unavailable');
    expect(unprobed.getByTestId('load.vm.oom')).toHaveTextContent('unavailable');
    expect(unprobed.getByTestId('load.vm.job')).toHaveTextContent('CI check since unavailable');
    expect(unprobed.queryByTestId('load.vm.job-id')).toBeNull();
    // a device whose load has no totals: no share; a device without any sample: no load and no measurement time
    const zero = screen.getAllByTestId('load.part').filter((node) => node.dataset.device === DEV3)[0]!;
    expect(zero).toHaveTextContent('0 B (unavailable)');
    const silent = screen.getAllByTestId('load.device').find((node) => node.dataset.device === DEV4)!;
    expect(within(silent).getByTestId('load.device.unavailable')).toBeInTheDocument();
    expect(within(silent).getByTestId('load.device.age')).toHaveTextContent('No data');
    expect(within(silent).queryByTestId('load.device.total')).toBeNull();

    // the workgroup VM names the tasks of its sessions
    fireEvent.click(within(part('sessionvm')).getByTestId('load.part.toggle'));
    const group = within(vmRow('vm-0a1b2c3d'));
    expect(group.getByTestId('load.vm.name')).toHaveTextContent('vm-0a1b2c3d');
    expect(group.getByTestId('load.vm.status')).toHaveTextContent('RAM: enough reserve');
    expect(group.getByTestId('load.vm.available')).toHaveTextContent('12 GiB (75%)');
    expect(group.getAllByTestId('load.vm.task').map((node) => node.textContent)).toEqual([
      'Build the made-up docs',
      expect.stringContaining('Task without a readable title'),
    ]);
    expect(group.getByTestId('load.vm.tasks')).toHaveTextContent('Build the made-up docs, Task without');
    expect(group.queryByTestId('load.vm.job')).toBeNull();
    const empty = within(vmRow('vm-0e0e0e0e'));
    expect(empty.getByTestId('load.vm.tasks')).toHaveTextContent('TasksNo sessions in this VM.');
    expect(empty.getByTestId('load.vm.host')).toHaveTextContent('unavailable');
    expect(vmRow('vm-0e0e0e0e')).toHaveClass('text-gray-600');
    fireEvent.click(within(part('workvm')).getByTestId('load.part.toggle'));
    expect(screen.getAllByTestId('load.vm')).toHaveLength(2);
    expect(vmRow('wvm-0a1b2c3d')).toBeUndefined();
  });

  it('switches to the cores with the CPU status, busy share, CPU wait and load', async () => {
    await setup();
    await screen.findAllByTestId('load.device');
    fireEvent.click(screen.getByTestId('load.mode.cpu'));
    expect(screen.getByTestId('load.mode.cpu')).toHaveAttribute('aria-checked', 'true');
    const device = screen.getAllByTestId('load.device').find((node) => node.dataset.device === DEV)!;
    expect(within(device).getByTestId('load.device.total')).toHaveTextContent('10.00 cores');
    expect(within(device).getByTestId('load.bar')).toHaveAttribute('aria-label', 'Split of the cores');
    expect(screen.getByTestId('load.mode.cpu')).toHaveTextContent('CPU');
    expect(screen.getAllByTestId('load.part').filter((node) => node.dataset.device === DEV)).toHaveLength(7);
    expect(part('workvm')).toHaveTextContent('Work VMs3.60 cores (36%)');
    fireEvent.click(within(part('workvm')).getByTestId('load.part.toggle'));
    const fresh = within(vmRow('wvm-0a1b2c3d'));
    expect(fresh.getByTestId('load.vm.status')).toHaveTextContent('CPU: at the limit');
    expect(fresh.getByTestId('load.vm.host')).toHaveTextContent('3.60 cores');
    expect(fresh.getByTestId('load.vm.assigned')).toHaveTextContent('4');
    expect(fresh.getByTestId('load.vm.busy')).toHaveTextContent('92%');
    // the figure the badge was judged on: the share of the 3 vCPUs its jobs may use (#374)
    expect(fresh.getByTestId('load.vm.job-busy')).toHaveTextContent('Busy of the job limit (vCPUs − 1)100%');
    expect(fresh.getByTestId('load.vm.cpu-wait')).toHaveTextContent('25.3%');
    expect(fresh.getByTestId('load.vm.load')).toHaveTextContent('7.50');
    const unprobed = within(vmRow('wvm-0000000f'));
    expect(unprobed.getByTestId('load.vm.status')).toHaveTextContent('CPU: unavailable');
    expect(unprobed.getByTestId('load.vm.busy')).toHaveTextContent('unavailable');
    expect(unprobed.getByTestId('load.vm.job-busy')).toHaveTextContent('unavailable');
    // arrow keys move the choice back to RAM
    fireEvent.keyDown(screen.getByTestId('load.mode.cpu'), { key: 'ArrowLeft' });
    expect(screen.getByTestId('load.mode.ram')).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByTestId('load.mode.ram')).toHaveFocus();
  });

  it('says "none" under an open category without VMs', async () => {
    await setup({ body: (w, now) => ({ ...loadOverview(w, now), workvms: [] }) });
    await screen.findAllByTestId('load.device');
    fireEvent.click(within(part('workvm')).getByTestId('load.part.toggle'));
    expect(screen.getByTestId('load.no-vms')).toHaveTextContent('No VMs of this kind on the device.');
    expect(screen.getByTestId('load.no-vms')).toHaveAttribute('data-part', 'workvm');
  });

  it('shows no split of a device whose sample turned stale', async () => {
    await setup({
      body: (w, now) => {
        const body = loadOverview(w, now);
        return {
          ...body,
          devices: body.devices.map((item) =>
            item.device_id === DEV ? { ...item, latest: sample(now - 120_000, { device_load: LOAD }) } : item,
          ),
        };
      },
    });
    const device = (await screen.findAllByTestId('load.device')).find((node) => node.dataset.device === DEV)!;
    expect(within(device).getByTestId('load.device.unavailable')).toHaveTextContent('No load measured on this device.');
    expect(within(device).queryByTestId('load.bar')).toBeNull();
    expect(screen.queryAllByTestId('load.part').filter((node) => node.dataset.device === DEV)).toEqual([]);
    expect(within(device).getByTestId('load.device.age')).toHaveAttribute('data-stale', 'true'); // greyed, with its age
    expect(within(device).getByTestId('load.device.age')).toHaveTextContent(/^Stale – last value/);
  });

  it('says that nothing runs only from a fresh sample', async () => {
    await setup({
      body: (w, now) => {
        const body = loadOverview(w, now);
        return {
          ...body,
          workvms: body.workvms.map((item) =>
            item.workvm_id === 'wvm-0000000e'
              ? { ...item, stale: false, latest: sample(now - 5000, { ...IN_VM, job_kind: null }) }
              : item,
          ),
        };
      },
    });
    await screen.findAllByTestId('load.device');
    fireEvent.click(within(part('workvm')).getByTestId('load.part.toggle'));
    expect(within(vmRow('wvm-0000000e')).getByTestId('load.vm.job')).toHaveTextContent('Running nowNothing runs');
    expect(within(vmRow('wvm-0000000e')).queryByTestId('load.vm.job-id')).toBeNull();
  });

  it('says when there are no devices', async () => {
    await setup({ body: () => ({ devices: [], vms: [], sessions: [] }) });
    expect(await screen.findByTestId('load.empty')).toHaveTextContent('No execution devices to show yet.');
  });

  it('says when the overview could not be read', async () => {
    const w = await orgWorld();
    w.client.on('GET /v1/monitoring/overview', () => {
      throw new HubError('unavailable', 503);
    });
    setActiveOrg(w.store, w.org);
    mount(w, [{ path: '/o/:org/monitoring', element: <MonitoringScreen /> }], `/o/${w.org}/monitoring?view=load`, {
      watchMonitoring: vi.fn(() => vi.fn()),
    });
    expect(await screen.findByTestId('monitoring.error')).toBeInTheDocument();
    expect(screen.queryByTestId('monitoring.loading')).toBeNull();
    expect(screen.queryByTestId('load.list')).toBeNull();
  });

  it('shows the loading line until the overview arrives', async () => {
    const w = await orgWorld();
    let answer: (value: unknown) => void = () => undefined;
    w.client.on('GET /v1/monitoring/overview', () => new Promise((resolve) => (answer = resolve)));
    setActiveOrg(w.store, w.org);
    mount(w, [{ path: '/o/:org/monitoring', element: <MonitoringScreen /> }], `/o/${w.org}/monitoring?view=load`, {
      watchMonitoring: vi.fn(() => vi.fn()),
    });
    expect(await screen.findByTestId('monitoring.loading')).toBeInTheDocument();
    await act(async () => answer({ devices: [], vms: [], sessions: [] }));
    await waitFor(() => expect(screen.queryByTestId('monitoring.loading')).toBeNull());
  });
});

describe('status badges on the monitoring tree', () => {
  it('shows the levels of a VM and a work VM next to their memory alerts', async () => {
    await setup({ path: (w) => `/o/${w.org}/monitoring` });
    const device = (await screen.findAllByTestId('monitoring.device')).find((node) => node.dataset.device === DEV)!;
    fireEvent.click(within(device).getByTestId('monitoring.device.vms-toggle'));
    const vm = screen.getAllByTestId('monitoring.vm').find((node) => node.dataset.vm === 'vm-0a1b2c3d')!;
    expect(within(vm).getByTestId('monitoring.vm.status.memory')).toHaveTextContent('RAM: enough reserve');
    expect(within(vm).getByTestId('monitoring.vm.status.cpu')).toHaveTextContent('CPU: enough reserve');
    // a workgroup VM's busy time stands once, in its "CPU" cell (cores); a work VM keeps its busy share (below)
    expect(within(vm).queryByTestId('monitoring.vm.cpu-health')).toBeNull();
    expect(within(vm).getByTestId('monitoring.vm.cpu-wait')).toHaveTextContent('1%');
    expect(within(vm).getByTestId('monitoring.vm.load')).toHaveTextContent('1.25 on 4 vCPUs');
    await waitFor(() => expect(screen.getAllByTestId('monitoring.vm.sessions-toggle')[0]).toBeInTheDocument());
    fireEvent.click(within(vm).getByTestId('monitoring.vm.sessions-toggle'));
    const work = await waitFor(() => {
      const found = screen.getAllByTestId('monitoring.workvm').find((node) => node.dataset.workvm === 'wvm-0a1b2c3d');
      expect(found).toBeDefined();
      return found!;
    });
    expect(within(work).getByTestId('monitoring.workvm.status.memory')).toHaveTextContent('RAM: tight');
    expect(within(work).getByTestId('monitoring.workvm.status.cpu')).toHaveTextContent('CPU: at the limit');
    expect(within(work).getByTestId('monitoring.workvm.job-busy')).toHaveTextContent('100%');
    expect(within(vm).queryByTestId('monitoring.vm.job-busy')).toBeNull(); // a workgroup VM has no job limit
    // no levels: no badge; a failed CPU probe: not measurable
    const unprobed = screen.getAllByTestId('monitoring.workvm').find((node) => node.dataset.workvm === 'wvm-0000000f')!;
    expect(within(unprobed).queryByTestId('monitoring.workvm.status.memory')).toBeNull();
    expect(within(unprobed).getByTestId('monitoring.workvm.cpu-health')).toHaveTextContent('Not measurable in the VM');
    const stale = screen.getAllByTestId('monitoring.workvm').find((node) => node.dataset.workvm === 'wvm-0000000e')!;
    expect(within(stale).queryByTestId('monitoring.workvm.status.cpu')).toBeNull();
  });

  it('leaves out the judgements of a sample that turned stale since the hub judged it', async () => {
    // the hub judged the work VM while its sample was fresh; two minutes later the levels, the alert and the busy share
    // of the job limit are no state of now: no badge, no alert, no share - the measured values stay, greyed
    await setup({
      path: (w) => `/o/${w.org}/monitoring`,
      body: (w, now) => {
        const body = loadOverview(w, now);
        return {
          ...body,
          workvms: body.workvms.map((item) =>
            item.workvm_id === 'wvm-0000000e'
              ? {
                  ...item,
                  stale: false,
                  memory_alerts: ['oom_kill'],
                  status: { memory: 'at_limit', cpu: 'at_limit', job_busy_ratio: 1 },
                }
              : item,
          ),
        };
      },
    });
    const device = (await screen.findAllByTestId('monitoring.device')).find((node) => node.dataset.device === DEV)!;
    fireEvent.click(within(device).getByTestId('monitoring.device.vms-toggle'));
    const vm = screen.getAllByTestId('monitoring.vm').find((node) => node.dataset.vm === 'vm-0a1b2c3d')!;
    fireEvent.click(within(vm).getByTestId('monitoring.vm.sessions-toggle'));
    const aged = await waitFor(() => {
      const found = screen.getAllByTestId('monitoring.workvm').find((node) => node.dataset.workvm === 'wvm-0000000e');
      expect(found).toBeDefined();
      return found!;
    });
    expect(aged).toHaveAttribute('data-stale', 'true');
    expect(within(aged).queryByTestId('monitoring.workvm.status.memory')).toBeNull();
    expect(within(aged).queryByTestId('monitoring.workvm.status.cpu')).toBeNull();
    expect(within(aged).queryByTestId('monitoring.workvm.memory-alerts')).toBeNull();
    expect(within(aged).queryByTestId('monitoring.workvm.job-busy')).toBeNull();
    expect(within(aged).getByTestId('monitoring.workvm.cpu-health')).toHaveTextContent('30%');
  });

  it('says a memory at the limit once: the alert badge, without the memory level beside it', async () => {
    await setup({
      path: (w) => `/o/${w.org}/monitoring`,
      body: (w, now) => {
        const body = loadOverview(w, now);
        return {
          ...body,
          vms: body.vms.map((item) =>
            item.vm_id === 'vm-0a1b2c3d'
              ? { ...item, memory_alerts: ['pressure'], status: { memory: 'at_limit', cpu: 'ok' } }
              : item,
          ),
        };
      },
    });
    const device = (await screen.findAllByTestId('monitoring.device')).find((node) => node.dataset.device === DEV)!;
    fireEvent.click(within(device).getByTestId('monitoring.device.vms-toggle'));
    const vm = screen.getAllByTestId('monitoring.vm').find((node) => node.dataset.vm === 'vm-0a1b2c3d')!;
    expect(within(vm).getByTestId('monitoring.vm.memory-alerts')).toHaveTextContent('Memory alert: memory pressure');
    expect(within(vm).queryByTestId('monitoring.vm.status.memory')).toBeNull();
    expect(within(vm).getByTestId('monitoring.vm.status.cpu')).toHaveTextContent('CPU: enough reserve');
  });
});

describe('rows of the device load', () => {
  it('re-render a row only when its content changed and bound the rendered rows', async () => {
    const w = await orgWorld();
    const now = Date.now();
    const overview = parseOverview(loadOverview(w, now));
    const input = {
      overview,
      mode: 'ram' as const,
      opened: new Set([`sessionvm ${DEV}`, `workvm ${DEV2}`]),
      labels: new Map([[DEV, 'Made-up device']]),
      titles: new Map([[TASK, 'A made-up task']]),
      now,
    };
    const rows = loadRows(input);
    const again = loadRows({ ...input, titles: new Map([[TASK, 'A made-up task']]) });
    const changed = loadRows({ ...input, titles: new Map([[TASK, 'Another made-up task']]) });
    const vm = (list: LoadRow[]) => list.find((row) => row.kind === 'vm')!;
    expect(sameLoadRow(vm(rows), vm(again))).toBe(true);
    expect(sameLoadRow(vm(rows), vm(changed))).toBe(false);
    expect(sameLoadRow(rows[0]!, again[0]!)).toBe(true);
    expect(sameLoadRow(rows[0]!, { ...rows[0]!, extra: 1 } as never)).toBe(false);
    expect(sameLoadRow(vm(rows), { ...vm(rows), tasks: [] } as never)).toBe(false);
    expect(rows.find((row) => row.kind === 'device')).toMatchObject({ label: 'Made-up device' });
    // the second device has no load: no categories, so its open work VMs are not listed
    expect(rows.filter((row) => row.kind === 'part' && row.device === DEV2)).toEqual([]);
    expect(TREE_MAX_ROWS).toBe(200); // the page pages like the monitoring tree
  });

  it('says "none" under an open category of a device without such VMs', async () => {
    const w = await orgWorld();
    const now = Date.now();
    const body = loadOverview(w, now);
    const overview = parseOverview({ ...body, workvms: [] });
    const rows = loadRows({
      overview,
      mode: 'cpu',
      opened: new Set([`workvm ${DEV}`]),
      labels: new Map(),
      titles: new Map(),
      now,
    });
    expect(rows.filter((row) => row.kind === 'none')).toEqual([
      { kind: 'none', key: `n ${DEV} workvm`, device: DEV, part: 'workvm' },
    ]);
  });
});
