// The read of the person's open steps (ADR-2911, `core/attention/steps.ts`): the hub's pages in the hub's order, the
// task rows in the store, whether the hub has more and its number of all steps, and a failed read for an answer of
// another form.
import { describe, expect, it } from 'vitest';
import { loadOpenSteps, loadStepsAfter, STEPS_PAGE } from '../../../src/core/attention/steps';
import { HubError } from '../../../src/core/net/signedFetch';
import { taskRow, type TaskWorld, taskWorld } from '../tasks/world';
import { record } from './rows';

const id = (index: number) => `0190f000-0000-7000-8000-${index.toString(16).padStart(12, '0')}`;

const step = (t: TaskWorld, index: number) => ({
  task: taskRow(t, { task_id: id(index), main_session_id: null }),
  attention: record(id(index), { reason: 'assigned' }),
});

const ROUTE = 'GET /v1/me/open-steps';

/** A hub with one step per page; the cursor is the number of the next page. */
function paged(t: TaskWorld, pages: number): void {
  t.client.on(ROUTE, (_body, target) => {
    const page = Number(new URLSearchParams(target.split('?')[1]).get('before') ?? '1');
    return { items: [step(t, page)], next_before: page < pages ? String(page + 1) : null, total: pages };
  });
}

describe('loadOpenSteps', () => {
  it('reads the first page in the order of the hub and puts its tasks into the store', async () => {
    const t = await taskWorld();
    const items = [step(t, 3), step(t, 1), step(t, 2)];
    t.client.on(ROUTE, () => ({ items, next_before: null, total: 3 }));
    const found = await loadOpenSteps(t.context, 1);
    expect(found.steps.map((one) => one.task.task_id)).toEqual([id(3), id(1), id(2)]);
    expect([found.before, found.total]).toEqual([null, 3]);
    expect(t.client.calls.map((call) => call.target)).toEqual([`/v1/me/open-steps?limit=${STEPS_PAGE}`]);
    expect(t.store.getState().tasks.tasks[id(1)]).toBeDefined();
  });

  it('follows the cursor for as many pages as asked for, and stops at the last one', async () => {
    const t = await taskWorld();
    paged(t, 3);
    const two = await loadOpenSteps(t.context, 2, 1);
    expect(two.steps).toHaveLength(2);
    expect([two.before, two.total]).toEqual(['3', 3]);
    expect(t.client.of(ROUTE).at(-1)!.target).toBe('/v1/me/open-steps?limit=1&before=2');
    const all = await loadOpenSteps(t.context, 9);
    expect(all.steps).toHaveLength(3);
    expect(all.before).toBeNull();
  });

  it('reads the page after the known steps alone and keeps a step that moved there once', async () => {
    const t = await taskWorld();
    t.client.on(ROUTE, (_body, target) =>
      target.includes('before=c')
        ? { items: [step(t, 1), step(t, 3)], next_before: null, total: 3 }
        : { items: [step(t, 1), step(t, 2)], next_before: 'c', total: 3 },
    );
    const first = await loadOpenSteps(t.context, 1, 2);
    const both = await loadStepsAfter(t.context, first, 2);
    expect(both.steps.map((one) => one.task.task_id)).toEqual([id(2), id(1), id(3)]);
    expect([both.before, both.total]).toEqual([null, 3]);
    expect(t.client.of(ROUTE).map((call) => call.target)).toEqual([
      '/v1/me/open-steps?limit=2',
      '/v1/me/open-steps?limit=2&before=c',
    ]);
  });

  it('fails for an answer of another form instead of saying that none waits', async () => {
    const t = await taskWorld();
    const valid = step(t, 1);
    for (const answer of [
      null,
      { items: null, next_before: null, total: 0 },
      { items: [{ ...valid, attention: record(id(2)) }], next_before: null, total: 1 },
      { items: [valid], next_before: 5, total: 1 },
      { items: [valid], total: 1 },
      { items: [valid], next_before: null },
    ]) {
      t.client.on(ROUTE, () => answer);
      await expect(loadOpenSteps(t.context, 1)).rejects.toBeInstanceOf(HubError);
    }
  });

  it('leaves the store alone when the person signed out meanwhile', async () => {
    const t = await taskWorld();
    t.client.on(ROUTE, () => {
      t.store.reset();
      return { items: [step(t, 1)], next_before: null, total: 1 };
    });
    await loadOpenSteps(t.context, 1);
    expect(t.store.getState().tasks.tasks[id(1)]).toBeUndefined();
  });
});
