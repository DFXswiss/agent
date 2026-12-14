// The re-read of stale per-reader objects (ADR-906 section 11; work package WM-06; `core/work/reader.ts`). A `task`
// frame marks the reader of the task and of its parent stale; a part that shows a stale reader - or a task whose reader
// no answer brought yet, a task that came by a frame alone - asks for it again (`refreshReaders`). The reads run through the client's one throttle (`throttled` of `core/attention/load.ts`,
// `SUMMARY_MS`): at most one round per window, and a round reads `GET /v1/tasks/{task}` for the stale readers a part
// asked for, at most `REFRESH_MAX` of them, so its cost is bounded by what the page shows, not by the number of frames.
// A failed read leaves the reader stale: the part keeps showing "loading" and asks again at its next render.
import { throttled } from '../attention/load';
import type { TasksContext } from '../tasks/pull';
import { loadTask } from '../tasks/send';

/** The most readers one round reads again. */
export const REFRESH_MAX = 50;

/** The throttle key (no organization ID is this text). */
const KEY = 'work.readers';

const wanted = new WeakMap<object, Set<string>>();

/** Asks for the readers of `tasks` again once they are stale (module comment). */
export function refreshReaders(context: TasksContext, tasks: readonly string[]): void {
  const asked = wanted.get(context.store) ?? new Set<string>();
  wanted.set(context.store, asked);
  for (const task of tasks) asked.add(task);
  throttled(context, KEY, async () => {
    const { stale, byTask } = context.store.getState().readers;
    const wanting = (task: string) => Object.hasOwn(stale, task) || !Object.hasOwn(byTask, task);
    const round = [...asked].filter(wanting).slice(0, REFRESH_MAX);
    for (const task of round) asked.delete(task);
    // the tasks answered meanwhile need no read; the rest of a large round waits for the next one
    for (const task of [...asked]) if (!wanting(task)) asked.delete(task);
    await Promise.all(round.map((task) => loadTask(context, task).catch(() => null)));
    // the rest of a large round in the next window
    if (asked.size > 0) refreshReaders(context, []);
  });
}
