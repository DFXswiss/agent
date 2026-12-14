// The dedicated Mac of a session (17-dedicated-mac.md section 8, ADR-325; twin of `agent_platform/mac.py`):
//
// - `parseMacState`: a `mac.state` body checked against `contracts/events/objects.json` (`body_mac_state`: every
//   field required, no other field), else null (the chat shows a neutral row);
// - `macTitleKey`: the message key of the card's title – waiting (with its place), assigned, or released with the
//   reason;
// - `macRuntimeMs`: the runtime of a dedicated Mac at `now` (`runtime_ms` once released, else since the assignment;
//   a wait that ended without a box costs nothing).
import { parseTime } from '../encoding/time';
import { type Check, count, integer, matches, nullable, oneOf, pattern, text, time } from '../chat/shape';

export const MAC_STATE_KIND = 'mac.state';
export const MAC_STATES = ['waiting', 'assigned', 'released'] as const;
export const MAC_REASONS = [
  'all_assigned',
  'erasing',
  'no_stock',
  'released',
  'idle',
  'expired',
  'session_ended',
  'task_closed',
  'credit_exhausted',
  'failed',
  'timeout',
  'moved',
] as const;

export type MacReason = (typeof MAC_REASONS)[number];

export interface MacState {
  readonly mac_id: string;
  readonly state: (typeof MAC_STATES)[number];
  // `workgroup`: a Mac of the workgroup's booking (ADR-1106), held by the event's session
  readonly scope: 'task' | 'session' | 'workgroup';
  readonly purpose: string;
  readonly box: string | null;
  readonly model: string | null;
  readonly chip: string | null;
  readonly position: number | null;
  readonly reason: MacReason | null;
  readonly until: string | null;
  readonly started_at: string;
  readonly ended_at: string | null;
  readonly runtime_ms: number;
}

const nonEmpty =
  (limit: number): Check =>
  (value) =>
    text(limit)(value) && (value as string).length > 0;

const STATE_SHAPE: Readonly<Record<keyof MacState, Check>> = {
  mac_id: pattern(/^mac-[0-9a-f]{8}$/),
  state: oneOf(...MAC_STATES),
  scope: oneOf('task', 'session', 'workgroup'),
  purpose: nonEmpty(500),
  box: nullable(pattern(/^[a-z][a-z0-9-]{0,31}$/)),
  model: nullable(nonEmpty(64)),
  chip: nullable(nonEmpty(64)),
  position: nullable(integer(1, 100000)),
  reason: nullable(oneOf(...MAC_REASONS)),
  until: nullable(time),
  started_at: time,
  ended_at: nullable(time),
  runtime_ms: count,
};

/** A `mac.state` body, or null when it does not follow the contract. */
export const parseMacState = (body: unknown): MacState | null =>
  matches(body, STATE_SHAPE) ? (body as unknown as MacState) : null;

/** The message key of the title of a `mac.state` card (area `mac`). */
export function macTitleKey(mac: MacState): string {
  if (mac.state === 'released' && mac.reason === null) return 'state.released.plain';
  return `state.${mac.state}`;
}

/** The runtime of the dedicated Mac at `now` (ms since the epoch). */
export function macRuntimeMs(mac: MacState, now: number): number {
  if (mac.state === 'released') return mac.runtime_ms;
  if (mac.state === 'waiting') return 0;
  return Math.max(0, now - parseTime(mac.started_at));
}
