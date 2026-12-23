// The hub calls of the records of a pull request and the to-dos of a task (`core/records/api.ts`), against a scripted
// client that answers in the shapes of docs/platform/pull-request-records.md "Shapes" (the routes are built by the
// sibling pull requests; these tests hold the web client to the contract): the paths and bodies, the checks of every
// answer, the texts opened in the browser, and the reasons of a refused write.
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
import { blockersFirst, type Finding, isTodo, leftBy } from '../../../src/core/records/model';
import { openTodo, PULL_RECORD, TASK_TODO, todoValid } from '../../../src/core/records/sealed';
import { idOf } from '../log/world';
import { taskWorld } from '../tasks/world';
import {
  AT,
  HEAD,
  NUMBER,
  OLD,
  otherRecord,
  pullAnswer,
  R1,
  R2,
  R3,
  recordText,
  REPO,
  reviewRecord,
  reviewTodo,
  sealed,
  TASK,
  TODO1,
  TODO2,
  todoRow,
} from './fixtures';

const REF = { repo: REPO, number: NUMBER };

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

  it('opens the head records with their texts, keeps the counts and the decision of the head', async () => {
    const t = await taskWorld();
    const texts = {
      [R1]: await recordText(t, R1, 'Two findings', [{ position: 1, file: 'a.ts', line: 3, text: 'Wrong' }]),
    };
    t.client.on(`GET ${pullPath(t.org, REF)}`, () =>
      pullAnswer({
        head_records: [reviewRecord(R1, 1, { merge_blocker: 1, hint: 1 }), otherRecord(R3, 'notice')],
        counts: { open_blockers: 1, todos_left: 0 },
        decision: {
          verdict: 'blocked',
          blockers: ['review2_missing'],
          head_sha: HEAD,
          assessed_at: '2026-12-23T10:00:00Z',
        },
        texts,
      }),
    );
    const view = await readPull(t.context, t.org, REF, () => t.wg);
    expect(view.served).toBe(true);
    expect(view.head.map((row) => row.record.id)).toEqual([R1, R3]);
    expect(view.head[0]!.text?.summary).toBe('Two findings');
    expect(view.head[0]!.text?.findings.get(1)).toEqual({ file: 'a.ts', line: 3, text: 'Wrong' });
    // a record of the hub has no sealed half
    expect(view.head[1]!.text).toBeNull();
    expect(view.counts).toEqual({ open_blockers: 1, todos_left: 0 });
    expect(view.decision?.verdict).toBe('blocked');
  });

  it('never shows the decision of another head as the head decision', async () => {
    const t = await taskWorld();
    t.client.on(`GET ${pullPath(t.org, REF)}`, () =>
      pullAnswer({ head_records: [], decision: { verdict: 'merge', blockers: [], head_sha: OLD, assessed_at: AT } }),
    );
    expect((await readPull(t.context, t.org, REF)).decision).toBeNull();
  });

  it('refuses an answer of another form as a whole', async () => {
    const t = await taskWorld();
    const answers = [
      pullAnswer({ number: 1 }),
      pullAnswer({ head_records: [reviewRecord(R1, 1, {}, { head_sha: OLD })] }),
      pullAnswer({ head_records: [reviewRecord(R1, 3 as never, {})] }),
      pullAnswer({ head_records: [], counts: { open_blockers: -1, todos_left: 0 } }),
      pullAnswer({
        head_records: [],
        decision: { verdict: 'merge', blockers: ['x'], head_sha: HEAD, assessed_at: AT },
      }),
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
  it('pages the records with the opaque cursor of the hub', async () => {
    const t = await taskWorld();
    t.client.on(`GET ${pullPath(t.org, REF)}/records`, (_body, target) =>
      target.includes('cursor=')
        ? { records: [reviewRecord(R2, 1, {}, { head_sha: OLD })], next_cursor: null }
        : { records: [reviewRecord(R1, 1, {})], next_cursor: 'c1' },
    );
    const first = await readRecords(t.context, t.org, REF, null);
    expect(first.nextCursor).toBe('c1');
    const second = await readRecords(t.context, t.org, REF, first.nextCursor);
    expect(t.client.calls[1]!.target).toBe(`${pullPath(t.org, REF)}/records?cursor=c1`);
    expect(second.rows[0]!.record.head_sha).toBe(OLD);
    expect(second.nextCursor).toBeNull();
  });

  it('refuses more than a page and a record of another pull request', async () => {
    const t = await taskWorld();
    const many = Array.from({ length: 51 }, () => reviewRecord(R1, 1, {}));
    for (const records of [many, [reviewRecord(R1, 1, {}, { number: 7 })]]) {
      t.client.on(`GET ${pullPath(t.org, REF)}/records`, () => ({ records, next_cursor: null }));
      expect(await rejects(readRecords(t.context, t.org, REF, null))).toBe('unavailable');
    }
  });

  it('reads the findings of one record and orders merge blockers first', async () => {
    const t = await taskWorld();
    const findings = [
      { record_id: R1, position: 1, class: 'hint', harm: null, todo_id: null },
      { record_id: R1, position: 2, class: 'task_todo', harm: null, todo_id: TODO1 },
      { record_id: R1, position: 3, class: 'merge_blocker', harm: 'regression', todo_id: null },
    ];
    t.client.on(`GET ${pullPath(t.org, REF)}/records/${R1}/findings`, () => ({ findings }));
    const found = await readFindings(t.context, t.org, REF, R1);
    expect(blockersFirst(found).map((item) => item.position)).toEqual([3, 2, 1]);
  });

  it('refuses a merge blocker without its harm and a finding of another record', async () => {
    const t = await taskWorld();
    const bad: Finding[][] = [
      [{ record_id: R1, position: 1, class: 'merge_blocker', harm: null, todo_id: null }],
      [{ record_id: R2, position: 1, class: 'hint', harm: null, todo_id: null }],
      [{ record_id: R1, position: 1, class: 'hint', harm: 'data', todo_id: null }],
    ];
    for (const findings of bad) {
      t.client.on(`GET ${pullPath(t.org, REF)}/records/${R1}/findings`, () => ({ findings }));
      expect(await rejects(readFindings(t.context, t.org, REF, R1))).toBe('unavailable');
    }
  });
});

describe('the to-dos of a task', () => {
  it('reads a page by position with the texts opened under the key of the task workgroup', async () => {
    const t = await taskWorld();
    const texts = { [TODO1]: await sealed(t, TASK_TODO, TODO1, { text: 'Add the test' }) };
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => ({
      todos: [todoRow(TODO1, 1), reviewTodo(TODO2, 2)],
      next_cursor: 'p2',
      texts,
    }));
    const page = await readTaskTodos(t.context, t.org, t.wg, TASK, null);
    expect(t.client.calls[0]!.target).toBe(`/v1/tasks/${TASK}/todos`);
    expect(page.rows.map((row) => row.text)).toEqual(['Add the test', null]);
    expect(page.nextCursor).toBe('p2');
    await readTaskTodos(t.context, t.org, t.wg, TASK, 'p2');
    expect(t.client.calls[1]!.target).toBe(`/v1/tasks/${TASK}/todos?cursor=p2`);
  });

  it('refuses a to-do of another task and a state without its facts', async () => {
    const t = await taskWorld();
    const bad = [
      todoRow(TODO1, 1, { task_id: '0190f000-0000-7000-8000-000000000009' }),
      todoRow(TODO1, 1, { state: 'done' }),
      todoRow(TODO1, 1, { state: 'dropped' }),
      todoRow(TODO1, 1, { origin: 'robot' }),
    ];
    for (const todo of bad) {
      t.client.on(`GET /v1/tasks/${TASK}/todos`, () => ({ todos: [todo], next_cursor: null }));
      expect(await rejects(readTaskTodos(t.context, t.org, t.wg, TASK, null))).toBe('unavailable');
    }
    expect(isTodo(todoRow(TODO1, 1, { state: 'dropped', dropped_by: t.me.id }))).toBe(true);
  });

  it('adds a to-do with its sealed text and names the organization', async () => {
    const t = await taskWorld();
    t.client.on(`POST /v1/tasks/${TASK}/todos`, (body) => ({
      todo: todoRow((body as { id: string }).id, 3, { created_by: t.me.id }),
    }));
    const row = await addTodo(t.context, t.org, t.wg, TASK, 'Write the docs');
    const body = t.client.calls[0]!.body as { org_id: string; id: string; event: unknown };
    expect(body.org_id).toBe(t.org);
    expect(row.todo.id).toBe(body.id);
    // the event opens as the to-do's text in the workgroup of the task, for exactly this to-do
    expect(await openTodo(t.store, t.org, t.wg, body.id, body.event)).toBe('Write the docs');
    expect(await openTodo(t.store, t.org, t.wg, TODO2, body.event)).toBeNull();
    expect(await openTodo(t.store, t.org, await idOf('another wg'), body.id, body.event)).toBeNull();
  });

  it('marks done with a pull request and head, and drops, naming organization and task', async () => {
    const t = await taskWorld();
    const done = { repo: REPO, number: NUMBER, head_sha: HEAD, session_id: null, by: t.me.id };
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/done`, () => ({
      todo: todoRow(TODO1, 1, { state: 'done', done }),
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
    expect(PULL_RECORD).toBe('pull.record');
  });
});
