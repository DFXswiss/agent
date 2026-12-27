// The newest sessions of a task (03-api.md section 4.6, `GET /v1/tasks/{task}/sessions`, newest first): the first
// `limit` rows for a preview, with the hub's number of all of them. The rows enter the `tasks` slice like every session
// row; the answer names their IDs. The hub counts up to one more than `SESSIONS_COUNTED`, which means "more than" that.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { isSessionRow, putSession, type SessionRow } from '../store/slices/tasks';
import type { TasksContext } from '../tasks/pull';

/** The most sessions the hub counts exactly (one less than `agent_hub.sessions.of_task.TOTAL_MAX`). */
export const SESSIONS_COUNTED = 10_000;

export interface NewestSessions {
  readonly ids: readonly string[];
  /** The number of the task's sessions; above `SESSIONS_COUNTED` it says "more than" that bound. */
  readonly total: number;
  readonly more: boolean;
}

export async function loadNewestSessions(context: TasksContext, task: string, limit: number): Promise<NewestSessions> {
  const { store } = context;
  const generation = store.generation;
  const query = new URLSearchParams({ limit: String(limit) }).toString();
  const body = await context.client.request('GET', `/v1/tasks/${encodeURIComponent(task)}/sessions?${query}`);
  if (!isRecord(body) || !Array.isArray(body.sessions)) throw new HubError('unavailable', 200);
  const { total, next_before: next } = body;
  if (!Number.isSafeInteger(total) || (total as number) < 0) throw new HubError('unavailable', 200);
  if (next !== null && typeof next !== 'string') throw new HubError('unavailable', 200);
  const rows = body.sessions.map((item: unknown) => (isRecord(item) ? item.session : null));
  // a row of another form or of another task fails the read: a hub must not slip it in
  if (!rows.every((row): row is SessionRow => isSessionRow(row) && row.task_id === task)) {
    throw new HubError('unavailable', 200);
  }
  // an answer after a sign-out writes nothing into the next user's store
  if (store.generation === generation) for (const row of rows) putSession(store, row, [], context.now());
  return {
    ids: rows.map((row) => row.session_id),
    total: total as number,
    more: next !== null,
  };
}
