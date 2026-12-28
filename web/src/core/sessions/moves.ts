// The move of a task off a device that was short of room (ADR-631 section 9): at the end of a main session a move
// released, the hub writes the audit row `task.moved` with the source and the target device, the reason
// (`device_short`) and whether a cut turn is repeated there (`cut`, section 6) – metadata only
// (`contracts/audit/task.moved.json`); the row's session is the released one, also when its end created no next
// session (the target is then the stored one). Never for the source device, and none without a stored target when no
// next session is created (03-api.md section 4.6.3, ADR-631 addendum item 4). The task page shows the newest move as a
// note ("Moved to <device> because <device> had no room") while that released session is the task's current main
// session, the session the current main session continues after a cut (`failover_of`), or the main session right
// before it while the current one runs on the row's target (`movedHere`). The rows come from the organization's audit
// filtered by the action and the task (`GET /v1/orgs/{org}/audit`); a row whose detail does not have the contract's
// form is left out.
import { type AuditRow, auditTarget, isUuid, NO_FILTERS, parseAuditPage } from '../monitoring/audit';
import { HubError } from '../net/signedFetch';
import type { RequestsContext } from '../requests/client';
import type { TasksState } from '../store/slices/tasks';
import { sessionTree } from './tree';

export const MOVE_ACTION = 'task.moved';
/** The reasons of a move (`common.json#/$defs/move_reason`). */
export const MOVE_REASONS: readonly string[] = ['device_short'];

export interface TaskMove {
  /** The released session: the main session the move took off `fromDevice` (the row's session). */
  readonly sessionId: string | null;
  readonly fromDevice: string;
  readonly toDevice: string;
  /** One of `MOVE_REASONS`. */
  readonly reason: string;
  /** A turn was cut on `fromDevice` and is repeated on `toDevice`. */
  readonly cut: boolean;
}

const device = (value: unknown): value is string => typeof value === 'string' && isUuid(value);

/** The move of an audit row, or null when the row is not one or its detail is malformed. */
export function taskMove(row: AuditRow): TaskMove | null {
  const { detail } = row;
  if (row.action !== MOVE_ACTION || !device(detail.from_device) || !device(detail.to_device)) return null;
  if (!MOVE_REASONS.includes(detail.reason as string) || typeof detail.cut !== 'boolean') return null;
  return {
    sessionId: row.session_id,
    fromDevice: detail.from_device,
    toDevice: detail.to_device,
    reason: detail.reason as string,
    cut: detail.cut,
  };
}

/** The main session of `task` created right before `main` (`sessionTree` order), null when the store holds none. */
export function previousMain(sessions: TasksState['sessions'], task: string, main: string | null): string | null {
  if (main === null) return null;
  const mains = sessionTree(sessions, task).map((node) => node.entry.row.session_id);
  const at = mains.indexOf(main);
  return at > 0 ? mains[at - 1]! : null;
}

/** Whether the move belongs to the task's current main session `main` on `mainDevice`: the row names the released
 *  session, which is `main` itself while its end created no next session, or the session `main` continues after a cut
 *  (`failoverOf`), or the main session right before it (`previous`) - then only while `main` runs on the row's target:
 *  a follow-up after an end without a next session prefers the stored target only for a while, and the scheduler may
 *  place it elsewhere, even back on the source device. */
export function movedHere(
  move: TaskMove,
  main: string | null,
  previous: string | null,
  failoverOf: string | null,
  mainDevice: string | null,
): boolean {
  const released = move.sessionId;
  if (released === null || main === null) return false;
  if (released === main || released === failoverOf) return true;
  return released === previous && mainDevice === move.toDevice;
}

/** The task's newest move, null when it has none. A page may hold no move and still name the next one
 *  (`GET /v1/orgs/{org}/audit`): it reads on until a move is found or the hub names no further page; a cursor that
 *  repeats is `unavailable` (a hub cannot keep the browser looping). */
export async function loadTaskMove(context: RequestsContext, org: string, task: string): Promise<TaskMove | null> {
  const seen = new Set<string>();
  let before: string | null = null;
  for (;;) {
    const target = auditTarget(org, { ...NO_FILTERS, action: MOVE_ACTION, task }, before);
    const page = parseAuditPage(await context.client.request('GET', target));
    const move = page.rows.map(taskMove).find((found) => found !== null);
    if (move !== undefined) return move;
    if (page.next === null) return null;
    if (seen.has(page.next)) throw new HubError('unavailable', 200);
    seen.add(page.next);
    before = page.next;
  }
}
