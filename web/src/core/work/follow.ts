// The sub-tasks that follow a task to another topic (ADR-906 section 2; inventory V39): a move of a task answers once
// the task is moved, and a job of the hub gives its sub-tasks the task's topic. `GET /v1/tasks/{task}/follow` answers
// that follow - `running`, `done` or `failed` with its reason, and the task's sub-tasks: all of them and those without
// its topic (`pending`) - or null when its sub-tasks never followed a move of it. A tree lives in one workgroup, so every
// sub-task counted is one the reader reads (invariant 2). A route of work management, asked only while it is on.
// A failed follow is taken up again by `POST /v1/tasks/{task}/follow/retry` (`retryFollow`), with the right of a move
// of the task; it answers the follow in the same form.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';

/** The time between two reads while a follow runs (the hub's job takes a follow every second). */
export const FOLLOW_POLL_MS = 2000;

/** A follow of a task's sub-tasks as the hub answers it. */
export interface Follow {
  readonly state: 'running' | 'done' | 'failed';
  readonly reason: 'keys_exhausted' | 'attempts_exhausted' | null;
  readonly subtasks: number;
  readonly pending: number;
}

const STATES: readonly string[] = ['running', 'done', 'failed'];
const REASONS: readonly unknown[] = ['keys_exhausted', 'attempts_exhausted', null];

const isCount = (value: unknown): value is number => Number.isInteger(value) && (value as number) >= 0;

/** The follow in its form: the state with its reason (only a failed one has one) and the two counts. */
function isFollow(value: unknown): value is Follow {
  return (
    isRecord(value) &&
    STATES.includes(value.state as string) &&
    REASONS.includes(value.reason) &&
    (value.state === 'failed') === (value.reason !== null) &&
    isCount(value.subtasks) &&
    isCount(value.pending)
  );
}

/** The follow in an answer of the hub for `task`: `{task_id, follow}`, the follow null only where `empty` allows it. */
function followOf(body: unknown, task: string, empty: boolean): Follow | null {
  if (!isRecord(body) || body.task_id !== task || !((empty && body.follow === null) || isFollow(body.follow))) {
    throw new HubError('unavailable', 200);
  }
  const found = body.follow;
  return found === null
    ? null
    : { state: found.state, reason: found.reason, subtasks: found.subtasks, pending: found.pending };
}

/** The follow of `task` (module comment), null when its sub-tasks never followed a move of it. */
export async function readFollow(context: TasksContext, task: string): Promise<Follow | null> {
  return followOf(await context.client.request('GET', `/v1/tasks/${encodeURIComponent(task)}/follow`), task, true);
}

/** `detail.reason` of the hub's `409 conflict` for a retry of a follow that is running or done. */
export const FOLLOW_NOT_FAILED = 'follow_not_failed';

/**
 * A failed follow of `task` taken up again by the hub's job (`POST /v1/tasks/{task}/follow/retry`, the right of a move
 * of the task): the follow as the hub answers it then - running, or done at once when nothing was left to move. A
 * follow that is running or done is refused (`409 conflict`, `FOLLOW_NOT_FAILED`), a task whose sub-tasks never
 * followed it like an unknown task (`404`).
 */
export async function retryFollow(context: TasksContext, task: string): Promise<Follow> {
  const path = `/v1/tasks/${encodeURIComponent(task)}/follow/retry`;
  return followOf(await context.client.request('POST', path, { body: {} }), task, false)!;
}
