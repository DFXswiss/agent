// Loading operations (03-api.md sections 4.4 and 4.7): the task's list newest first (`GET /v1/tasks/{task}/operations`,
// paged with `next_before`), one operation with its transitions (`GET /v1/operations/{id}`), and the operation's
// encrypted events (`GET /v1/scopes/{wg}/events?ref=<operation>&kinds=operation.params,operation.result`, read by the
// event reader like every other event, never trusted unverified). `ensureOperations` loads a task's first page once per
// store generation and live-channel round (every reconnect may have lost `operation` frames; shared by the chat cards;
// a failure is forgotten so the next caller tries again). Answers that arrive after a sign-out write nothing.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { eventsBefore, NEWEST, PAGE_MAX } from '../net/pages';
import {
  isOperationRow,
  isOperationTransition,
  type OperationRow,
  putExpiredBefore,
  putOperations,
  putTransitions,
} from '../store/slices/operations';
import type { TasksContext } from '../tasks/pull';
import { OPERATION_KINDS } from './kinds';

export { OPERATION_KINDS } from './kinds';
/** The operations the chat's cards read at once for their rows (`ensureOperations`). */
export const PAGE_LIMIT = 50;
/** The operations the task's tab shows and reads, and the ones a page of the whole list has. */
export const OPERATIONS_FIRST = 10;
export const OPERATIONS_READ = 100;
/** The hub counts a task's operations up to here; a higher number says "more than that". */
export const OPERATIONS_COUNTED = 10_000;

/** One page of a task's operations as the hub answers it. */
export interface OperationsPage {
  readonly rows: readonly OperationRow[];
  /** The cursor of the next page, null at the end. */
  readonly next: string | null;
  /** All operations of the task; null when the hub names no number; above `OPERATIONS_COUNTED` it says
   *  "more than" that bound. */
  readonly total: number | null;
}

/** One page of the task's operations (older than `before`); stores its rows. */
export async function loadOperations(
  context: TasksContext,
  task: string,
  limit: number = PAGE_LIMIT,
  before: string | null = null,
): Promise<OperationsPage> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (before !== null) params.set('before', before);
  const generation = context.store.generation;
  const body = await context.client.request('GET', `/v1/tasks/${encodeURIComponent(task)}/operations?${params}`);
  if (
    !isRecord(body) ||
    !Array.isArray(body.operations) ||
    !body.operations.every(isOperationRow) ||
    !(body.next_before === null || typeof body.next_before === 'string') ||
    !(body.contents_expired_before == null || typeof body.contents_expired_before === 'string') ||
    !(body.total === undefined || (Number.isSafeInteger(body.total) && (body.total as number) >= 0))
  ) {
    throw new HubError('unavailable', 200);
  }
  // a hub must not slip another task's operation into the list
  const rows = body.operations.filter((row) => row.task_id === task);
  if (context.store.generation === generation) {
    putOperations(context.store, rows);
    putExpiredBefore(context.store, task, body.contents_expired_before ?? null);
  }
  const total = body.total as number | undefined;
  return { rows, next: body.next_before, total: total ?? null };
}

const shared = new WeakMap<object, Map<string, Promise<unknown>>>();

/** The first page of `task` once per store generation (module comment). */
export function ensureOperations(context: TasksContext, task: string): Promise<unknown> {
  const store = context.store;
  const loads = shared.get(store) ?? new Map<string, Promise<unknown>>();
  shared.set(store, loads);
  const key = `${store.generation} ${store.getState().operations.round} ${task}`;
  const known = loads.get(key);
  if (known !== undefined) return known;
  const load = loadOperations(context, task).catch((error: unknown) => {
    loads.delete(key);
    throw error;
  });
  loads.set(key, load);
  return load;
}

/** One operation with its transitions. */
export async function loadOperation(context: TasksContext, operation: string): Promise<OperationRow> {
  const generation = context.store.generation;
  const body = await context.client.request('GET', `/v1/operations/${encodeURIComponent(operation)}`);
  if (
    !isRecord(body) ||
    !isOperationRow(body.operation) ||
    body.operation.operation_id !== operation ||
    !Array.isArray(body.transitions) ||
    !body.transitions.every(isOperationTransition)
  ) {
    throw new HubError('unavailable', 200);
  }
  if (context.store.generation !== generation) return body.operation;
  putOperations(context.store, [body.operation]);
  putTransitions(context.store, operation, body.transitions);
  return body.operation;
}

/** Pulls the events of one operation (its newest page; an operation has a few) into the reader (not after a
 *  sign-out); returns the count. */
export async function pullOperationEvents(context: TasksContext, row: OperationRow): Promise<number> {
  const generation = context.store.generation;
  const query = { ref: row.operation_id, kinds: OPERATION_KINDS };
  const page = await eventsBefore(context.client, row.wg_id, query, NEWEST, PAGE_MAX);
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation !== generation) return page.events.length;
  await context.ingest(row.org_id, row.wg_id, page.events);
  return page.events.length;
}
