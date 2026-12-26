// U-WEB-work-board (ADR-906 section 3; WM-20): the status board of a topic in the web client - the hub's answers in
// their form or none (the boards of a topic, the board it computes, a column's cards, the lanes), the address of each
// read (lane, query, sprint, cursor, page, the reader's zone), the rows and readers in the store (never after a
// sign-out), the sealed names and quick filters of a board, the status and the rank a drop on a column writes, and the
// text of the quick filters a person switched on.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { selectReader } from '../../../src/core/work/reader';
import {
  BOARD_KIND,
  boardOf,
  boardsOf,
  boardViewOf,
  boardsPath,
  cardsOf,
  cardsPath,
  CARDS_PAGE,
  CARDS_SHOWN,
  columnName,
  dropFields,
  dropOnColumn,
  isRankTarget,
  lanesOf,
  lanesPath,
  LANES_PAGE,
  loadBoards,
  loadBoardView,
  loadColumnCards,
  loadLanes,
  parseBoardProfile,
  quickFilterText,
  rankTarget,
  rankOf,
  selectBoardProfiles,
  shownFilters,
  viewPath,
} from '../../../src/core/work/board';
import { taskRow, taskWorld, type TaskWorld } from '../tasks/world';
import { putSealed, sealed, setSwitch, STATUS, TOPIC } from './fixtures';

const BOARD = '0190f000-0000-7000-8000-00000000b001';
const COLUMN_A = '0190f000-0000-7000-8000-00000000b101';
const COLUMN_B = '0190f000-0000-7000-8000-00000000b102';
const OTHER_STATUS = '0190f000-0000-7000-8000-00000000f102';
const FILTER_1 = '0190f000-0000-7000-8000-00000000b201';
const FILTER_2 = '0190f000-0000-7000-8000-00000000b202';
const A = '0190f000-0000-7000-8000-00000000a001';
const B = '0190f000-0000-7000-8000-00000000a002';
const C = '0190f000-0000-7000-8000-00000000a003';

/** A stored board of the hub with two columns: To do (default status) with a limit, and two own statuses. */
function board(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    board_id: BOARD,
    topic_id: TOPIC,
    computed: false,
    mode: 'kanban',
    swimlane: 'assignee',
    position: 0,
    version: 3,
    created_by: null,
    created_at: null,
    updated_by: null,
    updated_at: null,
    archived_at: null,
    columns: [
      { column_id: COLUMN_A, statuses: ['todo'], wip_max: 2, archived_at: null },
      { column_id: COLUMN_B, statuses: [STATUS, OTHER_STATUS], wip_max: null, archived_at: null },
    ],
    unmapped: ['completed'],
    estimate_unit: 'tasks',
    ...overrides,
  };
}

/** The hub's view of the board: A and B in the first column (over its limit), C in the second; two lanes. */
function view(t: TaskWorld, overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    board: board(),
    sprint: null,
    columns: [
      {
        column_id: COLUMN_A,
        statuses: ['todo'],
        wip_max: 2,
        count: 2,
        wip_count: 3,
        over_limit: true,
        estimate: 2,
        cards: [taskRow(t, { task_id: A }), taskRow(t, { task_id: B })],
      },
      {
        column_id: COLUMN_B,
        statuses: [STATUS, OTHER_STATUS],
        wip_max: null,
        count: 14,
        wip_count: 14,
        over_limit: false,
        estimate: 14,
        cards: [taskRow(t, { task_id: C })],
      },
    ],
    summary: { total: 16, estimate: 16, by_category: { todo: 2, inProgress: 14, completed: 0 }, sprint: null },
    readers: [
      { task_id: A, overdue: true },
      { task_id: C, overdue: false },
    ],
    lanes: [
      { key: '0190f000-0000-7000-8000-0000000000u1', count: 9 },
      { key: 'none', count: 7 },
    ],
    lanes_total: 12,
    ...overrides,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('the bounds of the page', () => {
  it('shows the first ten cards of a column and pages its full list by 50, the lanes by 50', () => {
    expect(CARDS_SHOWN).toBe(10);
    expect(CARDS_PAGE).toBe(50);
    expect(LANES_PAGE).toBe(50);
    expect(BOARD_KIND).toBe('board.profile');
  });
});

describe("the hub's boards of a topic", () => {
  it('are read in their form: each board with its columns, mode, swimlane, version and unit', () => {
    const found = boardOf(board())!;
    expect(found).toEqual({
      id: BOARD,
      topic: TOPIC,
      computed: false,
      mode: 'kanban',
      swimlane: 'assignee',
      version: 3,
      archived: false,
      estimateUnit: 'tasks',
      columns: [
        { id: COLUMN_A, statuses: ['todo'], wipMax: 2, archived: false },
        { id: COLUMN_B, statuses: [STATUS, OTHER_STATUS], wipMax: null, archived: false },
      ],
    });
    const list = boardsOf({
      boards: [board(), board({ board_id: `default-${TOPIC}`, computed: true })],
      live: 1,
      archived: 0,
    })!;
    expect(list.boards.map((item) => item.id)).toEqual([BOARD, `default-${TOPIC}`]);
    expect(list.live).toBe(1);
  });

  it('are no answer in any other form', () => {
    for (const bad of [
      null,
      [],
      board({ board_id: 5 }),
      board({ mode: 'list' }),
      board({ swimlane: 'label' }),
      board({ version: -1 }),
      board({ columns: null }),
      board({ columns: [{ column_id: COLUMN_A, statuses: 'todo', wip_max: null, archived_at: null }] }),
      board({ columns: [{ column_id: COLUMN_A, statuses: ['todo'], wip_max: 0, archived_at: null }] }),
      board({ columns: [{ column_id: COLUMN_A, statuses: ['doing'], wip_max: null, archived_at: null }] }),
      board({ estimate_unit: 'hours' }),
      board({ topic_id: null }),
      board({ computed: 'yes' }),
      board({ archived_at: 5 }),
      board({ columns: [{ column_id: '', statuses: ['todo'], wip_max: null, archived_at: null }] }),
      board({ columns: [{ column_id: COLUMN_A, statuses: ['todo'], wip_max: null, archived_at: 5 }] }),
    ]) {
      expect(boardOf(bad)).toBeNull();
    }
    expect(boardsOf({ boards: [], live: 0, archived: 0 })).toBeNull();
    expect(boardsOf({ boards: [board({ mode: 5 })], live: 1, archived: 0 })).toBeNull();
    expect(boardsOf({ boards: [board()], live: -1, archived: 0 })).toBeNull();
  });

  it('are read from the hub, and another form is no answer', async () => {
    const t = await taskWorld();
    const path = `GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`;
    t.client.on(path, () => ({ boards: [board()], live: 1, archived: 2 }));
    const found = await loadBoards(t.context, t.org, TOPIC);
    expect(found.boards.map((item) => item.id)).toEqual([BOARD]);
    expect(found.archived).toBe(2);
    t.client.on(path, () => ({ boards: [] }));
    await expect(loadBoards(t.context, t.org, TOPIC)).rejects.toMatchObject({ code: 'unavailable' });
  });
});

describe('the board the hub computes', () => {
  it('is read in its form: the columns with their cards in order, counts and WIP marks, the summary and the lanes', async () => {
    const t = await taskWorld();
    const found = boardViewOf(view(t))!;
    expect(
      found.columns.map((column) => [column.id, column.ids, column.count, column.wipCount, column.overLimit]),
    ).toEqual([
      [COLUMN_A, [A, B], 2, 3, true],
      [COLUMN_B, [C], 14, 14, false],
    ]);
    expect(found.columns[0]!.wipMax).toBe(2);
    expect(found.columns[1]!.statuses).toEqual([STATUS, OTHER_STATUS]);
    expect(found.summary).toEqual({ total: 16, estimate: 16, byCategory: { todo: 2, inProgress: 14, completed: 0 } });
    expect(found.lanes).toEqual([
      { key: '0190f000-0000-7000-8000-0000000000u1', count: 9 },
      { key: 'none', count: 7 },
    ]);
    expect(found.lanesTotal).toBe(12);
    expect(found.sprint).toBeNull();
    expect(found.rows.map((row) => row.task_id)).toEqual([A, B, C]);
    // a board without a swimlane answers no lanes
    const plain = boardViewOf(
      view(t, { board: board({ swimlane: 'none' }), lanes: undefined, lanes_total: undefined }),
    )!;
    expect(plain.lanes).toBeNull();
    expect(plain.lanesTotal).toBeNull();
    // a Scrum board names the sprint it shows by its ID (its name and health are WM-21's)
    const scrum = boardViewOf(view(t, { sprint: { sprint_id: 'sprint-1' } }))!;
    expect(scrum.sprint).toBe('sprint-1');
  });

  it('is no answer in any other form', async () => {
    const t = await taskWorld();
    const good = view(t);
    const column = (good.columns as Record<string, unknown>[])[0]!;
    for (const bad of [
      null,
      { ...good, board: null },
      { ...good, columns: null },
      { ...good, columns: [{ ...column, column_id: '' }] },
      { ...good, columns: [{ ...column, count: -1 }] },
      { ...good, columns: [{ ...column, wip_count: 1.5 }] },
      { ...good, columns: [{ ...column, over_limit: 'yes' }] },
      { ...good, columns: [{ ...column, cards: [{ task_id: A }] }] },
      { ...good, columns: [{ ...column, estimate: null }] },
      { ...good, summary: null },
      { ...good, summary: { total: 1, estimate: 1, by_category: { todo: 1 }, sprint: null } },
      { ...good, lanes: [{ key: 'none', count: 0 }] },
      { ...good, lanes: [{ key: 5, count: 1 }] },
      { ...good, lanes_total: -1 },
      { ...good, sprint: 'sprint-1' },
      { ...good, summary: { ...(good.summary as object), sprint: { sprint_id: 'sprint-1' } } },
    ]) {
      expect(boardViewOf(bad)).toBeNull();
    }
  });

  it("names the board, the lane, the query, the sprint and the reader's zone it is read for", () => {
    expect(viewPath('o 1', BOARD, {}, null)).toBe(`/v1/orgs/o%201/boards/${BOARD}/view`);
    expect(viewPath('o', BOARD, { lane: 'none', query: '{"where":{}}', sprint: 's1' }, 'Europe/Zurich')).toBe(
      `/v1/orgs/o/boards/${BOARD}/view?lane=none&query=%7B%22where%22%3A%7B%7D%7D&sprint=s1&tz=Europe%2FZurich`,
    );
    expect(cardsPath('o', BOARD, COLUMN_A, { lane: 'none', cursor: 'c1', limit: 50 }, 'UTC')).toBe(
      `/v1/orgs/o/boards/${BOARD}/columns/${COLUMN_A}/cards?lane=none&cursor=c1&limit=50&tz=UTC`,
    );
    expect(lanesPath('o', BOARD, { query: 'q', limit: 50 }, null)).toBe(
      `/v1/orgs/o/boards/${BOARD}/lanes?query=q&limit=50`,
    );
    expect(boardsPath('o', TOPIC)).toBe(`/v1/orgs/o/topics/${TOPIC}/boards`);
  });

  it('puts the cards and their readers into the store and answers the view without the rows', async () => {
    const t = await taskWorld();
    const path = `GET /v1/orgs/${t.org}/boards/${BOARD}/view`;
    t.client.on(path, () => view(t));
    const found = await loadBoardView(t.context, t.org, BOARD, {});
    expect(found).not.toHaveProperty('rows');
    expect(found.columns[0]!.ids).toEqual([A, B]);
    expect(t.store.getState().tasks.tasks[C]?.task_id).toBe(C);
    expect(selectReader(A)(t.store.getState())).toEqual({ status: 'ready', reader: { task_id: A, overdue: true } });
  });

  it('writes nothing into the store after a sign-out, and fails on another form and on a refusal', async () => {
    const t = await taskWorld();
    const path = `GET /v1/orgs/${t.org}/boards/${BOARD}/view`;
    t.client.on(path, () => {
      t.store.reset();
      return view(t);
    });
    await loadBoardView(t.context, t.org, BOARD, {});
    expect(t.store.getState().tasks.tasks[A]).toBeUndefined();
    t.client.on(path, () => ({ columns: 'none' }));
    await expect(loadBoardView(t.context, t.org, BOARD, {})).rejects.toMatchObject({ code: 'unavailable' });
    t.client.on(path, () => {
      throw new HubError('not_found', 404);
    });
    await expect(loadBoardView(t.context, t.org, BOARD, {})).rejects.toMatchObject({ code: 'not_found' });
  });

  it("names the reader's zone while the hub has work management on, and reads the UTC day once the hub refused it", async () => {
    const t = await taskWorld();
    setSwitch(t.store, true);
    vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockReturnValue({
      timeZone: 'Pacific/Chatham',
    } as Intl.ResolvedDateTimeFormatOptions);
    const path = `GET /v1/orgs/${t.org}/boards/${BOARD}/view`;
    t.client.on(path, (_body, target) => {
      if (target.includes('Chatham')) throw new HubError('request_invalid', 400, { pointers: ['/tz'] });
      return view(t);
    });
    await loadBoardView(t.context, t.org, BOARD, {});
    expect(t.client.of(path).map((call) => new URLSearchParams(call.target.split('?')[1]).get('tz'))).toEqual([
      'Pacific/Chatham',
      'UTC',
    ]);
  });
});

describe("a column's full list and the lanes", () => {
  it('are read page by page in their form, the cards with their readers into the store', async () => {
    const t = await taskWorld();
    const cards = `GET /v1/orgs/${t.org}/boards/${BOARD}/columns/${COLUMN_A}/cards`;
    t.client.on(cards, () => ({
      tasks: [taskRow(t, { task_id: A }), taskRow(t, { task_id: B })],
      readers: [{ task_id: B, overdue: true }],
      next_cursor: 'n_1',
      total: 51,
    }));
    const page = await loadColumnCards(t.context, t.org, BOARD, COLUMN_A, { limit: CARDS_PAGE });
    expect(page).toEqual({ ids: [A, B], next: 'n_1', total: 51 });
    expect(selectReader(B)(t.store.getState())).toEqual({ status: 'ready', reader: { task_id: B, overdue: true } });
    const lanes = `GET /v1/orgs/${t.org}/boards/${BOARD}/lanes`;
    t.client.on(lanes, () => ({ lanes: [{ key: 'urgent', count: 3 }], next_cursor: null, total: 1 }));
    expect(await loadLanes(t.context, t.org, BOARD, { limit: LANES_PAGE })).toEqual({
      lanes: [{ key: 'urgent', count: 3 }],
      next: null,
      total: 1,
    });
    // another form is no answer
    t.client.on(cards, () => ({ tasks: 'none' }));
    await expect(loadColumnCards(t.context, t.org, BOARD, COLUMN_A, {})).rejects.toMatchObject({ code: 'unavailable' });
    t.client.on(lanes, () => ({ lanes: 'none' }));
    await expect(loadLanes(t.context, t.org, BOARD, {})).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('writes no card into the store after a sign-out', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/boards/${BOARD}/columns/${COLUMN_A}/cards`, () => {
      t.store.reset();
      return { tasks: [taskRow(t, { task_id: A })], readers: [], next_cursor: null, total: 1 };
    });
    expect((await loadColumnCards(t.context, t.org, BOARD, COLUMN_A, {})).ids).toEqual([A]);
    expect(t.store.getState().tasks.tasks[A]).toBeUndefined();
  });

  it('are no answer in any other form', async () => {
    const t = await taskWorld();
    for (const bad of [
      null,
      { tasks: null, readers: [], next_cursor: null, total: 0 },
      { tasks: [{ task_id: A }], readers: [], next_cursor: null, total: 1 },
      { tasks: [], readers: [], next_cursor: 'a b', total: 0 },
      { tasks: [], readers: [], next_cursor: null, total: -1 },
    ]) {
      expect(cardsOf(bad)).toBeNull();
    }
    expect(cardsOf({ tasks: [taskRow(t, { task_id: A })], readers: [], next_cursor: null, total: 1 })).not.toBeNull();
    for (const bad of [
      null,
      { lanes: null, next_cursor: null, total: 0 },
      { lanes: [{ key: 'x', count: 0 }], next_cursor: null, total: 1 },
      { lanes: [], next_cursor: 5, total: 0 },
    ]) {
      expect(lanesOf(bad)).toBeNull();
    }
  });
});

describe('the sealed names and quick filters of a board', () => {
  it('are the newest verified profile in form of each board; a profile out of form names nothing', async () => {
    const t = await taskWorld();
    // before any event of the organization is read there is none
    expect(selectBoardProfiles('0190f000-0000-7000-8000-0000000000ff')(t.store.getState()).size).toBe(0);
    const profile = {
      name: 'Delivery',
      columns: { [COLUMN_A]: 'Ready' },
      quick_filters: [
        { id: FILTER_1, name: 'Mine', query: 'assignee = currentUser()', pinned: true },
        { id: FILTER_2, name: 'Urgent', query: 'urgency = urgent' },
      ],
    };
    putSealed(t.store, t.org, [
      sealed(t.org, 1, BOARD_KIND, BOARD, { name: 'Old' }),
      sealed(t.org, 2, BOARD_KIND, BOARD, profile),
      sealed(t.org, 3, BOARD_KIND, BOARD, { name: '' }),
      sealed(t.org, 4, BOARD_KIND, 'other', { name: 'Unverified' }, 'unverifiable'),
    ]);
    const found = selectBoardProfiles(t.org)(t.store.getState()).get(BOARD)!;
    expect(found.name).toBe('Delivery');
    expect(found.columns.get(COLUMN_A)).toBe('Ready');
    expect(found.quickFilters).toEqual([
      { id: FILTER_1, name: 'Mine', query: 'assignee = currentUser()', pinned: true },
      { id: FILTER_2, name: 'Urgent', query: 'urgency = urgent', pinned: false },
    ]);
    expect(selectBoardProfiles(t.org)(t.store.getState()).has('other')).toBe(false);
    for (const bad of [
      null,
      { name: 'a\nb' },
      { name: 'x'.repeat(61) },
      { name: 'Board', columns: { [COLUMN_A]: '' } },
      { name: 'Board', columns: 'Ready' },
      { name: 'Board', quick_filters: [{ id: FILTER_1, name: 'Mine', query: 'q', pinned: 'yes' }] },
      { name: 'Board', quick_filters: [{ id: 'x', name: 'Mine', query: 'q' }] },
      { name: 'Board', quick_filters: [{ id: FILTER_1, name: 'Mine', query: '' }] },
      { name: 'Board', quick_filters: new Array(11).fill({ id: FILTER_1, name: 'Mine', query: 'q' }) },
    ]) {
      expect(parseBoardProfile(bad)).toBeNull();
    }
  });

  it('name a column by its profile, else by the names of its statuses', () => {
    const profile = parseBoardProfile({ name: 'Delivery', columns: { [COLUMN_A]: 'Ready' } });
    const statusName = (key: string) => (key === STATUS ? 'In review' : key === OTHER_STATUS ? 'Testing' : `[${key}]`);
    expect(columnName(profile, { id: COLUMN_A, statuses: ['todo'] }, statusName)).toBe('Ready');
    expect(columnName(profile, { id: COLUMN_B, statuses: [STATUS, OTHER_STATUS] }, statusName)).toBe(
      'In review, Testing',
    );
    expect(columnName(null, { id: COLUMN_A, statuses: ['todo'] }, statusName)).toBe('[todo]');
  });

  it('are applied as one query of the filters switched on, in their order, each in parentheses', () => {
    const filters = parseBoardProfile({
      name: 'Delivery',
      quick_filters: [
        { id: FILTER_1, name: 'Mine', query: 'assignee = currentUser()', pinned: true },
        { id: FILTER_2, name: 'Urgent', query: 'urgency = urgent' },
      ],
    })!.quickFilters;
    expect(quickFilterText(filters, [])).toBe('');
    expect(quickFilterText(filters, [FILTER_2, FILTER_1])).toBe('(assignee = currentUser()) AND (urgency = urgent)');
    expect(quickFilterText(filters, [FILTER_2, 'gone'])).toBe('(urgency = urgent)');
    expect(shownFilters(`${FILTER_1},gone,${FILTER_1}`, filters)).toEqual([FILTER_1]);
    expect(shownFilters(null, filters)).toEqual([]);
  });
});

describe('a drop on a column', () => {
  it('writes the first status of the column a move of the task leads to, else its first status', () => {
    const moves = (items: { to: string | null; category: 'todo' | 'inProgress' | 'completed' }[]) => ({
      task: A,
      workflow: null,
      category: 'todo' as const,
      status: null,
      moves: items.map((item) => ({ transition: null, blockedBy: [], ...item })),
    });
    // an own status the task may move to
    expect(dropFields([STATUS, OTHER_STATUS], moves([{ to: OTHER_STATUS, category: 'inProgress' }]))).toEqual({
      status_id: OTHER_STATUS,
    });
    // the default status of a category, named by its category
    expect(dropFields(['completed'], moves([{ to: null, category: 'completed' }]))).toEqual({ status: 'completed' });
    // a move of the category that leads to an own status the column does not name: the category
    expect(dropFields([OTHER_STATUS, 'inProgress'], moves([{ to: STATUS, category: 'inProgress' }]))).toEqual({
      status: 'inProgress',
    });
    // no move leads there: the column's first status, which the hub judges and refuses in its words
    expect(dropFields([STATUS, 'completed'], moves([]))).toEqual({ status_id: STATUS });
    expect(dropFields(['inProgress'], null)).toEqual({ status: 'inProgress' });
  });

  it("is one write of the task's status with its rank before the column's first card, the moves read first", async () => {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: A }) as never;
    t.client.on(`GET /v1/tasks/${A}/transitions`, () => ({
      task_id: A,
      workflow_id: null,
      category: 'todo',
      status_id: null,
      transitions: [{ transition_id: null, to_status_id: null, category: 'inProgress', blocked_by: [] }],
    }));
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => ({ task: taskRow(t, { task_id: A, status: 'inProgress' }) }));
    await dropOnColumn(t.context, row, ['inProgress'], C);
    expect(t.client.of(`PUT /v1/tasks/${A}/fields`)[0]!.body).toEqual({
      status: 'inProgress',
      rank: { before_task_id: C },
    });
    // an empty column: no rank
    await dropOnColumn(t.context, row, ['inProgress'], null);
    expect(t.client.of(`PUT /v1/tasks/${A}/fields`)[1]!.body).toEqual({ status: 'inProgress' });
    // the moves could not be read: the column's first status, judged by the hub
    t.client.on(`GET /v1/tasks/${A}/transitions`, () => {
      throw new HubError('unavailable', 503);
    });
    await dropOnColumn(t.context, row, [STATUS], null);
    expect(t.client.of(`PUT /v1/tasks/${A}/fields`)[2]!.body).toEqual({ status_id: STATUS });
  });

  it('sends a drop with its rank again once the hub refused the rank, and never a drop without one', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: A }) as never;
    t.client.on(`GET /v1/tasks/${A}/transitions`, () => {
      throw new HubError('unavailable', 503);
    });
    let refusals = 1;
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => {
      if (refusals > 0) {
        refusals -= 1;
        throw new HubError('conflict', 409, { reason: 'rank' });
      }
      return { task: taskRow(t, { task_id: A, status: 'inProgress' }) };
    });
    await dropOnColumn(t.context, row, [STATUS], C);
    const sent = t.client.of(`PUT /v1/tasks/${A}/fields`);
    expect(sent.map((call) => call.body)).toEqual([
      { status_id: STATUS, rank: { before_task_id: C } },
      { status_id: STATUS, rank: { before_task_id: C } },
    ]);
    // without a rank the refusal is no rank's: it comes back as it came, sent once
    refusals = 1;
    await expect(dropOnColumn(t.context, row, [STATUS], null)).rejects.toMatchObject({ code: 'conflict' });
    expect(t.client.of(`PUT /v1/tasks/${A}/fields`)).toHaveLength(3);
  });

  it('tells a move within a column (before or after a card) from a drop on a column', () => {
    expect(rankTarget('before', B)).toBe(`before ${B}`);
    expect(isRankTarget(`after ${B}`)).toBe(true);
    expect(isRankTarget(COLUMN_A)).toBe(false);
    expect(rankOf(`before ${B}`)).toEqual({ before: B });
    expect(rankOf(`after ${C}`)).toEqual({ after: C });
  });
});
