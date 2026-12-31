// Who took part in a pull request (ADR-650): the rows of the hub under every held epoch opened with the workgroup key
// and bound to their task and origin, links as entries, the tasks in order with their sessions and roles, reviews
// numbered as the hub counts them, pushes after a review, the pages of the hub, cut lists, rows that do not verify, a
// pull request looked up by its address, an older hub, and the `asked` record of "Fix conflicts" – against the core
// task world with real keys and sealed bodies.
import { describe, expect, it } from 'vitest';
import { prLinkBodyKey, prLinkKey, prLinkTag, sealPrLink } from '../../../src/core/crypto/context';
import { Secret } from '../../../src/core/crypto/secret';
import { epochKey, WG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  firstInvolved,
  PLACES_MAX,
  PLACES_POSTED,
  readInvolvement,
  recordAsk,
  TASKS_PAGE,
} from '../../../src/core/pulls/involvement';
import { openLink } from '../../../src/core/pulls/links';
import type { PullLink } from '../../../src/core/pulls/state';
import { addKeys } from '../../../src/core/store/slices/orgs';
import { taskWorld, type TaskWorld } from '../tasks/world';
import { sealedRow, SESSION, tookPart, wgKey } from './rows';

const TASK = '0190f000-0000-7000-8000-000000000001';
const OTHER = '0190f000-0000-7000-8000-000000000002';
const REVIEW_1 = '0190f000-0000-7000-8000-0000000000b1';
const REVIEW_2 = '0190f000-0000-7000-8000-0000000000b3';
const FIXER = '0190f000-0000-7000-8000-0000000000b2';
const ROW = '0190f000-0000-7000-8000-0000000000c1';
const REF = { repo: 'Org/App', number: 544 };
const at = (minute: number) => `2026-12-04T10:${String(minute).padStart(2, '0')}:00.000Z`;
const EMPTY = { link: null, involved: [], truncated: false, tasks: [] };

async function linkOf(t: TaskWorld, linkedBy?: string): Promise<PullLink> {
  const row = await linkRow(t, linkedBy);
  return openLink(t.store, t.org, t.wg, 1, row.tag, row);
}

/** A device's row of `session` in `role` under the tag of `key`, sealed for `sealTask` (default: the row's task). */
async function involved(
  t: TaskWorld,
  options: {
    task?: string;
    session?: string;
    role?: string;
    minute: number;
    sealTask?: string;
    epoch?: number;
    review?: number;
  },
) {
  const task = options.task ?? TASK;
  const session = options.session ?? SESSION;
  const epoch = options.epoch ?? 1;
  const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, epoch)) ?? wgKey(t);
  const tag = await prLinkTag(await prLinkKey(key), REF.repo, REF.number);
  const sealed = await sealPrLink(await prLinkBodyKey(key), {
    wgId: t.wg,
    epoch,
    tag,
    taskId: options.sealTask ?? task,
    origin: `device:${session}`,
    repo: REF.repo,
    number: REF.number,
  });
  const role = options.role ?? 'pushed';
  const review = options.review === undefined ? {} : { review: options.review };
  return {
    id: ROW,
    task_id: task,
    session_id: session,
    user_id: null,
    role,
    sealed,
    at: at(options.minute),
    ...review,
  };
}

const ROUTE = 'GET /v1/me/pr-involvement';
type Answer = Parameters<typeof tookPart>[1][number]['answer'];

/** The hub answers the page of `tag` under epoch 1 (`tookPart`). */
const answers = (t: TaskWorld, tag: string, answer: Answer, extra: Record<string, unknown> = {}) =>
  t.client.on(ROUTE, () => tookPart(t, [{ tag, answer }], extra));

/** The link as the answer of its tag names it. */
const linkRow = (t: TaskWorld, linkedBy?: string) =>
  sealedRow(t, { task: TASK, ref: REF, ...(linkedBy === undefined ? {} : { linkedBy }) });

const session = (id: string, parent: string | null, model: string | null = 'claude-opus-5-5') => ({
  session_id: id,
  parent_session_id: parent,
  depth: parent === null ? 0 : 1,
  state: 'stopped',
  model_id: model,
  model_label: model === null ? null : 'Claude Opus 5.5',
  created_at: at(0),
  ended_at: null,
});

describe('readInvolvement', () => {
  it('leads from a pull request to every task and session with its roles', async () => {
    const t = await taskWorld();
    const link = await linkOf(t);
    const rows = [
      await involved(t, { role: 'created', minute: 1 }),
      await involved(t, { session: REVIEW_1, role: 'reviewed', minute: 2, review: 1 }),
      // the A38 comment of the same review
      await involved(t, { session: REVIEW_1, role: 'reviewed', minute: 2, review: 1 }),
      await involved(t, { session: REVIEW_2, role: 'reviewed', minute: 3, review: 2 }),
      await involved(t, { task: OTHER, session: FIXER, role: 'pushed', minute: 4 }),
      await involved(t, { task: OTHER, session: FIXER, role: 'read', minute: 4 }),
    ];
    const answer = {
      link: null,
      involved: [...rows, 'x'],
      truncated: false,
      tasks: [
        {
          task_id: TASK,
          state: 'idle',
          sessions: [
            session(SESSION, null),
            session(REVIEW_1, SESSION, null),
            session(REVIEW_2, SESSION),
            { x: 1 },
            'x',
          ],
        },
        { task_id: OTHER, state: 7, sessions: 'x' },
        'x',
      ],
    };
    answers(t, link.tag, answer);
    const found = await readInvolvement(t.context, t.org, t.wg, { link });
    expect([found.unverified, found.truncated, found.older]).toEqual([0, false, false]);
    expect([found.total, found.next]).toEqual([2, null]);
    // one page of ten, the tag of the pull request under the held epoch
    expect(t.client.of(ROUTE)[0]!.target).toBe(`/v1/me/pr-involvement?at=${t.wg}.1.${link.tag}&limit=${TASKS_PAGE}`);
    expect(found.tasks.map((task) => [task.taskId, task.state, task.roles])).toEqual([
      // newest first: the task that last took part leads
      [OTHER, null, ['pushed', 'read']],
      [TASK, 'idle', ['created', 'reviewed']],
    ]);
    const [second, first] = found.tasks;
    expect(first!.sessions.map((s) => s.modelLabel)).toEqual(['Claude Opus 5.5', null, 'Claude Opus 5.5']);
    expect(first!.sessions.map((s) => [s.sessionId, s.kind, s.parentSessionId, s.modelId])).toEqual([
      [SESSION, 'main', null, 'claude-opus-5-5'],
      [REVIEW_1, 'subagent', SESSION, null],
      [REVIEW_2, 'subagent', SESSION, 'claude-opus-5-5'],
    ]);
    // a review is a reviewing session: its verdict and its A38 comment are review 1
    expect(first!.sessions[1]!.roles.map((entry) => entry.review)).toEqual([1, 1]);
    expect(first!.sessions[2]!.roles.map((entry) => entry.review)).toEqual([2]);
    expect(first!.unplaced).toEqual([]);
    expect(second!.sessions).toEqual([]);
    expect(second!.unplaced.map((entry) => [entry.role, entry.afterReview])).toEqual([
      ['pushed', true],
      ['read', undefined],
    ]);
  });

  it('reads every epoch the browser holds and says when the hub cut a list', async () => {
    const t = await taskWorld();
    const link = await linkOf(t);
    // the workgroup rotated: the rows of the new epoch have another tag
    const second = Secret.of(new Uint8Array(32).fill(9));
    addKeys(t.store, t.org, new Map([[epochKey(WG, t.wg, 2), second]]));
    t.world.held.get(t.me.id)!.set(epochKey(WG, t.wg, 2), second);
    const later = await involved(t, { task: OTHER, session: FIXER, role: 'pushed', minute: 9, epoch: 2 });
    const newTag = await prLinkTag(await prLinkKey(second), REF.repo, REF.number);
    const row = await linkRow(t);
    const both = (old: Record<string, unknown>, fresh: Record<string, unknown>) =>
      t.client.on(ROUTE, () =>
        tookPart(t, [
          { tag: link.tag, answer: { ...EMPTY, link: row, ...old } },
          { tag: newTag, epoch: 2, answer: { ...EMPTY, ...fresh } },
        ]),
      );
    both({ truncated: true }, { involved: [later], tasks: [{ task_id: OTHER, sessions_truncated: true }] });
    const found = await readInvolvement(t.context, t.org, t.wg, { link });
    // the push stands under the new epoch, the link under the old one: one list of both
    expect(found.tasks.map((task) => [task.taskId, task.roles, task.sessionsCut])).toEqual([
      [OTHER, ['pushed'], true],
      [TASK, ['created'], false],
    ]);
    expect(found.truncated).toBe(true);
    expect(new URLSearchParams(t.client.of(ROUTE)[0]!.target.split('?')[1]).getAll('at')).toHaveLength(2);
    both({ truncated: true }, {});
    expect((await readInvolvement(t.context, t.org, t.wg, { link })).truncated).toBe(true);
    both({}, {});
    expect((await readInvolvement(t.context, t.org, t.wg, { link })).truncated).toBe(false);
  });

  it('counts rows and links that do not verify and never shows them', async () => {
    const t = await taskWorld();
    const row = await linkRow(t);
    const link = await openLink(t.store, t.org, t.wg, 1, row.tag, row);
    const good = await involved(t, { role: 'commented', minute: 1 });
    const moved = await involved(t, { minute: 2, sealTask: OTHER });
    answers(t, link.tag, {
      link: row,
      involved: [
        { ...good, task_id: 'x' },
        { ...good, role: 'linked' },
        { ...good, at: 5 },
        { ...good, sealed: null },
        { ...good, session_id: null },
        { ...good, session_id: null, user_id: TASK },
        { ...good, user_id: TASK },
        moved,
      ],
    });
    const found = await readInvolvement(t.context, t.org, t.wg, { link });
    expect(found.unverified).toBe(8);
    // the device's link stands for its creation
    expect(found.tasks).toMatchObject([{ taskId: TASK, roles: ['created'], unplaced: [{ sessionId: SESSION }] }]);
    // a link whose body did not open is read under its own epoch and tag, without a key under none; it is never shown
    // as an entry (it could be an adoption) and counted exactly once
    const opaque = { ...link, pull: null, code: 'decrypt_failed' };
    const outcome = async (own: PullLink) => {
      const page = await readInvolvement(t.context, t.org, t.wg, { link: own });
      return [page.tasks.map((task) => task.roles), page.unverified];
    };
    const broken = { ...row, sealed: `${row.sealed.startsWith('A') ? 'B' : 'A'}${row.sealed.slice(1)}` };
    answers(t, link.tag, { link: broken, involved: [good] });
    expect(await outcome(opaque)).toEqual([[['commented']], 1]);
    // the hub names the link on every page: only the page its task stands on counts it
    answers(t, link.tag, { link: broken, involved: [] }, { tasks: [] });
    expect(await outcome(opaque)).toEqual([[], 0]);
    // no key for its epoch: nothing is read, and the link itself is counted
    const reads = t.client.of(ROUTE).length;
    expect(await outcome({ ...opaque, epoch: 9 })).toEqual([[], 1]);
    expect(t.client.of(ROUTE)).toHaveLength(reads);
    // a link an older runner registered without a body stands as it is
    answers(t, link.tag, { link: { ...row, sealed: null }, involved: [] });
    expect(await outcome({ ...opaque, code: 'legacy' })).toEqual([[['created']], 0]);
  });

  it('passes a failure on and refuses an answer of another form', async () => {
    const t = await taskWorld();
    const link = await linkOf(t);
    t.client.on(ROUTE, () => {
      throw new HubError('forbidden', 403);
    });
    await expect(readInvolvement(t.context, t.org, t.wg, { link })).rejects.toThrow('forbidden');
    const page = tookPart(t, []);
    for (const answer of [
      null,
      { ...page, places: 'x' },
      { ...page, tasks: 'x' },
      { ...page, total: -1 },
      { ...page, next_before: 5 },
      { ...page, first_review_at: 5 },
    ]) {
      t.client.on(ROUTE, () => answer);
      await expect(readInvolvement(t.context, t.org, t.wg, { link })).rejects.toThrow('unavailable');
    }
    // what stands in the lists in another form is no row
    t.client.on(ROUTE, () => ({ ...page, places: ['x', { wg_id: OTHER, answer: {} }], tasks: ['x'] }));
    expect(await readInvolvement(t.context, t.org, t.wg, { link })).toMatchObject({ tasks: [], unverified: 0 });
  });

  it('never shows a pull request the session took over as opened', async () => {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: REF, adopted: true });
    const link = await openLink(t.store, t.org, t.wg, 1, row.tag, row);
    expect([link.adopted, link.pull]).toEqual([true, REF]);
    // without a row the adopted link stands for itself; a row of its session in that role replaces it
    answers(t, link.tag, { ...EMPTY, link: row });
    expect((await readInvolvement(t.context, t.org, t.wg, { link })).tasks[0]!.roles).toEqual(['adopted']);
    const adopted = await involved(t, { role: 'adopted', minute: 1 });
    answers(t, link.tag, { ...EMPTY, link: row, involved: [adopted] });
    const found = await readInvolvement(t.context, t.org, t.wg, { link });
    expect(found.tasks[0]!.unplaced.map((entry) => [entry.role, entry.at])).toEqual([['adopted', at(1)]]);
  });

  it('looks a pull request up by its address, with or without a link', async () => {
    const t = await taskWorld();
    const link = await linkOf(t, t.me.id);
    const key = wgKey(t);
    const asked = {
      id: ROW,
      task_id: TASK,
      session_id: null,
      user_id: t.me.id,
      role: 'asked',
      sealed: await sealPrLink(await prLinkBodyKey(key), {
        wgId: t.wg,
        epoch: 1,
        tag: link.tag,
        taskId: TASK,
        origin: `user:${t.me.id}`,
        repo: REF.repo,
        number: REF.number,
      }),
      at: at(30),
    };
    const { epoch: _epoch, tag: _tag, ...single } = await linkRow(t, t.me.id);
    answers(t, link.tag, { link: single, involved: [asked] });
    const [task] = (await readInvolvement(t.context, t.org, t.wg, { ref: REF })).tasks;
    expect(task!.roles).toEqual(['linked', 'asked']);
    expect(task!.asked).toEqual([t.me.id]);
    expect(task!.unplaced.map((entry) => entry.userId)).toEqual([t.me.id, t.me.id]);
    // a link whose body was sealed for another task: counted, never shown
    const moved = await sealedRow(t, { task: OTHER, ref: REF, linkedBy: t.me.id });
    const { epoch: _e, tag: _t, ...foreign } = moved;
    answers(t, link.tag, { ...EMPTY, link: { ...foreign, task_id: TASK } });
    expect(await readInvolvement(t.context, t.org, t.wg, { ref: REF })).toMatchObject({ tasks: [], unverified: 1 });
    // a workgroup without a key names no place to ask for: nothing is read and nothing is unverified
    const reads = t.client.of(ROUTE).length;
    expect(await readInvolvement(t.context, t.org, OTHER, { ref: REF })).toMatchObject({ tasks: [], unverified: 0 });
    expect(t.client.of(ROUTE)).toHaveLength(reads);
    // nothing names it: no task
    answers(t, link.tag, EMPTY);
    expect(await readInvolvement(t.context, t.org, t.wg, { ref: REF })).toEqual({
      tasks: [],
      total: 0,
      next: null,
      more: false,
      unverified: 0,
      truncated: false,
      older: false,
    });
    // a hub without the route answers 404: no involvement recorded there
    t.client.on(ROUTE, () => {
      throw new HubError('not_found', 404);
    });
    expect(await readInvolvement(t.context, t.org, t.wg, { ref: REF })).toMatchObject({ tasks: [], older: true });
  });
});

describe('the pages of the tasks', () => {
  it('keeps the order and the total of the hub and reads on behind its place', async () => {
    const t = await taskWorld();
    const link = await linkRow(t);
    const pushed = await involved(t, { task: OTHER, session: FIXER, minute: 5 });
    // the first review stands on another page: the hub says its time, and a push after it is one after a review
    const page = { tasks: [{ task_id: OTHER }], total: null, next_before: 'behind', first_review_at: at(4) };
    answers(t, link.tag, { link, involved: [pushed] }, page);
    const first = await readInvolvement(t.context, t.org, t.wg, { ref: REF });
    expect([first.total, first.next, first.unverified]).toEqual([null, 'behind', 0]);
    // the link belongs to a task of the next page
    expect(first.tasks.map((task) => task.taskId)).toEqual([OTHER]);
    expect(first.tasks[0]!.unplaced.map((entry) => entry.afterReview)).toEqual([true]);
    answers(t, link.tag, { link, involved: [] }, { total: null });
    const second = await readInvolvement(t.context, t.org, t.wg, { ref: REF }, 'behind');
    expect([second.next, second.tasks.map((task) => [task.taskId, task.roles])]).toEqual([null, [[TASK, ['created']]]]);
    expect(t.client.of(ROUTE)[1]!.target).toContain(`limit=${TASKS_PAGE}&before=behind`);
    await readInvolvement(t.context, t.org, t.wg, { ref: REF }, 'behind', true);
    expect(t.client.of(ROUTE)[2]!.target).toContain(`limit=${TASKS_PAGE}&before=behind&sort=oldest`);
  });

  it('takes a page of a hub before the number of the reviews', async () => {
    const t = await taskWorld();
    const link = await linkRow(t);
    const { first_review_at: _none, ...before } = tookPart(t, [
      { tag: link.tag, answer: { link, involved: [await involved(t, { minute: 5 })] } },
    ]);
    t.client.on(ROUTE, () => before);
    const found = await readInvolvement(t.context, t.org, t.wg, { ref: REF });
    // it says nothing of a review, so no push is one after a review
    expect(found.tasks.map((task) => [task.taskId, task.roles])).toEqual([[TASK, ['created', 'pushed']]]);
    const pushed = found.tasks[0]!.unplaced.filter((entry) => entry.role === 'pushed');
    expect(pushed.map((entry) => entry.afterReview)).toEqual([false]);
  });

  it('names every held epoch, in the body of one request where an address cannot carry them', async () => {
    const t = await taskWorld();
    const hold = (count: number) =>
      addKeys(
        t.store,
        t.org,
        new Map(Array.from({ length: count - 1 }, (_, index) => [epochKey(WG, t.wg, index + 2), wgKey(t)] as const)),
      );
    const POST = 'POST /v1/me/pr-involvement';
    const link = await linkRow(t);
    const answered = () => tookPart(t, [{ tag: link.tag, answer: { link } }], { total: 12, next_before: 'behind' });
    t.client.on(ROUTE, answered).on(POST, answered);
    hold(PLACES_MAX);
    await readInvolvement(t.context, t.org, t.wg, { ref: REF });
    expect([t.client.of(ROUTE).length, t.client.of(POST).length]).toEqual([1, 0]);
    hold(PLACES_MAX + 1);
    const found = await readInvolvement(t.context, t.org, t.wg, { ref: REF }, 'here');
    // the contribution under the oldest epoch is there, with the hub's total
    expect(found).toMatchObject({ total: 12, next: 'behind', truncated: false, tasks: [{ taskId: TASK }] });
    const body = t.client.of(POST)[0]!.body as { at: string[] };
    expect(body).toMatchObject({ limit: TASKS_PAGE, before: 'here' });
    expect([body.at.length, body.at.at(-1)]).toEqual([PLACES_MAX + 1, `${t.wg}.1.${link.tag}`]);
    expect(body).not.toHaveProperty('sort');
    // past the bound of a body the oldest epochs are left out: that is said, and no total is named
    hold(PLACES_POSTED + 1);
    expect(await readInvolvement(t.context, t.org, t.wg, { ref: REF })).toMatchObject({ total: null, truncated: true });
    expect((t.client.of(POST)[1]!.body as { at: string[] }).at).toHaveLength(PLACES_POSTED);
    await readInvolvement(t.context, t.org, t.wg, { ref: REF }, null, true);
    expect(t.client.of(POST)[2]!.body).toMatchObject({ limit: TASKS_PAGE, sort: 'oldest' });
  });

  it('reads every epoch for an opened row, so what stands under the oldest one alone is there', async () => {
    const t = await taskWorld();
    const extra = Array.from(
      { length: PLACES_POSTED },
      (_, index) => [epochKey(WG, t.wg, index + 2), wgKey(t)] as const,
    );
    addKeys(t.store, t.org, new Map(extra));
    const link = await linkRow(t);
    const POST = 'POST /v1/me/pr-involvement';
    // a task stands in both answers: it is one entry of the list
    const later = await involved(t, { task: OTHER, session: FIXER, minute: 5, epoch: 2 });
    const reviewed = await involved(t, { task: OTHER, session: REVIEW_1, role: 'reviewed', minute: 3, review: 1 });
    const newest = tookPart(t, [{ tag: link.tag, epoch: 2, answer: { involved: [later] } }]);
    const oldest = tookPart(t, [{ tag: link.tag, answer: { link, involved: [reviewed] } }]);
    t.client.on(POST, () => newest).on(ROUTE, () => oldest);
    const found = await firstInvolved(t.context, t.org, t.wg, { ref: REF });
    expect([t.client.of(POST).length, t.client.of(ROUTE).length]).toEqual([1, 1]);
    expect([...found.tasks.map((task) => task.taskId)].sort()).toEqual([TASK, OTHER].sort());
    expect(found).toMatchObject({ total: 2, next: null, truncated: false, unverified: 0 });
    // the first review stands in the other answer, and a number counted within one of them is left out
    const other = found.tasks.find((task) => task.taskId === OTHER)!.unplaced;
    expect(other.map(({ role, afterReview, review }) => [role, afterReview, review])).toEqual([
      ['reviewed', undefined, undefined],
      ['pushed', true, undefined],
    ]);
    // more tasks than the page of one answer holds: that is said, without a total
    t.client.on(POST, () => ({ ...newest, total: 11, next_before: 'behind' }));
    const cut = await firstInvolved(t.context, t.org, t.wg, { ref: REF });
    expect(cut).toMatchObject({ total: null, next: 'behind', more: true, truncated: true });
    t.client.on(ROUTE, () => {
      throw new HubError('not_found', 404);
    });
    expect(await firstInvolved(t.context, t.org, t.wg, { ref: REF })).toMatchObject({ tasks: [], older: true });
  });

  it('knows every session of a task two answers name, whichever of them names it', async () => {
    const t = await taskWorld();
    const extra = Array.from(
      { length: PLACES_POSTED },
      (_, index) => [epochKey(WG, t.wg, index + 2), wgKey(t)] as const,
    );
    addKeys(t.store, t.org, new Map(extra));
    const { tag } = await linkRow(t);
    const begun = (id: string, minute: number, parent: string | null = SESSION) => ({
      ...session(id, parent),
      created_at: at(minute),
    });
    /** The answer for `epoch`: the oldest session of the task and the ones its own rows name. */
    const page = async (epoch: number, acting: readonly (readonly [string, number])[], state: string) => {
      const rows = acting.map(([id, minute]) => involved(t, { session: id, role: 'pushed', minute, epoch }));
      const sessions = [begun(SESSION, 0, null), ...acting.map(([id, minute]) => begun(id, minute))];
      const task = { task_id: TASK, state, sessions, sessions_truncated: true };
      const answer = { ...EMPTY, involved: await Promise.all(rows), tasks: [task] };
      return tookPart(t, [{ tag, epoch, answer }]);
    };
    // the newer answer alone names the fixer, the older one alone the first review, and both the second one
    const newer = await page(2, [[REVIEW_2, 20], [FIXER, 30]], 'working'); // prettier-ignore
    const older = await page(1, [[REVIEW_1, 10], [REVIEW_2, 15]], 'idle'); // prettier-ignore
    t.client.on('POST /v1/me/pr-involvement', () => newer).on(ROUTE, () => older);
    const [task] = (await firstInvolved(t.context, t.org, t.wg, { ref: REF })).tasks;
    expect(task).toMatchObject({ taskId: TASK, state: 'working', sessionsCut: true, unplaced: [] });
    // in the hub's order: those of the newer answer as it names them, then the one the older answer alone names
    expect(task!.sessions.map((s) => [s.sessionId, s.kind, s.modelLabel, s.roles.length])).toEqual([
      [SESSION, 'main', 'Claude Opus 5.5', 0],
      [REVIEW_2, 'subagent', 'Claude Opus 5.5', 2],
      [FIXER, 'subagent', 'Claude Opus 5.5', 1],
      [REVIEW_1, 'subagent', 'Claude Opus 5.5', 1],
    ]);
  });

  it('never receives more than ten tasks for an opened row, whatever its 1,001 epochs hold', async () => {
    const t = await taskWorld();
    const extra = Array.from(
      { length: PLACES_POSTED },
      (_, index) => [epochKey(WG, t.wg, index + 2), wgKey(t)] as const,
    );
    addKeys(t.store, t.org, new Map(extra));
    const { tag } = await linkRow(t);
    const id = (nth: number) => `0190f000-0000-7000-8000-0000000004${String(nth).padStart(2, '0')}`;
    const from = (first: number, count: number) => Array.from({ length: count }, (_, index) => first + index);
    let limits: number[] = [];
    let brought = 0;
    /** The hub's page of at most `limit` of the tasks `all` that took part under `epoch`. */
    const page = async (all: readonly number[], epoch: number, limit: number) => {
      const shown = all.slice(0, limit);
      limits.push(limit);
      brought += shown.length;
      const rows = await Promise.all(shown.map((nth) => involved(t, { task: id(nth), minute: 59 - nth, epoch })));
      return tookPart(t, [{ tag, epoch, answer: { involved: rows } }], {
        tasks: shown.map((nth) => ({ task_id: id(nth) })),
        total: all.length,
        next_before: all.length > limit ? 'behind' : null,
      });
    };
    /** What a row shows of the tasks `newest` of the first 1,000 epochs and `oldest` of the last one. */
    const read = async (newest: readonly number[], oldest: readonly number[]) => {
      [limits, brought] = [[], 0];
      t.client.on('POST /v1/me/pr-involvement', (body) => page(newest, 2, (body as { limit: number }).limit));
      t.client.on(ROUTE, (_body, target) =>
        page(oldest, 1, Number(new URLSearchParams(target.split('?')[1]).get('limit'))),
      );
      const found = await firstInvolved(t.context, t.org, t.wg, { ref: REF });
      expect(found.unverified).toBe(0);
      expect(found.truncated).toBe(found.more);
      return [found.tasks.map((task) => task.taskId), found.total, found.more, limits, brought];
    };
    const ten = from(0, 10);
    // ten in each: the oldest epoch is not asked for, and that there may be more is said
    expect(await read(ten, from(10, 10))).toEqual([ten.map(id), null, true, [10], 10]);
    expect(await read(ten, [])).toEqual([ten.map(id), null, true, [10], 10]);
    // five and ten: the second is asked for the missing five alone
    const both = [...from(0, 5), ...from(10, 5)];
    expect(await read(from(0, 5), from(10, 10))).toEqual([both.map(id), null, true, [10, 5], 10]);
    // a task in both is one entry; with every task read the total is exact
    expect(await read(from(0, 5), [4, 5, 6])).toEqual([from(0, 7).map(id), 7, false, [10, 5], 8]);
    // it takes its place among the ten all the same, so the row reads no eleventh
    expect(await read(from(0, 5), from(0, 7))).toEqual([from(0, 5).map(id), null, true, [10, 5], 10]);
  });
});

describe('recordAsk', () => {
  it('records the request under the current epoch and hands a refusal on', async () => {
    const t = await taskWorld();
    const calls: unknown[] = [];
    t.client.on(`POST /v1/workgroups/${t.wg}/pr-involvement`, (body) => {
      calls.push(body);
      return { created: true, involvement: {} };
    });
    await recordAsk(t.context, t.org, t.wg, TASK, REF);
    expect(calls).toHaveLength(1);
    expect(calls[0]).toMatchObject({ epoch: 1, task_id: TASK, role: 'asked' });
    t.client.on(`POST /v1/workgroups/${t.wg}/pr-involvement`, () => {
      throw new HubError('not_found', 404);
    });
    await expect(recordAsk(t.context, t.org, t.wg, TASK, REF)).rejects.toMatchObject({ code: 'not_found' });
  });
});
