// Who is responsible for a pull request (PR-LIST-OPEN, `core/pulls/responsible.ts`): one page over every readable
// workgroup's tags with the candidates the hub names beside it; the creating task first, else a device's link, else a person's link, the others below; the person
// is the assignee, else who opened the task (the first verified `task.meta` by a person or an agent account, an agent
// resolved to its person); never an unknown person; no linked task said so; a workgroup the user does not read is
// never named.
import { describe, expect, it } from 'vitest';
import { prLinkBodyKey, prLinkKey, prLinkTag, sealPrLink } from '../../../src/core/crypto/context';
import { newHeader, sealEvent } from '../../../src/core/crypto/event';
import { bodyJson } from '../../../src/core/encoding/json';
import { AGENT, DEVICE, epochKey, USER, WG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import { PLACES_MAX, PLACES_POSTED } from '../../../src/core/pulls/involvement';
import {
  lookupPull,
  personOf,
  readOthers,
  readPull,
  resolved,
  responsibleOf,
} from '../../../src/core/pulls/responsible';
import { addKeys, orgEntry, setLog } from '../../../src/core/store/slices/orgs';
import { type Actor, idOf, TS } from '../log/world';
import { taskWorld, type TaskWorld } from '../tasks/world';
import { sealedRow, wgKey } from './rows';

const REF = { repo: 'Org/App', number: 7 };
const TASK = '0190f000-0000-7000-8000-000000000001';
const OTHER = '0190f000-0000-7000-8000-000000000002';
const SESSION = '0190f000-0000-7000-8000-0000000000a1';
const AT = '2026-12-12T10:00:00.000Z';
const ROUTE = 'GET /v1/me/pr-involvement';
/** What the hub's page says beside its places and tasks. */
const PAGE = { unread: [], total: 0, next_before: null, first_review_at: null, made: [], made_tasks: [] };
const NONE = { tasks: [], total: 0, next: null, truncated: false };

let counter = 0;

/** A `task.meta` of `task` as the hub stores it, signed by `author`. */
async function meta(t: TaskWorld, task: string, title: string, author: Actor = t.ada, body: unknown = { title }) {
  counter += 1;
  const header = newHeader({
    id: await idOf(`meta ${counter}`),
    org: t.org,
    scope: WG,
    scope_id: t.wg,
    epoch: 1,
    author: author.id,
    kind: 'task.meta',
    ts: TS,
    lh: t.world.log!.head.seq,
    wg: t.wg,
    task,
    ref: '',
  });
  const event = await sealEvent(wgKey(t), header, bodyJson(body), author.identity.sig.privateKey);
  return { scope_seq: counter, received_at: AT, event };
}

async function involved(t: TaskWorld, tag: string, task: string, role: string, epoch = 1) {
  const sealed = await sealPrLink(await prLinkBodyKey(wgKey(t)), {
    wgId: t.wg,
    epoch,
    tag,
    taskId: task,
    origin: `device:${SESSION}`,
    repo: REF.repo,
    number: REF.number,
  });
  return {
    id: `0190f000-0000-7000-8000-0000000000${role.length}0`,
    task_id: task,
    session_id: SESSION,
    user_id: null,
    role,
    sealed,
    at: AT,
  };
}

function taskRow(t: TaskWorld, task: string, extra: Record<string, unknown>) {
  return {
    task_id: task,
    org_id: t.org,
    wg_id: t.wg,
    number: task === TASK ? 41 : 42,
    state: 'working',
    owner_id: t.ada.id,
    owner_kind: 'user',
    person_id: t.ada.id,
    ...extra,
  };
}

/** The hub's one answer for the pull request; `link`/`rows` of its place, `tasks` the task rows of its page, `extra` what
 *  a test says otherwise. */
function answer(
  t: TaskWorld,
  tag: string,
  link: unknown,
  rows: unknown[],
  tasks: unknown[],
  extra: Record<string, unknown> = {},
) {
  const asked: string[] = [];
  t.client.on('GET /v1/me/pr-involvement', (_body, target) => {
    asked.push(target);
    return {
      places: [
        { wg_id: t.wg, org_id: t.org, epoch: 1, tag, answer: { link, involved: rows, truncated: false, tasks: [] } },
      ],
      tasks,
      ...PAGE,
      total: tasks.length,
      ...extra,
    };
  });
  return asked;
}

/** The responsible part of the lookup of REF, from a hub with the route. */
async function responsible(t: TaskWorld) {
  return responsibleOf(t.context, t.org, REF, (await readPull(t.context, t.org, REF))!);
}

describe('who is responsible (readPull, responsibleOf)', () => {
  it('names the creating task, the person who opened it, and the other tasks, in one read', async () => {
    const t = await taskWorld();
    const link = await sealedRow(t, { task: TASK, ref: REF });
    const opened = await meta(t, TASK, 'Release notes');
    const asked = answer(
      t,
      link.tag,
      link,
      [await involved(t, link.tag, TASK, 'created'), await involved(t, link.tag, OTHER, 'pushed')],
      [
        taskRow(t, TASK, { title: opened, assignee_id: null, opened: [opened] }),
        taskRow(t, OTHER, { title: null, assignee_id: null, opened: [await meta(t, OTHER, 'Push')] }),
      ],
    );
    const found = await responsible(t);
    expect(asked).toHaveLength(1);
    expect(asked[0]).toContain(`at=${t.wg}.1.${link.tag}`);
    expect(found.linked).toBe(true);
    expect(found.task).toEqual({
      taskId: TASK,
      orgId: t.org,
      wgId: t.wg,
      number: 41,
      title: 'Release notes',
      person: { userId: t.ada.id, rule: 'opener', via: null },
      personError: null,
    });
    expect(found.others.tasks.map((task) => [task.taskId, task.title, task.person?.userId])).toEqual([
      [OTHER, null, t.ada.id],
    ]);
    // the hub's total of the list, which holds the responsible task as well
    expect([found.others.total, found.others.next, found.unverified]).toEqual([2, null, 0]);
    expect(asked[0]).toContain('&limit=10&made=1');
  });

  it('takes the assignee first and names an unresolvable person explicitly, never as unknown', async () => {
    const t = await taskWorld({ member: true });
    const link = await sealedRow(t, { task: TASK, ref: REF });
    const rows = [await involved(t, link.tag, TASK, 'created')];
    const opened = await meta(t, TASK, 'Release notes');
    const run = async (extra: Record<string, unknown>) => {
      answer(t, link.tag, link, rows, [taskRow(t, TASK, { title: opened, ...extra })]);
      return (await responsible(t)).task!;
    };
    expect((await run({ assignee_id: t.me.id, opened: [opened] })).person).toEqual({
      userId: t.me.id,
      rule: 'assignee',
      via: null,
    });
    expect(await run({ assignee_id: '0190f000-0000-7000-8000-0000000000ff', opened: [opened] })).toMatchObject({
      person: null,
      personError: 'assignee_unresolved',
    });
    expect(await run({ assignee_id: null, opened: [] })).toMatchObject({
      person: null,
      personError: 'opener_unresolved',
    });
    // an event that does not verify (signed by someone outside the log) is skipped; the next one names the opener
    const stranger = await meta(t, TASK, 'x', t.devices[0]!);
    expect((await run({ assignee_id: null, opened: [stranger, 'junk', opened] })).person).toEqual({
      userId: t.ada.id,
      rule: 'opener',
      via: null,
    });
    // a hub before PR-LIST-OPEN, and a task the answer names no row of
    expect(await run({})).toMatchObject({ person: null, personError: 'older_hub' });
    answer(t, link.tag, link, rows, []);
    expect((await responsible(t)).task).toMatchObject({
      person: null,
      personError: 'task_unread',
      title: null,
      number: null,
    });
  });

  it('says that no task is linked, falls back to the link, and counts what does not verify', async () => {
    const t = await taskWorld();
    const link = await sealedRow(t, { task: TASK, ref: REF });
    answer(t, link.tag, null, [], []);
    expect(await responsible(t)).toEqual({
      linked: false,
      task: null,
      others: NONE,
      unverified: 0,
    });
    const opened = await meta(t, OTHER, 'Push');
    answer(
      t,
      link.tag,
      null,
      [await involved(t, link.tag, OTHER, 'pushed')],
      [taskRow(t, OTHER, { title: null, assignee_id: null, opened: [opened] })],
    );
    const pushed = await responsible(t);
    expect([pushed.linked, pushed.task, pushed.others.tasks.map((task) => task.taskId)]).toEqual([
      false,
      null,
      [OTHER],
    ]);
    // a device's link without a creating row names its task; a person's link too
    answer(t, link.tag, link, [], [taskRow(t, TASK, { title: null, assignee_id: null, opened: [] })]);
    expect((await responsible(t)).task!.taskId).toBe(TASK);
    const person = await sealedRow(t, { task: TASK, ref: REF, linkedBy: t.ada.id });
    answer(t, link.tag, person, [], []);
    expect((await responsible(t)).task!.taskId).toBe(TASK);
    // a link of another pull request and the rows that do not open are counted, never shown
    const wrong = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
    answer(
      t,
      link.tag,
      { ...wrong, tag: link.tag },
      [
        { ...(await involved(t, link.tag, TASK, 'created')), sealed: 'AAAA' },
        { ...(await involved(t, link.tag, TASK, 'created')), id: undefined, sealed: 'AAAA' },
      ],
      [],
    );
    expect(await responsible(t)).toEqual({
      linked: false,
      task: null,
      others: NONE,
      unverified: 3,
    });
  });

  it('never names a workgroup the user does not read, and asks nothing without a readable one', async () => {
    const t = await taskWorld({ member: true });
    const [readable, hidden] = [await idOf('readable wg'), await idOf('hidden wg')];
    await t.world.batch(t.ada, [
      { type: 'wg_create', wg: readable, epoch: 1 },
      { type: 'grant', subject: t.me.id, wg: readable, access: 'read' },
    ]);
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: hidden, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    const asked = answer(t, 'x', null, [], []);
    await responsible(t);
    const named = new URLSearchParams(asked[0]!.split('?')[1]).getAll('at').map((place) => place.split('.')[0]);
    expect(new Set(named)).toEqual(new Set([t.wg, readable]));
    const key = t.world.held.get(t.me.id)!;
    expect([...key.keys()].some((slot) => slot.includes(hidden))).toBe(false);
    // the tag of each place is the pull request's under that epoch's key
    const tag = await prLinkTag(await prLinkKey(wgKey(t)), REF.repo, REF.number);
    expect(asked[0]).toContain(`${t.wg}.1.${tag}`);
    // a user without a session asks nothing
    t.store.update('me', (me) => ({ ...me, userId: null }));
    expect(await responsible(t)).toEqual({
      linked: false,
      task: null,
      others: NONE,
      unverified: 0,
    });
    expect(asked).toHaveLength(1);
  });

  it('refuses an answer of another form', async () => {
    const t = await taskWorld();
    t.client.on('GET /v1/me/pr-involvement', () => ({ places: 'x' }));
    await expect(responsible(t)).rejects.toMatchObject({ code: 'unavailable' });
  });
});

describe('answers of other forms', () => {
  it('names no title it cannot open and leaves out what does not fit, never failing the lookup', async () => {
    const t = await taskWorld();
    const link = await sealedRow(t, { task: TASK, ref: REF });
    const rows = [await involved(t, link.tag, TASK, 'created')];
    const titled = async (title: unknown) => {
      answer(t, link.tag, link, rows, [
        taskRow(t, TASK, { title, assignee_id: null, opened: [await meta(t, TASK, 'x')] }),
      ]);
      return (await responsible(t)).task!.title;
    };
    expect(await titled(await meta(t, OTHER, 'Of another task'))).toBeNull();
    expect(await titled(await meta(t, TASK, 'x', t.ada, { status: 'open' }))).toBeNull(); // a body without a title
    expect(await titled(await meta(t, TASK, 'Not verifiable', t.devices[0]!))).toBeNull();
    expect(await titled('not an event')).toBeNull();
    // an opener event of another task is passed over; the next one names the person
    answer(t, link.tag, link, rows, [
      taskRow(t, TASK, {
        title: null,
        assignee_id: null,
        opened: [await meta(t, OTHER, 'x'), await meta(t, TASK, 'y')],
      }),
      { task_id: 'not-a-task' },
    ]);
    expect((await responsible(t)).task!.person).toEqual({
      userId: t.ada.id,
      rule: 'opener',
      via: null,
    });
    // a link of another form is counted; rows that are no list are none
    t.client.on('GET /v1/me/pr-involvement', () => ({
      places: [
        { wg_id: t.wg, org_id: t.org, epoch: 1, tag: link.tag, answer: { link: { task_id: 5 }, involved: 'x' } },
        'no place',
        { wg_id: t.wg, epoch: 1, tag: 'not asked for', answer: { link } },
      ],
      tasks: ['no task'],
      ...PAGE,
    }));
    expect(await responsible(t)).toEqual({
      linked: false,
      task: null,
      others: NONE,
      unverified: 1,
    });
  });
});

describe('a title under an epoch the browser holds no key for', () => {
  it('names the task without a title', async () => {
    const t = await taskWorld({ member: true });
    const link = await sealedRow(t, { task: TASK, ref: REF });
    const rows = [await involved(t, link.tag, TASK, 'created')];
    // the workgroup rotates to epoch 2; the browser has the new log but no key of epoch 2
    await t.world.batch(t.ada, [{ type: 'rotate', scope: 'wg', scope_id: t.wg, epoch: 2 }]);
    setLog(t.store, t.org, t.world.log!);
    const newer = t.world.held.get(t.ada.id)!.get(epochKey(WG, t.wg, 2))!;
    expect(orgEntry(t.store.getState().orgs, t.org).keys.has(epochKey(WG, t.wg, 2))).toBe(false);
    counter += 1;
    const header = newHeader({
      id: await idOf(`epoch 2 meta ${counter}`),
      org: t.org,
      scope: WG,
      scope_id: t.wg,
      epoch: 2,
      author: t.ada.id,
      kind: 'task.meta',
      ts: TS,
      lh: t.world.log!.head.seq,
      wg: t.wg,
      task: TASK,
      ref: '',
    });
    const event = await sealEvent(
      newer,
      header,
      bodyJson({ title: 'Sealed under epoch 2' }),
      t.ada.identity.sig.privateKey,
    );
    const title = { scope_seq: counter, received_at: AT, event };
    answer(t, link.tag, link, rows, [
      taskRow(t, TASK, { title, assignee_id: null, opened: [await meta(t, TASK, 'x')] }),
    ]);
    const found = await responsible(t);
    expect(found.task).toMatchObject({ taskId: TASK, title: null });
    expect(found.task!.person).toEqual({ userId: t.ada.id, rule: 'opener', via: null });
  });
});

describe('many places', () => {
  /** A world whose user holds `count` epochs of the workgroup, all with the key of the first. */
  const held = async (count: number) => {
    const t = await taskWorld();
    const extra = Array.from({ length: count - 1 }, (_, index) => [epochKey(WG, t.wg, index + 2), wgKey(t)] as const);
    addKeys(t.store, t.org, new Map(extra));
    return t;
  };

  it('names every place in the body of one request when an address cannot carry them, so none is left out', async () => {
    const t = await held(PLACES_MAX + 1);
    // the link is under epoch 1, the last place (the newest epochs are named first)
    const link = await sealedRow(t, { task: TASK, ref: REF });
    const bodies: { at: string[]; limit: number; made?: boolean; before?: string }[] = [];
    t.client.on('POST /v1/me/pr-involvement', (body) => {
      bodies.push(body as (typeof bodies)[number]);
      const answered = { link, involved: [], truncated: false, tasks: [] };
      return {
        places: [{ wg_id: t.wg, org_id: t.org, epoch: 1, tag: link.tag, answer: answered }],
        tasks: [taskRow(t, TASK, { title: null })],
        ...PAGE,
        total: 12,
        next_before: 'behind',
      };
    });
    const found = await responsible(t);
    expect([bodies.length, bodies[0]!.limit, bodies[0]!.made, 'before' in bodies[0]!]).toEqual([1, 10, true, false]);
    expect(new Set(bodies[0]!.at).size).toBe(PLACES_MAX + 1);
    expect(bodies[0]!.at.at(-1)).toBe(`${t.wg}.1.${link.tag}`);
    expect(found.task?.taskId).toBe(TASK);
    expect(found.others).toEqual({ tasks: [], total: 12, next: 'behind', truncated: false });
    const further = await readOthers(t.context, t.org, REF, null, 'behind');
    expect([bodies[1]!.before, 'made' in bodies[1]!]).toEqual(['behind', false]);
    expect(further.tasks.map((task) => task.taskId)).toEqual([TASK]);
    // up to the bound of the address the address names them
    expect(t.client.of(ROUTE)).toEqual([]);
  });

  it('reads every epoch of every workgroup past the bound of a body, in several requests, for who made it', async () => {
    const t = await taskWorld({ member: true });
    const other = await idOf('second wg');
    await t.world.batch(t.ada, [
      { type: 'wg_create', wg: other, epoch: 1 },
      { type: 'grant', subject: t.me.id, wg: other, access: 'read' },
    ]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    const extra = Array.from(
      { length: PLACES_POSTED },
      (_, index) => [epochKey(WG, t.wg, index + 2), wgKey(t)] as const,
    );
    addKeys(t.store, t.org, new Map(extra));
    const link = await sealedRow(t, { task: TASK, ref: REF });
    const oldest = `${t.wg}.1.${link.tag}`;
    const named: string[][] = [];
    let page: Record<string, unknown> = {};
    const read = (at: string[]) => {
      named.push(at);
      if (!at.includes(oldest)) return { places: [], tasks: [], ...PAGE, ...page };
      const place = { wg_id: t.wg, org_id: t.org, epoch: 1, tag: link.tag };
      return {
        ...PAGE,
        places: [{ ...place, answer: { link, involved: [], tasks: [] } }],
        tasks: [{ task_id: TASK }],
        total: 1,
      };
    };
    t.client.on('POST /v1/me/pr-involvement', (body) => read((body as { at: string[] }).at));
    t.client.on(ROUTE, (_body, target) => read(new URLSearchParams(target.split('?')[1]).getAll('at')));
    const found = await responsible(t);
    // the link that stands under the oldest epoch alone names the task, and every task of each answer is known
    expect(found.task?.taskId).toBe(TASK);
    expect(found.others).toEqual({ tasks: [], total: 1, next: null, truncated: false });
    expect(named.map((at) => at.length)).toEqual([PLACES_POSTED, 2]);
    expect(new Set(named.flat()).size).toBe(PLACES_POSTED + 2);
    // the one epoch of the other workgroup stands among the first
    expect(named[0]!.slice(0, 2).some((place) => place.startsWith(other))).toBe(true);
    // where the hub names more than one page there is no total, and that is said
    page = { total: 40, next_before: 'behind' };
    expect((await responsible(t)).others).toEqual({ tasks: [], total: null, next: 'behind', truncated: true });
    // the lookup of the view reads the epochs of its own workgroup whole as well
    named.length = 0;
    page = {};
    const looked = await lookupPull(t.context, t.org, t.wg, REF);
    expect(looked.responsible?.task?.taskId).toBe(TASK);
    expect(looked.involvement).toMatchObject({ total: 1, truncated: false, tasks: [{ taskId: TASK }] });
    expect(named.map((at) => at.length).sort((a, b) => a - b)).toEqual([1, 1, PLACES_POSTED]);
  });

  it('finds a creator no link names under the oldest epoch, and answers nobody once a request meets no route', async () => {
    const t = await held(PLACES_POSTED + 1);
    const { tag } = await sealedRow(t, { task: TASK, ref: REF });
    const row = await involved(t, tag, TASK, 'created');
    const empty = { places: [], tasks: [], ...PAGE };
    t.client.on('POST /v1/me/pr-involvement', () => empty);
    const made = [{ wg_id: t.wg, epoch: 1, tag, row }];
    t.client.on(ROUTE, () => ({ ...empty, made, made_tasks: [{ task_id: TASK }] }));
    expect(await responsible(t)).toMatchObject({ linked: true, task: { taskId: TASK } });
    t.client.on(ROUTE, () => {
      throw new HubError('not_found', 404);
    });
    expect(await readPull(t.context, t.org, REF)).toBeNull();
  });

  it('receives at most ten tasks from all epochs together, and still finds who made it under the oldest', async () => {
    const t = await held(PLACES_POSTED + 1);
    const link = await sealedRow(t, { task: TASK, ref: REF });
    const { tag } = link;
    const created = { wg_id: t.wg, epoch: 1, tag, row: await involved(t, tag, TASK, 'created') };
    let asked: number[] = [];
    let brought = 0;
    /** The hub's page of at most `limit` of `count` tasks of their own under `epoch`; the oldest names who made it. */
    const page = async (epoch: number, count: number, limit: number) => {
      const all = Array.from({ length: count }, (_, index) => `0190f000-0000-7000-8000-0000000005${epoch}${index}`);
      const tasks = all.slice(0, limit);
      asked.push(limit);
      brought += tasks.length;
      const rows = await Promise.all(tasks.map((task) => involved(t, tag, task, 'pushed', epoch)));
      const answered = { link: epoch === 1 ? link : null, involved: rows, truncated: false, tasks: [] };
      return {
        ...PAGE,
        places: [{ wg_id: t.wg, org_id: t.org, epoch, tag, answer: answered }],
        tasks: tasks.map((task_id) => ({ task_id })),
        total: count,
        next_before: limit > 0 && count > limit ? 'behind' : null,
        ...(epoch === 1 && { made: [created], made_tasks: [{ task_id: TASK }] }),
      };
    };
    // before, the oldest epoch brought ten more, which no list showed
    for (const [newest, limits, next] of [
      [10, [10, 0], null],
      [9, [10, 1], 'behind'],
    ] as const) {
      t.client.on('POST /v1/me/pr-involvement', (body) => page(2, newest, (body as { limit: number }).limit));
      t.client.on(ROUTE, (_body, target) =>
        page(1, 10, Number(new URLSearchParams(target.split('?')[1]).get('limit'))),
      );
      [asked, brought] = [[], 0];
      const { task, others, unverified } = await responsible(t);
      expect([asked, brought, task?.taskId, unverified]).toEqual([limits, 10, TASK, 0]);
      expect([others.tasks.length, others.total, others.next, others.truncated]).toEqual([10, null, next, true]);
      [asked, brought] = [[], 0];
      const found = await lookupPull(t.context, t.org, t.wg, REF);
      expect([asked, brought, found.responsible?.task?.taskId]).toEqual([limits, 10, TASK]);
      const { involvement } = found;
      expect([involvement.tasks.length, involvement.total, involvement.more]).toEqual([10, null, true]);
    }
  });

  it('takes title and person of a task two answers name from the newer epochs, wherever each names it', async () => {
    const t = await held(PLACES_POSTED + 1);
    const link = await sealedRow(t, { task: TASK, ref: REF });
    const { tag } = link;
    /** The answer for `epoch`: `tasks` on its page and the task that made the pull request beside it. */
    const page = async (epoch: number, tasks: readonly string[], title: string, assignee_id: string | null) => {
      const row = async (task: string) => {
        const named = await meta(t, task, title);
        return taskRow(t, task, { title: named, assignee_id, opened: [named] });
      };
      const pushed = await involved(t, tag, OTHER, 'pushed', epoch);
      const answered = { link: epoch === 1 ? link : null, involved: [pushed], truncated: false, tasks: [] };
      return {
        ...PAGE,
        places: [{ wg_id: t.wg, org_id: t.org, epoch, tag, answer: answered }],
        tasks: await Promise.all(tasks.map(row)),
        total: tasks.length,
        made_tasks: [await row(TASK)],
      };
    };
    // the task that made it stands in the newer answer beside the page alone, in the older one on the page as well
    const newer = await page(2, [OTHER], 'Renamed', t.ada.id);
    const older = await page(1, [TASK, OTHER], 'Before', null);
    t.client.on('POST /v1/me/pr-involvement', () => newer).on(ROUTE, () => older);
    const { task, others } = await responsible(t);
    const shown = [task!, ...others.tasks].map(({ taskId, title, person }) => [taskId, title, person?.rule]);
    expect(shown).toEqual([
      [TASK, 'Renamed', 'assignee'],
      [OTHER, 'Renamed', 'assignee'],
    ]);
    // the list itself holds the newer rows, also for the task the newer answer names beside its page
    const read = (await readPull(t.context, t.org, REF))!.page;
    const rows = [...read.tasks, ...read.madeTasks];
    expect([rows.length, new Set(rows.map((row) => row.assignee_id))]).toEqual([4, new Set([t.ada.id])]);
    expect(read.total).toBe(2);
  });

  it('asks for the other order in the address and in the body, and names none for the first one', async () => {
    const t = await held(PLACES_MAX);
    const POST = 'POST /v1/me/pr-involvement';
    const empty = { places: [], tasks: [], ...PAGE };
    t.client.on(ROUTE, () => empty).on(POST, () => empty);
    await readOthers(t.context, t.org, REF, null, 'behind', true);
    await readOthers(t.context, t.org, REF, null);
    const [oldest, newest] = t.client.of(ROUTE).map(({ target }) => target);
    expect(oldest).toMatch(/&limit=10&before=behind&sort=oldest$/);
    expect(newest).toMatch(/&limit=10$/);
    addKeys(t.store, t.org, new Map([[epochKey(WG, t.wg, PLACES_MAX + 1), wgKey(t)]]));
    await readOthers(t.context, t.org, REF, null, 'behind', true);
    await readOthers(t.context, t.org, REF, null);
    const [first, second] = t.client.of(POST).map(({ body }) => body as object);
    expect(first).toMatchObject({ limit: 10, before: 'behind', sort: 'oldest' });
    expect(second).not.toHaveProperty('sort');
  });
});

describe('the lookup (lookupPull)', () => {
  /** A world whose user reads a second workgroup. */
  const two = async () => {
    const t = await taskWorld({ member: true });
    const other = await idOf('second wg');
    await t.world.batch(t.ada, [
      { type: 'wg_create', wg: other, epoch: 1 },
      { type: 'grant', subject: t.me.id, wg: other, access: 'read' },
    ]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    return { t, other };
  };

  it('reads one page of the workgroup and one of the others, each with who made the pull request', async () => {
    const { t, other } = await two();
    const here = await sealedRow(t, { task: TASK, ref: REF, linkedBy: t.ada.id });
    const there = await sealedRow(t, { task: OTHER, ref: REF, wg: other });
    const asked: string[] = [];
    t.client.on(ROUTE, (_body, target) => {
      asked.push(target);
      const place = (wg_id: string, link: { tag: string }) => ({
        places: [{ wg_id, org_id: t.org, epoch: 1, tag: link.tag, answer: { link, involved: [], tasks: [] } }],
      });
      return target.includes(other)
        ? {
            ...PAGE,
            ...place(other, there),
            tasks: [{ task_id: OTHER, wg_id: other }],
            total: 11,
            next_before: 'behind',
          }
        : { ...PAGE, ...place(t.wg, here), tasks: [{ task_id: TASK, wg_id: t.wg }], total: 1 };
    });
    const found = await lookupPull(t.context, t.org, t.wg, REF);
    expect(asked).toHaveLength(2);
    expect(asked.every((target) => target.endsWith('&limit=10&made=1'))).toBe(true);
    expect(asked.map((target) => new URLSearchParams(target.split('?')[1]).getAll('at').length)).toEqual([1, 1]);
    // the device's link of the other workgroup leads before a person's link of this one
    expect(found.responsible?.task).toMatchObject({ taskId: OTHER, wgId: other });
    // the responsible task stands above, so not once more below it; the total is that of the whole list
    expect(found.responsible?.others).toEqual({ tasks: [], total: 11, next: 'behind', truncated: false });
    expect(found.involvement).toMatchObject({ total: 1, next: null, tasks: [{ taskId: TASK }] });
  });

  it('finds the task that made it when the page holds others alone', async () => {
    const t = await taskWorld();
    const { tag } = await sealedRow(t, { task: TASK, ref: REF });
    const made = async (task: string, role: string, at: string, extra = {}) => ({
      wg_id: t.wg,
      epoch: 1,
      tag,
      row: { ...(await involved(t, tag, task, role)), at, ...extra },
    });
    const older = await made(TASK, 'created', '2026-12-01T10:00:00.000Z');
    const newer = await made(OTHER, 'adopted', '2026-12-02T10:00:00.000Z');
    // the oldest of all does not open: it is counted and the next one leads
    const forged = await made(OTHER, 'created', '2026-11-01T10:00:00.000Z', { sealed: 'AAAA', id: 'forged' });
    const pushed = await involved(t, tag, OTHER, 'pushed');
    answer(t, tag, null, [pushed], [taskRow(t, OTHER, { title: null })], {
      total: 40,
      next_before: 'behind',
      made: [forged, older, newer, { ...newer, row: 'x' }],
      made_tasks: [
        taskRow(t, TASK, { title: await meta(t, TASK, 'Release notes'), assignee_id: t.ada.id, opened: [] }),
      ],
    });
    const { responsible: found } = await lookupPull(t.context, t.org, t.wg, REF);
    expect(found).toMatchObject({ linked: true, unverified: 1 });
    expect(found!.task).toMatchObject({ taskId: TASK, number: 41, title: 'Release notes', personError: null });
    // the view's own workgroup is the only one: there is no list of others and no second request
    expect(found!.others).toEqual(NONE);
    expect(t.client.of(ROUTE)).toHaveLength(1);
  });

  it('answers nobody responsible from a hub without the route, and passes another failure on', async () => {
    const t = await taskWorld();
    t.client.on(ROUTE, () => {
      throw new HubError('not_found', 404);
    });
    const found = await lookupPull(t.context, t.org, t.wg, REF);
    expect(found.responsible).toBeNull();
    expect(found.involvement).toMatchObject({ tasks: [], older: true });
    expect(await readOthers(t.context, t.org, REF, null)).toMatchObject({ tasks: [], older: true });
    t.client.on(ROUTE, () => {
      throw new HubError('unavailable', 503);
    });
    await expect(responsible(t)).rejects.toMatchObject({ code: 'unavailable' });
    await expect(lookupPull(t.context, t.org, t.wg, REF)).rejects.toMatchObject({ code: 'unavailable' });
  });
});

describe('the pages of every task that took part (readOthers)', () => {
  it('keeps the order and the total of the hub, and counts a link once, on the page of its task', async () => {
    const t = await taskWorld();
    const link = await sealedRow(t, { task: TASK, ref: REF });
    const broken = { ...link, sealed: 'AAAA' };
    const pushed = await involved(t, link.tag, OTHER, 'pushed');
    const page = { total: 12, next_before: 'behind' };
    answer(t, link.tag, broken, [pushed], [taskRow(t, OTHER, { title: null })], page);
    const first = await readOthers(t.context, t.org, REF, null);
    expect(first).toMatchObject({ total: 12, next: 'behind', truncated: false, unverified: 0, older: false });
    expect(first.tasks.map((task) => task.taskId)).toEqual([OTHER]);
    // the page of the link's task: nothing of it verifies, so it is counted and not shown
    const asked = answer(t, link.tag, broken, [], [taskRow(t, TASK, { title: null })], { total: 12 });
    const second = await readOthers(t.context, t.org, REF, null, 'behind');
    expect([second.tasks, second.next, second.unverified]).toEqual([[], null, 1]);
    expect(asked[0]).toMatch(/&limit=10&before=behind$/);
    // without the workgroup whose own list names its tasks nothing is left to read here
    expect(await readOthers(t.context, t.org, REF, t.wg)).toMatchObject({ tasks: [], total: 0, unverified: 0 });
    expect(asked).toHaveLength(1);
  });
});

describe('two links of the pull request', () => {
  it('lead with the oldest device link whatever the order of the places, as the tool does', async () => {
    const t = await taskWorld({ member: true });
    const other = await idOf('second wg');
    await t.world.batch(t.ada, [
      { type: 'wg_create', wg: other, epoch: 1 },
      { type: 'grant', subject: t.me.id, wg: other, access: 'read' },
    ]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    const newer = { ...(await sealedRow(t, { task: TASK, ref: REF })), created_at: '2026-12-12T11:00:00.000Z' };
    const older = {
      ...(await sealedRow(t, { task: OTHER, ref: REF, wg: other })),
      created_at: '2026-12-12T09:00:00.000Z',
    };
    const place = (wg: string, link: Record<string, unknown>) => ({
      wg_id: wg,
      org_id: t.org,
      epoch: 1,
      tag: link.tag,
      answer: { link, involved: [], truncated: false, tasks: [] },
    });
    t.client.on('GET /v1/me/pr-involvement', () => ({
      places: [place(t.wg, newer), place(other, older)],
      tasks: [{ task_id: TASK }, { task_id: OTHER }],
      ...PAGE,
    }));
    const found = await responsible(t);
    expect([found.task?.taskId, found.others.tasks.map((task) => task.taskId)]).toEqual([OTHER, [TASK]]);
  });
});

describe('the creating task', () => {
  it('leads before the task a person linked the pull request to, which follows', async () => {
    const t = await taskWorld();
    const personLink = await sealedRow(t, { task: OTHER, ref: REF, linkedBy: t.ada.id });
    answer(
      t,
      personLink.tag,
      personLink,
      [await involved(t, personLink.tag, TASK, 'adopted')],
      [{ task_id: TASK }, { task_id: OTHER }],
    );
    const found = await responsible(t);
    expect([found.task?.taskId, found.others.tasks.map((task) => task.taskId)]).toEqual([TASK, [OTHER]]);
  });
});

describe('a title the device wrote', () => {
  it('is skipped: the next verified title names the person who opened the task', async () => {
    const t = await taskWorld();
    const device = t.devices[1]!;
    await t.world.admitDevice(t.ada, device, [t.wg]);
    setLog(t.store, t.org, t.world.log!);
    const link = await sealedRow(t, { task: TASK, ref: REF });
    const byDevice = await meta(t, TASK, 'Captured', device);
    const byAda = await meta(t, TASK, 'Release notes');
    answer(
      t,
      link.tag,
      link,
      [await involved(t, link.tag, TASK, 'created')],
      [taskRow(t, TASK, { title: byAda, assignee_id: null, opened: [byDevice, byAda] })],
    );
    expect((await responsible(t)).task!.person).toEqual({
      userId: t.ada.id,
      rule: 'opener',
      via: null,
    });
    answer(
      t,
      link.tag,
      link,
      [await involved(t, link.tag, TASK, 'created')],
      [taskRow(t, TASK, { title: byAda, assignee_id: null, opened: [byDevice] })],
    );
    expect((await responsible(t)).task).toMatchObject({ personError: 'opener_unresolved' });
  });
});

describe('the person behind a principal', () => {
  it('resolves an agent account to its person and refuses devices and unknown principals', () => {
    const person = '0190f000-0000-7000-8000-0000000000c1';
    const agent = '0190f000-0000-7000-8000-0000000000c2';
    const device = '0190f000-0000-7000-8000-0000000000c3';
    const principals = new Map([
      [person, { kind: USER }],
      [agent, { kind: AGENT }],
      [device, { kind: DEVICE }],
    ]);
    const state = { principals, acting: (id: string) => (id === agent ? person : id) } as never;
    expect(personOf(state, agent)).toBe(agent);
    expect(personOf(state, person)).toBe(person);
    expect(personOf(state, device)).toBeNull();
    expect(personOf(state, '0190f000-0000-7000-8000-0000000000c4')).toBeNull();
    expect(personOf(state, 'x')).toBeNull();
    expect(resolved(state, agent, 'opener')).toEqual({ userId: person, rule: 'opener', via: agent });
    expect(resolved(state, person, 'assignee')).toEqual({ userId: person, rule: 'assignee', via: null });
  });
});
