// The hub calls of the records of a pull request and the to-dos of a task (`core/records/api.ts`), against a scripted
// client: the records' answers are the valid contract fixtures of DFXswiss/agent#2293 and #2298 (`fixtures.ts`), the
// to-dos follow the concept's "Shapes" (#2291 has no contract yet). Tested: the paths, queries and bodies, the checks
// of every answer, the texts taken from the workgroup's events, and the reasons of a refused write.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  addTodo,
  dropTodo,
  finishTodo,
  pullPath,
  readFindings,
  readPull,
  readRecords,
  readTaskTodos,
  todoErrorReason,
} from '../../../src/core/records/api';
import { blockersFirst, type Finding, HEAD_RECORDS, isTodo, leftBy } from '../../../src/core/records/model';
import { TASK_TODO, todoValid } from '../../../src/core/records/sealed';
import { taskWorld } from '../tasks/world';
import findingsBasic from './contract/findings-basic.json';
import pullDecision from './contract/pull-decision.json';
import pullDecisionNone from './contract/pull-decision-none.json';
import pullWithRecords from './contract/pull-with-records.json';
import recordsBasic from './contract/records-basic.json';
import recordsMore from './contract/records-more.json';
import {
  AT,
  counts,
  decision,
  eventsRoute,
  findingsAnswer,
  HEAD,
  NEXT,
  NO_EVENTS,
  NUMBER,
  OLD,
  otherRecord,
  pullAnswer,
  putTodoText,
  putVerdict,
  R1,
  R2,
  R3,
  REPO,
  reviewRecord,
  reviewTodo,
  SESSION,
  TASK,
  TODO1,
  TODO2,
  todoRow,
} from './fixtures';

const REF = { repo: REPO, number: NUMBER };
/** The pull request of #2293's fixtures (`dfxswiss/agent#7`; its records name 2293, the fixtures' own number). */
const FIXTURE_REF = { repo: 'dfxswiss/agent', number: 7 };

async function rejects(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    return error instanceof HubError ? error.code : ((error as { code?: string }).code ?? 'other');
  }
  return 'resolved';
}

describe('readPull', () => {
  it('reads the hub row by owner, name and number and says when no records are served', async () => {
    const t = await taskWorld();
    t.client.on(`GET ${pullPath(t.org, REF)}`, () => pullAnswer());
    const view = await readPull(t.context, t.org, REF);
    expect(t.client.calls[0]!.target).toBe(`/v1/orgs/${t.org}/pulls/DFXswiss/agent/${NUMBER}`);
    expect(view).toMatchObject({ headSha: HEAD, state: 'open', served: false, head: [], counts: null, decision: null });
  });

  it('takes the answer of the contract fixture with records and counts (#2293)', async () => {
    const t = await taskWorld();
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => pullWithRecords);
    const view = await readPull(t.context, t.org, FIXTURE_REF);
    expect(view.served).toBe(true);
    expect(view.head.map((row) => row.record.kind)).toEqual(['review']);
    expect(view.counts).toMatchObject({ open_blockers: 1, todos_left: 1 });
    // the workgroup of the record's task is unknown here: no text, and no event read
    expect(view.head[0]!.text).toBeNull();
    expect(t.client.calls).toHaveLength(1);
  });

  it('takes the stored decision of the contract fixture only while it is of the head (#2298)', async () => {
    const t = await taskWorld();
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => pullDecision);
    const view = await readPull(t.context, t.org, FIXTURE_REF);
    expect(view.served).toBe(false);
    expect(view.decision).toMatchObject({ verdict: 'wait', blockers: ['review2_missing', 'ci_pending'] });
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => pullDecisionNone);
    expect((await readPull(t.context, t.org, FIXTURE_REF)).decision).toBeNull();
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => ({
      ...pullDecision,
      decision: { ...pullDecision.decision, on_head: false },
    }));
    expect((await readPull(t.context, t.org, FIXTURE_REF)).decision).toBeNull();
  });

  it('opens the summary of a review record from the review.verdict events of the workgroup', async () => {
    const t = await taskWorld();
    putVerdict(t, 'Two findings');
    // a verdict of another head and one of the other run are not the record's
    putVerdict(t, 'Old head', { head: OLD });
    putVerdict(t, 'Second run', { run: 2 });
    t.client.on(`GET ${pullPath(t.org, REF)}`, () =>
      pullAnswer({
        head_records: [reviewRecord(R1, 1, { merge_blocker: 1, hint: 1 }), otherRecord(R3, 'notice')],
        counts: counts(1, 0),
      }),
    );
    const view = await readPull(t.context, t.org, REF, () => t.wg);
    expect(view.head.map((row) => row.record.id)).toEqual([R1, R3]);
    expect(view.head[0]!.text).toEqual({ summary: 'Two findings' });
    // a record of the hub has no sealed half
    expect(view.head[1]!.text).toBeNull();
    // the text was already in the store: no read of the events
    expect(t.client.calls).toHaveLength(1);
  });

  it('reads the events of the reviewing session when the text is not in the store, and leaves it closed', async () => {
    const t = await taskWorld();
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    t.client.on(`GET ${pullPath(t.org, REF)}`, () => pullAnswer({ head_records: [reviewRecord(R1, 1, {})] }));
    const view = await readPull(t.context, t.org, REF, () => t.wg);
    expect(view.head[0]!.text).toBeNull();
    const read = t.client.calls[1]!.target;
    expect(read).toContain(`/v1/scopes/${t.wg}/events?`);
    expect(read).toContain('kinds=operation.params');
    expect(read).toContain(`session=${SESSION}`);
    expect(read).toContain(`task=${TASK}`);
  });

  it('never shows the decision of another head as the head decision', async () => {
    const t = await taskWorld();
    t.client.on(`GET ${pullPath(t.org, REF)}`, () =>
      pullAnswer({ head_records: [], decision: decision('merge', [], { head_sha: OLD }) }),
    );
    expect((await readPull(t.context, t.org, REF)).decision).toBeNull();
  });

  it('refuses an answer of another form as a whole', async () => {
    const t = await taskWorld();
    const answers = [
      pullAnswer({ number: 1 }),
      pullAnswer({ head_records: [reviewRecord(R1, 1, {}, { head_sha: OLD })] }),
      pullAnswer({ head_records: [reviewRecord(R1, 3 as never, {})] }),
      pullAnswer({ head_records: Array.from({ length: HEAD_RECORDS + 1 }, () => otherRecord(R3, 'notice')) }),
      pullAnswer({ head_records: [], counts: { ...counts(0, 0), open_blockers: -1 } }),
      pullAnswer({ head_records: [], decision: decision('merge', ['x']) }),
      pullAnswer({ head_records: [], decision: decision('later') }),
    ];
    for (const answer of answers) {
      t.client.on(`GET ${pullPath(t.org, REF)}`, () => answer);
      expect(await rejects(readPull(t.context, t.org, REF))).toBe('unavailable');
    }
  });

  it('rejects with not_found for a pull request the hub keeps no row of', async () => {
    const t = await taskWorld();
    expect(await rejects(readPull(t.context, t.org, REF))).toBe('not_found');
  });
});

describe('readRecords and readFindings', () => {
  it('pages the records of the contract fixtures with before and next (#2293)', async () => {
    const t = await taskWorld();
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}/records`, (_body, target) =>
      target.includes('before=') ? recordsBasic : recordsMore,
    );
    const first = await readRecords(t.context, t.org, { ...FIXTURE_REF, number: 2293 }, null);
    expect(t.client.calls[0]!.target).toBe(`${pullPath(t.org, { ...FIXTURE_REF, number: 2293 })}/records`);
    expect(first.nextCursor).toBe(recordsMore.next);
    expect(first.rows.map((row) => row.text)).toEqual([null]);
    const second = await readRecords(t.context, t.org, { ...FIXTURE_REF, number: 2293 }, first.nextCursor);
    expect(t.client.calls[1]!.target).toBe(
      `${pullPath(t.org, { ...FIXTURE_REF, number: 2293 })}/records?before=${encodeURIComponent(recordsMore.next)}`,
    );
    expect(second.rows.map((row) => row.record.kind)).toEqual(['review', 'notice']);
    expect(second.nextCursor).toBeNull();
  });

  it('refuses more than a page, a record of another pull request and an answer without next', async () => {
    const t = await taskWorld();
    const many = Array.from({ length: 51 }, () => reviewRecord(R1, 1, {}));
    for (const answer of [
      { records: many, next: null },
      { records: [reviewRecord(R1, 1, {}, { number: 7 })], next: null },
      { records: [] },
      { records: [], next: 3.5 },
    ]) {
      t.client.on(`GET ${pullPath(t.org, REF)}/records`, () => answer);
      expect(await rejects(readRecords(t.context, t.org, REF, null))).toBe('unavailable');
    }
    t.client.on(`GET ${pullPath(t.org, REF)}/records`, () => ({ records: [], next: NEXT }));
    expect((await readRecords(t.context, t.org, REF, null)).nextCursor).toBe(NEXT);
  });

  it('reads the findings of the contract fixture below the organization and orders merge blockers first', async () => {
    const t = await taskWorld();
    const record = findingsBasic.record.id;
    t.client.on(`GET /v1/orgs/${t.org}/records/${record}/findings`, () => ({
      ...findingsBasic,
      findings: [...findingsBasic.findings].reverse(),
    }));
    const found = await readFindings(t.context, t.org, record);
    expect(t.client.calls[0]!.target).toBe(`/v1/orgs/${t.org}/records/${record}/findings`);
    expect(blockersFirst(found).map((item) => item.class)).toEqual(['merge_blocker', 'task_todo']);
  });

  it('refuses a merge blocker without its harm, a finding of another record and an answer of another record', async () => {
    const t = await taskWorld();
    const record = reviewRecord(R1, 1, {});
    const bad: Finding[][] = [
      [{ record_id: R1, position: 1, class: 'merge_blocker', harm: null, todo_id: null }],
      [{ record_id: R2, position: 1, class: 'hint', harm: null, todo_id: null }],
      [{ record_id: R1, position: 1, class: 'hint', harm: 'data', todo_id: null }],
    ];
    for (const findings of bad) {
      t.client.on(`GET /v1/orgs/${t.org}/records/${R1}/findings`, () => findingsAnswer(record, findings));
      expect(await rejects(readFindings(t.context, t.org, R1))).toBe('unavailable');
    }
    t.client.on(`GET /v1/orgs/${t.org}/records/${R1}/findings`, () => ({ findings: [] }));
    expect(await rejects(readFindings(t.context, t.org, R1))).toBe('unavailable');
    t.client.on(`GET /v1/orgs/${t.org}/records/${R1}/findings`, () => findingsAnswer(reviewRecord(R2, 1, {}), []));
    expect(await rejects(readFindings(t.context, t.org, R1))).toBe('unavailable');
  });
});

describe('the to-dos of a task', () => {
  it('reads a page by position with the texts of the workgroup events and pages with before and next', async () => {
    const t = await taskWorld();
    putTodoText(t, TODO1, 'Add the test');
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => ({ todos: [todoRow(TODO1, 1), reviewTodo(TODO2, 2)], next: 2 }));
    const page = await readTaskTodos(t.context, t.org, t.wg, TASK, null);
    expect(t.client.calls[0]!.target).toBe(`/v1/tasks/${TASK}/todos`);
    expect(page.rows.map((row) => row.text)).toEqual(['Add the test', null]);
    // the text of the second to-do was not in the store: one read of the task's to-do texts
    expect(t.client.calls[1]!.target).toContain(`kinds=${TASK_TODO}`);
    expect(t.client.calls[1]!.target).toContain(`task=${TASK}`);
    expect(page.nextCursor).toBe('2');
    await readTaskTodos(t.context, t.org, t.wg, TASK, '2');
    expect(t.client.calls.at(-2)!.target).toBe(`/v1/tasks/${TASK}/todos?before=2`);
  });

  it('refuses a to-do of another task, a state without its facts and an answer without next', async () => {
    const t = await taskWorld();
    const bad = [
      { todos: [todoRow(TODO1, 1, { task_id: '0190f000-0000-7000-8000-000000000009' })], next: null },
      { todos: [todoRow(TODO1, 1, { state: 'done' })], next: null },
      { todos: [todoRow(TODO1, 1, { state: 'dropped' })], next: null },
      { todos: [todoRow(TODO1, 1, { origin: 'robot' })], next: null },
      { todos: [] },
    ];
    for (const answer of bad) {
      t.client.on(`GET /v1/tasks/${TASK}/todos`, () => answer);
      expect(await rejects(readTaskTodos(t.context, t.org, t.wg, TASK, null))).toBe('unavailable');
    }
    expect(isTodo(todoRow(TODO1, 1, { state: 'dropped', dropped_by: t.me.id }))).toBe(true);
  });

  it('adds a to-do with its text sealed as an event of the task in its workgroup and names the organization', async () => {
    const t = await taskWorld();
    t.client.on(`POST /v1/tasks/${TASK}/todos`, (body) => ({
      todo: todoRow((body as { id: string }).id, 3, { created_by: t.me.id }),
    }));
    const row = await addTodo(t.context, t.org, t.wg, TASK, 'Write the docs');
    const body = t.client.calls[0]!.body as { org_id: string; id: string; event: { header: Record<string, unknown> } };
    expect(body.org_id).toBe(t.org);
    expect(row.todo.id).toBe(body.id);
    expect(row.text).toBe('Write the docs');
    expect(body.event.header).toMatchObject({
      kind: TASK_TODO,
      scope: 'wg',
      scope_id: t.wg,
      task: TASK,
      ref: body.id,
      author: t.me.id,
    });
  });

  it('marks done with a pull request and head, and drops, naming organization and task', async () => {
    const t = await taskWorld();
    const done = { repo: REPO, number: NUMBER, head_sha: HEAD, session_id: null, by: t.me.id };
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/done`, () => ({
      todo: todoRow(TODO1, 1, { state: 'done', done, state_at: AT }),
    }));
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/drop`, () => ({
      todo: todoRow(TODO1, 1, { state: 'dropped', dropped_by: t.me.id }),
    }));
    const finished = await finishTodo(t.context, t.org, TASK, TODO1, { repo: REPO, number: NUMBER, headSha: HEAD });
    expect(finished.done?.head_sha).toBe(HEAD);
    expect(t.client.calls[0]!.body).toEqual({ org_id: t.org, repo: REPO, number: NUMBER, head_sha: HEAD });
    expect((await dropTodo(t.context, t.org, TASK, TODO1)).state).toBe('dropped');
    expect(t.client.calls[1]!.body).toEqual({ org_id: t.org });
    // an answer of another to-do is refused
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/drop`, () => ({ todo: todoRow(TODO2, 1) }));
    expect(await rejects(dropTodo(t.context, t.org, TASK, TODO1))).toBe('unavailable');
  });

  it('names the reasons of a refusal that have words', () => {
    expect(todoErrorReason(new HubError('conflict', 409, { reason: 'todo_state' }))).toBe('todo_state');
    expect(todoErrorReason(new HubError('quota_exceeded', 429, { reason: 'open_todos_limit' }))).toBe(
      'open_todos_limit',
    );
    expect(todoErrorReason(new HubError('conflict', 409, { reason: 'other' }))).toBeNull();
    expect(todoErrorReason(new Error('x'))).toBeNull();
  });

  it('bounds a to-do text and tells the to-dos a pull request left', () => {
    expect(todoValid('x'.repeat(300))).toBe(true);
    expect(todoValid('x'.repeat(301))).toBe(false);
    expect(todoValid('   ')).toBe(false);
    const todo = reviewTodo(TODO1, 1) as never;
    expect(leftBy(todo, 'dfxswiss/AGENT', NUMBER)).toBe(true);
    expect(leftBy(todo, REPO, NUMBER + 1)).toBe(false);
  });
});
