// U-WEB-ui-platform-fleet-work-starts (WORK-DISK, 08-monitoring.md section 4.3; companion of the hub's `work_starts`):
// the central work starts that wait for a device, in a scheduling section of their own on the platform overview and on
// the page of one device, apart from the device's host values - central waits beside a device queue of zero, a wait
// that ends with the next read, several reasons in words over several devices summed once, an older hub that reports
// none ("not reported", never 0), German, and no device notice, figure, order or "needs attention" from a wait.
import { act, screen, waitFor, within } from '@testing-library/react';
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
  POLL_MS,
} from '../../src/ui/screens/platform-fleet/PlatformFleetScreen';
import { WORK_STARTS_MAX } from '../../src/ui/screens/platform-fleet/WorkStarts';
import { orgWorld, type OrgWorld } from '../core/org/world';
import { DEVICE, deviceJson, sample } from '../core/platform/fleet-fixtures';
import { mount } from './org-world';

const at = [
  { path: '/platform/fleet', element: <PlatformFleetScreen /> },
  { path: '/platform/fleet/all', element: <PlatformFleetAllScreen /> },
  { path: '/platform/fleet/:device', element: <PlatformFleetDeviceScreen /> },
];

const GET = 'GET /v1/platform/fleet';
const OTHER = '01930014-0000-7000-8000-000000000015';
const SINCE = '2026-12-18T03:40:00.000Z';
const BASE = { vm_memory_budget_mib: 1, vm_memory_used_mib: 0, vm_slots_total: 4, vm_slots_free: 4, pool_ready: 1 };

const waits = (waiting: number, oldest: number, reasons: Record<string, number>) => ({
  waiting,
  oldest_since: SINCE,
  oldest_seconds: oldest,
  reasons,
});

/** A calm, online host with a fresh sample, its own queue as given (absent: not reported) and its central waits as
 *  given (absent: the field is left out, as by an older hub). */
function host(id: string, starts: unknown, queued?: number, name = id === DEVICE ? 'Mac Studio M5 Ultra' : 'Mac mini M4') {
  return deviceJson({
    device_id: id,
    name_hint: name,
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

async function adminWorld(answer: () => unknown, locale: 'en' | 'de' = 'en', path = '/platform/fleet') {
  const w: OrgWorld = await orgWorld();
  const current = w.store.getState().orgs.platform!;
  const roles = new Map([[pairKey(w.me.id, 'operator'), 1]]);
  setPlatform(w.store, new VerifiedPlatformLog(current.entries, [...current.states, current.state.with({ roles })]));
  setProfile(w.store, { orgs: [{ org_id: w.org, default_wg: w.org, private: false }] });
  w.client.on(GET, answer);
  mount(w, at, path, {}, locale);
  return w;
}

const section = () => screen.getByTestId('platform-fleet.work-starts');
const summary = () => screen.getByTestId('platform-fleet.work-starts.summary');
const toggle = () => screen.getByTestId('platform-fleet.work-starts.section.toggle');
const rows = () => screen.queryAllByTestId('platform-fleet.work-starts.row');
const open = () => {
  if (toggle().getAttribute('aria-expanded') === 'false') act(() => toggle().click());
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
    // in sight while the section is closed: the sum, the devices and the oldest wait
    expect(toggle()).toHaveAttribute('aria-expanded', 'false');
    expect(summary()).toHaveTextContent(
      `3 central work starts wait, on 1 device; the oldest for ${formatDuration(240)}.`,
    );
    expect(within(section()).getByRole('heading', { level: 2 })).toHaveTextContent(
      'Scheduling: central work starts waiting',
    );
    open();
    expect(screen.getByTestId('platform-fleet.work-starts.source')).toHaveTextContent(
      /not a value of the host: the device's own queue, reported by its runner, stands apart and is never added/,
    );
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
    expect(within(row).getByTestId('platform-fleet.work-starts.local')).toHaveTextContent(/^0$/);
    expect(reasonsOf(row)).toEqual(['2 wait until the disk fits', '1 waits for an older start of the device']);
    // the device list stays a list of hosts: a wait opens nothing there, sets no notice, the five figures unchanged
    const devicesToggle = screen.getByTestId('platform-fleet.devices.section.toggle');
    expect(devicesToggle).toHaveAttribute('aria-expanded', 'false');
    act(() => devicesToggle.click());
    const listed = screen.getAllByTestId('platform-fleet.device').find((item) => item.dataset.device === DEVICE)!;
    expect(within(listed).queryByTestId('platform-fleet.device.warnings')).toBeNull();
    expect(listed).not.toHaveTextContent(/wait/i);
    expect(screen.getByTestId('platform-fleet.overview.figures').children).toHaveLength(5);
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
    expect(summary()).toHaveTextContent(`1 central work start waits, on 1 device; the oldest for ${formatDuration(20)}.`);
    open();
    expect(rows()).toHaveLength(1);
    expect(reasonsOf(rows()[0]!)).toEqual(['1 not judged yet']);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(section()).toHaveAttribute('data-state', 'none'));
    expect(summary()).toHaveTextContent(/^No central work start waits\.$/);
    expect(rows()).toHaveLength(0);
    expect(screen.getByTestId('platform-fleet.work-starts.section.toggle')).toHaveTextContent('0');
  });

  it('names every reason in words over several devices, sums each start once and orders by the oldest', async () => {
    await adminWorld(() =>
      body([
        host(DEVICE, waits(2, 60, { busy: 1, refused: 1 }), 3),
        host(OTHER, waits(5, 1800, { moving: 1, turn: 2, quota: 2 })),
      ]),
    );
    await waitFor(() => expect(section()).toHaveAttribute('data-state', 'waiting'));
    expect(summary()).toHaveTextContent(
      `7 central work starts wait, on 2 devices; the oldest for ${formatDuration(1800)}.`,
    );
    expect(toggle()).toHaveTextContent('7');
    open();
    expect(rows().map((row) => row.dataset.device)).toEqual([OTHER, DEVICE]);
    const [first, second] = rows();
    expect(reasonsOf(first!)).toEqual([
      '2 wait for older starts of the device',
      '1 waits while its task moves to another device',
      '2 wait for reasons this page does not know yet',
    ]);
    // a runner that reports no own queue: a dash, never 0
    expect(within(first!).getByTestId('platform-fleet.work-starts.local')).toHaveTextContent(/^–$/);
    expect(reasonsOf(second!)).toEqual([
      '1 waits while the device holds another start',
      '1 waits after the device refused its grant',
    ]);
    expect(within(second!).getByTestId('platform-fleet.work-starts.local')).toHaveTextContent(/^3$/);
  });

  it('says "not reported" for an older hub, never 0, on the landing page and on the device', async () => {
    await adminWorld(() => body([host(DEVICE, undefined, 0)]));
    await waitFor(() => expect(section()).toHaveAttribute('data-state', 'unreported'));
    expect(summary()).toHaveTextContent('Not reported: this hub does not report central work-start waits yet.');
    expect(toggle()).toHaveTextContent('–');
    expect(toggle()).not.toHaveTextContent('0');
    open();
    expect(rows()).toHaveLength(0);
    expect(screen.queryByTestId('platform-fleet.work-starts.partial')).toBeNull();
  });

  it('says how many listed devices did not report, and lists ten devices at most', async () => {
    const many = Array.from({ length: WORK_STARTS_MAX + 2 }, (_, index) =>
      host(`01930014-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`, waits(1, 100 + index, { disk: 1 }), 0),
    );
    await adminWorld(() => body([...many, host(DEVICE, { waiting: 'x' })]));
    await waitFor(() => expect(section()).toHaveAttribute('data-state', 'waiting'));
    open();
    expect(rows()).toHaveLength(WORK_STARTS_MAX);
    expect(screen.getByTestId('platform-fleet.work-starts.more')).toHaveTextContent(
      '2 more devices with central waits are not listed here.',
    );
    expect(screen.getByTestId('platform-fleet.work-starts.partial')).toHaveTextContent(
      '1 listed device does not report its central waits; it is not counted.',
    );
  });
});

describe('central work starts on the page of one device (WORK-DISK)', () => {
  it('shows the device’s central waits apart from its host values and from its own queue', async () => {
    await adminWorld(
      () => body([host(DEVICE, waits(4, 3700, { disk: 4 }), 0)]),
      'en',
      `/platform/fleet/${DEVICE}`,
    );
    const block = await screen.findByTestId('platform-fleet.device.work-starts');
    expect(block).toHaveAttribute('data-state', 'waiting');
    expect(within(block).getByTestId('platform-fleet.work-starts.waiting')).toHaveTextContent(/^4$/);
    expect(within(block).getByTestId('platform-fleet.work-starts.oldest')).toHaveTextContent(formatDuration(3700));
    expect(within(block).getByRole('listitem')).toHaveTextContent('4 wait until the disk fits');
    expect(within(block).getByTestId('platform-fleet.device.work-starts.local')).toHaveTextContent(
      "Device's own queue (reported by its runner, counted apart): 0",
    );
    // not inside the values of the host
    expect(screen.getByTestId('platform-fleet.device.values')).not.toContainElement(block);
    expect(screen.queryByTestId('platform-fleet.device.capacity-low')).toBeNull();
  });

  it('says none and not reported on the device page, never 0 for what an older hub or runner did not send', async () => {
    await adminWorld(() => body([host(DEVICE, null)]), 'en', `/platform/fleet/${DEVICE}`);
    const none = await screen.findByTestId('platform-fleet.device.work-starts');
    expect(none).toHaveAttribute('data-state', 'none');
    expect(within(none).getByTestId('platform-fleet.work-starts.summary')).toHaveTextContent(
      'No central work start waits for this device.',
    );
    expect(within(none).getByTestId('platform-fleet.device.work-starts.local')).toHaveTextContent(
      "Device's own queue: not reported by its runner.",
    );
  });

  it('speaks German', async () => {
    await adminWorld(() => body([host(DEVICE, waits(2, 90, { disk: 1, busy: 1 }), 0)]), 'de');
    await waitFor(() => expect(section()).toHaveAttribute('data-state', 'waiting'));
    expect(within(section()).getByRole('heading', { level: 2 })).toHaveTextContent(
      'Planung: zentral wartende Arbeitsstarts',
    );
    expect(summary()).toHaveTextContent(
      `2 Arbeitsstarts warten zentral, auf 1 Gerät; der älteste seit ${formatDuration(90)}.`,
    );
    open();
    expect(reasonsOf(rows()[0]!)).toEqual([
      '1 wartet, bis der Speicherplatz reicht',
      '1 wartet, solange das Gerät einen anderen Start hält',
    ]);
  });
});
