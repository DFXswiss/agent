// U-WEB-ui-platform-fleet-work-starts (WORK-DISK, 08-monitoring.md section 4.3; companion of the hub's `work_starts`):
// the central work starts that wait for a device, in a scheduling section of their own on the platform overview, on
// its sub-page and on the page of one device, apart from the device's host values - central waits beside a device
// queue of zero, a wait that ends with the next read, several reasons in words over several devices with every figure
// the hub's (no total of the page's own), an older hub that reports none ("not reported", never 0), the sub-page
// behind "Show all {n}", German, and no device notice, figure, order or "needs attention" from a wait.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { formatDuration } from '../../src/core/monitoring/units';
import { VerifiedPlatformLog } from '../../src/core/log/platform';
import { pairKey } from '../../src/core/log/state';
import { setPlatform } from '../../src/core/store/slices/orgs';
import { setProfile } from '../../src/core/store/slices/me';
import {
  PlatformFleetAllScreen,
  PlatformFleetDeviceScreen,
  PlatformFleetScreen,
  PlatformFleetWorkStartsScreen,
  POLL_MS,
} from '../../src/ui/screens/platform-fleet/PlatformFleetScreen';
import { WORK_STARTS_MAX } from '../../src/ui/screens/platform-fleet/WorkStarts';
import { orgWorld, type OrgWorld } from '../core/org/world';
import { cutFleet, DEVICE, deviceJson, sample } from '../core/platform/fleet-fixtures';
import { infoTexts } from './explained';
import { mount } from './org-world';

const at = [
  { path: '/platform/fleet', element: <PlatformFleetScreen /> },
  { path: '/platform/fleet/all', element: <PlatformFleetAllScreen /> },
  { path: '/platform/fleet/work-starts', element: <PlatformFleetWorkStartsScreen /> },
  { path: '/platform/fleet/:device', element: <PlatformFleetDeviceScreen /> },
];

const GET = 'GET /v1/platform/fleet';
const OTHER = '01930014-0000-7000-8000-000000000015';
const SINCE = '2026-12-18T03:40:00.000Z';
const BASE = { vm_memory_budget_mib: 1, vm_memory_used_mib: 0, pool_ready: 1 };

const waits = (waiting: number, oldest: number, reasons: Record<string, number>) => ({
  waiting,
  oldest_since: SINCE,
  oldest_seconds: oldest,
  reasons,
});

/** A calm, online host with a fresh sample, its own queue as given (absent: not reported) and its central waits as
 *  given (absent: the field is left out, as by an older hub). */
function host(id: string, starts: unknown, queued?: number) {
  return deviceJson({
    device_id: id,
    name_hint: id === DEVICE ? 'Mac Studio M5 Ultra' : 'Mac mini M4',
    latest: sample(new Date().toISOString()),
    capacity: { ...BASE, cpus: 24, ...(queued !== undefined && { vms_queued: queued }) },
    ...(starts !== undefined && { work_starts: starts }),
  });
}

function body(devices: readonly Record<string, unknown>[]) {
  return {
    devices,
    vms: [],
    orgs: [],
    summary: { devices: devices.length, online: devices.length, vms: 0, memory_alarms: 0 },
  };
}

/** `count` hosts with one central wait each, the later ones waiting longer. */
const many = (count: number, starts = (index: number) => waits(1, 100 + index, { disk: 1 })) =>
  Array.from({ length: count }, (_, index) =>
    host(`01930014-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`, starts(index), 0),
  );

/** `older`: a hub that answers the whole overview, whatever part the page asks for. */
async function adminWorld(
  answer: () => unknown,
  locale: 'en' | 'de' = 'en',
  path = '/platform/fleet',
  { older = false } = {},
) {
  const w: OrgWorld = await orgWorld();
  const current = w.store.getState().orgs.platform!;
  const roles = new Map([[pairKey(w.me.id, 'operator'), 1]]);
  setPlatform(w.store, new VerifiedPlatformLog(current.entries, [...current.states, current.state.with({ roles })]));
  setProfile(w.store, { orgs: [{ org_id: w.org, default_wg: w.org, private: false }] });
  if (!older) cutFleet(w.client);
  w.client.on(GET, answer);
  return mount(w, at, path, {}, locale);
}

const section = () => screen.getByTestId('platform-fleet.work-starts');
const summary = () => screen.getByTestId('platform-fleet.work-starts.summary');
const toggle = () => screen.getByTestId('platform-fleet.work-starts.section.toggle');
const rows = () => screen.queryAllByTestId('platform-fleet.work-starts.row');
const open = () => {
  if (toggle().getAttribute('aria-expanded') === 'false') fireEvent.click(toggle());
};
const reasonsOf = (row: HTMLElement) =>
  within(row)
    .getAllByRole('listitem')
    .map((item) => item.textContent);

afterEach(() => {
  vi.useRealTimers();
});

describe('central work starts on the platform overview (WORK-DISK)', () => {
  it('shows central waits of a device whose own queue is zero, apart from its host values', async () => {
    await adminWorld(() => body([host(DEVICE, waits(3, 240, { disk: 2, turn: 1 }), 0), host(OTHER, null, 0)]));
    await waitFor(() => expect(section()).toHaveAttribute('data-state', 'waiting'));
    // in sight while the section is closed: on how many devices starts wait (rows of the hub, no total of the page)
    expect(toggle()).toHaveAttribute('aria-expanded', 'false');
    expect(summary()).toHaveTextContent(/^Central work starts wait on 1 device\.$/);
    // no live region: a refresh is not read out every 15 s
    expect(summary()).not.toHaveAttribute('role');
    expect(section().querySelector('[role="status"], [aria-live]')).toBeNull();
    expect(within(section()).getByRole('heading', { level: 2 })).toHaveTextContent(
      'Scheduling: central work starts waiting',
    );
    open();
    expect(infoTexts('platform-fleet.work-starts.info', section())).toEqual([
      expect.stringContaining("not a value of the host: the device's own queue stands apart and is never added"),
    ]);
    expect(rows()).toHaveLength(1);
    const row = rows()[0]!;
    expect(row).toHaveAttribute('data-device', DEVICE);
    expect(within(row).getByTestId('platform-fleet.work-starts.device.link')).toHaveAttribute(
      'href',
      `/platform/fleet/${DEVICE}`,
    );
    expect(within(row).getByTestId('platform-fleet.work-starts.waiting')).toHaveTextContent(/^3$/);
    expect(within(row).getByTestId('platform-fleet.work-starts.oldest')).toHaveTextContent(formatDuration(240));
    // the device's own queue of zero stands apart, and is not added to the central waits
    expect(within(row).getByTestId('platform-fleet.work-starts.own-queue')).toHaveTextContent(/^0$/);
    expect(reasonsOf(row)).toEqual(['2 wait until the disk fits', '1 waits for an older start of the device']);
    expect(screen.queryByTestId('platform-fleet.work-starts.show-all')).toBeNull();
    // the device table stays a table of hosts: a wait opens nothing there, sets no notice, and the tiles stay the
    // figures of the hub's summary: its four states, the work and the VMs (no test VMs from this hub: no tile of them)
    const listed = screen.getAllByTestId('platform-fleet.device').find((item) => item.dataset.device === DEVICE)!;
    expect(within(listed).queryByTestId('platform-fleet.device.warnings')).toBeNull();
    expect(listed).not.toHaveTextContent(/wait/i);
    expect(
      within(screen.getByTestId('platform-fleet.tiles'))
        .getAllByTestId(/^platform-fleet\.tile\.[a-z]+$/)
        .map((tile) => tile.dataset.testid),
    ).toEqual([
      'platform-fleet.tile.offline',
      'platform-fleet.tile.paused',
      'platform-fleet.tile.restricted',
      'platform-fleet.tile.online',
      'platform-fleet.tile.active',
      'platform-fleet.tile.vms',
    ]);
    // no task or session is named: the hub sends none
    expect(section()).not.toHaveTextContent(/task|session/i);
    expect(section().querySelector('.text-red-800, [data-tone]')).toBeNull();
  });

  it('clears a wait with the next read and says that none waits', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let reads = 0;
    await adminWorld(() => {
      reads += 1;
      return body([host(DEVICE, reads === 1 ? waits(1, 20, { new: 1 }) : null, 0)]);
    });
    await waitFor(() => expect(section()).toHaveAttribute('data-state', 'waiting'));
    expect(toggle()).toHaveTextContent('1');
    open();
    expect(rows()).toHaveLength(1);
    expect(reasonsOf(rows()[0]!)).toEqual(['1 not judged yet']);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(section()).toHaveAttribute('data-state', 'none'));
    expect(summary()).toHaveTextContent(/^No central work start waits\.$/);
    expect(rows()).toHaveLength(0);
    expect(toggle()).toHaveTextContent('0');
  });

  it('names every reason in words over several devices, each figure the hub’s, the oldest wait first', async () => {
    await adminWorld(() =>
      body([
        host(DEVICE, waits(2, 60, { busy: 1, refused: 1 }), 3),
        host(OTHER, waits(5, 1800, { moving: 1, turn: 2, quota: 2 })),
      ]),
    );
    await waitFor(() => expect(section()).toHaveAttribute('data-state', 'waiting'));
    expect(summary()).toHaveTextContent(/^Central work starts wait on 2 devices\.$/);
    // the hint counts the rows (devices), never a sum of their waits
    expect(toggle()).toHaveTextContent('2');
    expect(toggle()).not.toHaveTextContent('7');
    open();
    expect(rows().map((row) => row.dataset.device)).toEqual([OTHER, DEVICE]);
    const [first, second] = rows();
    expect(within(first!).getByTestId('platform-fleet.work-starts.waiting')).toHaveTextContent(/^5$/);
    expect(reasonsOf(first!)).toEqual([
      '2 wait for older starts of the device',
      '2 wait for a reason this page does not know yet (quota)',
      '1 waits while its task moves to another device',
    ]);
    // a runner that reports no own queue: a dash, never 0
    expect(within(first!).getByTestId('platform-fleet.work-starts.own-queue')).toHaveTextContent(/^–$/);
    expect(reasonsOf(second!)).toEqual([
      '1 waits while the device holds another start',
      '1 waits after the device refused its grant',
    ]);
    expect(within(second!).getByTestId('platform-fleet.work-starts.own-queue')).toHaveTextContent(/^3$/);
  });

  it('says "not reported" for an older hub, never 0', async () => {
    await adminWorld(() => body([host(DEVICE, undefined, 0)]), 'en', '/platform/fleet', { older: true });
    await waitFor(() => expect(section()).toHaveAttribute('data-state', 'unreported'));
    expect(summary()).toHaveTextContent('Not reported: this hub does not report central work-start waits yet.');
    expect(toggle()).toHaveTextContent('–');
    expect(toggle()).not.toHaveTextContent('0');
    open();
    expect(rows()).toHaveLength(0);
    expect(screen.queryByTestId('platform-fleet.work-starts.partial')).toBeNull();
  });

  it('says how many listed devices did not report on the sub-page, which reads them all', async () => {
    const path = '/platform/fleet/work-starts';
    const one = [host(DEVICE, waits(1, 5, { disk: 1 })), host(OTHER, { waiting: 'x' })];
    await adminWorld(() => body(one), 'en', path);
    expect(await screen.findByTestId('platform-fleet.work-starts.partial')).toHaveTextContent(
      "For 1 listed device the hub's report of central work starts is missing or unreadable; it is not counted.",
    );
    cleanup();
    await adminWorld(() => body([...many(1), host(DEVICE, undefined), host(OTHER, { waiting: -1 })]), 'en', path);
    expect(await screen.findByTestId('platform-fleet.work-starts.partial')).toHaveTextContent(
      "For 2 listed devices the hub's report of central work starts is missing or unreadable; they are not counted.",
    );
  });

  it('shows ten devices at most and leads to all of them on the sub-page', async () => {
    const { router } = await adminWorld(() => body(many(WORK_STARTS_MAX + 1)));
    await waitFor(() => expect(section()).toHaveAttribute('data-state', 'waiting'));
    open();
    expect(rows()).toHaveLength(WORK_STARTS_MAX);
    const all = screen.getByTestId('platform-fleet.work-starts.show-all');
    expect(all).toHaveTextContent(`Show all ${WORK_STARTS_MAX + 1}`);
    expect(all).toHaveAttribute('href', '/platform/fleet/work-starts');
    // the devices' own "Show all 11" stays with the devices, inside their card and before the scheduling section
    const devicesAll = screen.getByTestId('platform-fleet.show-all');
    expect(devicesAll).toHaveAttribute('href', '/platform/fleet/all');
    expect(screen.getByTestId('platform-fleet.devices.section')).toContainElement(devicesAll);
    expect(screen.getByTestId('platform-fleet.devices.section')).not.toContainElement(section());
    expect(devicesAll.compareDocumentPosition(section()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(section()).not.toContainElement(devicesAll);
    fireEvent.click(all);
    await waitFor(() => expect(router.state.location.pathname).toBe('/platform/fleet/work-starts'));
    await waitFor(() => expect(rows()).toHaveLength(WORK_STARTS_MAX + 1));
    // the oldest wait first, as on the landing page
    expect(rows()[0]!.dataset.device).toBe('01930014-0000-7000-8000-000000000110');
  });
});

describe('central work starts on their sub-page (WORK-DISK)', () => {
  it('lists every device with waits, finds one by its name and orders by the most waits or the name', async () => {
    const { router } = await adminWorld(
      () => body([host(DEVICE, waits(4, 60, { disk: 4 }), 1), host(OTHER, waits(1, 600, { busy: 1 }))]),
      'en',
      '/platform/fleet/work-starts',
    );
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Scheduling: central work starts waiting');
    expect(infoTexts('platform-fleet.work-starts.info')).toHaveLength(1);
    expect(rows().map((row) => row.dataset.device)).toEqual([OTHER, DEVICE]);
    const first = rows()[1]!;
    expect(within(first).getByTestId('platform-fleet.work-starts.waiting')).toHaveTextContent(/^4$/);
    expect(within(first).getByTestId('platform-fleet.work-starts.oldest')).toHaveTextContent(formatDuration(60));
    expect(within(first).getByTestId('platform-fleet.work-starts.own-queue')).toHaveTextContent(/^1$/);
    await act(async () => {
      await router.navigate('/platform/fleet/work-starts?sort=waiting');
    });
    await waitFor(() => expect(rows().map((row) => row.dataset.device)).toEqual([DEVICE, OTHER]));
    await act(async () => {
      await router.navigate('/platform/fleet/work-starts?sort=name');
    });
    // "Mac mini M4" before "Mac Studio M5 Ultra"
    await waitFor(() => expect(rows().map((row) => row.dataset.device)).toEqual([OTHER, DEVICE]));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search devices' }), { target: { value: 'Studio' } });
    await waitFor(() => expect(rows().map((row) => row.dataset.device)).toEqual([DEVICE]));
  });

  it('finds a device without a hardware name by its ID, and is not available without the platform role', async () => {
    const bare = { ...host(OTHER, waits(1, 30, { turn: 1 })), name_hint: undefined };
    await adminWorld(() => body([host(DEVICE, waits(2, 60, { disk: 2 })), bare]), 'en', '/platform/fleet/work-starts');
    await waitFor(() => expect(rows()).toHaveLength(2));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search devices' }), { target: { value: OTHER } });
    await waitFor(() => expect(rows().map((row) => row.dataset.device)).toEqual([OTHER]));
    cleanup();
    const w = await orgWorld();
    w.client.on(GET, () => body([host(DEVICE, waits(2, 60, { disk: 2 }))]));
    mount(w, at, '/platform/fleet/work-starts');
    await waitFor(() =>
      expect(
        screen.queryByTestId('platform-fleet.forbidden') ?? screen.queryByTestId('platform-fleet.loading'),
      ).not.toBeNull(),
    );
    expect(rows()).toHaveLength(0);
    expect(w.client.of(GET)).toHaveLength(0);
  });

  it('says none waits, or not reported for an older hub, never 0', async () => {
    await adminWorld(() => body([host(DEVICE, null), host(OTHER, undefined)]), 'en', '/platform/fleet/work-starts');
    expect(await screen.findByTestId('platform-fleet.work-starts.empty')).toHaveTextContent(
      'No central work start waits.',
    );
    expect(screen.getByTestId('platform-fleet.work-starts.partial')).toHaveTextContent(
      "For 1 listed device the hub's report of central work starts is missing or unreadable; it is not counted.",
    );
    cleanup();
    await adminWorld(() => body([host(DEVICE, undefined)]), 'en', '/platform/fleet/work-starts');
    expect(await screen.findByTestId('platform-fleet.work-starts.empty')).toHaveTextContent(
      'Not reported: this hub does not report central work-start waits yet.',
    );
    // no device listed at all: nothing is said of the hub's report
    cleanup();
    await adminWorld(() => body([]), 'en', '/platform/fleet/work-starts');
    const empty = await screen.findByTestId('platform-fleet.work-starts.empty');
    expect(empty).toHaveTextContent(/^No devices yet\.$/);
    expect(screen.queryByTestId('platform-fleet.work-starts.partial')).toBeNull();
  });
});

describe('central work starts on the page of one device (WORK-DISK)', () => {
  it('shows the device’s central waits apart from its host values and from its own queue', async () => {
    await adminWorld(() => body([host(DEVICE, waits(4, 3700, { disk: 4 }), 0)]), 'en', `/platform/fleet/${DEVICE}`);
    const block = await screen.findByTestId('platform-fleet.device.work-starts');
    expect(block).toHaveAttribute('data-state', 'waiting');
    expect(within(block).getByTestId('platform-fleet.work-starts.waiting')).toHaveTextContent(/^4$/);
    expect(within(block).getByTestId('platform-fleet.work-starts.oldest')).toHaveTextContent(formatDuration(3700));
    expect(within(block).getByRole('listitem')).toHaveTextContent('4 wait until the disk fits');
    expect(within(block).getByTestId('platform-fleet.device.work-starts.own-queue')).toHaveTextContent(
      "Device's own queue (reported by its runner, counted apart): 0",
    );
    // not inside the values of the host
    expect(screen.getByTestId('platform-fleet.device.values')).not.toContainElement(block);
    expect(screen.queryByTestId('platform-fleet.device.capacity-low')).toBeNull();
  });

  it('says none, and not reported for an older hub or runner, never 0', async () => {
    await adminWorld(() => body([host(DEVICE, null)]), 'en', `/platform/fleet/${DEVICE}`);
    const none = await screen.findByTestId('platform-fleet.device.work-starts');
    expect(none).toHaveAttribute('data-state', 'none');
    expect(within(none).getByTestId('platform-fleet.work-starts.summary')).toHaveTextContent(
      'No central work start waits for this device.',
    );
    expect(within(none).getByTestId('platform-fleet.device.work-starts.own-queue')).toHaveTextContent(
      "Device's own queue: not reported by its runner.",
    );
    cleanup();
    await adminWorld(() => body([host(DEVICE, undefined, 2)]), 'en', `/platform/fleet/${DEVICE}`);
    const older = await screen.findByTestId('platform-fleet.device.work-starts');
    expect(older).toHaveAttribute('data-state', 'unreported');
    expect(within(older).getByTestId('platform-fleet.work-starts.summary')).toHaveTextContent(
      'Not reported: this hub does not report central work-start waits yet.',
    );
    expect(older).not.toHaveTextContent(/waits: 0|^0$/);
    expect(within(older).getByTestId('platform-fleet.device.work-starts.own-queue')).toHaveTextContent(
      "Device's own queue (reported by its runner, counted apart): 2",
    );
  });

  it('speaks German', async () => {
    await adminWorld(() => body([host(DEVICE, waits(2, 90, { disk: 1, busy: 1 }), 0), host(OTHER, null)]), 'de');
    await waitFor(() => expect(section()).toHaveAttribute('data-state', 'waiting'));
    expect(within(section()).getByRole('heading', { level: 2 })).toHaveTextContent(
      'Planung: zentral wartende Arbeitsstarts',
    );
    expect(summary()).toHaveTextContent(/^Arbeitsstarts warten zentral auf 1 Gerät\.$/);
    open();
    expect(reasonsOf(rows()[0]!)).toEqual([
      '1 wartet, bis der Speicherplatz reicht',
      '1 wartet, solange das Gerät einen anderen Start hält',
    ]);
  });
});
