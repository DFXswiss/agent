// The sub-tasks that follow a task to another topic (ADR-906 section 2; inventory V39): a move of a task answers once
// the task is moved, and a job of the hub gives its sub-tasks the task's topic. `GET /v1/tasks/{task}/follow` answers
// that follow - `running`, `done` or `failed` with its reason, and the task's sub-tasks: all of them and those without
// its topic (`pending`) - or null when its sub-tasks never followed a move of it. A tree lives in one workgroup, so every
// sub-task counted is one the reader reads (invariant 2). A route of work management, asked only while it is on.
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

/** The follow of `task` (module comment), null when its sub-tasks never followed a move of it. */
export async function readFollow(context: TasksContext, task: string): Promise<Follow | null> {
  const body = await context.client.request('GET', `/v1/tasks/${encodeURIComponent(task)}/follow`);
  if (!isRecord(body) || body.task_id !== task || !(body.follow === null || isFollow(body.follow))) {
    throw new HubError('unavailable', 200);
  }
  const found = body.follow;
  return found === null
    ? null
    : { state: found.state, reason: found.reason, subtasks: found.subtasks, pending: found.pending };
}
