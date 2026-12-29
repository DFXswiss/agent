// The hub calls of the records of a pull request and the to-dos of a task (`core/records/api.ts`), against a scripted
// client: the answers are the valid contract fixtures of DFXswiss/agent#2293 and #2298 for the records and of #2291
// for the to-dos (`fixtures.ts`). Tested: the paths, queries and bodies, the checks of every answer, the texts taken
// from the workgroup's events, and the reasons of a refused write.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  addTodo,
  dropTodo,
  finishTodo,
  pullPath,
  readFindings,
  readFirstFindings,
  readOutside,
  readPull,
  readRecords,
  readTaskTodos,
  reopenTodo,
  todoErrorReason,
} from '../../../src/core/records/api';
import { type Finding, HEAD_RECORDS, isTodo, leftBy, PAGE } from '../../../src/core/records/model';
import { OPERATION_PARAMS, TASK_TODO, TEXT_PAGES, todoValid } from '../../../src/core/records/sealed';
import { dropEvents, type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import { type TaskWorld, taskWorld } from '../tasks/world';
import findingsBasic from './contract/findings-basic.json';
import pullDecision from './contract/pull-decision.json';
import pullDecisionFirst from './contract/pull-decision-first.json';
import pullDecisionNone from './contract/pull-decision-none.json';
import pullReviewCarried from './contract/pull-review-carried.json';
import pullReviewLapsed from './contract/pull-review-lapsed.json';
import pullWithRecords from './contract/pull-with-records.json';
import recordsBasic from './contract/records-basic.json';
import recordsMore from './contract/records-more.json';
import recordsNotices from './contract/records-notices.json';
import todoDone from './contract/todo-done.json';
import todoDoneRequest from './contract/todo-done-request.json';
import todoDrop from './contract/todo-drop.json';
import todoDropRequest from './contract/todo-drop-request.json';
import todoPost from './contract/todo-post.json';
import todoPostRequest from './contract/todo-post-request.json';
import todoReopen from './contract/todo-reopen.json';
import todoReopenRequest from './contract/todo-reopen-request.json';
import todosBasic from './contract/todos-basic.json';
import todosEmpty from './contract/todos-empty.json';
import todosReviewRuns from './contract/todos-review-runs.json';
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
  OTHER_PERSON,
  OTHER_SESSION,
  otherRecord,
  PERSON,
  pullAnswer,
  putTodoAddText,
  putTodoText,
  putVerdict,
  putVerified,
  R1,
  R2,
  R3,
  R4,
  REPO,
  reviewRecord,
  reviewTodo,
  SESSION,
  TASK,
  TODO1,
  TODO2,
  TODO3,
  todoRow,
  todosAnswer,
  writtenAnswer,
} from './fixtures';

const REF = { repo: REPO, number: NUMBER };
/** The pull request of #2293's fixtures (`dfxswiss/agent#7`; its records name 2293, the fixtures' own number). */
const FIXTURE_REF = { repo: 'dfxswiss/agent', number: 7 };

/**
 * The workgroup's event pages, newest first: reading page `i` runs `steps[i]`, which puts its events into the store as
 * the reader enters what it verified, and names a further page unless it is the last (`bounded`: always a further one;
 * `failAt`: that read fails, and every page before it names a further one, so the failing read is reached). Returns the
 * count of reads so far.
 */
function pages(t: TaskWorld, steps: readonly (() => void)[], { bounded = false, failAt = -1 } = {}): () => number {
  let reads = 0;
  t.client.on(eventsRoute(t.wg), () => {
    const index = reads;
    reads += 1;
    if (index === failAt) throw new HubError('unavailable', 503);
    steps[index]?.();
    const last = !bounded && index >= steps.length - 1 && index > failAt;
    return { events: [], next_before: last ? null : 900 - index, head: 0 };
  });
  return () => reads;
}

/** IDs of the events `task.todo` a task's creation stored as the texts of its order's to-dos (`text_event_id`). */
const EVENT1 = '0190f000-0000-7000-8000-0000000000f1';
const EVENT2 = '0190f000-0000-7000-8000-0000000000f2';
const EVENT3 = '0190f000-0000-7000-8000-0000000000f3';

/** The text of an order's to-do `todo`: the event `task.todo` with the ID `id`, by `author`. */
const putOrderText = (t: TaskWorld, todo: string, text: string, id: string, author: string = PERSON): EventEntry =>
  putVerified(t, TASK_TODO, { id, ref: todo, task: TASK, author }, { text });

/** A to-do of origin `order` whose answer names `text_event_id` (DFXswiss/agent#2412). */
const orderRow = (id: string, position: number, textEvent: string | null, overrides: Record<string, unknown> = {}) =>
  todoRow(id, position, { origin: 'order', created_by: PERSON, text_event_id: textEvent, ...overrides });

/** `entry` at the scope sequence `seq`, so that the pages below can name it. */
const at = (entry: EventEntry, seq: number): EventEntry => ({ ...entry, scopeSeq: seq });

/**
 * The workgroup's event pages of `script`, newest first, which return their events as the hub does: reading page `i`
 * puts its entries into the store, and the reader's entry of that page then evicts `evict[i]` from the store, as the
 * bounded store does with its oldest events while it enters a page (`store/slices/events.ts`). The store starts empty
 * of the scope (the entries were made in it before), and a further walk reads the same pages again. Returns the count
 * of reads so far.
 */
function evicting(
  t: TaskWorld,
  script: readonly (readonly EventEntry[])[],
  evict: Readonly<Record<number, readonly EventEntry[]>>,
): () => number {
  dropEvents(t.store, t.wg, () => true);
  let reads = 0;
  t.client.on(eventsRoute(t.wg), () => {
    const index = reads % script.length;
    reads += 1;
    const entries = script[index]!;
    putEvents(t.store, t.wg, entries);
    const last = index === script.length - 1;
    return {
      events: entries.map((entry) => ({ scope_seq: entry.scopeSeq, received_at: null, event: entry.event })),
      next_before: last ? null : Math.min(...entries.map((entry) => entry.scopeSeq)),
      head: 0,
    };
  });
  let entered = 0;
  t.context.ingest.mockImplementation(async () => {
    const gone = evict[entered % script.length] ?? [];
    entered += 1;
    dropEvents(t.store, t.wg, (entry) => gone.some((item) => item.scopeSeq === entry.scopeSeq));
  });
  return () => reads;
}

/**
 * `entry` as the reader holds an event it could not open: `locked` (the key of its epoch not held yet) with its checked
 * header, or `unverifiable` with only the header received; neither has a body.
 */
function unopened(t: TaskWorld, entry: EventEntry, status: 'locked' | 'unverifiable'): void {
  const locked = status === 'locked';
  putEvents(t.store, t.wg, [
    { ...entry, status, body: null, header: locked ? entry.header : null, code: locked ? null : 'signature_invalid' },
  ]);
}

async function rejects(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    return error instanceof HubError ? error.code : ((error as { code?: string }).code ?? 'other');
  }
  return 'resolved';
}

/** The hub's row of a pull request outside the core repositories, as the first page of its records names it. */
const outsideRow = (overrides: Record<string, unknown> = {}) => ({
  repo: REPO.toLowerCase(),
  number: NUMBER,
  head_sha: HEAD,
  task_id: TASK,
  counts: { open_blockers: 1, todos_left: 2 },
  created_at: AT,
  updated_at: AT,
  ...overrides,
});

describe('readOutside', () => {
  it('takes the head, the counts and the records of the head the hub names, whatever page holds them', async () => {
    const t = await taskWorld();
    // the history's first page holds only a record of an earlier head; the head's reviews come in head_records
    const records = [reviewRecord(R3, 2, {}, { head_sha: OLD })];
    const head = [reviewRecord(R1, 1, { merge_blocker: 1 }), reviewRecord(R2, 2, {}), otherRecord(R4, 'closing')];
    t.client.on(`GET ${pullPath(t.org, REF)}/records`, () => ({
      records,
      next: '2026-12-23T10:00:00.000000Z,0193f1a0-0000-7000-8000-000000000999',
      pull: outsideRow(),
      head_records: head,
    }));
    const view = await readOutside(t.context, t.org, REF);
    expect(t.client.calls[0]!.target).toBe(`/v1/orgs/${t.org}/pulls/DFXswiss/agent/${NUMBER}/records?limit=1`);
    expect(view).toMatchObject({ headSha: HEAD, state: null, outside: true, served: true, decision: null });
    expect(view.counts).toEqual({ open_blockers: 1, todos_left: 2 });
    expect(view.head.map((row) => row.record.id)).toEqual([R1, R2, R4]);
    expect(view.hold).toBeNull(); // an older hub names none
  });

  it('takes the hold the hub names and refuses one that is not of the contract', async () => {
    const t = await taskWorld();
    const hold = { reason: 'not_admin', merged_by: 'person', at: '2026-12-23T21:30:00.000Z' };
    const answer = (value: unknown) => () => ({
      records: [],
      next: null,
      pull: outsideRow({ hold: value }),
      head_records: [],
    });
    t.client.on(`GET ${pullPath(t.org, REF)}/records`, answer(hold));
    expect((await readOutside(t.context, t.org, REF)).hold).toEqual(hold);
    for (const wrong of [
      { ...hold, merged_by: 'admin' },
      { ...hold, reason: 'Not a code' },
      { ...hold, at: 'now' },
    ]) {
      t.client.on(`GET ${pullPath(t.org, REF)}/records`, answer(wrong));
      expect(await rejects(readOutside(t.context, t.org, REF))).toBe('unavailable');
    }
  });

  it('rejects as not found without the row and refuses a row of another pull request', async () => {
    const t = await taskWorld();
    t.client.on(`GET ${pullPath(t.org, REF)}/records`, () => ({ records: [], next: null }));
    expect(await rejects(readOutside(t.context, t.org, REF))).toBe('not_found');
    for (const pull of [
      outsideRow({ number: NUMBER + 1 }),
      outsideRow({ repo: 'dfxswiss/other' }),
      outsideRow({ counts: { open_blockers: -1, todos_left: 0 } }),
    ]) {
      t.client.on(`GET ${pullPath(t.org, REF)}/records`, () => ({ records: [], next: null, pull, head_records: [] }));
      expect(await rejects(readOutside(t.context, t.org, REF))).toBe('unavailable');
    }
  });

  it('refuses a malformed or oversized page, an invalid record and a record of another pull request', async () => {
    const t = await taskWorld();
    const pages: unknown[] = [
      null,
      { records: 'none', next: null, pull: outsideRow(), head_records: [] },
      {
        records: Array.from({ length: 51 }, () => reviewRecord(R1, 1, {})),
        next: null,
        pull: outsideRow(),
        head_records: [],
      },
      { records: [{ id: R1 }], next: null, pull: outsideRow(), head_records: [] },
      { records: [reviewRecord(R1, 1, {}, { number: NUMBER + 1 })], next: null, pull: outsideRow(), head_records: [] },
    ];
    for (const page of pages) {
      t.client.on(`GET ${pullPath(t.org, REF)}/records`, () => page);
      expect(await rejects(readOutside(t.context, t.org, REF))).toBe('unavailable');
    }
  });

  it('refuses head records that are missing, too many, invalid or of another head or pull request', async () => {
    const t = await taskWorld();
    const heads: unknown[] = [
      undefined,
      Array.from({ length: HEAD_RECORDS + 1 }, () => otherRecord(R3, 'notice')),
      [{ id: R1 }],
      [reviewRecord(R1, 1, {}, { head_sha: OLD })],
      [reviewRecord(R1, 1, {}, { number: NUMBER + 1 })],
    ];
    for (const head of heads) {
      t.client.on(`GET ${pullPath(t.org, REF)}/records`, () => ({
        records: [],
        next: null,
        pull: outsideRow(),
        head_records: head,
      }));
      expect(await rejects(readOutside(t.context, t.org, REF))).toBe('unavailable');
    }
  });
});

describe('readPull', () => {
  it('reads the hub row by owner, name and number and says when no records are served', async () => {
    const t = await taskWorld();
    t.client.on(`GET ${pullPath(t.org, REF)}`, () => pullAnswer());
    const view = await readPull(t.context, t.org, REF);
    expect(t.client.calls[0]!.target).toBe(`/v1/orgs/${t.org}/pulls/DFXswiss/agent/${NUMBER}`);
    expect(view).toMatchObject({ headSha: HEAD, state: 'open', served: false, head: [], counts: null, decision: null });
    // the branches only when the row names both
    expect(view.branches).toBeNull();
    t.client.on(`GET ${pullPath(t.org, REF)}`, () => pullAnswer({ base: 'main', head: 'staging' }));
    expect((await readPull(t.context, t.org, REF)).branches).toEqual({ base: 'main', head: 'staging' });
  });

  it('takes the answer of the contract fixture with records and counts (#2293)', async () => {
    const t = await taskWorld();
    // the copied fixture's pull request is 7 while its record names 2293, a record of another pull request that the
    // client refuses (below); here the record is the fixture's with the number of the fixture's own pull request
    const answer = {
      ...pullWithRecords,
      head_records: pullWithRecords.head_records.map((record) => ({ ...record, number: pullWithRecords.number })),
    };
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => answer);
    const view = await readPull(t.context, t.org, FIXTURE_REF);
    expect(view.served).toBe(true);
    expect(view.head.map((row) => row.record.kind)).toEqual(['review']);
    expect(view.counts).toMatchObject({ open_blockers: 1, todos_left: 1 });
    // the workgroup of the record's task is unknown here: no text, and no event read
    expect(view.head[0]!.text).toBeNull();
    expect(t.client.calls).toHaveLength(1);
  });

  it('refuses the contract fixture as it is: its record names another pull request than the answer (#2293)', async () => {
    const t = await taskWorld();
    expect(pullWithRecords.head_records[0]!.number).not.toBe(pullWithRecords.number);
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => pullWithRecords);
    expect(await rejects(readPull(t.context, t.org, FIXTURE_REF))).toBe('unavailable');
    // the same record under the pull request it names is not this answer either: the answer names 7
    const RECORD_REF = { ...FIXTURE_REF, number: pullWithRecords.head_records[0]!.number };
    t.client.on(`GET ${pullPath(t.org, RECORD_REF)}`, () => pullWithRecords);
    expect(await rejects(readPull(t.context, t.org, RECORD_REF))).toBe('unavailable');
  });

  it('takes the stored decision of the contract fixture only while it is of the head (#2298)', async () => {
    const t = await taskWorld();
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => pullDecision);
    const view = await readPull(t.context, t.org, FIXTURE_REF);
    expect(view.served).toBe(false);
    expect(view.decision).toMatchObject({ verdict: 'wait', blockers: ['review2_missing', 'ci_pending'] });
    // the first blockers, with the number of all of them (LISTS-BLOCKERS)
    const first = await readPull(t.context, t.org, FIXTURE_REF, undefined, 1);
    expect(t.client.calls.at(-1)!.target).toBe(`${pullPath(t.org, FIXTURE_REF)}?blockers=1`);
    expect(first.decision?.blockers_total).toBeUndefined();
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => pullDecisionFirst);
    const part = await readPull(t.context, t.org, FIXTURE_REF, undefined, 1);
    expect(part.decision).toMatchObject({ blockers: ['review2_missing'], blockers_total: 2 });
    for (const blockers_total of [0, 65, 1.5, '2', null]) {
      t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => ({
        ...pullDecisionFirst,
        decision: { ...pullDecisionFirst.decision, blockers_total },
      }));
      await expect(readPull(t.context, t.org, FIXTURE_REF, undefined, 1)).rejects.toMatchObject({
        code: 'unavailable',
      });
    }
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => pullDecisionNone);
    expect((await readPull(t.context, t.org, FIXTURE_REF)).decision).toBeNull();
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => ({
      ...pullDecision,
      decision: { ...pullDecision.decision, on_head: false },
    }));
    expect((await readPull(t.context, t.org, FIXTURE_REF)).decision).toBeNull();
  });

  it('takes a review carried over and one that lapsed (ADR-2930)', async () => {
    const t = await taskWorld();
    const carried = {
      ...pullReviewCarried,
      head_records: pullReviewCarried.head_records.map((record) => ({ ...record, number: pullReviewCarried.number })),
    };
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => carried);
    const view = await readPull(t.context, t.org, FIXTURE_REF);
    expect(view.head[0]!.record.review!.carried).toEqual(carried.head_records[0]!.review.carried);
    expect(view.carry).toEqual(pullReviewCarried.review_carry);
    // a carry out of contract is no carry: the whole answer is refused
    const [first, ...others] = carried.head_records;
    const broken = { ...first!, review: { ...first!.review, carried: { ...first!.review.carried, proof: 'other' } } };
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => ({ ...carried, head_records: [broken, ...others] }));
    await expect(readPull(t.context, t.org, FIXTURE_REF)).rejects.toMatchObject({ code: 'unavailable' });
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => pullReviewLapsed);
    const lapsed = await readPull(t.context, t.org, FIXTURE_REF);
    expect(lapsed.head).toEqual([]);
    expect(lapsed.carry).toMatchObject([{ run: 1, proof: null, reason: 'own_change' }]);
    // a hub before ADR-2930 names none
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => ({ ...pullReviewLapsed, review_carry: undefined }));
    expect((await readPull(t.context, t.org, FIXTURE_REF)).carry).toEqual([]);
  });

  it.each([
    ['both a proof and a reason', { proof: 'patch' }],
    ['neither', { reason: null }],
    ['an unknown reason', { reason: 'other' }],
    ['no reviewed head', { reviewed_head: 'develop' }],
    ['a run that is none', { run: 3 }],
  ])('refuses a comparison with %s', async (_name, change) => {
    const t = await taskWorld();
    const review_carry = pullReviewLapsed.review_carry.map((item) => ({ ...item, ...change }));
    t.client.on(`GET ${pullPath(t.org, FIXTURE_REF)}`, () => ({ ...pullReviewLapsed, review_carry }));
    expect(await rejects(readPull(t.context, t.org, FIXTURE_REF))).toBe('unavailable');
  });

  it('opens the summary of a carried review from the verdict of the head that was reviewed', async () => {
    const t = await taskWorld();
    putVerdict(t, 'No blocker', { head: OLD });
    const record = reviewRecord(R1, 1, {});
    const review = { ...record.review, carried: { record_id: R3, head_sha: OLD, proof: 'patch' } };
    t.client.on(`GET ${pullPath(t.org, REF)}`, () => pullAnswer({ head_records: [{ ...record, review }] }));
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    const view = await readPull(t.context, t.org, REF, () => t.wg);
    expect(view.head[0]!.text).toEqual({ summary: 'No blocker' });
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
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    const view = await readPull(t.context, t.org, REF, () => t.wg);
    expect(view.head.map((row) => row.record.id)).toEqual([R1, R3]);
    expect(view.head[0]!.text).toEqual({ summary: 'Two findings' });
    // a record of the hub has no sealed half
    expect(view.head[1]!.text).toBeNull();
    // a candidate in the store proves nothing: the session's events are read to their start
    expect(t.client.of(eventsRoute(t.wg))).toHaveLength(1);
  });

  it('opens no summary when the accepted and a refused verdict stand on separate pages', async () => {
    const t = await taskWorld();
    // the newer refused verdict on the first page, the accepted one on the second
    const reads = pages(t, [() => putVerdict(t, 'Refused'), () => putVerdict(t, 'Accepted')]);
    t.client.on(`GET ${pullPath(t.org, REF)}`, () => pullAnswer({ head_records: [reviewRecord(R1, 1, {})] }));
    const view = await readPull(t.context, t.org, REF, () => t.wg);
    expect(view.head[0]!.text).toBeNull();
    expect(reads()).toBe(2);
  });

  it('reads on when the store already holds a candidate, and opens nothing when a page holds another', async () => {
    const t = await taskWorld();
    putVerdict(t, 'Accepted');
    const reads = pages(t, [() => putVerdict(t, 'Refused')]);
    t.client.on(`GET ${pullPath(t.org, REF)}`, () => pullAnswer({ head_records: [reviewRecord(R1, 1, {})] }));
    expect((await readPull(t.context, t.org, REF, () => t.wg)).head[0]!.text).toBeNull();
    expect(reads()).toBe(1);
  });

  it('opens no summary after a walk that hit its bound or failed, and looks for it again next time', async () => {
    const t = await taskWorld();
    // one candidate on the first page, but the session's events go on beyond the bound of the walk
    const reads = pages(t, [() => putVerdict(t, 'Only one so far')], { bounded: true });
    t.client.on(`GET ${pullPath(t.org, REF)}`, () => pullAnswer({ head_records: [reviewRecord(R1, 1, {})] }));
    expect((await readPull(t.context, t.org, REF, () => t.wg)).head[0]!.text).toBeNull();
    expect(reads()).toBe(TEXT_PAGES);
    // an incomplete walk is not remembered as "no text"
    await readPull(t.context, t.org, REF, () => t.wg);
    expect(reads()).toBe(2 * TEXT_PAGES);
    // a walk whose second page failed: the first page names a further one, and its read fails
    const other = await taskWorld();
    const tried = pages(other, [() => putVerdict(other, 'Only one so far')], { failAt: 1 });
    other.client.on(`GET ${pullPath(other.org, REF)}`, () => pullAnswer({ head_records: [reviewRecord(R1, 1, {})] }));
    expect((await readPull(other.context, other.org, REF, () => other.wg)).head[0]!.text).toBeNull();
    expect(tried()).toBe(2);
  });

  it('decides from the events the walk took when the store evicted an older competing verdict since', async () => {
    const t = await taskWorld();
    const refused = at(putVerdict(t, 'Refused'), 400);
    const accepted = at(putVerdict(t, 'Accepted'), 500);
    const other = at(putVerdict(t, 'Second run', { run: 2 }), 100);
    // both candidates on the first page; entering the second page evicts the older one, so the store holds one
    const reads = evicting(t, [[refused, accepted], [other]], { 1: [refused] });
    t.client.on(`GET ${pullPath(t.org, REF)}`, () => pullAnswer({ head_records: [reviewRecord(R1, 1, {})] }));
    expect((await readPull(t.context, t.org, REF, () => t.wg)).head[0]!.text).toBeNull();
    expect(reads()).toBe(2);
    expect(t.store.getState().events[t.wg]!.entries.has(refused.scopeSeq)).toBe(false);
  });

  it('opens no summary when a competing verdict is evicted before the walk took it, and looks for it again', async () => {
    const t = await taskWorld();
    const accepted = at(putVerdict(t, 'Accepted'), 500);
    const refused = at(putVerdict(t, 'Refused'), 100);
    // the older candidate is evicted while its own page is entered: the walk cannot tell that it was unique
    const reads = evicting(t, [[accepted], [refused]], { 1: [refused] });
    t.client.on(`GET ${pullPath(t.org, REF)}`, () => pullAnswer({ head_records: [reviewRecord(R1, 1, {})] }));
    expect((await readPull(t.context, t.org, REF, () => t.wg)).head[0]!.text).toBeNull();
    expect(reads()).toBe(2);
    // an uncertain walk is not remembered as "no text"
    await readPull(t.context, t.org, REF, () => t.wg);
    expect(reads()).toBe(4);
  });

  it('opens no summary when two verdicts of the same session, head and run compete (no operation in the record)', async () => {
    const t = await taskWorld();
    // the accepted verdict and a refused one: the record names no operation, so neither is taken
    putVerdict(t, 'Accepted');
    putVerdict(t, 'Refused');
    // the second run has one verdict only: its summary opens
    putVerdict(t, 'Second run', { run: 2 });
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    t.client.on(`GET ${pullPath(t.org, REF)}`, () =>
      pullAnswer({ head_records: [reviewRecord(R1, 1, {}), reviewRecord(R2, 2, {})] }),
    );
    const view = await readPull(t.context, t.org, REF, () => t.wg);
    expect(view.head.map((row) => row.text)).toEqual([null, { summary: 'Second run' }]);
  });

  it('opens no summary while a locked event of the session may be a competing verdict, and looks for it again', async () => {
    const t = await taskWorld();
    putVerdict(t, 'Accepted');
    // a verdict whose epoch key is not held yet: its body cannot be read, its header names the session and task
    unopened(t, putVerdict(t, 'Refused'), 'locked');
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    t.client.on(`GET ${pullPath(t.org, REF)}`, () => pullAnswer({ head_records: [reviewRecord(R1, 1, {})] }));
    expect((await readPull(t.context, t.org, REF, () => t.wg)).head[0]!.text).toBeNull();
    // not remembered as not found: the locked event may open later
    await readPull(t.context, t.org, REF, () => t.wg);
    expect(t.client.of(eventsRoute(t.wg))).toHaveLength(2);
  });

  it('opens the summary beside a locked event of another session', async () => {
    const t = await taskWorld();
    putVerdict(t, 'Accepted');
    unopened(t, putVerdict(t, 'Another session', { session: OTHER_SESSION }), 'locked');
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    t.client.on(`GET ${pullPath(t.org, REF)}`, () => pullAnswer({ head_records: [reviewRecord(R1, 1, {})] }));
    expect((await readPull(t.context, t.org, REF, () => t.wg)).head[0]!.text).toEqual({ summary: 'Accepted' });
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
    // the next check of the page walks no event pages again for a text not found
    await readPull(t.context, t.org, REF, () => t.wg);
    expect(t.client.of(eventsRoute(t.wg))).toHaveLength(1);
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
      // a record of another pull request at the same head
      pullAnswer({ head_records: [reviewRecord(R1, 1, {}, { number: 7 })] }),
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
    // the records of the fixtures name the pull request 2293
    const RECORDS_REF = { ...FIXTURE_REF, number: 2293 };
    t.client.on(`GET ${pullPath(t.org, RECORDS_REF)}/records`, (_body, target) =>
      target.includes('before=') ? recordsBasic : recordsMore,
    );
    const first = await readRecords(t.context, t.org, RECORDS_REF, null);
    expect(t.client.calls[0]!.target).toBe(`${pullPath(t.org, RECORDS_REF)}/records`);
    expect(first.nextCursor).toBe(recordsMore.next);
    expect(first.rows.map((row) => row.text)).toEqual([null]);
    const second = await readRecords(t.context, t.org, RECORDS_REF, first.nextCursor);
    expect(t.client.calls[1]!.target).toBe(
      `${pullPath(t.org, RECORDS_REF)}/records?before=${encodeURIComponent(recordsMore.next)}`,
    );
    expect(second.rows.map((row) => row.record.kind)).toEqual(['review', 'notice']);
    expect(second.nextCursor).toBeNull();
  });

  it('takes the codes and login of closing and notice records, and no code out of the catalog (#2350)', async () => {
    const t = await taskWorld();
    const RECORDS_REF = { ...FIXTURE_REF, number: 2350 };
    t.client.on(`GET ${pullPath(t.org, RECORDS_REF)}/records`, () => recordsNotices);
    const page = await readRecords(t.context, t.org, RECORDS_REF, null);
    expect(page.rows.map((row) => [row.record.kind, row.record.codes, row.record.login])).toEqual([
      ['closing', ['finished', 'review2_carried'], null],
      ['notice', ['waits_for'], 'owner-login'],
    ]);
    const closing = recordsNotices.records[0]!;
    for (const wrong of [
      { ...closing, codes: ['commented'] },
      { ...closing, codes: [] },
      { ...closing, codes: ['finished', 'finished'] },
      { ...closing, codes: ['finished', 'told', 'started', 'gave_up'] },
      { ...closing, login: 'not a login' },
      { ...closing, kind: 'local_ci' },
    ]) {
      t.client.on(`GET ${pullPath(t.org, RECORDS_REF)}/records`, () => ({ records: [wrong], next: null }));
      expect(await rejects(readRecords(t.context, t.org, RECORDS_REF, null))).toBe('unavailable');
    }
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

  it('reads the findings of the contract fixture below the organization in the order the hub is asked for', async () => {
    const t = await taskWorld();
    const record = findingsBasic.record.id;
    const path = `/v1/orgs/${t.org}/records/${record}/findings`;
    const findings = [...findingsBasic.findings].reverse();
    t.client.on(`GET ${path}`, () => ({ ...findingsBasic, findings }));
    // nothing is ordered here: the answer stands as the hub gave it
    expect(await readFindings(t.context, t.org, record, 'class')).toEqual(findings);
    expect(await readFindings(t.context, t.org, record, 'position')).toEqual(findings);
    expect(t.client.calls.map((call) => call.target)).toEqual([`${path}?order=class`, `${path}?order=position`]);
  });

  it('reads the first findings in the order of their class with the hub number of all of them', async () => {
    const t = await taskWorld();
    const record = findingsBasic.record.id;
    const route = `GET /v1/orgs/${t.org}/records/${record}/findings`;
    t.client.on(route, () => ({ ...findingsBasic, total: 12 }));
    const found = await readFirstFindings(t.context, t.org, record, 10);
    expect(t.client.calls[0]!.target).toBe(`/v1/orgs/${t.org}/records/${record}/findings?limit=10&order=class`);
    expect(found).toEqual({ findings: findingsBasic.findings, total: 12 });
    // a hub that names no number, and one that answers with more than was asked for
    t.client.on(route, () => findingsBasic);
    expect((await readFirstFindings(t.context, t.org, record, 10)).total).toBeNull();
    expect(await rejects(readFirstFindings(t.context, t.org, record, 1))).toBe('unavailable');
  });

  it('asks for the records of the earlier heads alone and takes the hub number', async () => {
    const t = await taskWorld();
    t.client.on(`GET ${pullPath(t.org, REF)}/records`, () => ({ records: [], next: null, total: 3 }));
    expect((await readRecords(t.context, t.org, REF, NEXT, { limit: 10, earlier: true })).total).toBe(3);
    const query = new URLSearchParams({ before: NEXT, limit: '10', heads: 'earlier' });
    expect(t.client.calls[0]!.target).toBe(`${pullPath(t.org, REF)}/records?${query.toString()}`);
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
      expect(await rejects(readFindings(t.context, t.org, R1, 'class'))).toBe('unavailable');
    }
    t.client.on(`GET /v1/orgs/${t.org}/records/${R1}/findings`, () => ({ findings: [] }));
    expect(await rejects(readFindings(t.context, t.org, R1, 'class'))).toBe('unavailable');
    t.client.on(`GET /v1/orgs/${t.org}/records/${R1}/findings`, () => findingsAnswer(reviewRecord(R2, 1, {}), []));
    expect(await rejects(readFindings(t.context, t.org, R1, 'class'))).toBe('unavailable');
  });
});

describe('the to-dos of a task', () => {
  it('takes the list answer of the contract fixtures with the hub count of open to-dos (#2291)', async () => {
    const t = await taskWorld();
    const task = todosBasic.todos[0]!.task_id;
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    t.client.on(`GET /v1/tasks/${task}/todos`, () => todosBasic);
    const page = await readTaskTodos(t.context, t.org, t.wg, task, null);
    expect(t.client.calls[0]!.target).toBe(`/v1/tasks/${task}/todos`);
    expect(page.rows.map((row) => row.todo.state)).toEqual(['open', 'open', 'done']);
    expect(page).toMatchObject({ nextAfter: null, openTodos: 2 });
    t.client.on(`GET /v1/tasks/${task}/todos`, () => todosEmpty);
    expect(await readTaskTodos(t.context, t.org, t.wg, task, null)).toEqual({
      rows: [],
      nextAfter: null,
      openTodos: 0,
      total: null,
    });
  });

  it('gives a review to-do the run of its record from review_runs of the contract fixture (#2413)', async () => {
    const t = await taskWorld();
    const task = todosReviewRuns.todos[0]!.task_id;
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    t.client.on(`GET /v1/tasks/${task}/todos`, () => todosReviewRuns);
    const page = await readTaskTodos(t.context, t.org, t.wg, task, null);
    expect(page.rows.map((row) => row.run)).toEqual([1, 2, undefined]);
    // a person's to-do carries no run, also when review_runs named its ID
    const person = todoRow(TODO1, 1);
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => ({ ...todosAnswer([person], 1), review_runs: { [TODO1]: 2 } }));
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, null)).rows[0]).not.toHaveProperty('run');
    // an older hub answers no review_runs: no run
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosAnswer([reviewTodo(TODO2, 1)], 1));
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, null)).rows[0]).not.toHaveProperty('run');
  });

  it('refuses review_runs out of form', async () => {
    const t = await taskWorld();
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    for (const runs of [{ [R1]: 3 }, { record: 1 }, [], null]) {
      t.client.on(`GET /v1/tasks/${TASK}/todos`, () => ({
        ...todosAnswer([reviewTodo(TODO1, 1)], 1),
        review_runs: runs,
      }));
      expect(await rejects(readTaskTodos(t.context, t.org, t.wg, TASK, null))).toBe('unavailable');
    }
  });

  it('takes review_runs of at most a page of records and refuses one more (maxProperties)', async () => {
    const t = await taskWorld();
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    const records = Array.from(
      { length: PAGE + 1 },
      (_, i) => `0000000${i % 10}-0000-7000-8000-${String(i).padStart(12, '0')}`,
    );
    const runs = (count: number): Record<string, 1 | 2> =>
      Object.fromEntries(records.slice(0, count).map((record, i): [string, 1 | 2] => [record, i % 2 === 0 ? 1 : 2]));
    const answer = (count: number) => ({ ...todosAnswer([reviewTodo(TODO1, 1)], 1), review_runs: runs(count) });
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => answer(PAGE));
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, null)).rows).toHaveLength(1);
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => answer(PAGE + 1));
    expect(Object.keys(runs(PAGE + 1))).toHaveLength(PAGE + 1);
    expect(await rejects(readTaskTodos(t.context, t.org, t.wg, TASK, null))).toBe('unavailable');
  });

  it('reads a page by position with the texts of the workgroup events and pages with after and next_after', async () => {
    const t = await taskWorld();
    putTodoText(t, TODO1, 'Add the test');
    putTodoAddText(t, TODO3, 'A session wrote this');
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () =>
      todosAnswer(
        [todoRow(TODO1, 1), reviewTodo(TODO2, 2), todoRow(TODO3, 3, { origin: 'session', session_id: SESSION })],
        3,
        3,
      ),
    );
    const page = await readTaskTodos(t.context, t.org, t.wg, TASK, null);
    expect(t.client.calls[0]!.target).toBe(`/v1/tasks/${TASK}/todos`);
    // a person's text from its task.todo, a session's from the operation.params of its task.todo_add
    expect(page.rows.map((row) => row.text)).toEqual(['Add the test', null, 'A session wrote this']);
    // the text of the second to-do was not in the store: one read of the task's to-do texts of both kinds
    const read = decodeURIComponent(t.client.calls[1]!.target);
    expect(read).toContain(TASK_TODO);
    expect(read).toContain(OPERATION_PARAMS);
    expect(read).toContain(`task=${TASK}`);
    expect(page).toMatchObject({ nextAfter: 3, openTodos: 3 });
    await readTaskTodos(t.context, t.org, t.wg, TASK, 3);
    expect(t.client.of(`GET /v1/tasks/${TASK}/todos`).at(-1)!.target).toBe(`/v1/tasks/${TASK}/todos?after=3`);
    // a page of ten, with the hub's number of every to-do
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => ({ ...todosAnswer([], 0), total: 12 }));
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, 3, 10)).total).toBe(12);
    expect(t.client.calls.at(-1)!.target).toBe(`/v1/tasks/${TASK}/todos?after=3&limit=10`);
    // an older hub names no number
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosAnswer([], 0));
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, null, 10)).total).toBeNull();
  });

  it('takes no task.todo_add of another operation or type as the text of a to-do', async () => {
    const t = await taskWorld();
    putVerified(
      t,
      OPERATION_PARAMS,
      { ref: TODO1, session: SESSION, task: TASK },
      {
        operation_id: TODO2,
        type: 'task.todo_add',
        params: { text: 'Not this one' },
      },
    );
    putVerified(
      t,
      OPERATION_PARAMS,
      { ref: TODO2, session: SESSION, task: TASK },
      {
        operation_id: TODO2,
        type: 'task.todo_done',
        params: { text: 'Nor this one' },
      },
    );
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    const session = { origin: 'session', session_id: SESSION, created_by: null };
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () =>
      todosAnswer([todoRow(TODO1, 1, session), todoRow(TODO2, 2, session)], 2),
    );
    const page = await readTaskTodos(t.context, t.org, t.wg, TASK, null);
    expect(page.rows.map((row) => row.text)).toEqual([null, null]);
  });

  it("takes a to-do's text only from the writer that created it, the earliest of its events", async () => {
    const t = await taskWorld();
    // a person's to-do: an event of another person under the same ID is never its text, also when it is newer
    putTodoText(t, TODO1, 'The creator wrote this');
    putTodoText(t, TODO1, 'Someone else wrote this', TASK, OTHER_PERSON);
    // a session's to-do: the task.todo_add of another session, and a task.todo of a person, are never its text
    putTodoAddText(t, TODO2, 'Another session wrote this', TASK, OTHER_SESSION);
    putTodoText(t, TODO2, 'A person wrote this');
    putTodoAddText(t, TODO2, 'Its session wrote this');
    // a person's to-do whose only event is a session's task.todo_add has no text
    putTodoAddText(t, TODO3, 'A session claims this');
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () =>
      todosAnswer(
        [
          todoRow(TODO1, 1),
          todoRow(TODO2, 2, { origin: 'session', session_id: SESSION, created_by: null }),
          todoRow(TODO3, 3),
        ],
        3,
      ),
    );
    const page = await readTaskTodos(t.context, t.org, t.wg, TASK, null);
    expect(page.rows.map((row) => row.text)).toEqual(['The creator wrote this', 'Its session wrote this', null]);
  });

  it('reads a to-do of an order only from the event its creation stored, text_event_id (#2412)', async () => {
    const t = await taskWorld();
    // the agent of a person with its own identity signed the creation: its ID is the to-do's `created_by`
    const AGENT = '0190f000-0000-7000-8000-0000000000d1';
    putOrderText(t, TODO1, 'The order says this', EVENT1);
    putTodoText(t, TODO1, 'Someone else wrote this', TASK, OTHER_PERSON);
    putOrderText(t, TODO2, 'Its agent sealed this', EVENT2, AGENT);
    putTodoText(t, TODO2, 'Its person wrote this');
    // the stored event names the right ID but another author: no text of the to-do
    putOrderText(t, TODO3, 'Signed by another', EVENT3, OTHER_PERSON);
    const reads = pages(t, [() => undefined]);
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () =>
      todosAnswer(
        [orderRow(TODO1, 1, EVENT1), orderRow(TODO2, 2, EVENT2, { created_by: AGENT }), orderRow(TODO3, 3, EVENT3)],
        3,
      ),
    );
    const page = await readTaskTodos(t.context, t.org, t.wg, TASK, null);
    expect(page.rows.map((row) => row.text)).toEqual(['The order says this', 'Its agent sealed this', null]);
    // the walk reads until each to-do of an order has its named event; TODO3's stays without text
    expect(reads()).toBe(1);
    // both named events in the store: the walk reads nothing
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () =>
      todosAnswer([orderRow(TODO1, 1, EVENT1), orderRow(TODO2, 2, EVENT2, { created_by: AGENT })], 2),
    );
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, null)).rows.map((row) => row.text)).toEqual([
      'The order says this',
      'Its agent sealed this',
    ]);
    expect(reads()).toBe(1);
  });

  it("gives an order's to-do no text when its stored event does not open, also beside a later readable one", async () => {
    const t = await taskWorld();
    // the original, unreadable, and a later event of the same author and ref that opens
    unopened(t, putOrderText(t, TODO1, 'The original words', EVENT1), 'locked');
    putOrderText(t, TODO1, 'Later words', EVENT2);
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosAnswer([orderRow(TODO1, 1, EVENT1)], 1));
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, null)).rows[0]!.text).toBeNull();
    // the same when the original did not verify: only the header received is readable
    const other = await taskWorld();
    unopened(other, putOrderText(other, TODO1, 'The original words', EVENT1), 'unverifiable');
    putOrderText(other, TODO1, 'Later words', EVENT2);
    other.client.on(eventsRoute(other.wg), () => NO_EVENTS);
    other.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosAnswer([orderRow(TODO1, 1, EVENT1)], 1));
    expect((await readTaskTodos(other.context, other.org, other.wg, TASK, null)).rows[0]!.text).toBeNull();
  });

  it("gives an order's to-do no text when the answer names no text_event_id, and waits for none", async () => {
    const t = await taskWorld();
    putOrderText(t, TODO1, 'The order says this', EVENT1);
    const reads = pages(t, [() => undefined]);
    // a hub before #2412: the row has no `text_event_id`; and one that names none
    const without = todoRow(TODO1, 1, { origin: 'order', created_by: PERSON });
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosAnswer([without], 1));
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, null)).rows[0]!.text).toBeNull();
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosAnswer([orderRow(TODO1, 1, null)], 1));
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, null)).rows[0]!.text).toBeNull();
    // no text can be found, so no page is read for it
    expect(reads()).toBe(0);
  });

  it('refuses a text_event_id out of form, or on a to-do of another origin', () => {
    expect(isTodo(orderRow(TODO1, 1, EVENT1))).toBe(true);
    expect(isTodo(orderRow(TODO1, 1, null))).toBe(true);
    expect(isTodo(todoRow(TODO1, 1, { origin: 'order' }))).toBe(true);
    expect(isTodo(orderRow(TODO1, 1, 'e1'))).toBe(false);
    expect(isTodo(todoRow(TODO1, 1, { text_event_id: EVENT1 }))).toBe(false);
    expect(isTodo(todoRow(TODO1, 1, { text_event_id: null }))).toBe(true);
  });

  it("opens no person's to-do text while an unopened event of its creator may carry other words", async () => {
    const t = await taskWorld();
    putTodoText(t, TODO1, 'Creator words');
    // an event of the same task, to-do and creator that did not verify: only the header received is readable
    unopened(t, putTodoText(t, TODO1, 'Other words'), 'unverifiable');
    // a session's to-do keeps its operation: a locked event of its session hides nothing
    putTodoAddText(t, TODO2, 'Its operation says this');
    unopened(t, putTodoAddText(t, TODO2, 'Hidden words'), 'locked');
    // a locked event of another person under the same to-do is not of its creator: it hides nothing
    putTodoText(t, TODO3, 'Third words');
    unopened(t, putTodoText(t, TODO3, 'Not the creator', TASK, OTHER_PERSON), 'locked');
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () =>
      todosAnswer(
        [
          todoRow(TODO1, 1),
          todoRow(TODO2, 2, { origin: 'session', session_id: SESSION, created_by: null }),
          todoRow(TODO3, 3),
        ],
        3,
      ),
    );
    const page = await readTaskTodos(t.context, t.org, t.wg, TASK, null);
    expect(page.rows.map((row) => row.text)).toEqual([null, 'Its operation says this', 'Third words']);
  });

  it('opens no text of a to-do whose creator wrote it twice with other words, and none without a creator', async () => {
    const t = await taskWorld();
    putTodoText(t, TODO1, 'First words');
    putTodoText(t, TODO1, 'Other words');
    // the same words twice are one text: the earliest counts
    putTodoText(t, TODO2, 'Same words');
    putTodoText(t, TODO2, 'Same words');
    putTodoText(t, TODO3, 'Nobody created this');
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () =>
      todosAnswer(
        [
          todoRow(TODO1, 1),
          todoRow(TODO2, 2),
          // a person's to-do without its creator, and a session's without its session, have no writer to trust
          todoRow(TODO3, 3, { created_by: null }),
        ],
        3,
      ),
    );
    const page = await readTaskTodos(t.context, t.org, t.wg, TASK, null);
    expect(page.rows.map((row) => row.text)).toEqual([null, 'Same words', null]);
    putTodoAddText(t, TODO3, 'A session without a session');
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () =>
      todosAnswer([todoRow(TODO3, 3, { origin: 'session', session_id: null, created_by: null })], 1),
    );
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, null)).rows[0]!.text).toBeNull();
  });

  it('takes the earliest event of the creator also when the store took the newer one first', async () => {
    const t = await taskWorld();
    const newer = putTodoText(t, TODO1, 'Same text');
    // an earlier event of the same creator read later (an older page): a lower scope sequence, entered after
    putEvents(t.store, t.wg, [{ ...newer, scopeSeq: newer.scopeSeq - 500 }]);
    const other = putTodoText(t, TODO2, 'Newer words');
    putEvents(t.store, t.wg, [{ ...other, scopeSeq: other.scopeSeq - 500, body: { text: 'Older words' } }]);
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosAnswer([todoRow(TODO1, 1), todoRow(TODO2, 2)], 2));
    // the same words: that text; other words of the same creator: which one created the to-do is not certain
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, null)).rows.map((row) => row.text)).toEqual([
      'Same text',
      null,
    ]);
  });

  it("reads a person's to-do texts to the start: other words of its creator on a later page or in the store open none", async () => {
    // two events of its creator on separate pages: the first page alone would hold one text
    const t = await taskWorld();
    const reads = pages(t, [() => putTodoText(t, TODO1, 'Newer words'), () => putTodoText(t, TODO1, 'Older words')]);
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosAnswer([todoRow(TODO1, 1)], 1));
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, null)).rows[0]!.text).toBeNull();
    expect(reads()).toBe(2);
    // one event of its creator in the store already, another on the page: the store alone would hold one text
    const other = await taskWorld();
    putTodoText(other, TODO1, 'Stored words');
    const read = pages(other, [() => putTodoText(other, TODO1, 'Other words')]);
    other.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosAnswer([todoRow(TODO1, 1)], 1));
    expect((await readTaskTodos(other.context, other.org, other.wg, TASK, null)).rows[0]!.text).toBeNull();
    expect(read()).toBe(1);
  });

  it("opens no person's to-do text when the store evicted other words of its creator after the walk took them", async () => {
    const t = await taskWorld();
    const older = at(putTodoText(t, TODO1, 'Older words'), 400);
    const newer = at(putTodoText(t, TODO1, 'Newer words'), 500);
    const another = at(putTodoText(t, TODO2, 'Another to-do'), 100);
    // entering the second page evicts the older event: the store alone would hold one text
    const reads = evicting(t, [[older, newer], [another]], { 1: [older] });
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosAnswer([todoRow(TODO1, 1), todoRow(TODO2, 2)], 2));
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, null)).rows.map((row) => row.text)).toEqual([
      null,
      'Another to-do',
    ]);
    expect(reads()).toBe(2);
  });

  it("opens no person's to-do text when an event of the task is evicted before the walk took it", async () => {
    const t = await taskWorld();
    const newer = at(putTodoText(t, TODO1, 'Newer words'), 500);
    const older = at(putTodoText(t, TODO1, 'Older words'), 100);
    const reads = evicting(t, [[newer], [older]], { 1: [older] });
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosAnswer([todoRow(TODO1, 1)], 1));
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, null)).rows[0]!.text).toBeNull();
    expect(reads()).toBe(2);
  });

  it("opens a session's to-do by its operation, and no person's to-do, after a walk that hit its bound or failed", async () => {
    const t = await taskWorld();
    const session = { origin: 'session', session_id: SESSION, created_by: null };
    const reads = pages(
      t,
      [
        () => {
          putTodoText(t, TODO1, 'Only one so far');
          putTodoAddText(t, TODO2, 'Its operation says this');
        },
      ],
      { bounded: true },
    );
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosAnswer([todoRow(TODO1, 1), todoRow(TODO2, 2, session)], 2));
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, null)).rows.map((row) => row.text)).toEqual([
      null,
      'Its operation says this',
    ]);
    expect(reads()).toBe(TEXT_PAGES);
    // a failed walk: the texts in the store open only where the operation names them
    const other = await taskWorld();
    putTodoText(other, TODO1, 'Only one so far');
    putTodoAddText(other, TODO2, 'Its operation says this');
    pages(other, [], { failAt: 0 });
    other.client.on(`GET /v1/tasks/${TASK}/todos`, () =>
      todosAnswer([todoRow(TODO1, 1), todoRow(TODO2, 2, session)], 2),
    );
    expect((await readTaskTodos(other.context, other.org, other.wg, TASK, null)).rows.map((row) => row.text)).toEqual([
      null,
      'Its operation says this',
    ]);
  });

  it("reads no events when every to-do is a session's and the store holds its operation", async () => {
    const t = await taskWorld();
    putTodoAddText(t, TODO1, 'Its operation says this');
    const reads = pages(t, []);
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () =>
      todosAnswer([todoRow(TODO1, 1, { origin: 'session', session_id: SESSION, created_by: null })], 1),
    );
    expect((await readTaskTodos(t.context, t.org, t.wg, TASK, null)).rows[0]!.text).toBe('Its operation says this');
    expect(reads()).toBe(0);
  });

  it('refuses a to-do of another task, a state without its facts and an answer without next_after or open_todos', async () => {
    const t = await taskWorld();
    const bad = [
      todosAnswer([todoRow(TODO1, 1, { task_id: '0190f000-0000-7000-8000-000000000009' })], 1),
      todosAnswer([todoRow(TODO1, 1, { state: 'done' })], 0),
      todosAnswer([todoRow(TODO1, 1, { state: 'dropped' })], 0),
      todosAnswer([todoRow(TODO1, 1, { origin: 'robot' })], 1),
      { todos: [], open_todos: 0 },
      { todos: [], next_after: null },
      todosAnswer([], 201),
      todosAnswer([], 0, 0),
      { todos: [], next: null, open_todos: 0 },
    ];
    for (const answer of bad) {
      t.client.on(`GET /v1/tasks/${TASK}/todos`, () => answer);
      expect(await rejects(readTaskTodos(t.context, t.org, t.wg, TASK, null))).toBe('unavailable');
    }
    expect(isTodo(todoRow(TODO1, 1, { state: 'dropped', dropped_by: t.me.id }))).toBe(true);
  });

  it('takes a pull request without a named repository (#2291 task_todo)', () => {
    const todo = reviewTodo(TODO1, 1, { pull: { repo: null, number: NUMBER } });
    expect(isTodo(todo)).toBe(true);
    expect(leftBy(todo as never, REPO, NUMBER)).toBe(false);
    const done = { repo: null, number: NUMBER, head_sha: HEAD, session_id: null, by: TODO3 };
    expect(isTodo(todoRow(TODO1, 1, { state: 'done', done }))).toBe(true);
    expect(isTodo(todoRow(TODO1, 1, { pull: { repo: 'no slash', number: 1 } }))).toBe(false);
  });

  it('stores the sealed text through the event route first, then adds the to-do by its ID alone', async () => {
    const t = await taskWorld();
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.wg, scope_seq: 900 }] }));
    t.client.on(`POST /v1/tasks/${TASK}/todos`, (body) => ({
      todo: todoRow((body as { todo_id: string }).todo_id, 3, { created_by: t.me.id }),
      open_todos: 4,
    }));
    const added = await addTodo(t.context, t.org, t.wg, TASK, 'Write the docs');
    expect(t.client.calls.map((call) => `${call.method} ${call.target}`)).toEqual([
      'POST /v1/events',
      `POST /v1/tasks/${TASK}/todos`,
    ]);
    const stored = t.client.calls[0]!.body as { events: { event: { header: Record<string, unknown> } }[] };
    const body = t.client.calls[1]!.body as { todo_id: string };
    // exactly the keys of the contract's request
    expect(Object.keys(body)).toEqual(Object.keys(todoPostRequest));
    expect(added).toMatchObject({ text: 'Write the docs', openTodos: 4 });
    expect(added.todo.id).toBe(body.todo_id);
    expect(stored.events[0]!.event.header).toMatchObject({
      kind: TASK_TODO,
      scope: 'wg',
      scope_id: t.wg,
      task: TASK,
      ref: body.todo_id,
      author: t.me.id,
    });
    // the stored event is read into the store at once
    expect(t.ingested.at(-1)!.items[0]!.scope_seq).toBe(900);
  });

  it('adds no to-do when the event route refuses the text', async () => {
    const t = await taskWorld();
    t.client.on('POST /v1/events', () => {
      throw new HubError('kind_not_allowed', 400);
    });
    expect(await rejects(addTodo(t.context, t.org, t.wg, TASK, 'Write the docs'))).toBe('kind_not_allowed');
    expect(t.client.of(`POST /v1/tasks/${TASK}/todos`)).toHaveLength(0);
  });

  it('takes the write answers of the contract fixtures (#2291)', async () => {
    const t = await taskWorld();
    const task = todoPost.todo.task_id;
    const id = todoPost.todo.id;
    t.client.on(`POST /v1/tasks/${task}/todos/${id}/done`, () => todoDone);
    t.client.on(`POST /v1/tasks/${task}/todos/${id}/drop`, () => todoDrop);
    const by = { repo: todoDoneRequest.repo, number: todoDoneRequest.number, headSha: todoDoneRequest.head_sha };
    expect(await finishTodo(t.context, task, id, by)).toMatchObject({ openTodos: 0, todo: { state: 'done' } });
    expect(t.client.calls[0]!.body).toEqual(todoDoneRequest);
    expect(await dropTodo(t.context, task, id)).toMatchObject({ openTodos: 0, todo: { state: 'dropped' } });
    expect(t.client.calls[1]!.body).toEqual(todoDropRequest);
  });

  it('takes the answer of the contract fixture of reopen (#2411)', async () => {
    const t = await taskWorld();
    const task = todoReopen.todo.task_id;
    const id = todoReopen.todo.id;
    t.client.on(`POST /v1/tasks/${task}/todos/${id}/reopen`, () => todoReopen);
    expect(await reopenTodo(t.context, task, id)).toMatchObject({
      openTodos: 1,
      todo: { state: 'open', done: null, dropped_by: null },
    });
    expect(t.client.of(`POST /v1/tasks/${task}/todos/${id}/reopen`)).toHaveLength(1);
    expect(t.client.calls[0]!.body).toEqual(todoReopenRequest);
  });

  it('reopens a done or dropped to-do and refuses an answer of another to-do', async () => {
    const t = await taskWorld();
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/reopen`, () => writtenAnswer(todoRow(TODO1, 1), 1));
    const reopened = await reopenTodo(t.context, TASK, TODO1);
    expect(reopened.todo.state).toBe('open');
    expect(reopened.openTodos).toBe(1);
    expect(t.client.calls[0]!.body).toEqual({});
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/reopen`, () => writtenAnswer(todoRow(TODO2, 1), 1));
    expect(await rejects(reopenTodo(t.context, TASK, TODO1))).toBe('unavailable');
    // the hub's refusal of a to-do that is open already keeps its reason
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/reopen`, () => {
      throw new HubError('conflict', 409, { reason: 'todo_state' });
    });
    const refused = await reopenTodo(t.context, TASK, TODO1).catch((error: unknown) => error);
    expect(todoErrorReason(refused)).toBe('todo_state');
  });

  it('marks done with a pull request and head, and drops, without naming the organization', async () => {
    const t = await taskWorld();
    const done = { repo: REPO, number: NUMBER, head_sha: HEAD, session_id: null, by: t.me.id };
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/done`, () =>
      writtenAnswer(todoRow(TODO1, 1, { state: 'done', done, state_at: AT }), 1),
    );
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/drop`, () =>
      writtenAnswer(todoRow(TODO1, 1, { state: 'dropped', dropped_by: t.me.id }), 0),
    );
    const finished = await finishTodo(t.context, TASK, TODO1, { repo: REPO, number: NUMBER, headSha: HEAD });
    expect(finished.todo.done?.head_sha).toBe(HEAD);
    expect(finished.openTodos).toBe(1);
    expect(t.client.calls[0]!.body).toEqual({ repo: REPO, number: NUMBER, head_sha: HEAD });
    expect((await dropTodo(t.context, TASK, TODO1)).todo.state).toBe('dropped');
    expect(t.client.calls[1]!.body).toEqual({});
    // an answer of another to-do, or without the count, is refused
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/drop`, () => writtenAnswer(todoRow(TODO2, 1), 0));
    expect(await rejects(dropTodo(t.context, TASK, TODO1))).toBe('unavailable');
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/drop`, () => ({
      todo: todoRow(TODO1, 1, { state: 'dropped', dropped_by: t.me.id }),
    }));
    expect(await rejects(dropTodo(t.context, TASK, TODO1))).toBe('unavailable');
  });

  it('names the reasons of a refusal that have words', () => {
    expect(todoErrorReason(new HubError('conflict', 409, { reason: 'todo_state' }))).toBe('todo_state');
    expect(todoErrorReason(new HubError('conflict', 409, { reason: 'todo_exists' }))).toBe('todo_exists');
    expect(todoErrorReason(new HubError('quota_exceeded', 413, { reason: 'open_todos_limit' }))).toBe(
      'open_todos_limit',
    );
    expect(todoErrorReason(new HubError('conflict', 409, { reason: 'release_review_running' }))).toBe(
      'release_review_running',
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
