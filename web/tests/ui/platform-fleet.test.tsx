// U-WEB-ui-platform-fleet (screen): the route only for verified platform admins (loading, not available), the category
// "Platform" of the main navigation only for them (ADR-765), every device with its values and its VMs in groups, names only where the admin decrypts them
// ("Private – <name>" for a known member's private org, else the ID with "private" or "Team"), shares only between
// values that fit together, the live reads every 15 s and a failed read – in jsdom against the org world.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import figures from '../../../contracts/fixtures/api/platform-fleet.response/valid/figures.json';
import { VerifiedPlatformLog } from '../../src/core/log/platform';
import { pairKey } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { orgEntry, setPlatform } from '../../src/core/store/slices/orgs';
import { setProfile } from '../../src/core/store/slices/me';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { POLL_MS, PlatformFleetScreen } from '../../src/ui/screens/platform-fleet/PlatformFleetScreen';
import { Nav } from '../../src/ui/shell/Nav';
import { orgWorld, type OrgWorld } from '../core/org/world';
import { deviceJson, sample, vmJson } from '../core/platform/fleet-fixtures';
import { mount, names } from './org-world';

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
];

const GIB = 2 ** 30;
const PRIVATE = '01930001-0000-7000-8000-000000000002';
const TEAM = '01930001-0000-7000-8000-000000000003';
const OWNER = '01930003-0000-7000-8000-000000000001';
const OTHER_DEVICE = '01930014-0000-7000-8000-000000000015';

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

function fleetBody(w: OrgWorld, extra: Record<string, unknown> = {}) {
  return {
    devices: [
      deviceJson({
        org_ids: [w.org, PRIVATE, TEAM],
        org_ids_truncated: true,
        // the hub's counts of the device's VMs per group
        group_counts: { agent: 2, pool: 1, work: 1, ci: 0, stopped: 0, broken: 1 },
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
    // the hub's counts of the whole platform, before any cap
    summary: { devices: 2, online: 1, vms: 5, memory_alarms: 1 },
    ...extra,
  };
}

afterEach(() => {
  vi.useRealTimers();
});

describe('platform overview of devices and VMs', () => {
  it('waits for the platform log and is not available without an admin role', async () => {
    const none = await orgWorld({ noPlatform: true });
    none.context.refreshLog.mockRejectedValueOnce(new Error('offline'));
    mount(none, at, '/platform/fleet');
    expect(screen.getByTestId('platform-fleet.loading')).toBeVisible();
    expect(none.context.refreshLog).not.toHaveBeenCalled();
    act(() => setActiveOrg(none.store, none.org));
    await waitFor(() => expect(none.context.refreshLog).toHaveBeenCalledWith(none.org));
    expect(screen.queryByTestId('shell.nav.platform')).toBeNull();
    const w = await orgWorld();
    role(w, 'support');
    mount(w, at, '/platform/fleet');
    expect(screen.getByTestId('platform-fleet.forbidden')).toBeVisible();
    // neither an admin nor an inviter: no category "Platform" in the main navigation
    expect(screen.queryByTestId('shell.nav.platform')).toBeNull();
    expect(w.client.of('GET /v1/platform/fleet')).toHaveLength(0);
  });

  it('shows every device and its VMs in groups with the names the admin decrypts', async () => {
    const w = await orgWorld();
    role(w, 'operator');
    setProfile(w.store, { orgs: [{ org_id: w.org, default_wg: w.org, private: false }] });
    names(w, { [OWNER]: 'Grace Hopper' }, { [w.org]: 'Research' });
    orgProfile(w, 'DFX');
    w.client.on('GET /v1/platform/fleet', () => fleetBody(w));
    mount(w, at, '/platform/fleet');
    // the category "Platform" of the main navigation leads an admin to its first page and is current on it (ADR-765)
    const platform = screen.getByTestId('shell.nav.platform');
    expect(platform).toHaveAttribute('href', '/platform/fleet');
    expect(platform).toHaveAttribute('aria-current', 'page');
    expect(platform).toHaveTextContent('Platform');
    const devices = await screen.findAllByTestId('platform-fleet.device');
    expect(devices).toHaveLength(2);
    expect(screen.getByTestId('platform-fleet.summary')).toHaveTextContent('2 devices, 1 online, 5 VMs');
    expect(screen.getByTestId('platform-fleet.live')).toHaveTextContent('every 15 s');
    const [studio, other] = devices as [HTMLElement, HTMLElement];
    expect(within(studio).getByTestId('platform-fleet.device.name')).toHaveTextContent('Mac Studio M5 Ultra');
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
    // org names are the admin's own: the hub sent none
    const orgs = within(within(studio).getByTestId('platform-fleet.device.orgs')).getAllByTestId('platform-fleet.org');
    expect(orgs.map((node) => node.dataset.kind)).toEqual(['named', 'private-of', 'team']);
    expect(orgs[0]).toHaveTextContent('DFX');
    expect(orgs[1]).toHaveTextContent('Private – Grace Hopper');
    expect(orgs[2]).toHaveTextContent(`${TEAM} Team`);
    // the hub cut the orgs this device serves: the list says so
    expect(within(studio).getByTestId('platform-fleet.device.orgs-truncated')).toHaveTextContent('and more');
    const groups = within(studio).getAllByTestId('platform-fleet.group');
    expect(groups.map((node) => [node.dataset.group, node.dataset.count])).toEqual([
      ['agent', '2'],
      ['pool', '1'],
      ['work', '1'],
      ['ci', '0'],
      ['stopped', '0'],
      ['broken', '1'],
    ]);
    expect(within(groups[3]!).getByTestId('platform-fleet.group.empty')).toHaveTextContent('as soon as a runner');
    expect(within(groups[4]!).getByTestId('platform-fleet.group.empty')).toHaveTextContent('None.');
    const vm = within(groups[0]!).getAllByTestId('platform-fleet.vm')[0]!;
    expect(within(vm).getByTestId('platform-fleet.vm.size')).toHaveTextContent('4 vCPU · 8.0 GiB RAM · 50 GiB disk');
    // the footprint lies a little above the configured RAM: no share of values that do not fit together
    expect(within(vm).getByTestId('platform-fleet.vm.memory')).toHaveTextContent(
      /^Host \(VM process\)8\.2 GiB of 8\.0 GiB$/,
    );
    // the memory inside the VM decides the light, not the host value
    expect(within(vm).getByTestId('platform-fleet.vm.memory-state')).toHaveTextContent('Memory tight: memory pressure');
    expect(within(vm).getByTestId('platform-fleet.vm.memory-state')).toHaveAttribute('data-alarms', 'pressure');
    expect(within(vm).getByTestId('platform-fleet.vm.memory.inside')).toHaveTextContent('1.0 GiB of 8.0 GiB (12.5%)');
    expect(within(vm).getByTestId('platform-fleet.vm.memory.reserve')).toHaveTextContent('820 MiB always stay free');
    expect(within(vm).getByTestId('platform-fleet.vm.memory.pressure')).toHaveTextContent('some 0.13 % · full 0 %');
    expect(within(vm).getByTestId('platform-fleet.vm.memory.oom')).toHaveTextContent('0');
    expect(within(vm).getByTestId('platform-fleet.vm.memory.swap')).toHaveTextContent('none set up');
    expect(screen.getByTestId('platform-fleet.memory-warning')).toHaveTextContent('1 VM(s) need attention');
    expect(within(vm).getByTestId('platform-fleet.vm.org')).toHaveTextContent('DFX');
    expect(within(vm).getByTestId('platform-fleet.vm.wg')).toHaveTextContent('Research');
    expect(within(vm).getByTestId('platform-fleet.vm.sessions')).toHaveTextContent('2');
    expect(within(vm).getByTestId('platform-fleet.vm.uptime')).toHaveTextContent('1 h');
    const small = within(groups[0]!).getAllByTestId('platform-fleet.vm')[1]!;
    expect(within(small).getByTestId('platform-fleet.vm.size')).toHaveTextContent('– vCPU · 4.0 GiB RAM · – disk');
    expect(within(small).getByTestId('platform-fleet.vm.memory')).toHaveTextContent('1.0 GiB of 4.0 GiB (25%)');
    // without values from inside the VM: no light, and it says so
    expect(within(small).queryByTestId('platform-fleet.vm.memory-state')).toBeNull();
    expect(within(small).getByTestId('platform-fleet.vm.memory.inside')).toHaveTextContent('not measured');
    const pool = within(groups[1]!).getByTestId('platform-fleet.vm');
    expect(within(pool).getByTestId('platform-fleet.vm.org')).toHaveTextContent('none');
    expect(within(pool).getByTestId('platform-fleet.vm.wg')).toHaveTextContent('none');
    const work = within(groups[2]!).getByTestId('platform-fleet.vm');
    expect(within(work).getByTestId('platform-fleet.vm.session')).toHaveTextContent(OWNER);
    expect(within(work).getByTestId('platform-fleet.vm.org')).toHaveTextContent('Private – Grace Hopper');
    expect(within(work).getByTestId('platform-fleet.vm.wg')).toHaveTextContent(TEAM);
    const broken = within(groups[5]!).getByTestId('platform-fleet.vm');
    expect(within(broken).getByTestId('platform-fleet.vm.broken')).toBeVisible();
    // the second device: no name, waiting for certification, offline, never connected, low capacity, owned by an org
    expect(within(other).getByTestId('platform-fleet.device.name')).toHaveTextContent(OTHER_DEVICE);
    expect(within(other).getByTestId('platform-fleet.device.state')).toHaveTextContent('Waiting for certification');
    expect(within(other).getByTestId('platform-fleet.device.online')).toHaveTextContent('Offline');
    expect(within(other).queryByTestId('platform-fleet.device.reachable')).toBeNull();
    expect(within(other).getByTestId('platform-fleet.device.capacity-low')).toBeVisible();
    expect(within(other).getByTestId('platform-fleet.device.last-seen')).toHaveTextContent('Never seen');
    expect(within(other).getByTestId('platform-fleet.device.cpu')).toHaveTextContent('– of 24 cores');
    expect(within(other).getByTestId('platform-fleet.device.orgs')).toHaveTextContent('Belongs to');
    expect(within(other).getByTestId('platform-fleet.org')).toHaveTextContent('Private – Grace Hopper');
    // no task, no title, no text of another org is read: the only hub reads are the overview and the own org's names
    const reads = w.client.calls.map((call) => call.target);
    expect(reads.filter((target) => target.includes('/tasks'))).toEqual([]);
  });

  it('shows an offline device with the last contact time the hub kept, never "Never seen"', async () => {
    const w = await orgWorld();
    role(w, 'operator');
    w.client.on('GET /v1/platform/fleet', () => ({
      devices: [deviceJson({ org_ids: [], online: false, last_seen_at: '2026-11-21T11:58:00.000Z' })],
      vms: [],
      orgs: [],
      summary: { ...EMPTY_SUMMARY, devices: 1, online: 0 },
    }));
    mount(w, at, '/platform/fleet');
    const device = await screen.findByTestId('platform-fleet.device');
    expect(within(device).getByTestId('platform-fleet.device.online')).toHaveTextContent('Offline');
    const seen = within(device).getByTestId('platform-fleet.device.last-seen');
    expect(seen).toHaveTextContent('Last seen');
    expect(seen).not.toHaveTextContent('Never seen');
  });

  it('shows a device without its cores and with an unreachable newest sample', async () => {
    const w = await orgWorld();
    role(w, 'operator');
    const { cpus: _cores, ...noCores } = deviceJson().capacity as Record<string, unknown>;
    w.client.on('GET /v1/platform/fleet', () => ({
      devices: [
        deviceJson({
          org_ids: [],
          capacity: noCores,
          cpu_share: null,
          latest: sample(new Date().toISOString(), { reachable: false }),
        }),
      ],
      vms: [],
      orgs: [],
      summary: { ...EMPTY_SUMMARY, devices: 1, online: 1 },
    }));
    mount(w, at, '/platform/fleet');
    const device = await screen.findByTestId('platform-fleet.device');
    const reachable = within(device).getByTestId('platform-fleet.device.reachable');
    expect(reachable).toHaveAttribute('data-reachable', 'false');
    expect(reachable).toHaveTextContent('Unreachable');
    // no cores reported: the total is none and there is no share
    expect(within(device).getByTestId('platform-fleet.device.cpu')).toHaveTextContent(/^CPU1\.5 of – cores$/);
  });

  it('names what the hub found short (CAPACITY-STATE), for a device without cores that its hub cannot reach', async () => {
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
      latest: sample('2026-12-04T17:58:00.000Z', { reachable: false }),
    });
    // a hub that still names the removed reason `cpu` is read without it (E-70)
    const short = deviceJson({
      device_id: OTHER_DEVICE,
      capacity_low: true,
      capacity_reasons: ['cpu', 'memory'],
      load: { score_pct: 95, cpu_pct: 95, memory_pct: 94, measured_at: '2026-12-04T17:00:00.000Z', fresh: false },
    });
    w.client.on('GET /v1/platform/fleet', () => ({
      devices: [queued, short],
      vms: [],
      orgs: [],
      summary: { ...EMPTY_SUMMARY, devices: 2, online: 2 },
    }));
    mount(w, at, '/platform/fleet');
    const [m6, other] = (await screen.findAllByTestId('platform-fleet.device')) as [HTMLElement, HTMLElement];
    const badge = within(m6).getByTestId('platform-fleet.device.capacity-low');
    // the fleet has no queue line: its badge gives the number
    expect(badge).toHaveTextContent(/^VMs waiting for memory: 2$/);
    expect(badge).toHaveAttribute('data-tone', 'amber');
    expect(within(m6).getByTestId('platform-fleet.device.reachable')).toHaveAttribute('data-reachable', 'false');
    expect(within(m6).getByTestId('platform-fleet.device.cpu')).toHaveTextContent('1.5 of – cores');
    const red = within(other).getByTestId('platform-fleet.device.capacity-low');
    expect(red).toHaveTextContent(/^Capacity low: memory$/);
    // the row names the device's load score beside the warning (ADR-819 section 10): the hub's `load`, through the
    // component of the device card; greyed with its note while the hub does not count the score as fresh
    const load = within(m6).getByTestId('platform-fleet.device.load');
    expect(load).toHaveTextContent(/^Load 59 %$/);
    expect(load).toHaveAttribute('data-load', 'fresh');
    const stale = within(other).getByTestId('platform-fleet.device.load');
    expect(stale).toHaveTextContent(/^Load 95 % · no current measurement$/);
    expect(stale).toHaveAttribute('data-load', 'stale');
    expect(red).toHaveAttribute('data-tone', 'red');
  });

  it('reads the overview again every 15 s while visible, with the network rate and the age', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const w = await orgWorld();
    role(w, 'inviter');
    let reads = 0;
    let answer: 'ok' | 'fail' = 'ok';
    w.client.on('GET /v1/platform/fleet', () => {
      if (answer === 'fail') throw new HubError('unavailable', 503);
      reads += 1;
      const ts = new Date().toISOString();
      // the hub's rates of the newest sample: none yet at the first read, then bytes per second
      const rates = reads === 1 ? {} : { net_rx_rate: 1000, net_tx_rate: 0 };
      return {
        devices: [deviceJson({ org_ids: [], latest: sample(ts, rates) })],
        vms: [],
        orgs: [],
        // the hub counts the whole platform, also beyond its caps
        summary: { devices: 12_000, online: 11_000, vms: 30_000, memory_alarms: 0 },
        devices_truncated: true,
        vms_truncated: true,
        orgs_truncated: true,
      };
    });
    mount(w, at, '/platform/fleet');
    await screen.findByTestId('platform-fleet.device');
    expect(screen.getByTestId('platform-fleet.summary')).toHaveTextContent('12,000 devices, 11,000 online, 30,000 VMs');
    expect(screen.getByTestId('platform-fleet.devices-truncated')).toHaveTextContent('newest 1 devices');
    expect(screen.getByTestId('platform-fleet.vms-truncated')).toBeVisible();
    expect(screen.getByTestId('platform-fleet.orgs-truncated')).toHaveTextContent('shows as a team with its ID');
    expect(screen.getByTestId('platform-fleet.device.orgs')).toHaveTextContent('None');
    expect(screen.getAllByTestId('platform-fleet.group.empty')).toHaveLength(6);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    // the second read gives the hub's rate (the first one only the totals)
    await waitFor(() => expect(screen.getByTestId('platform-fleet.device.network')).not.toHaveTextContent('total'));
    expect(screen.getByTestId('platform-fleet.device.network')).toHaveTextContent('/s');
    expect(w.client.of('GET /v1/platform/fleet').length).toBeGreaterThanOrEqual(2);
    // a hidden page reads nothing; a failed read keeps the last overview and says so
    const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    const before = w.client.of('GET /v1/platform/fleet').length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    expect(w.client.of('GET /v1/platform/fleet')).toHaveLength(before);
    hidden.mockRestore();
    answer = 'fail';
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await waitFor(() => expect(screen.getByTestId('platform-fleet.error')).toHaveAttribute('data-code', 'unavailable'));
    expect(screen.getByTestId('platform-fleet.device')).toBeVisible();
  });

  it('shows the hub’s shares of the shared fixture as they came', async () => {
    // contracts/fixtures/api/platform-fleet.response/valid/figures.json: the hub tests produce it
    const w = await orgWorld();
    role(w, 'operator');
    w.client.on('GET /v1/platform/fleet', () => figures);
    mount(w, at, '/platform/fleet');
    const device = await screen.findByTestId('platform-fleet.device');
    expect(within(device).getByTestId('platform-fleet.device.cpu')).toHaveTextContent('(25%)');
    expect(within(device).getByTestId('platform-fleet.device.memory')).toHaveTextContent('(25%)');
    expect(within(device).getByTestId('platform-fleet.device.disk')).toHaveTextContent('(25%)');
    const agent = within(within(device).getAllByTestId('platform-fleet.group')[0]!).getByTestId('platform-fleet.vm');
    expect(within(agent).getByTestId('platform-fleet.vm.memory')).toHaveTextContent('4.0 GiB of 8.0 GiB (50%)');
    expect(within(agent).getByTestId('platform-fleet.vm.memory.inside')).toHaveTextContent(
      '1.0 GiB of 8.0 GiB (12.5%)',
    );
  });

  it('says when the first read fails and when there is no device', async () => {
    const w = await orgWorld();
    role(w, 'operator');
    let fail = true;
    w.client.on('GET /v1/platform/fleet', () => {
      if (fail) throw new HubError('forbidden', 403);
      return { devices: [], vms: [], orgs: [], summary: EMPTY_SUMMARY };
    });
    mount(w, at, '/platform/fleet');
    expect(screen.getByTestId('platform-fleet.loading-list')).toBeVisible();
    await waitFor(() => expect(screen.getByTestId('platform-fleet.error')).toHaveAttribute('data-code', 'forbidden'));
    expect(screen.queryByTestId('platform-fleet.loading-list')).toBeNull();
    fail = false;
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(await screen.findByTestId('platform-fleet.empty')).toHaveTextContent('No devices yet.');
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
    w.client.on('GET /v1/platform/fleet', () => fleetBody(w));
    mount(w, at, '/platform/fleet');
    await screen.findAllByTestId('platform-fleet.device');
    await waitFor(() => expect(w.context.refreshLog).toHaveBeenCalledWith(unverified));
    // the verified org reads its names (profiles and device labels) once, the other one is never read
    await waitFor(() => expect(w.client.calls.some((call) => call.target.includes(w.org))).toBe(true));
    expect(w.client.calls.some((call) => call.target.includes(unverified))).toBe(false);
    // a group opens and closes like any disclosure
    const summary = screen.getAllByTestId('platform-fleet.group')[3]!.querySelector('summary')!;
    fireEvent.click(summary);
  });
});
