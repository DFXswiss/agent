// The device failure of a task's current main session (ADR-087 sections 2, 3 and 6, KOR-58): the hub reports on every
// `session_row` `interrupted_at` (the session's device failed while it was active; the session continues there or on
// another device by itself) and `failover_of` (this session continues the session lost to a device failure, from the
// last synchronised checkpoint). Older hubs send neither field, so anything missing or malformed means "nothing to
// show". An ended session is no longer interrupted: the hub sends its `interrupted_at` null
// (contracts/changes/TASK-SESSION-FACTS.md).
// With `cut` true next to `failover_of` (ADR-631 section 6 step 4, `api/objects.json#/$defs/session_row`) the session
// named there did not fail: its device was short of room, cut its turn that waited for a work VM and ended it, and this
// session repeats that turn after a move. That is reported as `cut`, so the task page shows the move (`TaskMoveNote`)
// instead of a device failure. Only the value true counts; anything else, also from older hubs, is a device failure.
// With `model_outdated` true next to `failover_of` (ADR-641 section 2 as amended, contracts/changes/
// TASK-MODEL-PLACEMENT.md) the session named there did not fail either: it waited to start on a device that does not
// run the task's chosen model when the model was chosen, the hub ended it, and this session continues on a device that
// runs the model. Only the value true counts, as for `cut`.
// With `runner_not_updated` true next to `failover_of` (contracts/changes/RUNNER-NOT-UPDATED.md) the session named
// there did not fail either: it rested on an online device whose runner stayed below the minimum version after a
// release, the hub ended it, and this session continues on an updated device. Only the value true counts, as for `cut`.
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
  /** `failoverOf` names a session ended on a device that does not run the task's chosen model, no device failure. */
  readonly modelOutdated: boolean;
  /** `failoverOf` names a resting session moved off a device below the minimum runner version, no device failure. */
  readonly runnerNotUpdated: boolean;
}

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
  const interruptedAt = time(row.interrupted_at);
  const failoverOf = isUuid7(row.failover_of) ? row.failover_of : null;
  const cut = failoverOf !== null && row.cut === true;
  const modelOutdated = failoverOf !== null && row.model_outdated === true;
  const runnerNotUpdated = failoverOf !== null && row.runner_not_updated === true;
  return interruptedAt === null && failoverOf === null
    ? null
    : { interruptedAt, failoverOf, cut, modelOutdated, runnerNotUpdated };
}
