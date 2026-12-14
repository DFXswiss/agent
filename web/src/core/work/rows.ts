// The rows of tasks that a place names by their ID alone (ADR-906 sections 2 and 10; work package WM-06): a
// notification, a toast, an audit row, a monitoring row and a session of "Who used how much" name a task whose row the
// store need not hold - the person signed in on that page, or the task is not among the loaded pages of a list. The key
// stands in the row (`task_row.key`), so such a place has the row read, as the epic badge reads an epic the store does
// not hold: `GET /v1/tasks/{task}` once per task and sign-in, through the client's one throttle (`throttled` of
// `core/attention/load.ts`, one round per window), at most `ROWS_MAX` tasks a round - the rest in the next rounds.
// A task the reader cannot read answers with a refusal: it is asked for once and stays as it was (its title or the
// fallback as before, no key, no error shown); nothing of it is stored.
import { throttled } from '../attention/load';
import type { TasksContext } from '../tasks/pull';
import { loadTask } from '../tasks/send';

/** The most rows one round reads. */
export const ROWS_MAX = 50;

/** The throttle key (no organization ID is this text). */
const KEY = 'work.rows';

interface Asked {
  readonly generation: number;
  /** Every task asked for in this sign-in (read, waiting or refused): never asked for again. */
  readonly seen: Set<string>;
  /** The tasks not read yet, in the order they were asked for. */
  readonly queue: Set<string>;
}

const asked = new WeakMap<object, Asked>();

/** Has the rows of `tasks` that the store does not hold read, once per task and sign-in (module comment). */
export function pullTaskRows(context: TasksContext, tasks: readonly string[]): void {
  const store = context.store;
  let entry = asked.get(store);
  if (entry === undefined || entry.generation !== store.generation) {
    entry = { generation: store.generation, seen: new Set(), queue: new Set() };
    asked.set(store, entry);
  }
  const rows = store.getState().tasks.tasks;
  let added = false;
  for (const task of tasks) {
    if (task === '' || entry.seen.has(task) || Object.hasOwn(rows, task)) continue;
    entry.seen.add(task);
    entry.queue.add(task);
    added = true;
  }
  if (added) schedule(context, entry);
}

function schedule(context: TasksContext, entry: Asked): void {
  throttled(context, KEY, async () => {
    // a round of an earlier sign-in reads nothing for the later one
    if (context.store.generation !== entry.generation) return;
    const round = [...entry.queue].slice(0, ROWS_MAX);
    for (const task of round) entry.queue.delete(task);
    // a row that arrived meanwhile (a list's page, a frame) needs no read
    const rows = context.store.getState().tasks.tasks;
    const wanted = round.filter((task) => !Object.hasOwn(rows, task));
    await Promise.all(wanted.map((task) => loadTask(context, task).catch(() => null)));
    if (entry.queue.size > 0) schedule(context, entry);
  });
}
