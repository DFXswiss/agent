// What a task row says about the task (06-web.md section 5.2b) as the hub computes it (contracts/changes/
// TASK-SESSION-FACTS.md): the time of its last change and the actions its state allows. The state of the task's
// agent is the one state of the start page (`core/attention/agent-state.ts`). No runtime imports of the UI.
import type { TaskRow } from '../store/slices/tasks';

/** The actions of a task row (`task_row.actions`). */
export type TaskAction = 'close' | 'rename_agent' | 'set_identity' | 'set_profile' | 'set_modes' | 'start_agent';

/** The time of the task's last change (`last_change_at`), null from an older hub. */
export function lastChange(row: TaskRow): string | null {
  return typeof row.last_change_at === 'string' ? row.last_change_at : null;
}

/** The hub allows `action` by the task's state; the caller adds the writer right it verified itself (zero trust). */
export function taskAction(row: TaskRow, action: TaskAction): boolean {
  return Array.isArray(row.actions) && row.actions.includes(action);
}
