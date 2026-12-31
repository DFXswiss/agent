// U-WEB-ui-tasks (DFX-WORK-STATES): the five task states of the design DFX Work as the hub names and counts them -
// the counters of a counts answer (refused in another form, none from an older hub), the state of a task from its
// attention record, and the record's check of `work_state`.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import {
  type AttentionRow,
  isAttentionRow,
  PULL_LACKS,
  putAttentionRows,
} from '../../../src/core/store/slices/attention';
import { countsTarget, loadCounts } from '../../../src/core/tasks/counts';
import { filterParams, hubDecides } from '../../../src/core/tasks/filters';
import { listTarget } from '../../../src/core/tasks/list';
import {
  doneTodayOf,
  isWorkState,
  readWorkStateCounts,
  selectWorkState,
  WORK_STATES,
  withDoneToday,
  withWorkState,
  workStateKey,
  workStateOf,
} from '../../../src/core/tasks/workStates';

const ANSWER = {
  by_status: { todo: 2, inProgress: 1, completed: 1 },
  by_urgency: { low: 0, normal: 3, high: 0, urgent: 1 },
  by_overview: { working: 1, waiting: 2, no_agent: 1 },
  by_situation: {
    answer: 1,
    person: 0,
    merge: 1,
    decision: 0,
    stuck: 0,
    paused: 0,
    pull: 0,
    result: 1,
    todo: 0,
    working: 1,
  },
  by_work_state: { merge: 1, waiting: 1, working: 1, pending: 0, unknown: 0, noagent: 1, done: 3 },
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
  it('names the seven states in the order of the design', () => {
    expect(WORK_STATES).toEqual(['merge', 'waiting', 'working', 'pending', 'unknown', 'noagent', 'done']);
  });

  it('counts the waits as the hub counts them and as none for a hub of before ADR-4759', async () => {
    const waits = { ...ANSWER.by_work_state, pending: 4, unknown: 2 };
    expect(readWorkStateCounts({ ...ANSWER, by_work_state: waits })?.byWorkState).toEqual(waits);
    const situations = { ...ANSWER.by_situation, pending: 4, unknown: 2 };
    const counts = await loadCounts(client({ ...ANSWER, by_situation: situations }), ['o'], null, []);
    expect(counts.byOverview).toEqual(situations);
    const { pending: _pending, unknown: _unknown, ...older } = ANSWER.by_work_state;
    expect(readWorkStateCounts({ ...ANSWER, by_work_state: older })?.byWorkState).toEqual(ANSWER.by_work_state);
    expect((await loadCounts(client(ANSWER), ['o'], null, [])).byOverview).toMatchObject({ pending: 0, unknown: 0 });
    expect(readWorkStateCounts({ ...ANSWER, by_work_state: { ...waits, pending: -1 } })).toBeUndefined();
  });

  it('reads the counters of the seven states as the hub counts them', async () => {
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

  it('words the state of an open pull request by what it lacks, every other one by the state', () => {
    for (const reason of PULL_LACKS) expect(workStateKey('noagent', reason)).toBe(`attention.reason.${reason}`);
    expect(workStateKey('noagent', 'idle')).toBe('task.work-state.noagent');
    expect(workStateKey('noagent')).toBe('task.work-state.noagent');
    // an agent works on it again, or a person is asked: the state's own word
    expect(workStateKey('working', 'pull_draft')).toBe('task.work-state.working');
    expect(workStateKey('merge', 'merge')).toBe('task.work-state.merge');
  });

  it('filters a list and its counters by one state through the hub (query work_state)', async () => {
    const key = withWorkState('status=todo&order=urgency', 'waiting');
    expect(key).toBe('status=todo&work_state=waiting&order=urgency');
    expect(workStateOf(key)).toBe('waiting');
    expect(withWorkState(key, null)).toBe('status=todo&order=urgency');
    expect(withWorkState(null, 'done')).toBe('work_state=done');
    expect(workStateOf('work_state=no_agent')).toBeNull();
    expect(workStateOf(null)).toBeNull();
    expect(isWorkState('noagent')).toBe(true);
    expect(isWorkState('no_agent')).toBe(false);
    // the list asks the hub, which alone knows the rows of a state: a changed row does not move into such a list
    const params = new URLSearchParams();
    filterParams(key, params);
    expect(params.toString()).toBe('status=todo&work_state=waiting&order=urgency');
    expect(hubDecides(key)).toBe(true);
    expect(hubDecides('status=todo')).toBe(false);
    // the counters take the same filter, on one organization's route and across organizations
    expect(countsTarget(['o'], key)).toBe('/v1/orgs/o/tasks/counts?status=todo&work_state=waiting');
    expect(countsTarget(['a', 'b'], 'work_state=merge')).toBe('/v1/me/tasks/counts?work_state=merge');
    const asked: string[] = [];
    const context = { client: { request: async (_method: string, target: string) => (asked.push(target), ANSWER) } };
    await loadCounts(context as never, ['o'], withWorkState(null, 'merge'), ['w']);
    expect(asked).toEqual(['/v1/orgs/o/tasks/counts?work_state=merge&wg=w']);
  });

  it('opens "Finished today" as the hub list of the closes of the reader\'s day (query done_today)', () => {
    // counters read without `tz` count the hub's UTC day: the list names UTC; counters of a zone: the same zone
    expect(withDoneToday(null, null)).toBe('done_today=UTC');
    const key = withDoneToday('mine=1&order=created', 'Europe/Zurich');
    expect(key).toBe('mine=1&done_today=Europe%2FZurich&order=created');
    expect(doneTodayOf(key)).toBe('Europe/Zurich');
    expect(doneTodayOf('mine=1')).toBeNull();
    expect(withDoneToday(key, false)).toBe('mine=1&order=created');
    // the list asks the hub with the zone; only the hub knows the rows, so a changed row does not move into the list
    const params = new URLSearchParams();
    filterParams(key, params);
    expect(params.get('done_today')).toBe('Europe/Zurich');
    expect(listTarget('w', key, null)).toBe(
      '/v1/workgroups/w/tasks?mine=1&done_today=Europe%2FZurich&order=created&limit=50',
    );
    expect(hubDecides(withDoneToday(null, null))).toBe(true);
    // the counters take no done_today: they count `done_today` themselves
    expect(countsTarget(['o'], key)).toBe('/v1/orgs/o/tasks/counts?mine=1');
    expect(countsTarget(['a', 'b'], withDoneToday(null, null))).toBe('/v1/me/tasks/counts');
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
