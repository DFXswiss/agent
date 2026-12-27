// The sessions of a task page by page (`core/tasks/sessions.ts`): the rows, counters and the hub's numbers, foreign
// rows left out, malformed answers refused, nothing written after a sign-out.
import { describe, expect, it } from 'vitest';
import { loadTaskSessions } from '../../../src/core/tasks/sessions';
import { sessionRow, taskWorld } from './world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const SESSIONS = `GET /v1/tasks/${TASK}/sessions`;

describe('loadTaskSessions', () => {
  it('reads a page into the store with the numbers of the hub', async () => {
    const t = await taskWorld();
    const own = sessionRow(t, { session_id: 'own', task_id: TASK });
    const foreign = sessionRow(t, { session_id: 'foreign', task_id: 'other' });
    t.client.on(SESSIONS, (_body, target) => ({
      sessions: [
        { session: own, usage: null, children: 3 },
        { session: foreign, usage: null, children: 0 },
      ],
      next_before: target.includes('before=') ? null : 'c1',
      total: target.includes('before=') ? 10_001 : 12,
    }));
    const first = await loadTaskSessions(t.context, TASK, 10);
    expect(first).toMatchObject({ next: 'c1', total: 12 });
    expect(first.rows.map((row) => row.session_id)).toEqual(['own']);
    expect(first.started.get('own')).toBe(3);
    expect(Object.keys(t.store.getState().tasks.sessions)).toEqual(['own']);
    // past the bound of its count the hub's number says "more than that": the link says it
    expect(await loadTaskSessions(t.context, TASK, 100, 'c1')).toMatchObject({ next: null, total: 10_001 });
    expect(t.client.calls.at(-1)!.target).toBe(`/v1/tasks/${TASK}/sessions?limit=100&before=c1`);
  });

  it('refuses a malformed answer', async () => {
    const t = await taskWorld();
    for (const bad of [
      null,
      { sessions: null, next_before: null, total: 0 },
      { sessions: [{ session: {}, children: 0 }], next_before: null, total: 1 },
      { sessions: [{ session: sessionRow(t), usage: null }], next_before: null, total: 1 },
      { sessions: [], next_before: 3, total: 0 },
      { sessions: [], next_before: null },
    ]) {
      t.client.on(SESSIONS, () => bad);
      await expect(loadTaskSessions(t.context, TASK, 10)).rejects.toMatchObject({ code: 'unavailable' });
    }
  });

  it('writes nothing that arrives after a sign-out', async () => {
    const t = await taskWorld();
    t.client.on(SESSIONS, () => {
      t.store.reset();
      return {
        sessions: [{ session: sessionRow(t, { task_id: TASK }), usage: null, children: 0 }],
        next_before: null,
        total: 1,
      };
    });
    await loadTaskSessions(t.context, TASK, 10);
    expect(t.store.getState().tasks.sessions).toEqual({});
  });
});
