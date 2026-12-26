// U-WEB-topic-boards (ADR-906 sections 3 and 4; WM-19d): the reads and writes of a topic's boards in its settings - the
// answers of the topic's boards checked against their contracts, the newest `board.profile` in form as the reader sees
// it, the drafts of a board's columns and quick filters with their bounds, the body of the hub's `PUT` with the version
// the page read, and the sealed profile written over the newest one.
import { describe, expect, it, vi } from 'vitest';
import { openEvent } from '../../../src/core/crypto/event';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { epochKey, ORG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import { parse } from '../../../src/core/query/parse';
import {
  type Board,
  boardOf,
  boardProfile,
  boardsOf,
  changedColumnNames,
  changedFilters,
  checkedBoardName,
  checkedFilter,
  checkedWip,
  columnsBody,
  columnsDraft,
  type ColumnsDraft,
  liveKeys,
  newBoardBody,
  parseBoardProfile,
  profileBody,
  sameFilters,
  putBoard,
  readTopicBoards,
  settingsBody,
  templateKeys,
  withColumnAdded,
  withColumnArchived,
  withColumnMoved,
  withPlacement,
  writeBoardProfile,
} from '../../../src/core/work/boards';
import { BOARD_KIND } from '../../../src/core/work/names';
import { type TaskWorld, taskWorld } from '../tasks/world';
import { putSealed, sealed } from './fixtures';
import defaultFixture from '../../../../contracts/fixtures/api/org-topic-boards.response/valid/default.json';
import storedFixture from '../../../../contracts/fixtures/api/org-topic-boards.response/valid/stored.json';
import putFixture from '../../../../contracts/fixtures/api/org-board-put.response/valid/basic.json';

vi.mock('../../../src/core/query/parse', async (original) => {
  const real = await original<typeof import('../../../src/core/query/parse')>();
  return { ...real, parse: vi.fn(real.parse) };
});

const TOPIC = '0190f000-0000-7000-8000-0000000c0001';
const BOARD = '0190f000-0000-7000-8000-0000000e0001';
const COL_A = '0190f000-0000-7000-8000-0000000e0101';
const COL_B = '0190f000-0000-7000-8000-0000000e0102';
const COL_OLD = '0190f000-0000-7000-8000-0000000e0103';
const STATUS = '0190f000-0000-7000-8000-0000000f0101';
const FILTER = '0190f000-0000-7000-8000-0000000e0201';
const USER = '0190f000-0000-7000-8000-0000000000aa';
const AT = '2026-12-24T08:00:00.000Z';

const column = (id: string, statuses: string[], extra: Record<string, unknown> = {}) => ({
  column_id: id,
  statuses,
  wip_max: null,
  archived_at: null,
  ...extra,
});

function board(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    board_id: BOARD,
    topic_id: TOPIC,
    computed: false,
    mode: 'kanban',
    swimlane: 'none',
    estimate_unit: 'tasks',
    position: 0,
    version: 3,
    created_by: USER,
    created_at: AT,
    updated_by: USER,
    updated_at: AT,
    archived_at: null,
    columns: [
      column(COL_A, ['todo']),
      column(COL_OLD, [], { archived_at: AT }),
      column(COL_B, [STATUS, 'inProgress'], { wip_max: 4 }),
    ],
    unmapped: ['completed'],
    ...extra,
  };
}

const computed = (keys: string[]) => ({
  ...board({ board_id: `default-${TOPIC}`, computed: true, version: 0, created_by: null, created_at: null }),
  updated_by: null,
  updated_at: null,
  columns: keys.map((key) => column(key, [key])),
  unmapped: [],
});

/** The body of the `index`th event the page sent, opened with the organization's key. */
async function opened(t: TaskWorld, index: number): Promise<unknown> {
  const event = (t.client.of('POST /v1/events')[index]!.body as { events: { event: unknown }[] }).events[0]!.event;
  const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
  return JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))));
}

const stored = () => boardOf(board()) as Board;

describe('the answers of the boards', () => {
  it('reads the contract fixtures of the topic boards and of a stored board', () => {
    const found = boardsOf(defaultFixture);
    expect(found?.boards[0]).toMatchObject({ computed: true, mode: 'kanban', version: 0, unmapped: [] });
    expect(boardsOf(storedFixture)?.boards[0]).toMatchObject({
      computed: false,
      swimlane: 'assignee',
      estimateUnit: 'tasks',
      unmapped: ['completed'],
    });
    expect(boardOf((putFixture as { board: unknown }).board)).not.toBeNull();
  });

  it('refuses an answer out of form', () => {
    expect(boardOf(board())).toMatchObject({ id: BOARD, version: 3, archived: false });
    for (const broken of [
      board({ mode: 'list' }),
      board({ swimlane: 'team' }),
      board({ estimate_unit: 'hours' }),
      board({ version: -1 }),
      board({ columns: [column(COL_A, ['done'])] }),
      board({ columns: [column(COL_A, ['todo'], { wip_max: 0 })] }),
      board({ unmapped: ['later'] }),
      board({ unmapped: undefined }),
      board({ archived_at: 5 }),
      board({ board_id: '' }),
      board({ topic_id: null }),
      board({ computed: 'yes' }),
      board({ columns: [column('', ['todo'])] }),
    ]) {
      expect(boardOf(broken)).toBeNull();
    }
    expect(boardsOf({ boards: [board()], live: 1 })).toBeNull();
    expect(boardsOf({ boards: [board({ mode: 1 })], live: 1, archived: 0 })).toBeNull();
    expect(boardsOf(null)).toBeNull();
  });

  it('reads the topic boards through the hub and calls an answer out of form unavailable', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`, () => ({ boards: [board()], live: 1, archived: 2 }));
    expect(await readTopicBoards(t.context, t.org, TOPIC)).toMatchObject({ live: 1, archived: 2 });
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`, () => ({ boards: 'none' }));
    await expect(readTopicBoards(t.context, t.org, TOPIC)).rejects.toThrow(HubError);
  });
});

describe('the statuses of a topic as its boards show them', () => {
  it('names every live status of a stored board: its live columns, then the ones on no column', () => {
    expect(liveKeys(stored())).toEqual(['todo', STATUS, 'inProgress', 'completed']);
  });

  it('starts a new board from the computed default board, else from a live stored board', () => {
    const fallback = boardsOf({ boards: [computed(['todo', STATUS, 'completed'])], live: 0, archived: 0 })!;
    expect(templateKeys(fallback)).toEqual(['todo', STATUS, 'completed']);
    expect(templateKeys(boardsOf({ boards: [board()], live: 1, archived: 0 })!)).toEqual([
      'todo',
      STATUS,
      'inProgress',
      'completed',
    ]);
    // no live board to start from: no statuses
    expect(templateKeys(boardsOf({ boards: [board({ archived_at: AT })], live: 0, archived: 1 })!)).toEqual([]);
  });

  it('gives a new board one column per status, the first ten, the rest on no column', () => {
    const keys = Array.from(
      { length: 12 },
      (_, index) => `0190f000-0000-7000-8000-0000000f${String(index).padStart(4, '0')}`,
    );
    const ids = Array.from(
      { length: 10 },
      (_, index) => `0190f000-0000-7000-8000-0000000e1${String(index).padStart(3, '0')}`,
    );
    let next = 0;
    const body = newBoardBody(TOPIC, { mode: 'scrum', swimlane: 'epic', unit: 'points' }, keys, () => ids[next++]!);
    expect(body).toMatchObject({
      expected_version: 0,
      topic_id: TOPIC,
      mode: 'scrum',
      swimlane: 'epic',
      estimate_unit: 'points',
    });
    expect(body.columns).toHaveLength(10);
    expect(body.columns[0]).toEqual({ column_id: ids[0], statuses: [keys[0]], wip_max: null });
    expect(body.columns.flatMap((item) => item.statuses)).toEqual(keys.slice(0, 10));
  });
});

describe('a board settings change', () => {
  it('sends every stored column as read, with the version the page read', () => {
    expect(settingsBody(stored(), { mode: 'scrum', swimlane: 'urgency', unit: 'time' })).toEqual({
      expected_version: 3,
      mode: 'scrum',
      swimlane: 'urgency',
      estimate_unit: 'time',
      columns: [
        { column_id: COL_A, statuses: ['todo'], wip_max: null },
        { column_id: COL_OLD, statuses: [], wip_max: null, archived: true },
        { column_id: COL_B, statuses: [STATUS, 'inProgress'], wip_max: 4 },
      ],
    });
  });

  it('puts the board and answers the board the hub stored; a refusal is the hub error', async () => {
    const t = await taskWorld();
    t.client.on(`PUT /v1/orgs/${t.org}/boards/${BOARD}`, (body) => ({
      board: board({ version: 4, mode: (body as { mode: string }).mode }),
    }));
    const saved = await putBoard(
      t.context,
      t.org,
      BOARD,
      settingsBody(stored(), { mode: 'scrum', swimlane: 'none', unit: 'tasks' }),
    );
    expect(saved).toMatchObject({ version: 4, mode: 'scrum' });
    t.client.on(`PUT /v1/orgs/${t.org}/boards/${BOARD}`, () => {
      throw new HubError('version_conflict', 409);
    });
    await expect(
      putBoard(t.context, t.org, BOARD, settingsBody(stored(), { mode: 'kanban', swimlane: 'none', unit: 'tasks' })),
    ).rejects.toMatchObject({ code: 'version_conflict' });
    t.client.on(`PUT /v1/orgs/${t.org}/boards/${BOARD}`, () => ({ board: board({ board_id: COL_A }) }));
    await expect(
      putBoard(t.context, t.org, BOARD, settingsBody(stored(), { mode: 'kanban', swimlane: 'none', unit: 'tasks' })),
    ).rejects.toThrow(HubError);
    t.client.on(`PUT /v1/orgs/${t.org}/boards/${BOARD}`, () => 'stored');
    await expect(
      putBoard(t.context, t.org, BOARD, settingsBody(stored(), { mode: 'kanban', swimlane: 'none', unit: 'tasks' })),
    ).rejects.toThrow(HubError);
  });
});

describe('the columns of a board', () => {
  const names = new Map([[COL_A, 'Open']]);
  const draft = (): ColumnsDraft => columnsDraft(stored(), names);

  it('drafts the live columns in their order with their names and limits, and where each status stands', () => {
    const found = draft();
    expect(found.columns.map((item) => [item.id, item.name, item.wip, item.stored])).toEqual([
      [COL_A, 'Open', '', true],
      [COL_B, '', '4', true],
    ]);
    expect(found.archived).toEqual([COL_OLD]);
    expect([...found.placement]).toEqual([
      ['todo', COL_A],
      [STATUS, COL_B],
      ['inProgress', COL_B],
      ['completed', null],
    ]);
  });

  it('moves a column, places a status in one column at most, adds one and archives one', () => {
    let found = withColumnMoved(draft(), COL_B, -1)!;
    expect(found.columns.map((item) => item.id)).toEqual([COL_B, COL_A]);
    expect(withColumnMoved(found, COL_B, -1)).toBeNull();
    found = withPlacement(found, 'completed', COL_A);
    found = withPlacement(found, 'todo', COL_B);
    expect(found.placement.get('todo')).toBe(COL_B);
    const NEW = '0190f000-0000-7000-8000-0000000e0104';
    found = withColumnAdded(found, NEW)!;
    expect(found.columns.at(-1)).toEqual({ id: NEW, name: '', wip: '', stored: false });
    found = withPlacement(found, STATUS, NEW);
    // a column that was never stored goes whole, a stored one is archived and stays named in the body
    found = withColumnArchived(withColumnArchived(found, NEW), COL_A);
    expect(found.columns.map((item) => item.id)).toEqual([COL_B]);
    expect(found.archived).toEqual([COL_OLD, COL_A]);
    expect(found.placement.get(STATUS)).toBeNull();
    expect(found.placement.get('completed')).toBeNull();
  });

  it('keeps ten live columns at most and one at least', () => {
    let found = draft();
    for (let index = 0; index < 8; index += 1) {
      found = withColumnAdded(found, `0190f000-0000-7000-8000-0000000e1${String(index).padStart(3, '0')}`)!;
    }
    expect(found.columns).toHaveLength(10);
    expect(withColumnAdded(found, '0190f000-0000-7000-8000-0000000e1999')).toBeNull();
    // fifty stored columns at most, the archived ones among them
    const many = { ...draft(), archived: Array.from({ length: 48 }, (_, index) => `archived-${index}`) };
    expect(withColumnAdded(many, COL_OLD)).toBeNull();
    const one = withColumnArchived(draft(), COL_A);
    expect(withColumnArchived(one, COL_B)).toBe(one);
  });

  it('builds the body with every stored column, the archived ones last, and the names of the profile', () => {
    const found = withPlacement(draft(), 'completed', COL_B);
    const named = {
      ...found,
      columns: found.columns.map((item) => (item.id === COL_B ? { ...item, name: ' Doing ', wip: '7' } : item)),
    };
    expect(columnsBody(stored(), named)).toEqual({
      body: {
        expected_version: 3,
        mode: 'kanban',
        swimlane: 'none',
        estimate_unit: 'tasks',
        columns: [
          { column_id: COL_A, statuses: ['todo'], wip_max: null },
          { column_id: COL_B, statuses: [STATUS, 'inProgress', 'completed'], wip_max: 7 },
          { column_id: COL_OLD, statuses: [], wip_max: null, archived: true },
        ],
      },
      names: new Map([
        [COL_A, 'Open'],
        [COL_B, 'Doing'],
      ]),
    });
    // a limit out of its range or a name too long is no body
    const wrong = { ...found, columns: found.columns.map((item) => ({ ...item, wip: '0' })) };
    expect(columnsBody(stored(), wrong)).toEqual({ problem: 'wip', column: COL_A });
    const long = { ...found, columns: found.columns.map((item) => ({ ...item, name: 'x'.repeat(61) })) };
    expect(columnsBody(stored(), long)).toEqual({ problem: 'name', column: COL_A });
  });

  it('checks a WIP limit: empty is none, else a whole number from 1 to 9999', () => {
    expect(checkedWip('')).toBeNull();
    expect(checkedWip(' 12 ')).toBe(12);
    for (const text of ['0', '10000', '1.5', 'two', '-3']) expect(checkedWip(text)).toBeUndefined();
  });
});

describe('the sealed profile of a board', () => {
  const profile = {
    name: 'Team',
    columns: { [COL_A]: 'Open' },
    quick_filters: [{ id: FILTER, name: 'Mine', query: 'assignee = currentUser()', pinned: true }],
  };

  it('reads a body in its contract and refuses every other', () => {
    expect(parseBoardProfile(profile)).toEqual({
      name: 'Team',
      columns: new Map([[COL_A, 'Open']]),
      quickFilters: [{ id: FILTER, name: 'Mine', query: 'assignee = currentUser()', pinned: true }],
    });
    expect(parseBoardProfile({ name: 'Team' })).toEqual({ name: 'Team', columns: new Map(), quickFilters: [] });
    for (const broken of [
      { name: '' },
      { name: 'a\nb' },
      { name: 'Team', columns: { todo: 'x' } },
      { name: 'Team', quick_filters: [{ id: FILTER, name: 'Mine', query: '' }] },
      { name: 'Team', quick_filters: Array.from({ length: 11 }, () => profile.quick_filters[0]) },
      { name: 'Team', other: 1 },
      { name: 'Team', columns: 'Open' },
      { name: 'Team', quick_filters: [{ ...profile.quick_filters[0], colour: 'red' }] },
      { name: 'Team', quick_filters: [{ ...profile.quick_filters[0], id: 'x' }] },
      { name: 'Team', quick_filters: [{ ...profile.quick_filters[0], pinned: 'yes' }] },
    ]) {
      expect(parseBoardProfile(broken)).toBeNull();
    }
  });

  it('takes the newest body in form, and a newest event this browser cannot open locks the profile', async () => {
    const t = await taskWorld();
    expect(boardProfile(undefined, BOARD)).toEqual({ kind: 'none' });
    putSealed(t.store, t.org, [
      sealed(t.org, 1, BOARD_KIND, BOARD, profile),
      sealed(t.org, 2, BOARD_KIND, BOARD, { name: 'x'.repeat(70) }),
    ]);
    expect(boardProfile(t.store.getState().events[t.org], BOARD)).toMatchObject({
      kind: 'set',
      profile: { name: 'Team' },
    });
    const entry = sealed(t.org, 3, BOARD_KIND, BOARD, null, 'locked');
    (entry.event as { header: Record<string, unknown> }).header.ref = BOARD;
    putSealed(t.store, t.org, [entry]);
    expect(boardProfile(t.store.getState().events[t.org], BOARD)).toEqual({ kind: 'locked' });
  });

  it('writes the body of a profile with every field', () => {
    expect(profileBody({ name: 'Team', columns: new Map([[COL_A, 'Open']]), quickFilters: [] })).toEqual({
      name: 'Team',
      columns: { [COL_A]: 'Open' },
      quick_filters: [],
    });
  });

  it('seals a change over the newest profile read first, and refuses a locked one', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.org, scope_seq: 9000 }] }));
    putSealed(t.store, t.org, [sealed(t.org, 1, BOARD_KIND, BOARD, profile)]);
    await writeBoardProfile(t.context, t.org, BOARD, (held) => ({ ...held!, name: 'Delivery' }));
    expect(await opened(t, 0)).toEqual({ ...profile, name: 'Delivery' });
    const entry = sealed(t.org, 2, BOARD_KIND, BOARD, null, 'locked');
    (entry.event as { header: Record<string, unknown> }).header.ref = BOARD;
    putSealed(t.store, t.org, [entry]);
    await expect(writeBoardProfile(t.context, t.org, BOARD, (held) => held!)).rejects.toMatchObject({ code: 'locked' });
  });

  it('seals nothing when the newest profile read first already is what the change asks', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.org, scope_seq: 9000 }] }));
    putSealed(t.store, t.org, [sealed(t.org, 1, BOARD_KIND, BOARD, profile)]);
    expect(await writeBoardProfile(t.context, t.org, BOARD, (held) => (held!.name === 'Team' ? null : held))).toBe(
      false,
    );
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    expect(await writeBoardProfile(t.context, t.org, BOARD, (held) => ({ ...held!, name: 'Delivery' }))).toBe(true);
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
  });

  it('counts the characters of a name as its contract does, not the units of a JavaScript string', () => {
    const sixty = '\u{1F680}'.repeat(60);
    expect(parseBoardProfile({ name: sixty })).toMatchObject({ name: sixty });
    expect(parseBoardProfile({ name: `${sixty}\u{1F680}` })).toBeNull();
    expect(parseBoardProfile({ name: 'Team', columns: { [COL_A]: sixty } })).not.toBeNull();
    expect(checkedBoardName(` ${sixty} `)).toBe(sixty);
    expect(checkedBoardName(`${sixty}x`)).toBeNull();
    expect(checkedBoardName('a\nb')).toBeNull();
    expect(checkedFilter({ id: FILTER, name: sixty, query: 'status = todo', pinned: false })).toMatchObject({
      filter: { name: sixty },
    });
  });

  it('changes only the column names the dialog changed and keeps the newest of every other', () => {
    const opened = new Map([[COL_A, 'Open']]);
    const newest = new Map([
      [COL_A, 'Open'],
      [COL_B, 'Doing'],
      [COL_OLD, 'Old'],
    ]);
    // the first column renamed; the second left empty as it was opened, so another writer's name stays
    expect(changedColumnNames(newest, opened, new Map([[COL_A, 'Ready']]), [COL_A, COL_B])).toEqual(
      new Map([
        [COL_A, 'Ready'],
        [COL_B, 'Doing'],
        [COL_OLD, 'Old'],
      ]),
    );
    // a name cleared in the dialog goes
    expect(changedColumnNames(newest, opened, new Map(), [COL_A, COL_B])).toEqual(
      new Map([
        [COL_B, 'Doing'],
        [COL_OLD, 'Old'],
      ]),
    );
    // nothing changed in the dialog: nothing to write
    expect(changedColumnNames(newest, opened, opened, [COL_A, COL_B])).toBeNull();
  });

  it('changes only the quick filters the dialog changed and keeps the newest of every other', () => {
    const mine = { id: FILTER, name: 'Mine', query: 'assignee = currentUser()', pinned: true };
    const bugs = { id: '0190f000-0000-7000-8000-0000000e0202', name: 'Bugs', query: 'type = bug', pinned: false };
    const added = { id: '0190f000-0000-7000-8000-0000000e0203', name: 'Open', query: 'status = todo', pinned: false };
    const edited = { ...mine, query: 'status = todo' };
    expect(changedFilters([mine, bugs], [mine], [edited, added])).toEqual([edited, bugs, added]);
    // a filter removed in the dialog goes; another writer's stays
    expect(changedFilters([mine, bugs], [mine], [])).toEqual([bugs]);
    expect(changedFilters([mine, bugs], [mine], [mine])).toBeNull();
  });

  it('tells a list of quick filters the newest profile already holds', () => {
    const mine = { id: FILTER, name: 'Mine', query: 'assignee = currentUser()', pinned: true };
    const bugs = { id: '0190f000-0000-7000-8000-0000000e0202', name: 'Bugs', query: 'type = bug', pinned: false };
    expect(sameFilters([mine, bugs], [{ ...mine }, { ...bugs }])).toBe(true);
    expect(sameFilters([mine, bugs], [bugs, mine])).toBe(false);
    expect(sameFilters([mine], [{ ...mine, pinned: false }])).toBe(false);
    expect(sameFilters([mine], [mine, bugs])).toBe(false);
    expect(sameFilters([], [])).toBe(true);
  });
});

describe('a quick filter', () => {
  it('takes a name and a query without an order that the query parser reads', () => {
    expect(checkedFilter({ id: FILTER, name: ' Mine ', query: ' assignee = currentUser() ', pinned: false })).toEqual({
      filter: { id: FILTER, name: 'Mine', query: 'assignee = currentUser()', pinned: false },
    });
    expect(checkedFilter({ id: FILTER, name: '', query: 'status = todo', pinned: false })).toEqual({ problem: 'name' });
    expect(checkedFilter({ id: FILTER, name: 'Open', query: '', pinned: false })).toEqual({ problem: 'query' });
    expect(checkedFilter({ id: FILTER, name: 'Open', query: 'x'.repeat(2001), pinned: false })).toEqual({
      problem: 'query',
    });
    expect(checkedFilter({ id: FILTER, name: 'Open', query: 'status = (', pinned: false })).toMatchObject({
      problem: 'syntax',
    });
    expect(checkedFilter({ id: FILTER, name: 'Open', query: 'status = todo order by created', pinned: false })).toEqual(
      {
        problem: 'order',
      },
    );
  });

  it('hides no fault of the parser behind a refusal of the query', () => {
    vi.mocked(parse).mockImplementationOnce(() => {
      throw new TypeError('broken');
    });
    expect(() => checkedFilter({ id: FILTER, name: 'Open', query: 'status = todo', pinned: false })).toThrow(TypeError);
  });
});
