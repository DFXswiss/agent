// The device failure of a task's current main session (ADR-087 sections 2, 3 and 6, KOR-58): the hub reports on every
// `session_row` `interrupted_at` (the session's device failed while it was active; the session continues there or on
// another device by itself) and `failover_of` (this session continues the session lost to a device failure, from the
// last synchronised checkpoint). Older hubs send neither field, so anything missing or malformed means "nothing to
// show". An ended session (`stopped`, `failed`) is no longer interrupted.
// With `cut` true next to `failover_of` (ADR-631 section 6 step 4, `api/objects.json#/$defs/session_row`) the session
// named there did not fail: its device was short of room, cut its turn that waited for a work VM and ended it, and this
// session repeats that turn after a move. That is reported as `cut`, so the task page shows the move (`TaskMoveNote`)
// instead of a device failure. Only the value true counts; anything else, also from older hubs, is a device failure.
import { isUuid7 } from '../encoding/ids';
import { parseTime } from '../encoding/time';
import { isRecord } from '../registry';
import type { SessionEntry } from '../store/slices/tasks';

export interface DeviceFailure {
  /** Since when the session's device is unreachable (hub clock, unix ms); null while the session is not interrupted. */
  readonly interruptedAt: number | null;
  /** The lost session this session continues; null for a session that continues none. */
  readonly failoverOf: string | null;
  /** `failoverOf` names a session whose turn was cut for a move (ADR-631), not one lost to a device failure. */
  readonly cut: boolean;
}

const ENDED: ReadonlySet<unknown> = new Set(['stopped', 'failed']);

function time(value: unknown): number | null {
  try {
    return parseTime(value);
  } catch {
    return null;
  }
}

/** The device failure a session row reports, or null when it reports none. */
export function deviceFailure(entry: SessionEntry | null | undefined): DeviceFailure | null {
  const raw: unknown = entry?.row;
  const row: Readonly<Record<string, unknown>> = isRecord(raw) ? raw : {};
  const interruptedAt = ENDED.has(row.state) ? null : time(row.interrupted_at);
  const failoverOf = isUuid7(row.failover_of) ? row.failover_of : null;
  const cut = failoverOf !== null && row.cut === true;
  return interruptedAt === null && failoverOf === null ? null : { interruptedAt, failoverOf, cut };
}
