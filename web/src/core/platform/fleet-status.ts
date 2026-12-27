// The one state and the one load figure of a device of the platform overview (06-web.md section 7.6; 03-api.md section
// 4.11), as the hub judges them: `status` names exactly one state of a device - offline, paused, restricted or online -
// with the reasons for it and since when, `load_use` the share of the resource that binds most on its host (CPU,
// memory or disk) with the time of its measurement, and `summary.states` counts the devices per state, so the four
// counts add up to `summary.devices`.
//
// The client computes no state, count or figure of its own (rule E-58): it reads what the hub sends and orders the
// states by the hub's precedence (`STATES`). An older hub that sends none of the fields reads as null ("not known"),
// never as a state the page made up. A malformed value reads as null as well.
import { isRecord } from '../registry';

/** The four states of a device in the hub's precedence: the first one that holds is the device's state. */
export const STATES = ['offline', 'paused', 'restricted', 'online'] as const;
export type DeviceState = (typeof STATES)[number];

/** The resources the load figure of a device can be bound by. */
export const RESOURCES = ['cpu', 'memory', 'disk'] as const;
export type Resource = (typeof RESOURCES)[number];

/** One reason of a state: its code (said in words by the page, an unknown one as "another reason") and since when it
 *  holds, null when the hub names no time. */
export interface StateReason {
  readonly code: string;
  readonly since: string | null;
}

/** The hub's `status` of a device. */
export interface DeviceStatus {
  readonly state: DeviceState;
  readonly reasons: readonly StateReason[];
}

/** The hub's `load_use` of a device: the share in percent (0-100) of the resource that binds most, which resource that
 *  is, when it was measured and whether that measurement is still current. */
export interface LoadUse {
  readonly pct: number;
  readonly binding: Resource;
  readonly measured_at: string;
  readonly fresh: boolean;
}

/** The hub's `summary.states`: the devices per state, before any cap. */
export type StateCounts = Readonly<Record<DeviceState, number>>;

const isState = (value: unknown): value is DeviceState => (STATES as readonly unknown[]).includes(value);
const isResource = (value: unknown): value is Resource => (RESOURCES as readonly unknown[]).includes(value);
const isTime = (value: unknown): value is string => typeof value === 'string' && !Number.isNaN(Date.parse(value));
const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

function reasonOf(value: unknown): StateReason | null {
  if (!isRecord(value) || typeof value.code !== 'string' || value.code === '') return null;
  return { code: value.code, since: isTime(value.since) ? value.since : null };
}

/** The hub's `status`; null when it sent none (an older hub) or a malformed one. A malformed reason is left out. */
export function statusOf(value: unknown): DeviceStatus | null {
  if (!isRecord(value) || !isState(value.state)) return null;
  const reasons = Array.isArray(value.reasons) ? value.reasons : [];
  return {
    state: value.state,
    reasons: reasons.map(reasonOf).filter((reason): reason is StateReason => reason !== null),
  };
}

/** The hub's `load_use`; null when it has no figure, sent none (an older hub) or a malformed one. */
export function loadUseOf(value: unknown): LoadUse | null {
  if (!isRecord(value) || typeof value.pct !== 'number' || !Number.isFinite(value.pct)) return null;
  if (value.pct < 0 || value.pct > 100 || !isResource(value.binding) || !isTime(value.measured_at)) return null;
  if (typeof value.fresh !== 'boolean') return null;
  return { pct: value.pct, binding: value.binding, measured_at: value.measured_at, fresh: value.fresh };
}

/** The hub's `summary.states`; null when it sent none (an older hub) or a malformed one. */
export function stateCountsOf(value: unknown): StateCounts | null {
  if (!isRecord(value) || !STATES.every((state) => isCount(value[state]))) return null;
  return {
    offline: value.offline as number,
    paused: value.paused as number,
    restricted: value.restricted as number,
    online: value.online as number,
  };
}

/** The place of a state in the hub's precedence (0: offline); a device without a state (an older hub) after all. */
export const statePlace = (status: DeviceStatus | null | undefined): number =>
  status == null ? STATES.length : STATES.indexOf(status.state);
