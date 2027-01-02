// The list pages of the devices of an organization (06-web.md section 7.3): every device (`/o/:org/devices/all`) with
// the pages the hub reads on scroll, the retired devices of an admin, the open device invitations, their orders over the
// whole list, and every VM on one device (`/o/:org/devices/:device/vms`); and the detail of a device, at most ten
// entries of each opened level with one link to that list.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import type { DeviceNode, MonitoredSession, VmNode } from '../../src/core/monitoring/overview';
import { applyFrame } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import { createInvite } from '../../src/core/org/invites';
import { pageTotal } from '../../src/core/org/pages';
import type { DeviceRow, HubDevice } from '../../src/core/org/devices';
import { setConfig } from '../../src/core/store/slices/config';
import { EMPTY_DIRECTORY } from '../../src/core/tasks/directory';
import { AllDevicesScreen } from '../../src/ui/screens/devices/AllDevicesScreen';
import { detailRows } from '../../src/ui/screens/devices/DeviceDetail';
import { DeviceInvitesScreen } from '../../src/ui/screens/devices/DeviceInvitesScreen';
import { DeviceScreen } from '../../src/ui/screens/devices/DeviceScreen';
import { DeviceVmsScreen, sessionRows, vmRows } from '../../src/ui/screens/devices/DeviceVmsScreen';
import { sessionsKey, type TreeInput, vmsKey } from '../../src/ui/screens/monitoring/tree';
import { idOf } from '../core/log/world';
import { orgWorld, type OrgWorld } from '../core/org/world';
import { mount as mountWorld, names } from './org-world';
import { reach } from './reach';

const routes = [
  { path: '/o/:org/devices/all', element: <AllDevicesScreen /> },
  { path: '/o/:org/devices/invites', element: <DeviceInvitesScreen /> },
  { path: '/o/:org/devices/:device', element: <DeviceScreen /> },
  { path: '/o/:org/devices/:device/vms', element: <DeviceVmsScreen /> },
];

afterEach(() => vi.useRealTimers());

const hubDevice = (id: string, extra: Partial<HubDevice> = {}): HubDevice => ({
  device_id: id,
  kind: 'org',
  state: 'active',
  online: true,
  last_seen_at: '2026-11-21T12:00:00.000Z',
  agent_version: '0.1.0',
  capacity: { vm_memory_budget_mib: 8192, vm_memory_used_mib: 0, pool_ready: 0 },
  capacity_low: false,
  capacity_reasons: [],
  memory_use: { used_mib: 0, budget_mib: 8192, share: 0, short: false, low_below_mib: 819.2 },
  load: null,
  assigned_wgs: [],
  ...extra,
});

/** ada (admin) and bob (member) with the org devices dev1 and dev2, and an overview that lists no device. */
async function world(as: 'ada' | 'bob' = 'ada') {
  const w = await orgWorld({
    as,
    setup: async (log, a) => {
      await log.admitUser(a.ada, a.bob, 'member', {});
      await log.admitDevice(a.ada, a.dev1, [log.defaultWg]);
      await log.admitDevice(a.ada, a.dev2, [log.defaultWg]);
    },
  });
  w.client.on('GET /v1/monitoring/overview', () => ({
    devices: [],
    vms: [],
    sessions: [],
    summary: { capacity_low: 0, memory_alarms: 0, unassigned: 0 },
  }));
  w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  return { w, dev1: w.others.dev1.id, dev2: w.others.dev2.id };
}

const mount = (w: OrgWorld, below: string) =>
  mountWorld(w, routes, `/o/${w.org}/devices/${below}`, { watchMonitoring: () => () => undefined });

const targets = (w: OrgWorld, list: 'devices' | 'invites') =>
  w.client.of(`GET /v1/orgs/${w.org}/${list}`).map((call) => call.target);

const listed = () => screen.getAllByTestId('devices.item').map((node) => node.dataset.device);

/** The end of the list `testId` comes into view: its next page is read. */
const scroll = (testId: string) => reach(screen.getByTestId(`${testId}.older`));

describe('every device', () => {
  it('lists the devices of the loaded pages and reads the next page on scroll, without a control for more', async () => {
    const { w, dev1, dev2 } = await world('bob');
    w.client.on(`GET /v1/orgs/${w.org}/devices`, (_body, target) =>
      String(target).includes('before=')
        ? { devices: [hubDevice(dev1)], next_before: null }
        : { devices: [hubDevice(dev2)], next_before: 'c1' },
    );
    mount(w, 'all');
    await waitFor(() => expect(listed()).toEqual([dev2]));
    expect(targets(w, 'devices')).toEqual([`/v1/orgs/${w.org}/devices?limit=200`]);
    scroll('devices.all.rows');
    await waitFor(() => expect(listed()).toEqual([dev2, dev1]));
    expect(targets(w, 'devices')).toEqual([
      `/v1/orgs/${w.org}/devices?limit=200`,
      `/v1/orgs/${w.org}/devices?before=c1&limit=200`,
    ]);
    // each name leads to the page of its device; a member who is no admin has no filter and no row menu
    expect(within(screen.getAllByTestId('devices.item')[0]!).getByTestId('devices.item.name')).toHaveAttribute(
      'href',
      `/o/${w.org}/devices/${dev2}`,
    );
    expect(screen.queryByText('State', { selector: 'label' })).toBeNull();
    expect(screen.queryByTestId('devices.item.menu.more')).toBeNull();
    expect(screen.queryByRole('button', { name: /load more/i })).toBeNull();
  });

  it('orders every device, not only the read ones', async () => {
    const { w, dev1, dev2 } = await world('bob');
    const busy = { used_mib: 100, budget_mib: 8192, share: 0.01, short: false, low_below_mib: 819.2 };
    w.client.on(`GET /v1/orgs/${w.org}/devices`, (_body, target) =>
      String(target).includes('before=')
        ? { devices: [hubDevice(dev1, { memory_use: busy })], next_before: null }
        : { devices: [hubDevice(dev2)], next_before: 'c1' },
    );
    mount(w, 'all');
    await waitFor(() => expect(listed()).toEqual([dev2]));
    // the order is offered while the hub has a further page; choosing one reads the list to its end
    fireEvent.change(screen.getByTestId('devices.all.sort'), { target: { value: 'capacity' } });
    await waitFor(() => expect(listed()).toEqual([dev1, dev2]));
    expect(targets(w, 'devices')).toContain(`/v1/orgs/${w.org}/devices?before=c1&limit=200`);
  });

  it('orders by every fact of a row, a device the hub does not name last by its presence, memory and contact', async () => {
    const one = await idOf('wg one');
    const w = await orgWorld({
      private: true,
      platformDevices: ['pdev'],
      setup: async (log, a) => {
        await log.batch(a.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
        await log.admitDevice(a.ada, a.dev1, [one]);
        await log.admitDevice(a.ada, a.dev2, [log.defaultWg]);
        await log.batch(a.ada, [{ type: 'device_assign', device: a.pdev.id, wg: log.defaultWg, platform_seq: 2 }]);
      },
    });
    const [dev1, dev2, pdev] = [w.others.dev1.id, w.others.dev2.id, w.others.pdev.id];
    names(w, {}, { [one]: 'Alpha', [w.world.defaultWg]: 'Default' });
    const busy = { used_mib: 100, budget_mib: 8192, share: 0.01, short: false, low_below_mib: 819.2 };
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [
        hubDevice(dev2, { name_hint: 'Zeus', online: false, last_seen_at: '2026-11-20T12:00:00.000Z' }),
        hubDevice(dev1, { name_hint: 'Atlas', memory_use: busy }),
      ],
      next_before: null,
    }));
    mount(w, 'all');
    await waitFor(() => expect(listed()).toEqual([pdev, dev2, dev1]));
    // each step changes the order shown before it
    for (const [sort, order] of [
      ['state', [dev1, dev2, pdev]],
      ['name', [dev1, pdev, dev2]],
      ['capacity', [dev1, dev2, pdev]],
      ['workgroups', [dev1, pdev, dev2]],
      ['seen', [dev1, dev2, pdev]],
      ['kind', [dev2, dev1, pdev]],
      ['newest', [pdev, dev2, dev1]],
    ] as const) {
      fireEvent.change(screen.getByTestId('devices.all.sort'), { target: { value: sort } });
      await waitFor(() => expect(listed(), sort).toEqual(order));
    }
  });

  it('says why the hub answers no list, neither that it loads nor that there is no device', async () => {
    const { w, dev1 } = await world('bob');
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => {
      throw new HubError('forbidden', 403);
    });
    mount(w, 'all');
    expect(await screen.findByTestId('devices.error')).toHaveAttribute('data-code', 'forbidden');
    expect(screen.queryByTestId('devices.loading')).toBeNull();
    expect(screen.queryByTestId('devices.empty')).toBeNull();
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubDevice(dev1)], next_before: null }));
    fireEvent.click(screen.getByTestId('devices.error.retry'));
    await waitFor(() => expect(listed()).toContain(dev1));
    expect(screen.queryByTestId('devices.error')).toBeNull();
  });

  it('removes a retired device from the organization once the admin confirms it', async () => {
    const { w, dev1 } = await world();
    const retired = { at: '2026-12-01T10:00:00.000Z', by: w.me.id, reason: 'broken' };
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: w.world.state.member(dev1) === null ? [] : [hubDevice(dev1, { retired })],
      next_before: null,
    }));
    mount(w, 'all?state=retired');
    fireEvent.click(await screen.findByTestId('devices.retired.menu.more'));
    fireEvent.click(await screen.findByTestId('devices.retired.remove'));
    expect(await screen.findByTestId('devices.unpair')).toBeInTheDocument();
    expect(w.world.state.member(dev1)).not.toBeNull();
    fireEvent.click(screen.getByTestId('devices.unpair.confirm'));
    await waitFor(() => expect(screen.queryByTestId('devices.unpair')).toBeNull());
    expect(w.world.state.member(dev1)).toBeNull();
    await waitFor(() => expect(screen.queryByTestId('devices.retired.item')).toBeNull());
  });

  it.each(['all', 'x', 'x/vms'])('waits for the log of the organization before it shows anything: %s', async (at) => {
    const { w } = await world('bob');
    mountWorld(w, routes, `/o/other/devices/${at}`, { watchMonitoring: () => () => undefined });
    expect(await screen.findByTestId('devices.loading')).toBeInTheDocument();
    expect(screen.queryByTestId('devices.device.not-found')).toBeNull();
    expect(screen.queryByTestId('devices.item')).toBeNull();
  });

  it('shows an admin the retired devices still to remove, filtered by the hub', async () => {
    const { w, dev1 } = await world();
    const retired = { at: '2026-12-01T10:00:00.000Z', by: w.me.id, reason: 'broken' };
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [hubDevice(dev1, { retired })],
      next_before: null,
    }));
    mount(w, 'all?state=retired');
    const row = await screen.findByTestId('devices.retired.item');
    expect(row).toHaveAttribute('data-device', dev1);
    expect(within(row).getByTestId('devices.retired.reason')).toHaveTextContent('broken');
    // the list asks the hub for them alone; the other read is the one that labels an admin's unnamed devices
    expect(targets(w, 'devices').filter((target) => target.includes('retired='))).toEqual([
      `/v1/orgs/${w.org}/devices?retired=only&kind=org&limit=200`,
    ]);
  });

  it('follows a retirement by another person in the full list and in that of the retired ones', async () => {
    const mark = { at: '2026-12-01T10:00:00.000Z', by: '01930003-0000-7000-8000-000000000009', reason: 'sold' };
    for (const [below, shown, after] of [
      ['all', 'devices.item', ['dev2']],
      ['all?state=retired', 'devices.retired.item', ['dev1']],
    ] as const) {
      const { w, dev1, dev2 } = await world();
      vi.useFakeTimers({ toFake: ['setInterval'] });
      let first = hubDevice(dev1);
      w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [first, hubDevice(dev2)], next_before: null }));
      mount(w, below);
      const ids = () => screen.queryAllByTestId(shown).map((node) => node.dataset.device);
      await waitFor(() => expect(targets(w, 'devices').length).toBeGreaterThan(0));
      await waitFor(() => expect(ids()).toHaveLength(below === 'all' ? 2 : 0));
      await act(async () => undefined);
      first = hubDevice(dev1, { online: false, retired: mark });
      act(() => void applyFrame(w.store, 'device_retired', { device_id: dev1 }, 0));
      await waitFor(() => expect(ids()).toEqual(after.map((name) => ({ dev1, dev2 })[name])));
      cleanup();
      vi.useRealTimers();
    }
  });

  it('keeps the retired devices from a member who is no admin', async () => {
    const { w, dev1, dev2 } = await world('bob');
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [hubDevice(dev2), hubDevice(dev1)],
      next_before: null,
    }));
    mount(w, 'all?state=retired');
    await waitFor(() => expect(listed()).toEqual([dev2, dev1]));
    expect(screen.queryByTestId('devices.retired.item')).toBeNull();
  });
});

describe('the open device invitations', () => {
  it('asks the hub for the open ones of devices and says when there is none', async () => {
    const { w } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/invites`, () => ({ invites: [], next_before: null }));
    mount(w, 'invites');
    expect(await screen.findByTestId('devices.invites.empty')).toBeInTheDocument();
    expect(targets(w, 'invites')).toEqual([`/v1/orgs/${w.org}/invites?kind=device&state=open&limit=100`]);
  });

  it('offers its orders while the hub has more, and reads every invitation for one', async () => {
    const { w } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/invites`, (_body, target) => ({
      invites: [],
      next_before: String(target).includes('before=') ? null : 'c1',
    }));
    mount(w, 'invites');
    const sort = await screen.findByTestId('devices.invites-all.sort');
    expect(targets(w, 'invites')).toHaveLength(1);
    fireEvent.change(sort, { target: { value: 'expires' } });
    await waitFor(() => expect(targets(w, 'invites').at(-1)).toContain('before=c1'));
  });

  it('names the workgroups each invitation gives, orders by them and by the expiry, and finds one', async () => {
    const { w } = await world();
    const { defaultWg } = w.world;
    const [one, two] = [await idOf('wg one'), await idOf('wg two')];
    for (const wg of [one, two]) await w.world.batch(w.me, [{ type: 'wg_create', wg, epoch: 1 }]);
    await w.sync();
    names(w, {}, { [defaultWg]: 'Default', [one]: 'One', [two]: 'Two' });
    const invite = async (wgs: string[], hours: number, fill: number) =>
      createInvite(w.context, w.org, {
        request: { kind: 'device', wgs, hours },
        directory: EMPTY_DIRECTORY,
        hubKey: { id: 'hub-test', public_key: 'A'.repeat(43) },
        origin: 'https://hub.example',
        code: () => new Uint8Array(16).fill(fill),
      });
    await invite([one], 24, 3);
    await invite([defaultWg], 72, 4);
    await invite([two], 48, 5);
    await w.sync();
    mount(w, 'invites');
    const labels = () => screen.getAllByTestId('devices.invites.label').map((node) => node.textContent);
    // the newest first; each order below differs from the two others
    await waitFor(() => expect(labels()).toEqual(['Two', 'Default', 'One']));
    const sort = screen.getByTestId('devices.invites-all.sort');
    fireEvent.change(sort, { target: { value: 'workgroups' } });
    await waitFor(() => expect(labels()).toEqual(['Default', 'One', 'Two']));
    // the one that expires first stands first
    fireEvent.change(sort, { target: { value: 'expires' } });
    await waitFor(() => expect(labels()).toEqual(['One', 'Two', 'Default']));
    fireEvent.change(sort, { target: { value: 'newest' } });
    await waitFor(() => expect(labels()).toEqual(['Two', 'Default', 'One']));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'default' } });
    await waitFor(() => expect(labels()).toEqual(['Default']));
  });

  it('says why the first read failed instead of the list', async () => {
    const { w } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/invites`, () => {
      throw new HubError('forbidden', 403);
    });
    mount(w, 'invites');
    expect(await screen.findByTestId('devices.invites.error')).toHaveAttribute('data-code', 'forbidden');
    expect(screen.queryByTestId('lists.loading')).toBeNull();
    expect(screen.queryByTestId('devices.invites.empty')).toBeNull();
    w.client.on(`GET /v1/orgs/${w.org}/invites`, () => ({ invites: [], next_before: null, total: 0 }));
    fireEvent.click(screen.getByTestId('devices.invites.error.retry'));
    expect(await screen.findByTestId('devices.invites.empty')).toBeVisible();
  });

  it('is closed to a member who is no admin, and asks for nothing', async () => {
    const { w } = await world('bob');
    mount(w, 'invites');
    expect(await screen.findByTestId('devices.not-found')).toBeInTheDocument();
    expect(targets(w, 'invites')).toEqual([]);
  });
});

describe('one device', () => {
  it("asks for no whole list on an admin's page of a device; the full list labels the unnamed devices", async () => {
    const { w, dev1 } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubDevice(dev1)], next_before: null }));
    const { router } = mount(w, dev1);
    expect(await screen.findByTestId('devices.device')).toBeInTheDocument();
    const profiles = () => w.client.of(`GET /v1/scopes/${w.org}/events`).length;
    await waitFor(() => expect(profiles()).toBeGreaterThan(0));
    // time for a further read to start
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    const one = `/v1/orgs/${w.org}/devices?device=${dev1}&limit=1`;
    expect(new Set(targets(w, 'devices'))).toEqual(new Set([one]));
    await act(async () => router.navigate(`/o/${w.org}/devices/all`));
    // the list's own read and the one of the labelling job
    const every = `/v1/orgs/${w.org}/devices?limit=200`;
    await waitFor(() => expect(targets(w, 'devices').filter((target) => target === every)).toHaveLength(2));
  });

  it('asks the hub for that device alone, however many are newer', async () => {
    const { w, dev1, dev2 } = await world('bob');
    w.client.on(`GET /v1/orgs/${w.org}/devices`, (_body, target) =>
      String(target).includes(`device=${dev1}`)
        ? { devices: [hubDevice(dev1)], next_before: null }
        : { devices: [hubDevice(dev2)], next_before: 'c1' },
    );
    w.client.on('GET /v1/monitoring/overview', () => ({
      devices: [],
      vms: [],
      sessions: [],
      workvms: [],
      next_before: null,
      total: 0,
    }));
    mount(w, `${dev1}/vms`);
    await waitFor(() => expect(targets(w, 'devices')).toEqual([`/v1/orgs/${w.org}/devices?device=${dev1}&limit=1`]));
    expect(await screen.findByTestId('devices.vms.title')).toBeInTheDocument();
    expect(await screen.findByTestId('devices.vms.none')).toBeInTheDocument();
    const read = w.client.of('GET /v1/monitoring/overview').map((call) => call.target);
    expect(read.some((target) => target.includes('part=device') && target.includes(`device=${dev1}`))).toBe(true);
  });

  it('shows what the retirement of the device affected once the page has it no more (ADR-5845)', async () => {
    const { w, dev1 } = await world();
    setConfig(w.store, { features: { device_retirement: true } } as unknown as PlatformConfig);
    const mark = { at: '2026-12-01T10:00:00.000Z', by: w.me.id, reason: 'sold' };
    let row = hubDevice(dev1);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [row], next_before: null }));
    w.client.on(`POST /v1/platform/devices/${dev1}/retire`, () => {
      row = hubDevice(dev1, { online: false, retired: mark });
      const owed = { platform_decertify: false, org_removal: [w.org] };
      const counts = { sessions: 1, vms: 4 };
      return { device_id: dev1, changed: true, retired: mark, kind: 'org', owner_org: w.org, owed, ...counts };
    });
    mount(w, dev1);
    fireEvent.click(await screen.findByTestId('devices.item.menu.more'));
    fireEvent.click(await screen.findByTestId('devices.item.retire'));
    fireEvent.change(screen.getByTestId('platform-fleet.retire.reason'), { target: { value: 'sold' } });
    fireEvent.click(screen.getByTestId('platform-fleet.retire.understood'));
    fireEvent.click(screen.getByTestId('platform-fleet.retire.dialog.confirm'));
    expect(await screen.findByTestId('devices.device.retired')).toHaveTextContent('This device was retired for good.');
    expect(screen.queryByTestId('devices.device.not-found')).toBeNull();
    expect(screen.getByTestId('platform-fleet.retired.vms')).toHaveTextContent('VMs affected: 4');
  });

  it.each(['', '/vms'])('says at once that another person retired the device it shows: page "%s"', async (below) => {
    const { w, dev1 } = await world('bob');
    vi.useFakeTimers({ toFake: ['setInterval'] }); // no poll: the live frame alone brings the change
    let row = hubDevice(dev1);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [row], next_before: null }));
    mount(w, `${dev1}${below}`);
    await screen.findByTestId(below === '' ? 'devices.device' : 'devices.vms.title');
    await waitFor(() => expect(targets(w, 'devices')).toHaveLength(1));
    await act(async () => undefined);
    row = hubDevice(dev1, {
      online: false,
      retired: { at: '2026-12-01T10:00:00.000Z', by: w.me.id, reason: 'sold' },
    });
    act(() => void applyFrame(w.store, 'device_retired', { device_id: dev1 }, 0));
    expect(await screen.findByTestId('devices.device.retired')).toBeInTheDocument();
    expect(targets(w, 'devices')).toHaveLength(2);
  });

  it.each(['unknown', 'unknown/vms'])(
    'says that a device the organization does not have was not found: %s',
    async (at) => {
      const { w } = await world('bob');
      w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [], next_before: null }));
      mount(w, at);
      expect(await screen.findByTestId('devices.device.not-found')).toBeInTheDocument();
    },
  );
});

describe('the detail beside the page', () => {
  const session = (id: string) => ({ session_id: id, task_id: 't', latest: null }) as unknown as MonitoredSession;
  const vm = (id: string, sessions = 0) =>
    ({
      vm: { vm_id: id, wg_id: null, latest: null },
      sessions: Array.from({ length: sessions }, (_, index) => session(`${id}-s${index}`)),
    }) as unknown as VmNode;
  const node = (vms: VmNode[]) => ({ device: { device_id: 'd1', latest: null }, vms }) as unknown as DeviceNode;
  const input = (device: DeviceNode, opened: string[]): TreeInput => ({
    tree: { devices: [device], vms: [], sessions: [] } as unknown as TreeInput['tree'],
    workvms: [],
    opened: new Set(opened),
    workgroups: new Map(),
    titles: new Map(),
    now: 0,
  });
  const row = { id: 'd1', hub: null } as unknown as DeviceRow;
  const context = { admin: false, toOrg: false, names: new Map<string, string>(), onOpen: () => undefined };
  const twelve = node(Array.from({ length: 12 }, (_, index) => vm(`v${index}`, index === 0 ? 11 : 0)));

  it('shows ten VMs and ten sessions of an opened VM, each level with one link to the list of the VMs', () => {
    const rows = detailRows('o1', row, context, input(twelve, [vmsKey('d1'), sessionsKey('v0')]));
    const kinds = (kind: string) => rows.filter((found) => found.kind === kind);
    expect(kinds('vm')).toHaveLength(10);
    expect(kinds('session')).toHaveLength(10);
    expect(kinds('all')).toMatchObject([
      { total: 11, to: '/o/o1/devices/d1/vms?vm=v0' },
      { total: 12, to: '/o/o1/devices/d1/vms' },
    ]);
    // on the page of the device (`whole`) the VMs are in sight without a click, ten of them as well
    const whole = detailRows('o1', row, { ...context, whole: true }, input(twelve, []));
    expect(whole.map((found) => found.kind)).toEqual(['card', ...Array(10).fill('vm'), 'all']);
  });

  it('names the numbers of the hub for what it did not read', () => {
    const first = twelve.vms[0]!;
    const counted = {
      device: { ...twelve.device, vms_total: 40 },
      vms: [{ vm: { ...first.vm, sessions_total: 30 }, sessions: first.sessions }, ...twelve.vms.slice(1, 10)],
    };
    const rows = detailRows('o1', row, context, input(counted, [vmsKey('d1'), sessionsKey('v0')]));
    expect(rows[0]).toMatchObject({ kind: 'card', count: 40 });
    expect(rows[1]).toMatchObject({ kind: 'vm', count: 30 });
    expect(rows.filter((found) => found.kind === 'all')).toMatchObject([{ total: 30 }, { total: 40 }]);
    // the sessions of an opened VM that are not read yet: neither rows nor "no sessions"
    const unread = { ...counted, vms: [{ ...counted.vms[0]!, sessions: [] }] };
    const waiting = detailRows('o1', row, context, input(unread, [vmsKey('d1'), sessionsKey('v0')]));
    expect(waiting.some((found) => found.kind === 'none' || found.kind === 'session')).toBe(false);
  });

  it('shows every VM on the list page of the device, or every session of one', () => {
    const cut = { most: 10, to: (vm: string | null) => `/vms?vm=${String(vm)}` };
    expect(vmRows(input(twelve, []), cut).map((found) => found.kind)).toEqual(Array(12).fill('vm'));
    // an opened VM shows its first ten sessions and leads to the list of all of them
    const opened = vmRows(input(twelve, [sessionsKey('v0')]), cut);
    expect(opened.filter((found) => found.kind === 'session')).toHaveLength(10);
    expect(opened.filter((found) => found.kind === 'all')).toMatchObject([{ total: 11, to: '/vms?vm=v0' }]);
    const { sessions } = twelve.vms[0]!;
    const one = { ...input(twelve, []), tree: { devices: [], vms: [], sessions } as unknown as TreeInput['tree'] };
    expect(sessionRows(one).map((found) => found.kind)).toEqual(Array(11).fill('session'));
    // a session with more work VMs than its page holds leads to the list of all of them
    const more = { ...sessions[0]!, vm_id: 'v0', workvms_total: 101 };
    const single = { ...one, tree: { devices: [], vms: [], sessions: [more] } as unknown as TreeInput['tree'] };
    const all = { most: 100, to: (on: string | null, of?: string) => `/vms?vm=${String(on)}&session=${String(of)}` };
    expect(sessionRows(single, all).map((found) => found.kind)).toEqual(['session', 'all']);
    expect(sessionRows(single, all)[1]).toMatchObject({ total: 101, to: '/vms?vm=v0&session=v0-s0' });
  });
});

describe('the total of a page', () => {
  it('is the number of the hub, also the one past the bound of its count, and none in another form', () => {
    const total = (value: unknown) => pageTotal({ total: value });
    expect(total(0)).toEqual({ total: 0 });
    expect(total(10_000)).toEqual({ total: 10_000 });
    expect(total(10_001)).toEqual({ total: 10_001 });
    for (const other of [undefined, null, -1, 1.5, '12']) expect(total(other)).toEqual({});
  });
});
