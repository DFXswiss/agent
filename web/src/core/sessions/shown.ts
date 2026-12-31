// The state a session is shown with (ADR-4759, KONZEPT E-106): its row names the last state its device reported, and the
// hub's list `waits` of its task says when that is no work - its model requests are held, the platform continues its
// turn later, or its device does not answer. The list is the hub's and arrives with the task's row; nothing is derived
// from a time or from the presence of a device here.
import { isRecord } from '../registry';
import type { TasksState } from '../store/slices/tasks';

/** The states a wait of the session replaces; a start and an end keep the word of their own. */
const COVERED: readonly string[] = ['working', 'idle', 'suspended'];

/** `unknown` while the session's device is silent, `pending` while the session itself waits, else `state`. A wait of one
 *  of its operations is none of the session, and one for the GitHub quota leaves the session its own state. */
export function shownState(session: string, state: string, waits: unknown): string {
  if (!COVERED.includes(state) || !Array.isArray(waits)) return state;
  const own = waits
    .filter(isRecord)
    .filter((wait) => wait.session_id === session && wait.operation_id === null && wait.cause !== 'github_wait');
  if (own.length === 0) return state;
  return own.some((wait) => wait.cause === 'device_silent') ? 'unknown' : 'pending';
}

/** `shownState` with the waits of the session's task in the store; `task` where the store may not hold the session. */
export function selectShownState(tasks: TasksState, session: string, state: string, task?: string): string {
  const id = task ?? tasks.sessions[session]?.row.task_id;
  return shownState(session, state, id === undefined ? undefined : tasks.tasks[id]?.waits);
}
