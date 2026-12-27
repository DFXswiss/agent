// The newest sessions of a task for the preview of the situation view (`core/sessions/newest.ts`): the hub is asked for
// no more than are shown, its number of all of them is kept (none at the end of its count), the rows enter the store,
// and an answer of another form fails the read.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { loadNewestSessions, TOTAL_MAX } from '../../../src/core/sessions/newest';
import { sessionRow, taskWorld } from '../tasks/world';

const TASK = '0190f000-0000-7000-8000-000000000101';
const ROUTE = `GET /v1/tasks/${TASK}/sessions`;

describe('the newest sessions of a task', () => {
  it("reads as many as it is asked for and keeps the hub's number", async () => {
    const t = await taskWorld();
    const row = (id: string, task = TASK) => ({ session: sessionRow(t, { session_id: id, task_id: task }) });
    let answer: unknown = { sessions: [row('b'), row('a')], next_before: 'c1', total: 12 };
    t.client.on(ROUTE, () => answer);
    expect(await loadNewestSessions(t.context, TASK, 2)).toEqual({ ids: ['b', 'a'], total: 12, more: true });
    expect(t.client.of(ROUTE)[0]!.target).toBe(`/v1/tasks/${TASK}/sessions?limit=2`);
    expect(Object.keys(t.store.getState().tasks.sessions).sort()).toEqual(['a', 'b']);
    // the end of the hub's count: that many or more, so no number
    answer = { sessions: [row('b')], next_before: 'c1', total: TOTAL_MAX };
    expect(await loadNewestSessions(t.context, TASK, 1)).toEqual({ ids: ['b'], total: null, more: true });
    answer = { sessions: [], next_before: null, total: 0 };
    expect(await loadNewestSessions(t.context, TASK, 10)).toEqual({ ids: [], total: 0, more: false });
  });

  it('fails on an answer of another form and on a row of another task', async () => {
    const t = await taskWorld();
    const good = { session: sessionRow(t, { session_id: 'a', task_id: TASK }) };
    let answer: unknown = null;
    t.client.on(ROUTE, () => answer);
    for (const bad of [
      null,
      { sessions: 'x', next_before: null, total: 0 },
      { sessions: [good], next_before: null },
      { sessions: [good], next_before: null, total: -1 },
      { sessions: [good], next_before: 7, total: 1 },
      { sessions: [good, 'x'], next_before: null, total: 2 },
      { sessions: [{ session: { session_id: 'a' } }], next_before: null, total: 1 },
      { sessions: [{ session: { ...good.session, task_id: 'other' } }], next_before: null, total: 1 },
    ]) {
      answer = bad;
      await expect(loadNewestSessions(t.context, TASK, 10)).rejects.toMatchObject({ code: 'unavailable' });
    }
    expect(t.store.getState().tasks.sessions).toEqual({});
    t.client.on(ROUTE, () => {
      throw new HubError('forbidden', 403);
    });
    await expect(loadNewestSessions(t.context, TASK, 10)).rejects.toMatchObject({ code: 'forbidden' });
  });

  it('writes nothing after a sign-out', async () => {
    const t = await taskWorld();
    const row = { session: sessionRow(t, { session_id: 'a', task_id: TASK }) };
    t.client.on(ROUTE, () => {
      t.store.reset();
      return { sessions: [row], next_before: null, total: 1 };
    });
    await loadNewestSessions(t.context, TASK, 10);
    expect(t.store.getState().tasks.sessions).toEqual({});
  });
});
