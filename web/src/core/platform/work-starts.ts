// The central work starts that wait for a device (WORK-DISK, `GET /v1/platform/fleet`, each device's `work_starts`;
// 08-monitoring.md section 4.3): the tickets of the hub's admission that have no grant yet, counted once for the
// device that asked, with the age of the oldest and how many wait for each reason. They are scheduling, not a value
// of the host (08-monitoring.md section 1.2): the platform overview shows them in a section of their own, never in a
// device's notice, badge, bars, state, order or filter, and never added to the device's own queue
// (`capacity.vms_queued`), which the runner reports and the hub never counts them into.
//
// A hub before WORK-DISK sends no `work_starts`: the client reads that as "not reported", never as zero waits. The
// hub's `null` is "none waits". The client counts nothing of its own beyond summing the hub's per-device counts, which
// the hub counts once each, and judges nothing (no threshold, no tone).
import { isRecord } from '../registry';
import { count } from '../org/capacity';

/** The reasons of the hub (`agent_hub.capacity.starts`), in the order they are named on the page. */
export const WORK_START_REASONS = ['disk', 'busy', 'turn', 'moving', 'refused', 'new'] as const;
export type WorkStartReason = (typeof WORK_START_REASONS)[number];

/** One reason with how many starts wait for it; `other` sums the reasons this client does not know yet. */
export interface WorkStartReasonCount {
  readonly reason: WorkStartReason | 'other';
  readonly count: number;
}

/** The central work starts that wait for one device now, as the hub sent them. */
export interface WorkStarts {
  readonly waiting: number;
  /** When the oldest of them was asked first (the hub's time). */
  readonly oldest_since: string;
  /** Its age in seconds by the hub's clock at the read. */
  readonly oldest_seconds: number;
  /** The reasons that hold any start, the most first, then in the order of `WORK_START_REASONS`; `other` last. */
  readonly reasons: readonly WorkStartReasonCount[];
}

/**
 * What the hub said of a device's central work starts: the waits, `none` (the hub's `null`, or a report of zero
 * waits), or `null` - not reported (a hub before WORK-DISK sends no field) or not of the known form. `null` is never
 * shown as zero.
 */
export type WorkStartsState = WorkStarts | 'none' | null;

const isTime = (value: unknown): value is string => typeof value === 'string' && !Number.isNaN(Date.parse(value));

function reasonsOf(value: unknown): WorkStartReasonCount[] | null {
  if (!isRecord(value)) return null;
  const known: WorkStartReasonCount[] = [];
  let other = 0;
  for (const [reason, value_] of Object.entries(value)) {
    if (!count(value_)) return null;
    if (value_ === 0) continue;
    if ((WORK_START_REASONS as readonly string[]).includes(reason)) {
      known.push({ reason: reason as WorkStartReason, count: value_ });
    } else {
      other += value_;
    }
  }
  const rank = (reason: WorkStartReason | 'other') => (WORK_START_REASONS as readonly string[]).indexOf(reason);
  known.sort((a, b) => b.count - a.count || rank(a.reason) - rank(b.reason));
  return other > 0 ? [...known, { reason: 'other', count: other }] : known;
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
  readonly local: number | null;
}

/** The section's view of the listed devices. */
export interface WorkStartsView<D> {
  /** The listed devices whose report the hub sent (`none` or waits). */
  readonly reported: number;
  /** The listed devices without it (an older hub, or a malformed one). */
  readonly unreported: number;
  /** The sum of the hub's per-device counts (each start counted once, for the device that asked); null while no
   *  listed device reported any. */
  readonly waiting: number | null;
  /** The oldest wait in seconds among the devices, null without any wait. */
  readonly oldestSeconds: number | null;
  /** The devices with central waits, the oldest wait first. */
  readonly devices: readonly DeviceWorkStarts<D>[];
}

/** The view of the section over the listed devices (`starts` and `capacity` of each). */
export function workStartsView<
  D extends { readonly work_starts: WorkStartsState; readonly capacity: { readonly vms_queued?: unknown } },
>(devices: readonly D[]): WorkStartsView<D> {
  const reported = devices.filter((device) => device.work_starts !== null);
  const waits: DeviceWorkStarts<D>[] = [];
  for (const device of reported) {
    const starts = device.work_starts;
    if (starts === null || starts === 'none') continue;
    waits.push({ device, starts, local: localQueued(device.capacity) });
  }
  waits.sort((a, b) => b.starts.oldest_seconds - a.starts.oldest_seconds);
  return {
    reported: reported.length,
    unreported: devices.length - reported.length,
    waiting: reported.length === 0 ? null : waits.reduce((sum, item) => sum + item.starts.waiting, 0),
    oldestSeconds: waits.length === 0 ? null : waits[0]!.starts.oldest_seconds,
    devices: waits,
  };
}
