// U-WEB-credentials (ADR-1892, ADR-1882 as amended on 2026-12-27): an active admin manages the organization's
// subscriptions of both providers in the browser. One request brings the one list and every record; each is opened here
// and listed like an own one; a second login of one account names the first one. The name, the note and the login of
// either provider's subscription change alike, an organization's under its key, with the mirror of a sealed use; a
// concurrent write is read again once. Every address and token is invented.
import { describe, expect, it } from 'vitest';
import { Secret } from '../../../src/core/crypto/secret';
import { formatTime } from '../../../src/core/encoding/time';
import { buildBatch } from '../../../src/core/log/rotation';
import { epochKey } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import { setIdentity } from '../../../src/core/store/slices/me';
import { setLog } from '../../../src/core/store/slices/orgs';
import {
  accountOf,
  loadOrgManaged,
  logoutManaged,
  PROGRAM_REVOKE_URL,
  refuseSameAccount,
  labelManaged,
  revokeUrl,
  sameAccount,
} from '../../../src/core/subscriptions/orgmanage';
import {
  isRefusal,
  moveBackRefusal,
  programLoginRefusal,
  refusalOf,
  REFUSALS,
} from '../../../src/core/subscriptions/refusals';
import {
  changeSubscription,
  removeSubscription,
  REVOKE_URL,
  setSubscriptionMailbox,
  setSubscriptionUse,
} from '../../../src/core/credentials/subscriptions';
import {
  fill,
  manageWorld,
  MINE,
  P1,
  P2,
  P3,
  pastedToken,
  programBody,
  PROGRAM_TOKEN,
  SEAT,
} from '../credentials/manage-hub';
import { A, B, body, TOKEN } from '../credentials/sub-hub';
import { actor, T0, TS } from '../log/world';
import { ownedEntry } from '../../ui/addresses-world';

/** A login of either provider as its device stores it (the first provider's record always says its address), and the
 *  place of the record: an organization has a primary one of the second provider only. */
const BOTH = [
  {
    provider: 'claude' as const,
    login: (extra: Record<string, unknown> = {}) => body({ email: null, ...extra }),
    place: {},
    first: {},
    out: { kind: 'setup_token' },
  },
  {
    provider: 'openai' as const,
    login: programBody,
    place: { program: true },
    first: { program: true, primary: true },
    out: { relogin: 'logged_out' },
  },
];

const list = (org: string) => `GET /v1/orgs/${org}/subscriptions`;

describe("the organization's subscriptions of both providers", () => {
  it('lists every one from one request of the one list, whatever its provider', async () => {
    const w = await manageWorld();
    await fill(w);
    const found = await loadOrgManaged(w.t.context, w.t.org);
    expect(w.t.client.of(list(w.t.org)).map((call) => call.target)).toEqual([
      `/v1/orgs/${w.t.org}/subscriptions?records=sealed&list=one`,
    ]);
    expect(found).toMatchObject({ org: w.t.org, rotationDue: false });
    expect(found.items.map((item) => [item.id, item.provider, item.primary, item.name, item.email])).toEqual([
      [P3, 'openai', false, null, 'First@example.com'],
      [P2, 'openai', false, 'Second', 'second@example.com'],
      [P1, 'openai', true, null, 'first@example.com'],
      [A, 'claude', false, 'Tessa', 'tessa@example.com'],
    ]);
    expect(found.items.map((item) => [item.status, item.note, item.use, item.mailbox])).toEqual([
      ['logged_in', null, null, null],
      ['login_needed', 'for reviews', null, null],
      ['logged_in', null, null, null],
      ['logged_in', null, null, null],
    ]);
    // two logins are of one account: both share one quota, which the later row says
    expect(found.items.map((item) => item.owned!.sameAs)).toEqual([null, null, 'First@example.com', null]);
    for (const secret of [PROGRAM_TOKEN, TOKEN]) expect(JSON.stringify(found)).not.toContain(secret);
  });

  it('says of each row when the read that brought it was started', async () => {
    const w = await manageWorld();
    await fill(w);
    const { items } = await loadOrgManaged(w.t.context, w.t.org, false, { shown: null, live: () => true, readAt: 3 });
    expect(items.map((item) => item.readAt)).toEqual([3, 3, 3, 3]);
  });

  it('lists the same from a hub before the one list, which is asked once more without it', async () => {
    const [now, older] = [await manageWorld(), await manageWorld({ older: true })];
    const listed = [];
    for (const w of [now, older]) {
      await fill(w);
      const found = await loadOrgManaged(w.t.context, w.t.org);
      // in the same order, so the same row is marked as the later login of one account
      listed.push(found.items.map(({ owned, ...item }) => ({ ...item, sameAs: owned!.sameAs })));
    }
    expect(listed[1]).toEqual(listed[0]);
    const path = `/v1/orgs/${older.t.org}/subscriptions?records=sealed`;
    expect(older.t.client.of(list(older.t.org)).map((call) => call.target)).toEqual([`${path}&list=one`, path]);
  });

  it('reads the first ones alone for the landing page, with the numbers of all', async () => {
    const [now, before] = [await manageWorld(), await manageWorld({ older: true })];
    const seat = (index: number) => `0190f000-0000-7000-8000-0000000008${String(index).padStart(2, '0')}`;
    for (const w of [now, before]) {
      for (let index = 0; index < 11; index += 1) await w.put(seat(index), body({ name: `Seat ${index}` }));
      // the oldest one, so no row of the first ten names it
      await w.put(P1.replace('00f1', '0001'), programBody(), { program: true, primary: true });
      w.needs.set(seat(2), { cause: 'token_refused', blocker: 'manual', since: '2026-12-01T00:00:00.000Z' });
    }
    const path = `/v1/orgs/${now.t.org}/subscriptions?records=sealed&list=one`;
    const found = await loadOrgManaged(now.t.context, now.t.org, true);
    expect(found.items.map((item) => item.id)).toEqual([2, 10, 9, 8, 7, 6, 5, 4, 3, 1].map(seat));
    expect(found).toMatchObject({ numbers: { total: 12, waiting: 1, unlisted: [] } });
    expect(now.t.client.of(list(now.t.org)).map((call) => call.target)).toEqual([`${path}&sort=attention&limit=10`]);
    // a hub without the pages refuses them: the list is not read whole to count and order it here
    await expect(loadOrgManaged(before.t.context, before.t.org, true)).rejects.toMatchObject({
      code: 'request_invalid',
    });
    expect(before.t.client.of(list(before.t.org))).toHaveLength(1);
  });

  it('holds one with an open form that the first ones no longer name, read again by its ID', async () => {
    const w = await manageWorld();
    const seat = (index: number) => `0190f000-0000-7000-8000-0000000008${String(index).padStart(2, '0')}`;
    for (let index = 1; index <= 10; index += 1) await w.put(seat(index), body({ name: `Seat ${index}` }));
    const shown = await loadOrgManaged(w.t.context, w.t.org, true);
    await w.put(seat(11), body());
    await w.put(seat(1), body({ name: 'Anew', email: 'anew@example.com' }));
    const read = (open: readonly string[]) =>
      loadOrgManaged(w.t.context, w.t.org, true, { shown, live: () => true, readAt: 2 }, () => new Set(open));
    const found = await read([seat(1), seat(5)]);
    // also that one says when its read was started, else no write of it would ever be proved
    expect(found.items.map((item) => item.readAt)).toEqual(Array(11).fill(2));
    expect(found.items.map((item) => item.id)).toEqual([11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1].map(seat));
    expect(found.items.at(-1)).toMatchObject({
      name: 'Anew',
      status: 'logged_in',
      owned: { org: w.t.org, sameAs: null },
    });
    expect((await read([])).items).toHaveLength(10);
    // moved to the user meanwhile: it is none of the organization's any more
    await w.put(seat(1), body(), { own: true });
    expect((await read([seat(1)])).items).toHaveLength(10);
  });

  it.each(BOTH)('names a login of one account, and compares none without an address ($provider)', async (which) => {
    const { provider, login, place, first } = which;
    const w = await manageWorld();
    await w.put(P1, login({ email: 'x@example.com' }), first);
    await w.put(P2, login({ name: 'Main', email: 'X@example.com' }), place);
    await w.put(P3, login(), place);
    // the same address at the other provider is another account
    await w.put(A, provider === 'claude' ? programBody({ email: 'x@example.com' }) : body({ email: 'x@example.com' }), {
      program: provider === 'claude',
    });
    const found = await loadOrgManaged(w.t.context, w.t.org);
    expect(found.items.map((item) => [item.id, item.email, item.owned!.sameAs])).toEqual([
      [P3, null, null],
      [P2, 'X@example.com', null],
      [P1, 'x@example.com', 'X@example.com (Main)'],
      [A, 'x@example.com', null],
    ]);
  });

  it('shows the stored address of one whose login names none, and why one has no reading', async () => {
    const w = await manageWorld();
    const { t } = w;
    await w.put(A, { ...body(), email: null });
    await w.put(B, body({ email: 'own@example.com' }));
    await w.put(P1, programBody(), { program: true, primary: true });
    await w.put(P2, programBody(), { program: true });
    const held = (id: string, email: string, version = 1) => ownedEntry(t.org, w.key, id, email, { version });
    w.stored.org = [
      await held(A, 'stored@example.com'),
      await held(B, 'other@example.com'),
      await held(P1, 'stored-gpt@example.com'),
      // of another version: the account a login may have replaced
      await held(P2, 'former@example.com', 2),
    ];
    w.failures.set(A, { cause: 'rate_limited', at: TS });
    w.failures.set(P1, { cause: 'no_device', at: TS });
    const { items } = await loadOrgManaged(t.context, t.org);
    expect(Object.fromEntries(items.map((item) => [item.id, [item.email, item.failure]]))).toEqual({
      [P1]: ['stored-gpt@example.com', { cause: 'no_device', at: Date.parse(TS) }],
      [P2]: [null, null],
      [A]: ['stored@example.com', { cause: 'rate_limited', at: Date.parse(TS) }],
      [B]: ['own@example.com', null],
    });
  });

  it('shows a logged-out one, the own mailbox, and a record that does not open with its code', async () => {
    const w = await manageWorld();
    const mailbox = {
      imap_host: 'imap.example.com',
      imap_port: 993,
      imap_user: 'box',
      imap_password: 'not-real',
      email: 'box@example.com',
    };
    await w.put(A, body({ name: 'Tessa', mailbox }));
    await w.put(B, { email: 'never@example.com', kind: 'oauth_login', name: 'Never' });
    const out = { relogin: 'logged_out', email: 'out@example.com', mailbox };
    await w.put(P1, out, { program: true, primary: true });
    await w.put(P2, programBody(), { program: true, key: Secret.random() });
    const found = await loadOrgManaged(w.t.context, w.t.org);
    expect(found.items.map((item) => [item.id, item.status, item.code, item.email, item.mailbox])).toEqual([
      [P2, 'unverifiable', 'decrypt_failed', null, null],
      [P1, 'not_logged_in', null, 'out@example.com', 'box@example.com'],
      [B, 'not_logged_in', null, 'never@example.com', null],
      [A, 'logged_in', null, 'team@example.com', 'box@example.com'],
    ]);
    expect(found.items[0]!.owned).toEqual({ org: w.t.org, sameAs: null });
  });

  it('gives no verdict on an unknown author while a log is missing', async () => {
    const w = await manageWorld();
    const { t } = w;
    // a platform device in the organization's log: its readers are judged only with the platform log
    const [dev1] = t.devices;
    const held = t.world.held.get(t.me.id)!;
    const built = await buildBatch({
      log: t.world.log!,
      author: { id: t.me.id, identity: t.me.identity },
      entries: [{ type: 'device_assign', device: dev1!.id, wg: t.wg, platform_seq: t.platform.seqs.get(dev1!.id)! }],
      keys: (scope, scopeId, epoch) => held.get(epochKey(scope, scopeId, epoch)) ?? null,
      platform: t.platform.state,
      ts: formatTime(T0),
    });
    setLog(t.store, t.org, built.log);
    await w.put(P1, programBody(), { program: true, primary: true, author: await actor('stranger') });
    const verdict = async () => {
      const [item] = (await loadOrgManaged(t.context, t.org)).items;
      return [item!.status, item!.code];
    };
    expect(await verdict()).toEqual(['unverifiable', 'author_not_writer']);
    t.store.update('orgs', (orgs) => ({ ...orgs, platform: null }));
    expect(await verdict()).toEqual(['unchecked', 'author_not_writer']);
  });

  it('skips a row whose record the answer does not carry, and refuses a malformed answer', async () => {
    const w = await manageWorld();
    await fill(w);
    const { record } = w.hub.rows.get(P1)!;
    const on = (answer: unknown) => w.t.client.on(list(w.t.org), () => answer);
    // a row without its record was removed meanwhile, an entry without an ID is none
    on({
      subscriptions: [{ id: A }, { id: 7 }, 'x', { id: P1, provider: 'openai', primary: true }],
      rotation_due: true,
      records: [{ id: P1, record }],
    });
    const found = await loadOrgManaged(w.t.context, w.t.org);
    expect([found.items.map((item) => [item.id, item.primary]), found.rotationDue]).toEqual([[[P1, true]], true]);
    // nothing to open: no key is read
    on({ subscriptions: [], rotation_due: true });
    const wraps = w.t.client.of('GET /v1/wraps').length;
    expect(await loadOrgManaged(w.t.context, w.t.org)).toMatchObject({ items: [] });
    expect(w.t.client.of('GET /v1/wraps')).toHaveLength(wraps);
    for (const wrong of [null, { subscriptions: 'x', rotation_due: true }, { subscriptions: [] }]) {
      on(wrong);
      await expect(loadOrgManaged(w.t.context, w.t.org)).rejects.toMatchObject({ code: 'unavailable' });
    }
  });
});

describe('two logins of one account', () => {
  it('are told by the address and no two different accounts', () => {
    const of = (email?: string, account?: string) =>
      accountOf(
        { ...(email !== undefined && { email }), ...(account !== undefined && { account_id: account }) },
        'openai',
      );
    expect(sameAccount(of('A@example.com', 'one'), of('a@example.com', 'one'))).toBe(true);
    expect(sameAccount(of('a@example.com'), of('a@example.com', 'one'))).toBe(true);
    expect(sameAccount(of('a@example.com', 'one'), of('a@example.com'))).toBe(true);
    expect(sameAccount(of('a@example.com', 'one'), of('a@example.com', 'two'))).toBe(false);
    // the members of a team share its account, each with a quota of their own
    expect(sameAccount(of('a@example.com', 'one'), of('b@example.com', 'one'))).toBe(false);
    expect(sameAccount(of(undefined, 'one'), of(undefined, 'one'))).toBe(false);
    // a login of the first provider names no account and its token no address: the stored address alone tells
    const first = { token: 't', email: 'Team@example.com', account_id: 'one' };
    expect(accountOf(first, 'claude')).toEqual({ email: 'team@example.com', account: null });
    // the record of a pasted token names no account: the token does; the record's own comes first
    const named = pastedToken('Team@example.com', 'two');
    for (const [login, account] of [
      [{ token: named }, 'two'],
      [{ token: named, account_id: 'one' }, 'one'],
      [{ token: pastedToken('team@example.com', '') }, null],
      [{ token: pastedToken('team@example.com', 7) }, null],
      [{ token: 'not-a-jwt', email: 'team@example.com' }, null],
    ] as const)
      expect(accountOf(login, 'openai')).toEqual({ email: 'team@example.com', account });
    expect(accountOf({ token: named, email: 'team@example.com' }, 'claude').account).toBeNull();
    for (const provider of ['claude', 'openai'] as const)
      for (const nothing of [null, {}, { email: null }])
        expect(accountOf(nothing, provider)).toEqual({ email: null, account: null });
  });
});

describe('changing a managed subscription', () => {
  it("changes the name, the note and the login of an organization's subscription of either provider", async () => {
    const w = await manageWorld();
    await fill(w);
    const owned = { org: w.t.org, sameAs: null };
    const second = { id: P2, owned };
    // both in one write
    await labelManaged(w.t.context, second, { name: ' Renamed ', note: '' });
    expect(await w.opened(P2)).toEqual(programBody({ name: 'Renamed', email: 'second@example.com' }));
    // a record that names no use leaves the hub's mirror, and stays the organization's under the same ID; the write says
    // that the login is the stored one
    expect(w.hub.puts.map((put) => [put.id, Object.keys(put.body).sort()])).toEqual([
      [P2, ['expected_sig', 'expected_version', 'record', 'same_login']],
    ]);
    expect(w.owner(P2)).toBe('org');
    // logged out: the owner's words and the address stay, nothing a device could use or renew
    await logoutManaged(w.t.context, second);
    expect(await w.opened(P2)).toEqual({ name: 'Renamed', email: 'second@example.com', relogin: 'logged_out' });
    expect(Object.keys(w.hub.puts.at(-1)!.body).sort()).toEqual([
      'expected_sig',
      'expected_version',
      'logout',
      'record',
    ]);
    // a sealed use is mirrored and stays with a logged-out record, of either program
    const use = { pool: false, orgs: [w.t.org] };
    await w.put(P3, programBody({ use, email: 'third@example.com' }), { program: true });
    await logoutManaged(w.t.context, { id: P3, owned });
    expect(await w.opened(P3)).toEqual({ relogin: 'logged_out', use, email: 'third@example.com' });
    await w.put(B, body({ use }));
    await labelManaged(w.t.context, { id: B, owned }, { name: 'Used' });
    expect(w.hub.puts.slice(-2).map((put) => [put.id, put.body.use])).toEqual([
      [P3, use],
      [B, use],
    ]);
    // the primary one is managed alike; one from before that names no address gets the stored one
    await w.put(P1, programBody(), { program: true, primary: true });
    const { version } = w.hub.rows.get(P1)!;
    w.stored.org = [await ownedEntry(w.t.org, w.key, P1, 'stored@example.com', { version })];
    await logoutManaged(w.t.context, { id: P1, owned });
    expect(await w.opened(P1)).toEqual({ relogin: 'logged_out', email: 'stored@example.com' });
    expect(w.hub.rows.get(P1)!.primary).toBe(true);
    // the first provider's
    await labelManaged(w.t.context, { id: A, owned }, { name: 'Tess' });
    await labelManaged(w.t.context, { id: A, owned }, { note: 'docs' });
    expect(await w.opened(A)).toMatchObject({ name: 'Tess', note: 'docs', token: TOKEN });
    await logoutManaged(w.t.context, { id: A, owned });
    expect(await w.opened(A)).not.toHaveProperty('token');
    expect(w.hub.puts.filter((put) => put.id === A).map((put) => [put.body.same_login, put.body.logout])).toEqual([
      [true, undefined],
      [true, undefined],
      [undefined, true],
    ]);
    expect(w.hub.puts.filter((put) => put.id === A && 'use' in put.body)).toEqual([]);
  });

  it.each([
    [SEAT, `/v1/subscriptions/${SEAT}`],
    [MINE, '/v1/me/credentials/openai_subscription'],
  ])('changes the own subscription %s and removes it', async (id, path) => {
    const w = await manageWorld();
    await fill(w);
    await labelManaged(w.t.context, { id }, { name: 'Mine' });
    await labelManaged(w.t.context, { id }, { note: 'by hand' });
    expect(await w.opened(id)).toMatchObject({ name: 'Mine', note: 'by hand' });
    await labelManaged(w.t.context, { id }, { note: '' });
    await logoutManaged(w.t.context, { id });
    const writes = w.t.client.calls
      .filter((call) => call.method === 'PUT')
      .map(({ target, body: sent }) => {
        const { same_login: same, address } = sent as Record<string, unknown>;
        return [target, same, address !== undefined];
      });
    // the first provider's writes go to `hub.handle`, which the client double does not record; the owner's words are no
    // new login and name no address; the logout is none of them and names it
    const said = [path, true, false];
    expect(writes).toEqual(id === SEAT ? [] : [said, said, said, [path, undefined, true]]);
    // the first name of the login of the own sessions seals its owner's permission for them
    const own = { pool: false, orgs: [w.t.me.id] };
    expect(await w.opened(id)).toEqual(
      id === SEAT
        ? { email: 'seat@example.com', kind: 'setup_token', name: 'Mine' }
        : { email: 'mine@example.com', relogin: 'logged_out', name: 'Mine', use: own },
    );
    expect(w.owner(id)).toBe('me');
    await removeSubscription(w.t.context, id, id === MINE);
    expect(w.hub.rows.has(id)).toBe(false);
    // one that is gone counts as removed, and no other login goes with it
    const others = w.hub.rows.size;
    await removeSubscription(w.t.context, id, true);
    expect(w.hub.rows.size).toBe(others);
  });

  it('neither changes nor removes the own login of the second provider at an older hub', async () => {
    const w = await manageWorld({ older: true });
    await fill(w);
    const { record } = w.hub.rows.get(MINE)!;
    // that hub compares no signature, so the write could replace a record created again under the same ID
    const outdated = { code: 'signature_hub_outdated' };
    await expect(labelManaged(w.t.context, { id: MINE }, { name: 'Mine' })).rejects.toMatchObject(outdated);
    await expect(logoutManaged(w.t.context, { id: MINE })).rejects.toMatchObject(outdated);
    const sent = w.t.client.of('PUT /v1/me/credentials/openai_subscription').map((call) => call.body as object);
    // each is asked for once more without its word (`same_login`, `logout`), and no write goes without the signature
    expect(sent.map((put) => ['same_login' in put, 'expected_sig' in put])).toEqual([
      [true, true],
      [false, true],
      [false, true],
      [false, true],
    ]);
    // it could remove another login than this one: refused, and nothing is removed
    await expect(removeSubscription(w.t.context, MINE, true)).rejects.toMatchObject({ code: 'removal_hub_outdated' });
    expect(w.hub.rows.get(MINE)!.record).toBe(record);
    // one that is gone there counts as removed, and no other login goes with it
    w.hub.rows.delete(MINE);
    const others = w.hub.rows.size;
    await removeSubscription(w.t.context, MINE, true);
    expect(w.hub.rows.size).toBe(others);
  });

  it("changes the use of a person's further one of either provider, sealed and mirrored alike", async () => {
    const w = await manageWorld();
    await fill(w);
    const further = '0190f000-0000-7000-8000-0000000000fb';
    await w.put(further, programBody({ email: 'further@example.com' }), { program: true, own: true });
    const nobody = { pool: false, orgs: [] };
    const use = { pool: false, orgs: [w.t.org] };
    for (const id of [SEAT, further]) {
      await setSubscriptionUse(w.t.context, id, nobody, use);
      expect((await w.opened(id)).use).toEqual(use);
      await setSubscriptionUse(w.t.context, id, use, null);
      expect((await w.opened(id)).use).toEqual(nobody);
    }
    expect(w.hub.puts.map((put) => [put.id, put.body.use])).toEqual([
      [SEAT, use],
      [SEAT, nobody],
      [further, use],
      [further, nobody],
    ]);
  });

  it("sets and removes the own mailbox of every one, and stores a use of a person's first one", async () => {
    const w = await manageWorld();
    await fill(w);
    const mailbox = {
      imap_host: 'imap.example.com',
      imap_port: 993,
      imap_user: 'box',
      imap_password: 'not-real',
      email: 'box@example.com',
    };
    for (const [id, org] of [
      [A, w.t.org],
      [P2, w.t.org],
      [MINE, undefined],
    ] as const) {
      const before = await w.opened(id);
      await setSubscriptionMailbox(w.t.context, id, mailbox, org);
      expect(await w.opened(id)).toEqual({ ...before, mailbox });
      await setSubscriptionMailbox(w.t.context, id, null, org);
      expect(await w.opened(id)).toEqual(before);
    }
    const writes = w.hub.puts.length;
    // it is a subscription like any other from then on (ADR-1882, amendment of 2026-12-28), beside the own sessions it
    // served before
    const use = setSubscriptionUse(w.t.context, MINE, { pool: false, orgs: [] }, { pool: true, orgs: [] });
    const both = { pool: true, orgs: [w.t.me.id] };
    await expect(use).resolves.toEqual(both);
    expect([(await w.opened(MINE)).use, w.hub.rows.get(MINE)!.primary]).toEqual([both, false]);
    expect(w.hub.puts).toHaveLength(writes + 1);
  });

  it('stores no record again whose address nobody can name', async () => {
    const w = await manageWorld();
    const owned = { org: w.t.org, sameAs: null };
    await w.put(P1, programBody(), { program: true, primary: true });
    await w.put(A, { ...body(), email: null });
    w.stored.org = [await ownedEntry(w.t.org, w.key, P1, null), await ownedEntry(w.t.org, w.key, A, null)];
    const required = { code: 'address_required' };
    for (const id of [P1, A])
      await expect(labelManaged(w.t.context, { id, owned }, { name: 'x' })).rejects.toMatchObject(required);
    expect(w.hub.puts).toEqual([]);
  });

  it('lists no subscription without an address, of neither provider', async () => {
    const w = await manageWorld();
    await w.put(P1, programBody(), { program: true, primary: true });
    await w.put(A, { ...body(), email: null });
    await w.put(B, body());
    const ids = async () => (await loadOrgManaged(w.t.context, w.t.org)).items.map((item) => item.id);
    w.stored.org = [await ownedEntry(w.t.org, w.key, P1, null), await ownedEntry(w.t.org, w.key, A, null)];
    expect(await ids()).toEqual([B]);
    // the hub holds one: listed, also when it does not open here
    w.stored.org = [
      await ownedEntry(w.t.org, w.key, P1, 'first@example.com'),
      await ownedEntry(w.t.org, w.key, A, 'tessa@example.com', { epoch: 9 }),
    ];
    const items = (await loadOrgManaged(w.t.context, w.t.org)).items;
    expect(items.map((item) => [item.id, item.email]).sort()).toEqual(
      [
        [P1, 'first@example.com'],
        [A, null],
        [B, 'team@example.com'],
      ].sort(),
    );
  });

  it('reads the record again once after a concurrent write', async () => {
    const w = await manageWorld();
    await fill(w);
    const change = () => changeSubscription(w.t.context, P2, (found) => void (found.note = 'again'), w.t.org);
    w.hub.failPut = [new HubError('version_conflict', 409)];
    await change();
    expect((await w.opened(P2)).note).toBe('again');
    w.hub.failPut = [new HubError('epoch_stale', 400), new HubError('version_conflict', 409)];
    await expect(change()).rejects.toMatchObject({ code: 'version_conflict' });
    w.hub.failPut = [new HubError('rights_denied', 403)];
    await expect(change()).rejects.toMatchObject({ code: 'rights_denied' });
  });

  it.each([
    ['claude', body, false, false],
    ['openai', programBody, true, false],
    ['openai', programBody, true, true],
  ] as const)('writes only over the record it opened (%s)', async (_provider, login, program, primary) => {
    const w = await manageWorld();
    const place = { program, own: true, primary };
    await w.put(P2, login({ email: 'one@example.com' }), place);
    // deleted and created again while the change was made: the same ID, the same version, another login
    w.hub.meanwhile = async () => {
      w.hub.rows.delete(P2);
      await w.put(P2, login({ email: 'two@example.com', name: 'Newer' }), place);
    };
    const byKind = 'PUT /v1/me/credentials/openai_subscription';
    if (primary) {
      const answer = w.t.client.request.bind(w.t.client);
      w.t.client.request = async (method: string, target: string, sent: { body?: unknown } = {}) => {
        const { meanwhile } = w.hub;
        if (`${method} ${target}` === byKind) {
          w.hub.meanwhile = null;
          await meanwhile?.();
        }
        return answer(method, target, sent);
      };
    }
    const change = () => changeSubscription(w.t.context, P2, (found) => void (found.note = 'again'));
    await expect(change()).rejects.toMatchObject({ code: 'subscription_replaced' });
    const newer = login({ email: 'two@example.com', name: 'Newer' });
    expect(await w.opened(P2)).toEqual(newer);
    // asked for anew, it changes the login that is there now
    await change();
    expect(await w.opened(P2)).toEqual({ ...newer, note: 'again' });
  });

  it('refuses a record that is gone, not the asked one or malformed, and without a session', async () => {
    const w = await manageWorld();
    await fill(w);
    const change = (id: string) => changeSubscription(w.t.context, id, () => undefined, w.t.org);
    await expect(change(B)).rejects.toMatchObject({ code: 'not_found' });
    w.hub.rows.set(P3, w.hub.rows.get(P2)!);
    await expect(change(P3)).rejects.toMatchObject({ code: 'header_invalid' });
    const handle = w.hub.handle;
    w.hub.handle = () => 'nothing' as never;
    await expect(change(P2)).rejects.toMatchObject({ code: 'header_invalid' });
    w.hub.handle = handle;
    setIdentity(w.t.store, null);
    await expect(change(P2)).rejects.toMatchObject({ code: 'unauthorized' });
    expect(w.hub.puts).toEqual([]);
  });

  it('names where a login ends at its provider', () => {
    expect([revokeUrl('claude'), revokeUrl('openai')]).toEqual([REVOKE_URL, PROGRAM_REVOKE_URL]);
  });
});

describe.each(BOTH)('a login that ended ($provider)', ({ provider, login, place, first, out }) => {
  const EARLIER = '2026-01-01T00:00:00.000Z';
  const STAYS = { listed: true, refused: null, notCompared: [] };
  const check = (w: Awaited<ReturnType<typeof manageWorld>>, id: string | null) =>
    refuseSameAccount(w.t.context, w.t.org, id, provider);
  const skipped = (id: string, code: string) => ({ id, provider, code });

  it('of an account the organization already has is taken back: a new record is removed', async () => {
    const w = await manageWorld();
    await w.put(P1, login({ email: 'one@example.com' }), { ...first, ts: EARLIER });
    await w.put(P2, login({ email: 'One@example.com', name: 'New' }), place);
    expect(await check(w, P2)).toEqual({ ...STAYS, refused: 'one@example.com' });
    expect([...w.hub.rows.keys()]).toEqual([P1]);
    // the one written before the other stays, also when its own login is checked again
    await w.put(P3, login({ email: 'one@example.com' }), place);
    expect(await check(w, P1)).toEqual(STAYS);
    expect(w.hub.rows.size).toBe(2);
  });

  it('of a record that existed is logged out and keeps its words, with the address of its last account', async () => {
    const w = await manageWorld();
    await w.put(P2, login({ email: 'one@example.com', name: 'Seat' }), { ...place, ts: EARLIER });
    await w.put(P1, login({ email: 'old@example.com', name: 'Main' }), first);
    await w.put(P1, login({ email: 'one@example.com', name: 'Main', note: 'reviews' }), first);
    // the primary one of the second provider is logged in without its ID
    const id = provider === 'openai' ? null : P1;
    expect(await check(w, id)).toEqual({ ...STAYS, refused: 'one@example.com (Seat)' });
    expect(await w.opened(P1)).toEqual({ name: 'Main', note: 'reviews', ...out, email: 'one@example.com' });
    // the list marks it as no second login of that account
    expect((await loadOrgManaged(w.t.context, w.t.org)).items.map((item) => item.owned!.sameAs)).toEqual([null, null]);
    // logged out it holds no login: nothing more to compare, also not with one that does not open
    await w.put(P3, login(), { ...place, key: Secret.random() });
    expect(await check(w, P1)).toEqual(STAYS);
  });

  it.each([
    ['a new record', 0],
    ['a record that existed', 1],
  ])('is compared again when another write reached %s after the comparison', async (_what, writes) => {
    const w = await manageWorld();
    await w.put(P1, login({ email: 'one@example.com' }), { ...first, ts: EARLIER });
    for (let write = 0; write <= writes; write += 1) await w.put(P2, login({ email: 'one@example.com' }), place);
    const other = { email: 'two@example.com', name: 'Newer' };
    w.hub.meanwhile = () => w.put(P2, login(other), place);
    // the login written since is of another account: it stays as it is
    expect(await check(w, P2)).toEqual(STAYS);
    expect(await w.opened(P2)).toEqual(login(other));
    // a new name since: the same login, which is taken back in its newest version, with that name
    await w.put(P2, login({ email: 'one@example.com' }), place);
    w.hub.meanwhile = () => w.put(P2, login({ email: 'one@example.com', name: 'Named' }), place);
    expect(await check(w, P2)).toEqual({ ...STAYS, refused: 'one@example.com' });
    expect(await w.opened(P2)).toEqual({ name: 'Named', ...out, email: 'one@example.com' });
    // gone since: nothing is left to compare
    await w.put(P2, login({ email: 'one@example.com' }), place);
    w.hub.meanwhile = async () => void w.hub.rows.delete(P2);
    expect(await check(w, P2)).toEqual(STAYS);
    // one that changes every time is left alone, and the check says so
    await w.put(P3, login({ email: 'one@example.com' }), place);
    const again = async () => {
      w.hub.meanwhile = again;
      await w.put(P3, login({ email: 'one@example.com' }), place);
    };
    w.hub.meanwhile = again;
    await expect(check(w, P3)).rejects.toMatchObject({ code: 'version_conflict' });
    expect(await w.opened(P3)).toEqual(login({ email: 'one@example.com' }));
  });

  it.each([
    ['a new record', 0],
    ['a record that existed', 1],
  ])('is compared again when the other login changed after the comparison: %s', async (_what, writes) => {
    const w = await manageWorld();
    const same = { email: 'one@example.com' };
    const again = async () => {
      await w.put(P1, login(same), { ...first, ts: EARLIER });
      w.hub.rows.delete(P2);
      for (let write = 0; write <= writes; write += 1) await w.put(P2, login(same), place);
    };
    /** Another login of the first record right before the hub decides: the state it compares alone tells. */
    const changed = async () => {
      const { version } = w.hub.rows.get(P1)!;
      w.hub.rows.delete(P1);
      for (let write = 1; write < version; write += 1) await w.put(P1, login(same), first);
      // deleted and created again: the same ID and the same version
      await w.put(P1, login({ email: 'two@example.com' }), { ...first, ts: EARLIER });
    };
    await again();
    w.hub.meanwhile = changed;
    expect(await check(w, P2)).toEqual(STAYS);
    expect(await w.opened(P2)).toEqual(login(same));
    // gone meanwhile: nothing is left it is a second login of
    await again();
    w.hub.meanwhile = async () => void w.hub.rows.delete(P1);
    expect(await check(w, P2)).toEqual(STAYS);
    expect(await w.opened(P2)).toEqual(login(same));
    // a hub that compares no other record: the browser reads it once more right before, and the way back goes on
    await again();
    w.hub.alone = true;
    expect(await check(w, P2)).toEqual({ ...STAYS, refused: 'one@example.com' });
    if (writes === 0) expect(w.hub.rows.has(P2)).toBe(false);
    else expect(await w.opened(P2)).toEqual({ ...out, email: 'one@example.com' });
  });

  it('is compared again when the other login moved away before the way back', async () => {
    const w = await manageWorld();
    await w.put(P1, login({ email: 'one@example.com' }), { ...first, ts: EARLIER });
    await w.put(P2, login({ email: 'one@example.com' }), place);
    const handle = w.hub.handle;
    w.hub.handle = (method, id, sent) => {
      if (method === 'GET') w.hub.rows.delete(P1);
      return handle(method, id, sent);
    };
    expect(await check(w, P2)).toEqual(STAYS);
    expect([...w.hub.rows.keys()]).toEqual([P2]);
  });

  it('of the same millisecond as another one stays only with the smaller ID, whichever is checked first', async () => {
    const [small, large] = [P1, P2].sort() as [string, string];
    for (const order of [
      [small, large],
      [large, small],
    ]) {
      const w = await manageWorld();
      for (const id of [large, small]) await w.put(id, login({ email: 'one@example.com' }), place);
      const refused = [];
      for (const id of order) if ((await check(w, id)).refused !== null) refused.push(id);
      expect([refused, [...w.hub.rows.keys()]]).toEqual([[large], [small]]);
    }
  });

  it('is logged out instead of removed at a hub that cannot remove one state alone; its refusals are passed on', async () => {
    const w = await manageWorld();
    w.hub.older = true;
    await w.put(P1, login({ email: 'one@example.com' }), { ...first, ts: EARLIER });
    await w.put(P2, login({ email: 'one@example.com' }), place);
    expect(await check(w, P2)).toEqual({ ...STAYS, refused: 'one@example.com' });
    expect(await w.opened(P2)).toEqual({ ...out, email: 'one@example.com' });
    // one that does not compare the signature either: nothing is taken back, and the check says so
    const before = await manageWorld({ older: true });
    await before.put(P1, login({ email: 'one@example.com' }), { ...first, ts: EARLIER });
    await before.put(P2, login({ email: 'one@example.com' }), place);
    await expect(check(before, P2)).rejects.toMatchObject({ code: 'signature_hub_outdated' });
    expect(await before.opened(P2)).toEqual(login({ email: 'one@example.com' }));
    const now = await manageWorld();
    await now.put(P1, login({ email: 'one@example.com' }), { ...first, ts: EARLIER });
    await now.put(P2, login({ email: 'one@example.com' }), place);
    now.hub.failDelete = new HubError('forbidden', 403);
    await expect(check(now, P2)).rejects.toMatchObject({ code: 'forbidden' });
  });

  it('stays when no other one is of its account, and names the ones that do not open', async () => {
    const w = await manageWorld();
    await w.put(P1, login({ email: 'one@example.com' }), { ...first, ts: EARLIER });
    await w.put(P2, login({ email: 'two@example.com' }), place);
    expect(await check(w, P2)).toEqual(STAYS);
    // this one is of the same account, which nobody can tell here
    await w.put(P3, login({ email: 'two@example.com' }), { ...place, key: Secret.random(), ts: EARLIER });
    expect(await check(w, P2)).toEqual({ ...STAYS, notCompared: [skipped(P3, 'decrypt_failed')] });
    expect(w.hub.rows.size).toBe(3);
  });

  it('without an address is a duplicate of none and is never refused', async () => {
    const w = await manageWorld();
    await w.put(P1, login({ email: 'one@example.com' }), { ...first, ts: EARLIER });
    await w.put(P2, login(), { ...place, ts: EARLIER });
    await w.put(P3, login(), place);
    const [one, two] = [skipped(P1, 'no_address'), skipped(P2, 'no_address')];
    expect(await check(w, P3)).toEqual({ ...STAYS, notCompared: [two, one] });
    expect(await check(w, P1)).toEqual({ ...STAYS, notCompared: [skipped(P3, 'no_address'), two] });
    expect(w.hub.rows.size).toBe(3);
  });

  it('is not checked while its own record does not open or the answer is malformed', async () => {
    const w = await manageWorld();
    await w.put(P2, login({ email: 'two@example.com' }), { ...place, key: Secret.random() });
    await expect(check(w, P2)).rejects.toMatchObject({ code: 'decrypt_failed' });
    // its own record is not in the list yet: nothing is compared, the caller asks again
    const later = { ...STAYS, listed: false };
    for (const id of [P1, null]) expect(await check(w, id)).toEqual(later);
    // one of the other provider is none of the compared ones
    const other = provider === 'claude' ? 'openai' : 'claude';
    expect(await refuseSameAccount(w.t.context, w.t.org, P2, other)).toEqual(later);
    expect(w.hub.rows.size).toBe(1);
    for (const answer of [null, { subscriptions: 'x' }]) {
      w.t.client.on(list(w.t.org), () => answer);
      await expect(check(w, P2)).rejects.toMatchObject({ code: 'unavailable' });
    }
  });
});

describe('the refusals with words of their own', () => {
  const code = (error: unknown) => (error as { code: string }).code;

  it('are read from the reason and the pointers of the answer', () => {
    const cases: [HubError, string][] = [
      [new HubError('size_exceeded', 413, { reason: 'first_program_full' }), 'first_program_full'],
      [new HubError('size_exceeded', 413, { reason: 'second_program_full' }), 'second_program_full'],
      [new HubError('size_exceeded', 413), 'size_exceeded'],
      [new HubError('conflict', 409, { reason: 'in_use' }), 'in_use'],
      [new HubError('conflict', 409, { reason: 'duplicate' }), 'transfer_pending'],
      [new HubError('conflict', 409, { reason: 'other' }), 'conflict'],
      // only the start of a move back has words for this one
      [new HubError('request_invalid', 400, { pointers: ['/subscriptions'] }), 'request_invalid'],
      [new HubError('request_invalid', 400, { pointers: ['/slot'] }), 'request_invalid'],
      [new HubError('request_invalid', 400, 'x'), 'request_invalid'],
      [
        new HubError('request_invalid', 400, { pointers: ['/address'], reason: 'address_required' }),
        'address_required',
      ],
      [new HubError('peer_outdated', 409), 'peer_outdated'],
    ];
    for (const [error, wanted] of cases) expect(code(refusalOf(error))).toBe(wanted);
    const other = new Error('x');
    expect(refusalOf(other)).toBe(other);
    expect(REFUSALS.every(isRefusal)).toBe(true);
    expect(isRefusal('conflict')).toBe(false);
  });

  it('add those of a login by the ID of its record', () => {
    expect(code(programLoginRefusal(new HubError('peer_outdated', 409)))).toBe('program_device_outdated');
    expect(code(programLoginRefusal(new HubError('request_invalid', 400, { pointers: ['/slot'] })))).toBe(
      'program_further_off',
    );
    expect(code(programLoginRefusal(new HubError('request_invalid', 400)))).toBe('request_invalid');
    expect(code(programLoginRefusal(new HubError('conflict', 409, { reason: 'in_use' })))).toBe('in_use');
    const pointed = new HubError('request_invalid', 400, { pointers: ['/subscriptions'] });
    expect(code(programLoginRefusal(pointed))).toBe('request_invalid');
  });

  it('add the one of a move back, which only the person who moved it may start', () => {
    const pointed = (pointer: string) => new HubError('request_invalid', 400, { pointers: [pointer] });
    expect(code(moveBackRefusal(pointed('/subscriptions')))).toBe('not_moved_by_you');
    expect(code(moveBackRefusal(pointed('/filter')))).toBe('request_invalid');
    expect(code(moveBackRefusal(new HubError('conflict', 409, { reason: 'in_use' })))).toBe('in_use');
  });
});
