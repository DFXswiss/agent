// U-WEB-ui-tasks (DFX-WORK-STATES): the five task states of the design DFX Work as the hub names and counts them -
// the counters of a counts answer (refused in another form, none from an older hub), the state of a task from its
// attention record, and the record's check of `work_state`.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { type AttentionRow, isAttentionRow, putAttentionRows } from '../../../src/core/store/slices/attention';
import { loadCounts } from '../../../src/core/tasks/counts';
import { readWorkStateCounts, selectWorkState, WORK_STATES } from '../../../src/core/tasks/workStates';

const ANSWER = {
  by_status: { todo: 2, inProgress: 1, completed: 1 },
  by_urgency: { low: 0, normal: 3, high: 0, urgent: 1 },
  by_overview: { working: 1, waiting: 2, no_agent: 1 },
  by_situation: { answer: 1, person: 0, merge: 1, decision: 0, stuck: 0, paused: 0, result: 1, todo: 0, working: 1 },
  by_work_state: { merge: 1, waiting: 1, working: 1, noagent: 1, done: 3 },
  done_today: 2,
  total: 7,
};

const client = (answer: unknown) => ({ client: { request: async () => answer } }) as never;

const RECORD: AttentionRow = {
  task_id: 't1',
  category: 'needs_decision',
  reason: 'merge',
  ref_kind: null,
  ref_id: null,
  since: '2026-12-18T09:00:00.000Z',
  seq: 1,
  subagents_total: 0,
  subagents_active: 0,
  updated_at: '2026-12-18T09:00:00.000Z',
  agent_state: 'merge',
  since_kind: 'needs_decision',
  overview: 'waiting',
  situation: 'merge',
  work_state: 'merge',
  next_action: null,
  waits_for: 'u1',
};

describe('task states of DFX Work', () => {
  it('names the five states in the order of the design', () => {
    expect(WORK_STATES).toEqual(['merge', 'waiting', 'working', 'noagent', 'done']);
  });

  it('reads the counters of the five states as the hub counts them', async () => {
    const counts = await loadCounts(client(ANSWER), ['o'], null, []);
    expect(counts.workStates).toEqual({ byWorkState: ANSWER.by_work_state, doneToday: 2 });
    expect(readWorkStateCounts(ANSWER)).toEqual({ byWorkState: ANSWER.by_work_state, doneToday: 2 });
  });

  it('shows no figure for an older hub and refuses another form', async () => {
    const { by_work_state: _states, done_today: _today, ...older } = ANSWER;
    expect(readWorkStateCounts(older)).toBeNull();
    expect('workStates' in (await loadCounts(client(older), ['o'], null, []))).toBe(false);
    for (const bad of [
      { ...ANSWER, done_today: -1 },
      { ...ANSWER, done_today: undefined },
      { ...ANSWER, by_work_state: undefined },
      { ...ANSWER, by_work_state: { ...ANSWER.by_work_state, done: 1.5 } },
      { ...ANSWER, by_work_state: { merge: 1, waiting: 1, working: 1, no_agent: 1, done: 3 } },
      { ...ANSWER, by_work_state: 'x' },
    ]) {
      expect(readWorkStateCounts(bad)).toBeUndefined();
      await expect(loadCounts(client(bad), ['o'], null, [])).rejects.toBeInstanceOf(HubError);
    }
  });

  it('takes the state of a task from its attention record and never derives one', () => {
    const store = createStore();
    expect(selectWorkState('t1')(store.getState())).toBeNull();
    const { work_state: _state, ...older } = RECORD;
    putAttentionRows(store, 'o', [{ ...older, task_id: 't2' }, RECORD]);
    expect(selectWorkState('t1')(store.getState())).toBe('merge');
    // a record of an older hub names no state: the client shows none rather than computing it from the situation
    expect(selectWorkState('t2')(store.getState())).toBeNull();
  });

  it('checks the state a record names', () => {
    expect(isAttentionRow(RECORD)).toBe(true);
    expect(isAttentionRow({ ...RECORD, work_state: null })).toBe(true);
    const { work_state: _state, ...older } = RECORD;
    expect(isAttentionRow(older)).toBe(true);
    expect(isAttentionRow({ ...RECORD, work_state: 'no_agent' })).toBe(false);
    expect(isAttentionRow({ ...RECORD, work_state: 1 })).toBe(false);
  });
});
