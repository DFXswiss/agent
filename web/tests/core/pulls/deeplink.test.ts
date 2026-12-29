// The GitHub-shaped deep link of one pull request (PR-DEEP-LINK, `core/pulls/deeplink.ts`): the address's pull request
// by the rules of a pasted address, compared without case; the lookup over every organization of the user, independent
// of the selected one, through the one read per organization that names only the workgroups the user reads; a link
// counts only when its sealed body names exactly this repository and number (a link of another repository with the same
// number never shows), several links newest first, a merged link with its outcome, and every organization that cannot
// be searched named with its code while the others still answer.
import { describe, expect, it } from 'vitest';
import { prLinkBodyKey, prLinkKey, prLinkTag, sealPrLink } from '../../../src/core/crypto/context';
import type { Secret } from '../../../src/core/crypto/secret';
import { epochKey, WG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import type { PullRef } from '../../../src/core/pulls/address';
import { DEEP_LINK_ROUTE, deepLinkPath, deepLinkRef, findPull } from '../../../src/core/pulls/deeplink';
import { addKeys, blockOrg, ensureOrg, orgEntry, setLog } from '../../../src/core/store/slices/orgs';
import { idOf, World } from '../log/world';
import { taskWorld, type TaskWorld } from '../tasks/world';
import { sealedRow, wgKey } from './rows';

/** The example of the task: `https://github.com/DFXswiss/agent/pull/1526`. */
const EXAMPLE: PullRef = { repo: 'DFXswiss/agent', number: 1526 };
/** The same number in another repository of the same owner. */
const SIBLING: PullRef = { repo: 'DFXswiss/app', number: 1526 };
const TASK = '0190f000-0000-7000-8000-000000000001';
const OTHER = '0190f000-0000-7000-8000-000000000002';
const THIRD = '0190f000-0000-7000-8000-000000000003';
const SESSION = '0190f000-0000-7000-8000-0000000000a1';

interface Place {
  readonly wg: string;
  readonly org: string;
  readonly tag: string;
  readonly link: unknown;
  readonly involved?: unknown[];
}

/** What the hub's page says beside its places and tasks. */
const PAGE = { unread: [], total: 0, next_before: null, first_review_at: null, made: [], made_tasks: [] };

/** The hub's one read (`GET /v1/me/pr-involvement`) answering `places` among those asked, and `tasks`; every asked
 *  target is recorded. A place it answers that was not asked stays in the answer: the client must ignore it. */
function oneRead(t: TaskWorld, places: readonly Place[], tasks: unknown[] = []) {
  const asked: string[] = [];
  t.client.on('GET /v1/me/pr-involvement', (_body, target) => {
    asked.push(target);
    return {
      places: places.map((place) => ({
        wg_id: place.wg,
        org_id: place.org,
        epoch: 1,
        tag: place.tag,
        answer: { link: place.link, involved: place.involved ?? [], truncated: false, tasks: [] },
      })),
      tasks,
      ...PAGE,
    };
  });
  return asked;
}

/** The `at` values of a recorded target. */
const atOf = (target: string): string[] => new URLSearchParams(target.split('?')[1]).getAll('at');

/** The tag of `ref` under epoch 1 of `wg` with `key`. */
const tagOf = async (key: Secret, ref: PullRef) => prLinkTag(await prLinkKey(key), ref.repo, ref.number);

/** A second organization of the user with its own verified log and keys (the user is its founder). */
async function secondOrg(t: TaskWorld): Promise<World> {
  const world = new World(await idOf('second org'), await idOf('second default wg'));
  world.add(t.me);
  world.platform = t.world.platform;
  await world.batch(t.me, [
    { type: 'genesis', subject: t.me.id, pub: t.me.identity.public(), default_wg: world.defaultWg, private: false },
  ]);
  ensureOrg(t.store, world.org);
  setLog(t.store, world.org, world.log!);
  addKeys(t.store, world.org, world.held.get(t.me.id)!);
  return world;
}

/** A link row of `ref` in `wg` of `world`, sealed with its key of epoch 1 like a device seals it. */
async function rowIn(world: World, me: string, wg: string, task: string, ref: PullRef, extra = {}) {
  const key = world.held.get(me)!.get(epochKey(WG, wg, 1))!;
  const tag = await tagOf(key, ref);
  const sealed = await sealPrLink(await prLinkBodyKey(key), {
    wgId: wg,
    epoch: 1,
    tag,
    taskId: task,
    origin: `device:${SESSION}`,
    repo: ref.repo,
    number: ref.number,
  });
  return {
    epoch: 1,
    tag,
    sealed,
    task_id: task,
    session_id: SESSION,
    linked_by: null,
    created_at: '2026-12-01T10:00:00.000Z',
    outcome: null,
    outcome_at: null,
    ...extra,
  };
}

describe('the address of the deep link', () => {
  it('is the path of the address on GitHub', () => {
    expect(DEEP_LINK_ROUTE).toBe('/github/:owner/:repo/pull/:number');
    expect(deepLinkPath(EXAMPLE)).toBe('/github/DFXswiss/agent/pull/1526');
  });

  it('names the pull request of the exact example, keeping the spelling of the address', () => {
    expect(deepLinkRef({ owner: 'DFXswiss', repo: 'agent', number: '1526' })).toEqual(EXAMPLE);
    expect(deepLinkRef({ owner: 'dfxswiss', repo: 'AGENT', number: '1526' })).toEqual({
      repo: 'dfxswiss/AGENT',
      number: 1526,
    });
    expect(deepLinkRef({ owner: 'a-b', repo: 'x.y_z-1', number: '2147483647' })).toEqual({
      repo: 'a-b/x.y_z-1',
      number: 2147483647,
    });
  });

  it.each([
    ['no owner', { repo: 'agent', number: '1' }],
    ['no repository', { owner: 'DFXswiss', number: '1' }],
    ['no number', { owner: 'DFXswiss', repo: 'agent' }],
    ['a leading zero', { owner: 'DFXswiss', repo: 'agent', number: '01526' }],
    ['zero', { owner: 'DFXswiss', repo: 'agent', number: '0' }],
    ['a word', { owner: 'DFXswiss', repo: 'agent', number: 'abc' }],
    ['a number beyond the bound of a tag', { owner: 'DFXswiss', repo: 'agent', number: '2147483648' }],
    ['an owner GitHub does not allow', { owner: 'DFX_swiss', repo: 'agent', number: '1' }],
    ['an owner of more than 39 characters', { owner: 'a'.repeat(40), repo: 'agent', number: '1' }],
    ['the name "."', { owner: 'DFXswiss', repo: '.', number: '1' }],
    ['the name ".."', { owner: 'DFXswiss', repo: '..', number: '1' }],
    ['a name with a space', { owner: 'DFXswiss', repo: 'a b', number: '1' }],
  ])('is malformed with %s', (_name, params) => {
    expect(deepLinkRef(params)).toBeNull();
  });
});

describe('the lookup of the deep link (findPull)', () => {
  it('finds the exact example in the default workgroup by one read and names its responsible task', async () => {
    const t = await taskWorld();
    const link = await sealedRow(t, { task: TASK, ref: EXAMPLE });
    const asked = oneRead(t, [{ wg: t.wg, org: t.org, tag: link.tag, link }]);
    const found = await findPull(t.context, EXAMPLE, [t.org]);
    expect(asked).toHaveLength(1);
    expect(atOf(asked[0]!)).toEqual([`${t.wg}.1.${link.tag}`]);
    expect(found.hits).toHaveLength(1);
    expect(found.hits[0]).toMatchObject({ org: t.org, writer: true });
    expect(found.hits[0]!.link).toMatchObject({ wg: t.wg, taskId: TASK, pull: EXAMPLE, code: null, outcome: null });
    // the device's link is the responsible task (the hub sent no task row: its person is named as not read)
    expect(found.tasks).toHaveLength(1);
    expect(found.tasks[0]!.org).toBe(t.org);
    expect(found.tasks[0]!.responsible.task).toMatchObject({ taskId: TASK, wgId: t.wg, personError: 'task_unread' });
    expect(found).toMatchObject({ unverified: 0, locked: 0, unchecked: [] });
    // the log was verified already: nothing verified again
    expect(t.context.refreshLog).not.toHaveBeenCalled();
  });

  it('finds the same pull request for any spelling of owner and name', async () => {
    const t = await taskWorld();
    const link = await sealedRow(t, { task: TASK, ref: EXAMPLE });
    const asked = oneRead(t, [{ wg: t.wg, org: t.org, tag: link.tag, link }]);
    const found = await findPull(t.context, { repo: 'dfxswiss/AGENT', number: 1526 }, [t.org]);
    // the tag is computed from the lower-case repository: the same place is asked
    expect(atOf(asked[0]!)).toEqual([`${t.wg}.1.${link.tag}`]);
    expect(found.hits.map((hit) => hit.link.pull)).toEqual([EXAMPLE]);
  });

  it('never shows the pull request of the same number in another repository', async () => {
    const t = await taskWorld();
    const sibling = await sealedRow(t, { task: OTHER, ref: SIBLING });
    const tag = await tagOf(wgKey(t), EXAMPLE);
    // the tags of the two differ: the example's read names only its own
    expect(sibling.tag).not.toBe(tag);
    // a hub that answers the sibling's link under the example's tag: the body was sealed bound to the sibling's tag, so
    // the binding to the example's place refuses it (`openLink` gives a code); it is counted and never shown
    const asked = oneRead(t, [
      { wg: t.wg, org: t.org, tag, link: { ...sibling, tag } },
      // and a place the client did not ask for is ignored
      { wg: t.wg, org: t.org, tag: sibling.tag, link: sibling },
    ]);
    const found = await findPull(t.context, EXAMPLE, [t.org]);
    expect(atOf(asked[0]!)).toEqual([`${t.wg}.1.${tag}`]);
    expect(found.hits).toEqual([]);
    expect(found.tasks).toEqual([]);
    expect(found.unverified).toBe(1);
  });

  it('refuses a body sealed for the example place that names the other repository', async () => {
    const t = await taskWorld();
    const tag = await tagOf(wgKey(t), EXAMPLE);
    // sealed with the example's own place (workgroup, epoch, tag, task, origin) but naming `DFXswiss/app#1526`: the
    // AEAD opens, and the tag recomputed from the body is not the place's tag, so it does not verify
    const sealed = await sealPrLink(await prLinkBodyKey(wgKey(t)), {
      wgId: t.wg,
      epoch: 1,
      tag,
      taskId: OTHER,
      origin: `device:${SESSION}`,
      repo: SIBLING.repo,
      number: SIBLING.number,
    });
    const link = { ...(await sealedRow(t, { task: OTHER, ref: EXAMPLE })), sealed };
    oneRead(t, [{ wg: t.wg, org: t.org, tag, link }]);
    const found = await findPull(t.context, EXAMPLE, [t.org]);
    expect(found).toMatchObject({ hits: [], tasks: [], unverified: 1 });
  });

  it('names no workgroup the user does not read and shows nothing of it', async () => {
    const t = await taskWorld({ member: true });
    const secret = await idOf('secret wg');
    // a workgroup of the founder that the member does not read
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: secret, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    const adaKey = t.world.held.get(t.ada.id)!.get(epochKey(WG, secret, 1))!;
    const hidden = await rowIn(t.world, t.ada.id, secret, OTHER, EXAMPLE);
    // the hub answers the secret workgroup's link anyway: the client never asked for it
    const asked = oneRead(t, [{ wg: secret, org: t.org, tag: await tagOf(adaKey, EXAMPLE), link: hidden }]);
    const found = await findPull(t.context, EXAMPLE, [t.org]);
    expect(asked).toHaveLength(1);
    const at = atOf(asked[0]!);
    expect(at).toHaveLength(1);
    expect(at[0]!.startsWith(`${t.wg}.1.`)).toBe(true);
    expect(at.some((place) => place.startsWith(secret))).toBe(false);
    expect(found).toEqual({ hits: [], tasks: [], unverified: 0, locked: 0, unchecked: [] });
  });

  it('lists every link newest first over the workgroups and organizations, with a merged one as the hub keeps it', async () => {
    const t = await taskWorld();
    const one = await idOf('wg one');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    const second = await secondOrg(t);
    const here = await rowIn(t.world, t.me.id, t.wg, TASK, EXAMPLE, {
      created_at: '2026-12-01T10:00:00.000Z',
      outcome: 'merged',
      outcome_at: '2026-12-02T10:00:00.000Z',
    });
    const there = await rowIn(t.world, t.me.id, one, OTHER, EXAMPLE, { created_at: '2026-12-03T10:00:00.000Z' });
    const elsewhere = await rowIn(second, t.me.id, second.defaultWg, THIRD, EXAMPLE, {
      created_at: '2026-12-02T10:00:00.000Z',
    });
    const asked: string[] = [];
    t.client.on('GET /v1/me/pr-involvement', (_body, target) => {
      asked.push(target);
      const places = [
        { wg_id: t.wg, org_id: t.org, epoch: 1, tag: here.tag, answer: { link: here, involved: [], tasks: [] } },
        { wg_id: one, org_id: t.org, epoch: 1, tag: there.tag, answer: { link: there, involved: [], tasks: [] } },
        {
          wg_id: second.defaultWg,
          org_id: second.org,
          epoch: 1,
          tag: elsewhere.tag,
          answer: { link: elsewhere, involved: [], tasks: [] },
        },
      ];
      return { places, tasks: [{ task_id: OTHER }, { task_id: TASK }], ...PAGE };
    });
    // the second organization is found although the first one is the one the app shows
    const found = await findPull(t.context, EXAMPLE, [t.org, second.org]);
    // one read per organization, each naming only its own workgroups
    expect(asked).toHaveLength(2);
    expect(
      atOf(asked[0]!)
        .map((place) => place.split('.')[0])
        .sort(),
    ).toEqual([t.wg, one].sort());
    expect(atOf(asked[1]!).map((place) => place.split('.')[0])).toEqual([second.defaultWg]);
    expect(found.hits.map((hit) => [hit.org, hit.link.wg, hit.link.taskId])).toEqual([
      [t.org, one, OTHER],
      [second.org, second.defaultWg, THIRD],
      [t.org, t.wg, TASK],
    ]);
    expect(found.hits[2]!.link).toMatchObject({ outcome: 'merged', outcomeAt: '2026-12-02T10:00:00.000Z' });
    expect(found.tasks.map((item) => item.org)).toEqual([t.org, second.org]);
    // the first organization: the earliest device link leads, the other task follows
    expect(found.tasks[0]!.responsible.task!.taskId).toBe(TASK);
    expect(found.tasks[0]!.responsible.others.tasks.map((task) => task.taskId)).toEqual([OTHER]);
  });

  it('says that the user cannot write in a workgroup it only reads', async () => {
    const t = await taskWorld({ member: true });
    const one = await idOf('read only wg');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    await t.world.batch(t.ada, [{ type: 'grant', subject: t.me.id, wg: one, access: 'read' }]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    const link = await rowIn(t.world, t.me.id, one, TASK, EXAMPLE);
    oneRead(t, [{ wg: one, org: t.org, tag: link.tag, link }]);
    const found = await findPull(t.context, EXAMPLE, [t.org]);
    expect(found.hits.map((hit) => [hit.link.wg, hit.writer])).toEqual([[one, false]]);
  });

  it('counts a link without a body and one that does not open as unverified', async () => {
    const t = await taskWorld();
    const link = await sealedRow(t, { task: TASK, ref: EXAMPLE });
    oneRead(t, [{ wg: t.wg, org: t.org, tag: link.tag, link: { ...link, sealed: 'AAAA' } }]);
    expect(await findPull(t.context, EXAMPLE, [t.org])).toMatchObject({ hits: [], unverified: 1 });
    oneRead(t, [{ wg: t.wg, org: t.org, tag: link.tag, link: { ...link, sealed: null } }]);
    expect(await findPull(t.context, EXAMPLE, [t.org])).toMatchObject({ hits: [], unverified: 1 });
    // a link of another form is no link row: it is never shown, and it is counted as unverified (`responsibleOf`
    // counts every link of an answer that does not open as this pull request)
    oneRead(t, [{ wg: t.wg, org: t.org, tag: link.tag, link: { task_id: 'x' } }]);
    expect(await findPull(t.context, EXAMPLE, [t.org])).toMatchObject({ hits: [], unverified: 1 });
  });

  it('names a task that only worked on the pull request, without a link', async () => {
    const t = await taskWorld();
    const tag = await tagOf(wgKey(t), EXAMPLE);
    const sealed = await sealPrLink(await prLinkBodyKey(wgKey(t)), {
      wgId: t.wg,
      epoch: 1,
      tag,
      taskId: OTHER,
      origin: `device:${SESSION}`,
      repo: EXAMPLE.repo,
      number: EXAMPLE.number,
    });
    const row = { task_id: OTHER, session_id: SESSION, user_id: null, role: 'reviewed', sealed, at: '2026-12-01' };
    oneRead(t, [{ wg: t.wg, org: t.org, tag, link: null, involved: [row] }], [{ task_id: OTHER }]);
    const found = await findPull(t.context, EXAMPLE, [t.org]);
    expect(found.hits).toEqual([]);
    expect(found.tasks).toHaveLength(1);
    expect(found.tasks[0]!.responsible.task).toBeNull();
    expect(found.tasks[0]!.responsible.others.tasks.map((task) => task.taskId)).toEqual([OTHER]);
  });

  it('finds a link that stands under the oldest of 1,001 epochs alone', async () => {
    const t = await taskWorld();
    const epochs = Array.from({ length: 1000 }, (_, at) => [epochKey(WG, t.wg, at + 2), wgKey(t)] as const);
    addKeys(t.store, t.org, new Map(epochs));
    const link = await sealedRow(t, { task: TASK, ref: EXAMPLE });
    const none = { places: [], tasks: [], ...PAGE };
    t.client.on('POST /v1/me/pr-involvement', () => none);
    const asked = oneRead(t, [{ wg: t.wg, org: t.org, tag: link.tag, link }], [{ task_id: TASK }]);
    const found = await findPull(t.context, EXAMPLE, [t.org]);
    expect(asked.map(atOf)).toEqual([[`${t.wg}.1.${link.tag}`]]);
    expect(found.hits.map((hit) => hit.link.taskId)).toEqual([TASK]);
    expect(found.tasks[0]!.responsible.task?.taskId).toBe(TASK);
    // tasks are missing and none that was read verifies: the organization stays, for its part says so
    const broken = { ...link, sealed: 'AAAA' };
    oneRead(t, [{ wg: t.wg, org: t.org, tag: link.tag, link: broken }], [{ task_id: TASK }]);
    const crowd = Array.from({ length: 10 }, (_, at) => ({ task_id: `${OTHER.slice(0, -2)}1${at}` }));
    t.client.on('POST /v1/me/pr-involvement', () => ({ ...none, tasks: crowd, total: 10 }));
    const missed = await findPull(t.context, EXAMPLE, [t.org]);
    expect([missed.hits, missed.unverified]).toEqual([[], 1]);
    expect(missed.tasks.map(({ org, responsible }) => [org, responsible.others])).toEqual([
      [t.org, { tasks: [], total: null, next: null, truncated: true }],
    ]);
  });

  it('asks a hub without the one read workgroup by workgroup and names no responsible part', async () => {
    const t = await taskWorld();
    const link = await sealedRow(t, { task: TASK, ref: EXAMPLE });
    // the one read is answered 404 (unknown route of the double); the tag of the workgroup answers its link
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links/1/${link.tag}`, () => link);
    const found = await findPull(t.context, EXAMPLE, [t.org]);
    expect(found.hits.map((hit) => hit.link.taskId)).toEqual([TASK]);
    expect(found.tasks).toEqual([]);
    expect(found.unverified).toBe(0);
    // a link there that does not verify is counted
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links/1/${link.tag}`, () => ({ ...link, sealed: null }));
    expect(await findPull(t.context, EXAMPLE, [t.org])).toMatchObject({ hits: [], unverified: 1 });
  });

  it('counts a readable workgroup without a key as not searched', async () => {
    const t = await taskWorld();
    const one = await idOf('locked wg');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    // the log names the workgroup, but the browser holds no key of it yet
    setLog(t.store, t.org, t.world.log!);
    oneRead(t, []);
    const found = await findPull(t.context, EXAMPLE, [t.org]);
    expect(found.locked).toBe(1);
    expect(found.hits).toEqual([]);
  });

  it('verifies an organization first, and names one it cannot verify, a blocked one and a failed read', async () => {
    const t = await taskWorld();
    const link = await sealedRow(t, { task: TASK, ref: EXAMPLE });
    oneRead(t, [{ wg: t.wg, org: t.org, tag: link.tag, link }]);
    const unverified = await idOf('unverified org');
    const blocked = await idOf('blocked org');
    blockOrg(t.store, blocked, { code: 'log_fork', stored: null, served: null, lh: null });
    const found = await findPull(t.context, EXAMPLE, [unverified, blocked, t.org]);
    // the organization without a log was verified first and stayed unverified; the blocked one is not verified again
    expect(t.context.refreshLog).toHaveBeenCalledWith(unverified);
    expect(t.context.refreshLog).not.toHaveBeenCalledWith(blocked);
    expect(found.unchecked).toEqual([
      { org: unverified, code: 'log_unverified' },
      { org: blocked, code: 'log_fork' },
    ]);
    // and the others still answer
    expect(found.hits.map((hit) => hit.org)).toEqual([t.org]);
  });

  it('takes the log the verification brings', async () => {
    const t = await taskWorld();
    const link = await sealedRow(t, { task: TASK, ref: EXAMPLE });
    oneRead(t, [{ wg: t.wg, org: t.org, tag: link.tag, link }]);
    const log = orgEntry(t.store.getState().orgs, t.org).log!;
    const keys = t.world.held.get(t.me.id)!;
    // the browser has not verified the log yet: the job does it
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
    }));
    t.context.refreshLog.mockImplementationOnce(async () => {
      setLog(t.store, t.org, log);
      addKeys(t.store, t.org, keys);
      return true;
    });
    const found = await findPull(t.context, EXAMPLE, [t.org]);
    expect(t.context.refreshLog).toHaveBeenCalledWith(t.org);
    expect(found.hits).toHaveLength(1);
  });

  it('names an organization whose verification or read fails, and still answers the others', async () => {
    const t = await taskWorld();
    const second = await secondOrg(t);
    const link = await sealedRow(t, { task: TASK, ref: EXAMPLE });
    t.client.on('GET /v1/me/pr-involvement', (_body, target) => {
      if (target.includes(second.defaultWg)) throw new HubError('unavailable', 503);
      return {
        places: [{ wg_id: t.wg, org_id: t.org, epoch: 1, tag: link.tag, answer: { link } }],
        tasks: [],
        ...PAGE,
      };
    });
    const failing = await idOf('failing org');
    t.context.refreshLog.mockImplementationOnce(async () => {
      throw new HubError('unavailable', 503);
    });
    const found = await findPull(t.context, EXAMPLE, [failing, second.org, t.org]);
    expect(found.unchecked).toEqual([
      { org: failing, code: 'unavailable' },
      { org: second.org, code: 'unavailable' },
    ]);
    expect(found.hits.map((hit) => hit.org)).toEqual([t.org]);
  });

  it('reads nothing without an organization and without a signed-in user', async () => {
    const t = await taskWorld();
    expect(await findPull(t.context, EXAMPLE, [])).toEqual({
      hits: [],
      tasks: [],
      unverified: 0,
      locked: 0,
      unchecked: [],
    });
    t.store.update('me', (me) => ({ ...me, userId: null }));
    oneRead(t, []);
    expect(await findPull(t.context, EXAMPLE, [t.org])).toMatchObject({ hits: [], locked: 0, unchecked: [] });
    expect(t.client.of('GET /v1/me/pr-involvement')).toHaveLength(0);
  });
});
