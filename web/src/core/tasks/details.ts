// What the tab "Details" of a task derives from its row (06-web.md section 5.2b): the time of its last change. The
// state of the task's agent is the one state of the start page (`core/attention/agent-state.ts`). No runtime imports
// of the UI.
import { parseTime } from '../encoding/time';
import type { TaskRow } from '../store/slices/tasks';

/** The time of the task's last change: its last activity or its last state change, whichever is later. */
export function lastChange(row: TaskRow): string {
  return parseTime(row.state_at) > parseTime(row.last_activity_at) ? row.state_at : row.last_activity_at;
}
