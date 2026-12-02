// The device load as flat rows (DEVICE-LOAD, 08-monitoring.md section 6, ADR-086 section 1): per device of the
// overview its row (name, measurement time, the stacked bar), then its categories of RAM or cores in their fixed
// order, and below an open category of work VMs or workgroup VMs one row per VM ("none" when the device has no such
// VM). Each row carries everything it renders, so a memoized row re-renders only when its own content changed.
import {
  type LoadMode,
  type LoadPart,
  loadParts,
  type TaskRef,
  tasksByVm,
  vmsByDevice,
  type VmKind,
} from '../../../core/monitoring/load';
import {
  type DeviceLoad,
  freshness,
  type MonitoredDevice,
  type MonitoredVm,
  type MonitoredWorkvm,
  type Overview,
  type RamPart,
} from '../../../core/monitoring/overview';

export interface LoadDeviceRow {
  readonly kind: 'device';
  readonly key: string;
  readonly mode: LoadMode;
  readonly item: MonitoredDevice;
  readonly label: string | null;
  /** The device's load, null when its newest sample carries none. */
  readonly load: DeviceLoad | null;
  readonly stale: boolean;
}

export interface LoadPartRow extends LoadPart {
  readonly kind: 'part';
  readonly key: string;
  readonly mode: LoadMode;
  readonly device: string;
  /** The VMs of a VM category (null for the other categories). */
  readonly count: number | null;
  readonly open: boolean;
}

/** A task of a VM with its verified title (null while none is known or the user cannot read it). */
export interface TitledTask extends TaskRef {
  readonly title: string | null;
}

export interface LoadVmRow {
  readonly kind: 'vm';
  readonly key: string;
  readonly mode: LoadMode;
  readonly of: VmKind;
  readonly item: MonitoredVm | MonitoredWorkvm;
  /** A work VM's task, a workgroup VM's tasks of its sessions. */
  readonly tasks: readonly TitledTask[];
  /** The time the row's freshness is judged at. */
  readonly now: number;
}

/** "No VMs of this kind" under an open category. */
export interface LoadNoneRow {
  readonly kind: 'none';
  readonly key: string;
  readonly device: string;
  readonly part: VmKind;
}

export type LoadRow = LoadDeviceRow | LoadPartRow | LoadVmRow | LoadNoneRow;

export interface LoadInput {
  readonly overview: Overview;
  readonly mode: LoadMode;
  /** Keys of the open VM categories (`partKey`). */
  readonly opened: ReadonlySet<string>;
  /** Device ID → label. */
  readonly labels: ReadonlyMap<string, string>;
  /** Task ID → verified title. */
  readonly titles: ReadonlyMap<string, string>;
  readonly now: number;
}

/** The key of a device's VM category (its open state). */
export const partKey = (device: string, part: VmKind): string => `${part} ${device}`;

const isVmKind = (part: RamPart): part is VmKind => part === 'workvm' || part === 'sessionvm';

export function loadRows(input: LoadInput): LoadRow[] {
  const { overview, mode, opened, now } = input;
  const vmsOf = vmsByDevice(overview);
  const tasks = tasksByVm(overview.sessions);
  const titled = (task: TaskRef): TitledTask => ({ ...task, title: input.titles.get(task.task_id) ?? null });
  const rows: LoadRow[] = [];
  for (const item of overview.devices) {
    const device = item.device_id;
    const stale = freshness(item, now).stale;
    // a stale device's split is no state of now: no bar and no categories, only "no load measured" (like a VM row)
    const load = stale ? null : (item.latest?.device_load ?? null);
    rows.push({
      kind: 'device',
      key: `d ${device}`,
      mode,
      item,
      label: input.labels.get(device) ?? null,
      load,
      stale,
    });
    if (load === null) continue;
    const vms = vmsOf(device);
    for (const part of loadParts(load, mode)) {
      const vmPart = isVmKind(part.part) ? part.part : null;
      const open = vmPart !== null && opened.has(partKey(device, vmPart));
      rows.push({
        kind: 'part',
        key: `p ${device} ${part.part}`,
        mode,
        device,
        ...part,
        count: vmPart === null ? null : vms[vmPart].length,
        open,
      });
      if (!open) continue;
      const list = vms[vmPart!];
      if (list.length === 0) rows.push({ kind: 'none', key: `n ${device} ${vmPart!}`, device, part: vmPart! });
      for (const vm of list) {
        const work = vmPart === 'workvm' ? (vm as MonitoredWorkvm) : null;
        rows.push({
          kind: 'vm',
          key: `v ${device} ${work?.workvm_id ?? (vm as MonitoredVm).vm_id}`,
          mode,
          of: vmPart!,
          item: vm,
          tasks: (work === null ? (tasks.get((vm as MonitoredVm).vm_id) ?? []) : [work]).map(titled),
          now,
        });
      }
    }
  }
  return rows;
}

export const loadRowKey = (row: LoadRow): string => row.key;

const sameTask = (a: TitledTask, b: TitledTask): boolean =>
  a.task_id === b.task_id && a.wg_id === b.wg_id && a.title === b.title;

/** Whether two builds of a row render the same: every field the same value, the tasks by their content. */
export function sameLoadRow(a: LoadRow, b: LoadRow): boolean {
  const left = a as unknown as Record<string, unknown>;
  const right = b as unknown as Record<string, unknown>;
  const keys = Object.keys(left);
  return (
    keys.length === Object.keys(right).length &&
    keys.every((key) => {
      if (key !== 'tasks') return left[key] === right[key];
      const [one, two] = [left[key] as readonly TitledTask[], right[key] as readonly TitledTask[]];
      return one.length === two.length && one.every((task, index) => sameTask(task, two[index]!));
    })
  );
}
