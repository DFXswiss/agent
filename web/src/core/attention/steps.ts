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

/** The steps read so far, and whether the hub has more. */
export interface OpenSteps {
  readonly steps: readonly OpenStep[];
  readonly more: boolean;
}

/** Steps per page (the hub's default). */
export const STEPS_PAGE = 50;

/** The first `pages` pages of the person's open steps. */
export async function loadOpenSteps(context: TasksContext, pages: number): Promise<OpenSteps> {
  const { store } = context;
  const generation = store.generation;
  const steps: OpenStep[] = [];
  let before: string | null = null;
  for (let page = 0; page < pages; page += 1) {
    const query = new URLSearchParams({ limit: String(STEPS_PAGE), ...(before !== null && { before }) });
    const answer = await context.client.request('GET', `/v1/me/open-steps?${query.toString()}`);
    const valid =
      isRecord(answer) &&
      Array.isArray(answer.items) &&
      answer.items.every(isItem) &&
      (answer.next_before === null || typeof answer.next_before === 'string');
    if (!valid) throw new HubError('unavailable', 200);
    steps.push(...(answer.items as OpenStep[]));
    before = answer.next_before as string | null;
    if (before === null) break;
  }
  if (store.generation === generation)
    putTasks(
      store,
      steps.map((step) => step.task),
    );
  return { steps, more: before !== null };
}
