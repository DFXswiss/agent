// The open main agents of one person (06-web.md section 4.0a, ADR-095 section 5; 03-api.md section 4.6):
//
// - `loadMainAgents`: `GET /v1/orgs/{org}/main-agents?owner=…&limit=…` (ten for the preview in the person's row, a page
//   of the person's own list), then `before` = the previous page's `next_before`. After a reconnect the person's own
//   list reads every page it holds again (`held`) and replaces it at once, so the reader keeps the place; the preview
//   reads its ten rows again and no more (`first`), also where the person's own list left more in the store. Of two
//   reads that start the list over, the later one counts; a further page and a failure that were asked for before the
//   list started over belong to the old list and are dropped. The task rows enter the `tasks` slice like the rows of a
//   task list (a hub must not slip another org's task or another person's task into the list), the attention records
//   the slice `mainAgents`;
// - the order the view shows: newest activity first, closed ones left out (a `task` frame may close one while the list
//   is open; `selectAgentIds`);
// - the attention record of an agent (`selectAgentAttention`): the newer of the situation view's record (live
//   `attention` frames) and the one the page brought.
// Failures are recorded in the list, never thrown; a list that starts over, or has no further page, is left alone, and
// while a further page loads only a read that starts the list over is asked for.
import { nextRead } from '../lists/reads';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { type AttentionRow, attentionRow, staleRow } from '../store/slices/attention';
import { isTaskRow, newestFirst, putTasks, type TaskRow, type TasksState } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { sendErrorCode } from '../tasks/send';
import { agentList, agentsFailed, agentsLoading, agentsPage } from './state';

/** What a quiet read after a reconnect asks for again: the first page alone, or every page the list holds. */
export type Refresh = 'first' | 'held';

/** The request target of a page of one person's main agents. */
export function agentsTarget(org: string, owner: string, before: string | null, limit: number): string {
  const params = new URLSearchParams({ owner });
  if (before !== null) params.set('before', before);
  params.set('limit', String(limit));
  return `/v1/orgs/${encodeURIComponent(org)}/main-agents?${params.toString()}`;
}

interface Item {
  readonly task: TaskRow;
  readonly attention: AttentionRow | null;
}

/** An agent of the page, null for a malformed one; words of a newer hub are taken (`attentionRow`). */
function itemOf(value: unknown): Item | null {
  if (!isRecord(value) || !isTaskRow(value.task)) return null;
  if (value.attention === null) return { task: value.task, attention: null };
  const attention = attentionRow(value.attention);
  return attention?.task_id === value.task.task_id ? { task: value.task, attention } : null;
}

interface Page {
  readonly items: readonly Item[];
  readonly next: string | null;
}

/** One page of the main agents of `owner` behind `before`; `unavailable` for a malformed answer. */
async function readPage(
  context: TasksContext,
  org: string,
  owner: string,
  before: string | null,
  limit: number,
): Promise<Page> {
  const body = await context.client.request('GET', agentsTarget(org, owner, before, limit));
  const valid =
    isRecord(body) && Array.isArray(body.items) && (body.next_before === null || typeof body.next_before === 'string');
  if (!valid) throw new HubError('unavailable', 200);
  const items = (body.items as unknown[]).map(itemOf);
  if (items.includes(null)) throw new HubError('unavailable', 200);
  return {
    items: (items as Item[]).filter((item) => item.task.org_id === org && item.task.owner_id === owner),
    next: body.next_before as string | null,
  };
}

/**
 * Loads the first page (`further` false) or the next page of the main agents of `owner`, `limit` per page, or with
 * `refresh` what the list holds again; returns the number of agents the read brought. After a failed first read the
 * first page is read instead of the next one, as in `loadPeople`.
 */
export async function loadMainAgents(
  context: TasksContext,
  org: string,
  owner: string,
  limit: number,
  further = false,
  refresh: Refresh | null = null,
): Promise<number> {
  const { store } = context;
  const held = () => agentList(store.getState().mainAgents, org, owner);
  const list = held();
  const more = further && !list.stale;
  // as in `loadPeople`
  const busy = list.status === 'loading' && (further || list.stale);
  if (refresh === null && (busy || (more && list.nextBefore === null))) return 0;
  const generation = store.generation;
  const read = more ? list.read : nextRead();
  const outdated = () => store.generation !== generation || (more ? held().read !== read : held().read > read);
  if (refresh === null) agentsLoading(store, org, owner, more ? null : read);
  try {
    let { items, next } = await readPage(context, org, owner, more ? list.nextBefore : null, limit);
    for (
      let pages = 1;
      refresh === 'held' && next !== null && !outdated() && pages * limit < held().ids.length;
      pages += 1
    ) {
      const page = await readPage(context, org, owner, next, limit);
      items = [...items, ...page.items];
      next = page.next;
    }
    if (outdated()) return 0;
    putTasks(
      store,
      items.map((item) => item.task),
    );
    agentsPage(store, {
      org,
      owner,
      ids: items.map((item) => item.task.task_id),
      attention: items.flatMap((item) => (item.attention === null ? [] : [item.attention])),
      nextBefore: next,
      first: !more,
      read,
    });
    return items.length;
  } catch (error) {
    if (refresh === null && !outdated()) agentsFailed(store, org, owner, sendErrorCode(error));
    return 0;
  }
}

const NO_IDS: readonly string[] = [];

/** A selector of the open main agents of `owner` in `org`, newest activity first (the same array while unchanged). */
export function selectAgentIds(org: string, owner: string): (state: StoreState) => readonly string[] {
  let last: { ids: readonly string[]; tasks: TasksState['tasks']; shown: readonly string[] } | null = null;
  return (state) => {
    const { ids } = agentList(state.mainAgents, org, owner);
    const tasks = state.tasks.tasks;
    if (last !== null && last.ids === ids && last.tasks === tasks) return last.shown;
    const open = ids.filter((id) => tasks[id] !== undefined && tasks[id].state !== 'closed');
    const sorted = newestFirst(tasks, open);
    const shown = last !== null && sorted.join(' ') === last.shown.join(' ') ? last.shown : sorted;
    last = { ids, tasks, shown: shown.length === 0 ? NO_IDS : shown };
    return last.shown;
  };
}

/** The newer of the situation view's attention record of `task` and the one its page of main agents brought. */
export const selectAgentAttention =
  (task: string) =>
  (state: StoreState): AttentionRow | null => {
    const live = state.attention.rows[task];
    const paged = state.mainAgents.attention[task];
    if (live === undefined) return paged ?? null;
    return paged !== undefined && staleRow(paged, live) ? paged : live;
  };
