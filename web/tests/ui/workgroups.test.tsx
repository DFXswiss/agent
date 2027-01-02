// U-WEB-ui-workgroups and U-WEB-ui-orgs (screens): the workgroup screen (create with members and devices, rename,
// archive, rights), the org switcher (names, switching, "Create organization" with its refusal), in jsdom against the org world of tests/core/org/world.ts.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { lazy, type ComponentType } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ChunkUnavailable } from '../../src/core/assets/integrity';
import { withEntry } from '../../src/core/log/state';
import { VerifiedLog } from '../../src/core/log/verify';
import { applyFrame } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import { setLog } from '../../src/core/store/slices/orgs';
import { setProfile } from '../../src/core/store/slices/me';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { type CreateOrgDialogProps, OrgSwitcher } from '../../src/ui/shell/header/org-switcher';
import { PICKER_LIMIT } from '../../src/ui/lists/Picker';
import { OutdatedVmsScreen } from '../../src/ui/screens/workgroups/OutdatedVmsScreen';
import { WorkgroupsScreen } from '../../src/ui/screens/workgroups/WorkgroupsScreen';
import { idOf } from '../core/log/world';
import { orgWorld } from '../core/org/world';
import { mount, names } from './org-world';
import derived from '../../../contracts/fixtures/api/workgroup-get.response/valid/derived.json';
import { explained } from './explained';

afterEach(() => vi.useRealTimers());

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

async function wgWorld(options: { as?: 'ada' | 'bob'; private?: boolean } = {}) {
  const one = await idOf('wg one');
  const old = await idOf('wg old');
  const w = await orgWorld({
    ...options,
    platformDevices: ['pdev'],
    setup: async (world, a) => {
      await world.batch(a.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
      await world.batch(a.ada, [{ type: 'wg_create', wg: old, epoch: 1 }]);
      await world.batch(a.ada, [{ type: 'wg_archive', wg: old }]);
      await world.admitUser(a.ada, a.bob, 'member', { [one]: 'read' });
      await world.admitDevice(a.ada, a.dev1, [one]);
      if (options.private) {
        await world.batch(a.ada, [{ type: 'device_assign', device: a.pdev.id, wg: world.defaultWg, platform_seq: 2 }]);
      }
    },
  });
  w.hub.platformAccess = true;
  w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  return { w, one, old };
}

/** What the hub answers for a workgroup with the outdated `vms` on `device`: all of them, or with `outdated` the first
 *  ones, each with its first holds and sessions (LISTS-ADMIN); always with the numbers of all (VM-UPGRADE-SHOWN). */
function outdatedAnswer(device: string, vms: readonly { readonly upgrade: Record<string, unknown> }[], target: string) {
  const most = new URL(target, 'https://hub.example').searchParams.get('outdated');
  const answer = (shown: readonly unknown[]) => ({ devices: [{ device_id: device, online: true, vms: shown }] });
  const lists = ['holds', 'sessions', 'without_state'];
  const shown = (upgrade: Record<string, unknown>, rows: number) =>
    Object.fromEntries(
      Object.entries(upgrade).flatMap(([name, value]) =>
        lists.includes(name)
          ? [
              [name, (value as unknown[]).slice(0, rows)],
              [`${name}_total`, (value as unknown[]).length],
            ]
          : [[name, value]],
      ),
    );
  const count = most === null ? Infinity : Number(most);
  const first = vms.slice(0, count).map((vm) => ({ ...vm, upgrade: shown(vm.upgrade, count) }));
  return most === null ? answer(first) : { ...answer(first), outdated_total: vms.length, members: [] };
}

const RETIRED = { at: '2026-12-12T10:15:30.123Z', by: '01930003-0000-7000-8000-000000000009', reason: 'broken' };

/** A row of the hub's device list with its retirement mark (null: not retired). */
const hubDevice = (id: string, retired: unknown) => ({
  device_id: id,
  kind: 'org',
  state: retired === null ? 'active' : 'removed',
  online: false,
  last_seen_at: null,
  agent_version: '0.1.0',
  capacity: { vm_memory_budget_mib: 1, vm_memory_used_mib: 0, pool_ready: 0 },
  capacity_low: false,
  capacity_reasons: [],
  memory_use: { used_mib: 0, budget_mib: 1, share: 0, short: false, low_below_mib: 0.1 },
  load: null,
  assigned_wgs: [],
  retired,
});

const at = [
  { path: '/o/:org/workgroups', element: <WorkgroupsScreen /> },
  { path: '/o/:org/workgroups/:wg/vms', element: <OutdatedVmsScreen /> },
];

/** Opens the row menu of a workgroup (its actions stand there), unless it is open or the row has none. */
function opened(row: HTMLElement): HTMLElement {
  const more = within(row).queryByTestId('workgroups.item.menu.more');
  if (more !== null && more.getAttribute('aria-expanded') !== 'true') fireEvent.click(more);
  return row;
}

/** The action `id` in the first row menu that offers it. */
function menuItem(id: string): HTMLElement {
  for (const row of screen.getAllByTestId('workgroups.item')) {
    const found = within(opened(row)).queryByTestId(id);
    if (found !== null) return found;
  }
  throw new Error(`no row offers ${id}`);
}

describe('workgroup screen', () => {
  it('lists workgroups with access, devices and flags; readers get no controls', async () => {
    const { w, one, old } = await wgWorld({ as: 'bob' });
    names(w, {}, { [one]: 'One' });
    mount(w, at, `/o/${w.org}/workgroups`);
    const items = screen.getAllByTestId('workgroups.item');
    expect(items.map((item) => item.dataset.wg)).toEqual([w.world.defaultWg, one, old]);
    expect(within(items[1]!).getByTestId('workgroups.item.name')).toHaveTextContent('One');
    expect(within(items[1]!).getByTestId('workgroups.item.access')).toHaveTextContent('Read');
    expect(within(items[1]!).getByTestId('workgroups.item.devices')).toHaveTextContent(/^1\b/);
    expect(within(items[2]!).getByTestId('workgroups.item.archived')).toBeInTheDocument();
    expect(within(items[2]!).getByTestId('workgroups.item.name').tagName).toBe('SPAN');
    expect(screen.queryByTestId('workgroups.create.open')).toBeNull();
    expect(screen.queryByTestId('workgroups.item.rename')).toBeNull();
    // bob writes only the default workgroup, so only there he opens its placement
    expect(
      items
        .filter((item) => within(opened(item)).queryByTestId('workgroups.placement.open') !== null)
        .map((item) => item.dataset.wg),
    ).toEqual([w.world.defaultWg]);
  });

  it('orders the workgroups by name, access and devices', async () => {
    const { w, one, old } = await wgWorld({ as: 'bob' });
    const main = w.world.defaultWg;
    names(w, {}, { [main]: 'Main', [one]: 'Beta', [old]: 'Alpha' });
    mount(w, at, `/o/${w.org}/workgroups`);
    const order = () => screen.getAllByTestId('workgroups.item').map((item) => item.dataset.wg);
    const sortBy = (value: string) =>
      fireEvent.change(screen.getByTestId('workgroups.screen.sort'), { target: { value } });
    // the default workgroup first, the archived one last
    expect(order()).toEqual([main, one, old]);
    sortBy('name');
    expect(order()).toEqual([old, one, main]);
    sortBy('default');
    expect(order()).toEqual([main, one, old]);
    // the words of the access: "No access", "Read", "Write"
    sortBy('access');
    expect(order()).toEqual([old, one, main]);
    // the most devices first; workgroups with the same number keep the order of the list
    sortBy('devices');
    expect(order()).toEqual([one, main, old]);
    // the same orders the other way round
    sortBy('name-reverse');
    expect(order()).toEqual([main, one, old]);
    sortBy('access-reverse');
    expect(order()).toEqual([main, one, old]);
    sortBy('devices-reverse');
    expect(order()).toEqual([main, old, one]);
  });

  it('shows "Automatic" for a workgroup and saves no device (E-78, ADR-075)', async () => {
    const { w, one } = await wgWorld();
    const { dev1 } = w.others;
    // an old default the hub no longer applies (rule E-78): the row and the dialog show "Automatic" only
    const stored = { device_id: dev1.id, vm_id: null };
    let release: () => void = () => undefined;
    const devices = [
      { device_id: dev1.id, online: true, vms: [{ vm_id: 'vm-1a2b3c4d', state: 'running', sessions: 1 }] },
    ];
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, () => ({ devices: [], placement: null }));
    w.client.on(`GET /v1/workgroups/${one}`, async () => {
      await new Promise<void>((resolve) => (release = resolve));
      return { devices, placement: stored, effective_placement: null, default_stale: true };
    });
    let puts = 0;
    w.client.on(`PUT /v1/workgroups/${one}/placement`, (body) => {
      puts += 1;
      if (puts === 1) throw new HubError('unavailable', 503);
      return { placement: null, effective_placement: null, default_stale: false, ...(body as object) };
    });
    names(w, {}, { [one]: 'One' });
    mount(w, at, `/o/${w.org}/workgroups`);
    const row = () => screen.getAllByTestId('workgroups.item').find((item) => item.dataset.wg === one)!;
    const opener = within(opened(row())).getByTestId('workgroups.placement.open');
    expect(opener).toHaveTextContent('Where tasks run');
    act(() => release());
    await waitFor(() => expect(within(row()).getByTestId('workgroups.item.placement')).toHaveTextContent(/^Automatic/));
    expect(within(row()).getByTestId('workgroups.item.placement')).toHaveAttribute('data-device', '');
    // the hub's `default_stale`: the old default is named as no longer applied
    expect(within(row()).getByTestId('workgroups.item.stale')).toHaveTextContent(
      'an old default device is no longer applied',
    );
    fireEvent.click(opener);
    expect(screen.getByTestId('workgroups.placement.loading')).toBeVisible();
    expect(screen.getByTestId('workgroups.placement.save')).toBeDisabled();
    // no field yet: the focus is on "Cancel", not on the (i) that stands before it
    expect(screen.getByTestId('workgroups.placement.info')).toBeEnabled();
    expect(screen.getByTestId('workgroups.placement.cancel')).toHaveFocus();
    act(() => release());
    await waitFor(() => expect(screen.getByTestId('workgroups.placement.vm_per_task')).toBeVisible());
    // no device to choose, also with devices assigned
    expect(screen.queryByTestId('workgroups.placement.device')).toBeNull();
    expect(screen.queryByTestId('workgroups.placement.vm')).toBeNull();
    // saving deletes the old default for good: a warning on the dialog, not behind the (i)
    expect(screen.getByTestId('workgroups.placement.clears')).toHaveTextContent(
      'Careful: an old default device is still stored here. Saving removes it for good, even if you change nothing.',
    );
    expect(explained('workgroups.placement.info')).toBe('The platform chooses the device for every task.');
    fireEvent.click(screen.getByTestId('workgroups.placement.save'));
    await waitFor(() =>
      expect(screen.getByTestId('workgroups.placement.error')).toHaveAttribute('data-code', 'unavailable'),
    );
    fireEvent.click(screen.getByTestId('workgroups.placement.save'));
    await waitFor(() => expect(screen.queryByTestId('workgroups.placement')).toBeNull());
    // saving names no device: it clears the old default
    expect(w.client.of(`PUT /v1/workgroups/${one}/placement`).at(-1)!.body).toEqual({
      device_id: null,
      vm_id: null,
      vm_per_task: false,
    });
  });

  it('warns in German before saving deletes an old default device for good', async () => {
    const { w, one } = await wgWorld();
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, () => ({ devices: [], placement: null }));
    w.client.on(`GET /v1/workgroups/${one}`, () => ({ devices: [], placement: null, default_stale: true }));
    names(w, {}, { [one]: 'One' });
    mount(w, at, `/o/${w.org}/workgroups`, {}, 'de');
    const row = screen.getAllByTestId('workgroups.item').find((item) => item.dataset.wg === one)!;
    fireEvent.click(within(opened(row)).getByTestId('workgroups.placement.open'));
    expect(await screen.findByTestId('workgroups.placement.clears')).toHaveTextContent(
      'Achtung: Hier ist noch ein altes Standardgerät gespeichert. Speichern entfernt es für immer, auch wenn du nichts änderst.',
    );
    expect(explained('workgroups.placement.info')).toBe('Die Plattform wählt das Gerät für jede Aufgabe.');
  });

  it('warns of nothing in German while no old default device is stored', async () => {
    const { w, one } = await wgWorld();
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, () => ({ devices: [], placement: null }));
    w.client.on(`GET /v1/workgroups/${one}`, () => ({ devices: [], placement: null, default_stale: false }));
    names(w, {}, { [one]: 'One' });
    mount(w, at, `/o/${w.org}/workgroups`, {}, 'de');
    const row = screen.getAllByTestId('workgroups.item').find((item) => item.dataset.wg === one)!;
    fireEvent.click(within(opened(row)).getByTestId('workgroups.placement.open'));
    // the dialog has read the workgroup
    expect(await screen.findByTestId('workgroups.placement.vm_per_task')).toBeVisible();
    expect(screen.queryByTestId('workgroups.placement.clears')).toBeNull();
    expect(screen.getByTestId('workgroups.placement')).not.toHaveTextContent('altes Standardgerät');
  });

  it('shows the placement the hub serves, also one that names a device (CONTRIBUTING, database truth)', async () => {
    const { w, one } = await wgWorld();
    const { dev1 } = w.others;
    // a hub of another release that still serves a placement: the row shows it as served, it decides nothing itself
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, () => ({ devices: [], placement: null }));
    w.client.on(`GET /v1/workgroups/${one}`, () => ({
      devices: [{ device_id: dev1.id, online: true, vms: [] }],
      placement: { device_id: dev1.id, vm_id: 'vm-1a2b3c4d' },
      effective_placement: { device_id: dev1.id, vm_id: 'vm-1a2b3c4d' },
      default_stale: false,
    }));
    names(w, {}, { [one]: 'One' });
    mount(w, at, `/o/${w.org}/workgroups`);
    const row = () => screen.getAllByTestId('workgroups.item').find((item) => item.dataset.wg === one)!;
    await waitFor(() =>
      expect(within(row()).getByTestId('workgroups.item.placement')).toHaveTextContent(
        'Device without a name · vm-1a2b3c4d',
      ),
    );
    expect(within(row()).getByTestId('workgroups.item.placement')).toHaveAttribute('data-device', dev1.id);
    expect(within(row()).queryByTestId('workgroups.item.stale')).toBeNull();
  });

  it('shows a served placement on a device without a VM as the device alone', async () => {
    const { w, one } = await wgWorld();
    const { dev1 } = w.others;
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, () => ({ devices: [], placement: null }));
    w.client.on(`GET /v1/workgroups/${one}`, () => ({
      devices: [{ device_id: dev1.id, online: true, vms: [] }],
      placement: { device_id: dev1.id, vm_id: null },
      effective_placement: { device_id: dev1.id, vm_id: null },
      default_stale: false,
    }));
    names(w, {}, { [one]: 'One' });
    mount(w, at, `/o/${w.org}/workgroups`);
    const row = () => screen.getAllByTestId('workgroups.item').find((item) => item.dataset.wg === one)!;
    await waitFor(() =>
      expect(within(row()).getByTestId('workgroups.item.placement')).toHaveTextContent(/^Device without a name$/),
    );
    expect(within(row()).getByTestId('workgroups.item.placement')).toHaveAttribute('data-device', dev1.id);
  });

  it('marks a workgroup as a test workgroup with a VM of its own per task (ADR-112)', async () => {
    const { w, one } = await wgWorld();
    let perTask = false;
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, () => ({ devices: [], placement: null }));
    w.client.on(`GET /v1/workgroups/${one}`, () => ({ devices: [], placement: null, vm_per_task: perTask }));
    w.client.on(`PUT /v1/workgroups/${one}/placement`, (body) => {
      perTask = (body as { vm_per_task: boolean }).vm_per_task;
      return { placement: null, vm_per_task: perTask };
    });
    names(w, {}, { [one]: 'One' });
    mount(w, at, `/o/${w.org}/workgroups`);
    const row = () => screen.getAllByTestId('workgroups.item').find((item) => item.dataset.wg === one)!;
    await waitFor(() => expect(within(row()).getByTestId('workgroups.item.placement')).toBeVisible());
    expect(within(row()).queryByTestId('workgroups.item.vm_per_task')).toBeNull();
    fireEvent.click(within(opened(row())).getByTestId('workgroups.placement.open'));
    const box = await screen.findByTestId('workgroups.placement.vm_per_task');
    expect(box).not.toBeChecked();
    expect(box).toHaveAccessibleName('Test workgroup: a VM of its own per task');
    // no old default is stored: nothing is lost, so nothing warns
    expect(screen.queryByTestId('workgroups.placement.clears')).toBeNull();
    expect(explained('workgroups.placement.info')).toBe('The platform chooses the device for every task.');
    expect(explained('workgroups.placement.vm_per_task.info')).toContain('a fresh VM of the current version');
    fireEvent.click(box);
    expect(box).toBeChecked();
    fireEvent.click(screen.getByTestId('workgroups.placement.save'));
    await waitFor(() => expect(screen.queryByTestId('workgroups.placement')).toBeNull());
    expect(perTask).toBe(true);
    await waitFor(() =>
      expect(within(row()).getByTestId('workgroups.item.vm_per_task')).toHaveTextContent(
        'Test workgroup: a VM of its own per task',
      ),
    );
    fireEvent.click(within(opened(row())).getByTestId('workgroups.placement.open'));
    expect(await screen.findByTestId('workgroups.placement.vm_per_task')).toBeChecked();
  });

  it("lets an admin change the size of the workgroup's session VM and sends it only when changed (ADR-1085 D5)", async () => {
    const { w, one } = await wgWorld();
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, () => ({ devices: [], placement: null }));
    w.client.on(`GET /v1/workgroups/${one}`, () => ({ devices: [], placement: null, session_vm_cpus: 4 }));
    w.client.on(`PUT /v1/workgroups/${one}/placement`, (body) => ({ placement: null, ...(body as object) }));
    names(w, {}, { [one]: 'One' });
    mount(w, at, `/o/${w.org}/workgroups`);
    const row = () => screen.getAllByTestId('workgroups.item').find((item) => item.dataset.wg === one)!;
    await waitFor(() => expect(within(row()).getByTestId('workgroups.item.placement')).toBeVisible());
    fireEvent.click(within(opened(row())).getByTestId('workgroups.placement.open'));
    const select = await screen.findByTestId<HTMLSelectElement>('workgroups.placement.session-vm-cpus');
    expect(select.value).toBe('4');
    // the package and what the size applies to, behind the (i) of the label
    expect(explained('workgroups.placement.session-vm-cpus.info')).toMatch(/^Package: 1 CPU core.*replaced\.$/);
    // chosen and chosen back: the size the hub has, so nothing of it is sent
    fireEvent.change(select, { target: { value: '8' } });
    fireEvent.change(select, { target: { value: '4' } });
    fireEvent.click(screen.getByTestId('workgroups.placement.save'));
    await waitFor(() => expect(screen.queryByTestId('workgroups.placement')).toBeNull());
    expect(w.client.of(`PUT /v1/workgroups/${one}/placement`).at(-1)!.body).toEqual({
      device_id: null,
      vm_id: null,
      vm_per_task: false,
    });
    fireEvent.click(within(opened(row())).getByTestId('workgroups.placement.open'));
    const again = await screen.findByTestId<HTMLSelectElement>('workgroups.placement.session-vm-cpus');
    fireEvent.change(again, { target: { value: '8' } });
    expect(again.value).toBe('8');
    fireEvent.click(screen.getByTestId('workgroups.placement.save'));
    await waitFor(() => expect(screen.queryByTestId('workgroups.placement')).toBeNull());
    expect(w.client.of(`PUT /v1/workgroups/${one}/placement`).at(-1)!.body).toEqual({
      device_id: null,
      vm_id: null,
      vm_per_task: false,
      session_vm_cpus: 8,
    });
  });

  it("shows a member the size of the workgroup's session VM without a choice", async () => {
    const { w } = await wgWorld({ as: 'bob' });
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, () => ({
      devices: [],
      placement: null,
      session_vm_cpus: 2,
    }));
    mount(w, at, `/o/${w.org}/workgroups`);
    fireEvent.click(menuItem('workgroups.placement.open'));
    expect(await screen.findByTestId('workgroups.placement.session-vm-cpus.shown')).toHaveTextContent(/2/);
    expect(screen.queryByTestId('workgroups.placement.session-vm-cpus')).toBeNull();
  });

  it('offers an admin no size while the hub names none (an older hub)', async () => {
    const { w, one } = await wgWorld();
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, () => ({ devices: [], placement: null }));
    w.client.on(`GET /v1/workgroups/${one}`, () => ({ devices: [], placement: null }));
    names(w, {}, { [one]: 'One' });
    mount(w, at, `/o/${w.org}/workgroups`);
    const row = () => screen.getAllByTestId('workgroups.item').find((item) => item.dataset.wg === one)!;
    fireEvent.click(within(opened(row())).getByTestId('workgroups.placement.open'));
    await screen.findByTestId('workgroups.placement.vm_per_task');
    expect(screen.queryByTestId('workgroups.placement.session-vm-cpus')).toBeNull();
    expect(screen.queryByTestId('workgroups.placement.session-vm-cpus.shown')).toBeNull();
  });

  it('says why an outdated VM waits and requests its switch by hand (ADR-093)', async () => {
    const { w, one } = await wgWorld();
    const { dev1 } = w.others;
    const since = '2026-11-25T10:00:00.000Z';
    const s1 = '01930000-0000-7000-8000-0000000000a1';
    const s2 = '01930000-0000-7000-8000-0000000000b2';
    // the hub's `status` and `without_state` go along with every status (KONZEPT E-58): the page derives neither
    const status = (fields: Record<string, unknown>) => ({
      golden_version: 'g2',
      golden_built_at: since,
      state: 'waiting',
      holds: [],
      sessions: [],
      status: 'moves',
      without_state: [],
      ...fields,
    });
    const vms = [
      {
        vm_id: 'vm-aaaaaaaa',
        state: 'running',
        sessions: 1,
        upgrade: status({
          holds: [
            { reason: 'session_active', session_id: s1, since },
            { reason: 'capacity', since },
          ],
          status: 'held',
        }),
      },
      {
        vm_id: 'vm-bbbbbbbb',
        state: 'stopped',
        sessions: 0,
        upgrade: status({ sessions: [s1, s2], sessions_total: 2 }),
      },
      {
        vm_id: 'vm-cccccccc',
        state: 'running',
        sessions: 0,
        upgrade: status({ state: 'switching', status: 'switching' }),
      },
      { vm_id: 'vm-dddddddd', state: 'stopped', sessions: 0, upgrade: status({}) },
      { vm_id: 'vm-eeeeeeee', state: 'running', sessions: 0, upgrade: null },
      {
        vm_id: 'vm-ffffffff',
        state: 'stopped',
        sessions: 0,
        upgrade: status({
          holds: [
            { reason: 'checkpoint_impossible', session_id: s1, since, checkpoint_at: '2026-11-24T08:00:00.000Z' },
            { reason: 'checkpoint_impossible', session_id: s2, since },
          ],
          sessions: [s1, s2],
          status: 'held',
          without_state: [
            { session_id: s1, checkpoint_at: '2026-11-24T08:00:00.000Z' },
            { session_id: s2, checkpoint_at: null },
          ],
        }),
      },
      // the shared fixture (the hub tests produce it, the agent tool prints it)
      derived.devices[0]!.vms[0]!,
    ];
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, () => ({ devices: [], placement: null }));
    w.client.on(`GET /v1/workgroups/${one}`, () => ({ devices: [{ device_id: dev1.id, online: true, vms }] }));
    let posts = 0;
    w.client.on(`POST /v1/workgroups/${one}/vms/vm-bbbbbbbb/switch`, () => {
      posts += 1;
      if (posts === 1) throw new HubError('forbidden', 403);
      return { requested: true, requested_at: since, upgrade: vms[1]!.upgrade };
    });
    w.client.on(`POST /v1/workgroups/${one}/vms/vm-dddddddd/switch`, () => ({
      requested: false,
      requested_at: null,
      upgrade: null,
    }));
    names(w, {}, { [one]: 'One' });
    mount(w, at, `/o/${w.org}/workgroups`);
    const row = () => screen.getAllByTestId('workgroups.item').find((item) => item.dataset.wg === one)!;
    await waitFor(() => expect(within(row()).getAllByTestId('workgroups.vm-switch.item')).toHaveLength(6));
    const item = (vm: string) =>
      within(row())
        .getAllByTestId('workgroups.vm-switch.item')
        .find((node) => node.dataset.vm === vm)!;
    // "Switch now" of a VM is an item of the workgroup's row menu
    const switchNow = (vm: string) => {
      const more = within(row()).getByTestId('workgroups.item.menu.more');
      if (more.getAttribute('aria-expanded') !== 'true') fireEvent.click(more);
      return (
        within(row())
          .queryAllByTestId('workgroups.vm-switch.open')
          .find((node) => node.dataset.action === `vm-switch-${vm}`) ?? null
      );
    };
    expect(item('vm-aaaaaaaa')).toHaveAttribute('data-status', 'held');
    expect(item('vm-aaaaaaaa')).toHaveTextContent('vm-aaaaaaaa: a new version is available (g2).');
    const holds = within(item('vm-aaaaaaaa')).getAllByTestId('workgroups.vm-switch.hold');
    expect(holds.map((node) => node.dataset.reason)).toEqual(['session_active', 'capacity']);
    expect(holds[0]).toHaveTextContent('Session 000000a1 is working since');
    expect(holds[1]).toHaveTextContent('The device has no room for the new VM yet (since');
    expect(item('vm-bbbbbbbb')).toHaveTextContent('It moves to the new version as soon as its sessions are paused.');
    expect(item('vm-cccccccc')).toHaveTextContent('It is switching to the new version now.');
    expect(switchNow('vm-cccccccc')).toBeNull();
    // the preview: which paused sessions move along; a refusal is shown, then the request is stored
    fireEvent.click(switchNow('vm-bbbbbbbb')!);
    expect(screen.getByTestId('workgroups.vm-switch.dialog.sessions')).toHaveTextContent(
      'Paused sessions that move along: 2 (000000a1, 000000b2)',
    );
    // without the hub's number the page names the sessions and counts none (KONZEPT E-101)
    fireEvent.click(screen.getByTestId('workgroups.vm-switch.dialog.cancel'));
    fireEvent.click(switchNow('vm-ffffffff')!);
    expect(screen.getByTestId('workgroups.vm-switch.dialog.sessions')).toHaveTextContent(
      /^Paused sessions that move along: 000000a1, 000000b2$/,
    );
    fireEvent.click(screen.getByTestId('workgroups.vm-switch.dialog.cancel'));
    fireEvent.click(switchNow('vm-bbbbbbbb')!);
    // the confirmation opens on "Cancel", not on the (i) that stands before it
    expect(screen.getByTestId('workgroups.vm-switch.dialog.cancel')).toHaveFocus();
    // what happens to the sessions stands in the dialog, how the platform does it behind the (i)
    expect(screen.getByTestId('workgroups.vm-switch.dialog')).toHaveTextContent('continue from their saved state');
    expect(explained('workgroups.vm-switch.dialog.info')).toContain('A VM with a working session is never switched.');
    fireEvent.click(screen.getByTestId('workgroups.vm-switch.dialog.confirm'));
    await waitFor(() =>
      expect(screen.getByTestId('workgroups.vm-switch.dialog.error')).toHaveAttribute('data-code', 'forbidden'),
    );
    const reads = w.client.of(`GET /v1/workgroups/${one}`).length;
    fireEvent.click(screen.getByTestId('workgroups.vm-switch.dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('workgroups.vm-switch.dialog')).toBeNull());
    expect(w.client.of(`POST /v1/workgroups/${one}/vms/vm-bbbbbbbb/switch`).at(-1)!.body).toEqual({});
    await waitFor(() => expect(w.client.of(`GET /v1/workgroups/${one}`).length).toBeGreaterThan(reads));
    await waitFor(() =>
      expect(within(item('vm-bbbbbbbb')).getByTestId('workgroups.vm-switch.requested')).toHaveTextContent(
        'Switch requested at',
      ),
    );
    // a VM that turned out current: nothing requested, no line
    fireEvent.click(switchNow('vm-dddddddd')!);
    expect(screen.getByTestId('workgroups.vm-switch.dialog.sessions')).toHaveTextContent(
      'No paused session moves along.',
    );
    fireEvent.click(screen.getByTestId('workgroups.vm-switch.dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('workgroups.vm-switch.dialog')).toBeNull());
    expect(within(item('vm-dddddddd')).queryByTestId('workgroups.vm-switch.requested')).toBeNull();
    // HOT-24: sessions that can never be saved on this VM hold it; the confirmation names what continues without it
    const never = within(item('vm-ffffffff')).getAllByTestId('workgroups.vm-switch.hold');
    expect(never.map((node) => node.dataset.reason)).toEqual(['checkpoint_impossible', 'checkpoint_impossible']);
    expect(never[0]).toHaveTextContent('Session 000000a1 cannot be saved on this VM');
    expect(never[0]).toHaveTextContent('The VM stays on its version until you switch it by hand');
    expect(screen.queryByTestId('workgroups.vm-switch.dialog.without')).toBeNull();
    fireEvent.click(switchNow('vm-ffffffff')!);
    expect(screen.getByTestId('workgroups.vm-switch.dialog.without')).toHaveTextContent(
      'Continue without the state of this VM',
    );
    const without = screen.getAllByTestId('workgroups.vm-switch.dialog.without.item');
    expect(without[0]).toHaveTextContent('Session 000000a1: from its save of');
    expect(without[1]).toHaveTextContent('Session 000000b2: fresh – it reads the messages of its task');
    fireEvent.click(screen.getByText('Cancel'));
    // the shared fixture renders exactly its hub status and its sessions without state
    const shared = derived.devices[0]!.vms[0]!;
    expect(item(shared.vm_id)).toHaveAttribute('data-status', shared.upgrade.status);
    fireEvent.click(switchNow(shared.vm_id)!);
    expect(screen.getAllByTestId('workgroups.vm-switch.dialog.without.item')).toHaveLength(
      shared.upgrade.without_state.length,
    );
  });

  it('leads to all outdated VMs while the hub names no number of them, and only when there are more', async () => {
    const { w, one } = await wgWorld();
    const { dev1 } = w.others;
    const upgrade = {
      golden_version: 'g2',
      golden_built_at: '2026-11-25T10:00:00.000Z',
      state: 'waiting',
      holds: [],
      sessions: [],
      status: 'moves',
      without_state: [],
    };
    const vms = Array.from({ length: 11 }, (_, i) => ({
      vm_id: `vm-${String(i).padStart(8, '0')}`,
      state: 'stopped',
      sessions: 0,
      upgrade,
    }));
    // between a change and its count: the first ten VMs, more of them, and no number
    const uncounted = (rows: typeof vms, more: boolean) => (_body: unknown, target: unknown) => ({
      ...outdatedAnswer(dev1.id, rows, String(target)),
      outdated_total: undefined,
      outdated_more: more,
    });
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, uncounted(vms.slice(0, 10), false));
    w.client.on(`GET /v1/workgroups/${one}`, uncounted(vms, true));
    names(w, {}, { [one]: 'One' });
    mount(w, at, `/o/${w.org}/workgroups`);
    const row = (wg: string) => screen.getAllByTestId('workgroups.item').find((item) => item.dataset.wg === wg)!;
    for (const wg of [one, w.world.defaultWg]) {
      await waitFor(() => expect(within(row(wg)).getAllByTestId('workgroups.vm-switch.item')).toHaveLength(10));
    }
    const all = within(row(one)).getByTestId('workgroups.vm-switch.all.show-all');
    expect(all).toHaveTextContent(/^Show all$/);
    expect(all).toHaveAttribute('href', `/o/${w.org}/workgroups/${one}/vms`);
    expect(within(row(w.world.defaultWg)).queryByTestId('workgroups.vm-switch.all.show-all')).toBeNull();
  });

  it('shows ten outdated VMs, holds and sessions, and leads to the list page of all of them', async () => {
    const { w, one } = await wgWorld();
    const { dev1 } = w.others;
    const since = '2026-11-25T10:00:00.000Z';
    const sessions = Array.from({ length: 12 }, (_, i) => `01930000-0000-7000-8000-0000000000${10 + i}`);
    const vms = Array.from({ length: 11 }, (_, i) => ({
      vm_id: `vm-${String(i).padStart(8, '0')}`,
      state: 'stopped',
      sessions: 0,
      upgrade: {
        golden_version: 'g2',
        golden_built_at: since,
        state: 'waiting',
        holds: i === 0 ? sessions.map((session_id) => ({ reason: 'checkpoint_impossible', session_id, since })) : [],
        sessions: i === 0 ? sessions : [],
        status: i === 0 ? 'held' : 'moves',
        without_state: i === 0 ? sessions.map((session_id) => ({ session_id, checkpoint_at: null })) : [],
      },
    }));
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, () => ({ devices: [], placement: null }));
    const read = `GET /v1/workgroups/${one}`;
    w.client.on(read, (_body, target) => outdatedAnswer(dev1.id, vms, String(target)));
    names(w, {}, { [one]: 'One' });
    mount(w, at, `/o/${w.org}/workgroups`);
    const row = () => screen.getAllByTestId('workgroups.item').find((item) => item.dataset.wg === one)!;
    await waitFor(() => expect(within(row()).getAllByTestId('workgroups.vm-switch.item')).toHaveLength(10));
    // the row reads no more than it shows
    expect(w.client.of(read).map((call) => call.target)).toEqual([`/v1/workgroups/${one}?outdated=10`]);
    const page = `/o/${w.org}/workgroups/${one}/vms`;
    const all = within(row()).getByTestId('workgroups.vm-switch.all.show-all');
    expect(all).toHaveTextContent('Show all 11');
    expect(all).toHaveAttribute('href', page);
    expect(within(row()).getAllByTestId('workgroups.vm-switch.hold')).toHaveLength(10);
    const holds = within(row()).getByTestId('workgroups.vm-switch.holds.show-all');
    expect(holds).toHaveTextContent('Show all 12');
    expect(holds).toHaveAttribute('href', `${page}?vm=vm-00000000&kind=held`);
    // the number of the link is what the page shows: the holds, not the VM's sessions as well
    fireEvent.click(holds);
    await waitFor(() => expect(screen.getAllByTestId('workgroups.vms.item')).toHaveLength(12));
    expect(screen.getAllByTestId('workgroups.vms.item').map((item) => item.dataset.kind)).toEqual(
      Array(12).fill('held'),
    );
    fireEvent.click(screen.getByTestId('workgroups.vms.back'));
    await waitFor(() => expect(within(row()).getAllByTestId('workgroups.vm-switch.item')).toHaveLength(10));
    // the confirmation of the switch: ten sessions of each kind, the number of all of them and the way there
    fireEvent.click(within(row()).getByTestId('workgroups.item.menu.more'));
    fireEvent.click(within(row()).getAllByTestId('workgroups.vm-switch.open')[0]!);
    expect(screen.getByTestId('workgroups.vm-switch.dialog.sessions')).toHaveTextContent(/move along: 12 \(.*, …\)/);
    expect(screen.getByTestId('workgroups.vm-switch.dialog.sessions.all.show-all')).toHaveAttribute(
      'href',
      `${page}?vm=vm-00000000&kind=moves`,
    );
    expect(screen.getAllByTestId('workgroups.vm-switch.dialog.without.item')).toHaveLength(10);
    const without = screen.getByTestId('workgroups.vm-switch.dialog.without.all.show-all');
    expect(without).toHaveAttribute('href', `${page}?vm=vm-00000000&kind=without`);
    fireEvent.click(without);
    // the list page keeps the VM and the kind; without them it lists everything of every VM
    await waitFor(() => expect(screen.getAllByTestId('workgroups.vms.item')).toHaveLength(12));
    expect(screen.getAllByTestId('workgroups.vms.item')[0]).toHaveTextContent('fresh – it reads the messages');
    // "Switch now" stands on the first row of the VM the filter shows
    expect(screen.getAllByTestId('workgroups.vms.menu.more')).toHaveLength(1);
    expect(screen.getByTestId('workgroups.vms.back')).toHaveAttribute('href', `/o/${w.org}/workgroups`);
    expect(w.client.of(read).at(-1)!.target).toBe(`/v1/workgroups/${one}`);
    // "Switch now" of the VM the row no longer names, once per VM
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    const last = () => screen.getAllByTestId('workgroups.vms.item').filter((item) => item.dataset.vm === 'vm-00000010');
    await waitFor(() => expect(last()).toHaveLength(1));
    const route = `POST /v1/workgroups/${one}/vms/vm-00000010/switch`;
    w.client.on(route, () => ({ requested: true, requested_at: since, upgrade: vms[10]!.upgrade }));
    const reads = w.client.of(read).length;
    fireEvent.click(within(last()[0]!).getByTestId('workgroups.vms.menu.more'));
    fireEvent.click(within(last()[0]!).getByTestId('workgroups.vm-switch.open'));
    expect(screen.getByTestId('workgroups.vm-switch.dialog.sessions')).toBeVisible();
    fireEvent.click(screen.getByTestId('workgroups.vm-switch.dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('workgroups.vm-switch.dialog')).toBeNull());
    expect(w.client.of(route)[0]!.body).toEqual({});
    // the list is read again
    await waitFor(() => expect(w.client.of(read)).toHaveLength(reads + 1));
  });

  it('closes the confirmation on the list page when a link in it leads to other filters', async () => {
    const { w, one } = await wgWorld();
    const since = '2026-11-25T10:00:00.000Z';
    const sessions = Array.from({ length: 12 }, (_, i) => `01930000-0000-7000-8000-0000000000${10 + i}`);
    const upgrade = {
      golden_version: 'g2',
      golden_built_at: since,
      state: 'waiting',
      holds: [],
      sessions,
      status: 'moves',
      without_state: [],
    };
    const vms = [{ vm_id: 'vm-aaaaaaaa', state: 'stopped', sessions: 0, upgrade }];
    w.client.on(`GET /v1/workgroups/${one}`, (_body, target) => outdatedAnswer(w.others.dev1.id, vms, String(target)));
    mount(w, at, `/o/${w.org}/workgroups/${one}/vms`);
    await waitFor(() => expect(screen.getAllByTestId('workgroups.vms.item')).toHaveLength(13));
    // the menu stands on the first row of the VM only
    expect(screen.getAllByTestId('workgroups.vms.menu.more')).toHaveLength(1);
    fireEvent.click(screen.getByTestId('workgroups.vms.menu.more'));
    fireEvent.click(screen.getByTestId('workgroups.vm-switch.open'));
    fireEvent.click(screen.getByTestId('workgroups.vm-switch.dialog.sessions.all.show-all'));
    await waitFor(() => expect(screen.getAllByTestId('workgroups.vms.item')).toHaveLength(12));
    expect(screen.queryByTestId('workgroups.vm-switch.dialog')).toBeNull();
    // a search that leaves one later row of the VM leaves "Switch now" with it
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: sessions[11]! } });
    await waitFor(() => expect(screen.getAllByTestId('workgroups.vms.item')).toHaveLength(1));
    expect(screen.getAllByTestId('workgroups.vms.menu.more')).toHaveLength(1);
  });

  it('keeps the VMs of the list page when they cannot be read again, and shows none of another workgroup', async () => {
    const { w, one } = await wgWorld();
    const since = '2026-11-25T10:00:00.000Z';
    const upgrade = {
      golden_version: 'g2',
      golden_built_at: since,
      state: 'waiting',
      holds: [{ reason: 'capacity', since }],
      sessions: [],
      status: 'held',
      without_state: [],
    };
    const vms = [
      { vm_id: 'vm-aaaaaaaa', state: 'running', sessions: 0, upgrade },
      {
        vm_id: 'vm-bbbbbbbb',
        state: 'running',
        sessions: 0,
        upgrade: { ...upgrade, holds: [], state: 'switching', status: 'switching' },
      },
    ];
    let failing = false;
    w.client.on(`GET /v1/workgroups/${one}`, () => {
      if (failing) throw new HubError('unavailable', 503);
      return { devices: [{ device_id: w.others.dev1.id, online: true, vms }] };
    });
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, () => {
      throw new HubError('unavailable', 503);
    });
    const route = `POST /v1/workgroups/${one}/vms/vm-aaaaaaaa/switch`;
    w.client.on(route, () => ({ requested: true, requested_at: since, upgrade }));
    const { router } = mount(w, at, `/o/${w.org}/workgroups/${one}/vms`);
    const shown = () => screen.queryAllByTestId('workgroups.vms.item').map((item) => item.dataset.vm);
    await waitFor(() => expect(shown()).toEqual(['vm-aaaaaaaa', 'vm-bbbbbbbb']));
    // a hold of no session names none; a VM that switches already offers no "Switch now"
    const [held, switching] = screen.getAllByTestId('workgroups.vms.item');
    expect(held).toHaveTextContent('The device has no room for the new VM yet (since');
    expect(within(switching!).queryByTestId('workgroups.vms.menu.more')).toBeNull();
    const openDialog = () => {
      fireEvent.click(within(held!).getByTestId('workgroups.vms.menu.more'));
      fireEvent.click(within(held!).getByTestId('workgroups.vm-switch.open'));
    };
    // "Cancel" closes the confirmation and asks for nothing
    openDialog();
    fireEvent.click(screen.getByTestId('workgroups.vm-switch.dialog.cancel'));
    expect(screen.queryByTestId('workgroups.vm-switch.dialog')).toBeNull();
    expect(w.client.of(route)).toHaveLength(0);
    // the read after a switch fails: the VMs stay, the failure stands above them
    failing = true;
    openDialog();
    fireEvent.click(screen.getByTestId('workgroups.vm-switch.dialog.confirm'));
    expect(await screen.findByTestId('workgroups.vms.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(w.client.of(route)).toHaveLength(1);
    expect(shown()).toEqual(['vm-aaaaaaaa', 'vm-bbbbbbbb']);
    failing = false;
    fireEvent.click(screen.getByTestId('workgroups.vms.reload'));
    await waitFor(() => expect(screen.queryByTestId('workgroups.vms.failed')).toBeNull());
    // the page of another workgroup shows its own failure, never the VMs read before
    await act(() => router.navigate(`/o/${w.org}/workgroups/${w.world.defaultWg}/vms`));
    expect(await screen.findByTestId('workgroups.vms.failed')).toBeVisible();
    expect(shown()).toEqual([]);
  });

  it('says that no VM of the workgroup is outdated, or why the list could not be read', async () => {
    const { w, one } = await wgWorld();
    let failing = true;
    w.client.on(`GET /v1/workgroups/${one}`, () => {
      if (failing) throw new HubError('unavailable', 503);
      return { devices: [], placement: null };
    });
    mount(w, at, `/o/${w.org}/workgroups/${one}/vms`);
    expect(screen.getByTestId('workgroups.vms.loading')).toBeVisible();
    expect(await screen.findByTestId('workgroups.vms.failed')).toHaveAttribute('data-code', 'unavailable');
    failing = false;
    fireEvent.click(screen.getByTestId('workgroups.vms.reload'));
    expect(await screen.findByTestId('workgroups.vms.empty')).toBeVisible();
    expect(screen.queryByTestId('workgroups.vms.failed')).toBeNull();
  });

  it.each([
    [
      'en',
      [
        'Session 000000a1 has work git does not hold',
        'A commit does not save files outside a repository: move them into one first, or delete them.',
        'when the session ends, everything that is only in its workspace is lost for good, also the files outside a',
        'A commit that is not pushed is on GitHub already, but no branch names it, so it is not safe for good.',
      ],
      'or end the session',
    ],
    [
      'de',
      [
        'Session 000000a1 hat Arbeit, die Git nicht hält',
        'Dateien ausserhalb eines Repositorys sichert ein Commit nicht: Lege sie vorher in ein Repository oder lösche sie.',
        'Endet die Session, ist alles für immer verloren, was nur in ihrem Arbeitsverzeichnis steht, auch die Dateien',
        'Ein Commit ohne Push liegt schon bei GitHub, aber kein Branch nennt ihn, darum ist er nicht dauerhaft gesichert.',
      ],
      'oder beende die Session',
    ],
  ] as const)('says how to save work git does not hold and what is lost (%s)', async (locale, said, wayOut) => {
    const { w, one } = await wgWorld();
    const since = '2026-11-25T10:00:00.000Z';
    const upgrade = {
      golden_version: 'g2',
      golden_built_at: since,
      state: 'waiting',
      holds: [{ reason: 'workspace_incomplete', session_id: '01930000-0000-7000-8000-0000000000a1', since }],
      sessions: [],
      status: 'held',
      without_state: [],
    };
    const vms = [{ vm_id: 'vm-aaaaaaaa', state: 'stopped', sessions: 0, upgrade }];
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, () => ({ devices: [], placement: null }));
    w.client.on(`GET /v1/workgroups/${one}`, () => ({
      devices: [{ device_id: w.others.dev1.id, online: true, vms }],
    }));
    mount(w, at, `/o/${w.org}/workgroups`, {}, locale);
    const hold = await screen.findByTestId('workgroups.vm-switch.hold');
    expect(hold).toHaveAttribute('data-reason', 'workspace_incomplete');
    for (const words of said) expect(hold).toHaveTextContent(words);
    // the end of the session is no equal way out of unsaved work
    expect(hold).not.toHaveTextContent(wayOut);
  });

  it('says loading before the log and not found for a non-member', async () => {
    const { w } = await wgWorld();
    mount(w, at, `/o/other/workgroups`);
    expect(screen.getByTestId('workgroups.loading')).toBeInTheDocument();
    const gone = await wgWorld({ as: 'bob' });
    await gone.w.world.batch(gone.w.others.bob, [{ type: 'remove', subject: gone.w.others.bob.id }]);
    await gone.w.sync();
    mount(gone.w, at, `/o/${gone.w.org}/workgroups`);
    expect(screen.getByTestId('workgroups.not-found')).toBeInTheDocument();
  });

  it('creates a workgroup with members and devices, renames and archives it', async () => {
    const { w } = await wgWorld({ private: true });
    const { bob, dev1, pdev } = w.others;
    mount(w, at, `/o/${w.org}/workgroups`);
    fireEvent.click(screen.getByTestId('workgroups.create.open'));
    expect(screen.getByTestId('workgroups.create.confirm')).toBeDisabled();
    fireEvent.change(screen.getByTestId('workgroups.create.name'), { target: { value: 'Research' } });
    const member = screen.getByTestId(`workgroups.create.member.${bob.id}`);
    fireEvent.change(member, { target: { value: 'write' } });
    fireEvent.change(member, { target: { value: '' } });
    fireEvent.change(member, { target: { value: 'read' } });
    expect(screen.getByTestId(`workgroups.create.device.${pdev.id}`).parentElement).toHaveTextContent(
      'Platform device',
    );
    expect(screen.getByTestId(`workgroups.create.device.${dev1.id}`).parentElement).toHaveTextContent(/^Device/);
    fireEvent.click(screen.getByTestId(`workgroups.create.device.${dev1.id}`));
    fireEvent.click(screen.getByTestId(`workgroups.create.device.${pdev.id}`));
    fireEvent.click(screen.getByTestId(`workgroups.create.device.${pdev.id}`));
    fireEvent.click(screen.getByTestId('workgroups.create.confirm'));
    await waitFor(() => expect(screen.queryByTestId('workgroups.create')).toBeNull());
    const state = w.world.state;
    const created = [...state.workgroups.keys()].at(-1)!;
    expect(state.wgAccess(bob.id, created)).toBe('read');
    expect(state.assigned(dev1.id, created)).toBe(true);
    expect(state.assigned(pdev.id, created)).toBe(false);
    // the new row (no name read yet) – rename
    const row = () => screen.getAllByTestId('workgroups.item').find((item) => item.dataset.wg === created)!;
    expect(within(row()).getByTestId('workgroups.item.name')).toHaveTextContent('Workgroup');
    fireEvent.click(within(opened(row())).getByTestId('workgroups.item.rename'));
    expect(screen.getByTestId('workgroups.rename.name')).toHaveValue('');
    fireEvent.change(screen.getByTestId('workgroups.rename.name'), { target: { value: 'Renamed' } });
    fireEvent.click(screen.getByTestId('workgroups.rename.confirm'));
    await waitFor(() => expect(screen.queryByTestId('workgroups.rename')).toBeNull());
    expect(w.ingested.at(-1)!.items).toHaveLength(1);
    // archive
    fireEvent.click(within(opened(row())).getByTestId('workgroups.item.archive'));
    fireEvent.click(screen.getByTestId('workgroups.archive.confirm'));
    await waitFor(() => expect(within(row()).getByTestId('workgroups.item.archived')).toBeInTheDocument());
    expect(w.world.state.writable(created)).toBe(false);
  });

  it('leaves a retired device out of the device counts and the device choices (ADR-1006 C6)', async () => {
    const { w, one } = await wgWorld({ private: true });
    const { dev1, pdev } = w.others;
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [hubDevice(dev1.id, RETIRED), hubDevice(pdev.id, null)],
    }));
    mount(w, at, `/o/${w.org}/workgroups`);
    const row = (wg: string) => screen.getAllByTestId('workgroups.item').find((item) => item.dataset.wg === wg)!;
    await waitFor(() => expect(within(row(one)).getByTestId('workgroups.item.devices')).toHaveTextContent(/^0\b/));
    expect(within(row(w.world.defaultWg)).getByTestId('workgroups.item.devices')).toHaveTextContent(/^1\b/);
    fireEvent.click(screen.getByTestId('workgroups.create.open'));
    expect(screen.queryByTestId(`workgroups.create.device.${dev1.id}`)).toBeNull();
    expect(screen.getByTestId(`workgroups.create.device.${pdev.id}`)).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('workgroups.create.cancel'));
    // a log change reads the list again; a failed read keeps what was read before
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => {
      throw new HubError('unavailable', 503);
    });
    await w.world.batch(w.me, [{ type: 'wg_create', wg: await idOf('wg later'), epoch: 1 }]);
    act(() => setLog(w.store, w.org, w.world.log!));
    await waitFor(() => expect(w.client.of(`GET /v1/orgs/${w.org}/devices`)).toHaveLength(2));
    await act(async () => undefined);
    expect(within(row(one)).getByTestId('workgroups.item.devices')).toHaveTextContent(/^0\b/);
  });

  it.each([
    ['device_retired', (id: string): unknown => ({ device_id: id })],
    ['resync', (): unknown => ({ reason: 'buffer_overflow' })],
  ])('counts a device another person retired no more at once on the frame %s', async (type, data) => {
    const { w, one } = await wgWorld();
    const { dev1 } = w.others;
    let mark: unknown = null;
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubDevice(dev1.id, mark)] }));
    for (const wg of [one, w.world.defaultWg])
      w.client.on(`GET /v1/workgroups/${wg}`, () => ({ devices: [], placement: null }));
    mount(w, at, `/o/${w.org}/workgroups`);
    const row = () => screen.getAllByTestId('workgroups.item').find((item) => item.dataset.wg === one)!;
    const reads = () => w.client.of(`GET /v1/workgroups/${one}`).length;
    await waitFor(() => expect(w.client.of(`GET /v1/orgs/${w.org}/devices`)).toHaveLength(1));
    await act(async () => undefined);
    expect(within(row()).getByTestId('workgroups.item.devices')).toHaveTextContent(/^1\b/);
    const before = reads();
    mark = RETIRED;
    act(() => void applyFrame(w.store, type, data(dev1.id), 0));
    await waitFor(() => expect(within(row()).getByTestId('workgroups.item.devices')).toHaveTextContent(/^0\b/));
    // the workgroup's own devices and VMs are read again as well
    expect(reads()).toBe(before + 1);
  });

  it('drops the outdated VMs of a device another person retired from their list page at once', async () => {
    const { w, one } = await wgWorld();
    const upgrade = {
      golden_version: 'g2',
      golden_built_at: '2026-11-25T10:00:00.000Z',
      state: 'waiting',
      holds: [],
      sessions: [],
      status: 'moves',
      without_state: [],
    };
    let vms = [{ vm_id: 'vm-aaaaaaaa', state: 'stopped', sessions: 0, upgrade }];
    w.client.on(`GET /v1/workgroups/${one}`, (_body, target) => outdatedAnswer(w.others.dev1.id, vms, String(target)));
    mount(w, at, `/o/${w.org}/workgroups/${one}/vms`);
    expect(await screen.findByTestId('workgroups.vms.item')).toBeInTheDocument();
    vms = [];
    act(() => void applyFrame(w.store, 'device_retired', { device_id: w.others.dev1.id }, 0));
    expect(await screen.findByTestId('workgroups.vms.empty')).toBeVisible();
  });

  it('hides nothing while the device list cannot be read', async () => {
    const { w, one } = await wgWorld();
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(w, at, `/o/${w.org}/workgroups`);
    await waitFor(() => expect(w.client.of(`GET /v1/orgs/${w.org}/devices`)).toHaveLength(1));
    const row = screen.getAllByTestId('workgroups.item').find((item) => item.dataset.wg === one)!;
    expect(within(row).getByTestId('workgroups.item.devices')).toHaveTextContent(/^1\b/);
    fireEvent.click(screen.getByTestId('workgroups.create.open'));
    expect(screen.getByTestId(`workgroups.create.device.${w.others.dev1.id}`)).toBeInTheDocument();
  });

  it('searches the member choices of the create dialog by name once there are more than fit (ADR-086)', async () => {
    const { w } = await wgWorld();
    const { bob } = w.others;
    // more members than the picker shows at once (the log's state with extra users; their names are unknown)
    const log = w.world.log!;
    let principals = log.state.principals;
    for (let i = 0; i < PICKER_LIMIT; i += 1) {
      const id = `0190f000-0000-7000-8000-0000000003${String(i).padStart(2, '0')}`;
      principals = withEntry(principals, id, { ...log.state.principals.get(bob.id)!, id });
    }
    const crowded = log.state.with({ principals });
    setLog(w.store, w.org, new VerifiedLog(log.entries, [...log.states.slice(0, -1), crowded]));
    mount(w, at, `/o/${w.org}/workgroups`);
    fireEvent.click(screen.getByTestId('workgroups.create.open'));
    const search = screen.getByTestId('workgroups.create.members.search');
    expect(screen.queryByTestId('workgroups.create.members.chosen')).toBeNull();
    const [first] = screen.getAllByTestId(/^workgroups\.create\.member\./);
    fireEvent.change(first!, { target: { value: 'write' } });
    fireEvent.change(search, { target: { value: 'no such name' } });
    expect(screen.getByTestId('workgroups.create.members.none')).toBeInTheDocument();
    // the chosen member stays named with the access while the search hides the row; the names of all are unknown, so a
    // number tells them apart
    expect(screen.getByTestId('workgroups.create.members.chosen')).toHaveTextContent(
      /^Chosen \(1\): .+ \(.+\) – no\. 1$/,
    );
    expect(screen.queryByTestId(`workgroups.create.member.${bob.id}`)).toBeNull();
    fireEvent.change(search, { target: { value: '' } });
    // everyone again: the first ones, and how many more there are
    expect(screen.queryByTestId('workgroups.create.members.none')).toBeNull();
    expect(screen.getByTestId('workgroups.create.members.more')).toBeInTheDocument();
  });

  it('searches the device choices of the create dialog likewise, and names the chosen one', async () => {
    const { w } = await wgWorld();
    const { dev1 } = w.others;
    const log = w.world.log!;
    let principals = log.state.principals;
    for (let i = 0; i < PICKER_LIMIT; i += 1) {
      const id = `0190f000-0000-7000-8000-0000000004${String(i).padStart(2, '0')}`;
      principals = withEntry(principals, id, { ...log.state.principals.get(dev1.id)!, id });
    }
    const crowded = log.state.with({ principals });
    setLog(w.store, w.org, new VerifiedLog(log.entries, [...log.states.slice(0, -1), crowded]));
    mount(w, at, `/o/${w.org}/workgroups`);
    fireEvent.click(screen.getByTestId('workgroups.create.open'));
    expect(screen.queryByTestId('workgroups.create.devices.chosen')).toBeNull();
    fireEvent.click(screen.getAllByTestId(/^workgroups\.create\.device\./)[0]!);
    fireEvent.change(screen.getByTestId('workgroups.create.devices.search'), { target: { value: 'no such name' } });
    expect(screen.getByTestId('workgroups.create.devices.none')).toBeInTheDocument();
    expect(screen.getByTestId('workgroups.create.devices.chosen')).toHaveTextContent(/^Chosen \(1\): Device/);
  });

  it('offers no member or device lists when there are none, and a rename keeps the known name', async () => {
    const w = await orgWorld({ noPlatform: true });
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    names(w, {}, { [w.world.defaultWg]: 'Standard' });
    mount(w, at, `/o/${w.org}/workgroups`);
    expect(screen.queryByTestId('workgroups.item.archive')).toBeNull();
    fireEvent.click(menuItem('workgroups.item.rename'));
    expect(screen.getByTestId('workgroups.rename.name')).toHaveValue('Standard');
    fireEvent.click(screen.getByTestId('workgroups.rename.cancel'));
    fireEvent.click(screen.getByTestId('workgroups.create.open'));
    expect(within(screen.getByTestId('workgroups.create')).queryByText('Members')).toBeNull();
    expect(within(screen.getByTestId('workgroups.create')).queryByText('Devices')).toBeNull();
  });

  it('renames the organization and takes a default workgroup still called Default along', async () => {
    const { w } = await wgWorld();
    names(w, {}, { [w.world.defaultWg]: 'Default' });
    mount(w, at, `/o/${w.org}/workgroups`);
    fireEvent.click(screen.getByTestId('workgroups.org-rename.open'));
    expect(screen.getByTestId('workgroups.org-rename.name')).toHaveValue('');
    expect(screen.getByTestId('workgroups.org-rename.confirm')).toBeDisabled();
    expect(explained('workgroups.org-rename.info')).toContain('unless it was given a name of its own');
    fireEvent.change(screen.getByTestId('workgroups.org-rename.name'), { target: { value: 'Example Labs' } });
    fireEvent.click(screen.getByTestId('workgroups.org-rename.confirm'));
    await waitFor(() => expect(screen.queryByTestId('workgroups.org-rename')).toBeNull());
    // one request: the org profile and the default workgroup's profile
    expect(w.client.of('POST /v1/events')).toHaveLength(1);
    expect(w.ingested.at(-1)!.items).toHaveLength(2);
  });

  it('offers the rename of the organization to admins only', async () => {
    const { w } = await wgWorld({ as: 'bob' });
    mount(w, at, `/o/${w.org}/workgroups`);
    expect(screen.queryByTestId('workgroups.org-rename.open')).toBeNull();
  });
});

describe('the unique name of the organization (ADR-2813)', () => {
  const put = (org: string) => `PUT /v1/orgs/${org}/unique-name`;

  async function dialog(
    names: { unique_name: string | null; former_names: string[] },
    locale: 'de' | 'en' = 'en',
    loadMe: () => Promise<Readonly<Record<string, unknown>>> = vi.fn(async () => ({})),
  ) {
    const { w } = await wgWorld();
    setProfile(w.store, { user_id: w.me.id, orgs: [{ org_id: w.org, ...names }] });
    mount(w, at, `/o/${w.org}/workgroups`, { loadMe }, locale);
    fireEvent.click(screen.getByTestId('workgroups.unique-name.open'));
    return { w, loadMe, input: screen.getByTestId('workgroups.unique-name.name') };
  }

  it('sets a first name, shows the address it gives and reads the profile again', async () => {
    const { w, loadMe, input } = await dialog({ unique_name: null, former_names: [] });
    w.client.on(put(w.org), () => ({ org_id: w.org, unique_name: 'dfx', former_names: [] }));
    expect(screen.getByTestId('workgroups.unique-name.open')).toHaveTextContent(/^Unique name$/);
    expect(input).toHaveValue('');
    expect(screen.getByTestId('workgroups.unique-name.confirm')).toBeDisabled();
    // nothing of an address, a former name or a removal while there is none
    for (const id of ['address', 'former', 'remove'])
      expect(screen.queryByTestId(`workgroups.unique-name.${id}`)).toBeNull();
    // spaces alone are an empty field
    fireEvent.change(input, { target: { value: '  ' } });
    expect(screen.getByTestId('workgroups.unique-name.confirm')).toBeDisabled();
    expect(screen.queryByTestId('workgroups.unique-name.address')).toBeNull();
    fireEvent.change(input, { target: { value: 'DFX' } });
    expect(screen.getByTestId('workgroups.unique-name.address')).toHaveTextContent(/^https:\/\/hub\.example\/o\/dfx$/);
    fireEvent.click(screen.getByTestId('workgroups.unique-name.confirm'));
    await waitFor(() => expect(screen.queryByTestId('workgroups.unique-name')).toBeNull());
    expect(w.client.of(put(w.org)).map((request) => request.body)).toEqual([{ unique_name: 'dfx' }]);
    expect(loadMe).toHaveBeenCalledOnce();
  });

  it.each([
    // the Kelvin sign, which `toLowerCase` turns into a valid `k`
    ['another character', 'DFX\u212A', 'dfx\u212A'],
    ['spaces around it', ' dfx ', ' dfx '],
  ])('lowers A to Z alone and leaves %s for the hub to refuse', async (_, value, sent) => {
    const { w, input } = await dialog({ unique_name: null, former_names: [] });
    w.client.on(put(w.org), () => {
      throw new HubError('params_invalid', 400);
    });
    fireEvent.change(input, { target: { value } });
    fireEvent.click(screen.getByTestId('workgroups.unique-name.confirm'));
    const shown = await screen.findByTestId('workgroups.unique-name.error');
    expect(shown).toHaveTextContent('Allowed are 2 to 40 characters');
    expect(w.client.of(put(w.org)).map((request) => request.body)).toEqual([{ unique_name: sent }]);
  });

  it('says behind the (i) that the platform reads the name, unlike the display name', async () => {
    await dialog({ unique_name: null, former_names: [] });
    expect(screen.queryByTestId('workgroups.unique-name.info.text')).toBeNull();
    fireEvent.click(screen.getByTestId('workgroups.unique-name.info'));
    expect(screen.getByTestId('workgroups.unique-name.info.text')).toHaveTextContent(
      'The platform can read it, unlike the display name, which stays encrypted.',
    );
  });

  it('changes a name, names the former ones and ends also when the profile cannot be read', async () => {
    const failing = vi.fn(async () => {
      throw new HubError('unavailable', 503);
    });
    const { w, input } = await dialog({ unique_name: 'dfx', former_names: ['dfx-old', 'dfx-first'] }, 'en', failing);
    w.client.on(put(w.org), () => ({}));
    expect(input).toHaveValue('dfx');
    // unchanged, also in capitals: nothing to save
    fireEvent.change(input, { target: { value: 'DFX' } });
    expect(screen.getByTestId('workgroups.unique-name.confirm')).toBeDisabled();
    expect(screen.getByTestId('workgroups.unique-name.former')).toHaveTextContent(
      'Former names that keep leading here: dfx-old, dfx-first',
    );
    fireEvent.change(input, { target: { value: 'dfx-labs' } });
    fireEvent.click(screen.getByTestId('workgroups.unique-name.confirm'));
    await waitFor(() => expect(screen.queryByTestId('workgroups.unique-name')).toBeNull());
    expect(failing).toHaveBeenCalledOnce();
  });

  it.each([
    ['en', 'params_invalid', new HubError('params_invalid', 400), 'Allowed are 2 to 40 characters'],
    ['en', 'name_taken', new HubError('conflict', 409, { reason: 'name_taken' }), 'belongs or belonged to another'],
    ['en', 'names_limit', new HubError('conflict', 409, { reason: 'names_limit' }), 'already had 20 different names'],
    ['de', 'params_invalid', new HubError('params_invalid', 400), 'Erlaubt sind 2 bis 40 Zeichen'],
    ['de', 'name_taken', new HubError('conflict', 409, { reason: 'name_taken' }), 'gehört oder gehörte einer anderen'],
    ['de', 'names_limit', new HubError('conflict', 409, { reason: 'names_limit' }), 'schon 20 verschiedene Namen'],
  ] as const)('says in %s why a name is refused: %s', async (locale, code, failure, text) => {
    const { w, loadMe, input } = await dialog({ unique_name: null, former_names: [] }, locale);
    w.client.on(put(w.org), () => {
      throw failure;
    });
    fireEvent.change(input, { target: { value: 'x-' } });
    fireEvent.click(screen.getByTestId('workgroups.unique-name.confirm'));
    const shown = await screen.findByTestId('workgroups.unique-name.error');
    expect(shown).toHaveAttribute('data-code', code);
    expect(shown).toHaveTextContent(text);
    expect(loadMe).not.toHaveBeenCalled();
    // the name typed stays, to be corrected
    expect(input).toHaveValue('x-');
  });

  it('shows the general sentence of any other failure', async () => {
    const { w, input } = await dialog({ unique_name: null, former_names: [] });
    w.client.on(put(w.org), () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.change(input, { target: { value: 'dfx' } });
    fireEvent.click(screen.getByTestId('workgroups.unique-name.confirm'));
    const shown = await screen.findByTestId('workgroups.unique-name.error');
    expect(shown).toHaveAttribute('data-code', 'forbidden');
    expect(shown).not.toBeEmptyDOMElement();
  });

  it('removes the name only after a confirmation of its own', async () => {
    const { w, loadMe } = await dialog({ unique_name: 'dfx', former_names: [] }, 'de');
    w.client.on(put(w.org), () => ({ org_id: w.org, unique_name: null, former_names: ['dfx'] }));
    fireEvent.click(screen.getByTestId('workgroups.unique-name.remove'));
    expect(screen.getByTestId('workgroups.unique-name-remove')).toHaveTextContent(
      'Links mit dem bisherigen Namen führen weiter hierher.',
    );
    // back to the name without a change
    fireEvent.click(screen.getByTestId('workgroups.unique-name-remove.cancel'));
    expect(screen.getByTestId('workgroups.unique-name.name')).toHaveValue('dfx');
    expect(w.client.of(put(w.org))).toHaveLength(0);
    fireEvent.click(screen.getByTestId('workgroups.unique-name.remove'));
    fireEvent.click(screen.getByTestId('workgroups.unique-name-remove.confirm'));
    await waitFor(() => expect(screen.queryByTestId('workgroups.unique-name-remove')).toBeNull());
    expect(w.client.of(put(w.org)).map((request) => request.body)).toEqual([{ unique_name: null }]);
    expect(loadMe).toHaveBeenCalledOnce();
    expect(screen.queryByTestId('workgroups.unique-name')).toBeNull();
  });

  it('asks for the removal without the refusal of a name before it', async () => {
    const { w, input } = await dialog({ unique_name: 'dfx', former_names: [] });
    w.client.on(put(w.org), () => {
      throw new HubError('conflict', 409, { reason: 'name_taken' });
    });
    fireEvent.change(input, { target: { value: 'acme' } });
    fireEvent.click(screen.getByTestId('workgroups.unique-name.confirm'));
    await screen.findByTestId('workgroups.unique-name.error');
    fireEvent.click(screen.getByTestId('workgroups.unique-name.remove'));
    expect(screen.getByTestId('workgroups.unique-name-remove')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
    // back at the name: what was typed is still there
    fireEvent.click(screen.getByTestId('workgroups.unique-name-remove.cancel'));
    expect(screen.getByTestId('workgroups.unique-name.name')).toHaveValue('acme');
  });

  it('does not lead to the removal while a name is being saved', async () => {
    const { w, input } = await dialog({ unique_name: 'dfx', former_names: [] });
    const answer = deferred<void>();
    w.client.on(put(w.org), async () => {
      await answer.promise;
      throw new HubError('unavailable', 503);
    });
    fireEvent.change(input, { target: { value: 'acme' } });
    expect(screen.getByTestId('workgroups.unique-name.remove')).toBeEnabled();
    fireEvent.click(screen.getByTestId('workgroups.unique-name.confirm'));
    expect(screen.getByTestId('workgroups.unique-name.remove')).toBeDisabled();
    fireEvent.click(screen.getByTestId('workgroups.unique-name.remove'));
    expect(screen.queryByTestId('workgroups.unique-name-remove')).toBeNull();
    // refused: the removal is offered again
    act(() => answer.resolve());
    await screen.findByTestId('workgroups.unique-name.error');
    expect(screen.getByTestId('workgroups.unique-name.remove')).toBeEnabled();
  });

  it('is offered to admins only', async () => {
    const { w } = await wgWorld({ as: 'bob' });
    mount(w, at, `/o/${w.org}/workgroups`);
    expect(screen.queryByTestId('workgroups.unique-name.open')).toBeNull();
  });

  it('ends for good when the admin right goes away while it is open', async () => {
    const { w, input } = await dialog({ unique_name: 'dfx', former_names: [] });
    fireEvent.change(input, { target: { value: 'dfx-labs' } });
    const log = w.world.log!;
    const me = log.state.principals.get(w.me.id)!;
    const principals = withEntry(log.state.principals, w.me.id, { ...me, role: 'member' });
    const demoted = new VerifiedLog(log.entries, [...log.states.slice(0, -1), log.state.with({ principals })]);
    act(() => setLog(w.store, w.org, demoted));
    expect(screen.queryByTestId('workgroups.unique-name')).toBeNull();
    expect(screen.queryByTestId('workgroups.unique-name.open')).toBeNull();
    // an admin again: the button is back, the dialog is not
    act(() => setLog(w.store, w.org, log));
    expect(screen.getByTestId('workgroups.unique-name.open')).toBeInTheDocument();
    expect(screen.queryByTestId('workgroups.unique-name')).toBeNull();
    expect(w.client.of(put(w.org))).toHaveLength(0);
  });
});

async function switcherWorld() {
  const w = await orgWorld();
  w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  setProfile(w.store, {
    user_id: w.me.id,
    orgs: [
      { org_id: w.org, role: 'admin', private: false, default_wg: w.world.defaultWg },
      { org_id: 'unverified-org', role: 'member', private: true, default_wg: 'x' },
    ],
  });
  return w;
}

describe('org switcher', () => {
  it('lists the orgs with their names and switches', async () => {
    const w = await switcherWorld();
    const { router } = mount(w, [{ path: '*', element: <OrgSwitcher /> }], '/');
    expect(screen.getByTestId('org-switcher.current')).toHaveTextContent(/^Organizations$/);
    expect(screen.getByTestId('org-switcher.current')).toHaveAccessibleName('Organizations');
    act(() => setActiveOrg(w.store, w.org));
    expect(screen.getByTestId('org-switcher.current')).toHaveTextContent(/^Organization$/);
    expect(screen.getByTestId('org-switcher.current')).toHaveAccessibleName('Organizations: Organization');
    act(() => names(w, {}, {}));
    const items = screen.getAllByTestId('org-switcher.item');
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveAttribute('aria-current', 'true');
    expect(items[1]).toHaveTextContent('private');
    fireEvent.click(items[1]!);
    expect(router.state.location.pathname).toBe('/o/unverified-org');
  });

  it('searches the organizations by name once there are more than ten', async () => {
    const w = await switcherWorld();
    const { orgs } = w.store.getState().me.profile as { orgs: { org_id: string }[] };
    const further = Array.from({ length: 12 }, (_, index) => ({ ...orgs[1]!, org_id: `further-${index}` }));
    setProfile(w.store, { orgs: [...orgs, ...further] });
    names(w, {}, {});
    mount(w, [{ path: '*', element: <OrgSwitcher /> }], '/');
    expect(screen.getAllByTestId('org-switcher.item')).toHaveLength(10);
    expect(screen.getByTestId('org-switcher.more')).toHaveTextContent('Showing 10 of 14');
    const search = screen.getByTestId('org-switcher.search');
    expect(search).toHaveAccessibleName('Search organizations');
    fireEvent.change(search, { target: { value: 'no such organization' } });
    expect(screen.queryAllByTestId('org-switcher.item')).toEqual([]);
    // creating one stays offered below the search
    expect(screen.getByTestId('org-switcher.create.open')).toBeInTheDocument();
  });

  it('creates an organization and opens it; a refusal is shown', async () => {
    const w = await switcherWorld();
    act(() => setActiveOrg(w.store, w.org));
    names(w, { [w.me.id]: 'Ada' });
    const installed: string[] = [];
    const { router } = mount(w, [{ path: '*', element: <OrgSwitcher /> }], '/', {
      installOrg: vi.fn(async (prepared: { org: string }) => {
        installed.push(prepared.org);
      }),
    });
    fireEvent.click(screen.getByTestId('org-switcher.create.open'));
    expect(await screen.findByTestId('org-switcher.create.display-name')).toHaveValue('Ada');
    fireEvent.change(screen.getByTestId('org-switcher.create.display-name'), { target: { value: 'Ada L.' } });
    // the (i) explains the whole dialog: it stands beside its heading, outside the dialog's name
    const head = within(screen.getByTestId('org-switcher.create.head'));
    expect(screen.getByTestId('org-switcher.create')).toHaveAccessibleName('Create organization');
    fireEvent.click(head.getByTestId('org-switcher.create.platform-note'));
    expect(screen.getByTestId('org-switcher.create.platform-note.text')).toHaveTextContent('uses your own devices');
    fireEvent.click(screen.getByTestId('org-switcher.create.platform-note.close'));
    expect(screen.getByTestId('org-switcher.create.confirm')).toBeDisabled();
    fireEvent.change(screen.getByTestId('org-switcher.create.name'), { target: { value: 'Acme' } });
    const posted: string[] = [];
    w.client.on('POST /v1/orgs', (body) => {
      posted.push((body as { genesis: { body: { org: string } } }).genesis.body.org);
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('org-switcher.create.confirm'));
    expect(await screen.findByTestId('org-switcher.create.error')).toHaveAttribute('data-code', 'unavailable');
    w.client.on('POST /v1/orgs', (body) => {
      const genesis = (body as { genesis: { body: { org: string; default_wg: string; private: boolean } } }).genesis
        .body;
      expect(genesis.private).toBe(false);
      // the retry sends the same prepared organization
      expect(genesis.org).toBe(posted[0]);
      return { org_id: genesis.org, default_wg: genesis.default_wg };
    });
    fireEvent.click(screen.getByTestId('org-switcher.create.confirm'));
    await waitFor(() => expect(installed).toHaveLength(1));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${installed[0]}`));
    expect(screen.queryByTestId('org-switcher.create')).toBeNull();
    fireEvent.click(screen.getByTestId('org-switcher.create.open'));
    fireEvent.click(await screen.findByTestId('org-switcher.create.cancel'));
    expect(screen.queryByTestId('org-switcher.create')).toBeNull();
  });

  it('announces the organization dialog chunk while it loads and then shows it', async () => {
    const w = await switcherWorld();
    const chunk = deferred<{ default: ComponentType<CreateOrgDialogProps> }>();
    const LazyDialog = lazy(() => chunk.promise);
    const Dialog = (props: CreateOrgDialogProps) => <LazyDialog {...props} />;
    mount(w, [{ path: '*', element: <OrgSwitcher createDialog={Dialog} /> }], '/');
    fireEvent.click(screen.getByTestId('org-switcher.create.open'));
    expect(screen.getByTestId('org-switcher.create.loading')).toHaveTextContent('Loading…');
    expect(screen.getByTestId('org-switcher.create.loading')).toHaveAttribute('aria-busy', 'true');
    await act(async () =>
      chunk.resolve({
        default: ({ onClose }) => (
          <button type="button" onClick={onClose} data-testid="org-switcher.create.loaded">
            Dialog loaded
          </button>
        ),
      }),
    );
    fireEvent.click(await screen.findByTestId('org-switcher.create.loaded'));
    expect(screen.queryByTestId('org-switcher.create.loaded')).toBeNull();
  });

  it('closes the organization dialog while its chunk still loads', async () => {
    const w = await switcherWorld();
    const chunk = deferred<{ default: ComponentType<CreateOrgDialogProps> }>();
    const LazyDialog = lazy(() => chunk.promise);
    const Dialog = (props: CreateOrgDialogProps) => <LazyDialog {...props} />;
    mount(w, [{ path: '*', element: <OrgSwitcher createDialog={Dialog} /> }], '/');
    fireEvent.click(screen.getByTestId('org-switcher.create.open'));
    expect(screen.getByTestId('org-switcher.create.loading')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('org-switcher.create.chunk.cancel'));
    expect(screen.queryByTestId('org-switcher.create.chunk')).toBeNull();
  });

  it('keeps the shell usable and explains when the organization dialog chunk is unavailable', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined); // React reports the caught chunk error
    const LazyDialog = lazy(() =>
      Promise.reject(new ChunkUnavailable('integrity check failed for /assets/CreateOrgDialog.js')),
    );
    const Dialog = (props: CreateOrgDialogProps) => <LazyDialog {...props} />;
    const w = await switcherWorld();
    mount(w, [{ path: '*', element: <OrgSwitcher createDialog={Dialog} /> }], '/');
    fireEvent.click(screen.getByTestId('org-switcher.create.open'));
    expect(await screen.findByTestId('org-switcher.create.unavailable')).toHaveTextContent(
      'Create organization: This page could not be loaded',
    );
    expect(screen.getByTestId('org-switcher.create.unavailable')).toHaveAttribute('role', 'alert');
    fireEvent.click(screen.getByTestId('org-switcher.create.chunk.cancel'));
    expect(screen.queryByTestId('org-switcher.create.chunk')).toBeNull();
  });

  it('takes the own name as display name once it is known, unless the user typed one', async () => {
    // opened right after sign-in, before the profiles of the active org are read: the dialog must not keep the empty
    // name (its confirm button would stay disabled although the user filled in the organization name)
    const w = await switcherWorld();
    act(() => setActiveOrg(w.store, w.org));
    mount(w, [{ path: '*', element: <OrgSwitcher /> }], '/');
    fireEvent.click(screen.getByTestId('org-switcher.create.open'));
    fireEvent.change(await screen.findByTestId('org-switcher.create.name'), { target: { value: 'Acme' } });
    expect(screen.getByTestId('org-switcher.create.display-name')).toHaveValue('');
    expect(screen.getByTestId('org-switcher.create.confirm')).toBeDisabled();
    act(() => names(w, { [w.me.id]: 'Ada' }));
    expect(screen.getByTestId('org-switcher.create.display-name')).toHaveValue('Ada');
    expect(screen.getByTestId('org-switcher.create.confirm')).toBeEnabled();
    fireEvent.change(screen.getByTestId('org-switcher.create.display-name'), { target: { value: '' } });
    expect(screen.getByTestId('org-switcher.create.display-name')).toHaveValue('');
    expect(screen.getByTestId('org-switcher.create.confirm')).toBeDisabled();
    fireEvent.change(screen.getByTestId('org-switcher.create.display-name'), { target: { value: 'Ada L.' } });
    act(() => names(w, { [w.me.id]: 'Ada Lovelace' }));
    expect(screen.getByTestId('org-switcher.create.display-name')).toHaveValue('Ada L.');
  });

  it('keeps the display name of a failed attempt for the retry', async () => {
    const w = await switcherWorld();
    act(() => setActiveOrg(w.store, w.org));
    names(w, { [w.me.id]: 'Ada' });
    mount(w, [{ path: '*', element: <OrgSwitcher /> }], '/');
    fireEvent.click(screen.getByTestId('org-switcher.create.open'));
    fireEvent.change(await screen.findByTestId('org-switcher.create.name'), { target: { value: 'Acme' } });
    const posted: string[] = [];
    w.client.on('POST /v1/orgs', (body) => {
      posted.push((body as { genesis: { body: { org: string } } }).genesis.body.org);
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('org-switcher.create.confirm'));
    expect(await screen.findByTestId('org-switcher.create.error')).toHaveAttribute('data-code', 'unavailable');
    // the own name changes elsewhere: the retry still sends the prepared org of the first attempt
    act(() => names(w, { [w.me.id]: 'Ada Lovelace' }));
    expect(screen.getByTestId('org-switcher.create.display-name')).toHaveValue('Ada');
    fireEvent.click(screen.getByTestId('org-switcher.create.confirm'));
    await waitFor(() => expect(posted).toHaveLength(2));
    expect(posted[1]).toBe(posted[0]);
  });
});
