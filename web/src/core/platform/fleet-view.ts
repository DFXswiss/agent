// How the platform overview of devices and VMs (`fleet.ts`, 06-web.md section 7.6) is presented as a calm page
// (ADR-796): the figures the page opens with, what makes a device, a VM or a group of VMs need attention, the catalog
// key of a VM's state, and the orders of the devices. Only presentation: every count, share and group is the hub's
// (rule E-58).
import { vmMemory } from '../monitoring/memory';
import { isHostHint } from '../org/name-hint';
import {
  type Fleet,
  type FleetDevice,
  type FleetVm,
  GROUPS,
  runnerOutdated,
  type TestCounts,
  type VmGroupEntry,
} from './fleet';
import { type Resource, type StateCounts, statePlace } from './fleet-status';

/** The states of a VM the monitoring names (`monitoring.vm-state.*`); any other state is named as "another state",
 *  never shown as its code. */
export const VM_STATES = ['pool', 'assigning', 'running', 'stopping', 'stopped', 'deleted'] as const;

/** The catalog key of a VM's state in words. */
export const vmStateKey = (state: string): string =>
  (VM_STATES as readonly string[]).includes(state) ? `monitoring.vm-state.${state}` : 'platform-fleet.vm.state.other';

/** A VM needs attention: it was set aside after a failed restart, or its fresh memory sample raised an alarm (below
 *  the reserve, memory pressure, a process ended for lack of memory: 08-monitoring.md section 1.1). VM monitoring: it
 *  opens the VM's group on the device's page and changes nothing of the device (08-monitoring.md section 1.2). */
export const vmNeedsAttention = (vm: FleetVm): boolean => vm.broken || (vmMemory(vm.latest)?.alarms.length ?? 0) > 0;

/** A group of a device's VMs needs attention: it holds a VM set aside (the hub's count), the hub says that one of its
 *  VMs does, also one the page did not read, or a VM the page shows does. */
export const groupNeedsAttention = (entry: VmGroupEntry): boolean =>
  (entry.group === 'broken' && entry.count > 0) || entry.attention || entry.vms.some(vmNeedsAttention);

/** The listed VMs of a device as the hub counts them, over all groups. */
export const vmCount = (device: FleetDevice): number =>
  GROUPS.reduce((sum, group) => sum + device.group_counts[group], 0);

/** A device needs attention for its physical host only (08-monitoring.md section 1.2): it is offline or not certified,
 *  its hub cannot reach it, the hub flags its capacity as low, or the hub judged its runner below the minimum runner
 *  version (KONZEPT E-89: "Outdated", it gets no new work until its runner is updated). A VM set aside after a failed
 *  restart and a VM's memory alarm are events of that VM: they open its group on the device's page
 *  (`groupNeedsAttention`), never the device's attention, its place in the order "needs attention first" or the
 *  filter "needs attention". */
export const deviceNeedsAttention = (device: FleetDevice): boolean =>
  !device.online ||
  device.state !== 'active' ||
  device.latest?.reachable === false ||
  device.capacity_low ||
  runnerOutdated(device) !== null;

/** The figures the page opens with (rule E-58: each a value of the hub or a number of its rows, no sum of the page's
 *  own): the hub's counts of the whole platform – the inventory of VMs (`vms`) apart from the work they carry now
 *  (`activeVms`, `activeSessions`) and the paused devices apart from the online ones – and the listed devices the hub
 *  flags as low on capacity. A figure an older hub does not send is null ("not known"). The hub's count of the VMs
 *  with a memory alarm (`summary.memory_alarms`) is a figure of VM monitoring: the device lists show it nowhere
 *  (08-monitoring.md section 1.2, 06-web.md section 7.6); a VM's alarm stands in its line on the device's page. */
export interface FleetCounts {
  readonly devices: number;
  readonly online: number;
  readonly paused: number | null;
  readonly vms: number;
  readonly activeVms: number | null;
  readonly activeSessions: number | null;
  /** The test VMs per kind (ADR-1836): of the inventory and active now, apart from `activeVms`; null from an older
   *  hub. */
  readonly testVms: TestCounts | null;
  readonly activeTestVms: TestCounts | null;
  /** The hub's devices per state (`summary.states`), adding up to `devices`; null from an older hub ("not known"). */
  readonly states: StateCounts | null;
  /** FLEET-SUMMARY-TOTALS: the hub's devices low on capacity, whatever their state (no count of `restricted`); null
   *  from an older hub, never counted from the rows. */
  readonly capacityLow: number | null;
  /** FLEET-SUMMARY-TOTALS: the hub's test VMs of both kinds together; null from an older hub, never added up here. */
  readonly testVmsTotal: number | null;
  /** FLEET-FREE-CAPACITY: the hub's devices usable by their state; null from an older hub, never counted from the rows. */
  readonly usable: number | null;
}

export function fleetCounts(fleet: Fleet): FleetCounts {
  const { devices, online, paused, vms } = fleet.summary;
  return {
    devices,
    online,
    paused,
    vms,
    activeVms: fleet.summary.active_vms,
    activeSessions: fleet.summary.active_sessions,
    testVms: fleet.summary.test_vms,
    activeTestVms: fleet.summary.active_test_vms,
    states: fleet.summary.states ?? null,
    capacityLow: fleet.summary.capacity_low ?? null,
    testVmsTotal: fleet.summary.test_vms_total ?? null,
    usable: fleet.summary.usable ?? null,
  };
}

// --- the values of the physical host ---
//
// What the page of one device says about its host (08-monitoring.md section 1.2), each from where the runner measures
// it, never from a VM:
//
// - measured on the host: the CPU (`cpu_ratio` of the device sample against the device's `cpus`), the physical RAM in
//   use (`mem_used_bytes` of `mem_limit_bytes`, as macOS counts it, ADR-953), the volume that holds the VMs
//   (`disk_used_bytes` of `disk_limit_bytes`) and, only while the sample names no disk (06-web.md section 12.3b: the
//   same volume once, as the card does with `capacityDetails`), its free disk as the runner reports it in its capacity
//   (`capacity.disk_free_mib`, `df` of `$LIMA_HOME`);
// - not measured: the macOS memory pressure and the host's swap – no runner reports them today, so they read "not
//   measured", never 0 and never a guest's pressure or swap in their place;
// - the room for VMs, as the hub judges it (CAPACITY-STATE): the RAM really free for VMs (a measurement) apart from the
//   RAM promised to the VMs and the VMs waiting in the device's queue (reservations, not use).
//
// A figure the runner did not report (an older runner) is null: a dash, never estimated.

const MIB = 1024 * 1024;

/** A host value the runner reports none of today (08-monitoring.md section 1.2): shown as "not measured". */
export const NOT_MEASURED = 'not_measured' as const;

export interface HostValues {
  /** The free disk of the VM volume in bytes (`capacity.disk_free_mib`); null where the runner reports none, and null
   *  while the newest sample names the volume's used and total bytes (the page shows the disk once). */
  readonly diskFreeBytes: number | null;
  /** The macOS memory pressure of the host: no runner measures it. */
  readonly pressure: typeof NOT_MEASURED;
  /** The swap of the host: no runner measures it. */
  readonly swap: typeof NOT_MEASURED;
}

/** The host values of a device that its row and figures do not already carry (module comment above). */
export function hostValues(device: FleetDevice): HostValues {
  const free = device.capacity.disk_free_mib;
  const disk = device.latest;
  const diskShown = disk != null && disk.disk_used_bytes != null && disk.disk_limit_bytes != null;
  return {
    diskFreeBytes: diskShown || !Number.isSafeInteger(free) || (free as number) < 0 ? null : (free as number) * MIB,
    pressure: NOT_MEASURED,
    swap: NOT_MEASURED,
  };
}

// --- the hardware of a device ---
//
// The hub knows the hardware of a device only from what its runner reports (`agent_runner.hardware`,
// `agent_runner.vm.lifecycle.report`, `agent_runner.metrics.device`):
//
// - the hardware name `name_hint`: on a Mac the profiler's "Model Name" and "Chip" without the maker's word ("Mac
//   Studio M3 Ultra", "MacBook Pro M4 Max", "Mac mini M4"; an Intel Mac by its model alone), on Linux maker and model,
//   else the host name. Only the form of a Mac is split into type, model, chip and variant; any other name stays whole
//   and is never guessed apart (`hardwareOf`);
// - the CPUs `capacity.cpus`: what the operating system counts (`os.cpu_count()`), the logical CPUs; on Apple silicon
//   each is a physical core, on a CPU with simultaneous multithreading they are more than its cores;
// - the installed RAM `capacity.memory_total_mib`;
// - the size of the disk volume that holds the VMs, `disk_limit_bytes` of the newest device sample (`df`).
//
// A value the device did not report is null ("not known", a dash), never estimated.

/** The parts of a Mac's hardware name; null where the name holds none (an Intel Mac has no chip, a base chip no
 *  variant, an iMac no model). */
export interface Hardware {
  /** "Mac", "MacBook" or "iMac", as the name writes it. */
  readonly type: string;
  /** "Studio", "mini", "Pro", "Air" … – the words between the type and the chip. */
  readonly model: string | null;
  /** "M3" … */
  readonly chip: string | null;
  /** "Pro", "Max" or "Ultra". */
  readonly variant: string | null;
}

// exactly as the profiler writes them: a host name such as "imac" or "macbook" is no hardware name of a Mac
const MAC_TYPES = /^(?:Mac|MacBook|iMac)$/;
const CHIP = /^M\d+$/;
const VARIANTS = /^(?:Pro|Max|Ultra)$/;

/** The parts of a hardware name in the form a Mac reports it (module comment): `<type> [<model>] [<chip>
 *  [<variant>]]`. Null for every other name – a Linux model, a host name, a name with words after the variant –, which
 *  the page then shows whole: nothing is guessed. */
export function hardwareOf(hint: string | undefined): Hardware | null {
  const words = (hint ?? '').trim().split(/\s+/);
  const [type, ...rest] = words;
  if (type === undefined || !MAC_TYPES.test(type)) return null;
  const at = rest.findIndex((word) => CHIP.test(word));
  const before = at === -1 ? rest : rest.slice(0, at);
  // a model word that looks like a chip of another form ("M3Ultra") or a variant without a chip is no Mac name
  if (before.some((word) => /^M\d/.test(word))) return null;
  const model = before.length === 0 ? null : before.join(' ');
  if (at === -1) return { type, model, chip: null, variant: null };
  const after = rest.slice(at + 1);
  if (after.length > 1 || (after.length === 1 && !VARIANTS.test(after[0]!))) return null;
  return { type, model, chip: rest[at]!, variant: after[0] ?? null };
}

/** The size figures of a device's hardware (module comment); null where the device reported none. */
export interface HardwareTotals {
  /** The logical CPUs (`capacity.cpus`). */
  readonly cores: number | null;
  /** The installed RAM in bytes (`capacity.memory_total_mib`). */
  readonly memoryBytes: number | null;
  /** The size of the VM volume in bytes (`disk_limit_bytes` of the newest device sample). */
  readonly diskBytes: number | null;
}

/** A reported figure greater than zero; a missing, malformed or zero figure is not known. */
const positive = (value: unknown): number | null =>
  Number.isSafeInteger(value) && (value as number) > 0 ? (value as number) : null;

export function hardwareTotals(device: FleetDevice): HardwareTotals {
  const memory = positive(device.capacity.memory_total_mib);
  return {
    cores: positive(device.capacity.cpus),
    memoryBytes: memory === null ? null : memory * MIB,
    diskBytes: positive(device.latest?.disk_limit_bytes),
  };
}

/** The columns the landing page's table may be ordered by: those of its rows the hub can order by. A name is none of
 *  them, since the label of a device is sealed: the full list orders by it. */
export const LANDING_SORTS = ['state', 'load', 'active', 'vms'] as const;

/** The columns of a row the full list may be ordered by (06-web.md section 7.6). */
export const DEVICE_SORTS = ['name', 'state', 'load', 'active', 'vms'] as const;

/** The orders of the full list `/platform/fleet/all`: those of the landing page, then the orders the list had before
 *  the one state, with their address values (`?sort=`) unchanged - by the parts of the hardware name, by the hardware's
 *  figures and by the hub's free shares of CPU, memory and disk. The rows show none of these as a column: the values stand
 *  on the page of one device (06-web.md section 7.6). */
export const FULL_LIST_SORTS = [
  ...DEVICE_SORTS,
  'type',
  'model',
  'chip',
  'variant',
  'cores',
  'ram',
  'disk',
  'cpu',
  'memory',
  'disk_use',
] as const;
export type DeviceSort = (typeof FULL_LIST_SORTS)[number];

/** The columns that hold a number a person orders with the most first. The free capacity (`load`) and the free shares
 *  (`cpu`, `memory`, `disk_use`) are none of them: their first order is the least free first. */
export const NUMERIC_SORTS: readonly DeviceSort[] = ['active', 'vms', 'cores', 'ram', 'disk'];

/** The model a device is ordered by: the model of its hardware name in a Mac's form, else its whole hardware name (one
 *  that is not of a Mac's form), else nothing. */
const modelOf = (device: FleetDevice): string => {
  const hardware = hardwareOf(device.name_hint);
  return hardware === null ? (hardwareHint(device) ?? '') : (hardware.model ?? '');
};

/** The ascending order of the devices by a column: by name as the page shows it, by the hub's state in the hub's
 *  precedence (offline, paused, restricted, online; a device whose state an older hub did not send after every
 *  other), by the hub's figure of the free capacity (a device without one after every other), by the hub's active work (its
 *  sessions, then its VMs; a device whose work the hub did not send before every other) and by their VMs; on the full
 *  list also by the parts of the hardware name (a device without the part before every other; the chips by their
 *  number, "M3" before "M10"; the model as `modelOf`), by the hardware's figures (a device without the figure before
 *  every other) and by the hub's free shares of CPU, memory and disk, the figures the device's page shows (a device
 *  without one after every other; from a hub that sends none the devices keep the hub's order). */
export function deviceOrder(
  column: DeviceSort,
  name: (device: FleetDevice) => string,
  locale: string,
): (a: FleetDevice, b: FleetDevice) => number {
  // 2: above every share, so a device without a figure is never among the least free ones
  const free = (resource: Resource) => (a: FleetDevice, b: FleetDevice) =>
    (a.free_shares?.[resource] ?? 2) - (b.free_shares?.[resource] ?? 2);
  const active = (a: FleetDevice, b: FleetDevice) =>
    (a.active?.sessions ?? -1) - (b.active?.sessions ?? -1) || (a.active?.vms ?? -1) - (b.active?.vms ?? -1);
  const text = (a: string, b: string) => a.localeCompare(b, locale, { numeric: true });
  const part =
    (key: keyof Hardware) =>
    (a: FleetDevice, b: FleetDevice): number =>
      text(hardwareOf(a.name_hint)?.[key] ?? '', hardwareOf(b.name_hint)?.[key] ?? '');
  const figure =
    (key: keyof HardwareTotals) =>
    (a: FleetDevice, b: FleetDevice): number =>
      (hardwareTotals(a)[key] ?? -1) - (hardwareTotals(b)[key] ?? -1);
  const orders: Readonly<Record<DeviceSort, (a: FleetDevice, b: FleetDevice) => number>> = {
    // numeric: the shown names carry numbers ("· no. 2" before "· no. 10")
    name: (a, b) => text(name(a), name(b)),
    state: (a, b) => statePlace(a.status) - statePlace(b.status),
    // 101: above every percentage, so a device without a figure is never among the least free ones
    load: (a, b) => (a.load_use?.free_pct ?? 101) - (b.load_use?.free_pct ?? 101),
    active,
    vms: (a, b) => vmCount(a) - vmCount(b),
    type: part('type'),
    model: (a, b) => text(modelOf(a), modelOf(b)),
    chip: part('chip'),
    variant: part('variant'),
    cores: figure('cores'),
    ram: figure('memoryBytes'),
    disk: figure('diskBytes'),
    cpu: free('cpu'),
    memory: free('memory'),
    disk_use: free('disk'),
  };
  return orders[column];
}

// --- the name of a device ---
//
// A device is named by the label its organization gave it (`device.profile`, decrypted by the admin's own client from
// verified events: `KnownNames.devices`), else by the hardware name the runner proposed (`name_hint`, the same for every
// device of one model), else it has none the admin may read. Several devices can then read the same ("Mac mini"), and
// a device without a name reads like every other one. So a name that is missing, or that more than one listed device
// shows (without regard to case and surrounding spaces), gets its number among the listed devices of that name in the
// order of their enrolment, the oldest first ("Mac mini M4 · no. 2"): the hub's order of the devices (newest enrolment
// first), never a name or an ID. No part of an ID is shown (calm pages C9, ADR-796): the ID stays behind the copy
// control of the row. A device enrolled later takes the next number, so the numbers of the others stay; only a device
// that leaves the list moves the numbers of the ones enrolled after it. A page that reads a few devices alone cannot
// number them, so a device that reads by a name the hub knows (its host name or hardware name) takes the number the hub
// gives it among all of them (`name_number`), on every page the same; so does a device whose label is its hardware
// name.

//
// The name column shows only the device's own name: a label that also writes the hardware ("dfx02 Mac Studio M3
// Ultra", "Mac Studio M3 Ultra (dfx03)", "dfx256 · Mac mini M4 Pro · 64 GB") reads by what is left without it, "dfx02"
// (`shortLabel`), since the hardware stands in columns of its own. Only that presentation of the decrypted label
// changes, never the label: the whole label stays in the name's title, the search and on the device's page. A label
// that is nothing but hardware (the hardware name an admin's client wrote as the first label) stays whole, and so does
// the hardware name of a device without a label: then the hardware name is the only name there is, and the number of
// the device among the devices of that name tells it apart, as before.

//
// A platform device whose label is missing or nothing but hardware reads by the host name the hub knows for it
// (`host_name`, ADR-3033): that is the device's own name, so five devices of one model read apart without a number. The
// hardware-only label then stays in the name's title and on the device's page, as a label the name shortens does.

/** The device's hardware name, or undefined when there is none or it is only the host name the hub serves (a computer
 *  without a model, `isHostHint`): then the name stands once, never again as hardware. */
export function hardwareHint(device: Pick<FleetDevice, 'host_name' | 'name_hint'>): string | undefined {
  return isHostHint(device.host_name, device.name_hint) ? undefined : device.name_hint;
}

/** Where the shown name of a device comes from. */
export type DeviceNameSource = 'label' | 'host' | 'hint' | 'none';

export interface DeviceName {
  /** The label without the hardware it also writes (`shortLabel`), else the label or the hardware name whole; null
   *  when the admin's client knows none. */
  readonly base: string | null;
  readonly source: DeviceNameSource;
  /** The device's number among the listed devices of the same name, the oldest enrolment first; null when its name
   *  alone tells it apart. */
  readonly number: number | null;
  /** The whole label where `base` shows only a part of it (`shortLabel`); absent otherwise. */
  readonly full?: string;
}

// the hardware a label may write beside the device's name: a Mac's hardware name with or without the maker's word and
// in any case ("Apple Mac Studio M3 Ultra", "mac mini m4"), a chip alone ("M4 Pro"), a size ("96 GB", "2 TB SSD",
// "28 cores", "18-Kerne")
// a hardware word ends at a space, a bracket or a separator, never inside a word ("dfx-m4" stays whole)
const BOUNDARY = String.raw`[\s·•|,;:/()[\]{}–—]`;
const AFTER = String.raw`(?=$|${BOUNDARY})`;
const BEFORE = String.raw`(?<=^|${BOUNDARY})`;
const LABEL_HARDWARE = [
  String.raw`(?:apple\s+)?(?:mac(?:book)?|imac)(?:\s+(?:studio|mini|pro|air))*(?:\s+m\d+(?:\s+(?:pro|max|ultra))?)?`,
  String.raw`m\d+(?:\s+(?:pro|max|ultra))?`,
  String.raw`\d+(?:[.,]\d+)?\s*(?:[kmgt]i?b)(?:\s+(?:ram|ssd|hdd|disk|platte|speicher|memory|unified\s+memory))?`,
  String.raw`\d+\s*-?\s*(?:cores?|kerne?|cpus?|vcpus?|threads?)(?:\s+(?:cpu|gpu))?`,
].map((form) => new RegExp(`${BEFORE}${form}${AFTER}`, 'giu'));
const PLAIN_SEPARATOR = String.raw`[\s·•|,;:/–—-]`;
const LEFT_OVER_PLAIN = new RegExp(String.raw`^${PLAIN_SEPARATOR}+|${PLAIN_SEPARATOR}+$`, 'gu');
const WRAPPED = /^[([{]([^()[\]{}]*)[)\]}]$/u;
const EMPTY_BRACKETS = /[([{][\s·•|,;:/–—-]*[)\]}]/gu;
const REPEATED_SEPARATORS = /\s*([·•|,;/–—]|\s-\s)\s*(?:(?:[·•|,;/–—]|\s-\s)\s*)+/gu;
const escaped = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** A label without the hardware it also writes (module comment): the device's own hardware name `hint` in any form
 *  where it is a model of several words, a Mac's hardware name, a chip and sizes, with the separators they leave; null
 *  when nothing else is left (a label that is only hardware). A hardware name of one word is the host name the runner
 *  sends for a computer without a model (`agent_runner.hardware`): that is the device's own name, never hardware to
 *  take away ("dfx02 GPU box" with the hardware name "dfx02" stays whole). */
export function shortLabel(label: string, hint: string | undefined): string | null {
  const trimmed = hint?.trim() ?? '';
  const own = /\s/.test(trimmed) ? trimmed : '';
  const withHint = own === '' ? null : withoutHardware(label, own);
  return withHint ?? withoutHardware(label, '');
}

function withoutHardware(label: string, own: string): string | null {
  let rest = label;
  if (own !== '')
    rest = rest.replace(new RegExp(`${BEFORE}${escaped(own).replace(/\s+/g, '\\s+')}${AFTER}`, 'giu'), ' ');
  for (const form of LABEL_HARDWARE) rest = rest.replace(form, ' ');
  let before: string;
  do {
    before = rest;
    rest = rest.replace(EMPTY_BRACKETS, ' ');
  } while (rest !== before);
  rest = rest.replace(REPEATED_SEPARATORS, ' $1 ').replace(/\s+/g, ' ');
  // the separators left at either end go, and with them a bracket only where it lost its partner or wraps all that is
  // left ("(dfx256)"); a pair of brackets inside the name stays ("dfx02 (Zurich office)")
  do {
    before = rest;
    rest = rest.replace(LEFT_OVER_PLAIN, '');
    const wrapped = WRAPPED.exec(rest);
    if (wrapped !== null) rest = wrapped[1]!;
    if (/^[([{]/.test(rest) && !/[)\]}]/.test(rest)) rest = rest.slice(1);
    if (/[)\]}]$/.test(rest) && !/[([{]/.test(rest)) rest = rest.slice(0, -1);
    // an opening bracket at the end and a closing one at the start never have a partner there
    rest = rest.replace(/[([{]$/u, '').replace(/^[)\]}]/u, '');
  } while (rest !== before);
  return rest === '' ? null : rest;
}

/** Whether a label is nothing but the device's hardware, so the host name the hub knows names the device instead
 *  (ADR-3033): the hardware name its runner proposed, whole and of any number of words (the label an admin's client
 *  wrote); else a label of several words of which `shortLabel` (`short`) leaves nothing. A label of one word that is
 *  not that hardware name is the device's own name, also where it reads like hardware ("imac"), and so is every
 *  label of a device whose hardware the hub does not know: nothing tells it is hardware. */
function onlyHardware(
  label: string,
  short: string | null,
  device: Pick<FleetDevice, 'host_name' | 'name_hint'>,
): boolean {
  const hint = device.name_hint?.trim().toLocaleLowerCase() ?? '';
  if (hint === '') return false;
  const name = label.trim().toLocaleLowerCase();
  if (name === hint) return true;
  return /\s/u.test(name) && short === null;
}

/** The key that groups devices of the same shown name (no name is a group of its own). */
const same = (base: string | null): string => (base === null ? '' : `=${base.trim().toLocaleLowerCase()}`);

/** The name of every listed device (module comment), by device ID; `devices` in the hub's order, the newest enrolment
 *  first. */
export function deviceNames(
  devices: readonly FleetDevice[],
  labels: ReadonlyMap<string, string>,
): ReadonlyMap<string, DeviceName> {
  const bases = devices.map((device): Omit<DeviceName, 'number'> => {
    const label = labels.get(device.device_id)?.trim() ?? '';
    const host = device.host_name;
    if (label !== '') {
      const short = shortLabel(label, hardwareHint(device));
      if (host !== undefined && onlyHardware(label, short, device)) return { base: host, source: 'host', full: label };
      return short === null || short === label
        ? { base: label, source: 'label' }
        : { base: short, source: 'label', full: label };
    }
    if (host !== undefined) return { base: host, source: 'host' };
    const hint = device.name_hint?.trim() ?? '';
    return hint === '' ? { base: null, source: 'none' } : { base: hint, source: 'hint' };
  });
  const total = new Map<string, number>();
  for (const { base } of bases) total.set(same(base), (total.get(same(base)) ?? 0) + 1);
  // walking the hub's order (newest first), the first device of a group has the highest number
  const left = new Map(total);
  return new Map(
    devices.map((device, index) => {
      const { base, source, full } = bases[index]!;
      const key = same(base);
      const number = left.get(key)!;
      left.set(key, number - 1);
      const ambiguous = base === null || total.get(key)! > 1;
      const own = ambiguous ? number : null;
      // a label that is the hardware name reads by the name the hub numbers, so the hub's number tells it apart
      const byHub =
        device.host_name === undefined && key === same(device.name_hint ?? null) ? device.name_number : null;
      const shown = source === 'label' ? (byHub ?? own) : device.name_number === undefined ? own : device.name_number;
      return [device.device_id, { base, source, number: shown, ...(full !== undefined && { full }) }];
    }),
  );
}
