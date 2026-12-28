// The sessions of a task page by page (03-api.md, `GET /v1/tasks/{task}/sessions`): newest first, each with its usage
// and the number of sessions it started itself, and the hub's number of all of them. The rows and counters go into the
// store (`tasks`, `usage`), where the live frames keep them current; a row older than the stored one changes nothing
// there. An answer that arrives after a sign-out writes nothing.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { isSessionRow, putSession, type SessionRow } from '../store/slices/tasks';
import { putTaskUsage } from '../store/slices/usage';
import type { TasksContext } from './pull';

/** The sessions the task's tab shows and reads, and the ones a page of the whole list has. */
export const SESSIONS_FIRST = 10;
export const SESSIONS_READ = 100;
/** The hub counts a task's sessions up to here; a higher number says "more than that". */
export const TASK_SESSIONS_COUNTED = 10_000;
/** The hub counts the sessions one session started up to here; a higher number says "more than that". */
export const STARTED_COUNTED = 100;

export interface SessionsPage {
  readonly rows: readonly SessionRow[];
  /** How many sessions each one started itself; above `STARTED_COUNTED` it says "more than" that bound. */
  readonly started: ReadonlyMap<string, number>;
  readonly next: string | null;
  /** All sessions of the task; null when there are more than the hub counts. */
  readonly total: number | null;
}

interface Listed {
  readonly session: SessionRow;
  readonly children: number;
}

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

const isListed = (value: unknown): value is Listed =>
  isRecord(value) && isSessionRow(value.session) && isCount(value.children);

/** One page of the task's sessions (older than `before`); with `parent` only the ones that session started itself. */
export async function loadTaskSessions(
  context: TasksContext,
  task: string,
  limit: number,
  before: string | null = null,
  parent: string | null = null,
): Promise<SessionsPage> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (parent !== null) params.set('parent', parent);
  if (before !== null) params.set('before', before);
  const generation = context.store.generation;
  const body = await context.client.request('GET', `/v1/tasks/${encodeURIComponent(task)}/sessions?${params}`);
  if (
    !isRecord(body) ||
    !Array.isArray(body.sessions) ||
    !body.sessions.every(isListed) ||
    !(body.next_before === null || typeof body.next_before === 'string') ||
    !isCount(body.total)
  ) {
    throw new HubError('unavailable', 200);
  }
  // a hub must not slip another task's session into the list
  const listed = body.sessions.filter((item) => item.session.task_id === task);
  if (context.store.generation === generation) {
    putTaskUsage(context.store, task, listed);
    for (const { session } of listed) putSession(context.store, session, [], context.now());
  }
  return {
    rows: listed.map((item) => item.session),
    started: new Map(listed.map((item) => [item.session.session_id, item.children])),
    next: body.next_before,
    total: body.total,
  };
}
