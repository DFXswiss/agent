// U-WEB-ui-devices (screen): the device list (verified log + the hub's presence and capacity, labels), the reader view,
// "Add org device" with the code and the enrollment command shown once and the enrollment followed live, the open
// device invitations, assigning a platform device (only verified candidates) or an org device, the platform-access
// hint (ADR-026), unassign, unpair and rename – in jsdom against the org world of tests/core/org/world.ts.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import figures from '../../../contracts/fixtures/api/org-devices.response/valid/capacity-figures.json';
import m6Fixture from '../../../contracts/fixtures/api/org-devices.response/valid/capacity-reasons.json';
import type { PlatformConfig } from '../../src/core/config/check';
import { createI18n } from '../../src/core/i18n';
import type { Entry } from '../../src/core/log/entries';
import { VerifiedPlatformLog } from '../../src/core/log/platform';
import { applyFrame } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import type { DeviceRow, HubDevice } from '../../src/core/org/devices';
import { setConfig } from '../../src/core/store/slices/config';
import { putEvents } from '../../src/core/store/slices/events';
import { orgEntry, setLog, setPlatform } from '../../src/core/store/slices/orgs';
import { I18nProvider } from '../../src/ui/i18n';
import { CapacityBars } from '../../src/ui/screens/devices/Capacity';
import { detailRows, sameDetailRow } from '../../src/ui/screens/devices/DeviceDetail';
import { DevicesScreen, POLL_MS, RetiredNotices } from '../../src/ui/screens/devices/DevicesScreen';
import { idOf } from '../core/log/world';
import { orgWorld, type OrgWorld } from '../core/org/world';
import type { AppParts } from './app-stand-in';
import { deviceCard, deviceRow } from './device-detail';
import { infoTexts } from './explained';
import { cardValuesOpen, mount as mountWorld, names } from './org-world';

// the labelling job of the full list (its own tests: `tests/core/org/device-names.test.ts`): a double that records a
// start, which this screen must not cause
const labelling = vi.hoisted(() => ({ orgs: [] as string[] }));
vi.mock('../../src/core/org/device-names', () => ({
  labelUnnamedDevicesOnce: async (_context: unknown, org: string) => {
    labelling.orgs.push(org);
    return null;
  },
}));

afterEach(() => {
  vi.useRealTimers();
  labelling.orgs.length = 0;
});

/** The screen as `mountWorld` mounts it, with the live monitoring view and an overview that lists no device (the
 *  measured values of a card and its VMs: `monitoring.test.tsx`). */
function mount(w: OrgWorld, routes: Parameters<typeof mountWorld>[1], path: string, extra: AppParts = {}) {
  w.client.on('GET /v1/monitoring/overview', () => ({
    devices: [],
    vms: [],
    sessions: [],
    summary: { capacity_low: 0, memory_alarms: 0, unassigned: 0 },
  }));
  // the measured values of the cards locked open: the tests below read them (the section itself: `collapse` below)
  return mountWorld(w, routes, path, { watchMonitoring: () => () => undefined, ...extra }, 'en', cardValuesOpen);
}

const CAPACITY = {
  vm_memory_budget_mib: 8192,
  vm_memory_used_mib: 0,
  pool_ready: 1,
};

const hubRow = (id: string, extra: Partial<HubDevice> = {}): HubDevice => ({
  device_id: id,
  kind: 'org',
  state: 'active',
  online: true,
  last_seen_at: '2026-11-21T12:00:00.000Z',
  agent_version: '0.1.0',
  capacity: CAPACITY,
  capacity_low: false,
  // the hub's figures of `CAPACITY`
  capacity_reasons: [],
  memory_use: { used_mib: 0, budget_mib: 8192, share: 0, short: false, low_below_mib: 819.2 },
  load: null,
  assigned_wgs: [],
  ...extra,
});

/** The rows of the shared fixture (the hub tests produce them, the agent tool prints them). */
const FIGURE_ROWS = figures.devices as unknown as readonly HubDevice[];

/** ada (admin) with workgroup `one`, bob (member), org devices dev1 (default, one) and dev2 (default); in private
 *  orgs the platform device pdev on the default workgroup. */
async function deviceWorld(options: { as?: 'ada' | 'bob'; private?: boolean; selfJoin?: boolean } = {}) {
  const one = await idOf('wg one');
  const w = await orgWorld({
    ...options,
    platformDevices: ['pdev'],
    setup: async (world, a) => {
      await world.batch(a.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
      await world.admitUser(a.ada, a.bob, 'member', { [one]: 'read' });
      await world.admitDevice(a.ada, a.dev1, [world.defaultWg, one]);
      await world.admitDevice(a.ada, a.dev2, [world.defaultWg]);
      if (options.private) {
        await world.batch(a.ada, [{ type: 'device_assign', device: a.pdev.id, wg: world.defaultWg, platform_seq: 2 }]);
      }
      if (options.selfJoin) {
        // ADR-471: the platform device joins the organization by itself
        await world.batch(a.pdev, [{ type: 'device_assign_org', device: a.pdev.id, platform_seq: 2 }]);
      }
    },
  });
  w.hub.platformAccess = options.private ?? false;
  const { dev1, dev2, pdev } = w.others;
  const devices: HubDevice[] = [
    hubRow(dev1.id, {
      capacity: { ...CAPACITY, vm_memory_used_mib: 8192 },
      ...OLD_RUNNER_SERVED,
      memory_use: { used_mib: 8192, budget_mib: 8192, share: 1, short: true, low_below_mib: 819.2 },
    }),
    hubRow(dev2.id, { online: false, last_seen_at: null }),
  ];
  // a fresh array per answer, as JSON over the wire (the screen keeps the previous list when it is the same)
  w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [...devices] }));
  w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  names(w, {}, { [one]: 'One', [w.world.defaultWg]: 'Default' });
  return { w, one, devices, pdev };
}

const at = [{ path: '/o/:org/devices', element: <DevicesScreen /> }];

/** The reads of the newest devices: the ones a poll repeats (no poll reads the retired devices). */
const reads = (w: OrgWorld) =>
  w.client.of(`GET /v1/orgs/${w.org}/devices`).filter((call) => call.target.includes('retired=none'));

/** The device's card: its detail, opened from the device table (`device-detail.ts`). */
const item = deviceCard;

/** A verified `device.profile` label in the events slice. */
function label(w: OrgWorld, device: string, text: string) {
  putEvents(w.store, w.org, [
    {
      org: w.org,
      scopeId: w.org,
      scopeSeq: 50,
      receivedAt: null,
      event: {},
      status: 'verified' as const,
      code: null,
      header: { kind: 'device.profile', ref: device, author: w.me.id, wg: '', id: 'label' },
      body: { label: text },
    },
  ]);
}

/** Opens the row menu of a device card or a retired device (its actions stand there), unless it is open. */
function opened(row: HTMLElement): HTMLElement {
  const more = within(row)
    .queryAllByRole('button')
    .find((button) => button.dataset.testid?.endsWith('.menu.more'));
  if (more !== undefined && more.getAttribute('aria-expanded') !== 'true') fireEvent.click(more);
  return row;
}

describe('device list', () => {
  it('shows an offline device with the last contact time the hub kept, never "Never seen"', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    devices[1] = hubRow(w.others.dev2.id, { online: false, last_seen_at: '2026-11-21T11:58:00.000Z' });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(w.others.dev2.id)).getByTestId('devices.item.version')).toBeVisible());
    const away = item(w.others.dev2.id);
    expect(within(away).getByTestId('devices.item.online')).toHaveTextContent('Offline');
    expect(within(away).getByTestId('devices.item.last-seen')).toHaveTextContent('Last seen');
    expect(within(away).getByTestId('devices.item.last-seen')).not.toHaveTextContent('Never seen');
  });

  it('lists the devices as a card table whose name opens the detail with the card', async () => {
    const { w } = await deviceWorld({ as: 'bob' });
    label(w, w.others.dev1.id, 'Studio');
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(deviceRow(w.others.dev1.id)).toBeDefined());
    expect(screen.getByTestId('devices.table')).toHaveAttribute('data-layout', 'card');
    const row = within(deviceRow(w.others.dev1.id)!);
    expect(row.getByTestId('devices.item.online')).toHaveTextContent('Limited');
    expect(row.getByTestId('devices.item.meter')).toHaveAccessibleName('8 / 8 GiB memory in use');
    expect(within(deviceRow(w.others.dev2.id)!).getByTestId('devices.item.online')).toHaveTextContent('Offline');
    // the ten newest devices keep the hub's order: no column orders a part of a list
    expect(screen.queryByTestId('devices.table.sort')).toBeNull();
    // the name opens the detail: the device's card, titled by its name, closed with "Close"
    fireEvent.click(row.getByTestId('devices.item.name'));
    const detail = screen.getByTestId('devices.detail');
    expect(within(detail).getByRole('heading', { level: 2 })).toHaveTextContent('Studio');
    expect(within(detail).getByTestId('devices.item.version')).toBeVisible();
    fireEvent.click(screen.getByTestId('devices.detail.dismiss'));
    expect(screen.queryByTestId('devices.detail')).toBeNull();
  });

  it('names a device without a label by its hardware name, a label always first', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    devices[0] = hubRow(w.others.dev1.id, { name_hint: 'MacBook Pro M4 Max' });
    devices[1] = hubRow(w.others.dev2.id, { name_hint: 'Mac Studio M5 Ultra' });
    label(w, w.others.dev1.id, 'Studio');
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() =>
      expect(within(deviceRow(w.others.dev2.id)!).getByTestId('devices.item.name')).toHaveTextContent(
        'Mac Studio M5 Ultra',
      ),
    );
    expect(within(deviceRow(w.others.dev1.id)!).getByTestId('devices.item.name')).toHaveTextContent('Studio');
    expect(screen.queryByText('Device without a name')).toBeNull();
  });

  it('names a device whose label is missing or only its hardware name by its host name (ADR-3033)', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    devices[0] = hubRow(w.others.dev1.id, { name_hint: 'Mac mini M4', host_name: 'runner-07' });
    devices[1] = hubRow(w.others.dev2.id, { name_hint: 'Mac mini M4', host_name: 'runner-08' });
    // dev1: the hardware name as its label (an earlier proposal); dev2: no label
    label(w, w.others.dev1.id, 'Mac mini M4');
    mount(w, at, `/o/${w.org}/devices`);
    const name = (device: string) => within(deviceRow(device)!).getByTestId('devices.item.name');
    await waitFor(() => expect(name(w.others.dev1.id)).toHaveTextContent(/^runner-07$/));
    expect(name(w.others.dev2.id)).toHaveTextContent(/^runner-08$/);
  });

  it('marks a device whose runner is below the minimum version with both versions (KONZEPT E-89)', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    devices[0] = hubRow(w.others.dev1.id, {
      runner_version: { state: 'below_minimum_version', running: 1, expected: 2 },
    });
    devices[1] = hubRow(w.others.dev2.id, {
      runner_version: { state: 'below_minimum_version', running: null, expected: 2 },
    });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(w.others.dev1.id)).getByTestId('devices.item.runner-below')).toBeVisible());
    // the one badge of the device lists and the platform overview (`RunnerBelow.tsx`)
    const known = within(item(w.others.dev1.id)).getByTestId('devices.item.runner-below');
    expect(known).toHaveTextContent(/^OutdatedRunner 1, minimum version 2 – gets no new work$/);
    expect(known.dataset.running).toBe('1');
    expect(known.dataset.expected).toBe('2');
    expect(within(known).getByTestId('devices.item.runner-below.state')).toHaveAttribute('data-tone', 'bad');
    // no valid version reported (none, or one out of form): unknown, never "an older runner"
    expect(within(item(w.others.dev2.id)).getByTestId('devices.item.runner-below')).toHaveTextContent(
      /^OutdatedRunner version unknown, minimum version 2 – gets no new work$/,
    );
  });

  it('shows no runner badge for a device that meets the minimum, a malformed value or an older hub', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    devices[0] = hubRow(w.others.dev1.id, { runner_version: { state: 'ok', running: 2, expected: 2 } });
    devices[1] = hubRow(w.others.dev2.id, { runner_version: { state: 'odd' } as never });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(w.others.dev2.id)).getByTestId('devices.item.version')).toBeVisible());
    expect(screen.queryByTestId('devices.item.runner-below')).toBeNull();
  });

  it('marks a device whose starts keep failing, the way it marks one short of capacity (task 01a29cae)', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    devices[0] = hubRow(w.others.dev1.id, {
      start_failures: { count: 17, failing: true, threshold: 3, window_seconds: 1800 },
    });
    // below the threshold, and a malformed value: no badge
    devices[1] = hubRow(w.others.dev2.id, {
      start_failures: { count: 2, failing: false, threshold: 3, window_seconds: 1800 },
    });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(w.others.dev1.id)).getByTestId('devices.item.start-failing')).toBeVisible());
    const failing = within(item(w.others.dev1.id)).getByTestId('devices.item.start-failing');
    expect(failing).toHaveTextContent(
      /^Starts failing17 failed starts in the last 30 minutes – gets no new sessions while another device can take them$/,
    );
    expect(failing.dataset.count).toBe('17');
    expect(within(failing).getByTestId('devices.item.start-failing.state')).toHaveAttribute('data-tone', 'bad');
    expect(within(item(w.others.dev2.id)).queryByTestId('devices.item.start-failing')).toBeNull();
  });

  it('shows no start badge for a malformed value or an older hub', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    devices[0] = hubRow(w.others.dev1.id, { start_failures: { count: 9, failing: 'yes' } as never });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(w.others.dev2.id)).getByTestId('devices.item.version')).toBeVisible());
    expect(screen.queryByTestId('devices.item.start-failing')).toBeNull();
  });

  it('names failing starts in German', () => {
    const i18n = createI18n('de');
    expect(i18n.t('device-card.start-failing')).toBe('Starts scheitern');
    expect(i18n.t('device-card.start-failing.detail', { count: '4', minutes: '30' })).toBe(
      '4 gescheiterte Starts in den letzten 30 Minuten – bekommt keine neuen Sessions, solange ein anderes Gerät sie übernehmen kann',
    );
  });

  it('names the operations of a device that wait for their start, and none for a calm or malformed row', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    devices[0] = hubRow(w.others.dev1.id, {
      operations_waiting: { count: 57, oldest_seconds: 610, limit_seconds: 120 },
    });
    devices[1] = hubRow(w.others.dev2.id, {
      operations_waiting: { count: 0, oldest_seconds: null, limit_seconds: 120 },
    });
    mount(w, at, `/o/${w.org}/devices`);
    const badge = 'devices.item.operations-waiting';
    await waitFor(() => expect(within(item(w.others.dev1.id)).getByTestId(badge)).toBeVisible());
    expect(within(item(w.others.dev1.id)).getByTestId(badge)).toHaveTextContent(
      /^Operations waitingStart not reported: 57, longest wait 10 min$/,
    );
    expect(within(item(w.others.dev2.id)).queryByTestId(badge)).toBeNull();
    const i18n = createI18n('de');
    expect(i18n.t('device-card.operations-waiting')).toBe('Operationen warten');
    expect(i18n.t('device-card.operations-waiting.detail', { count: '57', minutes: '10' })).toBe(
      'Start nicht gemeldet: 57, längste Wartezeit 10 Min.',
    );
  });

  it('shows no waiting operations for a row whose number and age contradict each other', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    devices[0] = hubRow(w.others.dev1.id, {
      operations_waiting: { count: 57, oldest_seconds: null, limit_seconds: 120 },
    });
    devices[1] = hubRow(w.others.dev2.id, {
      operations_waiting: { count: 0, oldest_seconds: 610, limit_seconds: 120 },
    });
    mount(w, at, `/o/${w.org}/devices`);
    for (const device of [w.others.dev1.id, w.others.dev2.id]) {
      await waitFor(() => expect(within(item(device)).getByTestId('devices.item.version')).toBeVisible());
      expect(within(item(device)).queryByTestId('devices.item.operations-waiting')).toBeNull();
    }
  });

  it('follows the waiting operations by the live frame without a read, and reads again after a reconnect', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    const device = w.others.dev1.id;
    const waiting = (count: number, second: number) => ({
      count,
      oldest_seconds: count === 0 ? null : 600,
      limit_seconds: 120,
      at: `2026-12-31T10:06:0${String(second)}.000Z`,
    });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(device)).getByTestId('devices.item.version')).toBeVisible());
    const badge = () => within(item(device)).queryByTestId('devices.item.operations-waiting');
    const pushed = (count: number, second: number) =>
      act(() => {
        applyFrame(w.store, 'device_waiting', { device_id: device, operations_waiting: waiting(count, second) }, 0);
      });
    expect(badge()).toBeNull();
    const before = reads(w).length;
    pushed(3, 1);
    expect(badge()!.dataset.count).toBe('3');
    pushed(0, 2);
    expect(badge()).toBeNull();
    expect(reads(w)).toHaveLength(before);
    // what changed while the channel was away comes with the read its return causes
    devices[0] = hubRow(device, { operations_waiting: waiting(8, 3) });
    act(() => {
      applyFrame(w.store, 'resync', { reason: 'buffer_overflow' }, 0);
    });
    await waitFor(() => expect(badge()!.dataset.count).toBe('8'));
    expect(reads(w).length).toBeGreaterThan(before);
  });

  it('names the minimum runner version in German', () => {
    const i18n = createI18n('de');
    expect(i18n.t('device-card.runner-below')).toBe('Veraltet');
    expect(i18n.t('device-card.runner-below.detail', { running: '1', expected: '2' })).toBe(
      'Runner 1, Mindestversion 2 – bekommt keine neuen Aufträge',
    );
    expect(i18n.t('device-card.runner-below.unknown', { expected: '2' })).toBe(
      'Runner-Version unbekannt, Mindestversion 2 – bekommt keine neuen Aufträge',
    );
  });

  it('names the source of the host values and the unmeasured pressure and swap in German (08-monitoring.md §1.2)', async () => {
    await import('../../src/core/i18n/lazy/device-card');
    const i18n = createI18n('de');
    expect(i18n.t('device-card.host.source')).toMatch(/^Vom Runner auf dem physischen Gerät gemessen\./);
    expect(i18n.t('device-card.host.pressure')).toBe('Speicherdruck von macOS: nicht gemessen');
    expect(i18n.t('device-card.host.swap')).toBe('Auslagerung des Hosts: nicht gemessen');
  });

  it('shows labels, kind, presence, version, workgroups and capacity; readers get no controls', async () => {
    const { w, pdev } = await deviceWorld({ as: 'bob', private: true });
    label(w, w.others.dev1.id, 'Studio');
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(w.others.dev1.id)).getByTestId('devices.item.version')).toBeVisible());
    const ids = screen
      .getAllByTestId('devices.item')
      .filter((node) => node.dataset.detail === undefined)
      .map((node) => node.dataset.device);
    expect(ids).toEqual([pdev.id, w.others.dev2.id, w.others.dev1.id]);
    const first = item(w.others.dev1.id);
    expect(within(deviceRow(w.others.dev1.id)!).getByTestId('devices.item.name')).toHaveTextContent('Studio');
    expect(within(first).getByTestId('devices.item.kind')).toHaveTextContent('Own device');
    expect(within(first).getByTestId('devices.item.online')).toHaveTextContent('Limited');
    expect(within(first).getByTestId('devices.item.capacity-low')).toBeVisible();
    expect(within(first).getByTestId('devices.item.capacity')).toHaveTextContent('8 of 8 GiB memory in use');
    expect(within(first).getByTestId('devices.item.last-seen')).toHaveTextContent('Last seen');
    expect(within(first).getByTestId('devices.item.version')).toHaveTextContent('Version 0.1.0');
    expect(within(first).getByTestId('devices.item.wgs')).toHaveTextContent('Default');
    expect(within(first).getByTestId('devices.item.wgs')).toHaveTextContent('One');
    const second = item(w.others.dev2.id);
    expect(within(deviceRow(w.others.dev2.id)!).getByTestId('devices.item.name')).toHaveTextContent(
      'Device without a name',
    );
    expect(within(second).getByTestId('devices.item.online')).toHaveTextContent('Offline');
    expect(within(second).getByTestId('devices.item.last-seen')).toHaveTextContent('Never seen');
    expect(within(second).getByTestId('devices.item.capacity')).toHaveTextContent('0 of 8 GiB memory in use');
    const platform = item(pdev.id);
    expect(within(platform).getByTestId('devices.item.kind')).toHaveTextContent('Platform device');
    expect(within(platform).getByTestId('devices.item.online')).toHaveTextContent('Status unknown');
    expect(screen.queryByTestId('devices.add.open')).toBeNull();
    expect(screen.queryByTestId('devices.assign.open')).toBeNull();
    expect(screen.queryByTestId('devices.platform.denied')).toBeNull();
    expect(screen.queryByTestId('devices.item.unassign')).toBeNull();
    expect(screen.queryByTestId('devices.item.rename')).toBeNull();
    expect(screen.queryByTestId('devices.item.unpair')).toBeNull();
    expect(screen.queryByTestId('devices.item.to-wg')).toBeNull();
    // the device profiles are pulled once
    const pulls = w.client.of(`GET /v1/scopes/${w.org}/events`).map((call) => call.target);
    expect(pulls.some((target) => target.includes('kinds=device.profile'))).toBe(true);
    // the job that labels the devices without a label reads the whole list: only the full list starts it
    expect(labelling.orgs).toEqual([]);
  });

  it('marks decertified platform devices and says when there are no devices', async () => {
    const { w, pdev } = await deviceWorld({ as: 'bob', private: true });
    const platform = w.store.getState().orgs.platform!;
    const ended = platform.state.with({
      certifications: new Map([...platform.state.certifications].map(([s, c]) => [s, { ...c, decertifiedSeq: 9 }])),
    });
    setPlatform(w.store, new VerifiedPlatformLog(platform.entries, [...platform.states, ended]));
    mount(w, at, `/o/${w.org}/devices`);
    expect(within(item(pdev.id)).getByTestId('devices.item.decertified')).toBeVisible();
    const empty = await orgWorld({ as: 'ada' });
    empty.client.on(`GET /v1/orgs/${empty.org}/devices`, () => ({ devices: [] }));
    empty.client.on(`GET /v1/scopes/${empty.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    mount(empty, at, `/o/${empty.org}/devices`);
    expect(screen.getByTestId('devices.empty')).toBeVisible();
  });

  it('says loading before the log, not found for a non-member, and shows a failing hub list', async () => {
    const { w } = await deviceWorld();
    mount(w, at, `/o/other/devices`);
    expect(screen.getByTestId('devices.loading')).toBeVisible();
    const gone = await deviceWorld({ as: 'bob' });
    await gone.w.world.batch(gone.w.others.bob, [{ type: 'remove', subject: gone.w.others.bob.id }]);
    await gone.w.sync();
    mount(gone.w, at, `/o/${gone.w.org}/devices`);
    expect(screen.getByTestId('devices.not-found')).toBeVisible();
    const failing = await deviceWorld({ as: 'bob' });
    failing.w.client.on(`GET /v1/orgs/${failing.w.org}/devices`, () => {
      throw new HubError('forbidden', 403);
    });
    mount(failing.w, at, `/o/${failing.w.org}/devices`);
    await waitFor(() => expect(screen.getByTestId('devices.error')).toHaveAttribute('data-code', 'forbidden'));
  });

  it('reads the hub list again on log changes and every poll', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { w, devices } = await deviceWorld({ as: 'bob' });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(reads(w)).toHaveLength(1));
    devices[1] = { ...devices[1]!, online: true };
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(reads(w)).toHaveLength(2));
    await waitFor(() =>
      expect(within(item(w.others.dev2.id)).getByTestId('devices.item.online')).toHaveTextContent('Online'),
    );
  });
});

describe('the retired devices beside the newest', () => {
  it('reads them again after a failed read, and its error ends with it', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { w, devices } = await deviceWorld();
    let fail = true;
    w.client.on(`GET /v1/orgs/${w.org}/devices`, (_body, target) => {
      if (!String(target).includes('retired=only')) return { devices: [...devices] };
      if (fail) throw new HubError('unavailable', 503);
      return { devices: [] };
    });
    mount(w, at, `/o/${w.org}/devices`);
    expect(await screen.findByTestId('devices.error')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(screen.queryByTestId('devices.error')).toBeNull());
    // read once more and then on log changes only, as before
    const retired = () =>
      w.client.of(`GET /v1/orgs/${w.org}/devices`).filter((call) => call.target.includes('retired=only')).length;
    const before = retired();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS * 2);
    });
    expect(retired()).toBe(before);
  });

  it('names their failed read to admins only', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    const failed = vi.fn();
    w.client.on(`GET /v1/orgs/${w.org}/devices`, (_body, target) => {
      if (!String(target).includes('retired=only')) return { devices: [...devices] };
      failed();
      throw new HubError('unavailable', 503);
    });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(w.others.dev1.id)).getByTestId('devices.item.version')).toBeVisible());
    await waitFor(() => expect(failed).toHaveBeenCalled());
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.queryByTestId('devices.error')).toBeNull();
  });
});

describe('the open detail', () => {
  it('stays when its device leaves the first ten, and closes when the organization no longer has it', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { w, devices } = await deviceWorld();
    const { dev1, dev2 } = w.others;
    let first = devices;
    const list = `GET /v1/orgs/${w.org}/devices`;
    w.client.on(list, (_body, target) => {
      if (target.includes('retired=only')) return { devices: [], next_before: null, total: 0 };
      if (target.includes('retired=none')) return { devices: [...first], next_before: 'c1', total: 137 };
      return { devices: [hubRow(dev1.id, { agent_version: '0.2.0' })], next_before: null, total: 138 };
    });
    /** The reads of the list of every device, which ends once it names the open one. */
    const whole = () => w.client.of(list).filter((call) => !call.target.includes('retired=')).length;
    label(w, dev1.id, 'Studio');
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(dev1.id)).getByTestId('devices.item.version')).toBeVisible());
    expect(whole()).toBe(0);
    // newer devices push it out of the first ten
    first = [devices[1]!];
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(deviceRow(dev1.id)).toBeUndefined());
    expect(deviceRow(dev2.id)).toBeDefined();
    const detail = screen.getByTestId('devices.detail');
    expect(within(detail).getByRole('heading', { level: 2 })).toHaveTextContent('Studio');
    // with what the hub says of it now, never what the list said before
    await waitFor(() => expect(within(detail).getByTestId('devices.item.version')).toHaveTextContent('Version 0.2.0'));
    expect(whole()).toBe(1);
    await act(async () => {
      await w.world.batch(w.others.ada, [{ type: 'remove', subject: dev1.id }]);
      await w.sync();
    });
    await waitFor(() => expect(screen.queryByTestId('devices.detail')).toBeNull());
  });
});

describe('hidden tabs (KOR-05, A-25)', () => {
  it('does not poll while the tab is hidden and reads the list again when it becomes visible', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let visibility: DocumentVisibilityState = 'visible';
    vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility);
    const { w } = await deviceWorld({ as: 'bob' });
    const view = mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(reads(w)).toHaveLength(1));
    visibility = 'hidden';
    document.dispatchEvent(new Event('visibilitychange'));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS * 3);
    });
    expect(reads(w)).toHaveLength(1);
    visibility = 'visible';
    document.dispatchEvent(new Event('visibilitychange'));
    await waitFor(() => expect(reads(w)).toHaveLength(2));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(reads(w)).toHaveLength(3));
    // leaving the screen ends the polling and the listener
    await act(async () => {
      await view.router.navigate('/elsewhere');
    });
    document.dispatchEvent(new Event('visibilitychange'));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    expect(reads(w)).toHaveLength(3);
  });
});

describe('stale answers', () => {
  it('ignores an older answer of the hub list that arrives after a newer one', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { w, devices } = await deviceWorld({ as: 'bob' });
    const slow: (() => void)[] = [];
    let calls = 0;
    w.client.on(`GET /v1/orgs/${w.org}/devices`, async (_body, target) => {
      if (String(target).includes('retired=only')) return { devices: [] };
      calls += 1;
      const snapshot = devices.map((row) => ({ ...row }));
      if (calls === 2) {
        await new Promise<void>((resolve) => slow.push(resolve));
        throw new HubError('unavailable', 503);
      }
      if (calls === 1) {
        await new Promise<void>((resolve) => slow.push(resolve));
        return { devices: snapshot.map((row) => ({ ...row, online: false })) };
      }
      return { devices: snapshot };
    });
    mount(w, at, `/o/${w.org}/devices`);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(calls).toBe(3));
    await waitFor(() =>
      expect(within(item(w.others.dev1.id)).getByTestId('devices.item.online')).toHaveTextContent('Limited'),
    );
    // the two older answers (a list with every device offline, a failure) arrive last and change nothing
    await act(async () => {
      slow.forEach((release) => release());
      await Promise.resolve();
    });
    expect(within(item(w.others.dev1.id)).getByTestId('devices.item.online')).toHaveTextContent('Limited');
    expect(screen.queryByTestId('devices.error')).toBeNull();
  });
});

describe('hub paging', () => {
  it('shows ten devices and one link with the total of the hub, and asks for no more', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    // newest enrolment first: dev2; the hub has more of them than the page shows
    w.client.on(`GET /v1/orgs/${w.org}/devices`, (_body, target) =>
      String(target).includes('retired=only')
        ? { devices: [], next_before: null, total: 0 }
        : { devices: [{ ...devices[1]! }], next_before: 'c1', total: 137 },
    );
    mount(w, at, `/o/${w.org}/devices`);
    const link = await screen.findByTestId('devices.newest.show-all');
    expect(link).toHaveTextContent('Show all 137');
    expect(link).toHaveAttribute('href', `/o/${w.org}/devices/all`);
    // only what the hub named: the other device of the log stands on a further page of its list
    expect(screen.getAllByTestId('devices.item').map((node) => node.dataset.device)).toEqual([w.others.dev2.id]);
    expect(w.client.of(`GET /v1/orgs/${w.org}/devices`).map((call) => call.target)).toEqual([
      `/v1/orgs/${w.org}/devices?retired=none&limit=10`,
      `/v1/orgs/${w.org}/devices?retired=only&kind=org&limit=10`,
    ]);
  });

  it('says "more than" where the hub did not count to the end', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    w.client.on(`GET /v1/orgs/${w.org}/devices`, (_body, target) =>
      String(target).includes('retired=only')
        ? { devices: [] }
        : { devices: [{ ...devices[1]! }], next_before: 'c1', total: 10_001 },
    );
    mount(w, at, `/o/${w.org}/devices`);
    const link = await screen.findByTestId('devices.newest.show-all');
    expect(link).toHaveTextContent(/^Show all, more than 10,000$/);
    expect(link).not.toHaveAttribute('data-total');
  });

  it('repeats the request without paging on an old hub and says when it cut the list', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    w.client.on(`GET /v1/orgs/${w.org}/devices`, (_body, target) => {
      if (String(target).includes('?')) throw new HubError('request_invalid', 400);
      return { devices: [{ ...devices[1]! }], truncated: true };
    });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(screen.getByTestId('devices.truncated')).toBeVisible());
    expect(screen.getByTestId('devices.truncated')).toHaveTextContent('newest devices only');
    // every device of the log is listed; the one the hub did not send with presence unknown
    expect(screen.getAllByTestId('devices.item')).toHaveLength(2);
    expect(within(item(w.others.dev1.id)).getByTestId('devices.item.online')).toHaveTextContent('Status unknown');
    // without the hub's row and without measured values the card has no capacity: no section of measured values
    expect(within(item(w.others.dev1.id)).queryByTestId('devices.item.values')).toBeNull();
    expect(within(item(w.others.dev2.id)).getByTestId('devices.item.values')).toBeInTheDocument();
    expect(screen.queryByTestId('devices.newest.show-all')).toBeNull();
    expect(w.client.of(`GET /v1/orgs/${w.org}/devices`).map((call) => call.target)).toEqual([
      `/v1/orgs/${w.org}/devices?retired=none&limit=10`,
      `/v1/orgs/${w.org}/devices?retired=only&kind=org&limit=10`,
      `/v1/orgs/${w.org}/devices`,
      `/v1/orgs/${w.org}/devices`,
    ]);
  });

  it('shows ten open device invitations with the link to all, and says when an old hub cut the candidates', async () => {
    const { w, one, pdev } = await deviceWorld({ private: true });
    w.world.add(pdev);
    // the log confirms no invitation of the page: no row and no "none", the link leads on
    w.client.on(`GET /v1/orgs/${w.org}/invites`, () => ({ invites: [], next_before: 'c1', total: 23 }));
    mount(w, at, `/o/${w.org}/devices`);
    const link = await screen.findByTestId('devices.invites-list.show-all');
    expect(link).toHaveTextContent('Show all 23');
    expect(link).toHaveAttribute('href', `/o/${w.org}/devices/invites`);
    expect(screen.queryByTestId('devices.invites.empty')).toBeNull();
    expect(w.client.of(`GET /v1/orgs/${w.org}/invites`).map((call) => call.target)).toEqual([
      `/v1/orgs/${w.org}/invites?kind=device&state=open&limit=10`,
    ]);
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}/device-candidates`, () => ({ candidates: [] }));
    const candidate = {
      device_id: pdev.id,
      platform_seq: 2,
      pub: pdev.identity.public(),
      online: true,
      capacity: CAPACITY,
      capacity_low: false,
    };
    w.client.on(`GET /v1/workgroups/${one}/device-candidates`, () => ({
      candidates: [candidate],
      next_before: null,
      truncated: true,
    }));
    fireEvent.click(screen.getByTestId('devices.assign.open'));
    fireEvent.change(screen.getByTestId('devices.assign.scope'), { target: { value: one } });
    await waitFor(() => expect(screen.getAllByTestId('devices.assign.candidate')).toHaveLength(1));
    expect(screen.getByTestId('devices.assign.truncated')).toHaveTextContent('only part');
    expect(screen.queryByTestId('devices.assign.reading')).toBeNull();
    expect(screen.queryByTestId('devices.assign.candidates.partial')).toBeNull();
  });

  it('asks the hub for ten candidates and searches them there, the chosen one staying chosen', async () => {
    const { w, one, pdev } = await deviceWorld({ private: true });
    w.world.add(pdev);
    const candidate = (id: string) => ({
      device_id: id,
      platform_seq: 2,
      pub: pdev.identity.public(),
      online: false,
      capacity: null,
      capacity_low: false,
    });
    // more than ten devices; the last one is certified in the platform log, so it can be chosen
    const every = [...Array.from({ length: 25 }, (_, index) => `cand-${String(index).padStart(2, '0')}`), pdev.id];
    const path = `GET /v1/workgroups/${one}/device-candidates`;
    const asked = () => w.client.of(path).map((call) => new URL(call.target, 'https://hub.example').searchParams);
    let broken = false;
    let held: Promise<void> | null = null;
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}/device-candidates`, () => ({ candidates: [] }));
    w.client.on(path, async (_body, target) => {
      await held;
      if (broken) throw new HubError('unavailable', 503);
      const search = new URL(String(target), 'https://hub.example').searchParams.get('search') ?? '';
      const found = every.filter((id) => id.includes(search));
      return {
        candidates: found.slice(0, 10).map(candidate),
        next_before: found.length > 10 ? 'k1' : null,
        total: found.length,
      };
    });
    mount(w, at, `/o/${w.org}/devices`);
    fireEvent.click(screen.getByTestId('devices.assign.open'));
    fireEvent.change(screen.getByTestId('devices.assign.scope'), { target: { value: one } });
    const shown = () => screen.queryAllByTestId('devices.assign.candidate').map((row) => row.dataset.device);
    await waitFor(() => expect(shown()).toHaveLength(10));
    expect(screen.getByTestId('devices.assign.candidates.partial')).toHaveTextContent('There are more');
    expect(asked().map(String)).toEqual(['limit=10']);
    const search = screen.getByTestId('devices.assign.candidates.search');
    // one the first answer does not hold: the hub finds it, asked once for the whole text
    fireEvent.change(search, { target: { value: pdev.id.slice(0, 20) } });
    fireEvent.change(search, { target: { value: ` ${pdev.id} ` } });
    expect(shown()).toEqual([]);
    await waitFor(() => expect(shown()).toEqual([pdev.id]));
    expect(asked().map(String)).toEqual(['limit=10', `search=${pdev.id}&limit=10`]);
    expect(screen.queryByTestId('devices.assign.reading')).toBeNull();
    expect(screen.queryByTestId('devices.assign.candidates.chosen')).toBeNull();
    expect(screen.getByTestId('devices.assign.confirm')).toBeDisabled();
    fireEvent.click(within(screen.getByTestId('devices.assign.candidate')).getByRole('radio'));
    expect(screen.getByTestId('devices.assign.confirm')).toBeEnabled();
    // the chosen device stays named while the search hides it, and stays chosen
    let answer: () => void = () => undefined;
    held = new Promise((resolve) => (answer = resolve));
    fireEvent.change(search, { target: { value: 'no such device' } });
    expect(await screen.findByTestId('devices.assign.reading')).toBeInTheDocument();
    answer();
    await waitFor(() => expect(screen.getByTestId('devices.assign.candidates.none')).toBeInTheDocument());
    expect(screen.getByTestId('devices.assign.candidates.chosen')).toHaveTextContent(
      `Chosen (1): Device without a name · ID: ${pdev.id}`,
    );
    expect(screen.getByTestId('devices.assign.confirm')).toBeEnabled();
    // a search that fails is said, and the next one is asked for
    broken = true;
    fireEvent.change(search, { target: { value: 'cand-2' } });
    expect(await screen.findByTestId('devices.assign.load-error')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('devices.assign.reading')).toBeNull();
    broken = false;
    fireEvent.change(search, { target: { value: 'cand-24' } });
    await waitFor(() => expect(shown()).toEqual(['cand-24']));
    expect(screen.queryByTestId('devices.assign.load-error')).toBeNull();
    // another workgroup has candidates of its own: nothing is chosen or searched there
    fireEvent.change(screen.getByTestId('devices.assign.scope'), { target: { value: w.world.defaultWg } });
    expect(await screen.findByTestId('devices.assign.none')).toBeInTheDocument();
    expect(screen.getByTestId('devices.assign.confirm')).toBeDisabled();
  });
});

describe('admin controls', () => {
  it('shows the platform-access reason from the error catalog instead of the assign button (ADR-026)', async () => {
    const { w } = await deviceWorld();
    mount(w, at, `/o/${w.org}/devices`);
    const denied = screen.getByTestId('devices.platform.denied');
    expect(denied).toHaveTextContent('No platform devices');
    expect(denied).toHaveTextContent('This organization may not use platform execution devices.');
    expect(screen.queryByTestId('devices.assign.open')).toBeNull();
  });

  it('adds an org device: code and command once, enrollment followed live, open invitations revocable', async () => {
    const { w, one } = await deviceWorld();
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(screen.getByTestId('devices.invites.empty')).toBeVisible());
    fireEvent.click(screen.getByTestId('devices.add.open'));
    fireEvent.click(screen.getByTestId('devices.add.cancel'));
    fireEvent.click(screen.getByTestId('devices.add.open'));
    expect(screen.getByTestId(`devices.add.wg.${w.world.defaultWg}`)).toBeChecked();
    fireEvent.click(screen.getByTestId(`devices.add.wg.${w.world.defaultWg}`));
    expect(screen.getByTestId('devices.add.submit')).toBeDisabled();
    fireEvent.click(screen.getByTestId(`devices.add.wg.${one}`));
    expect(screen.getByTestId('devices.add.expiry')).toHaveValue('24');
    fireEvent.change(screen.getByTestId('devices.add.expiry'), { target: { value: '72' } });
    fireEvent.click(screen.getByTestId('devices.add.submit'));
    const code = await screen.findByTestId('devices.add.code');
    const text = code.textContent!;
    expect(text).toMatch(/^[A-Z2-7]{5}-[A-Z2-7]{5}-[A-Z2-7]{5}-[A-Z2-7]{5}-[A-Z2-7]{6}$/);
    expect(screen.getByTestId('devices.add.command')).toHaveTextContent(
      `agent-runner enroll --hub https://hub.example --code ${text}`,
    );
    expect(screen.getByTestId('devices.add.warning')).toBeVisible();
    expect(screen.getByTestId('devices.add.expires')).toHaveTextContent('Valid until');
    fireEvent.click(screen.getByTestId('devices.add.copy-command'));
    await waitFor(() => expect(screen.getByTestId('devices.add.copy-command')).toHaveTextContent('Copied'));
    fireEvent.click(screen.getByTestId('devices.add.copy-code'));
    await waitFor(() => expect(screen.getByTestId('devices.add.copy-code')).toHaveTextContent('Copied'));
    expect(writeText).toHaveBeenCalledWith(text);
    expect(screen.getByTestId('devices.add.status')).toHaveAttribute('data-enrolled', 'false');
    const [invite] = [...w.hub.invites.values()];
    expect(invite!.kind).toBe('device');
    const entry = orgEntry(w.store.getState().orgs, w.org).log!;
    expect(entry.state.invites.get(invite!.invite_id)!.wgs).toEqual({ [one]: 'device' });
    await waitFor(() => expect(screen.getAllByTestId('devices.invites.item')).toHaveLength(1));
    // the device's accept arrives with the next verified log
    const known = entry.state.invites.get(invite!.invite_id)!;
    const accepted = entry.state.with({
      invites: new Map(entry.state.invites).set(invite!.invite_id, { ...known, acceptedSeq: 99 }),
    });
    act(() => setLog(w.store, w.org, { ...entry, state: accepted } as never));
    await waitFor(() => expect(screen.getByTestId('devices.add.status')).toHaveAttribute('data-enrolled', 'true'));
    expect(screen.getByTestId('devices.add.status')).toHaveTextContent('The device has enrolled.');
    fireEvent.click(screen.getByTestId('devices.add.done'));
    expect(screen.queryByTestId('devices.add.result')).toBeNull();
    // a failing copy leaves the label
    writeText.mockRejectedValueOnce(new Error('denied'));
  });

  it('offers the notarised runner package for a Mac next to the code (ADR-074)', async () => {
    const feed = {
      version: '2026.11.24.0800',
      package: 'DFX-Agent-Runner-2026.11.24.0800.pkg',
      notarized: true,
      expires: '2999-01-01T00:00:00Z',
    };
    let release: (value: Response) => void = () => undefined;
    const slow = new Promise<Response>((resolve) => {
      release = resolve;
    });
    const fetcher = vi
      .fn()
      .mockImplementationOnce(async () => slow)
      .mockImplementation(async () => new Response(JSON.stringify(feed), { status: 200 }));
    vi.stubGlobal('fetch', fetcher);
    try {
      const { w } = await deviceWorld();
      mount(w, at, `/o/${w.org}/devices`);
      // the first result closes before the feed arrives: nothing is set after it is gone
      fireEvent.click(screen.getByTestId('devices.add.open'));
      fireEvent.click(screen.getByTestId('devices.add.submit'));
      await screen.findByTestId('devices.add.code');
      fireEvent.click(screen.getByTestId('devices.add.done'));
      await act(async () => {
        release(new Response(JSON.stringify(feed), { status: 200 }));
        await slow;
      });
      fireEvent.click(screen.getByTestId('devices.add.open'));
      fireEvent.click(screen.getByTestId('devices.add.submit'));
      const link = await screen.findByTestId('devices.add.mac-download');
      expect(link).toHaveAttribute('href', '/downloads/runner/DFX-Agent-Runner-2026.11.24.0800.pkg');
      expect(link).toHaveAttribute('download');
      expect(link).toHaveTextContent('Download for Mac');
      expect(screen.getByTestId('devices.add.mac')).toHaveTextContent('it asks for this code');
      expect(fetcher).toHaveBeenCalledWith('/downloads/runner/latest.json', { cache: 'no-cache', credentials: 'omit' });
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('revokes open device invitations and shows failures of create, list and revoke', async () => {
    const { w } = await deviceWorld();
    mount(w, at, `/o/${w.org}/devices`);
    fireEvent.click(screen.getByTestId('devices.add.open'));
    fireEvent.click(screen.getByTestId('devices.add.submit'));
    await screen.findByTestId('devices.add.code');
    fireEvent.click(screen.getByTestId('devices.add.done'));
    await waitFor(() => expect(screen.getAllByTestId('devices.invites.item')).toHaveLength(1));
    const [invite] = [...w.hub.invites.values()];
    w.client.on(`POST /v1/orgs/${w.org}/invites/${invite!.invite_id}/revoke`, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(screen.getByTestId('devices.invites.menu.more'));
    fireEvent.click(screen.getByTestId('devices.invites.revoke'));
    await waitFor(() =>
      expect(screen.getByTestId('devices.invites.revoke-error')).toHaveAttribute('data-code', 'forbidden'),
    );
    // the list itself was read: nothing to read again
    expect(screen.queryByTestId('devices.invites.error')).toBeNull();
    w.client.on(`POST /v1/orgs/${w.org}/invites/${invite!.invite_id}/revoke`, async (raw) => {
      const { entry } = raw as { entry: Entry };
      const result = await w.hub.append(w.me.id, {
        expected_seq: w.world.log!.head.seq + 1,
        entries: [entry],
        wraps: [],
        events: [],
      });
      Object.assign(invite!, { state: 'revoked', status: 'revoked' });
      return { seq: result.head.seq };
    });
    fireEvent.click(screen.getByTestId('devices.invites.menu.more'));
    fireEvent.click(screen.getByTestId('devices.invites.revoke'));
    await waitFor(() => expect(screen.getByTestId('devices.invites.empty')).toBeVisible());
    w.client.on(`POST /v1/orgs/${w.org}/invites`, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(screen.getByTestId('devices.add.open'));
    fireEvent.click(screen.getByTestId('devices.add.submit'));
    await waitFor(() => expect(screen.getByTestId('devices.add.error')).toHaveAttribute('data-code', 'forbidden'));
    expect(screen.getByTestId('devices.add.submit')).toBeEnabled();
    const failing = await deviceWorld();
    failing.w.client.on(`GET /v1/orgs/${failing.w.org}/invites`, () => null);
    mount(failing.w, at, `/o/${failing.w.org}/devices`);
    await waitFor(() =>
      expect(screen.getAllByTestId('devices.invites.error').at(-1)).toHaveAttribute('data-code', 'unavailable'),
    );
  });

  it('shows the open invitations newest first', async () => {
    const { w, one } = await deviceWorld();
    mount(w, at, `/o/${w.org}/devices`);
    const add = async (count: number) => {
      fireEvent.click(await screen.findByTestId('devices.add.submit'));
      await screen.findByTestId('devices.add.code');
      fireEvent.click(screen.getByTestId('devices.add.done'));
      await waitFor(() => expect(screen.getAllByTestId('devices.invites.item')).toHaveLength(count));
    };
    fireEvent.click(screen.getByTestId('devices.add.open'));
    await add(1);
    fireEvent.click(screen.getByTestId('devices.add.open'));
    fireEvent.click(screen.getByTestId(`devices.add.wg.${w.world.defaultWg}`));
    fireEvent.click(screen.getByTestId(`devices.add.wg.${one}`));
    fireEvent.change(screen.getByTestId('devices.add.expiry'), { target: { value: '72' } });
    await add(2);
    const labels = () => screen.getAllByTestId('devices.invites.label').map((node) => node.textContent);
    // the ten newest keep the hub's order: no column orders a part of a list
    expect(labels()).toEqual(['One', 'Default']);
    expect(screen.queryByTestId('devices.invites.rows.sort')).toBeNull();
  });

  it('names an open invitation by its workgroups, by "Workgroup" without a name and by none it no longer has', async () => {
    const { w, one } = await deviceWorld();
    mount(w, at, `/o/${w.org}/devices`);
    fireEvent.click(screen.getByTestId('devices.add.open'));
    fireEvent.click(screen.getByTestId('devices.add.submit'));
    await screen.findByTestId('devices.add.code');
    fireEvent.click(screen.getByTestId('devices.add.done'));
    const text = () => screen.getByTestId('devices.invites.label').textContent;
    await waitFor(() => expect(text()).toBe('Default'));
    const entry = orgEntry(w.store.getState().orgs, w.org).log!;
    const [invite] = [...w.hub.invites.values()];
    const id = invite!.invite_id;
    const known = entry.state.invites.get(id)!;
    const unnamed = await idOf('wg without a name');
    const show = (invites: typeof entry.state.invites) =>
      act(() => setLog(w.store, w.org, { ...entry, state: entry.state.with({ invites }) } as never));
    show(new Map(entry.state.invites).set(id, { ...known, wgs: { [one]: 'device', [unnamed]: 'device' } }));
    expect(text()).toBe('One, Workgroup');
    // a newer log that no longer holds it: the list still shows the row until it is read again
    show(new Map([...entry.state.invites].filter(([other]) => other !== id)));
    expect(text()).toBe('Not assigned to a workgroup');
  });

  it('invites devices only once a workgroup is unlocked, but assigns to every workgroup (ADR-058)', async () => {
    const { w, one } = await deviceWorld({ private: true });
    w.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [w.org]: { ...orgs.byId[w.org]!, keys: new Map() } },
    }));
    mount(w, at, `/o/${w.org}/devices`);
    fireEvent.click(screen.getByTestId('devices.add.open'));
    expect(screen.getByTestId('devices.add.none')).toHaveTextContent('as soon as a workgroup is unlocked for you');
    expect(screen.getByTestId('devices.add.submit')).toBeDisabled();
    fireEvent.click(screen.getByTestId('devices.add.cancel'));
    fireEvent.click(screen.getByTestId('devices.assign.open'));
    const choices = within(screen.getByTestId('devices.assign.scope')).getAllByRole('option');
    expect(choices.map((option) => (option as HTMLOptionElement).value)).toEqual([w.world.defaultWg, one]);
    expect(screen.getByTestId('devices.assign')).toHaveTextContent('The device can then run tasks of this workgroup.');
    fireEvent.click(screen.getByTestId('devices.assign.cancel'));
    fireEvent.click(within(opened(item(w.others.dev1.id))).getByTestId('devices.item.to-wg'));
    expect(screen.getByTestId('devices.to-wg.none')).toHaveTextContent('already assigned to every workgroup');
  });
});

describe('assigning', () => {
  it('assigns a verified platform candidate; unverifiable ones cannot be chosen', async () => {
    const { w, one, pdev } = await deviceWorld({ private: true });
    w.world.add(pdev);
    const candidate = {
      device_id: pdev.id,
      platform_seq: 2,
      pub: pdev.identity.public(),
      online: true,
      capacity: CAPACITY,
      ...OLD_RUNNER_SERVED,
      capacity_low: true,
      capacity_reasons: ['promised'],
    };
    // without a readable capacity the hub's reason still stands, the queue without its number
    const forged = {
      ...candidate,
      device_id: w.others.dev1.id,
      online: false,
      capacity: null,
      memory_use: null,
      capacity_reasons: ['queued'],
    };
    let release: () => void = () => undefined;
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}/device-candidates`, () => ({ candidates: [] }));
    w.client.on(`GET /v1/workgroups/${one}/device-candidates`, async () => {
      await new Promise<void>((resolve) => (release = resolve));
      return { candidates: [forged, candidate] };
    });
    mount(w, at, `/o/${w.org}/devices`);
    fireEvent.click(screen.getByTestId('devices.assign.open'));
    await waitFor(() => expect(screen.getByTestId('devices.assign.none')).toBeVisible());
    fireEvent.change(screen.getByTestId('devices.assign.scope'), { target: { value: one } });
    expect(screen.getByTestId('devices.assign.loading')).toBeVisible();
    release();
    await waitFor(() => expect(screen.getAllByTestId('devices.assign.candidate')).toHaveLength(2));
    const [bad, good] = screen.getAllByTestId('devices.assign.candidate');
    expect(bad).toHaveAttribute('data-verified', 'false');
    expect(bad).toHaveTextContent('Not certified in the platform log');
    expect(bad).toHaveTextContent('Offline');
    expect(within(bad!).getByRole('radio')).toBeDisabled();
    expect(within(bad!).getByTestId('devices.assign.candidate.low')).toHaveTextContent(/^VM starts queued$/);
    expect(within(good!).getByTestId('devices.assign.candidate.low')).toHaveTextContent('All memory for VMs promised');
    expect(good).toHaveTextContent('0 of 8 GiB memory in use');
    expect(within(good!).getByRole('radio')).not.toBeChecked();
    expect(screen.getByTestId('devices.assign.confirm')).toBeDisabled();
    fireEvent.click(within(good!).getByRole('radio'));
    expect(within(good!).getByRole('radio')).toBeChecked();
    fireEvent.click(screen.getByTestId('devices.assign.confirm'));
    await waitFor(() => expect(screen.queryByTestId('devices.assign')).toBeNull());
    expect(w.world.state.assigned(pdev.id, one)).toBe(true);
  });

  it('shows a failing candidate list and a refused assignment', async () => {
    const { w, one, pdev } = await deviceWorld({ private: true });
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}/device-candidates`, () => {
      throw new HubError('forbidden', 403);
    });
    w.client.on(`GET /v1/workgroups/${one}/device-candidates`, () => ({
      candidates: [{ device_id: pdev.id, platform_seq: 2, pub: pdev.identity.public() }],
    }));
    w.client.on(`POST /v1/orgs/${w.org}/log`, () => {
      throw new HubError('platform_access_denied', 403);
    });
    mount(w, at, `/o/${w.org}/devices`);
    fireEvent.click(screen.getByTestId('devices.assign.open'));
    await waitFor(() =>
      expect(screen.getByTestId('devices.assign.load-error')).toHaveAttribute('data-code', 'forbidden'),
    );
    fireEvent.change(screen.getByTestId('devices.assign.scope'), { target: { value: one } });
    fireEvent.click(await screen.findByRole('radio'));
    await waitFor(() => expect(screen.getByTestId('devices.assign.confirm')).toBeEnabled());
    fireEvent.click(screen.getByTestId('devices.assign.confirm'));
    await waitFor(() =>
      expect(screen.getByTestId('devices.assign.error')).toHaveAttribute('data-code', 'platform_access_denied'),
    );
    expect(screen.getByTestId('devices.assign.error')).toHaveTextContent('No platform devices');
  });

  it('assigns an org device to a further workgroup', async () => {
    const { w, one } = await deviceWorld();
    const dev2 = w.others.dev2;
    w.world.add(dev2);
    mount(w, at, `/o/${w.org}/devices`);
    fireEvent.click(within(opened(item(dev2.id))).getByTestId('devices.item.to-wg'));
    expect(screen.getByTestId('devices.to-wg.wg')).toHaveValue(one);
    fireEvent.change(screen.getByTestId('devices.to-wg.wg'), { target: { value: one } });
    fireEvent.click(screen.getByTestId('devices.to-wg.confirm'));
    await waitFor(() => expect(screen.queryByTestId('devices.to-wg')).toBeNull());
    expect(w.world.state.assigned(dev2.id, one)).toBe(true);
    await waitFor(() => expect(within(item(dev2.id)).getByTestId('devices.item.wgs')).toHaveTextContent('One'));
  });
});

/** A host like the one of the finding of 2026-12-02 (placeholder numbers): 488 GiB above the reserve, 229 GiB in use,
 *  36 cores, 259 GiB free for new VMs. */
const BUSY = {
  vm_memory_budget_mib: 499_712,
  vm_memory_used_mib: 234_496,
  pool_ready: 0,
  cpus: 36,
  memory_total_mib: 524_288,
  memory_free_mib: 265_216,
};

/** The hub's figures of a capacity (`Capacity.fields`), written out per case: the client computes none of them. */
type Served = Pick<HubDevice, 'capacity_low' | 'memory_use' | 'load'> & {
  readonly capacity_reasons: readonly string[];
};
type Load = NonNullable<HubDevice['load']>;
const BUSY_MEMORY = { used_mib: 234_496, budget_mib: 499_712, share: 234_496 / 499_712, low_below_mib: 49_971.2 };
/** A load as the hub serves it (`load_json`): the score is the larger of the two figures (the hub's rule, written
 *  out for the test rows). */
const loadOf = (cpu: number, memory: number, fresh = true): Load => ({
  score_pct: Math.max(cpu, memory),
  cpu_pct: cpu,
  memory_pct: memory,
  measured_at: '2026-12-04T12:00:00.000Z',
  fresh,
});
// the shared fixture's first row is BUSY (contracts/fixtures/api/org-devices.response/valid/capacity-figures.json):
// its CPU fully in use, which is its load score and no capacity warning
const BUSY_SERVED: Served = {
  capacity_low: false,
  capacity_reasons: [],
  memory_use: { ...BUSY_MEMORY, short: false },
  load: loadOf(100, 47),
};
/** The same host with less than a tenth of its memory free: the warning names the memory. */
const TIGHT = { ...BUSY, memory_free_mib: 40_000 };
const TIGHT_SERVED: Served = {
  ...BUSY_SERVED,
  capacity_low: true,
  capacity_reasons: ['memory'],
  memory_use: { ...BUSY_MEMORY, short: true },
  load: loadOf(6, 92),
};
/** The figures of `BUSY_SERVED` with the reasons the hub names: its memory short exactly by the really free memory
 *  (the hub's `memory_use.short`). */
const byReasons = (reasons: readonly string[]): Served => ({
  ...BUSY_SERVED,
  capacity_low: reasons.length > 0,
  capacity_reasons: reasons,
  memory_use: { ...BUSY_MEMORY, short: reasons.includes('memory') },
});
const OLD_RUNNER_SERVED: Served = {
  capacity_low: true,
  capacity_reasons: ['unreported'],
  memory_use: { used_mib: 0, budget_mib: 8192, share: 0, short: false, low_below_mib: 819.2 },
  load: null,
};

describe('the load score with its two bars, and the reason of the warning (E-71, DEVICE-CPU)', () => {
  /** The device card of a hub row with `capacity` and the hub's figures of it (`Capacity.fields`): written out, or
   *  only the reasons the hub names (`byReasons`). */
  async function shown(capacity: HubDevice['capacity'], served: Served | readonly string[] = ['memory']) {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    devices[0] = hubRow(w.others.dev1.id, { capacity, ...('capacity_low' in served ? served : byReasons(served)) });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(w.others.dev1.id)).getByTestId('devices.item.memory')).toBeVisible());
    return item(w.others.dev1.id);
  }

  const bar = (node: HTMLElement) => node.querySelector<HTMLElement>('[role="meter"] > div')!;
  /** The text of a node with every white space (also the no-break space before a percent sign) as one space. */
  const plain = (node: HTMLElement | null) => node?.textContent?.replace(/\s+/g, ' ') ?? null;

  it('renders the figures of the shared fixture as the hub served them', async () => {
    // the hub tests produce these rows and the agent tool prints them (one rule, one presentation each)
    const [busy, both, calm, old] = FIGURE_ROWS;
    const texts = async (row: HubDevice) => {
      const { capacity_low, capacity_reasons, memory_use, load } = row;
      const served = { capacity_low, capacity_reasons: capacity_reasons ?? [], memory_use, load };
      cleanup();
      const node = await shown(row.capacity, served);
      const badge = within(node).queryByTestId('devices.item.capacity-low');
      return {
        load: plain(within(node).getByTestId('devices.item.load')),
        cpu: plain(within(node).queryByTestId('devices.item.cpu')),
        ram: plain(within(node).queryByTestId('devices.item.ram')),
        memory: plain(within(node).getByTestId('devices.item.memory')),
        short: within(node).getByTestId('devices.item.memory').dataset.short,
        badge: plain(badge),
        reasons: badge?.dataset.reasons ?? null,
      };
    };
    // a CPU at 100 % is the device's load and no warning: the warning shows room for a new VM
    expect(await texts(busy!)).toEqual({
      load: 'Load 100%',
      cpu: 'CPU 100% in use',
      ram: 'Memory of the device 47% in use',
      memory: '229 of 488 GiB memory in use',
      short: 'false',
      badge: null,
      reasons: null,
    });
    expect(await texts(both!)).toEqual({
      load: 'Load 95%',
      cpu: 'CPU 95% in use',
      ram: 'Memory of the device 94% in use',
      memory: '60 of 64 GiB memory in use',
      short: 'true',
      badge: 'Capacity low: memory',
      reasons: 'memory',
    });
    expect(await texts(calm!)).toEqual({
      load: 'Load 50%',
      cpu: 'CPU 50% in use',
      ram: 'Memory of the device 13% in use',
      memory: '8 of 64 GiB memory in use',
      short: 'false',
      badge: null,
      reasons: null,
    });
    // an older runner: no load measurement (a dash) and no free memory reported, which the badge says (VM-SLOTS)
    expect(await texts(old!)).toEqual({
      load: 'Load –',
      cpu: null,
      ram: null,
      memory: '32 of 32 GiB memory in use',
      short: 'false',
      badge: 'Free memory not reported',
      reasons: 'unreported',
    });
  });

  it('shows the load first: the score, then the CPU and the RAM use as two bars without a verdict', async () => {
    const row = await shown(BUSY, BUSY_SERVED);
    const load = within(row).getByTestId('devices.item.load');
    expect(load).toHaveTextContent(/^Load 100%$/);
    expect(load).toHaveAttribute('data-load', 'fresh');
    expect(load.className).toContain('text-gray-900');
    const cpu = within(row).getByTestId('devices.item.cpu');
    expect(cpu).toHaveTextContent(/^CPU 100% in use$/);
    // the bars of the load carry no verdict: the score orders the devices, nothing is "short"
    expect(cpu).toHaveAttribute('data-short', 'false');
    expect(bar(cpu).className).toContain('bg-blue-700');
    expect(bar(cpu).style.width).toBe('100%');
    const meter = within(cpu).getByRole('meter');
    expect(meter).toHaveAttribute('aria-valuenow', '100');
    expect(meter).toHaveAttribute('aria-valuemax', '100');
    // English writes the percent sign directly after its number (`Intl`): no space, so nothing can wrap
    expect(meter).toHaveAccessibleName('CPU 100% in use');
    const ram = within(row).getByTestId('devices.item.ram');
    expect(ram).toHaveTextContent(/^Memory of the device 47% in use$/);
    expect(ram).toHaveAttribute('data-short', 'false');
    expect(bar(ram).style.width).toBe('47%');
    expect(within(ram).getByRole('meter')).toHaveAttribute('aria-valuenow', '47');
    // the load stands first in the capacity block, then the memory of the VM budget (with its promise and queue)
    const block = within(row).getByTestId('devices.item.capacity');
    expect([...block.children].map((node) => (node as HTMLElement).dataset.testid)).toEqual([
      'devices.item.load.block',
      'devices.item.memory.block',
    ]);
    const first = within(row).getByTestId('devices.item.load.block');
    expect([...first.children].map((node) => (node as HTMLElement).dataset.testid)).toEqual([
      'devices.item.load',
      'devices.item.cpu',
      'devices.item.ram',
    ]);
    const memory = within(row).getByTestId('devices.item.memory');
    expect(within(row).getByTestId('devices.item.memory.block').firstElementChild).toBe(memory);
    expect(memory).toHaveTextContent('229 of 488 GiB memory in use');
    expect(memory).toHaveAttribute('data-short', 'false');
    expect(bar(memory).className).toContain('bg-blue-700');
    // the CPU bar names no cores, so they are a detail; the installed memory stands beside the memory bar with the
    // reserve that makes its total smaller, not a second time in the details (06-web.md section 12.3b, ADR-760)
    expect(within(row).getByTestId('devices.item.details')).toHaveTextContent('CPUs: 36');
    expect(within(row).getByTestId('devices.item.memory.reserve')).toHaveTextContent(
      /^512 GiB installed; the bar leaves out the reserve of the system$/,
    );
    expect(infoTexts('devices.item.values.info', row)).toEqual([
      expect.stringMatching(/^Measured on the physical device by its runner\./),
    ]);
    // a device at 100 % load has no warning for it, and exactly one figure of its load on its card (E-61)
    expect(within(row).queryByTestId('devices.item.capacity-low')).toBeNull();
    expect(within(row).queryByTestId('devices.item.capacity-low.why')).toBeNull();
    expect(within(row).getAllByTestId('devices.item.load')).toHaveLength(1);
  });

  it('writes the three percentages for the German locale, each sign kept on the line of its number', () => {
    const bars = (load: Load) =>
      render(
        <I18nProvider value={createI18n('de')}>
          <CapacityBars hub={hubRow('d1', { capacity: BUSY, ...BUSY_SERVED, load })} />
        </I18nProvider>,
      );
    bars(loadOf(100, 47));
    // a percent sign keeps its number on the same line (a no-break space, U+00A0, written by `Intl`); the exact
    // characters are compared, so a plain space fails
    const NBSP = String.fromCharCode(0xa0);
    expect(screen.getByTestId('devices.item.load').textContent).toBe(`Auslastung 100${NBSP}%`);
    const cpu = screen.getByTestId('devices.item.cpu');
    expect(cpu.textContent).toBe(`CPU zu 100${NBSP}% ausgelastet`);
    expect(within(cpu).getByRole('meter').getAttribute('aria-label')).toBe(`CPU zu 100${NBSP}% ausgelastet`);
    expect(screen.getByTestId('devices.item.ram').textContent).toBe(`Arbeitsspeicher des Geräts zu 47${NBSP}% belegt`);
    cleanup();
    bars(loadOf(63, 47));
    expect(screen.getByTestId('devices.item.load').textContent).toBe(`Auslastung 63${NBSP}%`);
    cleanup();
    bars(loadOf(63, 47, false));
    expect(screen.getByTestId('devices.item.load').textContent).toBe(`Auslastung 63${NBSP}% · keine aktuelle Messung`);
  });

  it('greys a score the hub does not count as fresh and says that there is no current measurement', async () => {
    const row = await shown(BUSY, { ...BUSY_SERVED, load: loadOf(63, 47, false) });
    const load = within(row).getByTestId('devices.item.load');
    expect(load).toHaveTextContent(/^Load 63% · no current measurement$/);
    expect(load).toHaveAttribute('data-load', 'stale');
    expect(load.className).toContain('text-gray-600');
    // the hub judges the age (`fresh`); the client compares no time
    expect(within(row).getByTestId('devices.item.cpu')).toHaveTextContent('CPU 63% in use');
    expect(within(row).getByTestId('devices.item.ram')).toHaveTextContent('Memory of the device 47% in use');
  });

  it('shows a dash for a device that never reported a measurement, and the score alone without its figures', async () => {
    let row = await shown(BUSY, { ...BUSY_SERVED, load: null });
    const none = within(row).getByTestId('devices.item.load');
    expect(none).toHaveTextContent(/^Load –$/);
    expect(none).toHaveAttribute('data-load', 'none');
    expect(within(row).queryByTestId('devices.item.cpu')).toBeNull();
    expect(within(row).queryByTestId('devices.item.ram')).toBeNull();
    cleanup();
    row = await shown(BUSY, { ...BUSY_SERVED, load: { ...loadOf(63, 47), cpu_pct: null, memory_pct: null } });
    expect(within(row).getByTestId('devices.item.load')).toHaveTextContent(/^Load 63%$/);
    expect(within(row).queryByTestId('devices.item.cpu')).toBeNull();
    expect(within(row).queryByTestId('devices.item.ram')).toBeNull();
  });

  it('names the memory when less than a tenth is free, with the rule and the numbers in its (i)', async () => {
    const row = await shown(TIGHT, TIGHT_SERVED);
    expect(within(row).getByTestId('devices.item.memory')).toHaveAttribute('data-short', 'true');
    expect(bar(within(row).getByTestId('devices.item.memory')).className).toContain('bg-red-700');
    // the load of the device is its own figure: 92% of its RAM in use, a bar without a verdict
    expect(within(row).getByTestId('devices.item.load')).toHaveTextContent(/^Load 92%$/);
    expect(within(row).getByTestId('devices.item.cpu')).toHaveTextContent('CPU 6% in use');
    expect(bar(within(row).getByTestId('devices.item.cpu')).style.width).toBe('6%');
    expect(within(row).getByTestId('devices.item.ram')).toHaveAttribute('data-short', 'false');
    const badge = within(row).getByTestId('devices.item.capacity-low');
    expect(badge).toHaveTextContent(/^Capacity low: memory$/);
    expect(badge).toHaveAttribute('data-reasons', 'memory');
    expect(badge).toHaveAttribute('data-tone', 'bad');
    fireEvent.click(within(row).getByRole('button', { name: 'Why “Capacity low: memory”' }));
    const sheet = screen.getByTestId('devices.item.capacity-low.why.sheet');
    expect(sheet).toHaveAttribute('role', 'dialog');
    expect(sheet).toHaveAccessibleName('What is short');
    const text = screen.getByTestId('devices.item.capacity-low.why.text');
    expect(text).toHaveTextContent('The hub names what is short of the room for a new VM');
    // the CPU is no reason of the warning (E-71); the rule names it only for the room of a new VM
    // the order of the text is that of `agent_hub.scheduler.core.judge` and `order` (ADR-3028)
    for (const sentence of [
      'a running one first, then one that is starting, then a stopped one',
      'only without one to a device whose free CPU, memory and disk hold a new VM',
      'short of memory or disk or has VMs in its queue takes the session only when no other is left',
      'many prompts still wait for their delivery is passed over while another one remains',
      'enough free memory counts first, then enough disk, then the less memory its queue waits for',
      'the least work for the size of the device decides, then how much of it is free',
    ]) {
      expect(text).toHaveTextContent(sentence);
    }
    expect(text.textContent!.match(/CPU/g)).toHaveLength(1);
    expect(screen.queryByTestId('devices.capacity-low.why.cpu')).toBeNull();
    expect(screen.getByTestId('devices.capacity-low.why.memory')).toHaveTextContent(
      'Memory: 39.1 of 488 GiB free for new VMs, less than 10 % (48.8 GiB) – low.',
    );
    expect(screen.queryByTestId('devices.capacity-low.why.unknown')).toBeNull();
    fireEvent.click(screen.getByTestId('devices.item.capacity-low.why.close'));
    expect(screen.queryByTestId('devices.item.capacity-low.why.sheet')).toBeNull();
  });

  it('reads a row that still names the removed reasons `cpu` and `slots` without them', async () => {
    const row = await shown(TIGHT, { ...TIGHT_SERVED, capacity_reasons: ['cpu', 'memory', 'slots'] });
    const badge = within(row).getByTestId('devices.item.capacity-low');
    expect(badge).toHaveTextContent(/^Capacity low: memory$/);
    expect(badge).toHaveAttribute('data-reasons', 'memory');
  });

  it('keeps the open (i) when a poll ends the warning, then gives the focus to the device row', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { w, devices } = await deviceWorld({ as: 'bob' });
    devices[0] = hubRow(w.others.dev1.id, { capacity: TIGHT, ...TIGHT_SERVED });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(w.others.dev1.id)).getByTestId('devices.item.capacity-low')).toBeVisible());
    fireEvent.click(within(item(w.others.dev1.id)).getByTestId('devices.item.capacity-low.why'));
    expect(screen.getByTestId('devices.item.capacity-low.why.close')).toHaveFocus();
    // memory is given back: the warning ends while the sheet is read
    devices[0] = hubRow(w.others.dev1.id, { capacity: BUSY, ...BUSY_SERVED });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(within(item(w.others.dev1.id)).queryByTestId('devices.item.capacity-low')).toBeNull());
    expect(screen.getByTestId('devices.item.capacity-low.why.sheet')).toBeVisible();
    expect(screen.getByTestId('devices.capacity-low.why.memory')).toHaveTextContent(
      'Memory: 259 of 488 GiB free for new VMs, at least 10 % (48.8 GiB) – not low.',
    );
    expect(screen.getByTestId('devices.capacity-low.why.ended')).toBeVisible();
    fireEvent.click(screen.getByTestId('devices.item.capacity-low.why.close'));
    await waitFor(() => expect(screen.queryByTestId('devices.item.capacity-low.why')).toBeNull());
    expect(screen.queryByTestId('devices.item.capacity-low.why.sheet')).toBeNull();
    // in the device's detail the focus stays in the dialog
    expect(screen.getByTestId('devices.detail')).toContainElement(document.activeElement as HTMLElement);
  });

  it('keeps the focus in the detail when the warning of its device ends', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { w, devices } = await deviceWorld({ as: 'bob' });
    const { dev1 } = w.others;
    devices[0] = hubRow(dev1.id, { capacity: TIGHT, ...TIGHT_SERVED });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(dev1.id)).getByTestId('devices.item.capacity-low')).toBeVisible());
    within(item(dev1.id)).getByTestId('devices.item.capacity-low.why').focus();
    devices[0] = hubRow(dev1.id, { capacity: BUSY, ...BUSY_SERVED });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(within(item(dev1.id)).queryByTestId('devices.item.capacity-low.why')).toBeNull());
    // the device's card, whose (i) had the focus, has it now: the focus stays in the detail
    expect(item(dev1.id)).toHaveFocus();
  });

  it('gives no focus to the row when the focus had left the (i) before the warning ended', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { w, devices } = await deviceWorld({ as: 'bob' });
    const { dev1 } = w.others;
    devices[0] = hubRow(dev1.id, { capacity: TIGHT, ...TIGHT_SERVED });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(dev1.id)).getByTestId('devices.item.capacity-low')).toBeVisible());
    const why = within(item(dev1.id)).getByTestId('devices.item.capacity-low.why');
    why.focus();
    expect(why).toHaveFocus();
    // the focus leaves the badge (to the page) before the poll ends the warning
    act(() => why.blur());
    expect(document.body).toHaveFocus();
    devices[0] = hubRow(dev1.id, { capacity: BUSY, ...BUSY_SERVED });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(within(item(dev1.id)).queryByTestId('devices.item.capacity-low.why')).toBeNull());
    expect(item(dev1.id)).not.toHaveFocus();
    expect(document.body).toHaveFocus();
  });

  it('names the memory by the reasons alone, red', async () => {
    const row = await shown(TIGHT);
    const badge = within(row).getByTestId('devices.item.capacity-low');
    expect(badge).toHaveTextContent(/^Capacity low: memory$/);
    expect(badge).toHaveAttribute('data-tone', 'bad');
    expect(within(row).getByTestId('devices.item.memory')).toHaveAttribute('data-short', 'true');
  });

  it('says that a runner reports no free memory, amber, and calls nothing short', async () => {
    const row = await shown({ ...CAPACITY, cpus: 8 }, OLD_RUNNER_SERVED);
    expect(within(row).queryByTestId('devices.item.cpu')).toBeNull();
    expect(within(row).getByTestId('devices.item.memory')).toHaveAttribute('data-short', 'false');
    expect(within(row).queryByTestId('devices.item.memory.promise')).toBeNull();
    expect(within(row).getByTestId('devices.item.details')).toHaveTextContent('CPUs: 8');
    const badge = within(row).getByTestId('devices.item.capacity-low');
    expect(badge).toHaveTextContent(/^Free memory not reported$/);
    expect(badge).toHaveAttribute('data-reasons', 'unreported');
    expect(badge).toHaveAttribute('data-tone', 'warn');
    fireEvent.click(within(row).getByTestId('devices.item.capacity-low.why'));
    expect(screen.getByTestId('devices.capacity-low.why.unknown')).toHaveTextContent(
      'has not reported its free memory',
    );
    expect(screen.queryByTestId('devices.capacity-low.why.cpu')).toBeNull();
    expect(screen.queryByTestId('devices.capacity-low.why.memory')).toBeNull();
    expect(screen.queryByTestId('devices.capacity-low.why.ended')).toBeNull();
  });

  it('says that the warning ended, not the old reason, when a poll ends it for such a runner while the (i) is open', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { w, devices } = await deviceWorld({ as: 'bob' });
    devices[0] = hubRow(w.others.dev1.id, { capacity: { ...CAPACITY }, ...OLD_RUNNER_SERVED });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(w.others.dev1.id)).getByTestId('devices.item.capacity-low')).toBeVisible());
    fireEvent.click(within(item(w.others.dev1.id)).getByTestId('devices.item.capacity-low.why'));
    expect(screen.getByTestId('devices.capacity-low.why.unknown')).toBeVisible();
    devices[0] = hubRow(w.others.dev1.id, { capacity: CAPACITY });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(screen.queryByTestId('devices.capacity-low.why.unknown')).toBeNull());
    expect(screen.getByTestId('devices.capacity-low.why.ended')).toHaveTextContent(
      'The warning has ended: nothing is short any more.',
    );
    expect(screen.getByTestId('devices.item.capacity-low.why.sheet')).toBeVisible();
  });
});

/** The device row of the owner's report (2026-12-04) as the hub serves it now: the contract fixture the hub's own
 *  test produces from the runner's heartbeat (tests/platform/hub/stream/test_capacity_state.py). */
const M6 = (m6Fixture as { devices: HubDevice[] }).devices[0]!;

/** The hub's figures of the M6 as its fixture serves them (`Capacity.fields`), for the reasons of `row`: the memory
 *  short exactly by the really free memory (a hub that names no reasons: by its warning), and the load of the
 *  fixture. The test builds these rows by the hub's rule; the client itself computes none of them. */
function m6Served(row: Partial<HubDevice>): Pick<HubDevice, 'memory_use' | 'load'> {
  const reasons = row.capacity_reasons ?? null;
  const short = reasons === null ? row.capacity_low === true : reasons.includes('memory');
  return { memory_use: { ...M6.memory_use, short }, load: M6.load };
}

describe('what is short, with its numbers (CAPACITY-STATE)', () => {
  async function card(row: Partial<HubDevice>) {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    const listed = hubRow(w.others.dev1.id, { ...m6Served(row), ...row });
    // a row without reasons is the one of a hub before CAPACITY-STATE: it sends none
    const { capacity_reasons: _none, ...older } = listed;
    devices[0] = 'capacity_reasons' in row ? listed : older;
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(w.others.dev1.id)).getByTestId('devices.item.memory')).toBeVisible());
    return item(w.others.dev1.id);
  }

  const why = (row: HTMLElement) => {
    fireEvent.click(within(row).getByTestId('devices.item.capacity-low.why'));
    return (id: string) => screen.getByTestId(`devices.capacity-low.why.${id}`);
  };

  it('names the queue of the M6, amber, with the measured, promised and queued memory side by side', async () => {
    const row = await card({ capacity: M6.capacity, capacity_low: true, capacity_reasons: M6.capacity_reasons! });
    const memory = within(row).getByTestId('devices.item.memory');
    expect(memory).toHaveTextContent('16 of 28 GiB memory in use');
    // 12 GB are really free: the memory bar is not red
    expect(memory).toHaveAttribute('data-short', 'false');
    expect(within(row).getByTestId('devices.item.memory.promise')).toHaveTextContent(
      '16.4 of at most 56 GiB promised to VMs · Queue: 2 VM(s) with 16 GiB',
    );
    // the number of waiting VMs stands once on the card: in the queue line, not in the badge as well (12.3b)
    const badge = within(row).getByTestId('devices.item.capacity-low');
    expect(badge).toHaveTextContent(/^VM starts queued$/);
    expect(badge).toHaveAttribute('data-reasons', 'queued');
    expect(badge).toHaveAttribute('data-tone', 'warn');
    const line = why(row);
    // the device's load is the figure above the bars, no line of the warning (E-71)
    expect(screen.queryByTestId('devices.capacity-low.why.cpu')).toBeNull();
    expect(within(row).getByTestId('devices.item.load')).toHaveTextContent(/^Load 59%$/);
    expect(line('memory')).toHaveTextContent(
      'Memory: 11.5 of 28 GiB really free (measured), at least 10 % (2.8 GiB) – not low.',
    );
    expect(line('promised')).toHaveTextContent(
      // the promise does not bind here: its line names the promise alone, no free figure that is not its own
      'Promises: 16.4 of at most 56 GiB promised to VMs – not low.',
    );
    expect(line('queued')).toHaveTextContent(
      'Queue: 2 VM(s) wait for 16 GiB; after them less than 10 % (2.8 GiB) is left free – they will take the free memory.',
    );
    expect(screen.queryByTestId('devices.capacity-low.why.unknown')).toBeNull();
    expect(screen.queryByTestId('devices.capacity-low.why.hub')).toBeNull();
    // a percent sign keeps its number on the same line
    expect(line('memory').textContent).toContain('10\u00a0%');
  });

  it('says that all memory for VMs is promised while the RAM is free', async () => {
    const capacity = {
      ...M6.capacity,
      memory_free_mib: 0,
      memory_promised_mib: 57_344,
      memory_queued_mib: 0,
      vms_queued: 0,
    };
    const row = await card({ capacity, capacity_low: true, capacity_reasons: ['promised'] });
    expect(within(row).getByTestId('devices.item.memory')).toHaveAttribute('data-short', 'false');
    const badge = within(row).getByTestId('devices.item.capacity-low');
    expect(badge).toHaveTextContent(/^All memory for VMs promised$/);
    expect(badge).toHaveAttribute('data-tone', 'warn');
    const line = why(row);
    expect(line('promised')).toHaveTextContent(
      'Promises: 56 of at most 56 GiB promised to VMs, 0 GiB left for new VMs, less than 10 % (2.8 GiB) – all memory for VMs promised.',
    );
    expect(screen.queryByTestId('devices.capacity-low.why.queued')).toBeNull();
  });

  it('names the queue beside really short memory, with the verdict of the hub for both', async () => {
    const capacity = { ...M6.capacity, memory_free_mib: 1024, memory_measured_free_mib: 1024 };
    const row = await card({ capacity, capacity_low: true, capacity_reasons: ['memory', 'queued'] });
    expect(within(row).getByTestId('devices.item.capacity-low')).toHaveTextContent(
      /^Capacity low: memory · VM starts queued$/,
    );
    const line = why(row);
    expect(line('memory')).toHaveTextContent('– low.');
    expect(line('queued')).toHaveTextContent('– they will take the free memory.');
  });

  it('says that the memory is really short, red, and leaves out an empty queue', async () => {
    const capacity = { ...M6.capacity, memory_free_mib: 1024, memory_measured_free_mib: 1024, vms_queued: 0 };
    const row = await card({ capacity, capacity_low: true, capacity_reasons: ['memory'] });
    expect(within(row).getByTestId('devices.item.memory')).toHaveAttribute('data-short', 'true');
    // nothing waits: the line names the promise alone
    expect(within(row).getByTestId('devices.item.memory.promise')).toHaveTextContent(
      /^16.4 of at most 56 GiB promised to VMs$/,
    );
    const badge = within(row).getByTestId('devices.item.capacity-low');
    expect(badge).toHaveTextContent(/^Capacity low: memory$/);
    expect(badge).toHaveAttribute('data-tone', 'bad');
    const line = why(row);
    expect(line('memory')).toHaveTextContent(
      'Memory: 1 of 28 GiB really free (measured), less than 10 % (2.8 GiB) – low.',
    );
    expect(screen.queryByTestId('devices.capacity-low.why.queued')).toBeNull();
  });

  it('appends the promise to the host part of the warning', async () => {
    const capacity = { ...M6.capacity, memory_free_mib: 0, memory_measured_free_mib: 1024 };
    const row = await card({ capacity, capacity_low: true, capacity_reasons: ['memory', 'promised'] });
    expect(within(row).getByTestId('devices.item.capacity-low')).toHaveTextContent(
      /^Capacity low: memory · All memory for VMs promised$/,
    );
  });

  it('never colours a bar of the load: a CPU fully in use is no reason of the warning', async () => {
    const row = await card({
      capacity: M6.capacity,
      capacity_low: false,
      capacity_reasons: [],
      load: { ...M6.load!, score_pct: 100, cpu_pct: 100 },
    });
    expect(within(row).getByTestId('devices.item.cpu')).toHaveAttribute('data-short', 'false');
    expect(within(row).getByTestId('devices.item.load')).toHaveTextContent(/^Load 100%$/);
    expect(within(row).queryByTestId('devices.item.capacity-low')).toBeNull();
  });

  it('shows the promise without a queue, and the queue without a promise', async () => {
    const { memory_queued_mib: _q, vms_queued: _v, ...promiseOnly } = M6.capacity;
    let row = await card({ capacity: promiseOnly, capacity_low: false, capacity_reasons: [] });
    expect(within(row).getByTestId('devices.item.memory.promise')).toHaveTextContent(
      /^16.4 of at most 56 GiB promised to VMs$/,
    );
    cleanup();
    const { memory_promised_mib: _p, ...queueOnly } = M6.capacity;
    row = await card({ capacity: queueOnly, capacity_low: false, capacity_reasons: [] });
    expect(within(row).getByTestId('devices.item.memory.promise')).toHaveTextContent(/^Queue: 2 VM\(s\) with 16 GiB$/);
    expect(within(row).queryByTestId('devices.item.memory.promised')).toBeNull();
  });

  it('leaves the focus where it went when the (i) lost it before the warning ended', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { w, devices } = await deviceWorld({ as: 'bob' });
    const queued = { capacity: M6.capacity, capacity_low: true, capacity_reasons: ['queued'] };
    devices[0] = hubRow(w.others.dev1.id, queued);
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(w.others.dev1.id)).getByTestId('devices.item.capacity-low')).toBeVisible());
    const why = within(item(w.others.dev1.id)).getByTestId('devices.item.capacity-low.why');
    act(() => why.focus());
    act(() => why.blur());
    expect(document.activeElement).toBe(document.body);
    devices[0] = hubRow(w.others.dev1.id, { ...queued, capacity_low: false, capacity_reasons: [] });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() =>
      expect(within(item(w.others.dev1.id)).queryByTestId('devices.item.capacity-low.why')).toBeNull(),
    );
    // the (i) no longer held the focus: its row does not take it
    expect(item(w.others.dev1.id)).not.toHaveFocus();
  });

  it('keeps the plain red warning of a hub that names no reasons, and says it is the hub', async () => {
    const row = await card({ capacity: M6.capacity, capacity_low: true });
    expect(within(row).getByTestId('devices.item.memory')).toHaveAttribute('data-short', 'true');
    const badge = within(row).getByTestId('devices.item.capacity-low');
    expect(badge).toHaveTextContent(/^Capacity low$/);
    expect(badge).toHaveAttribute('data-reasons', '');
    expect(badge).toHaveAttribute('data-tone', 'bad');
    const line = why(row);
    // not the runner: it reports every figure; the hub names no verdict
    expect(line('hub')).toHaveTextContent('The hub does not name what is short yet (an older hub version)');
    expect(screen.queryByTestId('devices.capacity-low.why.unknown')).toBeNull();
    expect(screen.queryByTestId('devices.capacity-low.why.memory')).toBeNull();
  });
});

describe('whom a platform device serves (ADR-471)', () => {
  it('shows the organizations once beside the VMs and sessions, and says when the device joined by itself', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    const { dev1, dev2 } = w.others;
    devices[0] = hubRow(dev1.id, { serves: { orgs: 3, joined_by_itself: true, sessions: 5, vms: 2 } });
    devices[1] = hubRow(dev2.id, { serves: { orgs: 1, joined_by_itself: false, sessions: 0, vms: 0 } });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(dev1.id)).getByTestId('devices.item.serves')).toBeVisible());
    const joined = within(item(dev1.id)).getByTestId('devices.item.serves');
    // the sessions and VMs of `serves` are not repeated: the details name them already (one presentation, §12.3b)
    expect(joined).toHaveTextContent(/^Organizations served: 3/);
    expect(joined).not.toHaveTextContent(/sessions|VMs/);
    expect(within(joined).getByTestId('devices.item.serves.joined')).toHaveTextContent(
      'Joined by itself, without an assignment by an admin',
    );
    const assigned = within(item(dev2.id)).getByTestId('devices.item.serves');
    expect(assigned).toHaveTextContent(/^Organizations served: 1$/);
    expect(within(assigned).queryByTestId('devices.item.serves.joined')).toBeNull();
  });

  it('offers an admin only "Unpair" for a device that joined by itself: it would join again after an unassignment', async () => {
    const { w, devices, pdev } = await deviceWorld({ as: 'ada', selfJoin: true });
    devices.push(
      hubRow(pdev.id, { kind: 'platform', serves: { orgs: 1, joined_by_itself: true, sessions: 0, vms: 0 } }),
    );
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(opened(item(pdev.id))).getByTestId('devices.item.unpair')).toBeVisible());
    expect(within(opened(item(pdev.id))).queryByTestId('devices.unassign-org')).toBeNull();
    expect(within(item(pdev.id)).getByTestId('devices.item.serves.joined')).toBeVisible();
  });

  it('shows nothing of it for a device the hub reports no figures for', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    devices[0] = hubRow(w.others.dev1.id);
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(w.others.dev1.id)).getByTestId('devices.item.memory')).toBeVisible());
    expect(within(item(w.others.dev1.id)).queryByTestId('devices.item.serves')).toBeNull();
  });
});

describe('the whole organization (ADR-075)', () => {
  it('shows the capacity details, each once, and "Whole organization"', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    const dev1 = w.others.dev1;
    devices[0] = hubRow(dev1.id, {
      capacity: {
        ...CAPACITY,
        cpus: 8,
        memory_total_mib: 16384,
        disk_free_mib: 102912,
        vms_running: 2,
        sessions_active: 4,
      },
    });
    devices[1] = hubRow(w.others.dev2.id, {
      capacity: { ...CAPACITY },
    });
    await w.world.batch(w.others.ada, [{ type: 'device_assign_org', device: dev1.id }]);
    await w.sync();
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(dev1.id)).getByTestId('devices.item.details')).toBeVisible());
    const row = item(dev1.id);
    expect(row).toHaveAttribute('data-assigned-org', 'true');
    expect(item(w.others.dev2.id)).toHaveAttribute('data-assigned-org', 'false');
    expect(within(row).getByTestId('devices.item.org')).toHaveTextContent('Whole organization');
    const details = within(row).getByTestId('devices.item.details');
    for (const text of ['CPUs: 8', 'Free disk: 100.5 GiB', 'Running VMs: 2', 'Active sessions: 4']) {
      expect(details).toHaveTextContent(text);
    }
    // the installed memory stands beside the memory bar (8 of its 16 GiB above the reserve), not in the details
    expect(details).not.toHaveTextContent('Memory');
    expect(within(row).getByTestId('devices.item.memory.reserve')).toHaveTextContent(
      /^16 GiB installed; the bar leaves out the reserve of the system$/,
    );
    // the VMs of the user's workgroups are the drill-down of the card (the monitoring's, none here)
    expect(await within(row).findByTestId('devices.item.vms-toggle')).toHaveTextContent('VMs of your workgroups (0)');
    expect(screen.queryByTestId('devices.vm')).toBeNull();
    const other = item(w.others.dev2.id);
    // no number of VM places and no sessions per VM on any card (VM-SLOTS)
    expect(details).not.toHaveTextContent(/per VM|VMs: (up|as)/);
    expect(within(other).queryByTestId('devices.item.memory.reserve')).toBeNull();
    expect(screen.queryByTestId('devices.unassign-org')).toBeNull();
    expect(screen.queryByTestId('devices.item.assign-org')).toBeNull();
  });

  it('gives a listed device to the whole organization with the plain notice and removes it again', async () => {
    const { w, one } = await deviceWorld();
    const dev2 = w.others.dev2;
    w.world.add(dev2);
    mount(w, at, `/o/${w.org}/devices`);
    fireEvent.click(within(opened(item(dev2.id))).getByTestId('devices.item.assign-org'));
    expect(screen.getByTestId('devices.assign.org-notice')).toHaveTextContent('receives the keys of every workgroup');
    fireEvent.click(screen.getByTestId('devices.assign-org.confirm'));
    await waitFor(() => expect(screen.queryByTestId('devices.assign-org')).toBeNull());
    expect(w.world.state.orgAssigned(dev2.id)).toBe(true);
    await waitFor(() => expect(item(dev2.id)).toHaveAttribute('data-assigned-org', 'true'));
    expect(within(opened(item(dev2.id))).queryByTestId('devices.item.to-wg')).toBeNull();
    expect(within(opened(item(dev2.id))).queryByTestId('devices.item.assign-org')).toBeNull();
    fireEvent.click(within(opened(item(dev2.id))).getByTestId('devices.unassign-org'));
    fireEvent.click(screen.getByTestId('devices.unassign-org.confirm'));
    await waitFor(() => expect(item(dev2.id)).toHaveAttribute('data-assigned-org', 'false'));
    expect(w.world.state.assigned(dev2.id, w.world.defaultWg)).toBe(true);
    expect(w.world.state.assigned(dev2.id, one)).toBe(false);
  });

  it('gives a listed platform device to the organization by its certification', async () => {
    const { w, pdev } = await deviceWorld({ private: true });
    w.world.add(pdev);
    mount(w, at, `/o/${w.org}/devices`);
    fireEvent.click(within(opened(item(pdev.id))).getByTestId('devices.item.assign-org'));
    fireEvent.click(screen.getByTestId('devices.assign-org.confirm'));
    await waitFor(() => expect(screen.queryByTestId('devices.assign-org')).toBeNull());
    expect(w.world.state.orgAssigned(pdev.id)).toBe(true);
  });

  it('offers only the whole organization to a device that has every workgroup already', async () => {
    const { w } = await deviceWorld();
    mount(w, at, `/o/${w.org}/devices`);
    fireEvent.click(within(opened(item(w.others.dev1.id))).getByTestId('devices.item.to-wg'));
    expect(screen.getByTestId('devices.to-wg.wg')).toHaveValue('org');
    expect(screen.getByTestId('devices.assign.org-notice')).toBeVisible();
  });

  it('gives a platform device to the organization from the candidates of the default workgroup', async () => {
    const { w, pdev } = await deviceWorld({ private: true });
    w.world.add(pdev);
    const candidate = { device_id: pdev.id, platform_seq: 2, pub: pdev.identity.public(), online: true };
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}/device-candidates`, () => ({ candidates: [candidate] }));
    mount(w, at, `/o/${w.org}/devices`);
    fireEvent.click(screen.getByTestId('devices.assign.open'));
    expect(screen.queryByTestId('devices.assign.org-notice')).toBeNull();
    fireEvent.change(screen.getByTestId('devices.assign.scope'), { target: { value: 'org' } });
    expect(screen.getByTestId('devices.assign.org-notice')).toBeVisible();
    fireEvent.click(await screen.findByRole('radio'));
    fireEvent.click(screen.getByTestId('devices.assign.confirm'));
    await waitFor(() => expect(screen.queryByTestId('devices.assign')).toBeNull());
    expect(w.world.state.orgAssigned(pdev.id)).toBe(true);
  });

  it('offers the whole organization in the workgroup dialog of an org device and says why the runner refuses', async () => {
    const { w } = await deviceWorld();
    const dev2 = w.others.dev2;
    w.client.on(`POST /v1/orgs/${w.org}/log`, () => {
      throw new HubError('peer_outdated', 409);
    });
    mount(w, at, `/o/${w.org}/devices`);
    fireEvent.click(within(opened(item(dev2.id))).getByTestId('devices.item.to-wg'));
    expect(screen.queryByTestId('devices.assign.org-notice')).toBeNull();
    fireEvent.change(screen.getByTestId('devices.to-wg.wg'), { target: { value: 'org' } });
    expect(screen.getByTestId('devices.assign.org-notice')).toBeVisible();
    fireEvent.click(screen.getByTestId('devices.to-wg.confirm'));
    await waitFor(() =>
      expect(screen.getByTestId('devices.to-wg.error')).toHaveTextContent('A device needs an update'),
    );
  });
});

describe('unassign, unpair, rename', () => {
  it('unassigns with the rotation batch and unpairs the device', async () => {
    const { w, one } = await deviceWorld();
    const dev1 = w.others.dev1;
    mount(w, at, `/o/${w.org}/devices`);
    const chip = within(opened(item(dev1.id))).getAllByTestId('devices.item.unassign')[1]!;
    expect(chip).toHaveAccessibleName('Remove from One');
    fireEvent.click(chip);
    expect(screen.getByTestId('devices.unassign')).toHaveTextContent('Content it already read stays on the device.');
    fireEvent.click(screen.getByTestId('devices.unassign.confirm'));
    await waitFor(() => expect(screen.queryByTestId('devices.unassign')).toBeNull());
    expect(w.world.state.assigned(dev1.id, one)).toBe(false);
    expect(w.world.state.epoch('wg', one)).toBe(2);
    fireEvent.click(within(opened(item(dev1.id))).getByTestId('devices.item.unpair'));
    fireEvent.click(screen.getByTestId('devices.unpair.confirm'));
    await waitFor(() => expect(screen.queryByTestId('devices.unpair')).toBeNull());
    expect(w.world.state.member(dev1.id)).toBeNull();
    await waitFor(() =>
      expect(
        screen
          .getAllByTestId('devices.item')
          .filter((node) => node.dataset.detail === undefined)
          .map((node) => node.dataset.device),
      ).not.toContain(dev1.id),
    );
  });

  it('renames a device with a valid label', async () => {
    const { w } = await deviceWorld();
    const dev2 = w.others.dev2;
    label(w, dev2.id, 'Old');
    mount(w, at, `/o/${w.org}/devices`);
    fireEvent.click(within(opened(item(dev2.id))).getByTestId('devices.item.rename'));
    expect(screen.getByTestId('devices.rename.input')).toHaveValue('Old');
    fireEvent.change(screen.getByTestId('devices.rename.input'), { target: { value: '   ' } });
    expect(screen.getByTestId('devices.rename.confirm')).toBeDisabled();
    fireEvent.change(screen.getByTestId('devices.rename.input'), { target: { value: 'Mac Studio' } });
    fireEvent.click(screen.getByTestId('devices.rename.confirm'));
    await waitFor(() => expect(screen.queryByTestId('devices.rename')).toBeNull());
    const event = w.hub.events.at(-1) as { header: { kind: string; ref: string } };
    expect(event.header).toMatchObject({ kind: 'device.profile', ref: dev2.id });
    fireEvent.click(within(opened(item(w.others.dev1.id))).getByTestId('devices.item.rename'));
    expect(screen.getByTestId('devices.rename.input')).toHaveValue('');
  });
});

describe('retired devices (ADR-1006)', () => {
  const RETIRED = {
    at: '2026-12-12T10:15:30.123Z',
    by: '01930003-0000-7000-8000-000000000009',
    reason: 'Mac mini in office 2 is broken for good',
  };

  it('leaves a retired device out of the list and shows members who are no admins nothing of it', async () => {
    const { w, devices } = await deviceWorld({ as: 'bob' });
    devices[1] = hubRow(w.others.dev2.id, { retired: RETIRED });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(w.others.dev1.id)).getByTestId('devices.item.version')).toBeVisible());
    expect(
      screen
        .getAllByTestId('devices.item')
        .filter((node) => node.dataset.detail === undefined)
        .map((node) => node.dataset.device),
    ).toEqual([w.others.dev1.id]);
    expect(screen.queryByTestId('devices.retired')).toBeNull();
  });

  it('names each retired org device for an admin, with "Remove from the organization" through the unpair', async () => {
    const { w, devices, pdev } = await deviceWorld({ private: true });
    const dev2 = w.others.dev2;
    label(w, dev2.id, 'Office Mac');
    devices[1] = hubRow(dev2.id, { online: false, retired: RETIRED });
    // a retired platform device is only left out: the root's decertification takes it out of the log
    devices.push(hubRow(pdev.id, { kind: 'platform', online: false, retired: RETIRED }));
    mount(w, at, `/o/${w.org}/devices`);
    const notice = await screen.findByTestId('devices.retired');
    // what to do about them stands on the page, the rest behind the (i)
    expect(within(notice).getByTestId('devices.retired.remove-each')).toHaveTextContent(
      'Remove each device so that it cannot read new content.',
    );
    expect(infoTexts('devices.retired.info', notice)).toEqual([
      'A platform operator or an admin of this organization retired these devices: they no longer connect and are not ' +
        'listed.',
    ]);
    expect(
      screen
        .getAllByTestId('devices.item')
        .filter((node) => node.dataset.detail === undefined)
        .map((node) => node.dataset.device),
    ).toEqual([w.others.dev1.id]);
    const owed = within(notice).getAllByTestId('devices.retired.item');
    expect(owed.map((node) => node.dataset.device)).toEqual([dev2.id]);
    expect(within(owed[0]!).getByTestId('devices.retired.name')).toHaveTextContent('Office Mac');
    // the time relative, the exact time on demand
    expect(within(owed[0]!).getByTestId('devices.retired.time')).toHaveAttribute('data-variant', 'relative');
    expect(within(owed[0]!).getByTestId('devices.retired.reason')).toHaveTextContent(
      /^Mac mini in office 2 is broken for good$/,
    );
    const epoch = w.world.state.epoch('wg', w.world.defaultWg);
    fireEvent.click(within(opened(owed[0]!)).getByTestId('devices.retired.remove'));
    expect(screen.getByTestId('devices.unpair')).toHaveTextContent('Unpair Office Mac');
    fireEvent.click(screen.getByTestId('devices.unpair.confirm'));
    await waitFor(() => expect(screen.queryByTestId('devices.unpair')).toBeNull());
    // the remove batch with the rotation of everything the device could read
    expect(w.world.state.member(dev2.id)).toBeNull();
    expect(w.world.state.epoch('wg', w.world.defaultWg)).toBe(epoch + 1);
    await waitFor(() => expect(screen.queryByTestId('devices.retired')).toBeNull());
  });

  it('asks for at most ten devices in every read, also with further retired platform devices', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { w, devices, pdev } = await deviceWorld({ private: true });
    const { dev1, dev2 } = w.others;
    const list = `GET /v1/orgs/${w.org}/devices`;
    let first = devices;
    w.client.on(list, (_body, target) => {
      if (target.includes('kind=platform')) {
        // the hub has more of them than it names: the one of the log stands on a further page
        const other = hubRow('d-other', { kind: 'platform', retired: RETIRED });
        return { devices: [other], next_before: 'c1', total: 11 };
      }
      if (target.includes('retired=only')) return { devices: [], next_before: null, total: 0 };
      if (target.includes('retired=none')) return { devices: [...first], next_before: null, total: first.length };
      return { devices: [devices[0]!], next_before: null, total: 1 };
    });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(within(item(dev1.id)).getByTestId('devices.item.version')).toBeVisible());
    const targets = () => w.client.of(list).map((call) => call.target);
    await waitFor(() => expect(targets()).toContain(`/v1/orgs/${w.org}/devices?retired=only&kind=platform&limit=10`));
    // the retired device the ten do not name stays out of the list
    await waitFor(() => expect(deviceRow(pdev.id)).toBeUndefined());
    expect(deviceRow(dev2.id)).toBeDefined();
    // the read of the one open device, once it left the list, and the polls
    first = [devices[1]!];
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(targets()).toContain(`/v1/orgs/${w.org}/devices?device=${dev1.id}&limit=1`));
    for (const target of targets()) {
      const limit = Number(new URL(target, 'https://hub.example').searchParams.get('limit'));
      expect(limit, target).toBeGreaterThanOrEqual(1);
      expect(limit, target).toBeLessThanOrEqual(10);
    }
  });

  it('names at most ten and leads to every one with the total of the hub', () => {
    const items = Array.from({ length: 12 }, (_, index) => ({
      row: { id: `d${index}`, label: `Mac ${index}`, hub: null } as unknown as DeviceRow,
      retired: RETIRED,
    }));
    const onRemove = vi.fn();
    const shown = (count: number, total: number | null) =>
      render(
        <I18nProvider value={createI18n('en')}>
          <MemoryRouter>
            <RetiredNotices
              items={items.slice(0, count)}
              total={total}
              more={false}
              allTo="/o/o1/devices/all?state=retired"
              onRemove={onRemove}
            />
          </MemoryRouter>
        </I18nProvider>,
      );
    shown(12, 12);
    const rows = screen.getAllByTestId('devices.retired.item');
    expect(rows.map((node) => node.dataset.device)).toEqual(items.slice(0, 10).map((item) => item.row.id));
    const link = screen.getByTestId('devices.retired-list.show-all');
    expect(link).toHaveTextContent('Show all 12');
    expect(link).toHaveAttribute('href', '/o/o1/devices/all?state=retired');
    fireEvent.click(within(opened(rows[4]!)).getByTestId('devices.retired.remove'));
    expect(onRemove).toHaveBeenCalledWith(items[4]!.row);
    cleanup();
    shown(10, 10);
    expect(screen.getAllByTestId('devices.retired.item')).toHaveLength(10);
    expect(screen.queryByTestId('devices.retired-list.show-all')).toBeNull();
  });

  it('says that there is no device when every device of the log is retired', async () => {
    const { w, devices } = await deviceWorld();
    devices[0] = hubRow(w.others.dev1.id, { online: false, retired: RETIRED });
    devices[1] = hubRow(w.others.dev2.id, { online: false, retired: RETIRED });
    mount(w, at, `/o/${w.org}/devices`);
    expect(await screen.findByTestId('devices.empty')).toBeVisible();
    expect(within(screen.getByTestId('devices.retired')).getAllByTestId('devices.retired.item')).toHaveLength(2);
    expect(screen.queryAllByTestId('devices.item')).toHaveLength(0);
  });
});

describe('a device another person retired (ADR-5845, KONZEPT E-105)', () => {
  const mark = { at: '2026-12-12T10:15:30.123Z', by: '01930003-0000-7000-8000-000000000009', reason: 'sold' };
  const push = (w: OrgWorld, type: string, data: unknown) => act(() => void applyFrame(w.store, type, data, 0));
  /** The page of an admin who retires nothing, its polls stopped: what changes came by the live channel. */
  async function watching() {
    const { w, devices } = await deviceWorld();
    vi.useFakeTimers({ toFake: ['setInterval'] });
    mount(w, at, `/o/${w.org}/devices`);
    await waitFor(() => expect(deviceRow(w.others.dev1.id)).toBeDefined());
    const list = (of: string) =>
      w.client.of(`GET /v1/orgs/${w.org}/devices`).filter((call) => call.target.includes(`retired=${of}`)).length;
    await waitFor(() => expect(list('only')).toBe(1));
    return { w, devices, list, dev1: w.others.dev1.id, dev2: w.others.dev2.id };
  }

  it.each([
    ['on the live frame', 'device_retired', (id: string): unknown => ({ device_id: id })],
    ['after a reconnect that missed the frame', 'resync', (): unknown => ({ reason: 'buffer_overflow' })],
  ])('moves from the list to the retired ones %s, without a timer', async (_when, type, data) => {
    const { w, devices, list, dev1, dev2 } = await watching();
    expect(screen.queryByTestId('devices.retired')).toBeNull();
    const before = { none: list('none'), only: list('only') };
    devices[0] = hubRow(dev1, { online: false, retired: mark });
    push(w, type, data(dev1));
    await waitFor(() => expect(deviceRow(dev1)).toBeUndefined());
    expect((await screen.findByTestId('devices.retired.item')).dataset.device).toBe(dev1);
    expect(deviceRow(dev2)).toBeDefined();
    // both lists were read once more, by the frame alone
    expect({ none: list('none'), only: list('only') }).toEqual({ none: before.none + 1, only: before.only + 1 });
  });

  it('changes nothing and shows no error when the page does not list the device', async () => {
    const { w, list, dev1, dev2 } = await watching();
    const before = list('none');
    push(w, 'device_retired', { device_id: '01930014-0000-7000-8000-0000000000ff' });
    await waitFor(() => expect(list('none')).toBe(before + 1));
    await act(async () => undefined);
    expect(deviceRow(dev1)).toBeDefined();
    expect(deviceRow(dev2)).toBeDefined();
    expect(screen.queryByTestId('devices.retired')).toBeNull();
    expect(screen.queryByTestId('devices.error')).toBeNull();
  });
});

describe('retiring an own device (ADR-5845)', () => {
  const offered = (w: OrgWorld, on = true) =>
    setConfig(w.store, { features: { device_retirement: on } } as unknown as PlatformConfig);
  const more = (device: string) => within(opened(deviceRow(device)!));
  const ready = async (device: string) => {
    await waitFor(() => expect(deviceRow(device)).toBeDefined());
    fireEvent.click(more(device).getByTestId('devices.item.retire'));
    fireEvent.change(screen.getByTestId('platform-fleet.retire.reason'), { target: { value: 'sold' } });
    fireEvent.click(screen.getByTestId('platform-fleet.retire.understood'));
    return screen.getByTestId('platform-fleet.retire.dialog.confirm');
  };

  it('lets an admin retire an online device of the organization and reads the lists again at once', async () => {
    const { w, devices } = await deviceWorld();
    offered(w);
    const { dev1 } = w.others;
    label(w, dev1.id, 'Office Mac');
    const mark = { at: '2026-12-12T10:15:30.123Z', by: w.me.id, reason: 'sold' };
    const route = `POST /v1/platform/devices/${dev1.id}/retire`;
    w.client.on(route, () => {
      devices[0] = hubRow(dev1.id, { online: false, retired: mark });
      return {
        device_id: dev1.id,
        changed: true,
        retired: mark,
        kind: 'org',
        owner_org: w.org,
        owed: { platform_decertify: false, org_removal: [w.org] },
        sessions: 3,
        vms: 2,
      };
    });
    mount(w, at, `/o/${w.org}/devices`);
    const confirm = await ready(dev1.id);
    const dialog = screen.getByTestId('platform-fleet.retire.dialog');
    expect(dialog).toHaveTextContent('Retire Office Mac for good');
    expect(within(dialog).getByTestId('platform-fleet.retire.ends')).toHaveTextContent('connection ends at once');
    fireEvent.click(confirm);
    const result = await screen.findByTestId('devices.retire.result');
    expect(w.client.of(route).map((call) => call.body)).toEqual([{ reason: 'sold', confirm: dev1.id }]);
    expect(result).toHaveTextContent('Office Mac is retired.');
    expect(within(result).getByTestId('platform-fleet.retired.sessions')).toHaveTextContent('Sessions affected: 3');
    expect(within(result).getByTestId('platform-fleet.retired.vms')).toHaveTextContent('VMs affected: 2');
    expect(within(result).getByTestId('devices.retire.result.owed')).toHaveTextContent('must still remove the device');
    // without a poll: the device left the list and stands among the retired ones, whose list no poll reads
    await waitFor(() => expect(deviceRow(dev1.id)).toBeUndefined());
    expect((await screen.findByTestId('devices.retired.item')).dataset.device).toBe(dev1.id);
    fireEvent.click(screen.getByTestId('devices.retire.result.dismiss'));
    expect(screen.queryByTestId('devices.retire.result')).toBeNull();
  });

  it('says a repeat that owes nothing as what it is', async () => {
    const { w } = await deviceWorld();
    offered(w);
    const { dev2 } = w.others;
    w.client.on(`POST /v1/platform/devices/${dev2.id}/retire`, () => ({
      device_id: dev2.id,
      changed: false,
      retired: { at: '2026-12-12T10:15:30.123Z', by: w.me.id, reason: 'sold' },
      kind: 'org',
      owner_org: w.org,
      owed: { platform_decertify: false, org_removal: [] },
      sessions: 0,
      vms: 0,
    }));
    mount(w, at, `/o/${w.org}/devices`);
    fireEvent.click(await ready(dev2.id));
    const result = await screen.findByTestId('devices.retire.result');
    expect(result).toHaveTextContent('was already retired.');
    expect(within(result).queryByTestId('platform-fleet.retired.counts')).toBeNull();
    expect(within(result).queryByTestId('devices.retire.result.owed')).toBeNull();
  });

  it('offers it for own devices alone, to no member who is no admin, and not while the hub does not', async () => {
    const own = await deviceWorld({ private: true });
    offered(own.w);
    mount(own.w, at, `/o/${own.w.org}/devices`);
    await waitFor(() => expect(deviceRow(own.pdev.id)).toBeDefined());
    expect(more(own.w.others.dev1.id).getByTestId('devices.item.retire')).toHaveTextContent('Retire');
    expect(more(own.pdev.id).getByTestId('devices.item.unpair')).toBeVisible();
    expect(more(own.pdev.id).queryByTestId('devices.item.retire')).toBeNull();
    cleanup();
    const member = await deviceWorld({ as: 'bob' });
    offered(member.w);
    mount(member.w, at, `/o/${member.w.org}/devices`);
    await waitFor(() => expect(deviceRow(member.w.others.dev1.id)).toBeDefined());
    expect(more(member.w.others.dev1.id).queryByTestId('devices.item.retire')).toBeNull();
    cleanup();
    const off = await deviceWorld();
    offered(off.w, false);
    mount(off.w, at, `/o/${off.w.org}/devices`);
    await waitFor(() => expect(deviceRow(off.w.others.dev1.id)).toBeDefined());
    expect(more(off.w.others.dev1.id).getByTestId('devices.item.unpair')).toBeVisible();
    expect(more(off.w.others.dev1.id).queryByTestId('devices.item.retire')).toBeNull();
  });

  it('says who may retire a device when the hub refuses, and keeps the device', async () => {
    const { w } = await deviceWorld();
    offered(w);
    const { dev1 } = w.others;
    w.client.on(`POST /v1/platform/devices/${dev1.id}/retire`, () => {
      throw new HubError('forbidden', 403);
    });
    mount(w, at, `/o/${w.org}/devices`);
    fireEvent.click(await ready(dev1.id));
    expect(await screen.findByTestId('platform-fleet.retire.dialog.error')).toHaveTextContent(
      'Only a platform operator or an admin of the organization that owns the device can retire it.',
    );
    fireEvent.click(screen.getByTestId('platform-fleet.retire.dialog.cancel'));
    expect(screen.queryByTestId('platform-fleet.retire.dialog')).toBeNull();
    expect(deviceRow(dev1.id)).toBeDefined();
  });
});

describe('the rows of the detail', () => {
  it('re-renders a card only when its content changed, a VM row by its fields', async () => {
    const { w } = await deviceWorld({ as: 'bob' });
    const row = (online: boolean) => ({
      id: w.others.dev1.id,
      label: null,
      hint: null,
      kind: 'org' as const,
      platformSeq: null,
      decertified: false,
      workgroups: [],
      explicit: [],
      org: false,
      selfJoined: false,
      // a presence poll reads every hub row anew: a new object with the same content
      hub: hubRow(w.others.dev1.id, { online }),
    });
    const context = { admin: false, toOrg: false, names: new Map<string, string>(), onOpen: () => undefined };
    const [first] = detailRows('o', row(true), context, null);
    const [again] = detailRows('o', row(true), context, null);
    const [offline] = detailRows('o', row(false), context, null);
    expect(first).not.toBe(again);
    expect(sameDetailRow(first!, again!)).toBe(true);
    expect(sameDetailRow(first!, offline!)).toBe(false);
    const none = { kind: 'none' as const, key: 'nv d', level: 1, of: 'device' as const, id: 'd' };
    expect(sameDetailRow(none, { ...none })).toBe(true);
    expect(sameDetailRow(none, { ...none, id: 'e' })).toBe(false);
    expect(sameDetailRow(first!, none)).toBe(false);
  });
});

describe('without names and platform log', () => {
  it('falls back to neutral names, lists devices without workgroups and survives a failing profile pull', async () => {
    const one = await idOf('wg one');
    const two = await idOf('wg two');
    const w = await orgWorld({
      noPlatform: true,
      setup: async (world, a) => {
        await world.batch(a.ada, [{ type: 'wg_create', wg: two, epoch: 1 }]);
        await world.batch(a.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
        await world.admitDevice(a.ada, a.dev1, [world.defaultWg]);
        await world.batch(a.ada, [{ type: 'device_unassign', device: a.dev1.id, wg: world.defaultWg }]);
        await world.admitDevice(a.ada, a.dev2, [one]);
      },
    });
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [] }));
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    w.context.refreshLog.mockRejectedValueOnce(new Error('offline'));
    mount(w, at, `/o/${w.org}/devices`);
    // the missing platform log is asked for
    await waitFor(() => expect(w.context.refreshLog).toHaveBeenCalledWith(w.org));
    expect(within(item(w.others.dev1.id)).getByTestId('devices.item.wgs')).toHaveTextContent(
      'Not assigned to a workgroup',
    );
    expect(within(item(w.others.dev2.id)).getByTestId('devices.item.wgs')).toHaveTextContent('Workgroup');
    // without a verified platform log a non-private org makes no claim about platform access
    expect(screen.queryByTestId('devices.platform.denied')).toBeNull();
    expect(screen.queryByTestId('devices.assign.open')).toBeNull();
    fireEvent.click(screen.getByTestId('devices.add.open'));
    const boxes = screen.getAllByRole('checkbox').map((node) => node.dataset.testid);
    const ordered = [w.world.defaultWg, ...[one, two].sort()];
    expect(boxes).toEqual(ordered.map((wg) => `devices.add.wg.${wg}`));
    fireEvent.click(within(opened(item(w.others.dev1.id))).getByTestId('devices.item.to-wg'));
    expect(screen.getByTestId('devices.to-wg.wg')).toHaveTextContent('Workgroup');
    fireEvent.click(screen.getByTestId('devices.to-wg.cancel'));
    fireEvent.click(within(opened(item(w.others.dev2.id))).getByTestId('devices.item.unassign'));
    expect(screen.getByTestId('devices.unassign')).toHaveTextContent(`from Workgroup`);
  });
});
