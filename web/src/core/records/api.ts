// The hub calls of the records of a pull request and the to-dos of a task (docs/platform/pull-request-records.md,
// "The Agent API" and "Shapes"). Every call is one signed request to the Agent API, read at the moment a page asks for
// it and handed to that page only: nothing here reads GitHub or keeps an answer across loads (CONTRIBUTING.md, "The
// frontend shows what the database holds"). The texts come as sealed events in the same answer (`texts`, by the row's
// ID) and are opened in the browser (`sealed.ts`); a text that does not open is null.
//
// Reads (each answers at most `PAGE` rows and the cursor of the next page, opaque to the client):
// - `readPull`: `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`, the hub's row of the pull request with what the
//   records add to it: the review record of each run and the newest record of every other kind at the head
//   (`head_records`), the counts the hub keeps (`counts`) and, once a route serves it, the stored decision
//   (`decision`). A hub whose answer has none of them yet serves no records (`served` false), and the page says nothing
//   of them. `404 not_found`: the hub keeps no row of the pull request (outside the core repositories).
// - `readRecords`: `GET …/records?cursor=` - the records newest first.
// - `readFindings`: `GET …/records/{record}/findings` - the findings of one record, at most 50, in their order.
// - `readTaskTodos`: `GET /v1/tasks/{task}/todos?cursor=` - the to-dos of a task by position.
//
// Writes of a person (each names the organization and the task beside the to-do, "Shapes"; the hub decides the rights
// of the table "The to-do list of a task" and answers the to-do as it stored it):
// - `addTodo`: `POST /v1/tasks/{task}/todos {org_id, id, event}` - the ID chosen here is the `ref` of its sealed text.
// - `finishTodo`: `POST …/todos/{todo}/done {org_id, repo, number, head_sha}` - done by that pull request at that head.
// - `dropTodo`: `POST …/todos/{todo}/drop {org_id}` - a person only.
import { uuid7 } from '../encoding/ids';
import { HubError } from '../net/signedFetch';
import type { PullRef } from '../pulls/address';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import {
  type Decision,
  type Finding,
  isDecision,
  isFinding,
  isPullCounts,
  isPullRecord,
  isSha,
  isTodo,
  MAX_FINDINGS,
  PAGE,
  type PullCounts,
  type PullRecord,
  type Todo,
} from './model';
import { openRecord, openTodo, type RecordText, sealTodo } from './sealed';

type Client = Pick<TasksContext, 'client' | 'store' | 'now'>;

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

/** The sealed events of an answer by the row's ID (absent: none). */
const textsOf = (answer: Record<string, unknown>): Record<string, unknown> =>
  isRecord(answer.texts) ? answer.texts : {};

/** The cursor of the next page: an opaque text of the hub, null at the end. */
function cursorOf(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  return typeof value === 'string' && value.length > 0 && value.length <= 256 ? value : invalid();
}

/** A record with its sealed half as the browser opened it (null: a record of the hub, or not readable here). */
export interface RecordRow {
  readonly record: PullRecord;
  readonly text: RecordText | null;
}

/** The records of a page with their texts; `wg` the workgroup the page knows for a task (null: unknown). */
async function recordRows(
  context: Client,
  org: string,
  records: readonly PullRecord[],
  texts: Record<string, unknown>,
  wgOf: (task: string | null) => string | null,
): Promise<RecordRow[]> {
  return Promise.all(
    records.map(async (record) => ({
      record,
      text:
        record.session_id === null
          ? null
          : await openRecord(context.store, org, wgOf(record.task_id), record.id, texts[record.id]),
    })),
  );
}

/** The pull request as the records show it. */
export interface PullView {
  readonly headSha: string;
  readonly state: 'open' | 'merged' | 'closed';
  /** Whether the hub's answer carries the records at all (an older hub, or the records not served yet: false). */
  readonly served: boolean;
  /** The review record of each run and the newest record of every other kind at the head, in the hub's order. */
  readonly head: readonly RecordRow[];
  readonly counts: PullCounts | null;
  /** The stored decision, once a route serves it. */
  readonly decision: Decision | null;
}

/** The pull request with its records at the head (module comment); `not_found` rejects as the hub answered it. */
export async function readPull(
  context: Client,
  org: string,
  ref: PullRef,
  wgOf: (task: string | null) => string | null = () => null,
): Promise<PullView> {
  const answer = await context.client.request('GET', pullPath(org, ref));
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
  if (served && (!Array.isArray(records) || records.length > 7 || !records.every(isPullRecord))) return invalid();
  const head = (served ? (records as PullRecord[]) : []).filter((record) => record.head_sha === answer.head_sha);
  if (head.length !== (served ? (records as PullRecord[]).length : 0)) return invalid();
  const counts = answer.counts === undefined || answer.counts === null ? null : answer.counts;
  if (counts !== null && !isPullCounts(counts)) return invalid();
  const decision = answer.decision === undefined || answer.decision === null ? null : answer.decision;
  if (decision !== null && !isDecision(decision)) return invalid();
  return {
    headSha: answer.head_sha,
    state: answer.state,
    served,
    head: await recordRows(context, org, head, textsOf(answer), wgOf),
    counts: counts as PullCounts | null,
    // a decision of another head than the pull request's is not this head's decision: never shown as such
    decision: decision !== null && (decision as Decision).head_sha === answer.head_sha ? (decision as Decision) : null,
  };
}

export interface RecordPage {
  readonly rows: readonly RecordRow[];
  readonly nextCursor: string | null;
}

/** One page of the records of the pull request, newest first (module comment). */
export async function readRecords(
  context: Client,
  org: string,
  ref: PullRef,
  cursor: string | null,
  wgOf: (task: string | null) => string | null = () => null,
): Promise<RecordPage> {
  const query = cursor === null ? '' : `?cursor=${enc(cursor)}`;
  const answer = await context.client.request('GET', `${pullPath(org, ref)}/records${query}`);
  if (!isRecord(answer) || !Array.isArray(answer.records) || answer.records.length > PAGE) return invalid();
  if (!answer.records.every(isPullRecord) || answer.records.some((record) => record.number !== ref.number))
    return invalid();
  return {
    rows: await recordRows(context, org, answer.records, textsOf(answer), wgOf),
    nextCursor: cursorOf(answer.next_cursor),
  };
}

/** The findings of one record in their order, at most 50 (module comment). */
export async function readFindings(context: Client, org: string, ref: PullRef, record: string): Promise<Finding[]> {
  const answer = await context.client.request('GET', `${pullPath(org, ref)}/records/${enc(record)}/findings`);
  if (!isRecord(answer) || !Array.isArray(answer.findings) || answer.findings.length > MAX_FINDINGS) return invalid();
  if (!answer.findings.every(isFinding) || answer.findings.some((finding) => finding.record_id !== record))
    return invalid();
  return answer.findings;
}

/** A to-do with its text as the browser opened it (null: not readable here). */
export interface TodoRow {
  readonly todo: Todo;
  readonly text: string | null;
}

export interface TodoPage {
  readonly rows: readonly TodoRow[];
  readonly nextCursor: string | null;
}

const todoRow = async (context: Client, org: string, wg: string, todo: Todo, raw: unknown): Promise<TodoRow> => ({
  todo,
  text: await openTodo(context.store, org, wg, todo.id, raw),
});

/** One page of the to-dos of the task `task` of the workgroup `wg`, by position (module comment). */
export async function readTaskTodos(
  context: Client,
  org: string,
  wg: string,
  task: string,
  cursor: string | null,
): Promise<TodoPage> {
  const query = cursor === null ? '' : `?cursor=${enc(cursor)}`;
  const answer = await context.client.request('GET', `${todosPath(task)}${query}`);
  if (!isRecord(answer) || !Array.isArray(answer.todos) || answer.todos.length > PAGE) return invalid();
  if (!answer.todos.every(isTodo) || answer.todos.some((todo) => todo.task_id !== task)) return invalid();
  const texts = textsOf(answer);
  return {
    rows: await Promise.all(answer.todos.map((todo) => todoRow(context, org, wg, todo, texts[todo.id]))),
    nextCursor: cursorOf(answer.next_cursor),
  };
}

/** The to-do of a write's answer (`{todo}`), checked against the to-do and task the write named. */
function written(answer: unknown, task: string, id: string): Todo {
  const todo = isRecord(answer) ? answer.todo : null;
  return isTodo(todo) && todo.id === id && todo.task_id === task ? todo : invalid();
}

/** Adds a to-do with its sealed text (module comment); answers it as the hub stored it. */
export async function addTodo(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  text: string,
): Promise<TodoRow> {
  const id = uuid7(context.now());
  const event = await sealTodo(context, org, wg, id, text);
  const answer = await context.client.request('POST', todosPath(task), { body: { org_id: org, id, event } });
  return { todo: written(answer, task, id), text };
}

/** The pull request and head a to-do is marked done with. */
export interface DoneBy {
  readonly repo: string;
  readonly number: number;
  readonly headSha: string;
}

/** Marks an open to-do done by a pull request at a head (module comment). */
export async function finishTodo(context: Client, org: string, task: string, todo: string, by: DoneBy): Promise<Todo> {
  const answer = await context.client.request('POST', `${todosPath(task)}/${enc(todo)}/done`, {
    body: { org_id: org, repo: by.repo, number: by.number, head_sha: by.headSha },
  });
  return written(answer, task, todo);
}

/** Drops an open to-do (a person only, module comment). */
export async function dropTodo(context: Client, org: string, task: string, todo: string): Promise<Todo> {
  const answer = await context.client.request('POST', `${todosPath(task)}/${enc(todo)}/drop`, {
    body: { org_id: org },
  });
  return written(answer, task, todo);
}

/** The reasons of a refused to-do write that have words of their own (`records.reason.<reason>`). */
export const TODO_REASONS = ['todo_state', 'open_todos_limit'] as const;

/** The reason of a refusal the hub names (`detail.reason` of `409 conflict` or `429 quota_exceeded`), else null. */
export function todoErrorReason(error: unknown): string | null {
  if (!(error instanceof HubError) || !isRecord(error.detail)) return null;
  const reason = error.detail.reason;
  return typeof reason === 'string' && (TODO_REASONS as readonly string[]).includes(reason) ? reason : null;
}
