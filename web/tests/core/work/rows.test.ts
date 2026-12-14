// U-WEB-work-rows (ADR-906 sections 2 and 10; WM-06): the rows of tasks a place names by their ID alone are read once
// per task and sign-in, through the client's one throttle, at most `ROWS_MAX` a round; a row the store holds is never
// read, a refused read is not asked again, and a round of an earlier sign-in reads nothing for the later one.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SUMMARY_MS } from '../../../src/core/attention/load';
import { HubError } from '../../../src/core/net/signedFetch';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { pullTaskRows, ROWS_MAX } from '../../../src/core/work/rows';
import { taskRow, taskWorld, type TaskWorld } from '../tasks/world';

afterEach(() => vi.useRealTimers());

const id = (n: number) => `0190f000-0000-7000-8000-${n.toString(16).padStart(12, '0')}`;

/** The hub answers the row of every task but `refused` (a task the reader cannot read). */
function serves(t: TaskWorld, tasks: readonly string[], refused: ReadonlySet<string> = new Set()) {
  for (const task of tasks) {
    t.client.on(`GET /v1/tasks/${task}`, () => {
      if (refused.has(task)) throw new HubError('forbidden', 403);
      return { task: taskRow(t, { task_id: task }), sessions: [] };
    });
  }
}
const reads = (t: TaskWorld) => t.client.calls.filter((call) => /^\/v1\/tasks\/[^/]+$/.test(call.target)).length;

/** Lets the throttle's next window come. */
async function nextWindow(t: TaskWorld) {
  t.clock.now += SUMMARY_MS;
  await vi.advanceTimersByTimeAsync(SUMMARY_MS);
}

describe('pullTaskRows', () => {
  it('reads each missing row once, skips held rows, empty and repeated IDs, and puts the rows into the store', async () => {
    const t = await taskWorld();
    const [held, a, b] = [id(1), id(2), id(3)];
    putTasks(t.store, [taskRow(t, { task_id: held }) as TaskRow]);
    serves(t, [held, a, b]);
    pullTaskRows(t.context, [held, a, '', a, b]);
    await vi.waitFor(() => expect(Object.keys(t.store.getState().tasks.tasks).sort()).toEqual([held, a, b].sort()));
    expect(t.client.of(`GET /v1/tasks/${held}`)).toHaveLength(0);
    expect(t.client.of(`GET /v1/tasks/${a}`)).toHaveLength(1);
    // once per sign-in: asked again (also after the row went from the store), nothing is read again
    pullTaskRows(t.context, [a, b]);
    expect(reads(t)).toBe(2);
  });

  it('reads at most ROWS_MAX rows a round, the rest in the next windows, and nothing that arrived meanwhile', async () => {
    vi.useFakeTimers();
    const t = await taskWorld();
    const tasks = Array.from({ length: ROWS_MAX * 2 + 7 }, (_, n) => id(100 + n));
    serves(t, tasks);
    pullTaskRows(t.context, tasks);
    await vi.advanceTimersByTimeAsync(0);
    expect(reads(t)).toBe(ROWS_MAX);
    // a row of the second round arrives by a list's page before its round: it is not read
    putTasks(t.store, [taskRow(t, { task_id: tasks[ROWS_MAX]! }) as TaskRow]);
    await nextWindow(t);
    expect(reads(t)).toBe(ROWS_MAX * 2 - 1);
    expect(t.client.of(`GET /v1/tasks/${tasks[ROWS_MAX]!}`)).toHaveLength(0);
    await nextWindow(t);
    expect(reads(t)).toBe(ROWS_MAX * 2 + 6);
    await nextWindow(t);
    expect(reads(t)).toBe(ROWS_MAX * 2 + 6);
  });

  it('asks for a refused row once and stores nothing of it', async () => {
    vi.useFakeTimers();
    const t = await taskWorld();
    const hidden = id(7);
    serves(t, [hidden], new Set([hidden]));
    pullTaskRows(t.context, [hidden]);
    await vi.advanceTimersByTimeAsync(0);
    expect(t.client.of(`GET /v1/tasks/${hidden}`)).toHaveLength(1);
    // asked again by every render of the place, in later windows too: never read again in this sign-in
    for (let round = 0; round < 3; round += 1) {
      pullTaskRows(t.context, [hidden]);
      await nextWindow(t);
    }
    expect(t.client.of(`GET /v1/tasks/${hidden}`)).toHaveLength(1);
    expect(t.store.getState().tasks.tasks[hidden]).toBeUndefined();
  });

  it('starts again after a sign-out, and a round of the earlier sign-in reads nothing for the later one', async () => {
    vi.useFakeTimers();
    const t = await taskWorld();
    const tasks = Array.from({ length: ROWS_MAX + 1 }, (_, n) => id(300 + n));
    serves(t, tasks);
    pullTaskRows(t.context, tasks);
    await vi.advanceTimersByTimeAsync(0);
    expect(reads(t)).toBe(ROWS_MAX);
    // the sign-out: the waiting rest of the earlier sign-in is not read
    t.store.reset();
    await nextWindow(t);
    expect(reads(t)).toBe(ROWS_MAX);
    // the later sign-in asks again for a task the earlier one had read
    pullTaskRows(t.context, [tasks[0]!]);
    await nextWindow(t);
    expect(t.client.of(`GET /v1/tasks/${tasks[0]!}`)).toHaveLength(2);
  });
});
