// U-WEB-ui-subscriptions: the own subscriptions of both providers as "Manage subscriptions" lists them
// (`core/subscriptions/ownmanage.ts` over the one list): one shape, each row as soon as it is read, its need the hub's
// own word, and no state claimed that nobody checked.
import { describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { blockOrg } from '../../../src/core/store/slices/orgs';
import { loadOwnManaged, type OwnManaged, unreadCode } from '../../../src/core/subscriptions/ownmanage';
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
  throw new HubError('unavailable', 503);
};

type World = Awaited<ReturnType<typeof world>>;
/** The own login of the second provider as a row of the one list. */
const second = (hub: World['hub'], content: unknown = LOGIN, extra: Parameters<World['hub']['add']>[2] = {}) =>
  hub.add(SECOND, content, { kind: 'openai_subscription', primary: true, ...extra });

/** A read that keeps its parts. */
function parts(shown: OwnManaged | null = null) {
  const seen: OwnManaged[] = [];
  return { seen, reading: { shown, onPart: (part: OwnManaged) => void seen.push(part) } };
}
const states = (found: OwnManaged) => found.items.map((item) => [item.id, item.status]);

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
