// U-WEB-ui-subscriptions: the own subscriptions of both providers as "Manage subscriptions" lists them
// (`core/subscriptions/ownmanage.ts` over the one list): one shape, each row as soon as it is read, its need the hub's
// own word, and no state claimed that nobody checked.
import { describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { blockOrg } from '../../../src/core/store/slices/orgs';
import { NEED_LOADING } from '../../../src/core/subscriptions/onelist';
import {
  keptNeeds,
  listedRows,
  listSubscriptions,
  loadSubscriptions,
  openSubscriptions,
  ownNeeds,
  shownEmail,
  type SubscriptionRow,
  unloaded,
  withNeeds,
} from '../../../src/core/subscriptions/subscriptions';
import { loadOwnManaged, type OwnManaged, type Reading, unreadCode } from '../../../src/core/subscriptions/ownmanage';
import { manageWorld, MINE, programBody, SEAT } from '../credentials/manage-hub';
import { A, B, body, ORG, reading, world } from '../credentials/sub-hub';
import { actor, TS } from '../log/world';
import { ownedEntry } from '../../ui/addresses-world';
import { SUMMARY } from './answer';

const LIST = 'GET /v1/me/subscriptions';
const RECORD = 'GET /v1/me/credentials/openai_subscription';
const SECOND = '0190f000-0000-7000-8000-0000000000f9';
const LOGIN = {
  token: 'own-program-token-not-real',
  refresh_token: 'own-program-refresh-not-real',
  kind: 'oauth_login',
  email: 'own@example.com',
};
const unavailable = () => {
  // an answer the page cannot use: a failure the read does not ask again, unlike a 503 (`ordered`)
  throw new HubError('unavailable', 200);
};

type World = Awaited<ReturnType<typeof world>>;
/** The own login of the second provider as a row of the one list. */
const second = (hub: World['hub'], content: unknown = LOGIN, extra: Parameters<World['hub']['add']>[2] = {}) =>
  hub.add(SECOND, content, { kind: 'openai_subscription', primary: true, ...extra });

/** A read that keeps its parts. */
function parts(shown: OwnManaged | null = null, live = () => true) {
  const seen: OwnManaged[] = [];
  const read: Reading<OwnManaged> = { shown, onPart: (part) => void seen.push(part), live };
  return { seen, reading: read };
}
const states = (found: OwnManaged) => found.items.map((item) => [item.id, item.status]);

const NEED = { cause: 'provider_refused', blocker: 'manual', since: TS };
type Manage = Awaited<ReturnType<typeof manageWorld>>;
/** The rows of "My subscriptions" once an older hub's figures are there, as `useSubscriptions` joins them. */
async function settledRows(context: Manage['t']['context']): Promise<SubscriptionRow[]> {
  const list = await listSubscriptions(context);
  return withNeeds(await openSubscriptions(context, list), await ownNeeds(context, list, () => true));
}

describe('what an own login needs, at a hub before the one list too', () => {
  /** A hub with one own login of a provider, and what both pages say of it: its status and the code beside it. */
  async function shown(id: string, older: boolean, ready: (w: Manage) => void) {
    const w = await manageWorld({ older });
    const program = id === MINE;
    await w.put(id, program ? programBody() : body(), { own: true, program, primary: program });
    ready(w);
    const [managed] = (await loadOwnManaged(w.t.context)).items;
    const [row] = await settledRows(w.t.context);
    return { w, managed: [managed!.status, managed!.code], row: [row!.status, row!.code], link: row!.byKind !== true };
  }

  it.each([
    [SEAT, false],
    [SEAT, true],
    [MINE, false],
    [MINE, true],
  ])('asks for the login the hub names of %s (older hub: %s)', async (id, older) => {
    const refused = await shown(id, older, (w) => void w.needs.set(id, NEED));
    expect(refused).toMatchObject({ managed: ['login_needed', null], row: ['login_needed', null] });
    const fine = await shown(id, older, () => undefined);
    expect(fine).toMatchObject({ managed: ['logged_in', null], row: ['logged_in', null] });
    // the limits of the second provider's own login have no route at an older hub
    expect(fine.link).toBe(id === SEAT || !older);
    // the figures are read for that one case alone
    expect(fine.w.t.client.of(SUMMARY).length > 0).toBe(id === MINE && older);
  });

  it('gives no verdict while an older hub does not say it, except on a login that holds no token', async () => {
    const silent = await shown(MINE, true, (w) => void w.t.client.on(SUMMARY, unavailable));
    expect(silent).toMatchObject({ managed: ['unchecked', null], row: ['measured', null] });
    const { w } = silent;
    await w.put(MINE, { relogin: 'logged_out' }, { own: true, program: true, primary: true });
    expect(states(await loadOwnManaged(w.t.context))).toEqual([[MINE, 'not_logged_in']]);
    expect((await settledRows(w.t.context)).map((row) => row.status)).toEqual(['not_logged_in']);
  });
});

describe('an older hub that says later, or never, what the own login of the second provider needs', () => {
  const LOGGED = programBody({ email: 'mine@example.com', name: 'Mine', note: 'a note' });
  /** An older hub with both own logins; `release` ends the time its figures take. */
  async function slowHub() {
    const w = await manageWorld({ older: true });
    await w.put(SEAT, body(), { own: true });
    await w.put(MINE, LOGGED, { own: true, program: true, primary: true });
    const figures = w.t.client.routes.get(SUMMARY)!;
    let ready = false;
    w.t.client.on(SUMMARY, (sent, target) => {
      const answer = figures(sent, target.replace(/\?order=.*/, ''));
      return ready ? answer : { order: { id: 'o1' } };
    });
    return { ...w, release: () => void (ready = true), hold: () => void (ready = false) };
  }

  it('shows the whole list at once, that login without a verdict, and its need when it arrives', async () => {
    const { t, needs, release } = await slowHub();
    needs.set(MINE, NEED);
    const { seen, reading: read } = parts();
    const loading = loadOwnManaged(t.context, read);
    await vi.waitFor(() => expect(seen.at(-1)?.whole).toBe(true));
    expect(states(seen.at(-1)!)).toEqual([
      [MINE, 'unchecked'],
      [SEAT, 'logged_in'],
    ]);
    const waits = { code: null, needCode: NEED_LOADING, name: 'Mine', note: 'a note', email: 'mine@example.com' };
    expect(seen.at(-1)!.items[0]).toMatchObject(waits);
    release();
    const found = await loading;
    expect(found).toMatchObject({ whole: true, failed: null });
    const { needCode: _waited, ...opened } = waits;
    expect(found.items[0]).toMatchObject({ ...opened, status: 'login_needed' });
    expect(found.items[0]).not.toHaveProperty('needCode');
  });

  it.each([
    { provider: 'first', id: SEAT },
    { provider: 'second', id: MINE },
  ])('keeps "login needed" of the $provider provider while the list is read again', async ({ id }) => {
    const { t, needs, put, release, hold, at } = await slowHub();
    needs.set(id, NEED);
    release();
    const shown = await loadOwnManaged(t.context);
    const of = (found: OwnManaged) => found.items.find((item) => item.id === id)!;
    expect(of(shown).status).toBe('login_needed');
    hold();
    const again = parts(shown);
    const loading = loadOwnManaged(t.context, again.reading);
    await vi.waitFor(() => expect(again.seen.at(-1)?.whole).toBe(true));
    expect(new Set(again.seen.map((part) => of(part).status))).toEqual(new Set(['login_needed']));
    // a further read before the figures are there keeps it as well
    let live = true;
    const third = parts(again.seen.at(-1)!, () => live);
    const left = loadOwnManaged(t.context, third.reading);
    await vi.waitFor(() => expect(third.seen.at(-1)?.whole).toBe(true));
    expect(of(third.seen.at(-1)!).status).toBe('login_needed');
    live = false;
    await left;
    // the new answer decides
    needs.delete(id);
    release();
    expect(of(await loading).status).toBe(id === MINE ? 'logged_in' : 'login_needed');
    expect(of(await loadOwnManaged(t.context, parts(shown).reading)).status).toBe('logged_in');
    // a new version of the record begins without the verdict of the old one
    hold();
    const content = id === MINE ? LOGGED : body();
    await put(id, content, { own: true, program: id === MINE, primary: id === MINE, ts: at(1000) });
    const newer = parts(shown);
    const last = loadOwnManaged(t.context, newer.reading);
    await vi.waitFor(() => expect(newer.seen.at(-1)?.whole).toBe(true));
    expect(of(newer.seen.at(-1)!).status).toBe(id === MINE ? 'unchecked' : 'logged_in');
    release();
    await last;
  });

  it('says of each row when the read that brought it was started, of a kept one the earlier read', async () => {
    const { t, release, hold } = await slowHub();
    const times = (found: OwnManaged) => found.items.map((item) => item.readAt);
    release();
    const shown = await loadOwnManaged(t.context, { ...parts().reading, readAt: 1 });
    expect(times(shown)).toEqual([1, 1]);
    hold();
    const { seen, reading: read } = parts(shown);
    const loading = loadOwnManaged(t.context, { ...read, readAt: 2 });
    await vi.waitFor(() => expect(seen.at(-1)?.whole).toBe(true));
    // every row of an earlier read says so until its record is read again
    for (const { items } of seen) for (const item of items) expect([1, 2]).toContain(item.readAt);
    expect(times(seen.at(-1)!)).toEqual([2, 2]);
    release();
    expect(times(await loading)).toEqual([2, 2]);
    // nobody asked for it
    for (const item of (await loadOwnManaged(t.context)).items) expect(item).not.toHaveProperty('readAt');
  });

  it('gives up the kept verdict when the new figures fail', async () => {
    const { t, needs, release } = await slowHub();
    needs.set(MINE, NEED);
    release();
    const shown = await loadOwnManaged(t.context);
    expect(shown.items.find((item) => item.id === MINE)?.status).toBe('login_needed');
    t.client.on(SUMMARY, unavailable);
    const found = await loadOwnManaged(t.context, parts(shown).reading);
    const mine = found.items.find((item) => item.id === MINE);
    expect(mine).toMatchObject({ status: 'unchecked', code: null, needCode: 'unavailable' });
  });

  it('stops asking for the figures once the page is left', async () => {
    const { t } = await slowHub();
    let live = true;
    const { seen, reading: read } = parts(null, () => live);
    const loading = loadOwnManaged(t.context, read);
    await vi.waitFor(() => expect(seen.at(-1)?.whole).toBe(true));
    live = false;
    await loading;
    const asks = t.client.of(SUMMARY).length;
    await new Promise((resolve) => setTimeout(resolve, 600));
    expect(t.client.of(SUMMARY)).toHaveLength(asks);
  });

  it('leaves out the verdict alone when the figures fail', async () => {
    const { t } = await slowHub();
    t.client.on(SUMMARY, unavailable);
    const found = await loadOwnManaged(t.context);
    expect(found).toMatchObject({ whole: true, failed: null });
    const opened = { name: 'Mine', note: 'a note', email: 'mine@example.com', code: null, needCode: 'unavailable' };
    expect(found.items[0]).toMatchObject({ ...opened, status: 'unchecked' });
    // it was read, so the page does not say that a subscription could not be loaded
    expect(unreadCode(found)).toBeNull();
    // a record that was not read is still named beside it
    const other = { ...found.items[1]!, status: 'unchecked' as const, code: 'rate_limited' };
    expect(unreadCode({ ...found, items: [found.items[0]!, other] })).toBe('rate_limited');
    const row = (await settledRows(t.context)).find((item) => item.key === MINE)!;
    expect(row).toMatchObject({ ...opened, status: 'measured', need: null });
    expect([unloaded(row), shownEmail(row)]).toEqual([false, 'mine@example.com']);
  });

  it('names the rows of "My subscriptions" without waiting, and keeps a known verdict over a new read', async () => {
    const { t, put, needs, at } = await slowHub();
    needs.set(MINE, NEED);
    const mine = (rows: readonly SubscriptionRow[]) => rows.find((row) => row.key === MINE)!;
    const list = await listSubscriptions(t.context);
    const rows = await openSubscriptions(t.context, list);
    expect(mine(rows)).toMatchObject({ status: 'measured', code: null, name: 'Mine', needCode: NEED_LOADING });
    // `loadSubscriptions` serves callers that name the rows only
    expect(mine(await loadSubscriptions(t.context))).toEqual(mine(rows));
    expect(t.client.of(SUMMARY)).toHaveLength(0);
    const need = { ...NEED, since: Date.parse(TS) };
    const known = withNeeds(rows, new Map([[MINE, need]]));
    expect(mine(known)).toMatchObject({ status: 'login_needed', need });
    expect(mine(known).needCode).toBeUndefined();
    // a new read of the same version keeps it until its own figures are there, which then decide
    const again = keptNeeds(rows, known);
    expect(mine(again)).toMatchObject({ status: 'login_needed', need, needCode: NEED_LOADING });
    expect(mine(withNeeds(again, new Map([[MINE, null]])))).toMatchObject({ status: 'logged_in', need: null });
    const failed = mine(withNeeds(again, new Map([[MINE, 'unavailable']])));
    expect(failed).toMatchObject({ status: 'measured', need: null, needCode: 'unavailable' });
    // rows that are not opened have none to keep, and give none
    expect(keptNeeds(rows, listedRows(list))).toEqual(rows);
    const waiting = listedRows(list);
    expect(mine(withNeeds(waiting, new Map([[MINE, null]]))).status).toBe('measured');
    // a new version of the record (a login meanwhile) begins without one
    await put(MINE, LOGGED, { own: true, program: true, primary: true, ts: at(1000) });
    const newer = await openSubscriptions(t.context, await listSubscriptions(t.context));
    expect(mine(keptNeeds(newer, known)).status).toBe('measured');
  });

  it('asks nothing more of a hub that serves the one list', async () => {
    const { t } = await world();
    const list = await listSubscriptions(t.context);
    expect((await ownNeeds(t.context, list, () => true)).size).toBe(0);
    expect(t.client.of(SUMMARY)).toHaveLength(0);
  });
});

describe('the own subscriptions of both providers in one list', () => {
  it('lists both with one shape, each with its provider, the ones with the most room first', async () => {
    const { t, hub } = await world();
    await hub.add(A, body({ name: 'Fuller' }), { reading: reading(80) });
    await hub.add(B, body({ name: 'Emptier' }), { reading: reading(10) });
    await second(hub, LOGIN, { reading: reading(40) });
    const { items, whole, failed } = await loadOwnManaged(t.context);
    expect({ whole, failed }).toEqual({ whole: true, failed: null });
    expect(items.map((item) => [item.id, item.provider])).toEqual([
      [B, 'claude'],
      [SECOND, 'openai'],
      [A, 'claude'],
    ]);
    expect(items[1]).toEqual({
      id: SECOND,
      provider: 'openai',
      primary: true,
      use: null,
      mailbox: null,
      name: null,
      note: null,
      email: 'own@example.com',
      status: 'logged_in',
      code: null,
      reading: {
        measuredAt: TS,
        deviceId: ORG,
        unreadable: false,
        weekPercent: 40,
        weekResetsAt: TS,
        windowPercent: null,
        windowResetsAt: null,
      },
      failure: null,
    });
    // no token leaves the module
    expect(JSON.stringify(items)).not.toContain('not-real');
    // one list, and nothing of the second provider from anywhere else
    expect(t.client.of(LIST)).toHaveLength(1);
    expect(t.client.of(RECORD)).toHaveLength(0);
    expect(t.client.of(SUMMARY)).toHaveLength(0);
  });

  it('lists no login the hub does not name, and asks for none', async () => {
    const { t, hub } = await world();
    await hub.add(A, body());
    expect(states(await loadOwnManaged(t.context))).toEqual([[A, 'logged_in']]);
    expect(t.client.of(RECORD)).toHaveLength(0);
  });

  it('fails as a whole only without an identity', async () => {
    const { t, hub } = await world();
    await second(hub);
    t.store.update('me', (me) => ({ ...me, identity: null }));
    await expect(loadOwnManaged(t.context)).rejects.toMatchObject({ code: 'unauthorized' });
  });

  it('keeps the rows it shows when the list cannot be read again', async () => {
    const { t, hub } = await world();
    await second(hub);
    await hub.add(A, body());
    const whole = await loadOwnManaged(t.context);
    expect(whole.items).toHaveLength(2);
    t.client.on(LIST, unavailable);
    const first = parts(whole);
    const broken = await loadOwnManaged(t.context, first.reading);
    expect(first.seen).toEqual([{ ...whole, whole: false }]);
    expect(broken).toEqual({ items: whole.items, whole: false, failed: 'unavailable' });
    // read again after the failure: it is over until the next answer
    const again = parts(broken);
    expect(await loadOwnManaged(t.context, again.reading)).toEqual(broken);
    expect(again.seen).toEqual([{ ...broken, failed: null }]);
  });

  it('names the failure when nothing can be read', async () => {
    const { t } = await world();
    t.client.on(LIST, unavailable);
    expect(await loadOwnManaged(t.context)).toEqual({ items: [], whole: false, failed: 'unavailable' });
  });

  it.each([
    { slow: SECOND, first: A },
    { slow: A, first: SECOND },
  ])('shows what is read while the record $slow is still to come', async ({ slow, first }) => {
    const { t, hub } = await world();
    await second(hub);
    await hub.add(A, body());
    let release = () => undefined as void;
    hub.heldGet.set(slow, new Promise<void>((resolve) => (release = resolve)));
    const { seen, reading: read } = parts();
    const loading = loadOwnManaged(t.context, read);
    await vi.waitFor(() => expect(seen).toHaveLength(1));
    expect(states(seen[0]!)).toEqual([[first, 'logged_in']]);
    expect(seen[0]).toMatchObject({ whole: false, failed: null });
    release();
    const found = await loading;
    expect(found.whole).toBe(true);
    expect(states(found)).toEqual([
      [A, 'logged_in'],
      [SECOND, 'logged_in'],
    ]);
  });

  it('keeps the state it shows while the login is read again', async () => {
    const { t, hub } = await world();
    await second(hub, LOGIN, { reading: reading(50, true) });
    const shown = await loadOwnManaged(t.context);
    expect(states(shown)).toEqual([[SECOND, 'login_needed']]);
    await second(hub);
    const { seen, reading: read } = parts(shown);
    expect(states(await loadOwnManaged(t.context, read))).toEqual([[SECOND, 'logged_in']]);
    expect(seen.flatMap(states).map(([, status]) => status)).toEqual(['login_needed', 'logged_in']);
  });

  it.each([
    { provider: 'claude', slow: A },
    { provider: 'openai', slow: SECOND },
  ])('is not whole while $provider is read again, and keeps every row', async ({ slow }) => {
    const { t, hub } = await world();
    await second(hub);
    await hub.add(A, body());
    const shown = await loadOwnManaged(t.context);
    expect(shown.whole).toBe(true);
    let release = () => undefined as void;
    hub.heldGet.set(slow, new Promise<void>((resolve) => (release = resolve)));
    const { seen, reading: read } = parts(shown);
    const loading = loadOwnManaged(t.context, read);
    // the other record is there
    await vi.waitFor(() => expect(seen.length).toBeGreaterThan(1));
    release();
    expect(await loading).toEqual(shown);
    expect(seen.map((part) => part.whole)).not.toContain(true);
    expect(seen.map(states)).toEqual(seen.map(() => states(shown)));
  });

  it.each([
    { provider: 'claude', broken: A, slow: SECOND },
    { provider: 'openai', broken: SECOND, slow: A },
  ])('names the failed read of $provider while another one hangs, until the next read', async ({ broken, slow }) => {
    const { t, hub } = await world();
    await second(hub);
    await hub.add(A, body());
    let release = () => undefined as void;
    hub.heldGet.set(slow, new Promise<void>((resolve) => (release = resolve)));
    hub.failGet.set(broken, new HubError('unavailable', 503));
    const { seen, reading: read } = parts();
    const loading = loadOwnManaged(t.context, read);
    await vi.waitFor(() => expect(unreadCode(seen.at(-1)!)).toBe('unavailable'));
    release();
    const found = await loading;
    expect(unreadCode(found)).toBe('unavailable');
    // the row stays while it is read again, its old failure does not
    const again = parts(found);
    const next = await loadOwnManaged(t.context, again.reading);
    expect(states(again.seen[0]!)).toEqual(states(found));
    expect(unreadCode(again.seen[0]!)).toBeNull();
    expect(unreadCode(next)).toBe('unavailable');
  });
});

describe('the first own subscriptions of the landing page', () => {
  const FIRST = '/v1/me/subscriptions?shared=brief&list=one&part=subscriptions&sort=attention&limit=10';
  const seat = (index: number) => `0190f000-0000-7000-8000-0000000008${String(index).padStart(2, '0')}`;
  const ONCE = { shown: null, onPart: () => undefined, live: () => true };

  it('are at most ten in the order of the hub, what waits for a person first, with the numbers of all', async () => {
    const { t, hub } = await world();
    for (let index = 0; index < 12; index += 1)
      await hub.add(seat(index), body(), { reading: reading(index, index === 3) });
    const { seen, reading: read } = parts();
    const found = await loadOwnManaged(t.context, read, true);
    expect(found.items.map((item) => item.id)).toEqual([3, 11, 10, 9, 8, 7, 6, 5, 4, 2].map(seat));
    expect(found).toMatchObject({ whole: true, failed: null, numbers: { total: 12, waiting: 1 } });
    // the numbers are the hub's, so they are there before every record is read
    expect(seen[0]).toMatchObject({ whole: false, numbers: { total: 12, waiting: 1 } });
    expect(t.client.of(LIST).map((call) => call.target)).toEqual([FIRST]);
  });

  it('are those of the whole list of a hub without pages of it, which counts no waiting ones', async () => {
    const w = await manageWorld({ older: true });
    for (let index = 0; index < 11; index += 1) await w.put(seat(index), body(), { own: true });
    w.needs.set(seat(4), { cause: 'token_refused', blocker: 'manual', since: TS });
    const found = await loadOwnManaged(w.t.context, ONCE, true);
    expect(found.items.map((item) => item.id)).toEqual([4, 0, 1, 2, 3, 5, 6, 7, 8, 9].map(seat));
    expect(found.numbers).toEqual({ total: 11, waiting: null, unlisted: null });
    expect(w.t.client.of(LIST)[0]!.target).toBe(FIRST);
  });

  it('keep the login whose need an older hub names later than the list, also behind ten others', async () => {
    const w = await manageWorld({ older: true });
    for (let index = 0; index < 11; index += 1) await w.put(seat(index), body(), { own: true });
    await w.put(MINE, programBody(), { own: true, program: true, primary: true });
    w.needs.set(MINE, { cause: 'token_refused', blocker: 'manual', since: TS });
    const found = await loadOwnManaged(w.t.context, ONCE, true);
    expect(found.items).toHaveLength(10);
    expect(states(found)[0]).toEqual([MINE, 'login_needed']);
    expect(found.numbers).toEqual({ total: 12, waiting: null, unlisted: null });
  });

  it('hold one with an open form that they no longer name, read again by its ID', async () => {
    const { t, hub } = await world();
    for (let index = 1; index <= 10; index += 1) await hub.add(seat(index), body({ name: `Seat ${index}` }));
    const shown = await loadOwnManaged(t.context, ONCE, true);
    await hub.add(seat(11), body());
    await hub.add(seat(1), body({ name: 'Anew' }));
    const open = (): ReadonlySet<string> => new Set([seat(1), seat(5)]);
    const read = async (forms = open) => {
      const { seen, reading: kept } = parts(shown);
      return { seen, found: await loadOwnManaged(t.context, { ...kept, readAt: 2 }, true, forms) };
    };
    const { seen, found } = await read();
    // also that one says when its read was started, else no write of it would ever be proved
    expect(found.items.map((item) => item.readAt)).toEqual(Array(11).fill(2));
    expect(found.items.map((item) => item.id)).toEqual([11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1].map(seat));
    expect(found.items.at(-1)).toMatchObject({ name: 'Anew', status: 'logged_in', reading: null });
    // it never goes away meanwhile, so its card and what was typed there stay
    expect(seen.every((part) => part.items.some((item) => item.id === seat(1)))).toBe(true);
    // without an open form there is none beside the ten
    expect((await read(() => new Set())).found.items).toHaveLength(10);
    // a form that opens while the records are read counts as well
    let late: ReadonlySet<string> = new Set();
    const opens = (done: () => void) => {
      late = open();
      done();
    };
    hub.heldGet.set(seat(9), { then: opens } as unknown as Promise<unknown>);
    expect((await read(() => late)).found.items.at(-1)).toMatchObject({ id: seat(1), name: 'Anew' });
    hub.heldGet.clear();
    // one that cannot be read is no verdict, one that is gone or belongs to somebody else now stands there no more
    hub.failGet.set(seat(1), new HubError('unavailable', 503));
    const failed = (await read()).found;
    expect(failed.items.at(-1)).toMatchObject({ id: seat(1), status: 'unchecked', code: 'unavailable', name: null });
    expect(unreadCode(failed)).toBe('unavailable');
    hub.failGet.clear();
    hub.rows.get(seat(1))!.owner = ORG;
    expect((await read()).found.items.map((item) => item.id)).not.toContain(seat(1));
  });

  it('say of one with an open form that its need is not known while more wait than they name', async () => {
    const { t, hub } = await world();
    for (let index = 1; index <= 10; index += 1) await hub.add(seat(index), body({ name: `Seat ${index}` }));
    const shown = await loadOwnManaged(t.context, ONCE, true);
    for (let index = 2; index <= 12; index += 1) await hub.add(seat(index), body(), { reading: reading(50, true) });
    const found = await loadOwnManaged(t.context, parts(shown).reading, true, () => new Set([seat(1)]));
    expect(found.numbers).toEqual({ total: 12, waiting: 11, unlisted: [] });
    expect(found.items.at(-1)).toMatchObject({ id: seat(1), status: 'unchecked', code: null, name: 'Seat 1' });
    expect(unreadCode(found)).toBeNull();
  });

  it('fail with the code of a hub that cannot answer, which is asked no second time', async () => {
    const { t } = await world();
    t.client.on(LIST, unavailable);
    const found = await loadOwnManaged(t.context, ONCE, true);
    expect(found).toEqual({ items: [], whole: false, failed: 'unavailable' });
    expect(t.client.of(LIST)).toHaveLength(1);
    t.client.on(LIST, () => ({ subscriptions: 'none', total: 3 }));
    expect(await loadOwnManaged(t.context, ONCE, true)).toMatchObject({ items: [], failed: 'unavailable' });
  });
});

describe('the state of the own login of the second provider', () => {
  it('is "not logged in" without a token', async () => {
    const { t, hub } = await world();
    await second(hub, { relogin: 'logged_out', name: 'Mine', note: 'a note', email: 'own@example.com' });
    expect((await loadOwnManaged(t.context)).items).toMatchObject([
      { status: 'not_logged_in', code: null, name: 'Mine', note: 'a note', email: 'own@example.com', reading: null },
    ]);
  });

  it.each([
    ['asks for a person', { cause: 'token_refused', blocker: 'manual', since: TS }, 'login_needed'],
    ['is renewed by the platform', { cause: 'token_expired', blocker: null, since: TS }, 'logged_in'],
    ['names nothing', null, 'logged_in'],
  ])('follows the need of the hub: one that %s', async (_name, need, status) => {
    const { t, hub } = await world();
    await second(hub);
    t.client.on(LIST, () => ({ subscriptions: hub.list().subscriptions.map((item) => ({ ...item, need })) }));
    expect((await loadOwnManaged(t.context)).items).toMatchObject([{ status, code: null, email: 'own@example.com' }]);
  });

  it('is named by the address the hub holds when its record names none, and is in no list without any', async () => {
    const { t, hub } = await world();
    await second(hub, { token: LOGIN.token, kind: LOGIN.kind });
    const serve = async (email: string | null) => {
      const entry = await ownedEntry(t.me.id, t.credKey, SECOND, email, { kind: 'openai_subscription' });
      t.client.on(LIST, () => ({ ...hub.list(), own_addresses: [entry] }));
    };
    await serve('stored@example.com');
    expect((await loadOwnManaged(t.context)).items).toMatchObject([
      { id: SECOND, status: 'logged_in', email: 'stored@example.com' },
    ]);
    await serve(null);
    expect(await loadOwnManaged(t.context)).toEqual({ items: [], whole: true, failed: null });
  });

  it('carries why its newest measurement failed', async () => {
    const { t, hub } = await world();
    await second(hub);
    const failure = { cause: 'provider_error', at: TS };
    t.client.on(LIST, () => ({ subscriptions: hub.list().subscriptions.map((item) => ({ ...item, failure })) }));
    expect((await loadOwnManaged(t.context)).items[0]!.failure).toEqual({
      cause: 'provider_error',
      at: Date.parse(TS),
    });
  });

  it.each([
    ['nothing', false],
    ['a login', true],
  ])(
    'is "not verifiable" for either provider when its record does not verify, also while the need names %s',
    async (_name, unreadable) => {
      const { t, hub } = await world();
      await hub.add(A, body({ name: 'Claimed' }), { owner: B, reading: reading(50, unreadable) });
      const login = { ...LOGIN, name: 'Mine', note: 'a note' };
      await second(hub, login, { owner: B, reading: reading(60, unreadable) });
      const claims = { status: 'unverifiable', code: 'header_invalid', name: null, note: null, email: null };
      expect((await loadOwnManaged(t.context)).items).toMatchObject([
        { ...claims, id: A },
        { ...claims, id: SECOND },
      ]);
    },
  );

  it('is "not checked yet", never "logged in", when its record cannot be read', async () => {
    const { t, hub } = await world();
    await second(hub);
    await hub.add(A, body());
    expect(unreadCode(await loadOwnManaged(t.context))).toBeNull();
    hub.failGet.set(SECOND, new HubError('unavailable', 503));
    const found = await loadOwnManaged(t.context);
    expect(found).toMatchObject({ whole: true, failed: null });
    expect(found.items).toMatchObject([
      { id: A, status: 'logged_in' },
      { id: SECOND, provider: 'openai', status: 'unchecked', code: 'unavailable', name: null, email: null },
    ]);
    // the page offers to read it again
    expect(unreadCode(found)).toBe('unavailable');
  });

  it('is "not verifiable" with the code of the record', async () => {
    const { t, hub } = await world();
    const broken = { id: SECOND, status: 'unverifiable', name: null, email: null, reading: null, primary: true };
    await second(hub, { token: 7 });
    expect((await loadOwnManaged(t.context)).items).toMatchObject([{ ...broken, code: 'params_invalid' }]);
    // a record without a header
    hub.rows.get(SECOND)!.record = 'junk';
    expect((await loadOwnManaged(t.context)).items).toMatchObject([{ ...broken, code: 'header_invalid' }]);
  });

  it('gives no verdict on an author the logs do not name while a log is missing', async () => {
    const { t, hub } = await world();
    await second(hub, LOGIN, { author: await actor('stranger') });
    expect((await loadOwnManaged(t.context)).items).toMatchObject([
      { status: 'unverifiable', code: 'author_not_writer' },
    ]);
    blockOrg(t.store, t.org, { code: 'log_fork', stored: null, served: null, lh: null });
    const found = await loadOwnManaged(t.context);
    expect(found.items).toMatchObject([{ status: 'unchecked', code: 'author_not_writer' }]);
    // it was read: a second read does not bring the log
    expect(unreadCode(found)).toBeNull();
  });
});
