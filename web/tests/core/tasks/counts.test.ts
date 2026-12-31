// U-WEB-ui-tasks (dashboard counters, ADR-108 section 1): the request of one organization's counters (the hub
// filters without the order, one workgroup), the check of the answer (with the start page's situations of the open
// tasks, HOT-53), the counters over every organization (summed by the hub, HOME-TOTALS) and what the counters depend
// on among the loaded rows.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import {
  COUNTING,
  COUNTING_RETRY_MS,
  countingOfError,
  countsPending,
  countsScope,
  countsTarget,
  EXCLUDED_MAX,
  loadCounts,
  NO_COUNTS,
  selectCountsSignature,
  throwIfCounting,
  WG_MAX,
} from '../../../src/core/tasks/counts';

const ANSWER = {
  by_status: { todo: 2, inProgress: 1, completed: 0 },
  by_urgency: { low: 0, normal: 2, high: 0, urgent: 1 },
  by_overview: { working: 1, waiting: 0, no_agent: 2 },
  by_situation: {
    answer: 0,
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
  total: 3,
};

const client = (answer: unknown) => ({ client: { request: async () => answer } }) as never;

describe('counters', () => {
  it('asks for the hub filters of the list without its order', () => {
    expect(countsTarget(['o 1'], null, [])).toBe('/v1/orgs/o%201/tasks/counts');
    expect(countsTarget(['o'], 'status=todo&order=urgency', ['w'])).toBe('/v1/orgs/o/tasks/counts?status=todo&wg=w');
    expect(countsTarget(['o'], 'idle', [])).toBe('/v1/orgs/o/tasks/counts?state=idle');
    // the situation filter is the hub's query parameter `situation` (HOT-53)
    expect(countsTarget(['o'], 'overview=merge', [])).toBe('/v1/orgs/o/tasks/counts?situation=merge');
  });

  it('reads an answer and refuses one of another form', async () => {
    expect(await loadCounts(client(ANSWER), ['o'], null, [])).toEqual({
      byStatus: ANSWER.by_status,
      byUrgency: ANSWER.by_urgency,
      // an older hub names no counter of the waits: it counts no such task (ADR-4759)
      byOverview: { ...ANSWER.by_situation, pending: 0, unknown: 0 },
      total: 3,
    });
    for (const bad of [
      null,
      [],
      { ...ANSWER, total: -1 },
      { ...ANSWER, total: 1.5 },
      { ...ANSWER, by_status: { todo: 1 } },
      { ...ANSWER, by_urgency: 'x' },
      { ...ANSWER, by_situation: { working: 1 } },
      { by_status: ANSWER.by_status, by_urgency: ANSWER.by_urgency, by_overview: ANSWER.by_overview },
    ]) {
      await expect(loadCounts(client(bad), ['o'], null, [])).rejects.toBeInstanceOf(HubError);
    }
  });

  it('names a counting answer as such and never as figures (KEPT-COUNTS)', async () => {
    for (const reason of ['building', 'marked'] as const) {
      const failed = await loadCounts(client({ counting: { reason } }), ['o'], null, []).catch((error) => error);
      expect(failed).toBeInstanceOf(HubError);
      expect((failed as HubError).code).toBe(COUNTING);
      expect(countingOfError(failed)).toBe(reason);
      expect(() => throwIfCounting({ counting: { reason } })).toThrow(HubError);
    }
    const odd = await loadCounts(client({ counting: { reason: 'later' } }), ['o'], null, []).catch((error) => error);
    expect(odd).toBeInstanceOf(HubError);
    expect(countingOfError(odd)).toBeNull();
    expect(countingOfError(new Error('x'))).toBeNull();
    expect(countingOfError(new HubError('unavailable', 503, null))).toBeNull();
    expect(() => throwIfCounting(ANSWER)).not.toThrow();
    expect(COUNTING_RETRY_MS).toBeGreaterThan(0);
  });

  it('asks the hub for the counters over the shown organizations (HOME-TOTALS): it counts them', async () => {
    // every organization shown, also more than 100: no list in the address, the hub counts every membership
    const many = Array.from({ length: 150 }, (_, index) => `o${index}`);
    expect(countsTarget(many, null, [])).toBe('/v1/me/tasks/counts');
    expect(countsTarget(['a', 'b'], 'status=todo&order=urgency', [])).toBe('/v1/me/tasks/counts?status=todo');
    // the few organizations not shown (an unverified log) are left out; one organization keeps its own route
    expect(countsTarget(['a', 'b'], null, [], ['c', 'd'])).toBe('/v1/me/tasks/counts?exclude_org=c&exclude_org=d');
    expect(countsTarget(['a'], null, [], ['c'])).toBe('/v1/orgs/a/tasks/counts');
    const asked: string[] = [];
    const context = { client: { request: async (_method: string, target: string) => (asked.push(target), ANSWER) } };
    expect((await loadCounts(context as never, ['a', 'b'], 'overview=merge', [], ['c'])).total).toBe(3);
    expect(asked).toEqual(['/v1/me/tasks/counts?exclude_org=c&situation=merge']);
    expect(NO_COUNTS.total).toBe(0);
  });

  it('waits while more organizations are left out than one address carries (the hub refuses more than 100)', () => {
    const left = (count: number) => Array.from({ length: count }, (_, index) => `x${index}`);
    expect(EXCLUDED_MAX).toBe(100);
    expect(countsPending(['a', 'b'], left(EXCLUDED_MAX + 1))).toBe(true);
    expect(countsPending(['a', 'b'], left(EXCLUDED_MAX))).toBe(false);
    // one organization keeps its own route, which carries no list
    expect(countsPending(['a'], left(EXCLUDED_MAX + 1))).toBe(false);
  });

  it('asks the hub for the chosen workgroups of a view: one by its organization, several over them', async () => {
    expect(countsTarget(['a'], 'status=todo', ['w'])).toBe('/v1/orgs/a/tasks/counts?status=todo&wg=w');
    // several chosen workgroups, of one or several organizations: the hub counts them, no organization is left out
    expect(countsTarget(['a'], null, ['w1', 'w2'], ['c'])).toBe('/v1/me/tasks/counts?wg=w1&wg=w2');
    // one workgroup over several organizations (their only listed one) is asked across, never on the first's route
    expect(countsTarget(['a', 'b'], null, ['wb'])).toBe('/v1/me/tasks/counts?wg=wb');
    expect(countsTarget(['a', 'b'], 'overview=merge', ['w1', 'w2'], ['c'])).toBe(
      '/v1/me/tasks/counts?situation=merge&wg=w1&wg=w2',
    );
    const asked: string[] = [];
    const context = { client: { request: async (_method: string, target: string) => (asked.push(target), ANSWER) } };
    expect((await loadCounts(context as never, ['a', 'b'], null, ['w1', 'w2'])).total).toBe(3);
    expect(asked).toEqual(['/v1/me/tasks/counts?wg=w1&wg=w2']);
  });

  it('waits while more workgroups are chosen than one address carries (the hub refuses more than 100)', () => {
    const chosen = (count: number) => Array.from({ length: count }, (_, index) => `w${index}`);
    const left = Array.from({ length: EXCLUDED_MAX + 1 }, (_, index) => `x${index}`);
    expect(WG_MAX).toBe(100);
    expect(countsPending(['a', 'b'], [], chosen(WG_MAX + 1))).toBe(true);
    expect(countsPending(['a'], [], chosen(WG_MAX))).toBe(false);
    // chosen workgroups carry no list of organizations left out
    expect(countsPending(['a', 'b'], left, chosen(2))).toBe(false);
  });

  it('names what the dashboard does not list, or its workgroups while that list is too long (rule E-58)', () => {
    const many = Array.from({ length: EXCLUDED_MAX + 1 }, (_, index) => `x${index}`);
    expect(countsScope(['a', 'b'], ['p'], ['w1', 'w2'], ['c'])).toEqual({ picked: ['p'], excluded: [] });
    expect(countsScope(['a', 'b'], [], ['w1', 'w2'], ['c'])).toEqual({ picked: [], excluded: ['c'] });
    expect(countsScope(['a', 'b'], [], ['w1', 'w2'], many)).toEqual({ picked: ['w1', 'w2'], excluded: [] });
    // one organization keeps its own route; too many workgroups (or none): the list stays and the counters wait
    expect(countsScope(['a'], [], ['w1'], many)).toEqual({ picked: [], excluded: many });
    const wide = Array.from({ length: WG_MAX + 1 }, (_, index) => `w${index}`);
    expect(countsScope(['a', 'b'], [], wide, many)).toEqual({ picked: [], excluded: many });
    expect(countsScope(['a', 'b'], [], [], many)).toEqual({ picked: [], excluded: many });
  });

  it('changes what it depends on only when a row of the workgroups appears or changes state, status or urgency', () => {
    const store = createStore();
    const row = (task: string, wg: string, extra: Partial<TaskRow> = {}) =>
      ({
        task_id: task,
        org_id: 'o',
        wg_id: wg,
        owner_id: 'u',
        state: 'idle',
        state_reason: null,
        created_at: '2026-11-21T12:00:00.000Z',
        state_at: '2026-11-21T12:00:00.000Z',
        last_activity_at: '2026-11-21T12:00:00.000Z',
        closed_at: null,
        main_session_id: null,
        title_event_id: null,
        ...extra,
      }) as TaskRow;
    const select = selectCountsSignature('w1,w2');
    expect(select(store.getState())).toBe('');
    expect(selectCountsSignature('')(store.getState())).toBe('');
    putTasks(store, [row('b', 'w1', { status: 'todo' }), row('a', 'w2', { urgency: 'high' }), row('c', 'w3')]);
    const before = select(store.getState());
    expect(before).toBe('a:idle:inProgress:high:,b:idle:todo:normal:');
    putTasks(store, [row('b', 'w1', { status: 'todo', last_activity_at: '2026-11-21T13:00:00.000Z' })]);
    expect(select(store.getState())).toBe(before);
    putTasks(store, [row('b', 'w1', { status: 'completed', last_activity_at: '2026-11-21T14:00:00.000Z' })]);
    expect(select(store.getState())).toBe('a:idle:inProgress:high:,b:idle:completed:normal:');
    putTasks(store, [
      row('a', 'w2', { urgency: 'high', state: 'working', last_activity_at: '2026-11-21T15:00:00.000Z' }),
    ]);
    expect(select(store.getState())).toBe('a:working:inProgress:high:,b:idle:completed:normal:');
    // a changed person changes it too: the task moves into or out of "My tasks" and the counters by person
    putTasks(store, [
      row('b', 'w1', { status: 'completed', assignee_id: 'u7', last_activity_at: '2026-11-21T16:00:00.000Z' }),
    ]);
    expect(select(store.getState())).toBe('a:working:inProgress:high:,b:idle:completed:normal:u7');
    putTasks(store, [
      row('b', 'w1', { status: 'completed', assignee_id: null, last_activity_at: '2026-11-21T17:00:00.000Z' }),
    ]);
    expect(select(store.getState())).toBe('a:working:inProgress:high:,b:idle:completed:normal:');
  });

  it('asks for the counters of "My tasks" on every route, never naming a person', () => {
    expect(countsTarget(['o1'], 'mine=1')).toBe('/v1/orgs/o1/tasks/counts?mine=1');
    expect(countsTarget(['o1'], 'status=todo&mine=1&order=urgency', ['w1'])).toBe(
      '/v1/orgs/o1/tasks/counts?status=todo&mine=1&wg=w1',
    );
    expect(countsTarget(['o1', 'o2'], 'mine=1', [], ['o3'])).toBe('/v1/me/tasks/counts?exclude_org=o3&mine=1');
    expect(countsTarget(['o1'], 'mine=1', ['w1', 'w2'])).toBe('/v1/me/tasks/counts?mine=1&wg=w1&wg=w2');
  });
});
