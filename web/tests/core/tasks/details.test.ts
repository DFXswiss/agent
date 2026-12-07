// U-WEB-core-tasks: what the tab "Details" derives (06-web.md section 5.2b) – the last change; the state of the agent
// is the start page's (`tests/core/attention/agent-state.test.ts`) – and the record that `loadTask` takes from
// `GET /v1/tasks/{task}`.
import { describe, expect, it } from 'vitest';
import type { AttentionRow } from '../../../src/core/store/slices/attention';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import { lastChange } from '../../../src/core/tasks/details';
import { loadTask } from '../../../src/core/tasks/send';
import { record as attentionRecord } from '../attention/rows';
import { taskRow, taskWorld } from './world';

const TASK = '0190f000-0000-7000-8000-000000000001';

const record = (category: string, reason: string, overrides: Partial<AttentionRow> = {}): AttentionRow =>
  attentionRecord(TASK, {
    category,
    reason,
    ref_kind: null,
    ref_id: null,
    since: '2026-11-21T12:00:01.000Z',
    updated_at: '2026-11-21T12:00:01.000Z',
    ...overrides,
  });

const row = (overrides: Partial<TaskRow> = {}): TaskRow =>
  ({
    ...taskRow({ org: 'o', wg: 'w', me: { id: 'u' } as never }),
    ...overrides,
  }) as TaskRow;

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
