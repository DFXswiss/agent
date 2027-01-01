// U-WEB-ui-tasks (list filters, ADR-107 section 5): the list key of the hub filters (the state alone keeps the key of
// before), its inverse, the query parameters, and which rows a filtered list holds.
import { describe, expect, it } from 'vitest';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import {
  comesAfter,
  filterKey,
  filterParams,
  hubDecides,
  matchesFilter,
  MINE,
  NONE,
  orderOf,
  OVERVIEWS,
  parseFilter,
  rowStatus,
} from '../../../src/core/tasks/filters';

const base = {
  task_id: 't',
  org_id: 'o',
  wg_id: 'w',
  owner_id: 'u',
  state: 'idle',
  state_reason: null,
  created_at: '2026-11-21T12:00:00.000Z',
  state_at: '2026-11-21T12:00:00.000Z',
  last_activity_at: '2026-11-21T12:00:00.000Z',
  closed_at: null,
  main_session_id: null,
  title_event_id: null,
} as TaskRow;

describe('filter keys', () => {
  it('keys nothing as null and the state alone as the state', () => {
    expect(filterKey({})).toBeNull();
    expect(filterKey({ state: null, status: '' })).toBeNull();
    expect(filterKey({ state: 'idle' })).toBe('idle');
    expect(parseFilter(null)).toEqual({});
    expect(parseFilter('idle')).toEqual({ state: 'idle' });
  });

  it('keys the ticket filters in a fixed order and reads them back', () => {
    const key = filterKey({ topic: NONE, state: 'idle', assignee: 'u1', urgency: 'high', status: 'todo' });
    expect(key).toBe('state=idle&status=todo&urgency=high&assignee=u1&topic=none');
    expect(parseFilter(key)).toEqual({ state: 'idle', status: 'todo', urgency: 'high', assignee: 'u1', topic: NONE });
    expect(filterKey({ status: 'todo' })).toBe('status=todo');
    expect(parseFilter('status=todo')).toEqual({ status: 'todo' });
    const params = new URLSearchParams();
    filterParams('status=todo&topic=none', params);
    expect(params.toString()).toBe('status=todo&topic=none');
    filterParams(null, params);
    expect(params.toString()).toBe('status=todo&topic=none');
  });
});

describe('the order of a list (ADR-108 section 2)', () => {
  it('keys the order last and sends it only when asked', () => {
    const key = filterKey({ status: 'todo', order: 'urgency' });
    expect(key).toBe('status=todo&order=urgency');
    expect(orderOf(key)).toBe('urgency');
    expect(orderOf('order=created')).toBe('created');
    expect(orderOf('order=bogus')).toBe('activity');
    expect(orderOf(null)).toBe('activity');
    expect(orderOf('idle')).toBe('activity');
    const all = new URLSearchParams();
    filterParams(key, all);
    expect(all.toString()).toBe('status=todo&order=urgency');
    const counted = new URLSearchParams();
    filterParams(key, counted, false);
    expect(counted.toString()).toBe('status=todo');
  });

  it('orders rows by urgency, creation or activity, every order descending with the task ID last', () => {
    const row = (task: string, urgency: string | undefined, created: number, activity: number) =>
      ({
        ...base,
        task_id: task,
        ...(urgency !== undefined && { urgency }),
        created_at: `2026-11-21T12:0${created}:00.000Z`,
        last_activity_at: `2026-11-21T12:0${activity}:00.000Z`,
      }) as TaskRow;
    const urgent = row('a', 'urgent', 1, 1);
    const plain = row('b', undefined, 2, 3);
    const low = row('c', 'low', 3, 2);
    const twin = row('d', undefined, 2, 3);
    expect(comesAfter('urgency', plain, urgent)).toBe(true);
    expect(comesAfter('urgency', urgent, plain)).toBe(false);
    expect(comesAfter('urgency', low, plain)).toBe(true);
    expect(comesAfter('urgency', { ...plain, urgency: 'bogus' }, low)).toBe(false);
    expect(comesAfter('created', plain, low)).toBe(true);
    expect(comesAfter('activity', plain, low)).toBe(false);
    expect(comesAfter('activity', plain, twin)).toBe(true);
    expect(comesAfter('activity', twin, plain)).toBe(false);
    expect(comesAfter('urgency', plain, twin)).toBe(true);
  });
});

describe('the overview of the open tasks (ADR-108)', () => {
  it('keys the overview before the order and says which lists are filtered by it', () => {
    const key = filterKey({ overview: 'merge', order: 'urgency', status: 'todo' });
    expect(key).toBe('status=todo&overview=merge&order=urgency');
    expect(parseFilter(key).overview).toBe('merge');
    expect(hubDecides(key)).toBe(true);
    expect(hubDecides('status=todo')).toBe(false);
    expect(hubDecides(null)).toBe(false);
    // the situations of the open tasks, the start page's tiles (HOT-53); the hub's query parameter is `situation`
    expect(OVERVIEWS).toEqual([
      'answer',
      'person',
      'merge',
      'decision',
      'stuck',
      'paused',
      'pull',
      'result',
      'todo',
      'unknown',
      'pending',
      'working',
    ]);
    const params = new URLSearchParams();
    filterParams(key, params);
    expect(params.toString()).toBe('status=todo&situation=merge&order=urgency');
    // one of the coarse overviews a view may keep (`view_filters.overview`, the agent tool's `--overview`) is the hub's
    // `overview`
    const coarse = new URLSearchParams();
    filterParams(filterKey({ overview: 'no_agent' }), coarse);
    expect(coarse.toString()).toBe('overview=no_agent');
  });
});

describe('"My tasks" (the hub filter `mine`)', () => {
  it('keys it after the overview and before the order, and reads it back', () => {
    expect(filterKey({ mine: MINE })).toBe('mine=1');
    expect(filterKey({ mine: null })).toBeNull();
    expect(filterKey({ mine: '' })).toBeNull();
    const key = filterKey({ order: 'urgency', mine: MINE, overview: 'merge', status: 'todo', state: 'idle' });
    expect(key).toBe('state=idle&status=todo&overview=merge&mine=1&order=urgency');
    expect(parseFilter(key)).toEqual({ state: 'idle', status: 'todo', overview: 'merge', mine: '1', order: 'urgency' });
    expect(parseFilter('mine=1')).toEqual({ mine: '1' });
    // the state alone stays the key of before: a list of "My tasks" is never the list another screen loads
    expect(filterKey({ state: 'idle', mine: MINE })).toBe('state=idle&mine=1');
  });

  it('sends it to the list and to the counters, which never name a person', () => {
    const key = filterKey({ status: 'todo', mine: MINE, order: 'created' });
    const listed = new URLSearchParams();
    filterParams(key, listed);
    expect(listed.toString()).toBe('status=todo&mine=1&order=created');
    const counted = new URLSearchParams();
    filterParams(key, counted, false);
    expect(counted.toString()).toBe('status=todo&mine=1');
  });

  it('is decided by the hub alone: no row says whose task it is', () => {
    expect(hubDecides('mine=1')).toBe(true);
    expect(hubDecides('status=todo&mine=1')).toBe(true);
    expect(hubDecides('assignee=u1')).toBe(false);
    // a row of another owner and person matches as far as the row says it - the store takes no such row into the list
    const other = { ...base, owner_id: 'someone', assignee_id: 'else' };
    expect(matchesFilter('mine=1', other)).toBe(true);
    expect(matchesFilter('status=completed&mine=1', other)).toBe(false);
  });
});

describe('rows of a filtered list', () => {
  it('derives the status of a row of an older hub', () => {
    expect(rowStatus({ ...base, status: 'todo' })).toBe('todo');
    expect(rowStatus({ ...base, status: 'inProgress' })).toBe('inProgress');
    expect(rowStatus({ ...base, status: 'completed' })).toBe('completed');
    expect(rowStatus(base)).toBe('inProgress');
    expect(rowStatus({ ...base, state: 'closed' })).toBe('completed');
  });

  it('matches every filter', () => {
    const row = { ...base, status: 'todo', urgency: 'high', assignee_id: 'u1', topic_id: null };
    expect(matchesFilter(null, row)).toBe(true);
    expect(matchesFilter('idle', row)).toBe(true);
    expect(matchesFilter('closed', row)).toBe(false);
    expect(matchesFilter('status=todo&urgency=high&assignee=u1&topic=none', row)).toBe(true);
    expect(matchesFilter('status=completed', row)).toBe(false);
    expect(matchesFilter('urgency=low', row)).toBe(false);
    expect(matchesFilter('urgency=normal', base)).toBe(true);
    expect(matchesFilter('assignee=u2', row)).toBe(false);
    expect(matchesFilter('assignee=none', row)).toBe(false);
    expect(matchesFilter('assignee=none', base)).toBe(true);
    expect(matchesFilter('topic=c1', row)).toBe(false);
    expect(matchesFilter('topic=c1', { ...row, topic_id: 'c1' })).toBe(true);
  });
});
