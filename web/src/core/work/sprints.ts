// Sprints, the backlog and story points in the web client (ADR-906 section 4; work package WM-21). The hub holds and
// computes them (WM-07, `org:member`, routes of work management, 03-api.md section 4.6.14): the sprints of a stored board
// of mode Scrum (`GET /v1/orgs/{org}/boards/{board}/sprints`), the backlog of a board (`GET …/boards/{board}/backlog`:
// the sprints that take tasks with their counts, estimates and first five tasks - the page shows three of them
// (`SPRINT_TASKS_SHOWN` of `BacklogScreen.tsx`) - then the backlog proper with its first ten), one part of it page by page (`GET …/backlog/tasks`), a sprint's health (the board view's `summary.sprint`), and
// the acts on a sprint - create (`PUT /v1/orgs/{org}/sprints/{sprint}` under the client's ID), start, complete, archive.
// The client counts nothing of its own (invariant 7): every figure the pages show is one of these answers.
//
// - **The names** of a sprint - its name and goal - are the sealed `sprint.profile` of the organization (header `ref` =
//   the sprint's ID, the newest verified event in form wins). A sprint without one, or whose newest one this browser
//   cannot open, is named by its number ("Sprint 3"), the hub's (invariant 16).
// - **Planning** is the one write of a task's fields (`PUT /v1/tasks/{task}/fields` with `sprint_id`, null for the
//   backlog), and a move within the order the rank of the task (`POST /v1/tasks/rank`); the hub judges both - the
//   capacity of a sprint, a sub-task following its parent - and the page shows its answer (drag and drop of WM-06).
// - **Story points** are the field `points` of the same write (a whole number from 0 to 999, null for none).
// - **The reader's zone** goes with every read that brings readers or counts days (`tz`, `core/work/zone.ts`).
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { ScopeEvents } from '../store/slices/events';
import { isTaskRow, putTasks, type TaskRow } from '../store/slices/tasks';
import type { OwnType } from '../store/slices/work';
import { changeOrgEvent, newestByRef, readKindToStart, refLocked } from '../tasks/org-events';
import type { TasksContext } from '../tasks/pull';
import { putFields } from '../tasks/tickets';
import { boardOf, type Board } from './board';
import { SPRINT_PROFILE } from './kinds';
import type { WorkRow } from './naming';
import { levelOf } from './parents';
import { putListReaders } from './reader';
import {
  healthOf,
  type Split,
  type Sprint,
  type SprintHealth,
  sprintOf,
  type SprintState,
  SPRINT_STATES,
} from './sprint-forms';
import { readWithZone } from './zone';

/** The tasks of one page of a part's full list (the hub's default). */
export const BACKLOG_PAGE = 50;
/** The planned and active sprints of a board at most (the hub's bound, scope `board`). */
export const SPRINTS_OPEN_MAX = 20;
/** The tasks a sprint holds at most, every sub-task counted (`agent_hub.workplan.store.CAPACITY`). */
export const CAPACITY = 50;
/** Story points: a whole number from 0 to 999. */
export const POINTS_MAX = 999;
/** A sprint's name (1-60 characters, one line) and goal (1-1000 characters), as `sprint.profile` takes them. */
export const SPRINT_NAME_MAX = 60;
export const SPRINT_GOAL_MAX = 1000;
/** A sprint is at most 366 days long (the hub's bound). */
export const SPRINT_DAYS_MAX = 366;

export { healthOf, type Split, type Sprint, type SprintHealth, sprintOf, type SprintState, SPRINT_STATES };

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const DAY = /^\d{4}-\d{2}-\d{2}$/;
const CURSOR = /^[A-Za-z0-9_-]{1,256}$/;

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

/** Whether `text` can name a sprint (an ID of the hub), e.g. the `?sprint=` of an address. */
export const isSprintId = (text: string | null): text is string => text !== null && UUID.test(text);

/** A sprint the backlog shows, with the hub's figures and its first tasks by rank. */
export interface BacklogSprint {
  readonly sprint: Sprint;
  readonly count: number;
  readonly estimate: number;
  readonly ids: readonly string[];
}

/** The backlog proper: the hub's count and estimate over its first 1000 tasks (`more`: it holds more). */
export interface BacklogPart {
  readonly count: number;
  readonly estimate: number;
  readonly more: boolean;
  readonly ids: readonly string[];
}

export interface Backlog {
  readonly board: Board;
  readonly sprints: readonly BacklogSprint[];
  readonly backlog: BacklogPart;
  readonly sprintsPlanned: number;
}

const rowsOf = (value: unknown): TaskRow[] | null =>
  Array.isArray(value) && value.every(isTaskRow) ? (value as TaskRow[]) : null;

/** The backlog in its form with its rows, or null. */
export function backlogOf(body: unknown): (Backlog & { readonly rows: readonly TaskRow[] }) | null {
  if (!isRecord(body) || !Array.isArray(body.sprints) || !isRecord(body.backlog)) return null;
  const board = boardOf(body.board);
  if (board === null || !isCount(body.sprints_planned)) return null;
  const rows: TaskRow[] = [];
  const sprints: BacklogSprint[] = [];
  for (const item of body.sprints) {
    if (!isRecord(item)) return null;
    const sprint = sprintOf(item.sprint);
    const tasks = rowsOf(item.tasks);
    if (sprint === null || tasks === null || !isCount(item.count) || !isCount(item.estimate)) return null;
    rows.push(...tasks);
    sprints.push({ sprint, count: item.count, estimate: item.estimate, ids: tasks.map((row) => row.task_id) });
  }
  const { count, estimate, more } = body.backlog;
  const tasks = rowsOf(body.backlog.tasks);
  if (tasks === null || !isCount(count) || !isCount(estimate) || typeof more !== 'boolean') return null;
  rows.push(...tasks);
  return {
    board,
    sprints,
    backlog: { count, estimate, more, ids: tasks.map((row) => row.task_id) },
    sprintsPlanned: body.sprints_planned,
    rows,
  };
}

/** One page of a part of the backlog (a sprint, or the backlog proper). */
export interface BacklogPage {
  readonly ids: readonly string[];
  readonly next: string | null;
  readonly total: number;
  readonly estimate: number;
  readonly more: boolean;
}

export function backlogPageOf(body: unknown): (BacklogPage & { readonly rows: readonly TaskRow[] }) | null {
  if (!isRecord(body)) return null;
  const rows = rowsOf(body.tasks);
  if (rows === null || !isCount(body.total) || !isCount(body.estimate) || typeof body.more !== 'boolean') return null;
  if (!(body.next_cursor === null || (typeof body.next_cursor === 'string' && CURSOR.test(body.next_cursor)))) {
    return null;
  }
  return {
    rows,
    ids: rows.map((row) => row.task_id),
    next: body.next_cursor,
    total: body.total,
    estimate: body.estimate,
    more: body.more,
  };
}

/** The sprints of one read of a board's list. */
export function sprintsOf(body: unknown): readonly Sprint[] | null {
  if (!isRecord(body) || !Array.isArray(body.sprints)) return null;
  const sprints = body.sprints.map(sprintOf);
  return sprints.some((sprint) => sprint === null) ? null : (sprints as Sprint[]);
}

// --- the addresses ---

const e = encodeURIComponent;

function withParams(path: string, params: Readonly<Record<string, string | null | undefined>>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) if (value != null) search.set(key, value);
  const text = search.toString();
  return text === '' ? path : `${path}?${text}`;
}

export const backlogPath = (org: string, board: string, query: string | null, zone: string | null): string =>
  withParams(`/v1/orgs/${e(org)}/boards/${e(board)}/backlog`, { query, tz: zone });

/** What a read of one part of the backlog asks: a sprint (null: the backlog proper), the hub part of a query, a page. */
export interface PartAsk {
  readonly sprint: string | null;
  readonly query?: string | null;
  readonly cursor?: string | null;
  readonly limit?: number;
}

export const backlogTasksPath = (org: string, board: string, ask: PartAsk, zone: string | null): string =>
  withParams(`/v1/orgs/${e(org)}/boards/${e(board)}/backlog/tasks`, {
    sprint: ask.sprint,
    query: ask.query,
    cursor: ask.cursor,
    limit: ask.limit === undefined ? null : String(ask.limit),
    tz: zone,
  });

export const sprintsPath = (org: string, board: string, state: SprintState, limit: number): string =>
  withParams(`/v1/orgs/${e(org)}/boards/${e(board)}/sprints`, { state, limit: String(limit) });

/** The route of a sprint, or of an act on it; each written out, so the Routes table of agent-parity.md finds it. */
export const sprintPath = (org: string, sprint: string, act?: 'start' | 'complete' | 'archive'): string => {
  const [o, s] = [e(org), e(sprint)];
  if (act === 'start') return `/v1/orgs/${o}/sprints/${s}/start`;
  if (act === 'complete') return `/v1/orgs/${o}/sprints/${s}/complete`;
  if (act === 'archive') return `/v1/orgs/${o}/sprints/${s}/archive`;
  return `/v1/orgs/${o}/sprints/${s}`;
};

// --- the reads ---

/** Reads the backlog of a board (module comment); its tasks and their readers enter the store. */
export async function loadBacklog(
  context: TasksContext,
  org: string,
  board: string,
  query: string | null,
): Promise<Backlog> {
  const generation = context.store.generation;
  const body = await readWithZone(context.store.getState(), (zone) =>
    context.client.request('GET', backlogPath(org, board, query, zone)),
  );
  const found = backlogOf(body);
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
  const { rows: _rows, ...backlog } = found;
  return backlog;
}

/** Reads one page of a part of the backlog; its tasks and their readers enter the store. */
export async function loadBacklogTasks(
  context: TasksContext,
  org: string,
  board: string,
  ask: PartAsk,
): Promise<BacklogPage> {
  const generation = context.store.generation;
  const body = await readWithZone(context.store.getState(), (zone) =>
    context.client.request('GET', backlogTasksPath(org, board, ask, zone)),
  );
  const found = backlogPageOf(body);
  if (found === null) throw new HubError('unavailable', 200);
  if (context.store.generation === generation) {
    putTasks(context.store, found.rows);
    putListReaders(context.store, body, found.ids);
  }
  const { rows: _rows, ...page } = found;
  return page;
}

/** The sprints a board shows or plans into: its active one, then its planned ones by number. Two bounded reads - one
 *  of the active sprint, one of the planned ones (at most `SPRINTS_OPEN_MAX`) - since the board's list is ordered by
 *  number and a closed sprint may be numbered after a planned one. */
export async function loadOpenSprints(context: TasksContext, org: string, board: string): Promise<readonly Sprint[]> {
  const [active, planned] = await Promise.all(
    (['active', 'planned'] as const).map(async (state) => {
      const found = sprintsOf(
        await context.client.request('GET', sprintsPath(org, board, state, state === 'active' ? 1 : SPRINTS_OPEN_MAX)),
      );
      if (found === null) throw new HubError('unavailable', 200);
      return found.filter((sprint) => sprint.state === state && !sprint.archived);
    }),
  );
  return [...active!, ...[...planned!].sort((a, b) => a.number - b.number)];
}

// --- the acts on a sprint ---

function sprintAnswer(body: unknown): Sprint {
  const sprint = isRecord(body) ? sprintOf(body.sprint) : null;
  if (sprint === null) throw new HubError('unavailable', 200);
  return sprint;
}

/** Creates a planned sprint of `board` under `id`, the client's UUIDv7 chosen once (a repetition of the same request
 *  changes nothing at the hub). */
export async function createSprint(context: TasksContext, org: string, board: string, id: string): Promise<Sprint> {
  return sprintAnswer(await context.client.request('PUT', sprintPath(org, id), { body: { board_id: board } }));
}

/** Starts a planned sprint with its days (UTC days `YYYY-MM-DD`). */
export async function startSprint(
  context: TasksContext,
  org: string,
  sprint: string,
  start: string,
  end: string,
): Promise<Sprint> {
  return sprintAnswer(
    await context.client.request('POST', sprintPath(org, sprint, 'start'), {
      body: { start_date: start, end_date: end },
    }),
  );
}

/** Completes the active sprint: its open tasks go to the planned sprint `to`, else to the backlog (the hub decides
 *  which it may move, invariant 1). `moved` and `toBacklog` are the hub's counts over the tasks the reader reads. */
export async function completeSprint(
  context: TasksContext,
  org: string,
  sprint: string,
  to: string | null,
): Promise<{ readonly sprint: Sprint; readonly moved: number; readonly toBacklog: number }> {
  const body = await context.client.request('POST', sprintPath(org, sprint, 'complete'), {
    body: to === null ? {} : { to_sprint_id: to },
  });
  const done = sprintAnswer(body);
  const record = body as Record<string, unknown>;
  if (!isCount(record.moved) || !isCount(record.to_backlog)) throw new HubError('unavailable', 200);
  return { sprint: done, moved: record.moved, toBacklog: record.to_backlog };
}

/** Archives a planned sprint: its tasks go to the backlog (`toBacklog`: the hub's count over the tasks the reader
 *  reads). */
export async function archiveSprint(
  context: TasksContext,
  org: string,
  sprint: string,
): Promise<{ readonly sprint: Sprint; readonly toBacklog: number }> {
  const body = await context.client.request('POST', sprintPath(org, sprint, 'archive'), { body: {} });
  const done = sprintAnswer(body);
  const record = body as Record<string, unknown>;
  if (!isCount(record.to_backlog)) throw new HubError('unavailable', 200);
  return { sprint: done, toBacklog: record.to_backlog };
}

/** Reads one sprint (the full list of its tasks names it by its number where it has no name). */
export async function loadSprint(context: TasksContext, org: string, sprint: string): Promise<Sprint> {
  return sprintAnswer(await context.client.request('GET', sprintPath(org, sprint)));
}

/** Whether the hub moves `row` only with its parent (`agent_hub.workplan.task_fields.settle`): a sub-task with a parent
 *  follows its parent's sprint; `own` is its own type where it has one (an own type not read yet counts as standard). */
export function followsParent(row: TaskRow, own: OwnType | null): boolean {
  const parent = (row as WorkRow).parent_id;
  return typeof parent === 'string' && parent !== '' && levelOf(row, own) === 'subtask';
}

/** Why the hub refused an act on sprints, where the shared reading (`dnd.ts`, `refusalOf`) has no words for it: a
 *  sprint at its capacity (`413 quota_exceeded`, scope `sprint`), the board's active sprint (`409 sprint_active`), a
 *  sprint that changed meanwhile (`409 state`), a start of a sprint or a board archived meanwhile (`409 archived`), and
 *  a sprint the task may not enter (`400` at `/sprint_id`). The hub answers the last one alike for a sub-task that
 *  follows its parent and for a sprint that no longer takes tasks (completed or archived meanwhile, `_check` of
 *  `task_fields`), so `follows` - whether the task is a sub-task with a parent (`followsParent`) - tells them apart:
 *  `parent` or `closed`. Null for every other answer. */
export function sprintRefusal(
  error: unknown,
  follows = false,
): 'capacity' | 'parent' | 'closed' | 'active' | 'state' | 'archived' | null {
  if (!(error instanceof HubError)) return null;
  const detail = isRecord(error.detail) ? error.detail : {};
  // the bound of a board's sprints (scope `board`) has its own words where it can happen: "Create sprint" stays off
  if (error.code === 'quota_exceeded' && isRecord(detail.quota) && detail.quota.scope === 'sprint') return 'capacity';
  if (error.status === 400 && Array.isArray(detail.pointers) && detail.pointers.includes('/sprint_id')) {
    return follows ? 'parent' : 'closed';
  }
  if (error.code === 'conflict' && detail.reason === 'sprint_active') return 'active';
  if (error.code === 'conflict' && detail.reason === 'state') return 'state';
  if (error.code === 'conflict' && detail.reason === 'archived') return 'archived';
  return null;
}

/** Plans `row` into `sprint` (null: the backlog), the one write of its fields; the store holds the hub's row. */
export function planTask(context: TasksContext, row: TaskRow, sprint: string | null): Promise<TaskRow> {
  return putFields(context, row, { sprint_id: sprint });
}

// --- story points ---

/** The story points of a row (null: none, or a row from a hub before them). */
export function pointsOf(row: TaskRow): number | null {
  const points = (row as TaskRow & { readonly points?: unknown }).points;
  return Number.isSafeInteger(points) && (points as number) >= 0 && (points as number) <= POINTS_MAX
    ? (points as number)
    : null;
}

/** The sprint of a row (null: the backlog, or a row from a hub before sprints). */
export function sprintOfRow(row: TaskRow): string | null {
  const sprint = (row as TaskRow & { readonly sprint_id?: unknown }).sprint_id;
  return typeof sprint === 'string' && UUID.test(sprint) ? sprint : null;
}

/** Points as the person typed them: `''` for none (null), a whole number from 0 to 999, else `undefined` (refused before
 *  anything is sent). */
export function typedPoints(text: string): number | null | undefined {
  const value = text.trim();
  if (value === '') return null;
  if (!/^\d{1,3}$/.test(value)) return undefined;
  return Number(value);
}

// --- the sealed names ---

/** The name and goal of a sprint as the reader sees them: `named`, or `none` (none written, out of its contract, or
 *  the newest one locked for this browser): the sprint is then named by its number. */
export type SprintProfile =
  | { readonly kind: 'named'; readonly name: string; readonly goal: string | null }
  | { readonly kind: 'locked' }
  | { readonly kind: 'none' };

const codePoints = (text: string): number => [...text].length;
const isSprintName = (value: unknown): value is string =>
  typeof value === 'string' && value.length > 0 && codePoints(value) <= SPRINT_NAME_MAX && !/[\r\n]/.test(value);
const isGoal = (value: unknown): value is string =>
  typeof value === 'string' && value.length > 0 && codePoints(value) <= SPRINT_GOAL_MAX;

/** The profile of the sprint `ref` in the organization's events. */
export function sprintProfile(scope: ScopeEvents | undefined, ref: string): SprintProfile {
  if (scope === undefined) return { kind: 'none' };
  if (refLocked(scope, SPRINT_PROFILE, ref)) return { kind: 'locked' };
  const body = newestByRef(scope, SPRINT_PROFILE).get(ref)?.body;
  // a body out of its contract is no profile (a member wrote it; the hub cannot check a sealed body)
  if (!isRecord(body) || !isSprintName(body.name)) return { kind: 'none' };
  if (Object.keys(body).some((key) => key !== 'name' && key !== 'goal')) return { kind: 'none' };
  if (body.goal !== undefined && !isGoal(body.goal)) return { kind: 'none' };
  return { kind: 'named', name: body.name, goal: (body.goal as string | undefined) ?? null };
}

/** A name as the person typed it, trimmed; null when it breaks the contract (1-60 characters, one line). */
export function checkedSprintName(text: string): string | null {
  const name = text.trim();
  return isSprintName(name) ? name : null;
}

/** A goal as typed, trimmed: `''` for none; null when it is longer than the contract takes. */
export function checkedGoal(text: string): string | null {
  const goal = text.trim();
  return codePoints(goal) <= SPRINT_GOAL_MAX ? goal : null;
}

/** Reads every sprint profile of `org` to the start (names are never decided on a bounded pull), at every visit. */
export function readSprintNames(context: TasksContext, org: string): Promise<number> {
  return readKindToStart(context, org, SPRINT_PROFILE);
}

/** Seals the name and goal of the sprint `ref` (`changeOrgEvent`: the newest event read first, refused while it is
 *  locked); an empty goal is left out. */
export async function writeSprintProfile(
  context: TasksContext,
  org: string,
  ref: string,
  name: string,
  goal: string,
): Promise<void> {
  await changeOrgEvent(context, org, SPRINT_PROFILE, ref, () => ({ name, ...(goal !== '' && { goal }) }));
}

/** The days of a sprint the person typed, as the hub takes them: both, the end not before the start, at most 366 days;
 *  else the problem's code. */
export function sprintDaysProblem(start: string, end: string): 'missing' | 'order' | 'long' | null {
  if (!DAY.test(start) || !DAY.test(end)) return 'missing';
  if (end < start) return 'order';
  const days = (Date.parse(`${end}T00:00:00Z`) - Date.parse(`${start}T00:00:00Z`)) / 86_400_000 + 1;
  return days > SPRINT_DAYS_MAX ? 'long' : null;
}
