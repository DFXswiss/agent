// Fixtures of the platform overview suites (core and screen): items of `GET /v1/platform/fleet` as the hub sends them.
import type { MetricSample } from '../../../src/core/monitoring/overview';

export const DEVICE = '01930014-0000-7000-8000-000000000014';
export const ORG = '01930001-0000-7000-8000-000000000001';
export const GIB = 2 ** 30;

export function sample(ts: string, extra: Partial<MetricSample> = {}): MetricSample {
  return {
    ts,
    cpu_ratio: 1.5,
    mem_used_bytes: 6 * GIB,
    mem_limit_bytes: 8 * GIB,
    disk_used_bytes: 10 * GIB,
    disk_limit_bytes: 100 * GIB,
    net_rx_bytes: 1000,
    net_tx_bytes: 2000,
    uptime_seconds: 3600,
    reachable: true,
    state: 'active',
    free_mem_bytes: null,
    net_rx_rate: null,
    net_tx_rate: null,
    // the hub's figures of these values: 6 of 8 GiB, 10 of 100 GiB, stale 60 s after `ts`
    mem_share: 0.75,
    disk_share: 0.1,
    guest_mem_available_share: null,
    stale_at: new Date(Date.parse(ts) + 60_000).toISOString(),
    ...extra,
  };
}

const capacity = { vm_memory_budget_mib: 1, vm_memory_used_mib: 0, pool_ready: 1 };

/** The hub's counts of a device's VMs per group (none). */
export const NO_GROUPS = { agent: 0, pool: 0, work: 0, ci: 0, test_run: 0, stopped: 0, broken: 0 };

/** The hub's one state of a device (`status`), with its reasons in the hub's order. */
export function statusJson(
  state: 'offline' | 'paused' | 'restricted' | 'online',
  reasons: readonly (string | { code: string; since?: string | null })[] = [],
): Record<string, unknown> {
  return { state, reasons: reasons.map((reason) => (typeof reason === 'string' ? { code: reason } : reason)) };
}

/** The hub's one figure of a device (`load_use`) for `pct` in use of the resource it has least of left: what is free of
 *  it (`free_pct`, FLEET-FREE-CAPACITY) beside the use. */
export function loadJson(
  pct: number,
  binding: 'cpu' | 'memory' | 'disk' = 'memory',
  extra: Record<string, unknown> = {},
): Record<string, unknown> {
  return { pct, free_pct: 100 - pct, binding, measured_at: '2026-12-01T10:00:00.000Z', fresh: true, ...extra };
}

/** The hub's `free` (FLEET-FREE-CAPACITY): the newest computed point of the platform's series. */
export function freeJson(pct: number | null, extra: Record<string, unknown> = {}): Record<string, unknown> {
  return { pct, ts: '2026-12-01T10:00:00.000Z', devices: 3, measured: 2, cores: 36, ...extra };
}

/** The hub's `free_shares` of a device row, from the shares of the use the row carries; the CPU of its load measurement
 *  where the sample has none; none of a stale sample (HOST-CPU-SPLIT). */
function freeSharesJson(row: Record<string, unknown>): Record<string, number | null> {
  if (row.stale === true) return { cpu: null, memory: null, disk: null };
  const latest = row.latest as MetricSample | null;
  const load = row.load as { cpu_pct: number } | null;
  const free = (used: number | null | undefined) => (used == null ? null : Math.round((1 - used) * 1e4) / 1e4);
  const cpu = latest?.cpu_ratio == null && load !== null ? load.cpu_pct / 100 : (row.cpu_share as number | null);
  return { cpu: free(cpu), memory: free(latest?.mem_share), disk: free(latest?.disk_share) };
}

export function deviceJson(extra: Record<string, unknown> = {}): Record<string, unknown> {
  const row: Record<string, unknown> = {
    device_id: DEVICE,
    kind: 'platform',
    state: 'active',
    owner_org: null,
    org_ids: [ORG],
    online: true,
    last_seen_at: '2026-12-01T10:00:00.000Z',
    agent_version: '0.1.0',
    capacity: { ...capacity, cpus: 24 },
    capacity_low: false,
    capacity_reasons: [],
    memory_use: { used_mib: 0, budget_mib: 1, share: 0, short: false, low_below_mib: 0.1 },
    load: null,
    name_hint: 'Mac Studio M5 Ultra',
    latest: sample('2026-12-01T10:00:00.000Z'),
    stale: false,
    cpu_share: extra.stale === true ? null : 1.5 / 24,
    group_counts: NO_GROUPS,
    // the one state and the one figure of the free capacity of the hub (06-web.md section 7.6)
    status: statusJson('online'),
    load_use: loadJson(75),
    ...extra,
  };
  return { free_shares: freeSharesJson(row), ...row };
}

/** The hub's `summary` of a platform: the inventory of 8 VMs apart from the 3 active ones and their 4 sessions. */
export const FLEET_SUMMARY = {
  devices: 2,
  online: 2,
  paused: 1,
  vms: 8,
  memory_alarms: 0,
  active_vms: 3,
  active_sessions: 4,
  // ADR-1836: the test VMs apart from the ordinary work (part of the 8 VMs, each once)
  test_vms: { ci: 1, test_run: 1 },
  active_test_vms: { ci: 1, test_run: 0 },
  // the devices per state, adding up to `devices`
  states: { online: 1, paused: 1, restricted: 0, offline: 0 },
};

/** The `summary` of an older hub, which counts neither the paused devices nor the active work. */
export const OLDER_SUMMARY = { devices: 2, online: 2, vms: 8, memory_alarms: 0 };

/** The platform operator who retired a device in the fixtures. */
export const OPERATOR_ID = '01930003-0000-7000-8000-000000000009';

/** The answer of `POST /v1/platform/devices/{device}/retire` for an org device (ADR-1006 C2), with `extra` over it. */
export function retiredJson(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    device_id: DEVICE,
    changed: true,
    retired: { at: '2026-12-12T10:15:30.123Z', by: OPERATOR_ID, reason: 'broken for good' },
    kind: 'org',
    owner_org: ORG,
    owed: { platform_decertify: false, org_removal: [ORG] },
    ...extra,
  };
}

export function vmJson(id: string, extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    vm_id: id,
    device_id: DEVICE,
    kind: 'agent',
    state: 'running',
    broken: false,
    size: { cpus: 4, memory_bytes: 8 * GIB, disk_bytes: 50 * GIB },
    org_id: ORG,
    wg_id: ORG,
    sessions: 2,
    session_id: null,
    latest: sample('2026-12-01T10:00:00.000Z', { state: 'running' }),
    stale: false,
    memory_share: 0.75,
    group: 'agent',
    ...extra,
  };
}

type Item = Record<string, unknown>;
const isItem = (value: unknown): value is Item => typeof value === 'object' && value !== null && !Array.isArray(value);
const itemsOf = (value: unknown): Item[] => (Array.isArray(value) ? value.filter(isItem) : []);
const numberOf = (value: unknown): number => (typeof value === 'number' ? value : -1);
const HUB_STATES = ['offline', 'paused', 'restricted', 'online'];
const stateOf = (device: Item): unknown => (isItem(device.status) ? device.status.state : undefined);

/** The values the hub orders devices by (`fleet_pages.SORTS`), ascending. */
const HUB_ORDERS: Readonly<Record<string, (device: Item) => readonly number[]>> = {
  status: (device) => [HUB_STATES.indexOf(String(stateOf(device)))],
  load: (device) => [isItem(device.load_use) ? numberOf(device.load_use.pct) : -1],
  active: ({ active }) => (isItem(active) ? [numberOf(active.sessions), numberOf(active.vms)] : [-1, -1]),
  vms: ({ group_counts: counts }) => [
    isItem(counts) ? Object.values(counts).reduce<number>((sum, count) => sum + numberOf(count), 0) : 0,
  ],
};

/** `name_number` as the hub gives it (`fleet.name_numbers`): devices come the newest enrolment first. */
function numbered(devices: readonly Item[]): Item[] {
  const names = devices.map((device) =>
    String(device.host_name ?? device.name_hint ?? '')
      .trim()
      .toLowerCase(),
  );
  return devices.map((device, index) => {
    const older = names.slice(index).filter((name) => name === names[index]).length;
    const alone = names[index] !== '' && names.indexOf(names[index]!) === names.lastIndexOf(names[index]!);
    return { name_number: alone ? null : older, ...device };
  });
}

const alarmed = (vm: Item): boolean =>
  vm.broken === true || (isItem(vm.latest) && Array.isArray(vm.latest.mem_alarms) && vm.latest.mem_alarms.length > 0);

/** The part of the overview `target` asks for, cut from its whole `body` as the hub cuts it (`fleet_pages.answer`,
 *  LISTS-ADMIN): the tests write one whole overview and the page reads what it asks for. A body that is no whole
 *  overview, and every other target, stays as it is. */
export function fleetPart(body: unknown, target: string): unknown {
  if (!isItem(body) || body.part !== undefined || !Array.isArray(body.devices)) return body;
  const query = new URL(target, 'https://hub.invalid').searchParams;
  const part = query.get('part');
  const devices = numbered(itemsOf(body.devices));
  const vms = itemsOf(body.vms);
  if (part !== 'overview' && part !== 'device') return { ...body, devices };
  const limit = Number(query.get('limit'));
  const state = query.get('state');
  const totals = { part, devices_total: devices.length, vms_total: vms.length };
  if (part === 'device') {
    const found = devices.filter((device) => device.device_id === query.get('device'));
    const mine = vms.filter((vm) => found.some((device) => device.device_id === vm.device_id));
    const groups = Object.keys(NO_GROUPS).map((group) => {
      const held = mine.filter((vm) => vm.group === group);
      return { group, held, kept: held.filter((vm) => state === null || vm.state === state) };
    });
    return {
      ...body,
      ...totals,
      devices: found,
      vms: groups.flatMap(({ kept }) => kept.slice(0, limit)),
      groups: Object.fromEntries(
        groups.map(({ group, held, kept }) => [group, { total: kept.length, attention: held.some(alarmed) }]),
      ),
    };
  }
  const kind = query.get('kind');
  const kept = devices.filter(
    (device) => (state === null || stateOf(device) === state) && (kind === null || device.kind === kind),
  );
  const order = HUB_ORDERS[query.get('sort') ?? ''];
  const turn = query.get('dir') === 'desc' ? -1 : 1;
  if (order !== undefined)
    kept.sort((a, b) => {
      const [left, right] = [order(a), order(b)];
      const at = left.findIndex((value, index) => value !== right[index]);
      return at === -1 ? 0 : turn * (left[at]! - right[at]!);
    });
  const oldest = ({ work_starts: starts }: Item): number => (isItem(starts) ? numberOf(starts.oldest_seconds) : 0);
  const waiting = devices.filter((device) => isItem(device.work_starts)).sort((a, b) => oldest(b) - oldest(a));
  return {
    ...body,
    ...totals,
    devices: kept.slice(0, limit),
    total: kept.length,
    waiting: waiting.slice(0, limit),
    waiting_total: waiting.length,
    vms: [],
  };
}

/** Lets the double of the hub answer `GET /v1/platform/fleet` as the hub does (`fleetPart`), whatever whole overview a
 *  test gives it, now or later. */
export function cutFleet(client: { on(route: string, handler: (body: unknown, target: string) => unknown): unknown }) {
  const on = client.on.bind(client);
  client.on = (route, handler) =>
    on(
      route,
      route === 'GET /v1/platform/fleet'
        ? async (body, target) => fleetPart(await handler(body, target), target)
        : handler,
    );
}
