// The monitoring tree as flat rows (06-web.md sections 7.3 and 9.1, ADR-086 section 1): VM → session → work VM
// (KOR-29) in today's order, the children of a node only while it is open (the work VMs of a session whenever the
// session is shown). A device itself is no row of this module: it is the one device card of the page "Devices"
// (`devices/DeviceCard.tsx`, ADR-760), and `deviceChildren` gives the rows of its VMs while its card is open. The
// entries not assigned to a listed device or VM (VMs of an unlisted device, sessions without a known VM – mostly paused
// sessions and sessions being continued) are a part of their own, shown on the subpage `/o/:org/monitoring/unassigned`
// (`unassignedRows`) and only counted on the monitoring page (by the hub). Each row carries everything it renders
// (names, title, open flags, staleness), so a memoized row re-renders only when its own content changed; the age of a
// value is the only thing that changes every second and is counted by the row's time cell itself.
import {
  type DeviceNode,
  freshness,
  type MonitoredSession,
  type MonitoredVm,
  type MonitoredWorkvm,
  type Sampled,
  type Tree,
  type VmNode,
} from '../../../core/monitoring/overview';

interface Base {
  readonly key: string;
  /** Depth in the tree (0 device or unassigned entry, 1 VM of a device, 2 session of such a VM, 3 its work VM). */
  readonly level: number;
}

export interface VmRow extends Base {
  readonly kind: 'vm';
  readonly item: MonitoredVm;
  /** Name of the VM's workgroup; null when it has none or the name is not known. */
  readonly wgName: string | null;
  /** The hub's number of the sessions on the VM. */
  readonly count: number;
  readonly open: boolean;
  readonly charts: boolean;
  readonly stale: boolean;
}

export interface SessionRow extends Base {
  readonly kind: 'session';
  readonly item: MonitoredSession;
  /** The verified task title, null while none is known. */
  readonly title: string | null;
  /** The hub's number of the session's work VMs (their rows follow the session's row). */
  readonly workvms: number;
  readonly charts: boolean;
  readonly stale: boolean;
}

/** A work VM of a session (KOR-29): its own resources and runtime. */
export interface WorkvmRow extends Base {
  readonly kind: 'workvm';
  readonly item: MonitoredWorkvm;
  readonly charts: boolean;
  readonly stale: boolean;
}

/** "No VMs" under an open device, "No sessions" under an open VM. */
export interface NoneRow extends Base {
  readonly kind: 'none';
  readonly of: 'device' | 'vm';
  readonly id: string;
}

/** The one link below the first entries of an opened level (`Cut`) to the list page that shows every entry of it. */
export interface AllRow extends Base {
  readonly kind: 'all';
  /** How many entries the level has, the hub's number. */
  readonly total: number;
  readonly to: string;
}

export type TreeRow = VmRow | SessionRow | WorkvmRow | NoneRow | AllRow;

/** At most `most` entries per opened level, for a tree on a page that shows anything else as well (06-web.md section
 *  12.3c C3). `to` is the list page of the VMs of the device (null), of the sessions of one VM, or of the work VMs of
 *  one session. */
export interface Cut {
  readonly most: number;
  readonly to: (vm: string | null, session?: string) => string;
}

export interface TreeInput {
  readonly tree: Tree;
  /** The overview's work VMs (shown below their sessions). */
  readonly workvms: readonly MonitoredWorkvm[];
  /** Keys of the open drill-downs and chart panels (`vmsKey`, `sessionsKey`, `chartsKey`). */
  readonly opened: ReadonlySet<string>;
  /** Workgroup ID → name. */
  readonly workgroups: ReadonlyMap<string, string>;
  /** Task ID → verified title. */
  readonly titles: ReadonlyMap<string, string>;
  readonly now: number;
}

export const vmsKey = (device: string): string => `vms ${device}`;
export const sessionsKey = (vm: string): string => `sessions ${vm}`;
export const chartsKey = (kind: 'device' | 'vm' | 'session' | 'workvm', id: string): string => `charts ${kind} ${id}`;

/** Whether an entity's newest value is stale at the input's time. */
export const staleAt = (item: Sampled, now: number): boolean => freshness(item, now).stale;

/** The rows below the nodes of one build: `vm` and `session` append a node with its open children to `rows`. */
export interface Builder {
  readonly rows: TreeRow[];
  readonly cut: Cut | null;
  readonly vm: (node: VmNode, level: number) => void;
  readonly session: (item: MonitoredSession, level: number) => void;
}

/** The entries of a level a tree shows: every one, or the first of a `cut` tree. */
const firstOf = <T>(items: readonly T[], cut: Cut | null): readonly T[] =>
  cut === null ? items : items.slice(0, cut.most);

/** The link below a level of a `cut` tree that has more entries than it shows; `vm` and `session` say what the level
 *  belongs to. */
function linkAll(
  build: Pick<Builder, 'rows' | 'cut'>,
  count: number,
  vm: string | null,
  key: string,
  level: number,
  session?: string,
): void {
  const { rows, cut } = build;
  if (cut === null || count <= cut.most) return;
  rows.push({ kind: 'all', key, level, total: count, to: cut.to(vm, session) });
}

/** A builder of rows over `input`; the work VMs are grouped once per builder, in the overview's order (never a scan
 *  per session); with `cut` at most its number of entries per opened level and the link to every one. */
export function treeBuilder(input: TreeInput, cut: Cut | null = null): Builder {
  const { opened, now } = input;
  const rows: TreeRow[] = [];
  const stale = (item: Sampled) => staleAt(item, now);
  const workvms = new Map<string, MonitoredWorkvm[]>();
  for (const item of input.workvms) {
    const list = workvms.get(item.session_id);
    if (list === undefined) workvms.set(item.session_id, [item]);
    else list.push(item);
  }
  const session = (item: MonitoredSession, level: number) => {
    const children = workvms.get(item.session_id) ?? [];
    const count = item.workvms_total ?? children.length;
    rows.push({
      kind: 'session',
      key: `s ${item.session_id}`,
      level,
      item,
      title: input.titles.get(item.task_id) ?? null,
      workvms: count,
      charts: opened.has(chartsKey('session', item.session_id)),
      stale: stale(item),
    });
    for (const child of firstOf(children, cut))
      rows.push({
        kind: 'workvm',
        key: `w ${child.workvm_id}`,
        level: level + 1,
        item: child,
        charts: opened.has(chartsKey('workvm', child.workvm_id)),
        stale: stale(child),
      });
    linkAll({ rows, cut }, count, item.vm_id, `aw ${item.session_id}`, level + 1, item.session_id);
  };
  const vm = (node: VmNode, level: number) => {
    const item = node.vm;
    const open = opened.has(sessionsKey(item.vm_id));
    const count = item.sessions_total ?? node.sessions.length;
    rows.push({
      kind: 'vm',
      key: `v ${item.vm_id}`,
      level,
      item,
      wgName: item.wg_id === null ? null : (input.workgroups.get(item.wg_id) ?? null),
      count,
      open,
      charts: opened.has(chartsKey('vm', item.vm_id)),
      stale: stale(item),
    });
    if (!open) return;
    // a VM whose sessions are not read yet says nothing: the hub's number stands in its row
    if (count === 0) rows.push({ kind: 'none', key: `ns ${item.vm_id}`, level: level + 1, of: 'vm', id: item.vm_id });
    for (const child of firstOf(node.sessions, cut)) session(child, level + 1);
    linkAll({ rows, cut }, count, item.vm_id, `as ${item.vm_id}`, level + 1);
  };
  return { rows, cut, vm, session };
}

/** The entries not assigned to a listed device or VM (`/o/:org/monitoring/unassigned`): VMs of an unlisted device,
 *  then sessions without a known VM. */
export function unassignedRows(input: TreeInput): TreeRow[] {
  const build = treeBuilder(input);
  for (const node of input.tree.vms) build.vm(node, 0);
  for (const item of input.tree.sessions) build.session(item, 0);
  return build.rows;
}

/** The rows below the open card of a device (level 1 on; at most the first ones of each level of a `cut` tree): its VMs
 *  with their open children, "No VMs" without one. */
export function deviceChildren(build: Builder, node: DeviceNode): void {
  const id = node.device.device_id;
  const count = node.device.vms_total ?? node.vms.length;
  if (count === 0) build.rows.push({ kind: 'none', key: `nv ${id}`, level: 1, of: 'device', id });
  for (const child of firstOf(node.vms, build.cut)) build.vm(child, 1);
  linkAll(build, count, null, `av ${id}`, 1);
}

export const rowKey = (row: TreeRow): string => row.key;

/** What a row names: its IDs and the names the page has for them. */
const words = (row: TreeRow): readonly (string | null)[] => {
  if (row.kind === 'vm') return [row.item.vm_id, row.wgName];
  if (row.kind === 'session') return [row.item.session_id, row.title];
  return row.kind === 'workvm' ? [row.item.workvm_id] : [];
};

/** The text a search of a list page of the tree matches, by the key of a row: that of its whole entry, so an entry (a
 *  row of the first level with the rows below it) stays together. */
export function entryTexts(rows: readonly TreeRow[]): ReadonlyMap<string, string> {
  const entries: TreeRow[][] = [];
  for (const row of rows) {
    if (row.level === rows[0]!.level) entries.push([row]);
    else entries.at(-1)!.push(row);
  }
  return new Map(
    entries.flatMap((entry) => {
      const text = entry.flatMap(words).join(' ');
      return entry.map((row) => [row.key, text] as const);
    }),
  );
}

/** Whether two builds of a row render the same: every field the same value (entities by identity). */
export function sameRow(a: TreeRow, b: TreeRow): boolean {
  const left = a as unknown as Record<string, unknown>;
  const right = b as unknown as Record<string, unknown>;
  const keys = Object.keys(left);
  return keys.length === Object.keys(right).length && keys.every((key) => left[key] === right[key]);
}

/** When the next fresh entity turns stale (unix ms, just past the hub's `stale_at`), null if none will: the tree is
 *  rebuilt then, not every second. */
export function nextStaleAt(items: Iterable<Sampled>, now: number): number | null {
  let next: number | null = null;
  for (const item of items) {
    if (item.latest === null || item.stale) continue;
    const at = Date.parse(item.latest.stale_at) + 1;
    if (at > now && (next === null || at < next)) next = at;
  }
  return next;
}
