// Device presence outside the device screen (KOR-40): each device a view shows is read by its ID, no other one; nothing
// is read without a device.
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { applyFrame } from '../../src/core/net/frames';
import type { HubDevice } from '../../src/core/org/devices';
import { createStore } from '../../src/core/store';
import { devicePresence } from '../../src/ui/screens/devices/DeviceCard';
import { AT_ONCE, readPresence, useDevicePresence } from '../../src/ui/screens/devices/presence';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { FakeClient, SMALL_FIGURES } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

afterEach(() => vi.useRealTimers());

const ORG_ID = 'org-1';
const ROUTE = `GET /v1/orgs/${ORG_ID}/devices`;

const device = (id: string, online: boolean) => ({
  device_id: id,
  kind: 'platform',
  state: 'active',
  online,
  last_seen_at: null,
  agent_version: '1',
  capacity: { vm_memory_budget_mib: 1, vm_memory_used_mib: 0, pool_ready: 0 },
  capacity_low: false,
  ...SMALL_FIGURES,
  assigned_wgs: [],
});

const asked = (target: unknown) => new URLSearchParams(String(target).split('?')[1]).get('device') ?? '';

/** The hub knows the devices `d0` to `d<count - 1>` (online for an even number) and answers the one it is asked for. */
function devicesOf(client: FakeClient, count: number) {
  client.on(ROUTE, (_body, target) => {
    const n = Number(asked(target).slice(1));
    return { devices: n < count ? [device(`d${n}`, n % 2 === 0)] : [], next_before: null };
  });
}

describe('readPresence', () => {
  it('asks for the devices it is given alone, each once, and leaves out one the hub does not name', async () => {
    const client = new FakeClient();
    devicesOf(client, 10);
    const found = await readPresence({ client } as never, ORG_ID, ['d0', 'd3', 'd0', 'd99']);
    expect([...found]).toEqual([
      ['d0', true],
      ['d3', false],
    ]);
    expect(client.of(ROUTE).map((call) => call.target)).toEqual(
      ['d0', 'd3', 'd99'].map((id) => `/v1/orgs/${ORG_ID}/devices?device=${id}&limit=1`),
    );
  });

  it('reads many devices ten at a time', async () => {
    const client = new FakeClient();
    let open = 0;
    let most = 0;
    client.on(ROUTE, async (_body, target) => {
      open += 1;
      most = Math.max(most, open);
      await Promise.resolve();
      open -= 1;
      return { devices: [device(asked(target), true)], next_before: null };
    });
    const many = Array.from({ length: 25 }, (_, index) => `d${index}`);
    expect((await readPresence({ client } as never, ORG_ID, many)).size).toBe(25);
    expect(client.of(ROUTE)).toHaveLength(25);
    expect(most).toBe(AT_ONCE);
  });
});

describe("devicePresence (the design's rings: online, limited, offline)", () => {
  const hub = (share: number, low = false, online = true) =>
    ({
      online,
      capacity_low: low,
      capacity: { vm_memory_budget_mib: 1000, vm_memory_used_mib: 1000 * share, pool_ready: 0 },
      memory_use: { share, short: false },
    }) as unknown as HubDevice;

  it("is limited only while the hub marks the capacity low, never by a threshold of the client's own", () => {
    expect(devicePresence(hub(0.3))).toBe('online');
    // nearly all of its memory in use, the hub does not mark it low
    expect(devicePresence(hub(0.95))).toBe('online');
    expect(devicePresence(hub(0, true))).toBe('limited');
    expect(devicePresence(hub(0.9, true, false))).toBe('offline');
    expect(devicePresence(null)).toBe('unknown');
  });
});

describe('useDevicePresence', () => {
  const wrapper = (client: FakeClient, store = createStore()) => {
    const env = { app: appStandIn({ store, tasks: { client } }), credentials: {} as never, origin: 'https://h' };
    return ({ children }: { children: ReactNode }) => <AppEnvProvider value={env}>{children}</AppEnvProvider>;
  };

  it('reads nothing without a device and polls the asked ones', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const client = new FakeClient();
    devicesOf(client, 3);
    const { result, rerender } = renderHook(({ devices }) => useDevicePresence(ORG_ID, devices, 60_000), {
      wrapper: wrapper(client),
      initialProps: { devices: [] as string[] },
    });
    expect(result.current).toBeNull();
    expect(client.of(ROUTE)).toHaveLength(0);
    rerender({ devices: ['d2', 'd2'] });
    await waitFor(() => expect(result.current?.get('d2')).toBe(true));
    // the same devices once more: no new read
    const reads = client.of(ROUTE).length;
    rerender({ devices: ['d2'] });
    expect(client.of(ROUTE)).toHaveLength(reads);
    await act(async () => vi.advanceTimersByTime(60_000));
    await waitFor(() => expect(client.of(ROUTE).length).toBeGreaterThan(reads));
    rerender({ devices: [] });
    expect(result.current).toBeNull();
  });

  it.each([
    ['device_retired', { device_id: 'd0' }],
    ['resync', { reason: 'buffer_overflow' }],
  ])('reads again at once on the frame %s, without its timer', async (type, data) => {
    const client = new FakeClient();
    const store = createStore();
    devicesOf(client, 1);
    const { result } = renderHook(() => useDevicePresence(ORG_ID, ['d0']), { wrapper: wrapper(client, store) });
    await waitFor(() => expect(result.current?.get('d0')).toBe(true));
    devicesOf(client, 0);
    act(() => void applyFrame(store, type, data, 0));
    await waitFor(() => expect(result.current?.has('d0')).toBe(false));
    expect(client.of(ROUTE)).toHaveLength(2);
  });

  it('forgets a failed read and drops an answer for devices no longer asked for', async () => {
    const client = new FakeClient();
    client.on(ROUTE, () => ({ devices: 'nope' }));
    const { result, rerender } = renderHook(({ devices }) => useDevicePresence(ORG_ID, devices), {
      wrapper: wrapper(client),
      initialProps: { devices: ['d0'] },
    });
    await waitFor(() => expect(client.of(ROUTE)).toHaveLength(1));
    expect(result.current).toBeNull();
    // a slow answer for d0 arrives after the view asks for d1: only d1's answer is kept
    let release: (value: unknown) => void = () => undefined;
    client.on(
      ROUTE,
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    );
    rerender({ devices: ['d1'] });
    await waitFor(() => expect(client.of(ROUTE)).toHaveLength(2));
    const slow = release;
    devicesOf(client, 2);
    rerender({ devices: ['d1', 'd0'] });
    await waitFor(() => expect(result.current?.get('d1')).toBe(false));
    await act(async () => slow({ devices: [device('d1', true)], next_before: null }));
    expect(result.current?.get('d1')).toBe(false);
    // a failed read after a change of devices is dropped as well
    client.on(ROUTE, () => new Promise((_, reject) => setTimeout(() => reject(new Error('late')), 10)));
    rerender({ devices: ['d5'] });
    rerender({ devices: ['d6'] });
    await act(async () => new Promise((resolve) => setTimeout(resolve, 30)));
    expect(result.current).toBeNull();
  });
});
