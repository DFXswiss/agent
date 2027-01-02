// What keeps a VM on its device and what it costs there, and the golden images of a device, as the hub serves them
// (contracts/changes/VM-STAND.md): `stand` of an agent or reserve VM and `goldens` of a device in
// `GET /v1/platform/fleet`. The client counts and judges nothing of its own.
import { type HeldReason, heldReasonsOf } from '../org/storage-notice';
import { isRecord } from '../registry';

export interface VmStand {
  readonly golden_version: string;
  /** The VM has an older golden than its device; also true for one set aside, which waits for no switch. */
  readonly outdated: boolean;
  /** Every bound session that has not ended, per state: also the suspended ones, which `sessions` of the VM leaves
   *  out because they take no place on it. */
  readonly sessions: readonly (readonly [state: string, count: number])[];
  /** Since when it is stopped; null while it is not, or when the hub does not know. */
  readonly stopped_at: string | null;
  /** The written blocks of its disk; null while none is measured. */
  readonly disk_used_bytes: number | null;
  /** What holds it on its golden, per cause, the oldest first. */
  readonly holds: readonly HeldReason[];
}

export const GOLDEN_STATES = ['building', 'ready', 'retired'] as const;
export type GoldenState = (typeof GOLDEN_STATES)[number];

export interface DeviceGolden {
  readonly version: string;
  readonly state: GoldenState;
  readonly built_at: string | null;
  readonly allocated_bytes: number | null;
  /** The first VMs cloned from it that are still on the device, by ID, and the number of all of them. */
  readonly kept_by: readonly string[];
  readonly kept_by_total: number;
  /** How many of them were set aside after a failed restart: their disk is kept for the analysis. */
  readonly set_aside_total: number;
}

export interface DeviceGoldens {
  readonly reported_at: string;
  readonly items: readonly DeviceGolden[];
}

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const isCountOrNull = (value: unknown): value is number | null => value === null || isCount(value);
const isTime = (value: unknown): value is string => typeof value === 'string' && !Number.isNaN(Date.parse(value));
const isTimeOrNull = (value: unknown): value is string | null => value === null || isTime(value);

/** `stand` of a VM; null when absent (an older hub, a work or test VM) or malformed: nothing of it is shown then. */
export function vmStandOf(value: unknown): VmStand | null {
  if (!isRecord(value) || typeof value.golden_version !== 'string' || typeof value.outdated !== 'boolean') return null;
  if (!isRecord(value.sessions) || !isTimeOrNull(value.stopped_at) || !isCountOrNull(value.disk_used_bytes))
    return null;
  const sessions = Object.entries(value.sessions);
  if (!sessions.every((entry): entry is [string, number] => isCount(entry[1])) || !Array.isArray(value.holds)) {
    return null;
  }
  return {
    golden_version: value.golden_version,
    outdated: value.outdated,
    sessions,
    stopped_at: value.stopped_at,
    disk_used_bytes: value.disk_used_bytes,
    holds: heldReasonsOf(value.holds),
  };
}

function goldenOf(value: unknown): DeviceGolden | null {
  if (!isRecord(value) || typeof value.version !== 'string' || !isTimeOrNull(value.built_at)) return null;
  const state = GOLDEN_STATES.find((known) => known === value.state);
  if (state === undefined || !isCountOrNull(value.allocated_bytes) || !isCount(value.kept_by_total)) return null;
  if (!isCount(value.set_aside_total)) return null;
  if (!Array.isArray(value.kept_by) || !value.kept_by.every((id): id is string => typeof id === 'string')) return null;
  return {
    version: value.version,
    state,
    built_at: value.built_at,
    allocated_bytes: value.allocated_bytes,
    kept_by: value.kept_by,
    kept_by_total: value.kept_by_total,
    set_aside_total: value.set_aside_total,
  };
}

/** `goldens` of a device; null when it reported none yet, from an older hub or when malformed (shown as "not known",
 *  never as none). */
export function deviceGoldensOf(value: unknown): DeviceGoldens | null {
  if (!isRecord(value) || !isTime(value.reported_at) || !Array.isArray(value.items)) return null;
  const items = value.items.map(goldenOf);
  return items.every((item) => item !== null) ? { reported_at: value.reported_at, items } : null;
}
