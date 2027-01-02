// What an operator should know of a device's disk, as the hub judged it (contracts/changes/STORAGE-NOTICE.md):
// `storage_notice` of the device rows of `GET /v1/platform/fleet` (`contracts/common.json#/$defs/device_storage_notice`).
// The client computes no bound and no room itself.
import { isRecord } from '../registry';
import { HOLD_REASONS, type HoldReason } from '../tasks/vmswitch';

/** One cause that holds stopped VMs: how many, and since when the oldest. */
export interface HeldReason {
  readonly reason: HoldReason;
  readonly count: number;
  readonly since: string;
}

export interface StorageNotice {
  /** The stopped VMs held for longer than the hub's bound; `bytes` null while none is measured. */
  readonly held_vms: {
    readonly count: number;
    readonly bytes: number | null;
    readonly reasons: readonly HeldReason[];
  } | null;
  /** The free space of the volume that binds and what the need that is not met takes of it: one more VM start, or the
   *  build of the next image. */
  readonly low_disk: {
    readonly need: 'start' | 'build';
    readonly free_bytes: number;
    readonly needed_bytes: number;
  } | null;
}

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

const reasonOf = (value: unknown): HeldReason | null =>
  isRecord(value) && typeof value.reason === 'string' && isCount(value.count) && typeof value.since === 'string'
    ? {
        reason: HOLD_REASONS.find((known) => known === value.reason) ?? 'unknown',
        count: value.count,
        since: value.since,
      }
    : null;

/** `reasons` with one entry per cause: the causes this client does not know stand together as `unknown`, their numbers
 *  added and the oldest `since` kept. */
const onePerCause = (reasons: readonly HeldReason[]): readonly HeldReason[] => {
  const found = new Map<HoldReason, HeldReason>();
  for (const item of reasons) {
    const known = found.get(item.reason);
    const older = known !== undefined && Date.parse(known.since) <= Date.parse(item.since);
    found.set(item.reason, {
      reason: item.reason,
      count: item.count + (known?.count ?? 0),
      since: older ? known.since : item.since,
    });
  }
  return [...found.values()];
};

/** The holds of the hub per cause (also `stand.holds` of a VM, `core/platform/vm-stand.ts`), one entry per cause. */
export const heldReasonsOf = (reasons: readonly unknown[]): readonly HeldReason[] =>
  onePerCause(reasons.map(reasonOf).filter((item) => item !== null));

const heldOf = (value: unknown): StorageNotice['held_vms'] =>
  isRecord(value) && isCount(value.count) && value.count > 0 && Array.isArray(value.reasons)
    ? {
        count: value.count,
        bytes: isCount(value.bytes) ? value.bytes : null,
        reasons: heldReasonsOf(value.reasons),
      }
    : null;

/** An answer without `need` (an older hub) names a VM start. */
const lowOf = (value: unknown): StorageNotice['low_disk'] =>
  isRecord(value) && isCount(value.free_bytes) && isCount(value.needed_bytes)
    ? {
        need: value.need === 'build' ? 'build' : 'start',
        free_bytes: value.free_bytes,
        needed_bytes: value.needed_bytes,
      }
    : null;

/** `storage_notice` of a device row; null when absent (an older hub), null or malformed: nothing is shown then. The
 *  causes this client does not know are kept as one `unknown`. */
export function storageNoticeOf(value: unknown): StorageNotice | null {
  if (!isRecord(value)) return null;
  const held = heldOf(value.held_vms);
  const low = lowOf(value.low_disk);
  return held === null && low === null ? null : { held_vms: held, low_disk: low };
}
