// The boards of a topic in its settings (ADR-906 sections 3 and 4; work package WM-19d): read and written through the
// routes WM-05 and WM-07 built. The hub holds IDs, codes, numbers and times (`GET /v1/orgs/{org}/topics/{topic}/boards`,
// `PUT /v1/orgs/{org}/boards/{board}`); the names of a board and of its columns and its quick filters are the sealed
// `board.profile` of the organization (header `ref` = the board's ID), read to the start at every visit of the page and
// written through `changeOrgEvent`, which reads the board's newest profile first and refuses while it is locked.
//
// - **A board's form** (`boardOf`, `boardsOf`) and **the body of its profile** (`parseBoardProfile`) are the shared read
//   of a board in the web client: the status board of WM-20 reads the same answers and the same profile.
// - **The statuses** a board places are its status keys - a default status by its category, any other status by its
//   ID -, as the hub answers them: every live status of the topic's workflow stands in one live column of a stored board
//   or in its `unmapped` (`liveKeys`), and the computed default board has one column per live status. The page reads no
//   workflow for them and orders nothing of its own.
// - **A new board is named first, then stored**: its sealed name goes before its row, so no reader ever sees a stored
//   board without a name; its ID is chosen once by the client (a UUIDv7), so a repeated `PUT` after a lost answer is the
//   same board, and its `409 version_conflict` then means the first `PUT` arrived. **A change is the hub's row first,
//   then the profile**, as the agent tool's `board save` writes it: it sends the `version` the page read
//   (`expected_version`), and the hub refuses it with `409 version_conflict` when the board changed since (also by a
//   column or a WIP limit another writer added) - the page says so and reads again on request, it never overwrites.
// - **Not called here**: the archive and restore of a board and the change of a Scrum board to Kanban, which settles its
//   planned sprints inside the request (hub-call inventory `V31`, `V40`); they stay the agent tool's.
//
// Only an admin of the organization writes (D-906-2, the hub decides); every member reads. Code of the feature: called
// only while the hub has work management on and only by a reader of the organization's scope.
import { uuid7 } from '../encoding/ids';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { ScopeEvents } from '../store/slices/events';
import { changeOrgEvent, refEntries, refLocked } from '../tasks/org-events';
import type { TasksContext } from '../tasks/pull';
import { QueryError, parse } from '../query/parse';
import { isCategory } from './codes';
import { BOARD_KIND } from './names';

export const MODES = ['scrum', 'kanban'] as const;
export const SWIMLANES = ['none', 'assignee', 'epic', 'urgency'] as const;
export const UNITS = ['points', 'time', 'tasks'] as const;
export type Mode = (typeof MODES)[number];
export type Swimlane = (typeof SWIMLANES)[number];
export type Unit = (typeof UNITS)[number];

/** The hub's bounds (`agent_hub.boards.store`): live boards of a topic, live and stored columns of a board, the
 *  largest WIP limit. A save beyond them is refused with `413 quota_exceeded`, which the page says. */
export const LIVE_BOARDS = 10;
export const LIVE_COLUMNS = 10;
export const STORED_COLUMNS = 50;
export const WIP_MAX = 9999;
/** The bounds of the profile (`body_board_profile`): quick filters and the characters of their query. */
export const QUICK_FILTERS_MAX = 10;
export const QUERY_MAX = 2000;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const UUID7 = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const isOneOf = <T extends string>(values: readonly T[], value: unknown): value is T =>
  (values as readonly unknown[]).includes(value);
const isTime = (value: unknown): value is string | null => value === null || typeof value === 'string';
/** A status as a board's map names it: a category code for the default status of a category, else a status ID. */
const isStatusKey = (value: unknown): value is string =>
  isCategory(value) || (typeof value === 'string' && UUID.test(value));
const isStatusKeys = (value: unknown): value is string[] => Array.isArray(value) && value.every(isStatusKey);
const isWip = (value: unknown): value is number | null =>
  value === null || (Number.isSafeInteger(value) && (value as number) >= 1 && (value as number) <= WIP_MAX);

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
  readonly estimateUnit: Unit;
  readonly position: number;
  readonly version: number;
  readonly archived: boolean;
  /** Every stored column in its order, the archived ones with no statuses. */
  readonly columns: readonly BoardColumn[];
  /** The live statuses of the topic's workflow that stand in no live column. */
  readonly unmapped: readonly string[];
}

function columnOf(value: unknown): BoardColumn | null {
  if (!isRecord(value) || typeof value.column_id !== 'string' || value.column_id.length === 0) return null;
  if (!isStatusKeys(value.statuses) || !isWip(value.wip_max) || !isTime(value.archived_at)) return null;
  return { id: value.column_id, statuses: value.statuses, wipMax: value.wip_max, archived: value.archived_at !== null };
}

/** A board of the hub in its form (`board` of 03-api.md section 4.6.12), or null. */
export function boardOf(value: unknown): Board | null {
  if (!isRecord(value) || typeof value.board_id !== 'string' || value.board_id.length === 0) return null;
  if (typeof value.topic_id !== 'string' || typeof value.computed !== 'boolean') return null;
  if (!isOneOf(MODES, value.mode) || !isOneOf(SWIMLANES, value.swimlane) || !isOneOf(UNITS, value.estimate_unit)) {
    return null;
  }
  if (!isCount(value.version) || !isCount(value.position) || !isTime(value.archived_at)) return null;
  if (!Array.isArray(value.columns) || !isStatusKeys(value.unmapped)) return null;
  const columns = value.columns.map(columnOf);
  if (columns.some((item) => item === null)) return null;
  return {
    id: value.board_id,
    topic: value.topic_id,
    computed: value.computed,
    mode: value.mode,
    swimlane: value.swimlane,
    estimateUnit: value.estimate_unit,
    position: value.position,
    version: value.version,
    archived: value.archived_at !== null,
    columns: columns as BoardColumn[],
    unmapped: value.unmapped,
  };
}

/** The boards of a topic as the hub answers them, with its numbers of live and archived stored boards. */
export interface TopicBoards {
  readonly boards: readonly Board[];
  readonly live: number;
  readonly archived: number;
}

export function boardsOf(body: unknown): TopicBoards | null {
  if (!isRecord(body) || !Array.isArray(body.boards) || !isCount(body.live) || !isCount(body.archived)) return null;
  const boards = body.boards.map(boardOf);
  if (boards.some((item) => item === null)) return null;
  return { boards: boards as Board[], live: body.live, archived: body.archived };
}

const out = (): never => {
  throw new HubError('unavailable', 200);
};

// every path is a literal of its route, so the parity check of the routes the web client calls reads it
// (`tests/platform/test_agent_parity.py`)
const seg = encodeURIComponent;

/** Reads the live boards of `topic` of `org` (the computed default board first while it has no live stored board). */
export async function readTopicBoards(
  context: Pick<TasksContext, 'client'>,
  org: string,
  topic: string,
): Promise<TopicBoards> {
  const body = await context.client.request('GET', `/v1/orgs/${seg(org)}/topics/${seg(topic)}/boards`);
  return boardsOf(body) ?? out();
}

/** One column of the hub's `PUT` (`org-board-put.request.json`). */
export interface ColumnBody {
  readonly column_id: string;
  readonly statuses: readonly string[];
  readonly wip_max: number | null;
  readonly archived?: true;
}

/** The body of the hub's `PUT` of a board: its whole configuration. */
export interface BoardBody {
  readonly expected_version: number;
  readonly topic_id?: string;
  readonly mode: Mode;
  readonly swimlane: Swimlane;
  readonly estimate_unit: Unit;
  readonly columns: readonly ColumnBody[];
}

/** Stores the configuration of the board `board` (a new one under the client's ID, or a stored one at the version the
 *  page read); the answer is the board as the hub stored it. */
export async function putBoard(
  context: Pick<TasksContext, 'client'>,
  org: string,
  board: string,
  body: BoardBody,
): Promise<Board> {
  const answer = await context.client.request('PUT', `/v1/orgs/${seg(org)}/boards/${seg(board)}`, { body });
  const found = isRecord(answer) ? boardOf(answer.board) : null;
  return found?.id === board ? found : out();
}

/** Every live status of the topic's workflow as `board` places it: its live columns' statuses in their order, then the
 *  ones on no column (module comment). */
export function liveKeys(board: Board): string[] {
  return [...board.columns.filter((item) => !item.archived).flatMap((item) => item.statuses), ...board.unmapped];
}

/** The statuses a new board starts from: those of the computed default board, else of the first live stored board. */
export function templateKeys(boards: TopicBoards): string[] {
  const first = boards.boards.find((item) => !item.archived);
  return first === undefined ? [] : liveKeys(first);
}

/** What a board's settings name: its mode, its swimlane and the unit it counts in. */
export interface BoardSettings {
  readonly mode: Mode;
  readonly swimlane: Swimlane;
  readonly unit: Unit;
}

/** The body that creates a board of `topic`: one column per status of `keys`, the first `LIVE_COLUMNS` of them, each
 *  under a new ID of `newId`; the other statuses stand in no column until the person places them. */
export function newBoardBody(
  topic: string,
  settings: BoardSettings,
  keys: readonly string[],
  newId: () => string = () => uuid7(),
): BoardBody & { readonly topic_id: string } {
  return {
    expected_version: 0,
    topic_id: topic,
    mode: settings.mode,
    swimlane: settings.swimlane,
    estimate_unit: settings.unit,
    columns: keys.slice(0, LIVE_COLUMNS).map((key) => ({ column_id: newId(), statuses: [key], wip_max: null })),
  };
}

const storedColumn = (item: BoardColumn): ColumnBody =>
  item.archived
    ? { column_id: item.id, statuses: [], wip_max: item.wipMax, archived: true }
    : { column_id: item.id, statuses: item.statuses, wip_max: item.wipMax };

/** The body of a change of a board's settings: every stored column as the page read it, at the version it read. */
export function settingsBody(board: Board, settings: BoardSettings): BoardBody {
  return {
    expected_version: board.version,
    mode: settings.mode,
    swimlane: settings.swimlane,
    estimate_unit: settings.unit,
    columns: board.columns.map(storedColumn),
  };
}

// --- the columns of a board ---

/** A live column as the dialog edits it: its name and its WIP limit as typed; `stored` false for a new one. */
export interface ColumnDraft {
  readonly id: string;
  readonly name: string;
  readonly wip: string;
  readonly stored: boolean;
}

/** The columns of a board being edited: the live ones in their order, the archived ones by ID (they stay archived) and
 *  the column each live status stands in (null: none). */
export interface ColumnsDraft {
  readonly columns: readonly ColumnDraft[];
  readonly archived: readonly string[];
  readonly placement: ReadonlyMap<string, string | null>;
}

/** The draft of `board`'s columns with the names of its profile (`names`, column ID → name). */
export function columnsDraft(board: Board, names: ReadonlyMap<string, string>): ColumnsDraft {
  const live = board.columns.filter((item) => !item.archived);
  const placement = new Map<string, string | null>();
  for (const item of live) for (const key of item.statuses) placement.set(key, item.id);
  for (const key of board.unmapped) placement.set(key, null);
  return {
    columns: live.map((item) => ({
      id: item.id,
      name: names.get(item.id) ?? '',
      wip: item.wipMax === null ? '' : String(item.wipMax),
      stored: true,
    })),
    archived: board.columns.filter((item) => item.archived).map((item) => item.id),
    placement,
  };
}

/** The draft with the column `id` one step up (`by` -1) or down; null when the step leaves the list. */
export function withColumnMoved(draft: ColumnsDraft, id: string, by: -1 | 1): ColumnsDraft | null {
  const from = draft.columns.findIndex((item) => item.id === id);
  const to = from + by;
  if (from < 0 || to < 0 || to >= draft.columns.length) return null;
  const columns = [...draft.columns];
  [columns[from], columns[to]] = [columns[to]!, columns[from]!];
  return { ...draft, columns };
}

/** The draft with the status `key` in the column `column` (null: in none); a status stands in one column at most. */
export function withPlacement(draft: ColumnsDraft, key: string, column: string | null): ColumnsDraft {
  const placement = new Map(draft.placement);
  placement.set(key, column);
  return { ...draft, placement };
}

/** The draft with a new empty column `id` at the end; null at the hub's bounds of live and stored columns. */
export function withColumnAdded(draft: ColumnsDraft, id: string): ColumnsDraft | null {
  if (draft.columns.length >= LIVE_COLUMNS) return null;
  if (draft.columns.length + draft.archived.length >= STORED_COLUMNS) return null;
  return { ...draft, columns: [...draft.columns, { id, name: '', wip: '', stored: false }] };
}

/** The draft without the live column `id`: a stored one is archived (it stays named in the body and is never restored,
 *  the hub's rule), a new one goes; its statuses stand in no column. The last live column stays. */
export function withColumnArchived(draft: ColumnsDraft, id: string): ColumnsDraft {
  const found = draft.columns.find((item) => item.id === id);
  if (found === undefined || draft.columns.length <= 1) return draft;
  const placement = new Map([...draft.placement].map(([key, column]) => [key, column === id ? null : column]));
  return {
    columns: draft.columns.filter((item) => item.id !== id),
    archived: found.stored ? [...draft.archived, id] : draft.archived,
    placement,
  };
}

/** A WIP limit as typed: null for none (empty), the number from 1 to `WIP_MAX`, else undefined. */
export function checkedWip(text: string): number | null | undefined {
  const typed = text.trim();
  if (typed === '') return null;
  if (!/^[0-9]{1,4}$/.test(typed)) return undefined;
  const value = Number(typed);
  return value >= 1 && value <= WIP_MAX ? value : undefined;
}

/** The characters of `text` as the contracts count them (code points, as a JSON Schema length or pattern does), not the
 *  UTF-16 units of a JavaScript string. */
const characters = (text: string): number => [...text].length;

const isName = (value: unknown): value is string =>
  typeof value === 'string' && value.length > 0 && characters(value) <= 60 && !/[\r\n]/.test(value);

/** A board's name as the person typed it, trimmed; null when it breaks the rule of `board.profile` (1-60 characters,
 *  one line). */
export function checkedBoardName(text: string): string | null {
  const name = text.trim();
  return isName(name) ? name : null;
}

/** The body of the hub's `PUT` of `draft` over `board` with the column names of the profile (an empty name: the
 *  column is named by its statuses), or the first problem: a name or a limit out of its rule. */
export function columnsBody(
  board: Board,
  draft: ColumnsDraft,
):
  | { readonly body: BoardBody; readonly names: ReadonlyMap<string, string> }
  | { readonly problem: 'name' | 'wip'; readonly column: string } {
  const names = new Map<string, string>();
  const columns: ColumnBody[] = [];
  for (const item of draft.columns) {
    const name = item.name.trim();
    if (name !== '' && !isName(name)) return { problem: 'name', column: item.id };
    const wip = checkedWip(item.wip);
    if (wip === undefined) return { problem: 'wip', column: item.id };
    if (name !== '') names.set(item.id, name);
    const statuses = [...draft.placement].filter(([, column]) => column === item.id).map(([key]) => key);
    columns.push({ column_id: item.id, statuses, wip_max: wip });
  }
  for (const id of draft.archived) {
    const held = board.columns.find((item) => item.id === id);
    columns.push({ column_id: id, statuses: [], wip_max: held?.wipMax ?? null, archived: true });
  }
  return {
    body: {
      expected_version: board.version,
      mode: board.mode,
      swimlane: board.swimlane,
      estimate_unit: board.estimateUnit,
      columns,
    },
    names,
  };
}

// --- the sealed profile ---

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

function quickFilterOf(value: unknown): QuickFilter | null {
  if (!isRecord(value) || !Object.keys(value).every((key) => ['id', 'name', 'query', 'pinned'].includes(key))) {
    return null;
  }
  if (typeof value.id !== 'string' || !UUID7.test(value.id) || !isName(value.name)) return null;
  if (typeof value.query !== 'string' || value.query.length === 0 || characters(value.query) > QUERY_MAX) return null;
  if (!(value.pinned === undefined || typeof value.pinned === 'boolean')) return null;
  return { id: value.id, name: value.name, query: value.query, pinned: value.pinned === true };
}

/** A body of `board.profile` in its contract, else null: a member wrote it, the hub cannot check a sealed body. */
export function parseBoardProfile(body: unknown): BoardProfile | null {
  if (!isRecord(body) || !isName(body.name)) return null;
  if (!Object.keys(body).every((key) => ['name', 'columns', 'quick_filters'].includes(key))) return null;
  const columns = new Map<string, string>();
  if (body.columns !== undefined) {
    if (!isRecord(body.columns)) return null;
    const entries = Object.entries(body.columns);
    if (entries.length > STORED_COLUMNS || !entries.every(([id, name]) => UUID7.test(id) && isName(name))) return null;
    for (const [id, name] of entries) columns.set(id, name as string);
  }
  let quickFilters: QuickFilter[] = [];
  if (body.quick_filters !== undefined) {
    if (!Array.isArray(body.quick_filters) || body.quick_filters.length > QUICK_FILTERS_MAX) return null;
    const found = body.quick_filters.map(quickFilterOf);
    if (found.some((item) => item === null)) return null;
    quickFilters = found as QuickFilter[];
  }
  return { name: body.name, columns, quickFilters };
}

/** A board's profile as the reader sees it: the newest body in form, `locked` while its newest event cannot be opened
 *  here, `none` without a profile (the computed default board, or a board whose name could not be stored). */
export type HeldProfile =
  { readonly kind: 'set'; readonly profile: BoardProfile } | { readonly kind: 'locked' } | { readonly kind: 'none' };

/** The profile of `board` in the organization's events (`HeldProfile`): the newest body in form wins, as the sidebar
 *  takes the names of work management (`core/work/names.ts`). */
export function boardProfile(scope: ScopeEvents | undefined, board: string): HeldProfile {
  if (scope === undefined) return { kind: 'none' };
  if (refLocked(scope, BOARD_KIND, board)) return { kind: 'locked' };
  const entries = refEntries(scope, BOARD_KIND).get(board) ?? [];
  for (let index = entries.length - 1; index >= 0; index -= 1) {
    const profile = parseBoardProfile(entries[index]!.body);
    if (profile !== null) return { kind: 'set', profile };
  }
  return { kind: 'none' };
}

/** The body of `profile` as its contract writes it. */
export function profileBody(profile: BoardProfile): {
  name: string;
  columns: Record<string, string>;
  quick_filters: QuickFilter[];
} {
  return {
    name: profile.name,
    columns: Object.fromEntries(profile.columns),
    quick_filters: profile.quickFilters.map((item) => ({ ...item })),
  };
}

/** The newest profile read first already is what a change asks: nothing is sealed (`writeBoardProfile`). */
class Unchanged extends Error {}

/** Seals the profile `change` builds from the newest profile of `board` (null: none in form), read first and refused
 *  while it is locked (`locked`); a `change` that answers null seals nothing, because the newest profile already is
 *  what it asks - so a write repeated after a lost answer that arrived seals no second event. Answers whether an event
 *  was sealed. */
export async function writeBoardProfile(
  context: TasksContext,
  org: string,
  board: string,
  change: (held: BoardProfile | null) => BoardProfile | null,
): Promise<boolean> {
  try {
    await changeOrgEvent(context, org, BOARD_KIND, board, (state) => {
      // a locked profile never comes here: `changeOrgEvent` refused it (`locked`) before it asked for the change
      const held = boardProfile(state.events[org], board);
      const next = change(held.kind === 'set' ? held.profile : null);
      if (next === null) throw new Unchanged();
      return profileBody(next);
    });
  } catch (error) {
    if (error instanceof Unchanged) return false;
    throw error;
  }
  return true;
}

/** The column names of the newest profile `newest` with only the names the dialog changed since it opened them
 *  (`opened`) set to what it holds now (`typed`; a missing one: cleared), for the live columns `live`; every other name
 *  stays as the newest profile holds it, so another writer's name since the dialog opened is kept. Null: the dialog
 *  changed no name. */
export function changedColumnNames(
  newest: ReadonlyMap<string, string>,
  opened: ReadonlyMap<string, string>,
  typed: ReadonlyMap<string, string>,
  live: readonly string[],
): Map<string, string> | null {
  const names = new Map(newest);
  let changed = false;
  for (const id of live) {
    const now = typed.get(id);
    if (now === opened.get(id)) continue;
    changed = true;
    if (now === undefined) names.delete(id);
    else names.set(id, now);
  }
  return changed ? names : null;
}

const sameFilter = (a: QuickFilter, b: QuickFilter): boolean =>
  a.name === b.name && a.query === b.query && a.pinned === b.pinned;

/** The quick filters of the newest profile `newest` with only the filters the dialog changed since it opened them
 *  (`opened`) as it holds them now (`saved`): a changed one in its place (appended when another writer removed it), a
 *  removed one gone, an added one appended; every other filter stays as the newest profile holds it. Null: the dialog
 *  changed no filter. */
export function changedFilters(
  newest: readonly QuickFilter[],
  opened: readonly QuickFilter[],
  saved: readonly QuickFilter[],
): QuickFilter[] | null {
  const before = new Map(opened.map((item) => [item.id, item]));
  const kept = new Set(saved.map((item) => item.id));
  const removed = opened.filter((item) => !kept.has(item.id)).map((item) => item.id);
  const changed = new Map(
    saved
      .filter((item) => {
        const was = before.get(item.id);
        return was === undefined || !sameFilter(was, item);
      })
      .map((item) => [item.id, item]),
  );
  if (removed.length === 0 && changed.size === 0) return null;
  const result = newest.filter((item) => !removed.includes(item.id)).map((item) => changed.get(item.id) ?? item);
  const placed = new Set(result.map((item) => item.id));
  for (const item of changed.values()) if (!placed.has(item.id)) result.push(item);
  return result;
}

/** Whether two lists of quick filters are the same, in the same order: a write that would seal `b` over `a` changes
 *  nothing (a save repeated after a lost answer that arrived). */
export function sameFilters(a: readonly QuickFilter[], b: readonly QuickFilter[]): boolean {
  return a.length === b.length && a.every((item, index) => item.id === b[index]!.id && sameFilter(item, b[index]!));
}

/** A quick filter as typed, checked: a name, and a query of 1 to `QUERY_MAX` characters that the query parser of the
 *  web client reads (WM-11) and that names no order, because the board takes none (`400` at `/query/order`). */
export function checkedFilter(
  typed: QuickFilter,
):
  | { readonly filter: QuickFilter }
  | { readonly problem: 'name' | 'query' | 'order' }
  | { readonly problem: 'syntax'; readonly position: number } {
  const name = typed.name.trim();
  const query = typed.query.trim();
  if (!isName(name)) return { problem: 'name' };
  if (query.length === 0 || characters(query) > QUERY_MAX) return { problem: 'query' };
  try {
    if (parse(query).order.length > 0) return { problem: 'order' };
  } catch (error) {
    if (error instanceof QueryError) return { problem: 'syntax', position: error.position };
    throw error;
  }
  return { filter: { id: typed.id, name, query, pinned: typed.pinned } };
}
