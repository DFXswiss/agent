// The key or handle of a task as the store holds it now (ADR-906 sections 2 and 12; work package WM-06): the read of
// `taskLabel` for code that names a task in a text rather than in a part - an announcement, a notification's sentence,
// an audit row, a monitoring row. It asks the same three things the parts ask (`ui/work/hooks.ts`): the switch, whether
// the reader can open the organization's sealed events (invariant 16), and the names the reader has opened.
import type { TaskRow } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import { selectTitle } from '../tasks/directory';
import { workManagementOn } from './features';
import { orgSealed, selectWorkNames } from './names';
import { type TaskLabel, taskLabel } from './naming';

/** The key or handle of `row` for this reader; null while work management is off. */
export const selectTaskLabel =
  (row: TaskRow) =>
  (state: StoreState): TaskLabel | null => {
    if (!workManagementOn(state)) return null;
    const names = orgSealed(row.org_id)(state) ? selectWorkNames(row.org_id)(state) : null;
    return taskLabel(row, names);
  };

/**
 * The key or handle of the task `task` before `title`, as one text: `title` alone while work management is off, while
 * the store holds no row of the task, or for a task with neither.
 */
export function keyedTitle(state: StoreState, task: string, title: string): string {
  const row = state.tasks.tasks[task];
  const label = row === undefined ? null : selectTaskLabel(row)(state);
  return label === null || label.kind === 'none' ? title : `${label.text} ${title}`;
}

/** The title of a row in words with its key before it (an announcement names the task so). */
export function taskWords(state: StoreState, row: TaskRow, untitled: string): string {
  const title = selectTitle(row.wg_id, row.task_id, row.title_event_id)(state);
  return keyedTitle(state, row.task_id, title.status === 'verified' ? title.text : untitled);
}
