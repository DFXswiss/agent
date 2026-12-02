// U-WEB-core-tasks: what the tab "Details" derives (06-web.md section 5.2b) – the state of the agent from the row and
// the attention record, the last change – and the record that `loadTask` takes from `GET /v1/tasks/{task}`.
import { describe, expect, it } from 'vitest';
import type { AttentionRow } from '../../../src/core/store/slices/attention';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import { agentState, lastChange } from '../../../src/core/tasks/details';
import { loadTask } from '../../../src/core/tasks/send';
import { taskRow, taskWorld } from './world';

const TASK = '0190f000-0000-7000-8000-000000000001';

const record = (category: string, reason: string, overrides: Partial<AttentionRow> = {}): AttentionRow => ({
  task_id: TASK,
  category,
  reason,
  ref_kind: null,
  ref_id: null,
  since: '2026-11-21T12:00:01.000Z',
  seq: 1,
  subagents_total: 0,
  subagents_active: 0,
  updated_at: '2026-11-21T12:00:01.000Z',
  ...overrides,
});

const row = (overrides: Partial<TaskRow> = {}): TaskRow =>
  ({
    ...taskRow({ org: 'o', wg: 'w', me: { id: 'u' } as never }),
    ...overrides,
  }) as TaskRow;

describe('agentState', () => {
  it.each([
    ['working', 'queued', 'working'],
    ['blocked', 'quota_wait', 'stuck'],
    ['needs_decision', 'question', 'answer'],
    ['needs_decision', 'merge', 'merge'],
    ['needs_decision', 'credit_empty', 'decision'],
    ['blocked', 'session_failed', 'stuck'],
    ['done', 'idle', 'result'],
    ['done', 'unstarted', 'todo'],
  ])('names a %s/%s record %s', (category, reason, state) => {
    expect(agentState(row({ state: 'working' }), record(category, reason))).toBe(state);
  });

  it('lets an open row overtake a done/closed record (a reopened task before the next frame)', () => {
    expect(agentState(row({ state: 'idle' }), record('done', 'closed'))).toBe('unknown');
    expect(agentState(row({ state: 'idle', main_session_id: null }), record('done', 'closed'))).toBe('todo');
  });

  it('says closed for a closed task whatever its record says', () => {
    expect(agentState(row({ state: 'closed' }), record('working', 'working'))).toBe('closed');
    expect(agentState(row({ state: 'closed', main_session_id: null }), null)).toBe('closed');
  });

  it('knows "not started" without a record only for a task never started', () => {
    expect(agentState(row({ state: 'idle', main_session_id: null }), null)).toBe('todo');
    expect(agentState(row({ state: 'working' }), null)).toBe('unknown');
  });
});

describe('lastChange', () => {
  it('is the later of the last activity and the last state change', () => {
    const activity = '2026-11-21T12:00:05.000Z';
    expect(lastChange(row({ last_activity_at: activity, state_at: '2026-11-21T12:00:04.000Z' }))).toBe(activity);
    expect(lastChange(row({ last_activity_at: activity, state_at: '2026-11-21T12:00:06.000Z' }))).toBe(
      '2026-11-21T12:00:06.000Z',
    );
    expect(lastChange(row({ last_activity_at: activity, state_at: activity }))).toBe(activity);
  });
});

describe('loadTask and the attention record', () => {
  it('stores a valid record of the task, ignores an older one and keeps the newer one', async () => {
    const t = await taskWorld();
    const task = taskRow(t);
    let attention: unknown = record('needs_decision', 'question', { seq: 2, updated_at: '2026-11-21T12:00:02.000Z' });
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task, sessions: [], transitions: [], attention }));
    await loadTask(t.context, TASK);
    expect(t.store.getState().attention.rows[TASK]).toMatchObject({ category: 'needs_decision', seq: 2 });
    expect(t.store.getState().attention.orgs[TASK]).toBe(t.org);
    // an answer older than the frame the store already holds does not go back
    attention = record('working', 'working', { seq: 1 });
    await loadTask(t.context, TASK);
    expect(t.store.getState().attention.rows[TASK]).toMatchObject({ category: 'needs_decision', seq: 2 });
    attention = record('working', 'working', { seq: 3, updated_at: '2026-11-21T12:00:03.000Z' });
    await loadTask(t.context, TASK);
    expect(t.store.getState().attention.rows[TASK]).toMatchObject({ category: 'working', seq: 3 });
  });

  it.each([
    ['absent (an older hub)', undefined],
    ['null (not derived yet)', null],
    ['malformed', { ...record('working', 'working'), seq: -1 }],
    ['of another task', record('working', 'working', { task_id: '0190f000-0000-7000-8000-000000000002' })],
  ])('ignores a record that is %s', async (_name, attention) => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: taskRow(t), sessions: [], attention }));
    await loadTask(t.context, TASK);
    expect(t.store.getState().tasks.tasks[TASK]).toBeDefined();
    expect(t.store.getState().attention.rows).toEqual({});
  });

  it('writes nothing after a sign-out', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}`, () => {
      t.store.reset();
      return { task: taskRow(t), sessions: [], attention: record('working', 'working') };
    });
    await loadTask(t.context, TASK);
    expect(t.store.getState().attention.rows).toEqual({});
  });
});
