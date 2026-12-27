// The bounds of the records of a pull request and the to-dos of a task that the contract fixtures of `api.test.ts` do
// not reach: every field of a record, a finding and a to-do out of form (`core/records/model.ts`), the refusals before a
// to-do's text is sealed, a sign-out while the texts are read, and events of a form that is no text
// (`core/records/sealed.ts`, `core/records/api.ts`).
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { addTodo, readFindings, readPull, readRecords, readTaskTodos, pullPath } from '../../../src/core/records/api';
import {
  blockersFirst,
  CI_OMITTED,
  type Finding,
  isFinding,
  isPullRecord,
  isTodo,
  MAX_FINDINGS,
  MAX_JOBS,
  MAX_LANES,
  MAX_PASSES,
} from '../../../src/core/records/model';
import { OPERATION_PARAMS, readReleaseTexts, sealTodo, TASK_TODO } from '../../../src/core/records/sealed';
import { putEvents } from '../../../src/core/store/slices/events';
import { blockOrg } from '../../../src/core/store/slices/orgs';
import { type TaskWorld, taskWorld } from '../tasks/world';
import {
  AT,
  eventsRoute,
  HEAD,
  NO_EVENTS,
  NUMBER,
  otherRecord,
  OTHER_SESSION,
  PERSON,
  pullAnswer,
  putTodoAddText,
  putVerdict,
  putVerified,
  R1,
  REPO,
  reviewRecord,
  SESSION,
  TASK,
  TODO1,
  TODO2,
  todoRow,
  todosAnswer,
} from './fixtures';

const REF = { repo: REPO, number: NUMBER };

async function rejects(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    return (error as { code?: string }).code ?? 'other';
  }
  return 'resolved';
}

/** Each of `bad` is refused by `check`, named by its changes. */
const refusesEach = (check: (value: unknown) => boolean, base: object, bad: readonly Record<string, unknown>[]) => {
  expect(check(base)).toBe(true);
  for (const changes of bad) expect([changes, check({ ...base, ...changes })]).toEqual([changes, false]);
};

describe('the forms of a record', () => {
  it('refuses a review with a run, passes, models or counts out of bounds', () => {
    const base = reviewRecord(R1, 1, {});
    const review = (changes: Record<string, unknown>) => ({ review: { ...base.review, ...changes } });
    refusesEach(isPullRecord, base, [
      { review: null },
      review({ run: 3 }),
      review({ passes: 0 }),
      review({ passes: 1.5 }),
      review({ passes: MAX_PASSES + 1 }),
      review({ models: 'model-a' }),
      review({ models: [] }),
      review({ models: Array.from({ length: MAX_LANES + 1 }, () => 'model-a') }),
      review({ models: [7] }),
      review({ models: ['no spaces here'] }),
      review({ counts: null }),
      review({ counts: { merge_blocker: 0, task_todo: 0 } }),
    ]);
  });

  it('refuses a record without its number, kind, head, session, task or time', () => {
    refusesEach(isPullRecord, reviewRecord(R1, 1, {}), [
      { id: 'r1' },
      { number: 0 },
      { kind: 'other' },
      { head_sha: 'HEAD' },
      { session_id: 'session' },
      { task_id: 'task' },
      { at: 'yesterday' },
    ]);
  });

  it('refuses local CI facts out of form, and on another kind of record', () => {
    const job = { id: 'web-unit', result: 'pass', exit_code: 0, duration_ms: 10, timeout_ms: 1000 };
    const facts = {
      base_sha: HEAD,
      ran_at: AT,
      runner_version: null,
      private: false,
      passed: true,
      omitted: null,
      counts: { pass: 1, fail: 0, error: 0, timeout: 0, not_applicable: 0 },
      jobs: [job],
    };
    const local = (changes: Record<string, unknown>) => ({ local_ci: { ...facts, ...changes } });
    refusesEach(isPullRecord, otherRecord(R1, 'local_ci', { local_ci: facts }), [
      { local_ci: 'passed' },
      local({ base_sha: 'develop' }),
      local({ ran_at: 'today' }),
      local({ runner_version: -1 }),
      local({ private: 'no' }),
      local({ passed: 1 }),
      local({ omitted: 'other' }),
      local({ counts: null }),
      local({ counts: { pass: 1 } }),
      local({ jobs: null }),
      local({ jobs: Array.from({ length: MAX_JOBS + 1 }, () => job) }),
      local({ jobs: [{ ...job, id: 'Not a job' }] }),
    ]);
    expect(isPullRecord(otherRecord(R1, 'local_ci', { local_ci: { ...facts, runner_version: 3 } }))).toBe(true);
    for (const omitted of CI_OMITTED)
      expect(isPullRecord(otherRecord(R1, 'local_ci', { local_ci: { ...facts, omitted } }))).toBe(true);
    expect(isPullRecord(otherRecord(R1, 'notice', { local_ci: facts }))).toBe(false);
  });

  it('refuses visual facts with a key of another name', () => {
    const visual = { base_sha: 'c'.repeat(40), result: 'approved', defects: 0, files: 1, digest: 'd'.repeat(64) };
    const { digest, ...rest } = visual;
    refusesEach(isPullRecord, otherRecord(R1, 'visual_review', { visual }), [{ visual: { ...rest, hash: digest } }]);
  });

  it('refuses a finding or a to-do with one field out of form', () => {
    const finding = { record_id: R1, position: 1, class: 'hint', harm: null, todo_id: null };
    expect(isFinding(null)).toBe(false);
    refusesEach(isFinding, finding, [
      { record_id: 'r1' },
      { position: 0 },
      { position: MAX_FINDINGS + 1 },
      { class: 'other' },
      { todo_id: 'todo' },
    ]);
    expect(isTodo(null)).toBe(false);
    refusesEach(isTodo, todoRow(TODO1, 1), [
      { id: 'todo' },
      { task_id: 'task' },
      { position: 0 },
      { state: 'later' },
      { record_id: 'r1' },
      { finding_position: 0 },
      { pull: 7 },
      { session_id: 'session' },
      { created_by: 'person' },
      { created_at: 'yesterday' },
      { state_at: null },
      { state: 'dropped', dropped_by: 'person' },
    ]);
  });

  it('orders the findings of one class by their position', () => {
    const at = (position: number, name: Finding['class']): Finding => ({
      record_id: R1,
      position,
      class: name,
      harm: null,
      todo_id: null,
    });
    const sorted = blockersFirst([at(3, 'hint'), at(4, 'task_todo'), at(1, 'hint'), at(2, 'task_todo')]);
    expect(sorted.map((item) => item.position)).toEqual([2, 4, 1, 3]);
  });
});

describe('the answers out of bounds', () => {
  it('takes a number as the cursor of the next page and refuses an empty text', async () => {
    const t = await taskWorld();
    const route = `GET ${pullPath(t.org, REF)}/records`;
    t.client.on(route, () => ({ records: [], next: 41 }));
    expect((await readRecords(t.context, t.org, REF, null)).nextCursor).toBe('41');
    t.client.on(route, () => ({ records: [], next: '' }));
    expect(await rejects(readRecords(t.context, t.org, REF, null))).toBe('unavailable');
  });

  it('takes a merged and a closed pull request and refuses another state', async () => {
    const t = await taskWorld();
    for (const state of ['merged', 'closed'] as const) {
      t.client.on(`GET ${pullPath(t.org, REF)}`, () => pullAnswer({ state }));
      expect((await readPull(t.context, t.org, REF)).state).toBe(state);
    }
    t.client.on(`GET ${pullPath(t.org, REF)}`, () => pullAnswer({ state: 'draft' }));
    expect(await rejects(readPull(t.context, t.org, REF))).toBe('unavailable');
  });

  it('refuses more findings or to-dos than a page holds', async () => {
    const t = await taskWorld();
    const finding = { record_id: R1, position: 1, class: 'hint', harm: null, todo_id: null };
    t.client.on(`GET /v1/orgs/${t.org}/records/${R1}/findings`, () => ({
      record: reviewRecord(R1, 1, {}),
      findings: Array.from({ length: MAX_FINDINGS + 1 }, () => finding),
    }));
    expect(await rejects(readFindings(t.context, t.org, R1))).toBe('unavailable');
    for (const answer of [null, { todos: 'none' }, todosAnswer(Array(51).fill(todoRow(TODO1, 1)), 51)]) {
      t.client.on(`GET /v1/tasks/${TASK}/todos`, () => answer);
      expect(await rejects(readTaskTodos(t.context, t.org, t.wg, TASK, null))).toBe('unavailable');
    }
  });

  it('adds no to-do when the event route does not say where it stored the text', async () => {
    const t = await taskWorld();
    for (const answer of [
      null,
      { results: 'none' },
      { results: [] },
      { results: [{ scope_id: t.org, scope_seq: 900 }] },
      { results: [{ scope_id: t.wg, scope_seq: 'last' }] },
    ]) {
      t.client.on('POST /v1/events', () => answer);
      expect([answer, await rejects(addTodo(t.context, t.org, t.wg, TASK, 'Write the docs'))]).toEqual([
        answer,
        'unavailable',
      ]);
    }
    expect(t.client.of(`POST /v1/tasks/${TASK}/todos`)).toHaveLength(0);
  });

  it('enters the text of a to-do nowhere when its answer comes after a sign-out', async () => {
    const t = await taskWorld();
    t.client.on('POST /v1/events', () => {
      t.store.reset();
      return { results: [{ scope_id: t.wg, scope_seq: 900 }] };
    });
    t.client.on(`POST /v1/tasks/${TASK}/todos`, (body) => ({
      todo: todoRow((body as { todo_id: string }).todo_id, 3),
      open_todos: 1,
    }));
    await addTodo(t.context, t.org, t.wg, TASK, 'Write the docs');
    expect(t.ingested).toEqual([]);
  });
});

describe('sealing the text of a to-do', () => {
  const seal = (t: TaskWorld) => sealTodo(t.context, t.org, t.wg, TASK, TODO1, 'Write the docs');

  it('needs a signed-in person, an unblocked organization and its log', async () => {
    const nobody = await taskWorld();
    nobody.store.update('me', (me) => ({ ...me, userId: null }));
    expect(await rejects(seal(nobody))).toBe('unauthorized');
    const locked = await taskWorld();
    locked.store.update('me', (me) => ({ ...me, identity: null }));
    expect(await rejects(seal(locked))).toBe('unauthorized');
    const blocked = await taskWorld();
    blockOrg(blocked.store, blocked.org, { code: 'log_fork', stored: null, served: null, lh: 3 });
    expect(await rejects(seal(blocked))).toBe('log_fork');
    const t = await taskWorld();
    const unknown = '0190f000-0000-7000-8000-0000000000ff';
    expect(await rejects(sealTodo(t.context, unknown, t.wg, TASK, TODO1, 'x'))).toBe('log_empty');
  });

  it('asks the log job once for a missing key, then refuses with epoch_stale', async () => {
    const t = await taskWorld();
    const keys = t.store.getState().orgs.byId[t.org]!.keys;
    const hold = (held: typeof keys) =>
      t.store.update('orgs', (orgs) => ({
        ...orgs,
        byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, keys: held } },
      }));
    hold(new Map());
    expect(await rejects(seal(t))).toBe('epoch_stale');
    expect(t.context.refreshLog).toHaveBeenCalledTimes(1);
    t.context.refreshLog.mockImplementation(async () => {
      hold(keys);
      return true;
    });
    expect((await seal(t)).header).toMatchObject({ kind: TASK_TODO, ref: TODO1, task: TASK });
  });
});

describe('the texts of the events', () => {
  /** The summary the page shows of the one review record at the head. */
  async function summary(t: TaskWorld): Promise<string | null> {
    t.client.on(`GET ${pullPath(t.org, REF)}`, () => pullAnswer({ head_records: [reviewRecord(R1, 1, {})] }));
    return (await readPull(t.context, t.org, REF, () => t.wg)).head[0]!.text?.summary ?? null;
  }

  it('takes only a verdict of the session with its facts as the summary', async () => {
    const t = await taskWorld();
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    const header = { session: SESSION, task: TASK };
    putVerdict(t, 'Another session', { session: OTHER_SESSION });
    putVerdict(t, 'Another pull request', { number: NUMBER + 1 });
    putVerdict(t, 'Another repository', { repo: 'dfxswiss/other' });
    putVerified(t, OPERATION_PARAMS, header, null);
    putVerified(t, OPERATION_PARAMS, header, { type: 'github.comment', params: {} });
    putVerified(t, OPERATION_PARAMS, header, { type: 'review.verdict', params: null });
    putVerified(t, OPERATION_PARAMS, header, { type: 'review.verdict', params: { repo: 7 } });
    const facts = { repo: REPO, number: NUMBER, head_sha: HEAD };
    putVerified(t, OPERATION_PARAMS, header, { type: 'review.verdict', params: { ...facts, summary: 'No record' } });
    putVerdict(t, 'The one summary');
    expect(await summary(t)).toBe('The one summary');
  });

  it('has no summary when the verdict carries none', async () => {
    const t = await taskWorld();
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    putVerdict(t, '   ');
    expect(await summary(t)).toBeNull();
  });

  it('counts an event without any readable header as no candidate', async () => {
    const t = await taskWorld();
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    const entry = putVerdict(t, 'The one summary');
    // the kind stands in the event itself; its header names neither a session nor a task
    putEvents(t.store, t.wg, [
      {
        ...entry,
        scopeSeq: entry.scopeSeq + 500,
        status: 'unverifiable',
        header: null,
        body: null,
        event: { header: { kind: OPERATION_PARAMS } },
      },
    ]);
    expect(await summary(t)).toBe('The one summary');
  });

  it('reads nothing on after a sign-out during a page or while its events are entered', async () => {
    const during = await taskWorld();
    putVerdict(during, 'A summary');
    during.client.on(eventsRoute(during.wg), () => {
      during.store.reset();
      return NO_EVENTS;
    });
    expect(await summary(during)).toBeNull();
    expect(during.ingested).toEqual([]);
    const entering = await taskWorld();
    putVerdict(entering, 'A summary');
    entering.client.on(eventsRoute(entering.wg), () => ({ events: [], next_before: 5, head: 0 }));
    entering.context.ingest.mockImplementation(async () => entering.store.reset());
    expect(await summary(entering)).toBeNull();
    expect(entering.client.of(eventsRoute(entering.wg))).toHaveLength(1);
  });

  it("names no text of a release record while its session's events go on beyond the walk", async () => {
    const t = await taskWorld();
    const facts = { type: 'release_review', outcome: 'pass', findings: 0 };
    const record = otherRecord(R1, 'release', { release: { ...facts, base: 'main' } });
    putVerified(
      t,
      OPERATION_PARAMS,
      { session: SESSION, task: TASK },
      {
        type: 'github.comment',
        params: { repo: REPO, number: NUMBER, body: 'Passed.', release_record: { ...facts, head_sha: HEAD } },
      },
    );
    let next = 900;
    t.client.on(eventsRoute(t.wg), () => ({ events: [], next_before: (next -= 1), head: 0 }));
    const read = () => readReleaseTexts(t.context, t.org, t.wg, REPO, record as never);
    expect(await read()).toEqual([]);
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    expect(await read()).toEqual(['Passed.']);
  });

  it('takes no event without a body as the text of a to-do, and hides no other event of an order', async () => {
    const t = await taskWorld();
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    putVerified(t, OPERATION_PARAMS, { ref: TODO1, session: SESSION, task: TASK }, null);
    putTodoAddText(t, TODO1, 'Its operation says this');
    const bound = '0190f000-0000-7000-8000-0000000000f1';
    const text = putVerified(t, TASK_TODO, { id: bound, ref: TODO2, task: TASK, author: PERSON }, { text: 'An order' });
    // an unopened event of the same to-do with another ID is not the one its creation stored
    putEvents(t.store, t.wg, [
      {
        ...text,
        scopeSeq: text.scopeSeq + 500,
        status: 'locked',
        body: null,
        header: { ...text.header!, id: '0190f000-0000-7000-8000-0000000000f2' },
      },
    ]);
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () =>
      todosAnswer(
        [
          todoRow(TODO1, 1, { origin: 'session', session_id: SESSION, created_by: null }),
          todoRow(TODO2, 2, { origin: 'order', text_event_id: bound }),
        ],
        2,
      ),
    );
    const page = await readTaskTodos(t.context, t.org, t.wg, TASK, null);
    expect(page.rows.map((row) => row.text)).toEqual(['Its operation says this', 'An order']);
  });

  it('hands a refusal of the pull request on', async () => {
    const t = await taskWorld();
    t.client.on(`GET ${pullPath(t.org, REF)}`, () => {
      throw new HubError('forbidden', 403);
    });
    expect(await rejects(readPull(t.context, t.org, REF))).toBe('forbidden');
  });
});
