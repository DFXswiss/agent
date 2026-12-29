// Who is responsible for a pull request (PR-LIST-OPEN, `core/pulls/responsible.ts`): one read of every readable
// workgroup's tags; the creating task first, else a device's link, else a person's link, the others below; the person
// is the assignee, else who opened the task (the first verified `task.meta` by a person or an agent account, an agent
// resolved to its person); never an unknown person; no linked task said so; a workgroup the user does not read is
// never named.
import { describe, expect, it } from 'vitest';
import { prLinkBodyKey, prLinkKey, prLinkTag, sealPrLink } from '../../../src/core/crypto/context';
import { newHeader, sealEvent } from '../../../src/core/crypto/event';
import { bodyJson } from '../../../src/core/encoding/json';
import { AGENT, DEVICE, epochKey, USER, WG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import { PLACES_MAX } from '../../../src/core/pulls/involvement';
import { lookupPull, personOf, readPull, resolved, responsibleOf } from '../../../src/core/pulls/responsible';
import { addKeys, orgEntry, setLog } from '../../../src/core/store/slices/orgs';
import { type Actor, idOf, TS } from '../log/world';
import { taskWorld, type TaskWorld } from '../tasks/world';
import { sealedRow, tookPart, wgKey } from './rows';

const REF = { repo: 'Org/App', number: 7 };
const TASK = '0190f000-0000-7000-8000-000000000001';
const OTHER = '0190f000-0000-7000-8000-000000000002';
const SESSION = '0190f000-0000-7000-8000-0000000000a1';
const AT = '2026-12-12T10:00:00.000Z';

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

async function involved(t: TaskWorld, tag: string, task: string, role: string) {
  const sealed = await sealPrLink(await prLinkBodyKey(wgKey(t)), {
    wgId: t.wg,
    epoch: 1,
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

/** The hub's one answer for the pull request; `link`/`rows` of its place, `tasks` the task rows. */
function answer(t: TaskWorld, tag: string, link: unknown, rows: unknown[], tasks: unknown[]) {
  const asked: string[] = [];
  t.client.on('GET /v1/me/pr-involvement', (_body, target) => {
    asked.push(target);
    return {
      places: [
        { wg_id: t.wg, org_id: t.org, epoch: 1, tag, answer: { link, involved: rows, truncated: false, tasks: [] } },
      ],
      tasks,
      unread: [],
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
    expect(found.others.map((task) => [task.taskId, task.title, task.person?.userId])).toEqual([
      [OTHER, null, t.ada.id],
    ]);
    expect(found.unverified).toBe(0);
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
      others: [],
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
    expect([pushed.linked, pushed.task, pushed.others.map((task) => task.taskId)]).toEqual([false, null, [OTHER]]);
    // a device's link without a creating row names its task; a person's link too
    answer(t, link.tag, link, [], [taskRow(t, TASK, { title: null, assignee_id: null, opened: [] })]);
    expect((await responsible(t)).task!.taskId).toBe(TASK);
    const person = await sealedRow(t, { task: TASK, ref: REF, linkedBy: t.ada.id });
    answer(t, link.tag, person, [], []);
    expect((await responsible(t)).task!.taskId).toBe(TASK);
    // a link of another pull request and a row that does not open are counted, never shown
    const wrong = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
    answer(
      t,
      link.tag,
      { ...wrong, tag: link.tag },
      [{ ...(await involved(t, link.tag, TASK, 'created')), sealed: 'AAAA' }],
      [],
    );
    expect(await responsible(t)).toEqual({
      linked: false,
      task: null,
      others: [],
      unverified: 2,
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
      others: [],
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
      ],
      tasks: [],
      unread: [],
    }));
    expect(await responsible(t)).toEqual({
      linked: false,
      task: null,
      others: [],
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
  it('reads every place in batches of the hub bound and finds a link beyond the first 200', async () => {
    const t = await taskWorld();
    // 201 held epochs of the workgroup: 201 places, the hub takes at most 200 per request
    const extra = new Map(
      Array.from({ length: PLACES_MAX }, (_, index) => [epochKey(WG, t.wg, index + 2), wgKey(t)] as const),
    );
    addKeys(t.store, t.org, extra);
    const tag = await prLinkTag(await prLinkKey(wgKey(t)), REF.repo, REF.number);
    // the link is under epoch 1, the 201st place (epochs are named newest first)
    const link = await sealedRow(t, { task: TASK, ref: REF });
    const asked: string[][] = [];
    t.client.on('GET /v1/me/pr-involvement', (_body, target) => {
      const named = new URLSearchParams(target.split('?')[1]).getAll('at');
      asked.push(named);
      const wanted = `${t.wg}.1.${tag}`;
      return {
        places: named.includes(wanted)
          ? [{ wg_id: t.wg, org_id: t.org, epoch: 1, tag, answer: { link, involved: [], truncated: false, tasks: [] } }]
          : [],
        tasks: [],
        unread: [],
      };
    });
    const found = await responsible(t);
    expect(asked.map((named) => named.length)).toEqual([PLACES_MAX, 1]);
    expect(new Set(asked.flat()).size).toBe(PLACES_MAX + 1);
    expect(asked[1]).toEqual([`${t.wg}.1.${tag}`]);
    expect(found.linked).toBe(true);
    expect(found.task?.taskId).toBe(TASK);
  });
});

describe('the lookup (lookupPull)', () => {
  it('reads who is responsible over every task and the first page of who worked on it', async () => {
    const t = await taskWorld();
    const link = await sealedRow(t, { task: TASK, ref: REF });
    const page = tookPart(t, [{ tag: link.tag, answer: { link, involved: [] } }], { total: 12, next_before: 'behind' });
    const limits: (string | null)[] = [];
    t.client.on('GET /v1/me/pr-involvement', (_body, target) => {
      limits.push(new URLSearchParams(target.split('?')[1]).get('limit'));
      return page;
    });
    const found = await lookupPull(t.context, t.org, t.wg, REF);
    expect(found.responsible?.task?.taskId).toBe(TASK);
    expect(found.involvement).toMatchObject({ total: 12, next: 'behind', tasks: [{ taskId: TASK }] });
    // the read that decides names no page, the list one of ten
    expect(new Set(limits)).toEqual(new Set([null, '10']));
    expect(limits).toHaveLength(2);
  });

  it('answers nobody responsible from a hub without the route, and passes another failure on', async () => {
    const t = await taskWorld();
    t.client.on('GET /v1/me/pr-involvement', () => {
      throw new HubError('not_found', 404);
    });
    const found = await lookupPull(t.context, t.org, t.wg, REF);
    expect(found.responsible).toBeNull();
    expect(found.involvement).toMatchObject({ tasks: [], older: true });
    t.client.on('GET /v1/me/pr-involvement', () => {
      throw new HubError('unavailable', 503);
    });
    await expect(responsible(t)).rejects.toMatchObject({ code: 'unavailable' });
    await expect(lookupPull(t.context, t.org, t.wg, REF)).rejects.toMatchObject({ code: 'unavailable' });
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
      tasks: [],
      unread: [],
    }));
    const found = await responsible(t);
    expect([found.task?.taskId, found.others.map((task) => task.taskId)]).toEqual([OTHER, [TASK]]);
  });
});

describe('the creating task', () => {
  it('leads before the task a person linked the pull request to, which follows', async () => {
    const t = await taskWorld();
    const personLink = await sealedRow(t, { task: OTHER, ref: REF, linkedBy: t.ada.id });
    answer(t, personLink.tag, personLink, [await involved(t, personLink.tag, TASK, 'adopted')], []);
    const found = await responsible(t);
    expect([found.task?.taskId, found.others.map((task) => task.taskId)]).toEqual([TASK, [OTHER]]);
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
