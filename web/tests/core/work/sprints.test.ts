// U-WEB-work-sprints (ADR-906 section 4; WM-21): sprints, the backlog and story points in the web client - the hub's
// answers in their form or none (a sprint, its health, the backlog, a part of it, the sprints of a board), the address
// of each read, the rows and readers in the store (never after a sign-out), the acts on a sprint and their bodies, the
// planning write, the points as typed, the sealed names, the days of a start and the hub's refusals the pages name.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { openEvent } from '../../../src/core/crypto/event';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { epochKey, ORG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import { boardViewOf } from '../../../src/core/work/board';
import { selectReader } from '../../../src/core/work/reader';
import {
  archiveSprint,
  backlogOf,
  backlogPageOf,
  backlogPath,
  backlogTasksPath,
  checkedGoal,
  checkedSprintName,
  completeSprint,
  createSprint,
  followsParent,
  healthOf,
  isSprintId,
  loadBacklog,
  loadBacklogTasks,
  loadOpenSprints,
  loadSprint,
  planTask,
  pointsOf,
  readSprintNames,
  sprintDaysProblem,
  sprintOf,
  sprintOfRow,
  sprintPath,
  sprintProfile,
  sprintRefusal,
  sprintsOf,
  sprintsPath,
  startSprint,
  typedPoints,
  writeSprintProfile,
} from '../../../src/core/work/sprints';
import { taskRow, taskWorld, type TaskWorld } from '../tasks/world';
import { putSealed, sealed, TOPIC } from './fixtures';

const BOARD = '0190f000-0000-7000-8000-00000000b001';
const SPRINT_1 = '0190f000-0000-7000-8000-00000000c001';
const SPRINT_2 = '0190f000-0000-7000-8000-00000000c002';
const SPRINT_3 = '0190f000-0000-7000-8000-00000000c003';
const A = '0190f000-0000-7000-8000-00000000a001';
const B = '0190f000-0000-7000-8000-00000000a002';
const C = '0190f000-0000-7000-8000-00000000a003';

function board(): Record<string, unknown> {
  return {
    board_id: BOARD,
    topic_id: TOPIC,
    computed: false,
    mode: 'scrum',
    swimlane: 'none',
    position: 0,
    version: 1,
    created_by: null,
    created_at: null,
    updated_by: null,
    updated_at: null,
    archived_at: null,
    columns: [{ column_id: 'c', statuses: ['todo'], wip_max: null, archived_at: null }],
    unmapped: [],
    estimate_unit: 'points',
  };
}

function sprint(id: string, number: number, state: string, overrides: Record<string, unknown> = {}) {
  return {
    sprint_id: id,
    board_id: BOARD,
    number,
    state,
    start_date: state === 'planned' ? null : '2026-12-01',
    end_date: state === 'planned' ? null : '2026-12-14',
    started_at: null,
    started_by: null,
    completed_at: null,
    completed_by: null,
    created_at: '2026-11-30T10:00:00.000Z',
    created_by: null,
    archived_at: null,
    archived_by: null,
    ...overrides,
  };
}

const health = {
  sprint_id: SPRINT_1,
  state: 'active',
  unit: 'points',
  estimate: { total: 13, todo: 5, inProgress: 3, completed: 5 },
  tasks: { total: 4, todo: 2, inProgress: 1, completed: 1 },
  days: { total: 14, elapsed: 3, remaining: 11 },
};

/** The hub's backlog: the active sprint with A, a planned one with none, the backlog proper with B and C. */
function backlog(t: TaskWorld, overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    board: board(),
    sprints: [
      { sprint: sprint(SPRINT_1, 1, 'active'), count: 1, estimate: 3, tasks: [taskRow(t, { task_id: A })] },
      { sprint: sprint(SPRINT_2, 2, 'planned'), count: 0, estimate: 0, tasks: [] },
    ],
    backlog: { count: 2, estimate: 8, more: false, tasks: [taskRow(t, { task_id: B }), taskRow(t, { task_id: C })] },
    sprints_planned: 1,
    readers: [{ task_id: B, overdue: true }],
    ...overrides,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('a sprint and its health', () => {
  it('are read in their form, and another form is no answer', () => {
    expect(sprintOf(sprint(SPRINT_1, 1, 'active'))).toEqual({
      id: SPRINT_1,
      board: BOARD,
      number: 1,
      state: 'active',
      start: '2026-12-01',
      end: '2026-12-14',
      archived: false,
    });
    expect(sprintOf(sprint(SPRINT_2, 2, 'planned', { archived_at: '2026-12-02T00:00:00.000Z' }))?.archived).toBe(true);
    for (const bad of [
      sprint(SPRINT_1, 0, 'active'),
      sprint(SPRINT_1, 1, 'running'),
      sprint(SPRINT_1, 1, 'active', { start_date: '1 Dec' }),
      { ...sprint(SPRINT_1, 1, 'active'), sprint_id: 7 },
      null,
    ]) {
      expect(sprintOf(bad)).toBeNull();
    }
    expect(healthOf(health)).toMatchObject({ sprint: SPRINT_1, unit: 'points', days: { elapsed: 3 } });
    expect(healthOf({ ...health, days: null })?.days).toBeNull();
    expect(healthOf({ ...health, unit: 'hours' })).toBeNull();
    expect(healthOf({ ...health, tasks: { total: 1 } })).toBeNull();
    for (const bad of [
      null,
      { ...health, sprint_id: 7 },
      { ...health, state: 'running' },
      { ...health, unit: null },
      { ...health, estimate: null },
      { ...health, days: 14 },
      { ...health, days: { total: 14, elapsed: 3 } },
    ]) {
      expect([bad, healthOf(bad)]).toEqual([bad, null]);
    }
  });

  it("is the board's: the view answers the health of the sprint shown, null without one, and no view in another form", () => {
    const view = (sprintHealth: unknown) => ({
      board: board(),
      sprint: { sprint_id: SPRINT_1 },
      columns: [],
      summary: { total: 0, estimate: 0, by_category: { todo: 0, inProgress: 0, completed: 0 }, sprint: sprintHealth },
    });
    expect(boardViewOf(view(health))?.health?.sprint).toBe(SPRINT_1);
    expect(boardViewOf(view(null))?.health).toBeNull();
    expect(boardViewOf(view({ sprint_id: SPRINT_1 }))).toBeNull();
  });

  it('is named by an ID of the hub in an address, and read by its route', async () => {
    expect(isSprintId(SPRINT_1)).toBe(true);
    expect(isSprintId('Sprint 1')).toBe(false);
    expect(isSprintId(null)).toBe(false);
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/sprints/${SPRINT_1}`, () => ({ sprint: sprint(SPRINT_1, 4, 'closed') }));
    expect((await loadSprint(t.context, t.org, SPRINT_1)).number).toBe(4);
  });
});

describe('the backlog', () => {
  it('is read in its form: the sprints with their counts, estimates and first tasks, then the backlog proper', () => {
    const empty = {
      board: board(),
      sprints: [{ sprint: sprint(SPRINT_2, 2, 'planned'), count: 0, estimate: 0, tasks: [] }],
      backlog: { count: 1200, estimate: 0, more: true, tasks: [] },
      sprints_planned: 1,
      readers: [],
    };
    expect(backlogOf(empty)).toMatchObject({
      sprints: [{ sprint: { id: SPRINT_2 }, count: 0, ids: [] }],
      backlog: { count: 1200, more: true, ids: [] },
      sprintsPlanned: 1,
    });
    expect(
      backlogOf({ ...empty, sprints: [{ sprint: sprint(SPRINT_2, 0, 'planned'), count: 0, estimate: 0, tasks: [] }] }),
    ).toBeNull();
    expect(backlogOf({ ...empty, board: null })).toBeNull();
    const { sprint: planned, ...rest } = empty.sprints[0]!;
    for (const bad of [
      null,
      { ...empty, sprints: ['a sprint'] },
      { ...empty, sprints: [{ ...rest, sprint: planned, tasks: [7] }] },
    ]) {
      expect(backlogOf(bad)).toBeNull();
    }
  });

  it('puts its tasks and readers into the store, writes nothing after a sign-out, and fails on another form', async () => {
    const t = await taskWorld();
    const path = `GET /v1/orgs/${t.org}/boards/${BOARD}/backlog`;
    t.client.on(path, () => backlog(t));
    const found = await loadBacklog(t.context, t.org, BOARD, null);
    expect(found).not.toHaveProperty('rows');
    expect(found.sprints.map((item) => [item.sprint.id, item.count, item.estimate, item.ids])).toEqual([
      [SPRINT_1, 1, 3, [A]],
      [SPRINT_2, 0, 0, []],
    ]);
    expect(found.backlog).toEqual({ count: 2, estimate: 8, more: false, ids: [B, C] });
    expect(t.store.getState().tasks.tasks[C]?.task_id).toBe(C);
    expect(selectReader(B)(t.store.getState())).toEqual({ status: 'ready', reader: { task_id: B, overdue: true } });
    const later = await taskWorld();
    later.client.on(`GET /v1/orgs/${later.org}/boards/${BOARD}/backlog`, () => {
      later.store.reset();
      return backlog(later);
    });
    await loadBacklog(later.context, later.org, BOARD, null);
    expect(later.store.getState().tasks.tasks[A]).toBeUndefined();
    t.client.on(path, () => backlog(t, { sprints_planned: -1 }));
    await expect(loadBacklog(t.context, t.org, BOARD, null)).rejects.toMatchObject({ code: 'unavailable' });
    t.client.on(path, () => backlog(t, { backlog: { count: 1, estimate: 0, tasks: [] } }));
    await expect(loadBacklog(t.context, t.org, BOARD, null)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('reads one part page by page in its form', async () => {
    const t = await taskWorld();
    const path = `GET /v1/orgs/${t.org}/boards/${BOARD}/backlog/tasks`;
    t.client.on(path, () => ({
      tasks: [taskRow(t, { task_id: B })],
      readers: [],
      next_cursor: B,
      total: 120,
      estimate: 40,
      more: false,
    }));
    const page = await loadBacklogTasks(t.context, t.org, BOARD, { sprint: SPRINT_1, cursor: A, limit: 50 });
    expect(page).toEqual({ ids: [B], next: B, total: 120, estimate: 40, more: false });
    const target = t.client.of(path)[0]!.target;
    expect(new URLSearchParams(target.split('?')[1]).get('sprint')).toBe(SPRINT_1);
    expect(backlogPageOf({ tasks: [], next_cursor: 'no cursor!', total: 0, estimate: 0, more: false })).toBeNull();
    expect(backlogPageOf(null)).toBeNull();
    expect(backlogPageOf({ tasks: 'none', next_cursor: null, total: 0, estimate: 0, more: false })).toBeNull();
    // without a number of tasks the hub's own page size holds
    expect(await loadBacklogTasks(t.context, t.org, BOARD, { sprint: null })).toMatchObject({ ids: [B] });
    expect(new URLSearchParams(t.client.of(path)[1]!.target.split('?')[1]).has('limit')).toBe(false);
    t.client.on(path, () => ({ tasks: [] }));
    await expect(loadBacklogTasks(t.context, t.org, BOARD, { sprint: null })).rejects.toMatchObject({
      code: 'unavailable',
    });
  });

  it('writes no page of a part into the store after a sign-out', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/boards/${BOARD}/backlog/tasks`, () => {
      const rows = [taskRow(t, { task_id: B })];
      t.store.reset();
      return { tasks: rows, readers: [], next_cursor: null, total: 1, estimate: 0, more: false };
    });
    expect((await loadBacklogTasks(t.context, t.org, BOARD, { sprint: null })).ids).toEqual([B]);
    expect(t.store.getState().tasks.tasks[B]).toBeUndefined();
  });

  it('names the board, the part, the query, the page and the zone it is read for', () => {
    expect(backlogPath('o 1', BOARD, null, null)).toBe(`/v1/orgs/o%201/boards/${BOARD}/backlog`);
    expect(backlogPath('o', BOARD, 'q', 'UTC')).toBe(`/v1/orgs/o/boards/${BOARD}/backlog?query=q&tz=UTC`);
    expect(backlogTasksPath('o', BOARD, { sprint: null, cursor: 'c1', limit: 50 }, null)).toBe(
      `/v1/orgs/o/boards/${BOARD}/backlog/tasks?cursor=c1&limit=50`,
    );
    expect(sprintsPath('o', BOARD, 'planned', 20)).toBe(`/v1/orgs/o/boards/${BOARD}/sprints?state=planned&limit=20`);
    expect(sprintPath('o', SPRINT_1)).toBe(`/v1/orgs/o/sprints/${SPRINT_1}`);
    expect(sprintPath('o', SPRINT_1, 'start')).toBe(`/v1/orgs/o/sprints/${SPRINT_1}/start`);
  });
});

describe('the open sprints of a board', () => {
  it('are its active sprint, then its planned ones by number, in two bounded reads', async () => {
    const t = await taskWorld();
    const path = `GET /v1/orgs/${t.org}/boards/${BOARD}/sprints`;
    t.client.on(path, (_body, target) =>
      target.includes('state=active')
        ? { sprints: [sprint(SPRINT_1, 1, 'active')], next_before: null, total: 1 }
        : {
            sprints: [sprint(SPRINT_3, 3, 'planned'), sprint(SPRINT_2, 2, 'planned')],
            next_before: null,
            total: 2,
          },
    );
    const found = await loadOpenSprints(t.context, t.org, BOARD);
    expect(found.map((item) => item.id)).toEqual([SPRINT_1, SPRINT_2, SPRINT_3]);
    expect(
      t.client
        .of(path)
        .map((call) => call.target.split('?')[1])
        .sort(),
    ).toEqual(['state=active&limit=1', 'state=planned&limit=20']);
    expect(sprintsOf({ sprints: [sprint(SPRINT_1, 0, 'active')] })).toBeNull();
    t.client.on(path, () => null);
    await expect(loadOpenSprints(t.context, t.org, BOARD)).rejects.toMatchObject({ code: 'unavailable' });
  });
});

describe('the acts on a sprint', () => {
  it('create a planned sprint under the ID of the client, start it with its days, complete and archive it', async () => {
    const t = await taskWorld();
    const base = `/v1/orgs/${t.org}/sprints/${SPRINT_2}`;
    t.client.on(`PUT ${base}`, () => ({ sprint: sprint(SPRINT_2, 2, 'planned') }));
    t.client.on(`POST ${base}/start`, () => ({ sprint: sprint(SPRINT_2, 2, 'active') }));
    t.client.on(`POST ${base}/complete`, () => ({ sprint: sprint(SPRINT_2, 2, 'closed'), moved: 3, to_backlog: 1 }));
    t.client.on(`POST ${base}/archive`, () => ({ sprint: sprint(SPRINT_2, 2, 'planned'), to_backlog: 2 }));
    expect((await createSprint(t.context, t.org, BOARD, SPRINT_2)).state).toBe('planned');
    expect(t.client.of(`PUT ${base}`)[0]!.body).toEqual({ board_id: BOARD });
    await startSprint(t.context, t.org, SPRINT_2, '2026-12-24', '2027-01-06');
    expect(t.client.of(`POST ${base}/start`)[0]!.body).toEqual({ start_date: '2026-12-24', end_date: '2027-01-06' });
    expect(await completeSprint(t.context, t.org, SPRINT_2, SPRINT_3)).toMatchObject({ moved: 3, toBacklog: 1 });
    await completeSprint(t.context, t.org, SPRINT_2, null);
    expect(t.client.of(`POST ${base}/complete`).map((call) => call.body)).toEqual([{ to_sprint_id: SPRINT_3 }, {}]);
    expect((await archiveSprint(t.context, t.org, SPRINT_2)).toBacklog).toBe(2);
    // an answer without its counts, or without its sprint, is none
    t.client.on(`POST ${base}/complete`, () => ({ sprint: sprint(SPRINT_2, 2, 'closed') }));
    await expect(completeSprint(t.context, t.org, SPRINT_2, null)).rejects.toMatchObject({ code: 'unavailable' });
    t.client.on(`POST ${base}/archive`, () => ({ sprint: sprint(SPRINT_2, 2, 'planned') }));
    await expect(archiveSprint(t.context, t.org, SPRINT_2)).rejects.toMatchObject({ code: 'unavailable' });
    for (const answer of [null, { sprint: null }]) {
      t.client.on(`PUT ${base}`, () => answer);
      await expect(createSprint(t.context, t.org, BOARD, SPRINT_2)).rejects.toMatchObject({ code: 'unavailable' });
    }
  });

  it("name the hub's refusals the pages say in their own words", () => {
    const quota = (scope: string) => new HubError('quota_exceeded', 413, { quota: { scope, limit: 50, used: 50 } });
    expect(sprintRefusal(quota('sprint'))).toBe('capacity');
    // the bound of a board's sprints is no full sprint
    expect(sprintRefusal(quota('board'))).toBeNull();
    // the same answer for a sub-task that follows its parent and for a sprint that no longer takes tasks
    const sprintInvalid = new HubError('request_invalid', 400, { pointers: ['/sprint_id'] });
    expect(sprintRefusal(sprintInvalid, true)).toBe('parent');
    expect(sprintRefusal(sprintInvalid, false)).toBe('closed');
    expect(sprintRefusal(sprintInvalid)).toBe('closed');
    expect(sprintRefusal(new HubError('conflict', 409, { reason: 'sprint_active' }))).toBe('active');
    expect(sprintRefusal(new HubError('conflict', 409, { reason: 'state' }))).toBe('state');
    // a start of a sprint, or of a board, archived meanwhile (`start_sprint` of `agent_hub.workplan.store`)
    expect(sprintRefusal(new HubError('conflict', 409, { reason: 'archived' }))).toBe('archived');
    expect(sprintRefusal(new HubError('request_invalid', 400, { pointers: ['/points'] }))).toBeNull();
    expect(sprintRefusal(new Error('offline'))).toBeNull();
  });

  it('tell a task that follows its parent into its sprint: a sub-task with a parent, as the hub judges it', () => {
    const row = (fields: Record<string, unknown>) => ({ task_id: A, ...fields }) as never;
    const PARENT = '0190f000-0000-7000-8000-00000000a0f1';
    expect(followsParent(row({ issue_type: 'subtask', parent_id: PARENT }), null)).toBe(true);
    expect(followsParent(row({ issue_type: 'subtask', parent_id: null }), null)).toBe(false);
    expect(followsParent(row({ issue_type: 'story', parent_id: PARENT }), null)).toBe(false);
    expect(
      followsParent(row({ issue_type: 'custom', type_id: 'own', parent_id: PARENT }), { level: 'subtask' } as never),
    ).toBe(true);
  });

  it('take days the hub takes: both, the end not before the start, at most 366 days', () => {
    expect(sprintDaysProblem('2026-12-24', '2027-01-06')).toBeNull();
    expect(sprintDaysProblem('2026-12-24', '2026-12-24')).toBeNull();
    expect(sprintDaysProblem('', '2027-01-06')).toBe('missing');
    expect(sprintDaysProblem('2026-12-24', '2026-12-23')).toBe('order');
    expect(sprintDaysProblem('2026-01-01', '2027-01-01')).toBeNull();
    expect(sprintDaysProblem('2026-01-01', '2027-01-02')).toBe('long');
  });
});

describe('planning and story points', () => {
  it('plan a task into a sprint or the backlog with one write of its fields', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: A });
    const path = `PUT /v1/tasks/${A}/fields`;
    t.client.on(path, () => ({ task: { ...row, sprint_id: SPRINT_1 } }));
    await planTask(t.context, row, SPRINT_1);
    await planTask(t.context, row, null);
    expect(t.client.of(path).map((call) => (call.body as Record<string, unknown>).sprint_id)).toEqual([SPRINT_1, null]);
  });

  it("read a row's sprint and points, and take points as typed", () => {
    const row = { task_id: A, sprint_id: SPRINT_1, points: 8 } as never;
    expect(sprintOfRow(row)).toBe(SPRINT_1);
    expect(pointsOf(row)).toBe(8);
    expect(sprintOfRow({ task_id: A } as never)).toBeNull();
    expect(pointsOf({ task_id: A, points: 1000 } as never)).toBeNull();
    expect(typedPoints('')).toBeNull();
    expect(typedPoints(' 13 ')).toBe(13);
    expect(typedPoints('0')).toBe(0);
    expect(typedPoints('1000')).toBeUndefined();
    expect(typedPoints('2.5')).toBeUndefined();
    expect(typedPoints('-1')).toBeUndefined();
  });

  it('take a name of one line of at most 60 characters and a goal of at most 1000', () => {
    expect(checkedSprintName('  Launch  ')).toBe('Launch');
    expect(checkedSprintName('')).toBeNull();
    expect(checkedSprintName('a\nb')).toBeNull();
    expect(checkedSprintName('x'.repeat(61))).toBeNull();
    expect(checkedGoal('')).toBe('');
    expect(checkedGoal('x'.repeat(1001))).toBeNull();
  });
});

describe('the sealed name and goal of a sprint', () => {
  const KIND = 'sprint.profile';
  const profileOf = (t: TaskWorld) => sprintProfile(t.store.getState().events[t.org], SPRINT_1);

  it('are the newest ones in their form; a body out of it is none, and one this browser cannot open is locked', async () => {
    expect(sprintProfile(undefined, SPRINT_1)).toEqual({ kind: 'none' });
    const t = await taskWorld();
    let seq = 0;
    const newest = (body: unknown) => putSealed(t.store, t.org, [sealed(t.org, (seq += 1), KIND, SPRINT_1, body)]);
    for (const bad of [
      'Refunds',
      { goal: 'No name' },
      { name: 'a\nb' },
      { name: 'Refunds', color: 'red' },
      { name: 'Refunds', goal: '' },
      { name: 'Refunds', goal: 'x'.repeat(1001) },
    ]) {
      newest(bad);
      expect(profileOf(t)).toEqual({ kind: 'none' });
    }
    newest({ name: 'Refunds' });
    expect(profileOf(t)).toEqual({ kind: 'named', name: 'Refunds', goal: null });
    newest({ name: 'Refunds', goal: 'Within a day' });
    expect(profileOf(t)).toEqual({ kind: 'named', name: 'Refunds', goal: 'Within a day' });
    const entry = sealed(t.org, 100, KIND, SPRINT_1, null, 'locked');
    (entry.event as { header: Record<string, unknown> }).header.ref = SPRINT_1;
    putSealed(t.store, t.org, [entry]);
    expect(profileOf(t)).toEqual({ kind: 'locked' });
  });

  it('are read to the start, and sealed for the organization with the goal only where there is one', async () => {
    const t = await taskWorld();
    const read = `GET /v1/scopes/${t.org}/events`;
    t.client.on(read, () => ({ events: [], next_before: null }));
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.org, scope_seq: 9000 }] }));
    await readSprintNames(t.context, t.org);
    expect(t.client.of(read).length).toBeGreaterThan(0);
    await writeSprintProfile(t.context, t.org, SPRINT_1, 'Refunds', 'Within a day');
    await writeSprintProfile(t.context, t.org, SPRINT_2, 'Payouts', '');
    const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
    const bodies = await Promise.all(
      t.client.of('POST /v1/events').map(async (call) => {
        const { event } = (call.body as { events: { event: unknown }[] }).events[0]!;
        return JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig)))) as unknown;
      }),
    );
    expect(bodies).toEqual([{ name: 'Refunds', goal: 'Within a day' }, { name: 'Payouts' }]);
  });
});
