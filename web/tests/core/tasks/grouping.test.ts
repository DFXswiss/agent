// ADR-455 section 5a (grouping of the dashboard's list and table): the groupings, a row's groups (none without a value,
// one per label), the order of the groups (code order for status and urgency, by name otherwise, none last), the rows
// keeping their order inside a group, and collapsing a group.
import { describe, expect, it } from 'vitest';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import {
  collapsedKeys,
  collapseRefused,
  COLLAPSED_MAX,
  GROUP_BYS,
  groupingFor,
  groupKeys,
  groupRows,
  isGroupBy,
  isGroupKey,
  LOCKED,
  NO_VALUE,
  selectGroupKeys,
  toggleCollapsed,
  UNKNOWN,
} from '../../../src/core/tasks/grouping';
import type { FieldDef } from '../../../src/core/tasks/fields';
import { taskRow, type TaskWorld, taskWorld } from './world';

const TOPIC = '0190f000-0000-7000-8000-0000000000c1';
const PERSON = '0190f000-0000-7000-8000-0000000000aa';
/** A UUIDv7 of `index`. */
const uuid = (index: number) => `0190f000-0000-7000-8000-${index.toString(16).padStart(12, '0')}`;
/** Two custom fields (their IDs are UUIDv7s, as the contract asks). */
const F1 = '3f524cdc-07a1-71d7-8c62-20bdb049fe8d';
const F2 = 'e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa';

function entry(t: TaskWorld, seq: number, task: string, body: unknown): EventEntry {
  return {
    org: t.org,
    scopeId: t.wg,
    scopeSeq: seq,
    receivedAt: null,
    event: { header: { id: `e${seq}` } },
    status: 'verified',
    code: null,
    header: { id: `e${seq}`, author: t.me.id, kind: 'task.fields', task, ts: '2026-11-21T12:00:00.000Z' },
    body,
  };
}

const row = (t: TaskWorld, overrides: Record<string, unknown> = {}) =>
  taskRow(t, { state: 'idle', main_session_id: null, ...overrides }) as TaskRow;

describe('groupings', () => {
  it('knows the groupings and the group keys of the contract', () => {
    expect(GROUP_BYS.every(isGroupBy)).toBe(true);
    expect(isGroupBy(`field:${TOPIC}`)).toBe(true);
    for (const wrong of ['field:f1', 'field:', 'title', 'topics', ` topic`, 5]) expect(isGroupBy(wrong)).toBe(false);
    for (const key of ['todo', 'inProgress', 'completed', 'low', 'normal', 'high', 'urgent', NO_VALUE, PERSON]) {
      expect(isGroupKey(key)).toBe(true);
    }
    for (const wrong of ['gone', 'TODO', '0190f000-0000-4000-8000-0000000000aa', 7])
      expect(isGroupKey(wrong)).toBe(false);
    expect(COLLAPSED_MAX).toBe(200);
  });

  it('keeps the collapsed groups of a view: contract keys only, each once; beyond COLLAPSED_MAX only a view of another client is cut (the screen refuses the collapse, toggleCollapsed)', () => {
    expect(collapsedKeys(['todo', 'gone', 5, 'todo', NO_VALUE, PERSON])).toEqual(['todo', NO_VALUE, PERSON]);
    const many = Array.from({ length: COLLAPSED_MAX + 5 }, (_, index) => uuid(index));
    expect(collapsedKeys(many)).toEqual(many.slice(0, COLLAPSED_MAX));
  });
});

describe('groupKeys', () => {
  it('names the groups of a row: its code or ID, each label, the option of a field, none without a value', async () => {
    const t = await taskWorld();
    const full = row(t, { task_id: 't1', status: 'todo', urgency: 'high', assignee_id: PERSON, topic_id: TOPIC });
    const bare = row(t, { task_id: 't2' });
    const empty = row(t, { task_id: 't3' });
    putEvents(t.store, t.wg, [
      entry(t, 1, 't1', {
        values: { [F1]: '2352da72-80f1-7dec-8c3a-cf1ba84eb945', [F2]: 3 },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919', '8a1cee43-6cba-7c14-889a-1883c9d886fc'],
      }),
      entry(t, 2, 't3', { values: {}, labels: [] }),
    ]);
    const keys = (task: TaskRow, by: string) => groupKeys(t.store.getState(), task, by);
    expect(GROUP_BYS.map((by) => keys(full, by))).toEqual([
      [TOPIC],
      ['2804bad6-fe94-7a55-8f18-b2b37e300919', '8a1cee43-6cba-7c14-889a-1883c9d886fc'],
      ['todo'],
      ['high'],
      [PERSON],
    ]);
    expect(keys(full, 'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d')).toEqual(['2352da72-80f1-7dec-8c3a-cf1ba84eb945']);
    // a value that is no option ID (a number), or no value, has no group of its own
    expect(keys(full, `field:${F2}`)).toEqual([NO_VALUE]);
    expect(keys(full, 'field:f3')).toEqual([NO_VALUE]);
    // a task whose values are not read yet: its labels and custom values are unknown, not empty
    expect(GROUP_BYS.map((by) => keys(bare, by))).toEqual([
      [NO_VALUE],
      [UNKNOWN],
      ['inProgress'],
      ['normal'],
      [NO_VALUE],
    ]);
    expect(keys(empty, 'labels')).toEqual([NO_VALUE]);
    expect(keys(empty, 'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d')).toEqual([NO_VALUE]);
    expect(keys(bare, 'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d')).toEqual([UNKNOWN]);
    // a task whose newest set is locked: in the group "Locked" (not "loading" for good), never its older labels or
    // values; a group of a view never stores it (no contract key)
    const locked = row(t, { task_id: 't4' });
    putEvents(t.store, t.wg, [
      entry(t, 3, 't4', {
        values: { [F1]: '2352da72-80f1-7dec-8c3a-cf1ba84eb945' },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      }),
      { ...entry(t, 4, 't4', null), status: 'locked', code: 'key_missing' },
    ]);
    expect(keys(locked, 'labels')).toEqual([LOCKED]);
    expect(keys(locked, 'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d')).toEqual([LOCKED]);
    expect(keys(locked, 'status')).toEqual(['inProgress']);
    expect(collapsedKeys([LOCKED, UNKNOWN, NO_VALUE])).toEqual([NO_VALUE]);
    // a code of a newer hub this client does not know is a group of its own, never taken for a known one
    const newer = row(t, { task_id: 't5', status: 'blocked', urgency: 'critical' });
    expect([keys(newer, 'status'), keys(newer, 'urgency')]).toEqual([['blocked'], ['critical']]);
  });

  it('applies a field grouping only by a single-choice field of the topic, archived or not', () => {
    const fields: FieldDef[] = [
      { id: TOPIC, name: 'Phase', type: 'single', options: [] },
      { id: PERSON, name: 'Tags', type: 'multi', options: [] },
      { id: uuid(1), name: 'Old', type: 'single', options: [], archived: true },
    ];
    expect(groupingFor(null, fields)).toBeNull();
    expect(groupingFor('status', [])).toBe('status');
    expect(groupingFor(`field:${TOPIC}`, fields)).toBe(`field:${TOPIC}`);
    expect(groupingFor(`field:${PERSON}`, fields)).toBeNull();
    // an archived single-choice field still groups (the agent tool's rule)
    expect(groupingFor(`field:${uuid(1)}`, fields)).toBe(`field:${uuid(1)}`);
    expect(groupingFor(`field:${TOPIC}`, [])).toBeNull();
  });

  it('selects the groups of every row, the same map while no row changed its groups', async () => {
    const t = await taskWorld();
    const first = row(t, { task_id: 't1' });
    const select = selectGroupKeys([first, row(t, { task_id: 't2' })], 'labels');
    const before = select(t.store.getState());
    expect([...before]).toEqual([
      ['t1', [UNKNOWN]],
      ['t2', [UNKNOWN]],
    ]);
    putEvents(t.store, t.wg, [entry(t, 3, 't9', { values: {}, labels: ['30767a91-2285-7aaa-89f8-9b991911fbcc'] })]);
    expect(select(t.store.getState())).toBe(before);
    putEvents(t.store, t.wg, [entry(t, 4, 't1', { values: {}, labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] })]);
    expect(select(t.store.getState()).get('t1')).toEqual(['2804bad6-fe94-7a55-8f18-b2b37e300919']);
  });
});

describe('groupRows', () => {
  const names: Record<string, string> = { a: 'Alpha', b: 'beta', c: 'Gamma' };
  const nameOf = (key: string) => names[key] ?? key;

  it('sorts by name, keeps the rows in their order, puts a row in each of its groups and none last', () => {
    const rows = [
      { id: 1, keys: ['c'] },
      { id: 2, keys: [NO_VALUE] },
      { id: 3, keys: ['a', 'c'] },
      { id: 4, keys: ['b'] },
      { id: 5, keys: ['c'] },
    ];
    const groups = groupRows(
      [...rows, { id: 6, keys: [UNKNOWN] }, { id: 7, keys: [LOCKED] }],
      'labels',
      (item) => item.keys,
      nameOf,
    );
    // after the groups of a value: none, then the locked rows, then the rows not read yet
    expect(groups.map((group) => [group.key, group.rows.map((item) => item.id)])).toEqual([
      ['a', [3]],
      ['b', [4]],
      ['c', [1, 3, 5]],
      [NO_VALUE, [2]],
      [LOCKED, [7]],
      [UNKNOWN, [6]],
    ]);
    expect(groupRows([], 'topic', () => [], nameOf)).toEqual([]);
  });

  it('follows the code order of status and urgency', () => {
    const of = (codes: string[]) => codes.map((code, id) => ({ id, code }));
    const status = groupRows(of(['completed', 'todo', 'inProgress', 'todo']), 'status', (item) => [item.code], nameOf);
    expect(status.map((group) => group.key)).toEqual(['todo', 'inProgress', 'completed']);
    expect(status[0]!.rows.map((item) => item.id)).toEqual([1, 3]);
    const urgency = groupRows(of(['low', 'urgent', 'normal', 'high']), 'urgency', (item) => [item.code], nameOf);
    expect(urgency.map((group) => group.key)).toEqual(['urgent', 'high', 'normal', 'low']);
    // a code this client does not know comes after the known ones, by its key (as the agent tool orders it)
    const newer = groupRows(of(['zeta', 'todo', 'alpha']), 'status', (item) => [item.code], nameOf);
    expect(newer.map((group) => group.key)).toEqual(['todo', 'alpha', 'zeta']);
  });

  it('orders the groups by name in the one rule of case by code point, then by key (no locale)', () => {
    const named: Record<string, string> = { k1: 'beta', k2: 'Alpha', k3: 'Äpfel', k4: 'alpha' };
    const groups = groupRows(
      Object.keys(named).map((key) => ({ key })),
      'labels',
      (item) => [item.key],
      (key) => named[key]!,
    );
    // "alpha" twice (any case): by key; "äpfel" after "beta" by code point
    expect(groups.map((group) => group.key)).toEqual(['k2', 'k4', 'k1', 'k3']);
    // by code point, not by UTF-16 code unit: U+FFFD before U+1F600 (whose first code unit is below it)
    const marks: Record<string, string> = { k1: String.fromCodePoint(0x1f600), k2: String.fromCodePoint(0xfffd) };
    const signs = groupRows(
      ['k1', 'k2'].map((key) => ({ key })),
      'labels',
      (item) => [item.key],
      (key) => marks[key]!,
    );
    expect(signs.map((group) => group.key)).toEqual(['k2', 'k1']);
  });
});

describe('toggleCollapsed', () => {
  it('collapses a group and expands it again', () => {
    expect(toggleCollapsed([], 'a')).toEqual(['a']);
    expect(toggleCollapsed(['a', 'b'], 'a')).toEqual(['b']);
  });

  it('refuses the collapse beyond COLLAPSED_MAX instead of losing it on saving', () => {
    const full = Array.from({ length: COLLAPSED_MAX }, (_, index) => uuid(index));
    const next = uuid(COLLAPSED_MAX);
    expect(collapseRefused(full.slice(1), next)).toBe(false);
    expect(toggleCollapsed(full.slice(1), next)).toHaveLength(COLLAPSED_MAX);
    // the 201st: refused, unchanged (the same list), and saved as it is
    expect(collapseRefused(full, next)).toBe(true);
    expect(toggleCollapsed(full, next)).toBe(full);
    expect(collapsedKeys(toggleCollapsed(full, next))).toEqual(full);
    // expanding stays possible, and frees a place
    expect(collapseRefused(full, full[0]!)).toBe(false);
    const fewer = toggleCollapsed(full, full[0]!);
    expect(fewer).toHaveLength(COLLAPSED_MAX - 1);
    expect(toggleCollapsed(fewer, next)).toEqual([...fewer, next]);
    // keys the view never keeps (not read yet, locked) do not count
    expect(collapseRefused([...full.slice(1), UNKNOWN, LOCKED], next)).toBe(false);
  });
});
