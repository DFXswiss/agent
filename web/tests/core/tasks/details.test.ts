// The tab "Details" of a task (06-web.md section 5.2b) shows what the hub computes on the task row
// (contracts/changes/TASK-SESSION-FACTS.md): the time of the last change and the actions the task's state allows.
import { describe, expect, it } from 'vitest';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import { lastChange, taskAction } from '../../../src/core/tasks/details';

const row = (fields: Record<string, unknown>): TaskRow =>
  ({
    task_id: '0190f000-0000-7000-8000-0000000000f1',
    state: 'working',
    state_at: '2026-11-21T12:00:04.000Z',
    last_activity_at: '2026-11-21T12:00:05.000Z',
    ...fields,
  }) as TaskRow;

describe('lastChange', () => {
  it('is the hub time, never one the client picks', () => {
    expect(lastChange(row({ last_change_at: '2026-11-21T12:00:09.000Z' }))).toBe('2026-11-21T12:00:09.000Z');
    // an older hub sends none: nothing is shown
    expect(lastChange(row({}))).toBeNull();
    expect(lastChange(row({ last_change_at: 7 }))).toBeNull();
  });
});

describe('taskAction', () => {
  it('is what the hub allows by the task state', () => {
    const open = row({ actions: ['close', 'rename_agent', 'set_identity', 'set_modes', 'start_agent'] });
    expect(taskAction(open, 'close')).toBe(true);
    expect(taskAction(open, 'start_agent')).toBe(true);
    expect(taskAction(open, 'set_profile')).toBe(false);
    expect(taskAction(row({ state: 'closed', actions: [] }), 'close')).toBe(false);
    // an older hub sends no actions: nothing is offered
    expect(taskAction(row({}), 'close')).toBe(false);
    expect(taskAction(row({ actions: 'close' }), 'close')).toBe(false);
  });
});
