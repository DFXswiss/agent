// What the tab "Details" of a task derives from its row and its attention record (06-web.md section 5.2b): the state of
// the task's agent in the words of the start page's tiles (the situation of the record, HOT-53) and the time of its
// last change. No runtime imports of the UI.
import { parseTime } from '../encoding/time';
import { type AttentionRow, type Situation, situationOf } from '../store/slices/attention';
import type { TaskRow } from '../store/slices/tasks';

/** The state of the task's agent: one of the start page's situations, the task is closed, or not known yet. */
export type AgentState = Situation | 'closed' | 'unknown';

/**
 * The state of the agent of `row` from its attention record (`record`, null while none is known): only a closed row
 * is "closed"; a record names one situation. A `done/closed` record of a row that is open again (reopened with the
 * status choice, before the next frame) is overtaken by the row and counts as none. Without a record, a task whose main
 * session was never started is "Not started" (the hub derives `done/unstarted` for it); any other task is not known
 * yet.
 */
export function agentState(row: TaskRow, record: AttentionRow | null): AgentState {
  if (row.state === 'closed') return 'closed';
  // a record is valid (`isAttentionRow`): only `done/closed` (and a category this release does not know) has none
  const situation = record === null ? null : situationOf(record);
  if (situation !== null) return situation;
  return row.main_session_id === null ? 'todo' : 'unknown';
}

/** The time of the task's last change: its last activity or its last state change, whichever is later. */
export function lastChange(row: TaskRow): string {
  return parseTime(row.state_at) > parseTime(row.last_activity_at) ? row.state_at : row.last_activity_at;
}
