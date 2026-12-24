// Hub answers of the records of a pull request and the to-dos of a task (docs/platform/pull-request-records.md,
// "Shapes") for the core and UI tests, and their texts as the event reader holds them.
//
// - The records: the contract of DFXswiss/agent#2293 (`contracts/api/pull-records.response.json`,
//   `pull-record-findings.response.json`, `pull.response.json` `head_records` and `counts`) and of #2298
//   (`pull.response.json` `decision`). Its valid fixtures are copied unchanged into `contract/` (names below) and read by
//   the tests; the helpers here build answers of the same form for the cases the fixtures do not hold.
//   - `contract/pull-with-records.json` = `contracts/fixtures/api/pull.response/valid/with-records.json` (#2293)
//   - `contract/records-basic.json`, `records-more.json` = `…/pull-records.response/valid/basic.json`, `more.json`
//   - `contract/records-notices.json` = `…/pull-records.response/valid/notices.json` (#2350: codes and login)
//   - `contract/findings-basic.json` = `…/pull-record-findings.response/valid/basic.json` (#2293)
//   - `contract/pull-decision.json`, `pull-decision-none.json` = `…/pull.response/valid/decision.json`,
//     `decision-none.json` (#2298)
// - The to-dos: the contract of DFXswiss/agent#2291 (`contracts/api/task-todos.response.json`,
//   `task-todo-post.*.json`, `task-todo-done.*.json`, `task-todo-drop.*.json`, `contracts/ops/objects.json`
//   `task_todo`). Its valid fixtures are copied unchanged into `contract/` (names below); the helpers here build answers
//   of the same form for the cases the fixtures do not hold.
//   - `contract/todos-basic.json`, `todos-empty.json` = `contracts/fixtures/api/task-todos.response/valid/basic.json`,
//     `empty.json`; `contract/todos-review-runs.json` = `…/task-todos.response/valid/review-runs.json` (#2413)
//   - `contract/todo-post-request.json`, `todo-post.json` = `…/task-todo-post.request/valid/basic.json`,
//     `…/task-todo-post.response/valid/basic.json`
//   - `contract/todo-done-request.json`, `todo-done.json` = `…/task-todo-done.request/valid/basic.json`,
//     `…/task-todo-done.response/valid/basic.json`
//   - `contract/todo-drop-request.json`, `todo-drop.json` = `…/task-todo-drop.request/valid/basic.json`,
//     `…/task-todo-drop.response/valid/basic.json`
//   - `contract/todo-reopen-request.json`, `todo-reopen.json` = `…/task-todo-reopen.request/valid/basic.json`,
//     `…/task-todo-reopen.response/valid/basic.json` (#2411)
// - The texts: a verified event as the reader stores it (`putEvents`), as the operation tests do: the reader's own
//   verification is tested where it is written. A review's text is the `operation.params` event of its
//   `review.verdict`; a person's to-do's text an event `task.todo` of its creator (`PERSON`, the `created_by` of
//   `todoRow`), a session's the `operation.params` event of its session's `task.todo_add`.
import { putEvents, type EventEntry } from '../../../src/core/store/slices/events';
import { OPERATION_PARAMS, TASK_TODO } from '../../../src/core/records/sealed';
import type { TaskWorld } from '../tasks/world';

export const TASK = '0190f000-0000-7000-8000-000000000001';
export const TASK2 = '0190f000-0000-7000-8000-000000000002';
export const SESSION = '0190f000-0000-7000-8000-0000000000a1';
export const DEVICE = '0190f000-0000-7000-8000-0000000000e1';
export const R1 = '0190f000-0000-7000-8000-0000000000d1';
export const R2 = '0190f000-0000-7000-8000-0000000000d2';
export const R3 = '0190f000-0000-7000-8000-0000000000d3';
export const R4 = '0190f000-0000-7000-8000-0000000000d4';
export const TODO1 = '0190f000-0000-7000-8000-0000000000b1';
export const TODO2 = '0190f000-0000-7000-8000-0000000000b2';
export const TODO3 = '0190f000-0000-7000-8000-0000000000b3';
/** The person who created the person's to-dos of the fixtures (`created_by`, the author of their `task.todo`). */
export const PERSON = '0190f000-0000-7000-8000-0000000000c1';
/** Another person, whose events are never the text of a to-do of `PERSON`. */
export const OTHER_PERSON = '0190f000-0000-7000-8000-0000000000c2';
/** Another session of the task. */
export const OTHER_SESSION = '0190f000-0000-7000-8000-0000000000a2';
export const HEAD = 'a'.repeat(40);
export const OLD = 'b'.repeat(40);
export const AT = '2026-12-23T10:00:00.000Z';
export const REPO = 'DFXswiss/agent';
export const NUMBER = 2292;
/** A `next` of the records' route: the time and ID of the last record of the page. */
export const NEXT = `${AT},${R4}`;

/** The route of the events of the workgroup `wg` (the query is not matched by the fake client). */
export const eventsRoute = (wg: string): string => `GET /v1/scopes/${wg}/events`;
/** An events page without events. */
export const NO_EVENTS = { events: [], next_before: null, head: 0 };

let seq = 1000;

/** A verified event of the workgroup `wg` as the reader stores it, put into the store of `t`. */
export function putVerified(
  t: TaskWorld,
  kind: string,
  header: Record<string, unknown>,
  body: unknown,
  wg: string = t.wg,
): EventEntry {
  const full = { id: `e${seq}`, kind, ts: AT, author: DEVICE, ref: '', task: '', session: '', ...header };
  const entry: EventEntry = {
    org: t.org,
    scopeId: wg,
    scopeSeq: seq++,
    receivedAt: null,
    event: { header: full },
    status: 'verified',
    code: null,
    header: full,
    body,
  };
  putEvents(t.store, wg, [entry]);
  return entry;
}

/** The sealed parameters of the `review.verdict` that gave a review record of run `run` at `head`. */
export function putVerdict(
  t: TaskWorld,
  summary: string,
  { run = 1, head = HEAD, session = SESSION, task = TASK, repo = REPO, number = NUMBER, wg = t.wg } = {},
): EventEntry {
  const operation = `0190f000-0000-7000-8000-${String(seq).padStart(12, '0')}`;
  return putVerified(
    t,
    OPERATION_PARAMS,
    { ref: operation, session, task },
    {
      operation_id: operation,
      type: 'review.verdict',
      params: {
        repo,
        number,
        head_sha: head,
        outcome: 'passed',
        summary,
        record: { run, passes: 2, models: ['model-a', 'model-b'], findings: [] },
      },
    },
    wg,
  );
}

/** The text of the person's to-do `todo` of the task `task`, the event `task.todo` written by `author`. */
export const putTodoText = (
  t: TaskWorld,
  todo: string,
  text: string,
  task: string = TASK,
  author: string = PERSON,
): EventEntry => putVerified(t, TASK_TODO, { ref: todo, task, author }, { text });

/** The text of a session's to-do `todo` of the task `task`: the sealed parameters of the `task.todo_add` of
 *  `session`. */
export const putTodoAddText = (
  t: TaskWorld,
  todo: string,
  text: string,
  task: string = TASK,
  session: string = SESSION,
): EventEntry =>
  putVerified(
    t,
    OPERATION_PARAMS,
    { ref: todo, session, task },
    { operation_id: todo, type: 'task.todo_add', params: { text } },
  );

/** The list answer of the to-dos (`{todos, next_after, open_todos}`, #2291). */
export const todosAnswer = (todos: readonly unknown[], open_todos: number, next_after: number | null = null) => ({
  todos,
  next_after,
  open_todos,
});

/** The answer of a write (`{todo, open_todos}`, #2291). */
export const writtenAnswer = (todo: unknown, open_todos: number) => ({ todo, open_todos });

/** A review record as the hub serves it. */
export function reviewRecord(
  id: string,
  run: 1 | 2,
  counts: Record<string, number>,
  overrides: Record<string, unknown> = {},
) {
  return {
    id,
    number: NUMBER,
    kind: 'review',
    head_sha: HEAD,
    session_id: SESSION,
    task_id: TASK,
    at: AT,
    review: {
      run,
      passes: 2,
      models: ['model-a', 'model-b'],
      counts: { merge_blocker: 0, task_todo: 0, hint: 0, ...counts },
    },
    ...overrides,
  };
}

/** A record of another kind as the hub serves it (a record of the hub without a session). */
export function otherRecord(id: string, kind: string, overrides: Record<string, unknown> = {}) {
  const hub = kind === 'closing' || kind === 'notice';
  return {
    id,
    number: NUMBER,
    kind,
    head_sha: HEAD,
    session_id: hub ? null : SESSION,
    task_id: hub ? null : TASK,
    at: AT,
    review: null,
    ...overrides,
  };
}

/** The counts of the records of a pull request (`pull_record_counts`). */
export const counts = (open_blockers: number, todos_left: number) => ({
  open_blockers,
  todos_left,
  contained_open_todos: 0,
});

/** The hub's row of the pull request with what the records add. */
export function pullAnswer(extra: Record<string, unknown> = {}) {
  return {
    repo: REPO,
    number: NUMBER,
    base: 'develop',
    head_sha: HEAD,
    state: 'open',
    draft: true,
    read_at: AT,
    ...extra,
  };
}

/** A stored decision of the head (`decision` of #2298). */
export function decision(verdict: string, blockers: readonly string[] = [], overrides: Record<string, unknown> = {}) {
  return {
    head_sha: HEAD,
    assessed_sha: HEAD,
    verdict,
    blockers,
    rule_version: 'mergepolicy/1',
    assessed_at: AT,
    facts_built_at: AT,
    source_changed_at: AT,
    on_head: true,
    covers: 'pull_request_rules',
    ...overrides,
  };
}

/** The findings answer of a record (`{record, findings}`). */
export const findingsAnswer = (record: Record<string, unknown>, findings: readonly unknown[]) => ({
  record,
  findings,
});

/** A to-do as the hub serves it (`open` unless named). */
export function todoRow(id: string, position: number, overrides: Record<string, unknown> = {}) {
  return {
    id,
    task_id: TASK,
    position,
    origin: 'person',
    record_id: null,
    finding_position: null,
    pull: null,
    session_id: null,
    created_by: PERSON,
    created_at: AT,
    state: 'open',
    state_at: AT,
    done: null,
    dropped_by: null,
    ...overrides,
  };
}

/** A review's to-do left by the pull request of the fixtures. */
export const reviewTodo = (id: string, position: number, overrides: Record<string, unknown> = {}) =>
  todoRow(id, position, {
    origin: 'review',
    record_id: R1,
    finding_position: 2,
    pull: { repo: REPO, number: NUMBER },
    session_id: SESSION,
    created_by: null,
    ...overrides,
  });
