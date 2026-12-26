// The status board of a topic in the web client (ADR-906 section 3; work package WM-20). The hub computes the board
// (WM-05, `org:member`, routes of work management): the boards of a topic (`GET /v1/orgs/{org}/topics/{topic}/boards`,
// the computed default board `default-<topic>` first while the topic has no live stored board), the board's view
// (`GET …/boards/{board}/view`: its live columns with their first ten cards by rank, each column's count for this
// reader, its WIP count and mark, the summary and the first ten lanes of its swimlane), the full list of one column
// (`GET …/columns/{column}/cards`) and of the lanes (`GET …/lanes`), each page by page with a cursor. The client counts
// nothing of its own (invariant 7): every figure the page shows is one of these answers.
//
// - **The names** of a board and its columns and its quick filters are the sealed `board.profile` of the organization
//   (header `ref` = the board's ID, the newest verified event in form wins). The computed default board has none: its
//   name is the client's, and a column without a name is named by its statuses. A reader who cannot open the
//   organization's sealed events sees those neutral names (invariant 16).
// - **The quick filters** are queries of ADR-906 section 6 under a name. The ones a person switches on are applied as
//   one query - each in parentheses, joined by `AND` (`quickFilterText`) -, resolved and split by the web's query module
//   (WM-11); only its hub part reaches the hub (`query`), and a filter whose query has a part only the browser could
//   evaluate is not applied, because a board's figures are the hub's.
// - **A drop on a column** is one request (ADR-906 section 3): the status of the column the hub's moves of the task lead
//   to (`dropFields`) and its rank before the column's first card, through the fields route; the hub judges the move and
//   the page shows its answer (drag and drop of WM-06). A move within a column is the rank alone (`rankTask`).
// - **The reader's zone** goes with every read (`tz`, `core/work/zone.ts`): the hub answers the per-reader overdue state
//   and the functions of a query for it, and once the hub refused a zone the read is made again for the UTC day.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { memoize } from '../store/selectors';
import type { ScopeEvents } from '../store/slices/events';
import { isTaskRow, putTasks, type TaskRow } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import { pullEvents, type TasksContext } from '../tasks/pull';
import { putFields, type WorkFields } from '../tasks/tickets';
import { type Category, isCategory } from './codes';
import { withRankResend } from './dnd';
import { NAME_PAGES } from './names';
import { putListReaders } from './reader';
import { healthOf, type SprintHealth } from './sprint-forms';
import { loadMoves, type Moves } from './transitions';
import { markRefused, readerZone, servedZone, zoneRefused } from './zone';

/** The sealed kind of a board's names and quick filters. */
export const BOARD_KIND = 'board.profile';

/** The cards of a column on the board (the hub's `CARDS`; calm pages C3: the rest on the column's full list). */
export const CARDS_SHOWN = 10;
/** The cards of one page of a column's full list, and the lanes of one page of their list (the hub's default). */
export const CARDS_PAGE = 50;
export const LANES_PAGE = 50;

export const MODES = ['scrum', 'kanban'] as const;
export const SWIMLANES = ['none', 'assignee', 'epic', 'urgency'] as const;
export const UNITS = ['points', 'time', 'tasks'] as const;
export type Mode = (typeof MODES)[number];
export type Swimlane = (typeof SWIMLANES)[number];
export type Unit = (typeof UNITS)[number];

/** The key of the lane of the cards without a value. */
export const NO_LANE = 'none';

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const UUID7 = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const CURSOR = /^[A-Za-z0-9_-]{1,256}$/;

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const isOneOf = <T extends string>(values: readonly T[], value: unknown): value is T =>
  (values as readonly unknown[]).includes(value);
const isCursor = (value: unknown): value is string | null =>
  value === null || (typeof value === 'string' && CURSOR.test(value));
/** A status as a board's map names it: a category code for the default status of a category, else a status ID. */
const isStatusKey = (value: unknown): value is string =>
  isCategory(value) || (typeof value === 'string' && UUID.test(value));
const isStatusKeys = (value: unknown): value is string[] => Array.isArray(value) && value.every(isStatusKey);
const isWip = (value: unknown): value is number | null =>
  value === null || (Number.isSafeInteger(value) && (value as number) >= 1 && (value as number) <= 9999);

export interface BoardColumn {
  readonly id: string;
  readonly statuses: readonly string[];
  readonly wipMax: number | null;
  readonly archived: boolean;
}

export interface Board {
  readonly id: string;
  readonly topic: string;
  /** The computed default board of a topic without a live stored board (stored nowhere, named by the client). */
  readonly computed: boolean;
  readonly mode: Mode;
  readonly swimlane: Swimlane;
  readonly version: number;
  readonly archived: boolean;
  readonly estimateUnit: Unit;
  readonly columns: readonly BoardColumn[];
}

/** Whether a board has sprints: a stored board of mode Scrum (the hub refuses `sprint` for every other one, WM-21). */
export const scrumBoard = (board: Board): boolean => board.mode === 'scrum' && !board.computed;

function columnOf(value: unknown): BoardColumn | null {
  if (!isRecord(value) || typeof value.column_id !== 'string' || value.column_id.length === 0) return null;
  if (!isStatusKeys(value.statuses) || !isWip(value.wip_max)) return null;
  if (!(value.archived_at === null || typeof value.archived_at === 'string')) return null;
  return { id: value.column_id, statuses: value.statuses, wipMax: value.wip_max, archived: value.archived_at !== null };
}

/** A board of the hub in its form, or null (an answer of another form is no answer of the hub). */
export function boardOf(value: unknown): Board | null {
  if (!isRecord(value) || typeof value.board_id !== 'string' || value.board_id.length === 0) return null;
  if (typeof value.topic_id !== 'string' || typeof value.computed !== 'boolean') return null;
  if (!isOneOf(MODES, value.mode) || !isOneOf(SWIMLANES, value.swimlane) || !isCount(value.version)) return null;
  if (!isOneOf(UNITS, value.estimate_unit) || !Array.isArray(value.columns)) return null;
  if (!(value.archived_at === null || typeof value.archived_at === 'string')) return null;
  const columns = value.columns.map(columnOf);
  if (columns.some((column) => column === null)) return null;
  return {
    id: value.board_id,
    topic: value.topic_id,
    computed: value.computed,
    mode: value.mode,
    swimlane: value.swimlane,
    version: value.version,
    archived: value.archived_at !== null,
    estimateUnit: value.estimate_unit,
    columns: columns as BoardColumn[],
  };
}

/** The boards of a topic as the hub answers them (at least one: the computed default board, or a stored one). */
export interface TopicBoards {
  readonly boards: readonly Board[];
  readonly live: number;
  readonly archived: number;
}

export function boardsOf(body: unknown): TopicBoards | null {
  if (!isRecord(body) || !Array.isArray(body.boards) || body.boards.length === 0) return null;
  if (!isCount(body.live) || !isCount(body.archived)) return null;
  const boards = body.boards.map(boardOf);
  if (boards.some((item) => item === null)) return null;
  return { boards: boards as Board[], live: body.live, archived: body.archived };
}

/** A live column of the board the hub computes: its cards (task IDs by rank) and the hub's figures. */
export interface ColumnView {
  readonly id: string;
  readonly statuses: readonly string[];
  readonly wipMax: number | null;
  /** The hub's number of the column's cards this reader reads under the request's filters. */
  readonly count: number;
  /** The hub's number of all tasks of the column (the same for every reader) and its mark: never shown as a number. */
  readonly wipCount: number;
  readonly overLimit: boolean;
  readonly estimate: number;
  /** The first ten cards by rank. */
  readonly ids: readonly string[];
}

export interface BoardSummary {
  readonly total: number;
  readonly estimate: number;
  readonly byCategory: Readonly<Record<Category, number>>;
}

export interface Lane {
  readonly key: string;
  readonly count: number;
}

export interface BoardView {
  readonly board: Board;
  readonly columns: readonly ColumnView[];
  readonly summary: BoardSummary;
  /** The first ten lanes of the swimlane (null: a board without one). */
  readonly lanes: readonly Lane[] | null;
  readonly lanesTotal: number | null;
  /** The sprint a Scrum board shows, by its ID (null: none, or a board of another mode). */
  readonly sprint: string | null;
  /** The health of that sprint for the reader (`summary.sprint`; WM-21 shows it, its one place); null without one. */
  readonly health: SprintHealth | null;
}

function laneOf(value: unknown): Lane | null {
  if (!isRecord(value) || typeof value.key !== 'string' || value.key.length === 0 || value.key.length > 36) return null;
  return Number.isSafeInteger(value.count) && (value.count as number) >= 1
    ? { key: value.key, count: value.count as number }
    : null;
}

function columnViewOf(value: unknown): (ColumnView & { readonly rows: readonly TaskRow[] }) | null {
  if (!isRecord(value) || typeof value.column_id !== 'string' || value.column_id.length === 0) return null;
  if (!isStatusKeys(value.statuses) || !isWip(value.wip_max) || typeof value.over_limit !== 'boolean') return null;
  if (!isCount(value.count) || !isCount(value.wip_count) || !isCount(value.estimate)) return null;
  if (!Array.isArray(value.cards) || !value.cards.every(isTaskRow)) return null;
  const rows = value.cards as TaskRow[];
  return {
    id: value.column_id,
    statuses: value.statuses,
    wipMax: value.wip_max,
    count: value.count,
    wipCount: value.wip_count,
    overLimit: value.over_limit,
    estimate: value.estimate,
    ids: rows.map((row) => row.task_id),
    rows,
  };
}

function summaryOf(value: unknown): BoardSummary | null {
  if (!isRecord(value) || !isCount(value.total) || !isCount(value.estimate) || !isRecord(value.by_category)) {
    return null;
  }
  const { todo, inProgress, completed } = value.by_category;
  if (!isCount(todo) || !isCount(inProgress) || !isCount(completed)) return null;
  return { total: value.total, estimate: value.estimate, byCategory: { todo, inProgress, completed } };
}

/** The board's view in its form with its rows, or null. */
export function boardViewOf(body: unknown): (BoardView & { readonly rows: readonly TaskRow[] }) | null {
  if (!isRecord(body) || !Array.isArray(body.columns)) return null;
  const board = boardOf(body.board);
  const summary = summaryOf(body.summary);
  if (board === null || summary === null) return null;
  const columns = body.columns.map(columnViewOf);
  if (columns.some((column) => column === null)) return null;
  let lanes: Lane[] | null = null;
  let lanesTotal: number | null = null;
  if (body.lanes !== undefined || body.lanes_total !== undefined) {
    if (!Array.isArray(body.lanes) || !isCount(body.lanes_total)) return null;
    const found = body.lanes.map(laneOf);
    if (found.some((lane) => lane === null)) return null;
    lanes = found as Lane[];
    lanesTotal = body.lanes_total;
  }
  let sprint: string | null = null;
  if (body.sprint !== null) {
    if (!isRecord(body.sprint) || typeof body.sprint.sprint_id !== 'string') return null;
    sprint = body.sprint.sprint_id;
  }
  // the health of the sprint shown (WM-07): null without a sprint, and on a hub that answers none
  const named = isRecord(body.summary) ? body.summary.sprint : undefined;
  const health = named === undefined || named === null ? null : healthOf(named);
  if (named != null && health === null) return null;
  const shown = columns as (ColumnView & { readonly rows: readonly TaskRow[] })[];
  return {
    board,
    columns: shown.map(({ rows: _rows, ...column }) => column),
    summary,
    lanes,
    lanesTotal,
    sprint,
    health,
    rows: shown.flatMap((column) => column.rows),
  };
}

/** One page of a column's full list. */
export interface CardsPage {
  readonly ids: readonly string[];
  readonly next: string | null;
  readonly total: number;
}

export function cardsOf(body: unknown): (CardsPage & { readonly rows: readonly TaskRow[] }) | null {
  if (!isRecord(body) || !Array.isArray(body.tasks) || !body.tasks.every(isTaskRow)) return null;
  if (!isCursor(body.next_cursor) || !isCount(body.total)) return null;
  const rows = body.tasks as TaskRow[];
  return { rows, ids: rows.map((row) => row.task_id), next: body.next_cursor, total: body.total };
}

/** One page of the lanes. */
export interface LanesPage {
  readonly lanes: readonly Lane[];
  readonly next: string | null;
  readonly total: number;
}

export function lanesOf(body: unknown): LanesPage | null {
  if (!isRecord(body) || !Array.isArray(body.lanes) || !isCursor(body.next_cursor) || !isCount(body.total)) {
    return null;
  }
  const lanes = body.lanes.map(laneOf);
  if (lanes.some((lane) => lane === null)) return null;
  return { lanes: lanes as Lane[], next: body.next_cursor, total: body.total };
}

// --- the addresses of the reads ---

/** What a read of the board asks: one lane, the hub part of a query, a sprint, a page. */
export interface BoardAsk {
  readonly lane?: string | null;
  readonly query?: string | null;
  readonly sprint?: string | null;
  readonly cursor?: string | null;
  readonly limit?: number;
}

function withParams(path: string, ask: BoardAsk, zone: string | null): string {
  const params = new URLSearchParams();
  if (ask.lane != null) params.set('lane', ask.lane);
  if (ask.query != null) params.set('query', ask.query);
  if (ask.sprint != null) params.set('sprint', ask.sprint);
  if (ask.cursor != null) params.set('cursor', ask.cursor);
  if (ask.limit !== undefined) params.set('limit', String(ask.limit));
  if (zone !== null) params.set('tz', zone);
  const text = params.toString();
  return text === '' ? path : `${path}?${text}`;
}

// every path written out whole: the client reads no board alone (`GET /v1/orgs/{org}/boards/{board}`), the boards of
// the topic carry it (agent-parity.md names each route the client reads)
const e = encodeURIComponent;

export const boardsPath = (org: string, topic: string): string => `/v1/orgs/${e(org)}/topics/${e(topic)}/boards`;

export const viewPath = (org: string, board: string, ask: BoardAsk, zone: string | null): string =>
  withParams(`/v1/orgs/${e(org)}/boards/${e(board)}/view`, ask, zone);

export const cardsPath = (org: string, board: string, column: string, ask: BoardAsk, zone: string | null): string =>
  withParams(`/v1/orgs/${e(org)}/boards/${e(board)}/columns/${e(column)}/cards`, ask, zone);

export const lanesPath = (org: string, board: string, ask: BoardAsk, zone: string | null): string =>
  withParams(`/v1/orgs/${e(org)}/boards/${e(board)}/lanes`, ask, zone);

// --- the reads ---

/** A read for the reader's zone, made again for the UTC day once the hub refused the zone (`core/work/zone.ts`). */
async function readZoned(context: TasksContext, path: (zone: string | null) => string): Promise<unknown> {
  const reported = readerZone(context.store.getState());
  const zone = reported === null ? null : servedZone(reported);
  try {
    return await context.client.request('GET', path(zone));
  } catch (failure) {
    if (zone === null || zone === 'UTC' || !zoneRefused(failure)) throw failure;
    markRefused(zone);
    return context.client.request('GET', path('UTC'));
  }
}

/** Reads the boards of a topic (module comment). */
export async function loadBoards(context: TasksContext, org: string, topic: string): Promise<TopicBoards> {
  const found = boardsOf(await context.client.request('GET', boardsPath(org, topic)));
  if (found === null) throw new HubError('unavailable', 200);
  return found;
}

/** Reads the board the hub computes (module comment); its cards and their readers enter the store. */
export async function loadBoardView(
  context: TasksContext,
  org: string,
  board: string,
  ask: BoardAsk,
): Promise<BoardView> {
  const generation = context.store.generation;
  const body = await readZoned(context, (zone) => viewPath(org, board, ask, zone));
  const found = boardViewOf(body);
  if (found === null) throw new HubError('unavailable', 200);
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation === generation) {
    putTasks(context.store, found.rows);
    putListReaders(
      context.store,
      body,
      found.rows.map((row) => row.task_id),
    );
  }
  const { rows: _rows, ...view } = found;
  return view;
}

/** Reads one page of a column's full list; its cards and their readers enter the store. */
export async function loadColumnCards(
  context: TasksContext,
  org: string,
  board: string,
  column: string,
  ask: BoardAsk,
): Promise<CardsPage> {
  const generation = context.store.generation;
  const body = await readZoned(context, (zone) => cardsPath(org, board, column, ask, zone));
  const found = cardsOf(body);
  if (found === null) throw new HubError('unavailable', 200);
  if (context.store.generation === generation) {
    putTasks(context.store, found.rows);
    putListReaders(context.store, body, found.ids);
  }
  const { rows: _rows, ...page } = found;
  return page;
}

/** Reads one page of the lanes of the board's swimlane. */
export async function loadLanes(context: TasksContext, org: string, board: string, ask: BoardAsk): Promise<LanesPage> {
  const found = lanesOf(await readZoned(context, (zone) => lanesPath(org, board, ask, zone)));
  if (found === null) throw new HubError('unavailable', 200);
  return found;
}

// --- the sealed names and quick filters ---

export interface QuickFilter {
  readonly id: string;
  readonly name: string;
  readonly query: string;
  readonly pinned: boolean;
}

export interface BoardProfile {
  readonly name: string;
  /** Column ID → its name. */
  readonly columns: ReadonlyMap<string, string>;
  readonly quickFilters: readonly QuickFilter[];
}

const isName = (value: unknown): value is string =>
  typeof value === 'string' && value.length > 0 && value.length <= 60 && !/[\r\n]/.test(value);

function quickFilterOf(value: unknown): QuickFilter | null {
  if (!isRecord(value) || typeof value.id !== 'string' || !UUID7.test(value.id) || !isName(value.name)) return null;
  if (typeof value.query !== 'string' || value.query.length === 0 || value.query.length > 2000) return null;
  if (!(value.pinned === undefined || typeof value.pinned === 'boolean')) return null;
  return { id: value.id, name: value.name, query: value.query, pinned: value.pinned === true };
}

/** A body of `board.profile` in its contract, else null: a member wrote it, the hub cannot check a sealed body. */
export function parseBoardProfile(body: unknown): BoardProfile | null {
  if (!isRecord(body) || !isName(body.name)) return null;
  const columns = new Map<string, string>();
  if (body.columns !== undefined) {
    if (!isRecord(body.columns)) return null;
    const entries = Object.entries(body.columns);
    if (entries.length > 50 || !entries.every(([id, name]) => UUID7.test(id) && isName(name))) return null;
    for (const [id, name] of entries) columns.set(id, name as string);
  }
  let quickFilters: QuickFilter[] = [];
  if (body.quick_filters !== undefined) {
    if (!Array.isArray(body.quick_filters) || body.quick_filters.length > 10) return null;
    const found = body.quick_filters.map(quickFilterOf);
    if (found.some((item) => item === null)) return null;
    quickFilters = found as QuickFilter[];
  }
  return { name: body.name, columns, quickFilters };
}

const profilesOf = memoize((scope: ScopeEvents): ReadonlyMap<string, BoardProfile> => {
  const found = new Map<string, BoardProfile>();
  const entries = [...scope.entries.values()]
    .filter(
      (entry) =>
        entry.status === 'verified' && entry.header!.kind === BOARD_KIND && typeof entry.header!.ref === 'string',
    )
    .sort((a, b) => a.scopeSeq - b.scopeSeq);
  for (const entry of entries) {
    // a body out of its contract is no profile: the newest one in form wins
    const profile = parseBoardProfile(entry.body);
    if (profile !== null) found.set(entry.header!.ref as string, profile);
  }
  return found;
});

const NO_PROFILES: ReadonlyMap<string, BoardProfile> = new Map();

/** The profiles of the boards of `org` the reader has opened (none before they are read). */
export const selectBoardProfiles =
  (org: string) =>
  (state: StoreState): ReadonlyMap<string, BoardProfile> => {
    const scope = state.events[org];
    return scope === undefined ? NO_PROFILES : profilesOf(scope);
  };

/** Reads the profiles of the boards of `org` again (newest pages first), at every visit of the board: only while the
 *  hub has work management on and only for a reader of the organization's scope. */
export function readBoardProfiles(context: TasksContext, org: string): Promise<number> {
  return pullEvents(context, org, org, { kinds: [BOARD_KIND], pages: NAME_PAGES });
}

/** The name of a column: its profile's, else the names of its statuses. */
export function columnName(
  profile: BoardProfile | null,
  column: Pick<BoardColumn, 'id' | 'statuses'>,
  statusName: (key: string) => string,
): string {
  return profile?.columns.get(column.id) ?? column.statuses.map(statusName).join(', ');
}

/** The quick filters a page address switches on (`?qf=` a list of IDs): each filter of the board once, in the order
 *  the address names them. */
export function shownFilters(param: string | null, filters: readonly QuickFilter[]): string[] {
  if (param === null || param === '') return [];
  const known = new Set(filters.map((filter) => filter.id));
  return [...new Set(param.split(','))].filter((id) => known.has(id));
}

/** The one query of the quick filters switched on (module comment): `''` for none. */
export function quickFilterText(filters: readonly QuickFilter[], on: readonly string[]): string {
  return filters
    .filter((filter) => on.includes(filter.id))
    .map((filter) => `(${filter.query})`)
    .join(' AND ');
}

// --- the moves ---

/** A move within a column: before or after a card. */
export const rankTarget = (side: 'before' | 'after', task: string): string => `${side} ${task}`;
export const isRankTarget = (target: string): boolean => /^(before|after) /.test(target);
export function rankOf(target: string): { readonly before: string } | { readonly after: string } {
  const [side, task = ''] = target.split(' ');
  return side === 'before' ? { before: task } : { after: task };
}

/**
 * The status a drop on a column writes (module comment): the first status of the column, in the column's order, that a
 * move of the task leads to - an own status by its ID, the default status of a category by its category (a move to it
 * names no status, or the default status of a workflow by its ID) -, else the column's first status, which the hub
 * judges and refuses in its own words. No client judges a transition.
 */
export function dropFields(statuses: readonly string[], moves: Moves | null): WorkFields {
  const allowed = (key: string): boolean =>
    moves !== null &&
    moves.moves.some((move) => (isCategory(key) ? move.category === key && move.to === null : move.to === key));
  const byCategory = (key: string): boolean =>
    moves !== null && isCategory(key) && moves.moves.some((move) => move.category === key);
  const chosen = statuses.find(allowed) ?? statuses.find(byCategory) ?? statuses[0]!;
  return isCategory(chosen) ? { status: chosen } : { status_id: chosen };
}

/** A drop of `row` on a column: its moves read, then one write of its status with its rank before the column's first
 *  card (`first`; none for an empty column). The store holds the hub's row once it answers. */
export async function dropOnColumn(
  context: TasksContext,
  row: TaskRow,
  statuses: readonly string[],
  first: string | null,
): Promise<TaskRow> {
  // the moves only choose among the column's statuses; without them the hub judges the column's first status
  const moves = await loadMoves(context, row.task_id).catch(() => null);
  const fields: WorkFields = {
    ...dropFields(statuses, moves),
    ...(first !== null && first !== row.task_id && { rank: { before_task_id: first } }),
  };
  // a `409 conflict` with `rank` wrote nothing, neither the status nor the rank: the same write goes again, a few times
  return 'rank' in fields ? withRankResend(() => putFields(context, row, fields)) : putFields(context, row, fields);
}
