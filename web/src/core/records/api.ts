// The hub calls of the records of a pull request and the to-dos of a task (docs/platform/pull-request-records.md,
// "The Agent API" and "Shapes"). Every call is one signed request to the Agent API, read at the moment a page asks for
// it and handed to that page only: nothing here reads GitHub or keeps an answer across loads (CONTRIBUTING.md, "The
// frontend shows what the database holds"). No answer carries a text: the texts come through the events of the
// workgroup and are opened in the browser (`sealed.ts`); a text that does not open is null.
//
// Reads of the records (the contracts of DFXswiss/agent#2293 and, for `decision`, #2298):
// - `readPull`: `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`, the hub's row of the pull request with what the
//   records add to it while the hub's switch `pull_records` is on: the review record of each run and the newest record
//   of every other kind at the head (`head_records`, at most `HEAD_RECORDS`), the hub's comparison of the head with the
//   reviewed heads (`review_carry`, ADR-2930) and the counts the hub keeps (`counts`); and, while the hub serves it, the
//   stored decision (`decision`). A hub whose answer has no `head_records` serves no records (`served` false), and the
//   page says nothing of them. `404 not_found`: the hub keeps no row of the pull
//   request (outside the core repositories).
// - `readRecords`: `GET …/records?before=` - the records newest first, 50 a page, `before` the `next` of the page
//   before (`{records, next, total}`); with `heads=earlier` only those of the earlier heads, with `limit` fewer a page,
//   with `sort=oldest` the oldest first.
// - `readOutside`: while the hub's switches `pull_records` and `pull_records_all_repositories` are on, a pull request
//   outside the core repositories (`404` of `readPull`) through `GET …/records?limit=1`, which then names the
//   hub's row of it (`pull`: its head, task and counts) and the records of that head (`head_records`, at most
//   `HEAD_RECORDS`, also when they lie beyond the first page), and why the hub does not merge it and who can (`hold`);
//   it has no state and no stored decision. Without the row the page rejects as `not_found`.
// - `readFindings`: `GET /v1/orgs/{org}/records/{record}/findings` - the record and its findings, at most 50, in the
//   hub's `order` (`class`, `position`; `{record, findings, total}`); `readFirstFindings` the first ones with
//   merge blockers first (`limit`, `order=class`); `readRecord` takes only the record of the same answer.
//
// The to-dos (the contracts of DFXswiss/agent#2291, `contracts/api/task-todo*.json`; the task names the organization):
// - `readTaskTodos`: `GET /v1/tasks/{task}/todos?after=` - the to-dos of a task by position, 50 a page, `after` the
//   `next_after` of the page before, and the task's count of open to-dos the hub keeps (`{todos, next_after,
//   open_todos}`); and the run of each review record the page's to-dos came from (`review_runs`, #2413), which a row
//   of a review's to-do carries as `run` (absent from an older hub).
//
// Writes of a person (the hub decides the rights of the table "The to-do list of a task" and answers the to-do as it
// stored it with the task's count of open to-dos, `{todo, open_todos}`):
// - `addTodo`: first the sealed text, the event `task.todo` of the task's workgroup with `ref` = the to-do's ID, through
//   the event route (`POST /v1/events`); then `POST /v1/tasks/{task}/todos {todo_id}` with that ID.
// - `finishTodo`: `POST …/todos/{todo}/done {repo, number, head_sha}` - done by that pull request at that head.
// - `dropTodo`: `POST …/todos/{todo}/drop {}` - a person only.
// - `reopenTodo`: `POST …/todos/{todo}/reopen {}` - a done or dropped to-do open again, a person only.
import { uuid7 } from '../encoding/ids';
import { type HubView, readViewed } from '../lists/view';
import { HubError } from '../net/signedFetch';
import { countedTotal } from '../org/pages';
import type { PullRef } from '../pulls/address';
import { isRecord } from '../registry';
import { postEvent } from '../tasks/org-events';
import type { TasksContext } from '../tasks/pull';
import {
  type Decision,
  type Finding,
  HEAD_RECORDS,
  isDecision,
  isFinding,
  isPullCounts,
  isPullRecord,
  isPullRecordPull,
  isReviewCarry,
  isSha,
  isTodo,
  isUuid,
  MAX_FINDINGS,
  PAGE,
  type PullCounts,
  type PullHold,
  type PullRecord,
  type ReviewCarry,
  type Todo,
} from './model';
import { readRecordTexts, readTodoTexts, type RecordText, sealTodo, TASK_TODO, type TextContext } from './sealed';

type Client = TextContext;

const enc = encodeURIComponent;
const invalid = (): never => {
  throw new HubError('unavailable', 200);
};

/** The path of the pull request below the organization. */
export function pullPath(org: string, ref: PullRef): string {
  const [owner, name] = ref.repo.split('/') as [string, string];
  return `/v1/orgs/${enc(org)}/pulls/${enc(owner)}/${enc(name)}/${ref.number}`;
}

const todosPath = (task: string): string => `/v1/tasks/${enc(task)}/todos`;

const findingsPath = (org: string, record: string): string => `/v1/orgs/${enc(org)}/records/${enc(record)}/findings`;

/** The cursor of the next page (`next`), handed back unread as `before`: a text or a number of the hub, null at the
 *  end. */
function cursorOf(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  if (Number.isSafeInteger(value)) return String(value);
  return typeof value === 'string' && value.length > 0 && value.length <= 256 ? value : invalid();
}

/** A record with its sealed half as the browser opened it (null: a record of the hub, or not readable here). */
export interface RecordRow {
  readonly record: PullRecord;
  readonly text: RecordText | null;
}

/** The records of a page with their texts; `wgOf` the workgroup the page knows for a task (null: unknown). */
async function recordRows(
  context: Client,
  org: string,
  repo: string,
  records: readonly PullRecord[],
  wgOf: (task: string | null) => string | null,
): Promise<RecordRow[]> {
  const texts = await readRecordTexts(context, org, repo, records, wgOf);
  return records.map((record) => ({ record, text: texts.get(record.id) ?? null }));
}

/** The records of a page by their clear facts only (the earlier heads show no text). */
const plainRows = (records: readonly PullRecord[]): RecordRow[] => records.map((record) => ({ record, text: null }));

/** The branches of a pull request, by their names. */
export interface PullBranches {
  readonly base: string;
  readonly head: string;
}

/** The pull request as the records show it. */
export interface PullView {
  readonly headSha: string;
  /** The state the hub keeps; null for a pull request outside the core repositories, whose row keeps none. */
  readonly state: 'open' | 'merged' | 'closed' | null;
  /** The base and head branch of the hub's row; null when the answer names them not. */
  readonly branches: PullBranches | null;
  /** Whether the view is of a pull request outside the core repositories (`readOutside`). */
  readonly outside: boolean;
  /** Whether the hub's answer carries the records at all (an older hub, or the records not served yet: false). */
  readonly served: boolean;
  /** The review record of each run and the newest record of every other kind at the head, in the hub's order. */
  readonly head: readonly RecordRow[];
  /** The comparisons of the head with the heads its reviews name, by run (`review_carry`, ADR-2930): why a review of an
   *  earlier head stays valid or lapsed; empty for a pull request outside the core repositories. */
  readonly carry: readonly ReviewCarry[];
  readonly counts: PullCounts | null;
  /** The stored decision, once a route serves it. */
  readonly decision: Decision | null;
  /** Why the hub does not merge a pull request outside the core repositories, and who can; null everywhere else. */
  readonly hold: PullHold | null;
}

/** The pull request with its records at the head (module comment); `not_found` rejects as the hub answered it. With
 *  `blockers` its decision holds only so many blockers and their number (`blockers_total`), without it every one. */
export async function readPull(
  context: Client,
  org: string,
  ref: PullRef,
  wgOf: (task: string | null) => string | null = () => null,
  blockers: number | null = null,
): Promise<PullView> {
  const query = blockers === null ? '' : `?blockers=${blockers}`;
  const answer = await context.client.request('GET', `${pullPath(org, ref)}${query}`);
  if (
    !isRecord(answer) ||
    typeof answer.repo !== 'string' ||
    answer.repo.toLowerCase() !== ref.repo.toLowerCase() ||
    answer.number !== ref.number ||
    !isSha(answer.head_sha) ||
    !(answer.state === 'open' || answer.state === 'merged' || answer.state === 'closed')
  ) {
    return invalid();
  }
  const records = answer.head_records;
  const served = records !== undefined;
  if (served && (!Array.isArray(records) || records.length > HEAD_RECORDS || !records.every(isPullRecord)))
    return invalid();
  // a record of another head or of another pull request is no record of this head: the answer is not used
  const head = (served ? (records as PullRecord[]) : []).filter(
    (record) => record.head_sha === answer.head_sha && record.number === ref.number,
  );
  if (head.length !== (served ? (records as PullRecord[]).length : 0)) return invalid();
  // absent from a hub before ADR-2930; at most one per run
  const carry = answer.review_carry ?? [];
  if (!Array.isArray(carry) || carry.length > 2 || !carry.every(isReviewCarry)) return invalid();
  const counts = answer.counts === undefined || answer.counts === null ? null : answer.counts;
  if (counts !== null && !isPullCounts(counts)) return invalid();
  const decision = answer.decision === undefined || answer.decision === null ? null : answer.decision;
  if (decision !== null && !isDecision(decision)) return invalid();
  return {
    headSha: answer.head_sha,
    state: answer.state,
    branches:
      typeof answer.base === 'string' && typeof answer.head === 'string'
        ? { base: answer.base, head: answer.head }
        : null,
    outside: false,
    served,
    head: await recordRows(context, org, ref.repo, head, wgOf),
    carry,
    counts: counts as PullCounts | null,
    // a decision of another head than the pull request's is not this head's decision: never shown as such
    decision:
      decision !== null && (decision as Decision).on_head && (decision as Decision).head_sha === answer.head_sha
        ? (decision as Decision)
        : null,
    hold: null,
  };
}

/** A pull request outside the core repositories (module comment, `readOutside`): the first page of its records names
 *  the hub's row of it (`pull`) and the records of the row's head (`head_records`, whatever page of the history holds
 *  them); a page without the row rejects as `not_found`, as the hub answers an unknown one. */
export async function readOutside(
  context: Client,
  org: string,
  ref: PullRef,
  wgOf: (task: string | null) => string | null = () => null,
): Promise<PullView> {
  // the page shows the records of the head alone: no more of the history than the one the hub answers at least
  const answer = await context.client.request('GET', `${pullPath(org, ref)}/records?limit=1`);
  if (!isRecord(answer) || !Array.isArray(answer.records) || answer.records.length > PAGE) return invalid();
  if (!answer.records.every(isPullRecord) || answer.records.some((record) => record.number !== ref.number))
    return invalid();
  const pull = answer.pull;
  if (pull === undefined) throw new HubError('not_found', 404);
  if (!isPullRecordPull(pull) || pull.repo !== ref.repo.toLowerCase() || pull.number !== ref.number) return invalid();
  const records = answer.head_records;
  if (!Array.isArray(records) || records.length > HEAD_RECORDS || !records.every(isPullRecord)) return invalid();
  // a record of another head or of another pull request is no record of this head: the answer is not used
  if (records.some((record) => record.head_sha !== pull.head_sha || record.number !== ref.number)) return invalid();
  return {
    headSha: pull.head_sha,
    state: null,
    branches: null,
    outside: true,
    served: true,
    head: await recordRows(context, org, ref.repo, records, wgOf),
    carry: [],
    counts: pull.counts,
    decision: null,
    hold: pull.hold ?? null,
  };
}

export interface RecordPage {
  readonly rows: readonly RecordRow[];
  readonly nextCursor: string | null;
  /** The records of every page as the hub counts them (`COUNTED_MAX`); null when it names none. */
  readonly total: number | null;
}

interface RecordsAsked {
  readonly limit?: number;
  readonly earlier?: boolean;
}

/** One page of the records of the pull request, newest first (module comment); `earlier`: only those of the other heads
 *  than its current one; `limit`: at most so many (the hub's page when not given); `view`: in its order, where the hub
 *  takes one (`core/lists/view.ts`). */
export async function readRecords(
  context: Client,
  org: string,
  ref: PullRef,
  cursor: string | null,
  { view, ...asked }: RecordsAsked & { readonly view?: HubView } = {},
): Promise<RecordPage & { readonly viewed?: boolean }> {
  return readViewed(context.client, `${pullPath(org, ref)}/records`, view, cursor, (taken) =>
    recordsPage(context, org, ref, cursor, asked, taken),
  );
}

async function recordsPage(
  context: Client,
  org: string,
  ref: PullRef,
  cursor: string | null,
  { limit, earlier = false }: RecordsAsked,
  view: HubView | null,
): Promise<RecordPage> {
  const params = new URLSearchParams();
  if (cursor !== null) params.set('before', cursor);
  if (limit !== undefined) params.set('limit', String(limit));
  if (earlier) params.set('heads', 'earlier');
  if (view !== null) params.set('sort', view.sort);
  const query = params.toString();
  const answer = await context.client.request('GET', `${pullPath(org, ref)}/records${query === '' ? '' : `?${query}`}`);
  if (!isRecord(answer) || !Array.isArray(answer.records) || answer.records.length > PAGE) return invalid();
  if (!answer.records.every(isPullRecord) || answer.records.some((record) => record.number !== ref.number))
    return invalid();
  if (answer.next === undefined) return invalid();
  return { rows: plainRows(answer.records), nextCursor: cursorOf(answer.next), total: countedTotal(answer.total) };
}

/** The answer of one record with its findings (`GET …/records/{record}/findings`), its record checked. */
async function recordAnswer(
  context: Pick<Client, 'client'>,
  org: string,
  record: string,
  query = '',
): Promise<{ readonly record: PullRecord; readonly findings?: unknown; readonly total?: unknown }> {
  const answer = await context.client.request('GET', `${findingsPath(org, record)}${query}`);
  if (!isRecord(answer) || !isPullRecord(answer.record) || answer.record.id !== record) return invalid();
  return { record: answer.record, findings: answer.findings, total: answer.total };
}

/** The findings of an answer, at most `most`, every one of `record`. */
function findingsOf(found: unknown, record: string, most: number): Finding[] {
  if (!Array.isArray(found) || found.length > most) return invalid();
  if (!found.every(isFinding) || found.some((finding) => finding.record_id !== record)) return invalid();
  return found;
}

/** One record by its ID, for example the result of a release review (`core/release/reviews.ts`). */
export const readRecord = async (context: Pick<Client, 'client'>, org: string, record: string): Promise<PullRecord> =>
  (await recordAnswer(context, org, record)).record;

/** The orders of the findings the hub makes: merge blockers first, or the order of the review. */
export type FindingOrder = 'class' | 'position';

/** The findings of one record in the hub's `order`, at most 50 (module comment). */
export async function readFindings(
  context: Pick<Client, 'client'>,
  org: string,
  record: string,
  order: FindingOrder,
): Promise<Finding[]> {
  return findingsOf((await recordAnswer(context, org, record, `?order=${order}`)).findings, record, MAX_FINDINGS);
}

/** The first `limit` findings of one record, merge blockers first, with the hub's number of all of them. */
export async function readFirstFindings(
  context: Pick<Client, 'client'>,
  org: string,
  record: string,
  limit: number,
): Promise<{ readonly findings: Finding[]; readonly total: number | null }> {
  const answer = await recordAnswer(context, org, record, `?limit=${limit}&order=class`);
  return { findings: findingsOf(answer.findings, record, limit), total: countedTotal(answer.total) };
}

/** A to-do with its text as the browser opened it (null: not readable here). */
export interface TodoRow {
  readonly todo: Todo;
  readonly text: string | null;
  /** The run of the review record a review's to-do came from (`review_runs` of the list, #2413); absent for any other
   *  to-do and from an older hub. */
  readonly run?: 1 | 2;
}

export interface TodoPage {
  readonly rows: readonly TodoRow[];
  /** The position the next page starts after (`next_after`), null at the end. */
  readonly nextAfter: number | null;
  /** The to-dos of the task over all pages as the hub counts them (`total`); null when it names none. */
  readonly total: number | null;
  /** The task's count of open to-dos the hub keeps, of every page. */
  readonly openTodos: number;
}

/** The most open to-dos a task holds (`open_todos` of the contracts). */
export const OPEN_TODOS_MAX = 200;
const POSITION_MAX = 2147483647;

const isOpenTodos = (value: unknown): value is number =>
  Number.isSafeInteger(value) && (value as number) >= 0 && (value as number) <= OPEN_TODOS_MAX;

/** `review_runs` of the list (#2413): the run of each review record by its ID, at most a page of them; absent from an
 *  older hub. */
const isReviewRuns = (value: unknown): value is Readonly<Record<string, 1 | 2>> =>
  isRecord(value) &&
  Object.keys(value).length <= PAGE &&
  Object.entries(value).every(([record, run]) => isUuid(record) && (run === 1 || run === 2));

/** One page of the to-dos of the task `task` of the workgroup `wg`, by position, after the position `after` (null: the
 *  first page), at most `limit` of them (the hub's page when not given; module comment). */
export async function readTaskTodos(
  context: Client,
  org: string,
  wg: string,
  task: string,
  after: number | null,
  limit?: number,
): Promise<TodoPage> {
  const params = new URLSearchParams();
  if (after !== null) params.set('after', String(after));
  if (limit !== undefined) params.set('limit', String(limit));
  const query = params.toString();
  const answer = await context.client.request('GET', `${todosPath(task)}${query === '' ? '' : `?${query}`}`);
  if (!isRecord(answer) || !Array.isArray(answer.todos) || answer.todos.length > PAGE) return invalid();
  if (!answer.todos.every(isTodo) || answer.todos.some((todo) => todo.task_id !== task)) return invalid();
  const next = answer.next_after;
  if (
    !(next === null || (Number.isSafeInteger(next) && (next as number) >= 1 && (next as number) <= POSITION_MAX)) ||
    !isOpenTodos(answer.open_todos) ||
    !(answer.review_runs === undefined || isReviewRuns(answer.review_runs))
  )
    return invalid();
  const todos: Todo[] = answer.todos;
  const runs = new Map(Object.entries((answer.review_runs ?? {}) as Readonly<Record<string, 1 | 2>>));
  const texts = await readTodoTexts(context, org, wg, task, todos);
  const runOf = (todo: Todo): { run?: 1 | 2 } => {
    const run = todo.origin === 'review' && todo.record_id !== null ? runs.get(todo.record_id) : undefined;
    return run === undefined ? {} : { run };
  };
  return {
    rows: todos.map((todo) => ({ todo, text: texts.get(todo.id) ?? null, ...runOf(todo) })),
    nextAfter: next as number | null,
    openTodos: answer.open_todos,
    total: countedTotal(answer.total),
  };
}

/** A write's answer: the to-do as the hub left it and the task's count of open to-dos. */
export interface Written {
  readonly todo: Todo;
  readonly openTodos: number;
}

/** The answer of a write (`{todo, open_todos}`), checked against the to-do and task the write named. */
function written(answer: unknown, task: string, id: string): Written {
  if (!isRecord(answer) || !isOpenTodos(answer.open_todos)) return invalid();
  const todo = answer.todo;
  return isTodo(todo) && todo.id === id && todo.task_id === task ? { todo, openTodos: answer.open_todos } : invalid();
}

/** A to-do a person added, with its text and the task's count of open to-dos. */
export interface Added extends Written {
  readonly text: string;
}

/** Adds a to-do (module comment): stores its sealed text through the event route, reads it into the store, then
 *  registers the to-do under the same ID; answers it as the hub stored it. */
export async function addTodo(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  text: string,
): Promise<Added> {
  const generation = context.store.generation;
  const id = uuid7(context.now());
  const event = await sealTodo(context, org, wg, task, id, text);
  const stored = await postEvent(context, TASK_TODO, event);
  const result = isRecord(stored) && Array.isArray(stored.results) ? stored.results[0] : null;
  if (!isRecord(result) || result.scope_id !== wg || !Number.isSafeInteger(result.scope_seq)) return invalid();
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation === generation)
    await context.ingest(org, wg, [{ scope_seq: result.scope_seq as number, received_at: null, event }]);
  const answer = await context.client.request('POST', todosPath(task), { body: { todo_id: id } });
  return { ...written(answer, task, id), text };
}

/** The pull request and head a to-do is marked done with. */
export interface DoneBy {
  readonly repo: string;
  readonly number: number;
  readonly headSha: string;
}

/** Marks an open to-do done by a pull request at a head (module comment). */
export async function finishTodo(
  context: Pick<Client, 'client'>,
  task: string,
  todo: string,
  by: DoneBy,
): Promise<Written> {
  const answer = await context.client.request('POST', `${todosPath(task)}/${enc(todo)}/done`, {
    body: { repo: by.repo, number: by.number, head_sha: by.headSha },
  });
  return written(answer, task, todo);
}

/** Drops an open to-do (a person only, module comment). */
export async function dropTodo(context: Pick<Client, 'client'>, task: string, todo: string): Promise<Written> {
  const answer = await context.client.request('POST', `${todosPath(task)}/${enc(todo)}/drop`, { body: {} });
  return written(answer, task, todo);
}

/** Opens a done or dropped to-do again (a person only, module comment). */
export async function reopenTodo(context: Pick<Client, 'client'>, task: string, todo: string): Promise<Written> {
  const answer = await context.client.request('POST', `${todosPath(task)}/${enc(todo)}/reopen`, { body: {} });
  return written(answer, task, todo);
}

/** The refusal of a to-do's text while the task is a running review of a release (`task.review_running`). */
export const REVIEW_RUNNING = 'release_review_running';
/** The reasons of a refused to-do write that have words of their own (`records.reason.<reason>`, or the above). */
export const TODO_REASONS = ['todo_state', 'todo_exists', 'open_todos_limit', REVIEW_RUNNING] as const;

/** The reason of a refusal the hub names (`detail.reason` of `409 conflict` or `413 quota_exceeded`), else null. */
export function todoErrorReason(error: unknown): string | null {
  if (!(error instanceof HubError) || !isRecord(error.detail)) return null;
  const reason = error.detail.reason;
  return typeof reason === 'string' && (TODO_REASONS as readonly string[]).includes(reason) ? reason : null;
}
