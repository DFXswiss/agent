// The children of a task on the task page (ADR-906 sections 2, 3 and 10; work package WM-08). The hub answers them:
// the children of a task are the task list of its workgroup with the query `parent = <task>` (a tree lives in one
// workgroup, invariant 3), ordered by the rank (`order=rank`, WM-05) and paged by its opaque cursor `next_before`,
// which names the page's last task, never a rank (the rank is hub-internal: no answer names it). Their progress is the
// hub's count in the per-reader object (`children` of `task_reader`), never a count of the rows read here, and a child
// the reader cannot read is neither listed nor counted (invariant 2).
//
// A child moves by anchor (`POST /v1/tasks/rank`, `before_task_id` or `after_task_id`): the hub places it and answers
// the moved row; the page then reads the list again and shows the hub's order. The rows of a page enter the store like
// the rows of any list (`putTasks`), with their per-reader objects (`putListReaders`). Every read here is a route or a
// parameter of work management, asked only while the hub has the switch on.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { isTaskRow, putTasks, type TaskRow } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { withRankResend } from './dnd';
import { putListReaders } from './reader';

/** The children the task page shows (calm pages C3: at most ten rows on a landing page, the rest one step away). */
export const CHILDREN_SHOWN = 10;
/** The page size of the full list (the hub's bound of a list page, `LIST_MAX`). */
export const CHILDREN_PAGE = 200;

/** The hub part of a query that selects the children of `task` (03-api.md section 4.18, `query_tree`). */
export const childrenQuery = (task: string): string =>
  JSON.stringify({ where: { field: 'parent', op: '=', value: task } });

/** One page of a list of tasks: the IDs in the hub's order and the cursor of the next page (null: the last page). */
export interface TaskPage {
  readonly ids: readonly string[];
  readonly next: string | null;
}

/** Reads one page of the task list of `wg` with the hub part of a query and an order; stores its rows and readers. */
export async function queryPage(
  context: TasksContext,
  wg: string,
  options: { readonly query: string; readonly order?: string; readonly before: string | null; readonly limit: number },
): Promise<TaskPage> {
  const generation = context.store.generation;
  const params = new URLSearchParams({ query: options.query, limit: String(options.limit) });
  if (options.order !== undefined) params.set('order', options.order);
  if (options.before !== null) params.set('before', options.before);
  const body = await context.client.request('GET', `/v1/workgroups/${encodeURIComponent(wg)}/tasks?${params}`);
  if (!isRecord(body) || !Array.isArray(body.tasks) || !body.tasks.every(isTaskRow)) {
    throw new HubError('unavailable', 200);
  }
  const rows = body.tasks as TaskRow[];
  const next = typeof body.next_before === 'string' ? body.next_before : null;
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation === generation) {
    putTasks(context.store, rows);
    putListReaders(
      context.store,
      body,
      rows.map((row) => row.task_id),
    );
  }
  return { ids: rows.map((row) => row.task_id), next };
}

/** One page of the children of the task `task` of the workgroup `wg` by rank (module comment). */
export function loadChildren(
  context: TasksContext,
  wg: string,
  task: string,
  before: string | null,
  limit: number = CHILDREN_SHOWN,
): Promise<TaskPage> {
  return queryPage(context, wg, { query: childrenQuery(task), order: 'rank', before, limit });
}

/**
 * A selector of the rows of `ids` the store holds, in that order: the same array while each of them is the same row,
 * so a part that lists them renders again only when one of its own rows changed - not with every frame or read of
 * another task (a task page with many linked tasks reads hundreds of rows). Create it once per list of IDs.
 */
export function selectRowsOf(ids: readonly string[]): (state: StoreState) => readonly TaskRow[] {
  let last: readonly TaskRow[] = [];
  return (state) => {
    const tasks = state.tasks.tasks;
    const next = ids.flatMap((id) => (tasks[id] === undefined ? [] : [tasks[id]]));
    if (next.length === last.length && next.every((row, at) => row === last[at])) return last;
    last = next;
    return next;
  };
}

/** Where a child moves: before or after another child (its anchor). */
export type Anchor = { readonly before: string } | { readonly after: string };

/** Moves `task` before or after its anchor (module comment); the store holds the hub's row once it answers. */
export async function rankTask(context: TasksContext, task: string, anchor: Anchor): Promise<void> {
  const generation = context.store.generation;
  const place = 'before' in anchor ? { before_task_id: anchor.before } : { after_task_id: anchor.after };
  // a `409 conflict` with `rank` wrote nothing: the same move goes again, a few times (`withRankResend`)
  const body = await withRankResend(() =>
    context.client.request('POST', '/v1/tasks/rank', { body: { task_ids: [task], ...place } }),
  );
  if (!isRecord(body) || !Array.isArray(body.tasks) || !body.tasks.every(isTaskRow)) {
    throw new HubError('unavailable', 200);
  }
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation === generation) putTasks(context.store, body.tasks as TaskRow[]);
}
