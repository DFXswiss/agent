// The open steps of the signed-in person (ADR-2911, contracts/changes/OPEN-STEPS.md): what only a person can do, as the
// tasks that wait for them by name until they are closed (`needs_decision/assigned`), across every organization and in
// the hub's order - the most urgent first, within an urgency the longest waiting (`GET /v1/me/open-steps`, the twin of
// `agent_hub.attention.steps`). The client orders and counts nothing itself. The task rows enter the `tasks` slice like
// the rows of every task list, so their titles are read there. An answer of another form fails the read.
import { isRecord } from '../registry';
import { HubError } from '../net/signedFetch';
import { type AttentionRow } from '../store/slices/attention';
import { putTasks, type TaskRow } from '../store/slices/tasks';
import type { TasksContext } from '../tasks/pull';
import { isItem } from './load';

/** One open step: the task that waits and its attention record. */
export interface OpenStep {
  readonly task: TaskRow;
  readonly attention: AttentionRow;
}

/** The steps read so far, the cursor of the hub's next page (null: these are all), and the hub's number of all. */
export interface OpenSteps {
  readonly steps: readonly OpenStep[];
  readonly before: string | null;
  readonly total: number;
}

/** Steps per page of the full list (the hub's default). */
export const STEPS_PAGE = 50;

/** The page of `limit` steps after `known` (none: the first one), joined to it; its tasks enter the store. A step that
 *  moved behind the cursor meanwhile stands once, at its new place. */
export async function loadStepsAfter(
  context: TasksContext,
  known: OpenSteps | null,
  limit = STEPS_PAGE,
): Promise<OpenSteps> {
  const { store } = context;
  const generation = store.generation;
  const before = known?.before ?? null;
  const query = new URLSearchParams({ limit: String(limit), ...(before !== null && { before }) });
  const answer = await context.client.request('GET', `/v1/me/open-steps?${query.toString()}`);
  const valid =
    isRecord(answer) &&
    Array.isArray(answer.items) &&
    answer.items.every(isItem) &&
    (answer.next_before === null || typeof answer.next_before === 'string') &&
    typeof answer.total === 'number';
  if (!valid) throw new HubError('unavailable', 200);
  const items = answer.items as OpenStep[];
  const tasks = items.map((step) => step.task);
  if (store.generation === generation) putTasks(store, tasks);
  const read = new Set(tasks.map((task) => task.task_id));
  return {
    steps: [...(known?.steps ?? []).filter((step) => !read.has(step.task.task_id)), ...items],
    before: answer.next_before as string | null,
    total: answer.total as number,
  };
}

/** The first `pages` pages of the person's open steps, `limit` steps each. */
export async function loadOpenSteps(context: TasksContext, pages: number, limit = STEPS_PAGE): Promise<OpenSteps> {
  let found = await loadStepsAfter(context, null, limit);
  for (let page = 1; page < pages && found.before !== null; page += 1)
    found = await loadStepsAfter(context, found, limit);
  return found;
}
