// The central work starts that wait for a device (WORK-DISK, `GET /v1/platform/fleet`, each device's `work_starts`;
// 08-monitoring.md section 4.3): the tickets of the hub's admission that have no grant yet, counted once for the
// device that asked, with the age of the oldest and how many wait for each reason. They are scheduling, not a value
// of the host (08-monitoring.md section 1.2): the platform overview shows them in a section of their own, never in a
// device's notice, badge, bars, state, order or filter, and never added to the device's own queue
// (`capacity.vms_queued`), which the runner reports and the hub never counts them into.
//
// A hub before WORK-DISK sends no `work_starts`: the client reads that as "not reported", never as zero waits. The
// hub's `null` is "none waits". Every figure shown is the hub's own (CONTRIBUTING, "The frontend shows what the
// database holds"): the client makes up no sum, total or oldest over devices or reasons - it only counts the rows the
// hub sent - and judges nothing (no threshold, no tone).
import { isRecord } from '../registry';
import { count } from '../org/capacity';

/** The reasons of the hub (`agent_hub.capacity.starts`), in the order they are named on the page. */
export const WORK_START_REASONS = ['disk', 'busy', 'turn', 'moving', 'refused', 'ineligible', 'new'] as const;
export type WorkStartReason = (typeof WORK_START_REASONS)[number];

/** One reason of the hub with how many starts wait for it. A reason this client does not know yet is `other`, with
 *  the hub's own word in `code`; each keeps its own count, never added to another. */
export interface WorkStartReasonCount {
  readonly reason: WorkStartReason | 'other';
  readonly code: string;
  readonly count: number;
}

/** The central work starts that wait for one device now, as the hub sent them. */
export interface WorkStarts {
  readonly waiting: number;
  /** When the oldest of them was asked first (the hub's time). */
  readonly oldest_since: string;
  /** Its age in seconds by the hub's clock at the read. */
  readonly oldest_seconds: number;
  /** The reasons that hold any start, the most first, then the known ones in the order of `WORK_START_REASONS`, then
   *  the unknown ones by their word. */
  readonly reasons: readonly WorkStartReasonCount[];
}

/**
 * What the hub said of a device's central work starts: the waits, `none` (the hub's `null`, or a report of zero
 * waits), or `null` - not reported (a hub before WORK-DISK sends no field) or not of the known form. `null` is never
 * shown as zero.
 */
export type WorkStartsState = WorkStarts | 'none' | null;

const isTime = (value: unknown): value is string => typeof value === 'string' && !Number.isNaN(Date.parse(value));

const KNOWN: readonly string[] = WORK_START_REASONS;
const rank = (item: WorkStartReasonCount): number =>
  item.reason === 'other' ? KNOWN.length : KNOWN.indexOf(item.reason);

function reasonsOf(value: unknown): WorkStartReasonCount[] | null {
  if (!isRecord(value)) return null;
  const reasons: WorkStartReasonCount[] = [];
  for (const [code, amount] of Object.entries(value)) {
    if (!count(amount)) return null;
    if (amount === 0) continue;
    reasons.push({ reason: KNOWN.includes(code) ? (code as WorkStartReason) : 'other', code, count: amount });
  }
  return reasons.sort((a, b) => b.count - a.count || rank(a) - rank(b) || a.code.localeCompare(b.code, 'en'));
}

/** The hub's `work_starts` of one device (`WorkStartsState`). */
export function parseWorkStarts(value: unknown): WorkStartsState {
  if (value === null) return 'none';
  if (!isRecord(value) || !count(value.waiting) || !isTime(value.oldest_since) || !count(value.oldest_seconds)) {
    return null;
  }
  const reasons = reasonsOf(value.reasons);
  if (reasons === null) return null;
  if (value.waiting === 0) return 'none';
  return {
    waiting: value.waiting,
    oldest_since: value.oldest_since,
    oldest_seconds: value.oldest_seconds,
    reasons,
  };
}

/** The device's own queue as its runner reports it (`capacity.vms_queued`), null where it reports none. */
export const localQueued = (capacity: { readonly vms_queued?: unknown }): number | null =>
  count(capacity.vms_queued) ? capacity.vms_queued : null;

/** A device with what the section shows of it. */
export interface DeviceWorkStarts<D> {
  readonly device: D;
  readonly starts: WorkStarts;
  /** The device's own queue (`localQueued`), apart from the central waits. */
  readonly ownQueue: number | null;
}

/** What the section shows of the listed devices: rows and counts of rows, no figure of its own. */
export interface WorkStartsView<D> {
  /** The listed devices whose report the hub sent (`none` or waits). */
  readonly reported: number;
  /** The listed devices without it (an older hub, or a malformed one). */
  readonly unreported: number;
  /** The devices with central waits, the oldest wait first (the hub's `oldest_seconds` of each). */
  readonly devices: readonly DeviceWorkStarts<D>[];
}

/** The rows of the section over the listed devices (`work_starts` and `capacity` of each). */
export function workStartsView<
  D extends { readonly work_starts: WorkStartsState; readonly capacity: { readonly vms_queued?: unknown } },
>(devices: readonly D[]): WorkStartsView<D> {
  const waits: DeviceWorkStarts<D>[] = [];
  let reported = 0;
  for (const device of devices) {
    const starts = device.work_starts;
    if (starts === null) continue;
    reported += 1;
    if (starts !== 'none') waits.push({ device, starts, ownQueue: localQueued(device.capacity) });
  }
  waits.sort((a, b) => b.starts.oldest_seconds - a.starts.oldest_seconds);
  return { reported, unreported: devices.length - reported, devices: waits };
}
