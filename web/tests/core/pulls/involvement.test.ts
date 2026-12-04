// Who took part in a pull request (ADR-650): the rows of the hub opened with the workgroup key and bound to their task
// and origin, the link as an entry, the tasks in order with their sessions and roles, reviews numbered, fixes after a
// review, rows that do not verify, an older hub, and the `asked` record of "Fix conflicts" – against the core task
// world with real keys and sealed bodies.
import { describe, expect, it } from 'vitest';
import { prLinkBodyKey, sealPrLink } from '../../../src/core/crypto/context';
import { HubError } from '../../../src/core/net/signedFetch';
import { readInvolvement, recordAsk } from '../../../src/core/pulls/involvement';
import { openLink } from '../../../src/core/pulls/links';
import type { PullLink } from '../../../src/core/pulls/state';
import { taskWorld, type TaskWorld } from '../tasks/world';
import { sealedRow, SESSION, wgKey } from './rows';

const TASK = '0190f000-0000-7000-8000-000000000001';
const OTHER = '0190f000-0000-7000-8000-000000000002';
const REVIEW = '0190f000-0000-7000-8000-0000000000b1';
const FIXER = '0190f000-0000-7000-8000-0000000000b2';
const ROW = '0190f000-0000-7000-8000-0000000000c1';
const REF = { repo: 'Org/App', number: 544 };
const at = (minute: number) => `2026-12-04T10:${String(minute).padStart(2, '0')}:00.000Z`;

async function linkOf(t: TaskWorld, linkedBy?: string): Promise<PullLink> {
  const row = await sealedRow(t, { task: TASK, ref: REF, ...(linkedBy === undefined ? {} : { linkedBy }) });
  return openLink(t.store, t.org, t.wg, 1, row.tag, row);
}

/** A device's row of `session` in `role`, sealed for `sealTask` (default: the row's task). */
async function involved(
  t: TaskWorld,
  link: PullLink,
  options: { task?: string; session?: string; role?: string; minute: number; sealTask?: string },
) {
  const task = options.task ?? TASK;
  const session = options.session ?? SESSION;
  const key = wgKey(t);
  const sealed = await sealPrLink(await prLinkBodyKey(key), {
    wgId: t.wg,
    epoch: 1,
    tag: link.tag,
    taskId: options.sealTask ?? task,
    origin: `device:${session}`,
    repo: REF.repo,
    number: REF.number,
  });
  return {
    id: ROW,
    task_id: task,
    session_id: session,
    user_id: null,
    role: options.role ?? 'pushed',
    sealed,
    at: at(options.minute),
  };
}

const route = (t: TaskWorld, link: PullLink) => `GET /v1/workgroups/${t.wg}/pr-involvement/1/${link.tag}`;

const session = (id: string, parent: string | null, model: string | null = 'claude-opus-5-5') => ({
  session_id: id,
  parent_session_id: parent,
  depth: parent === null ? 0 : 1,
  state: 'stopped',
  model_id: model,
  created_at: at(0),
  ended_at: null,
});

describe('readInvolvement', () => {
  it('leads from a pull request to every task and session with its roles', async () => {
    const t = await taskWorld();
    const link = await linkOf(t);
    const rows = [
      await involved(t, link, { role: 'created', minute: 1 }),
      await involved(t, link, { session: REVIEW, role: 'reviewed', minute: 2 }),
      await involved(t, link, { session: REVIEW, role: 'reviewed', minute: 3 }),
      await involved(t, link, { task: OTHER, session: FIXER, role: 'pushed', minute: 4 }),
      await involved(t, link, { task: OTHER, session: FIXER, role: 'read', minute: 4 }),
    ];
    t.client.on(route(t, link), () => ({
      link: null,
      involved: [...rows, 'x'],
      truncated: false,
      tasks: [
        {
          task_id: TASK,
          state: 'idle',
          sessions: [session(SESSION, null), session(REVIEW, SESSION, null), { x: 1 }, 'x'],
        },
        { task_id: OTHER, state: 7, sessions: 'x' },
        'x',
      ],
      tasks_truncated: false,
    }));
    const found = await readInvolvement(t.context, t.org, link);
    expect(found.unverified).toBe(0);
    expect(found.tasks.map((task) => [task.taskId, task.state, task.roles, task.firstAt, task.lastAt])).toEqual([
      [TASK, 'idle', ['created', 'reviewed'], at(1), at(3)],
      [OTHER, null, ['pushed', 'read'], at(4), at(4)],
    ]);
    const [first, second] = found.tasks;
    expect(first!.sessions.map((s) => [s.sessionId, s.kind, s.parentSessionId, s.modelId])).toEqual([
      [SESSION, 'main', null, 'claude-opus-5-5'],
      [REVIEW, 'subagent', SESSION, null],
    ]);
    expect(first!.sessions[1]!.roles.map((entry) => entry.review)).toEqual([1, 2]);
    expect(first!.unplaced).toEqual([]);
    expect(second!.sessions).toEqual([]);
    expect(second!.unplaced.map((entry) => [entry.role, entry.afterReview])).toEqual([
      ['pushed', true],
      ['read', undefined],
    ]);
  });

  it('counts rows that do not verify and shows the link of an older hub', async () => {
    const t = await taskWorld();
    const link = await linkOf(t);
    const good = await involved(t, link, { role: 'commented', minute: 1 });
    const moved = await involved(t, link, { minute: 2, sealTask: OTHER });
    t.client.on(route(t, link), () => ({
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
    const found = await readInvolvement(t.context, t.org, link);
    expect(found.unverified).toBe(8);
    // the device's link stands for its creation
    expect(found.tasks).toMatchObject([{ taskId: TASK, roles: ['created'], unplaced: [{ sessionId: SESSION }] }]);
    // without the key of the link's epoch no row verifies
    const stale = { ...link, epoch: 9 };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-involvement/9/${link.tag}`, () => ({ involved: [good], tasks: [] }));
    expect((await readInvolvement(t.context, t.org, stale)).unverified).toBe(1);
    // an older hub answers 404: the link alone; another failure and a malformed answer are thrown
    t.client.on(route(t, link), () => {
      throw new HubError('not_found', 404);
    });
    expect((await readInvolvement(t.context, t.org, link)).tasks).toHaveLength(1);
    t.client.on(route(t, link), () => {
      throw new HubError('forbidden', 403);
    });
    await expect(readInvolvement(t.context, t.org, link)).rejects.toThrow('forbidden');
    for (const answer of [null, { involved: 'x', tasks: [] }, { involved: [], tasks: 'x' }]) {
      t.client.on(route(t, link), () => answer);
      await expect(readInvolvement(t.context, t.org, link)).rejects.toThrow('unavailable');
    }
  });

  it('names a person who linked or asked', async () => {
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
    t.client.on(route(t, link), () => ({ involved: [asked], tasks: [{ task_id: TASK, state: 'idle', sessions: [] }] }));
    const [task] = (await readInvolvement(t.context, t.org, link)).tasks;
    expect(task!.roles).toEqual(['linked', 'asked']);
    expect(task!.asked).toEqual([t.me.id]);
    expect(task!.unplaced.map((entry) => entry.userId)).toEqual([t.me.id, t.me.id]);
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
