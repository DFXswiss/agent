// U-WEB-work-page-reads (ADR-906 sections 1, 2 and 3; WM-08): what the task page reads from the hub besides the moves -
// the resolutions, the children by rank and a move by anchor, the candidates of a parent, the types a topic offers, the
// names of transitions and resolutions, an archived own type and a former key.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  CHILDREN_SHOWN,
  childrenQuery,
  loadChildren,
  queryPage,
  rankTask,
  selectRowsOf,
} from '../../../src/core/work/children';
import { resolveKey } from '../../../src/core/work/keys';
import { loadResolutionNames, RESOLUTION_KIND, selectMoveNames, selectWorkNames } from '../../../src/core/work/names';
import { defaultOffer, loadOffer, OFFER_MAX, parseOffer, withHeld } from '../../../src/core/work/offer';
import {
  levelIn,
  levelOf,
  ownOf,
  PARENT_LEVEL,
  parentQuery,
  typedKey,
  typedNumber,
} from '../../../src/core/work/parents';
import { ownTypeId } from '../../../src/core/work/naming';
import { loadResolutions, parseResolutions, RESOLUTIONS_MAX } from '../../../src/core/work/resolutions';
import { ownTypes } from '../../../src/core/work/types';
import type { OwnType } from '../../../src/core/store/slices/work';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import { taskRow, taskWorld } from '../tasks/world';
import { names, OWN_TYPE, putSealed, sealed, TOPIC } from './fixtures';

const TASK = '0190f000-0000-7000-8000-00000000a001';

describe('the resolutions', () => {
  it('reads the live ones in the hub order', async () => {
    const body = {
      resolutions: [
        { resolution_id: 'r1', archived_at: null },
        { resolution_id: 'r2', archived_at: '2026-12-01T00:00:00.000Z' },
        { resolution_id: 'r3' },
      ],
    };
    expect(parseResolutions(body)).toEqual(['r1', 'r3']);
    for (const out of [
      null,
      {},
      { resolutions: [null] },
      { resolutions: [{ resolution_id: 4 }] },
      { resolutions: Array.from({ length: RESOLUTIONS_MAX + 1 }, (_, i) => ({ resolution_id: `r${i}` })) },
    ])
      expect(parseResolutions(out)).toBeNull();
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/resolutions`, () => body);
    expect(await loadResolutions(t.context, t.org)).toEqual(['r1', 'r3']);
    t.client.on(`GET /v1/orgs/${t.org}/resolutions`, () => ({}));
    await expect(loadResolutions(t.context, t.org)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('names transitions and resolutions from the sealed profiles, the newest in form winning', async () => {
    const t = await taskWorld();
    expect(selectMoveNames(t.org)(t.store.getState()).resolutions.size).toBe(0);
    putSealed(t.store, t.org, [
      ...names(t.org),
      sealed(t.org, 5, 'workflow.profile', 'wf1', {
        name: 'Review flow',
        statuses: {},
        transitions: { tr1: 'Send to review' },
      }),
      // out of form: no transitions taken, the profile before stays
      sealed(t.org, 6, 'workflow.profile', 'wf2', { name: '', statuses: {} }),
      sealed(t.org, 7, 'workflow.profile', 'wf3', { name: 'Flow', statuses: {}, transitions: { x: '' } }),
      sealed(t.org, 8, 'workflow.profile', 'wf4', { name: 'Flow', statuses: {} }),
      sealed(t.org, 9, RESOLUTION_KIND, 'r1', { name: "Won't do" }),
      sealed(t.org, 10, RESOLUTION_KIND, 'r2', { name: '' }),
      sealed(t.org, 11, RESOLUTION_KIND, 'r3', null),
      sealed(t.org, 12, RESOLUTION_KIND, 'r4', { name: 'Unverified' }, 'pending'),
    ]);
    const found = selectMoveNames(t.org)(t.store.getState());
    expect([...found.transitions]).toEqual([['tr1', 'Send to review']]);
    expect([...found.resolutions]).toEqual([['r1', "Won't do"]]);
    // the same object while the events do not change
    expect(selectMoveNames(t.org)(t.store.getState())).toBe(found);
    // the names of the shared parts stay as they were
    expect(selectWorkNames(t.org)(t.store.getState()).statuses.size).toBe(1);
  });

  it('pulls the names of the resolutions once per sign-in', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    await loadResolutionNames(t.context, t.org);
    await loadResolutionNames(t.context, t.org);
    const pulls = t.client.of(`GET /v1/scopes/${t.org}/events`);
    expect(pulls).toHaveLength(1);
    expect(pulls[0]!.target).toContain('resolution.profile');
  });
});

describe('the children', () => {
  it('reads a page of the children by rank with the hub part of a query, and stores rows and readers', async () => {
    const t = await taskWorld();
    const child = taskRow(t, { task_id: 'c1', parent_id: TASK });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({
      tasks: [child],
      next_before: 'cursor-1',
      readers: [{ task_id: 'c1', children: { total: 0, todo: 0, inProgress: 0, completed: 0 } }],
    }));
    const page = await loadChildren(t.context, t.wg, TASK, null);
    expect(page).toEqual({ ids: ['c1'], next: 'cursor-1' });
    const target = new URL(t.client.calls.at(-1)!.target, 'https://x');
    expect(JSON.parse(target.searchParams.get('query')!)).toEqual({
      where: { field: 'parent', op: '=', value: TASK },
    });
    expect(target.searchParams.get('order')).toBe('rank');
    expect(target.searchParams.get('limit')).toBe(String(CHILDREN_SHOWN));
    expect(target.searchParams.has('before')).toBe(false);
    expect(t.store.getState().tasks.tasks.c1).toBeDefined();
    expect(t.store.getState().readers.byTask.c1).toBeDefined();
    await loadChildren(t.context, t.wg, TASK, 'cursor-1', 200);
    const second = new URL(t.client.calls.at(-1)!.target, 'https://x');
    expect(second.searchParams.get('before')).toBe('cursor-1');
    expect(childrenQuery('x')).toBe('{"where":{"field":"parent","op":"=","value":"x"}}');
  });

  it('ends a list without a cursor, refuses one out of form and writes nothing after a sign-out', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [], next_before: null }));
    expect(await queryPage(t.context, t.wg, { query: '{}', before: null, limit: 5 })).toEqual({ ids: [], next: null });
    expect(new URL(t.client.calls.at(-1)!.target, 'https://x').searchParams.has('order')).toBe(false);
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [{}] }));
    await expect(queryPage(t.context, t.wg, { query: '{}', before: null, limit: 5 })).rejects.toBeInstanceOf(HubError);
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => null);
    await expect(queryPage(t.context, t.wg, { query: '{}', before: null, limit: 5 })).rejects.toBeInstanceOf(HubError);
    const late = taskRow(t, { task_id: 'late' });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => {
      // a sign-out while the read runs
      t.store.reset();
      return { tasks: [late], next_before: null };
    });
    expect((await queryPage(t.context, t.wg, { query: '{}', before: null, limit: 5 })).ids).toEqual(['late']);
    expect(t.store.getState().tasks.tasks.late).toBeUndefined();
  });

  it('keeps the rows of a list as one array while none of them changes', async () => {
    const t = await taskWorld();
    const a = taskRow(t, { task_id: 'a' }) as TaskRow;
    t.store.update('tasks', (state) => ({ ...state, tasks: { ...state.tasks, a } }));
    const select = selectRowsOf(['a', 'missing']);
    const first = select(t.store.getState());
    expect(first).toEqual([a]);
    // another task changes: the same array
    const other = taskRow(t, { task_id: 'other' }) as TaskRow;
    t.store.update('tasks', (state) => ({ ...state, tasks: { ...state.tasks, other } }));
    expect(select(t.store.getState())).toBe(first);
    // its own row changes: a new array
    t.store.update('tasks', (state) => ({ ...state, tasks: { ...state.tasks, a: { ...a, state: 'closed' } } }));
    expect(select(t.store.getState())).not.toBe(first);
    expect(selectRowsOf([])(t.store.getState())).toEqual([]);
  });

  it('moves a child before or after its anchor and stores the moved row', async () => {
    const t = await taskWorld();
    const moved = taskRow(t, { task_id: 'c2' });
    t.client.on('POST /v1/tasks/rank', () => ({ tasks: [moved] }));
    await rankTask(t.context, 'c2', { before: 'c1' });
    await rankTask(t.context, 'c2', { after: 'c3' });
    expect(t.client.of('POST /v1/tasks/rank').map((call) => call.body)).toEqual([
      { task_ids: ['c2'], before_task_id: 'c1' },
      { task_ids: ['c2'], after_task_id: 'c3' },
    ]);
    expect(t.store.getState().tasks.tasks.c2).toBeDefined();
    t.client.on('POST /v1/tasks/rank', () => ({ tasks: [{}] }));
    await expect(rankTask(t.context, 'c2', { before: 'c1' })).rejects.toBeInstanceOf(HubError);
    t.client.on('POST /v1/tasks/rank', () => null);
    await expect(rankTask(t.context, 'c2', { before: 'c1' })).rejects.toBeInstanceOf(HubError);
  });

  it('writes nothing into the store when the move answers after a sign-out', async () => {
    const t = await taskWorld();
    const late = taskRow(t, { task_id: 'late' });
    t.client.on('POST /v1/tasks/rank', () => {
      // a sign-out while the move runs
      t.store.reset();
      return { tasks: [late] };
    });
    await rankTask(t.context, 'late', { before: 'c1' });
    expect(t.store.getState().tasks.tasks.late).toBeUndefined();
  });
});

describe('the parents a task may take', () => {
  const own: Record<string, OwnType> = {
    e1: { level: 'epic', icon: 'feature', color: null },
    s1: { level: 'standard', icon: 'research', color: 'purple' },
    s2: { level: 'standard', icon: 'spike', color: null, archived: true },
  };

  it('knows the level of a task and the level of its parent', async () => {
    const t = await taskWorld();
    const row = (fields: Record<string, unknown>) => taskRow(t, fields);
    expect(levelOf(row({}), null)).toBe('standard');
    expect(levelOf(row({ issue_type: 'epic' }), null)).toBe('epic');
    expect(levelOf(row({ issue_type: 'subtask' }), null)).toBe('subtask');
    expect(levelOf(row({ issue_type: 'custom', type_id: 'e1' }), own.e1!)).toBe('epic');
    expect(levelOf(row({ issue_type: 'custom', type_id: 'x' }), null)).toBe('standard');
    expect(levelOf(row({ issue_type: 'custom' }), { level: 'odd', icon: 'task', color: null })).toBe('standard');
    expect(PARENT_LEVEL).toEqual({ epic: null, standard: 'epic', subtask: 'standard' });
    // the own type a row names, among the organization's own types
    expect(ownTypeId(row({ issue_type: 'custom', type_id: 'e1' }))).toBe('e1');
    expect(ownTypeId(row({ issue_type: 'custom', type_id: null }))).toBeNull();
    expect(ownTypeId(row({ issue_type: 'task', type_id: 'e1' }))).toBeNull();
    expect(ownOf(own, 'e1')).toBe(own.e1);
    expect(ownOf(own, 'unknown')).toBeNull();
    expect(ownOf(own, null)).toBeNull();
    expect(levelIn(row({ issue_type: 'custom', type_id: 'e1' }), own)).toBe('epic');
    expect(levelIn(row({ issue_type: 'bug' }), own)).toBe('standard');
  });

  it('asks the hub for the tasks one level above other than the task, with a number where one is typed', () => {
    expect(JSON.parse(parentQuery(TASK, 'epic', {}))).toEqual({
      where: {
        and: [
          { field: 'task', op: '!=', value: TASK },
          { field: 'type', op: 'in', values: ['epic'] },
        ],
      },
    });
    expect(JSON.parse(parentQuery(TASK, 'standard', own, 12))).toEqual({
      where: {
        and: [
          { field: 'task', op: '!=', value: TASK },
          {
            or: [
              { field: 'type', op: 'in', values: ['story', 'task', 'bug'] },
              {
                and: [
                  { field: 'type', op: '=', value: 'custom' },
                  { field: 'own_type', op: 'in', values: ['s1', 's2'] },
                ],
              },
            ],
          },
          { field: 'number', op: '=', value: 12 },
        ],
      },
    });
  });

  it('reads a number and a key the person typed', () => {
    expect(typedNumber('12')).toBe(12);
    expect(typedNumber(' #7 ')).toBe(7);
    expect(typedNumber('0')).toBeNull();
    expect(typedNumber('PAY-1')).toBeNull();
    expect(typedNumber('9999999999999999')).toBeNull();
    expect(typedKey('pay-12')).toEqual({ prefix: 'PAY', number: 12 });
    expect(typedKey(' SEC-007 ')).toEqual({ prefix: 'SEC', number: 7 });
    expect(typedKey('12')).toBeNull();
    expect(typedKey('a word')).toBeNull();
  });
});

describe('the types a topic offers', () => {
  const own: Record<string, OwnType> = {
    a1: { level: 'standard', icon: 'research', color: null },
    a2: { level: 'standard', icon: 'spike', color: null, archived: true },
    a3: { level: 'epic', icon: 'feature', color: null },
  };
  const BUILT = ['epic', 'story', 'task', 'bug', 'subtask'].map((type) => ({ issue_type: type, type_id: null }));

  it('offers the five built-in types and the live own types where a topic has no list', () => {
    expect(defaultOffer(own)).toEqual([
      ...BUILT,
      { issue_type: 'custom', type_id: 'a3' },
      { issue_type: 'custom', type_id: 'a1' },
    ]);
  });

  it('offers the entries of a list that are not hidden, and no list where it offers only archived own types', () => {
    const topic = (listed: boolean, types: unknown[]) => ({ topic: { topic_id: TOPIC, listed, types } });
    expect(
      parseOffer(
        topic(true, [
          { issue_type: 'story', type_id: null, hidden: false },
          { issue_type: 'bug', type_id: null, hidden: true },
          { issue_type: 'custom', type_id: 'a1', hidden: false },
        ]),
        own,
      ),
    ).toEqual([
      { issue_type: 'story', type_id: null },
      { issue_type: 'custom', type_id: 'a1' },
    ]);
    expect(parseOffer(topic(false, []), own)).toBeNull();
    expect(parseOffer(topic(true, [{ issue_type: 'custom', type_id: 'a2', hidden: false }]), own)).toBeNull();
    for (const out of [
      null,
      { topic: { listed: 'yes', types: [] } },
      topic(
        true,
        Array.from({ length: OFFER_MAX + 1 }, () => ({ issue_type: 'task', type_id: null, hidden: false })),
      ),
      topic(true, [null]),
      topic(true, [{ issue_type: 'odd', hidden: false }]),
      topic(true, [{ issue_type: 'task', hidden: 'no' }]),
      topic(true, [{ issue_type: 'custom', type_id: null, hidden: false }]),
      topic(true, [{ issue_type: 'task', type_id: 'a1', hidden: false }]),
    ])
      expect(() => parseOffer(out, own)).toThrow(HubError);
  });

  it('reads a topic list, falls back to the built-in offer, and keeps the type a task holds', async () => {
    const t = await taskWorld();
    expect(await loadOffer(t.context, t.org, null, {})).toEqual(BUILT);
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({
      topic: { listed: true, types: [{ issue_type: 'bug', type_id: null, hidden: false }] },
    }));
    expect(await loadOffer(t.context, t.org, TOPIC, {})).toEqual([{ issue_type: 'bug', type_id: null }]);
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({ topic: { listed: false, types: [] } }));
    expect(await loadOffer(t.context, t.org, TOPIC, {})).toEqual(BUILT);
    const bug = [{ issue_type: 'bug', type_id: null }];
    expect(withHeld(bug, { issue_type: 'bug', type_id: null })).toEqual(bug);
    expect(withHeld(bug, { issue_type: 'custom', type_id: 'a2' })).toEqual([
      { issue_type: 'custom', type_id: 'a2' },
      ...bug,
    ]);
  });
});

describe('what the shared reads add for the task page', () => {
  it('marks an archived own type', () => {
    const types = ownTypes({
      types: [
        { type_id: 'a', level: 'standard', icon: 'task', color: null, archived_at: null },
        { type_id: 'b', level: 'standard', icon: 'task', color: null, archived_at: '2026-12-01T00:00:00.000Z' },
      ],
    })!;
    expect(types.a).toEqual({ level: 'standard', icon: 'task', color: null });
    expect(types.b).toEqual({ level: 'standard', icon: 'task', color: null, archived: true });
  });

  it('says a key is a former one: a number from before a move, or a former prefix of its topic', async () => {
    const t = await taskWorld();
    putSealed(t.store, t.org, names(t.org));
    const found = selectWorkNames(t.org)(t.store.getState());
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/9`, () => ({ task_id: 'task-9', current: true }));
    expect(await resolveKey(t.context, t.org, found, 'SEC', 9)).toEqual({ status: 'found', task: 'task-9' });
    expect(await resolveKey(t.context, t.org, found, 'OPS', 9)).toEqual({
      status: 'found',
      task: 'task-9',
      former: true,
    });
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/9`, () => ({ task_id: 'task-9', current: false }));
    expect(await resolveKey(t.context, t.org, found, 'SEC', 9)).toEqual({
      status: 'found',
      task: 'task-9',
      former: true,
    });
    expect(OWN_TYPE).toBeTypeOf('string');
  });
});
