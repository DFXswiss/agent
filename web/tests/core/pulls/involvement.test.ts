// Who took part in a pull request (ADR-650): the rows of the hub under every held epoch opened with the workgroup key
// and bound to their task and origin, links as entries, the tasks in order with their sessions and roles, reviews
// numbered per reviewing session, pushes after a review, cut lists, rows that do not verify, a pull request looked up
// by its address, an older hub, and the `asked` record of "Fix conflicts" – against the core task world with real keys
// and sealed bodies.
import { describe, expect, it } from 'vitest';
import { prLinkBodyKey, prLinkKey, prLinkTag, sealPrLink } from '../../../src/core/crypto/context';
import { Secret } from '../../../src/core/crypto/secret';
import { epochKey, WG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import { readInvolvement, recordAsk, TASKS_MAX } from '../../../src/core/pulls/involvement';
import { openLink } from '../../../src/core/pulls/links';
import type { PullLink } from '../../../src/core/pulls/state';
import { addKeys } from '../../../src/core/store/slices/orgs';
import { taskWorld, type TaskWorld } from '../tasks/world';
import { sealedRow, SESSION, wgKey } from './rows';

const TASK = '0190f000-0000-7000-8000-000000000001';
const OTHER = '0190f000-0000-7000-8000-000000000002';
const REVIEW_1 = '0190f000-0000-7000-8000-0000000000b1';
const REVIEW_2 = '0190f000-0000-7000-8000-0000000000b3';
const FIXER = '0190f000-0000-7000-8000-0000000000b2';
const ROW = '0190f000-0000-7000-8000-0000000000c1';
const REF = { repo: 'Org/App', number: 544 };
const at = (minute: number) => `2026-12-04T10:${String(minute).padStart(2, '0')}:00.000Z`;
const EMPTY = { link: null, involved: [], truncated: false, tasks: [], tasks_truncated: false };

async function linkOf(t: TaskWorld, linkedBy?: string): Promise<PullLink> {
  const row = await sealedRow(t, { task: TASK, ref: REF, ...(linkedBy === undefined ? {} : { linkedBy }) });
  return openLink(t.store, t.org, t.wg, 1, row.tag, row);
}

/** A device's row of `session` in `role` under the tag of `key`, sealed for `sealTask` (default: the row's task). */
async function involved(
  t: TaskWorld,
  options: { task?: string; session?: string; role?: string; minute: number; sealTask?: string; epoch?: number },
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
  return { id: ROW, task_id: task, session_id: session, user_id: null, role, sealed, at: at(options.minute) };
}

const route = (t: TaskWorld, tag: string, epoch = 1) => `GET /v1/workgroups/${t.wg}/pr-involvement/${epoch}/${tag}`;

const session = (id: string, parent: string | null, model: string | null = 'claude-opus-5-5') => ({
  session_id: id,
  parent_session_id: parent,
  depth: parent === null ? 0 : 1,
  state: 'stopped',
  model_id: model,
  model_label: model === null ? null : 'Opus 5.5',
  created_at: at(0),
  ended_at: null,
});

describe('readInvolvement', () => {
  it('leads from a pull request to every task and session with its roles', async () => {
    const t = await taskWorld();
    const link = await linkOf(t);
    const rows = [
      await involved(t, { role: 'created', minute: 1 }),
      await involved(t, { session: REVIEW_1, role: 'reviewed', minute: 2 }),
      // the A38 comment of the same review
      await involved(t, { session: REVIEW_1, role: 'reviewed', minute: 2 }),
      await involved(t, { session: REVIEW_2, role: 'reviewed', minute: 3 }),
      await involved(t, { task: OTHER, session: FIXER, role: 'pushed', minute: 4 }),
      await involved(t, { task: OTHER, session: FIXER, role: 'read', minute: 4 }),
    ];
    t.client.on(route(t, link.tag), () => ({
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
      tasks_truncated: false,
    }));
    const found = await readInvolvement(t.context, t.org, t.wg, { link });
    expect([found.unverified, found.truncated, found.older]).toEqual([0, false, false]);
    expect(found.tasks.map((task) => [task.taskId, task.state, task.roles, task.firstAt, task.lastAt])).toEqual([
      // newest first: the task that last took part leads
      [OTHER, null, ['pushed', 'read'], at(4), at(4)],
      [TASK, 'idle', ['created', 'reviewed'], at(1), at(3)],
    ]);
    const [second, first] = found.tasks;
    expect(first!.sessions.map((s) => s.modelLabel)).toEqual(['Opus 5.5', null, 'Opus 5.5']);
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
    t.client.on(route(t, link.tag), () => ({ ...EMPTY, truncated: true }));
    t.client.on(route(t, newTag, 2), () => ({
      ...EMPTY,
      involved: [later],
      tasks: [{ task_id: OTHER, sessions_truncated: true }],
    }));
    const found = await readInvolvement(t.context, t.org, t.wg, { link });
    expect(found.tasks.map((task) => [task.taskId, task.roles])).toEqual([
      [OTHER, ['pushed']],
      [TASK, ['created']],
    ]);
    expect(found.truncated).toBe(true);
    t.client.on(route(t, link.tag), () => ({ ...EMPTY, tasks_truncated: true }));
    t.client.on(route(t, newTag, 2), () => EMPTY);
    expect((await readInvolvement(t.context, t.org, t.wg, { link })).truncated).toBe(true);
  });

  it('counts rows that do not verify and shows the link of an older hub', async () => {
    const t = await taskWorld();
    const link = await linkOf(t);
    const good = await involved(t, { role: 'commented', minute: 1 });
    const moved = await involved(t, { minute: 2, sealTask: OTHER });
    t.client.on(route(t, link.tag), () => ({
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
      tasks: [],
    }));
    const found = await readInvolvement(t.context, t.org, t.wg, { link });
    expect(found.unverified).toBe(8);
    // the device's link stands for its creation
    expect(found.tasks).toMatchObject([{ taskId: TASK, roles: ['created'], unplaced: [{ sessionId: SESSION }] }]);
    // a link whose body did not open is read under its own epoch and tag, without a key under none; it is never shown
    // as an entry (it could be an adoption) and counted exactly once
    const opaque = { ...link, pull: null, code: 'decrypt_failed' };
    const outcome = async (own: PullLink) => {
      const found = await readInvolvement(t.context, t.org, t.wg, { link: own });
      return [found.tasks.map((task) => task.roles), found.unverified];
    };
    // the answer of its tag carries no link: counted after the reads
    t.client.on(route(t, link.tag), () => ({ involved: [good], tasks: [] }));
    expect(await outcome(opaque)).toEqual([[['commented']], 1]);
    // the answer carries the link and it does not open there either: counted by the answer only
    const row = await sealedRow(t, { task: TASK, ref: REF });
    const broken = { ...row, sealed: `${row.sealed.startsWith('A') ? 'B' : 'A'}${row.sealed.slice(1)}` };
    t.client.on(route(t, link.tag), () => ({ link: broken, involved: [good], tasks: [] }));
    expect(await outcome(opaque)).toEqual([[['commented']], 1]);
    // no key for its epoch, or an older hub (404): counted all the same
    expect(await outcome({ ...opaque, epoch: 9 })).toEqual([[], 1]);
    t.client.on(route(t, link.tag), () => {
      throw new HubError('not_found', 404);
    });
    expect(await outcome(opaque)).toEqual([[], 1]);
    t.client.on(route(t, link.tag), () => ({ involved: [good], tasks: [] }));
    // a link an older runner registered without a body stands as it is
    const legacy = { ...opaque, code: 'legacy' };
    expect((await readInvolvement(t.context, t.org, t.wg, { link: legacy })).tasks[0]!.roles).toEqual([
      'created',
      'commented',
    ]);
    // an older hub answers 404: the link alone; another failure and a malformed answer are thrown
    t.client.on(route(t, link.tag), () => {
      throw new HubError('not_found', 404);
    });
    expect((await readInvolvement(t.context, t.org, t.wg, { link })).tasks).toHaveLength(1);
    t.client.on(route(t, link.tag), () => {
      throw new HubError('forbidden', 403);
    });
    await expect(readInvolvement(t.context, t.org, t.wg, { link })).rejects.toThrow('forbidden');
    for (const answer of [null, { involved: 'x', tasks: [] }, { involved: [], tasks: 'x' }]) {
      t.client.on(route(t, link.tag), () => answer);
      await expect(readInvolvement(t.context, t.org, t.wg, { link })).rejects.toThrow('unavailable');
    }
  });

  it('never shows a pull request the session took over as opened', async () => {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: REF, adopted: true });
    const link = await openLink(t.store, t.org, t.wg, 1, row.tag, row);
    expect([link.adopted, link.pull]).toEqual([true, REF]);
    // without a row the adopted link stands for itself; a row of its session in that role replaces it
    t.client.on(route(t, link.tag), () => EMPTY);
    expect((await readInvolvement(t.context, t.org, t.wg, { link })).tasks[0]!.roles).toEqual(['adopted']);
    const adopted = await involved(t, { role: 'adopted', minute: 1 });
    t.client.on(route(t, link.tag), () => ({ ...EMPTY, involved: [adopted] }));
    const found = await readInvolvement(t.context, t.org, t.wg, { link });
    expect(found.tasks[0]!.unplaced.map((entry) => [entry.role, entry.at])).toEqual([['adopted', at(1)]]);
  });

  it('looks a pull request up by its address, with or without a link', async () => {
    const t = await taskWorld();
    const link = await linkOf(t, t.me.id);
    const linkRow = await sealedRow(t, { task: TASK, ref: REF, linkedBy: t.me.id });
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
    const { epoch: _epoch, tag: _tag, ...single } = linkRow;
    t.client.on(route(t, link.tag), () => ({
      ...EMPTY,
      link: single,
      involved: [asked],
      tasks: [{ task_id: TASK, state: 'idle', sessions: [] }],
    }));
    const [task] = (await readInvolvement(t.context, t.org, t.wg, { ref: REF })).tasks;
    expect(task!.roles).toEqual(['linked', 'asked']);
    expect(task!.asked).toEqual([t.me.id]);
    expect(task!.unplaced.map((entry) => entry.userId)).toEqual([t.me.id, t.me.id]);
    // a link whose body was sealed for another task: counted, never shown
    const moved = await sealedRow(t, { task: OTHER, ref: REF, linkedBy: t.me.id });
    const { epoch: _e, tag: _t, ...foreign } = moved;
    t.client.on(route(t, link.tag), () => ({ ...EMPTY, link: { ...foreign, task_id: TASK } }));
    expect(await readInvolvement(t.context, t.org, t.wg, { ref: REF })).toMatchObject({ tasks: [], unverified: 1 });
    // nothing names it: no task
    t.client.on(route(t, link.tag), () => EMPTY);
    expect(await readInvolvement(t.context, t.org, t.wg, { ref: REF })).toEqual({
      tasks: [],
      unverified: 0,
      truncated: false,
      older: false,
    });
    // a hub without the route answers 404 for every epoch: no involvement recorded there
    t.client.on(route(t, link.tag), () => {
      throw new HubError('not_found', 404);
    });
    expect(await readInvolvement(t.context, t.org, t.wg, { ref: REF })).toMatchObject({ tasks: [], older: true });
  });
});

describe('the bound of the tasks', () => {
  it('keeps the first TASKS_MAX tasks and says that the list is cut', async () => {
    const t = await taskWorld();
    const link = await linkOf(t);
    const many: Record<string, unknown>[] = [];
    for (let n = 0; n <= TASKS_MAX; n += 1) {
      const task = `0190f000-0000-7000-8000-${String(1000 + n).padStart(12, '0')}`;
      many.push({ ...(await involved(t, { task, role: 'read', minute: 5 })), id: task });
    }
    t.client.on(route(t, link.tag), () => ({ ...EMPTY, involved: many }));
    const found = await readInvolvement(t.context, t.org, t.wg, { link });
    expect([found.tasks.length, found.truncated]).toEqual([TASKS_MAX, true]);
    // the link's task is kept within the bound; the oldest part comes last
    expect(found.tasks[TASKS_MAX - 1]!.taskId).toBe(TASK);
  });
});

describe('recordAsk', () => {
  it('records the request under the current epoch and never throws', async () => {
    const t = await taskWorld();
    const calls: unknown[] = [];
    t.client.on(`POST /v1/workgroups/${t.wg}/pr-involvement`, (body) => {
      calls.push(body);
      return { created: true, involvement: {} };
    });
    expect(await recordAsk(t.context, t.org, t.wg, TASK, REF)).toBe(true);
    expect(calls).toHaveLength(1);
    expect(calls[0]).toMatchObject({ epoch: 1, task_id: TASK, role: 'asked' });
    t.client.on(`POST /v1/workgroups/${t.wg}/pr-involvement`, () => {
      throw new HubError('not_found', 404);
    });
    expect(await recordAsk(t.context, t.org, t.wg, TASK, REF)).toBe(false);
  });
});
