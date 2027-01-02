// U-WEB-credentials (KOR-69, ADR-090, ADR-1882 as amended on 2026-12-27): subscriptions in the browser – the list with
// each record verified and opened (only label, note, address, status, use and the reading leave), the devices that can
// log one in, the login request of a further subscription, the owner's changes of a record of either program sealed
// again with the mirror of the use, and removal.
import { describe, expect, it, vi } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { formatTime } from '../../../src/core/encoding/time';
import { openRequest } from '../../../src/core/crypto/request';
import type { Sealed } from '../../../src/core/crypto/signed';
import {
  changeSubscription,
  fetchSubscription,
  isSubscriptionRecord,
  isUse,
  kindOfProvider,
  listedProvider,
  loadSubscriptions,
  loggedOut,
  loginDevices,
  logoutSubscription,
  MAX_ORGS,
  mirrorOfUse,
  newSubscriptionId,
  openSubscription,
  primaryLoginDevices,
  providerOfKind,
  readingOf,
  removeSubscription,
  labelSubscription,
  setSubscriptionMailbox,
  setSubscriptionUse,
  startSubscriptionLogin,
  subscriptionDevices,
} from '../../../src/core/credentials/subscriptions';
import { isLabel, validRequestBody } from '../../../src/core/requests/bodies';
import { HubError } from '../../../src/core/net/signedFetch';
import { blockOrg, logsIncomplete, type OrgsState, setLog } from '../../../src/core/store/slices/orgs';
import { openAddress } from '../../../src/core/crypto/subaddress';
import { memberKey, ownedEntry } from '../../ui/addresses-world';
import { actor, TS } from '../log/world';
import { sealed } from '../github/identity-hub';
import type { OrgAddress } from './address-rule';
import { programBody } from './manage-hub';
import { A, B, body, C, ORG, reading, TOKEN, world } from './sub-hub';

describe('bodies', () => {
  it('accepts the bodies of further subscriptions and their uses', () => {
    expect(isSubscriptionRecord(body({ name: 'Team', note: 'n', use: { pool: true, orgs: [ORG] } }))).toBe(true);
    expect(isSubscriptionRecord({ email: null, kind: 'setup_token' })).toBe(true);
    expect(isSubscriptionRecord({ ...body(), expires_at: TS, kind: 'login_token' })).toBe(true);
    const full = {
      ...body(),
      kind: 'oauth_login',
      expires_at: TS,
      login_ends_at: TS,
      refresh_token: 'refresh-token-of-a-test',
      scopes: ['user:inference', 'user:profile'],
      subscription_type: 'max',
      rate_limit_tier: 'default_claude_max_20x',
    };
    expect(isSubscriptionRecord(full)).toBe(true);
    expect(isSubscriptionRecord({ email: null, kind: 'oauth_login', relogin: 'renewal_refused' })).toBe(true);
    for (const bad of [
      { ...full, refresh_token: 'a b' },
      { ...full, refresh_token: 1 },
      { ...full, login_ends_at: 'soon' },
      { ...full, scopes: 'user:profile' },
      { ...full, scopes: Array.from({ length: 33 }, () => 'user:profile') },
      { ...full, scopes: ['User'] },
      { ...full, scopes: [1] },
      { ...full, subscription_type: 'a b' },
      { ...full, rate_limit_tier: 7 },
      { ...full, relogin: 'other' },
    ])
      expect(isSubscriptionRecord(bad)).toBe(false);
    for (const bad of [
      null,
      { email: null },
      { ...body(), extra: 1 },
      { ...body(), kind: 'x' },
      { ...body(), email: 'no' },
      { ...body(), token: 'a b' },
      { ...body(), expires_at: 1 },
      { ...body(), name: '' },
      { ...body(), note: 'n'.repeat(501) },
      { ...body(), use: { pool: true } },
    ])
      expect(isSubscriptionRecord(bad)).toBe(false);
    expect(isUse({ pool: false, orgs: [ORG, ORG] })).toBe(false);
    expect(isUse({ pool: false, orgs: ['x'] })).toBe(false);
    expect(isLabel('a\nb', 64)).toBe(false);
    expect(validRequestBody('claude.login', { mode: 'manual', subscription_id: A, name: 'N', note: 'x' }, false)).toBe(
      true,
    );
    // a login by link and code names the address of its account nowhere else (ADR-1892 section 6e)
    expect(validRequestBody('claude.login', { mode: 'manual', email: 'a@example.com' }, false)).toBe(true);
    expect(validRequestBody('claude.login', { mode: 'manual', email: 'a' }, false)).toBe(false);
    expect(validRequestBody('claude.login', { mode: 'automatic', email: 'a@example.com' }, false)).toBe(true);
    expect(validRequestBody('claude.login', { mode: 'manual', name: '' }, false)).toBe(false);
    expect(validRequestBody('claude.login', { mode: 'manual', note: '' }, false)).toBe(false);
  });

  it('reads the weekly and the five-hour window of a reading', () => {
    expect(readingOf(null)).toBeNull();
    expect(readingOf({ fetched_at: TS })).toBeNull();
    const found = readingOf({
      fetched_at: TS,
      device_id: ORG,
      windows: [{ window: 'five_hour', used_percent: 3, resets_at: null }],
    });
    expect(found).toEqual({
      measuredAt: TS,
      deviceId: ORG,
      unreadable: false,
      weekPercent: null,
      weekResetsAt: null,
      windowPercent: 3,
      windowResetsAt: null,
    });
    expect(readingOf({ fetched_at: TS, device_id: ORG, windows: 'x' })?.weekPercent).toBeNull();
  });
});

describe('the provider of a subscription', () => {
  it.each([
    { provider: 'claude' as const, kind: 'claude_subscription' as const },
    { provider: 'openai' as const, kind: 'openai_subscription' as const },
  ])('$provider is told by the kind of its records and as the hub names it', ({ provider, kind }) => {
    expect([providerOfKind(kind), kindOfProvider(provider), listedProvider(provider)]).toEqual([
      provider,
      kind,
      provider,
    ]);
  });

  it('is not known for any other one, and never the first one instead', () => {
    // only a hub from before the providers names none: it lists the first one's alone
    expect(listedProvider(undefined)).toBe('claude');
    for (const other of ['further', '', null, 1]) expect(listedProvider(other)).toBeNull();
    for (const other of ['further_subscription', 'kas', undefined, null]) expect(providerOfKind(other)).toBeNull();
  });
});

describe('loadSubscriptions', () => {
  it('opens every record, never returns the token and sorts by room', async () => {
    const { t, hub } = await world();
    await hub.add(A, body({ name: 'Team', note: 'reviews', use: { pool: false, orgs: [ORG] } }), {
      reading: reading(40),
    });
    await hub.add(B, body(), { primary: true, reading: reading(10) });
    await hub.add(C, { email: null, kind: 'setup_token', name: 'Out' });
    const unread = '0190f000-0000-7000-8000-0000000000c8';
    await hub.add(unread, body());
    const gone = '0190f000-0000-7000-8000-0000000000c9';
    const found = await loadSubscriptions(t.context);
    expect(found.map((item) => [item.id, item.status, item.name, item.use])).toEqual([
      [B, 'logged_in', null, null],
      [A, 'logged_in', 'Team', { pool: false, orgs: [ORG] }],
      [C, 'not_logged_in', 'Out', { pool: false, orgs: [] }],
      [unread, 'logged_in', null, { pool: false, orgs: [] }],
    ]);
    expect(found[1]!.note).toBe('reviews');
    expect(found[1]!.reading?.weekPercent).toBe(40);
    expect(JSON.stringify(found)).not.toContain(TOKEN);
    await hub.add(gone, body(), { reading: reading(null, true) });
    const listed = hub.rows.get(gone)!;
    const meta = { id: gone, owner_id: t.me.id, primary: false, version: 1, epoch: 1, reading: listed.reading };
    const need = (blocker: string | null) => ({ cause: 'unreadable', blocker, since: TS });
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [{ ...meta, need: need('manual') }] }));
    // never "not readable" (2026-12-01): the hub's need asks its owner for a login
    expect((await loadSubscriptions(t.context))[0]!.status).toBe('login_needed');
    // the status is the hub's need, never a guess from the reading (owner rule 2026-12-10): without a need, or with
    // one the platform takes care of itself (no blocker), nothing asks for a login
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [{ ...meta, need: null }] }));
    expect((await loadSubscriptions(t.context))[0]!.status).toBe('logged_in');
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [{ ...meta, need: need(null) }] }));
    expect((await loadSubscriptions(t.context))[0]!.status).toBe('logged_in');
    hub.rows.delete(gone);
    expect(await loadSubscriptions(t.context)).toEqual([]);
  });

  it('keeps records that do not open as unverifiable', async () => {
    const { t, hub } = await world();
    await hub.add(A, body(), { owner: '0190f000-0000-7000-8000-0000000000ee' });
    await hub.add(B, body({ use: { pool: true } }));
    await hub.add(C, body(), { author: await actor('stranger') });
    const stale = '0190f000-0000-7000-8000-0000000000c5';
    await hub.add(stale, body());
    hub.rows.get(stale)!.record = await sealed(t, { id: stale, kind: 'claude_subscription', body: body(), epoch: 9 });
    const wrongKey = '0190f000-0000-7000-8000-0000000000c4';
    await hub.add(wrongKey, body());
    const tampered = hub.rows.get(wrongKey)!.record as { ct: string };
    tampered.ct = (tampered.ct.startsWith('A') ? 'B' : 'A') + tampered.ct.slice(1);
    const codes = Object.fromEntries((await loadSubscriptions(t.context)).map((item) => [item.id, item.code]));
    expect(codes[A]).toBe('header_invalid');
    expect(codes[B]).toBe('params_invalid');
    expect(codes[C]).toBe('author_not_writer');
    expect(codes[wrongKey]).toBe('unverifiable');
    expect(codes[stale]).toBe('epoch_stale');
  });

  it('gives no verdict on an author the logs do not name while a log is missing', async () => {
    // ADR-082 section 9.14: with every log the record is "not verifiable"; with a log blocked it is not checked yet
    const { t, hub } = await world();
    await hub.add(C, body(), { author: await actor('stranger') });
    const entry = async () => (await loadSubscriptions(t.context)).find((item) => item.id === C)!;
    expect(await entry()).toMatchObject({ status: 'unverifiable', code: 'author_not_writer' });
    // an empty platform log is never stored: no gap while no log of the user's orgs has a platform device
    t.store.update('orgs', (orgs) => ({ ...orgs, platform: null }));
    expect(await entry()).toMatchObject({ status: 'unverifiable', code: 'author_not_writer' });
    blockOrg(t.store, t.org, { code: 'log_fork', stored: null, served: null, lh: null });
    expect(await entry()).toMatchObject({ status: 'unchecked', code: 'author_not_writer', name: null, use: null });
  });

  it('keeps the failure of one record to its row, and hands on every row as soon as it is read', async () => {
    const { t, hub } = await world();
    await hub.add(A, body({ name: 'First' }), { reading: reading(40) });
    await hub.add(B, body({ name: 'Second' }), { reading: reading(10) });
    await hub.add(C, body({ name: 'Third' }), { reading: reading(70) });
    hub.failGet.set(B, new HubError('unavailable', 503));
    const parts: string[][] = [];
    const names = (rows: readonly { id: string; name: string | null }[]) => rows.map((row) => row.name ?? row.id);
    const found = await loadSubscriptions(t.context, (rows) => parts.push(names(rows)));
    // one more row with each part, always in the order of the list
    const order = [B, 'First', 'Third'];
    expect(parts.map((part) => part.length)).toEqual([1, 2, 3]);
    for (const part of parts) expect(part).toEqual(order.filter((name) => part.includes(name)));
    expect(found[0]).toMatchObject({
      id: B,
      status: 'unchecked',
      code: 'unavailable',
      name: null,
      email: null,
      use: null,
      mailbox: null,
    });
    expect(found.slice(1).map((item) => item.status)).toEqual(['logged_in', 'logged_in']);
    // read again: the rows shown stay until their record is read, one no longer listed goes at once
    hub.failGet.clear();
    await hub.add(C, body({ name: 'Renamed' }), { reading: reading(70) });
    hub.rows.delete(A);
    parts.length = 0;
    await loadSubscriptions(t.context, (rows) => parts.push(names(rows)), found);
    expect(parts).toHaveLength(2);
    expect(parts[0]).toHaveLength(2);
    expect(parts[1]).toEqual(['Second', 'Renamed']);
  });

  it('shows the other rows while the read of one record hangs', async () => {
    const { t, hub } = await world();
    await hub.add(A, body({ name: 'First' }), { reading: reading(40) });
    await hub.add(B, body({ name: 'Second' }), { reading: reading(10) });
    // the hub lists C first: its answer is held
    await hub.add(C, body({ name: 'Third' }), { reading: reading(70) });
    let release = () => undefined as void;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    const send = t.client.request;
    t.client.request = (async (method: string, target: string, options?: never) => {
      if (target.endsWith(C)) await held;
      return send(method, target, options);
    }) as typeof send;
    let last: (string | null)[] = [];
    const read = loadSubscriptions(t.context, (rows) => {
      last = rows.map((row) => row.name);
    });
    await vi.waitFor(() => expect(last).toEqual(['Second', 'First']));
    release();
    expect((await read).map((row) => row.name)).toEqual(['Second', 'First', 'Third']);
  });

  it('needs the platform log only for a log with a platform device', () => {
    const log = (platformSeq: number | null) => ({ state: { principals: new Map([['d', { platformSeq }]]) } });
    const orgs = (found: unknown, platform: unknown): OrgsState =>
      ({
        byId: { o: { id: 'o', log: found, blocked: null, keys: new Map(), refusedWraps: new Map() } },
        platform,
      }) as unknown as OrgsState;
    expect(logsIncomplete(orgs(log(null), null), ['o'])).toBe(false);
    expect(logsIncomplete(orgs(log(3), null), ['o'])).toBe(true);
    expect(logsIncomplete(orgs(log(3), {}), ['o'])).toBe(false);
    expect(logsIncomplete(orgs(null, {}), ['o'])).toBe(true);
    expect(logsIncomplete(orgs(log(null), null), [])).toBe(false);
  });

  it('refuses a malformed list and an unknown user', async () => {
    const { t } = await world();
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [{ id: 1 }] }));
    await expect(loadSubscriptions(t.context)).rejects.toMatchObject({ code: 'unavailable' });
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [] }));
    t.store.update('me', (me) => ({ ...me, userId: null }));
    await expect(loadSubscriptions(t.context)).rejects.toMatchObject({ code: 'unauthorized' });
  });

  it('refuses an answer that is no record', async () => {
    const { t } = await world();
    await expect(openSubscription(t.context, A, null, [])).rejects.toMatchObject({ code: 'header_invalid' });
    const answer = { owner_id: t.me.id, record: 'x' };
    await expect(openSubscription(t.context, A, answer, [])).rejects.toMatchObject({ code: 'header_invalid' });
    t.store.update('me', (me) => ({ ...me, identity: null }));
    await expect(openSubscription(t.context, A, answer, [])).rejects.toMatchObject({ code: 'unauthorized' });
  });

  it('passes other errors of a read on', async () => {
    const { t, hub } = await world();
    hub.handle = () => {
      throw new HubError('forbidden', 403);
    };
    await expect(fetchSubscription(t.context, A)).rejects.toMatchObject({ code: 'forbidden' });
  });
});

describe('the login', () => {
  it.each([
    {
      program: 'claude' as const,
      older: ['subscriptions', 'subscriptions.addresses', 'subscriptions.parallel'],
      feature: 'subscriptions.own_words',
    },
    {
      program: 'openai' as const,
      older: ['login.program', 'subscriptions.addresses'],
      feature: 'login.program_options',
    },
  ])(
    'chooses for the primary login of $program the first online device that keeps its record',
    async ({ program, older, feature }) => {
      const { t } = await world();
      const others = [await actor('sub-second'), await actor('sub-third')];
      for (const other of others) await t.world.admitDevice(t.me, other, [t.wg]);
      setLog(t.store, t.org, t.world.log!);
      const [first, second, third] = [t.device.id, ...others.map(({ id }) => id)].sort() as [string, string, string];
      const row = (device: string, keeps: boolean, online = true) => ({
        device_id: device,
        kind: 'platform',
        org_id: t.org,
        wg_ids: [t.wg],
        online,
        last_seen_at: null,
        features: keeps ? [...older, feature] : older,
      });
      const found = async (...devices: object[]) => {
        t.client.on('GET /v1/me/devices', () => ({ devices }));
        const { devices: offered, preselected, cause } = await primaryLoginDevices(t.context, program);
        return [offered.map(({ device }) => device), preselected, cause];
      };
      expect(await found(row(first, true), row(second, true))).toEqual([[first, second], first, null]);
      expect(await found(row(first, false), row(second, true), row(third, true))).toEqual([
        [second, third],
        second,
        null,
      ]);
      // only an offline one keeps it: no device is online, and none is called outdated
      expect(await found(row(first, false), row(second, true, false))).toEqual([[second], null, null]);
      expect(await found(row(first, false), row(second, false))).toEqual([[], null, 'device_outdated']);
      const missing = { ...row(first, true), features: ['login.cli_missing', feature] };
      expect(await found(missing)).toEqual([[], null, 'login_cli_missing']);
    },
  );

  it('chooses an online device that announced subscriptions and sends the subscription', async () => {
    const { t } = await world();
    const item = (features: string[], online: boolean) => ({
      device_id: t.device.id,
      kind: 'platform',
      org_id: t.org,
      wg_ids: [t.wg],
      online,
      last_seen_at: null,
      features,
    });
    const { features: _none, ...bare } = item([], true);
    t.client.on('GET /v1/me/devices', () => ({ devices: [item([], true), bare] }));
    expect((await subscriptionDevices(t.context, 'claude')).preselected).toBeNull();
    // a runner that would store the login without its account's address (ADR-1892 section 6e)
    t.client.on('GET /v1/me/devices', () => ({ devices: [item(['subscriptions', 'login.program'], true)] }));
    const outdated = { devices: [], preselected: null, cause: 'device_outdated' };
    for (const program of ['claude', 'openai'] as const)
      expect(await loginDevices(t.context, program)).toMatchObject(outdated);
    const logins = ['subscriptions', 'subscriptions.addresses'];
    t.client.on('GET /v1/me/devices', () => ({ devices: [item(logins, false)] }));
    expect(await subscriptionDevices(t.context, 'claude')).toMatchObject({ preselected: null });
    t.client.on('GET /v1/me/devices', () => ({ devices: [item(logins, true)] }));
    expect((await subscriptionDevices(t.context, 'claude')).preselected).toBe(t.device.id);
    t.client.on('POST /v1/device-requests', (sent) => ({
      request_id: (sent as { envelope: { header: { id: string } } }).envelope.header.id,
      state: 'pending',
    }));
    const id = newSubscriptionId();
    await startSubscriptionLogin(t.context, t.device.id, {
      program: 'claude',
      subscriptionId: id,
      mode: 'manual',
      name: ' Team ',
      note: '',
    });
    await startSubscriptionLogin(t.context, t.device.id, {
      program: 'claude',
      subscriptionId: id,
      mode: 'automatic',
      email: 'a@example.com',
    });
    const bodies = [];
    for (const call of t.client.of('POST /v1/device-requests')) {
      const envelope = (call.body as { envelope: never }).envelope;
      const plain = await openRequest(t.device.identity.kem, envelope, b64uDecode(t.me.identity.public().sig));
      bodies.push(JSON.parse(fromUtf8(plain)));
    }
    expect(bodies).toEqual([
      { mode: 'manual', subscription_id: id, name: 'Team' },
      { mode: 'automatic', subscription_id: id, email: 'a@example.com' },
    ]);
  });
});

const NOBODY = { pool: false, orgs: [] };

/** A login of either program: its body, and what stays of it when it is logged out. */
const KINDS = [
  { kind: 'claude_subscription', login: body, out: { email: 'team@example.com', kind: 'setup_token' } },
  {
    kind: 'openai_subscription',
    login: (extra: Record<string, unknown>) => programBody({ email: 'team@example.com', ...extra }),
    out: { email: 'team@example.com', relogin: 'logged_out' },
  },
];

describe('changes', () => {
  const OTHER = '0190f000-0000-7000-8000-0000000000d2';
  const THIRD = '0190f000-0000-7000-8000-0000000000d3';
  const orgs = (...found: string[]) => ({ pool: false, orgs: found });
  /** `use` with the organization whose key this browser holds as `OTHER`: a new release needs it for the address. */
  const held = (use: { readonly pool: boolean; readonly orgs: readonly string[] }, org: string) => ({
    pool: use.pool,
    orgs: use.orgs.map((item) => (item === OTHER ? org : item)).sort(),
  });

  it.each([
    { what: 'a withdrawal elsewhere stays', seen: orgs(ORG), now: orgs(), wanted: orgs(ORG, OTHER), then: orgs(OTHER) },
    { what: 'a release elsewhere stays', seen: orgs(), now: orgs(ORG), wanted: orgs(OTHER), then: orgs(ORG, OTHER) },
    { what: 'both withdrew one', seen: orgs(ORG, OTHER), now: orgs(OTHER), wanted: orgs(OTHER), then: orgs(OTHER) },
    { what: 'both released the same', seen: orgs(), now: orgs(ORG), wanted: orgs(ORG), then: orgs(ORG) },
    {
      what: 'the pool and organizations are apart',
      seen: orgs(ORG),
      now: { pool: true, orgs: [ORG, THIRD] },
      wanted: orgs(),
      then: { pool: true, orgs: [THIRD] },
    },
    {
      what: 'the pool withdrawn',
      seen: { pool: true, orgs: [] },
      now: { pool: true, orgs: [ORG] },
      wanted: orgs(),
      then: orgs(ORG),
    },
    { what: '"only measure" after a withdrawal', seen: orgs(ORG, OTHER), now: orgs(ORG), wanted: null, then: orgs() },
  ])('writes only the changed choices of a use onto the current one: $what', async ({ seen, now, wanted, then }) => {
    const { t, hub } = await world();
    await hub.add(A, body({ use: held(now, t.org) }));
    const stored = held(then, t.org);
    expect(await setSubscriptionUse(t.context, A, held(seen, t.org), wanted && held(wanted, t.org))).toEqual(stored);
    expect((await hub.opened(A)).use ?? NOBODY).toEqual(stored);
    expect(hub.puts.at(-1)!.body.use).toEqual(stored);
  });

  it('keeps the own sessions of a use beside its organizations, and says when a write gives them', async () => {
    const { t, hub } = await world();
    const me = t.me.id;
    await hub.add(A, body({ use: orgs(ORG, me) }));
    // the user is no organization: no address is asked for it, and a write that carries the use says nothing new
    const both = held(orgs(ORG, OTHER, me), t.org);
    expect(await setSubscriptionUse(t.context, A, orgs(ORG, me), both)).toEqual(both);
    expect(hub.puts.at(-1)!.body).toMatchObject({ addresses: [{ org_id: t.org }] });
    expect(hub.puts.at(-1)!.body.use).toEqual(both);
    await labelSubscription(t.context, A, { name: 'Kept' });
    expect(hub.puts.at(-1)!.body.use).toEqual(both);
    expect(await setSubscriptionUse(t.context, A, both, null)).toEqual(NOBODY);
    expect(await setSubscriptionUse(t.context, A, NOBODY, orgs(me))).toEqual(orgs(me));
    expect(hub.puts.at(-1)!.body.use).toEqual({ ...orgs(me), own: true });
    expect(hub.puts.at(-1)!.body.addresses).toBeUndefined();
    // the mark of the write is no part of the sealed use
    expect((await hub.opened(A)).use).toEqual(orgs(me));
  });

  it('asks for the key of the organization alone when a write names the person again beside it', async () => {
    const { t, hub } = await world();
    const me = t.me.id;
    // the form opened with the own sessions, another device withdrew them, and the person chose them again
    await hub.add(A, body({ use: orgs(ORG) }));
    const both = held(orgs(ORG, OTHER, me), t.org);
    expect(await setSubscriptionUse(t.context, A, orgs(ORG), both)).toEqual(both);
    expect(hub.puts).toHaveLength(1);
    expect(hub.puts[0]!.body.use).toEqual({ ...both, own: true });
    expect(hub.puts[0]!.body.addresses).toMatchObject([{ org_id: t.org }]);
  });

  it.each([
    { what: 'an organization', now: orgs(ORG, OTHER) },
    { what: 'the pool', now: { pool: true, orgs: [ORG] } },
  ])('refuses "only measure" while $what is released that nobody saw', async ({ now }) => {
    const { t, hub } = await world();
    await hub.add(A, body({ use: now }));
    const save = setSubscriptionUse(t.context, A, orgs(ORG), null);
    await expect(save).rejects.toMatchObject({ code: 'use_changed', use: now });
    expect(hub.puts).toEqual([]);
  });

  it('reads the use again for the second try of a concurrent write', async () => {
    const { t, hub } = await world();
    await hub.add(A, body({ use: orgs(ORG) }));
    const before = hub.rows.get(A)!;
    await hub.add(A, body({ use: orgs(THIRD) }));
    const changed = hub.rows.get(A)!;
    hub.rows.set(A, before);
    // another device writes between the first read and the first write
    const handle = hub.handle.bind(hub);
    hub.handle = (method, id, sent) => {
      if (method !== 'PUT') return handle(method, id, sent);
      hub.handle = handle;
      hub.rows.set(A, changed);
      throw new HubError('version_conflict', 409);
    };
    const stored = held(orgs(OTHER, THIRD), t.org);
    expect(await setSubscriptionUse(t.context, A, orgs(ORG), held(orgs(ORG, OTHER), t.org))).toEqual(stored);
    expect((await hub.opened(A)).use).toEqual(stored);
  });

  it.each(
    KINDS.flatMap(({ kind, login }) => [
      { kind, login, when: 'at the first read', conflict: false },
      { kind, login, when: 'in the second try after a conflict', conflict: true },
    ]),
  )('refuses a use that another device filled up meanwhile, $when ($kind)', async ({ kind, login, conflict }) => {
    const { t, hub } = await world();
    const id = (n: number) => `0190f000-0000-7000-8000-${n.toString(16).padStart(12, '0')}`;
    const seen = Array.from({ length: MAX_ORGS - 1 }, (_, n) => id(n + 1));
    // each of the two devices adds the last organization there is room for, another one each; this browser holds the
    // member key of its one, so its first write is sent
    const theirs = [...seen, id(MAX_ORGS)];
    const mine = [...seen, t.org];
    await hub.add(A, login({ use: orgs(...seen) }), { kind });
    const before = hub.rows.get(A)!;
    await hub.add(A, login({ use: orgs(...theirs) }), { kind });
    const fresh = hub.rows.get(A)!;
    let refused = 0;
    if (conflict) {
      hub.rows.set(A, before);
      const handle = hub.handle.bind(hub);
      hub.handle = (method, record, sent) => {
        if (method !== 'PUT' || refused > 0) return handle(method, record, sent);
        refused += 1;
        hub.rows.set(A, fresh);
        throw new HubError('version_conflict', 409);
      };
    }
    const save = setSubscriptionUse(t.context, A, orgs(...seen), orgs(...mine));
    await expect(save).rejects.toMatchObject({ code: 'invalid_argument' });
    expect(refused).toBe(conflict ? 1 : 0);
    expect(hub.puts).toEqual([]);
    expect(hub.rows.get(A)).toBe(fresh);
    expect((await hub.opened(A)).use).toEqual(orgs(...theirs));
  });

  it.each(KINDS)('of a $kind reach no login that replaced the one they read', async ({ kind, login }) => {
    const { t, hub } = await world();
    const pool = { pool: true, orgs: [] };
    const changes = [
      () => labelSubscription(t.context, A, { name: 'New' }),
      () => labelSubscription(t.context, A, { note: 'New' }),
      () => setSubscriptionUse(t.context, A, NOBODY, pool),
      () => setSubscriptionMailbox(t.context, A, null),
      () => logoutSubscription(t.context, A),
    ];
    /** Creates the record anew and writes it until it has `version`. */
    const create = async (version: number, extra: Record<string, unknown>) => {
      hub.rows.delete(A);
      for (let write = 0; write < version; write += 1) await hub.add(A, login(extra), { kind });
    };
    for (const change of changes)
      for (const [version, email] of [
        [2, 'team@example.com'],
        [1, 'team@example.com'],
        [3, 'other@example.com'],
      ] as const) {
        await create(2, {});
        const sent = hub.puts.length;
        hub.meanwhile = () => create(version, { email, name: 'Newer' });
        hub.failPut = [new HubError('version_conflict', 409)];
        await expect(change()).rejects.toMatchObject({ code: 'subscription_replaced' });
        expect(hub.puts).toHaveLength(sent + 1);
        expect(await hub.opened(A)).toEqual(login({ email, name: 'Newer' }));
      }
    // a later version of the same account is the same login, renewed or renamed meanwhile
    await create(2, {});
    hub.meanwhile = () => create(3, { email: 'Team@example.com', name: 'Newer' });
    hub.failPut = [new HubError('version_conflict', 409)];
    await labelSubscription(t.context, A, { note: 'New' });
    expect(await hub.opened(A)).toEqual(login({ email: 'Team@example.com', name: 'Newer', note: 'New' }));
  });

  it.each(KINDS)('of a $kind are sealed again under its kind with the mirror of its use', async (one) => {
    const { t, hub } = await world();
    const { kind } = one;
    await hub.add(A, one.login({ name: 'Old', note: 'n' }), { kind });
    await labelSubscription(t.context, A, { name: ' New ' });
    expect((await hub.opened(A)).name).toBe('New');
    expect(hub.puts.at(-1)!.body).toMatchObject({ expected_version: 1, use: { pool: false, orgs: [] } });
    await labelSubscription(t.context, A, { note: 'for reviews' });
    expect((await hub.opened(A)).note).toBe('for reviews');
    await labelSubscription(t.context, A, { note: ' ' });
    expect('note' in (await hub.opened(A))).toBe(false);
    // the account stays, and with it the stored addresses: a write that named it anew would end them
    expect(hub.puts.every((put) => put.body.address === undefined && put.body.addresses === undefined)).toBe(true);
    const shared = { pool: false, orgs: [t.org] };
    expect(await setSubscriptionUse(t.context, A, NOBODY, { pool: false, orgs: [t.org, t.org] })).toEqual(shared);
    expect((await hub.opened(A)).use).toEqual(shared);
    expect(hub.puts.at(-1)!.body.use).toEqual(shared);
    const pool = { pool: true, orgs: [] };
    expect(await setSubscriptionUse(t.context, A, shared, pool)).toEqual(pool);
    expect((await hub.opened(A)).use).toEqual(pool);
    expect(await setSubscriptionUse(t.context, A, pool, null)).toEqual(NOBODY);
    expect((await hub.opened(A)).use).toEqual(NOBODY);
    // logged out it keeps what its owner set: the name and whom it serves
    const use = { pool: false, orgs: [t.org] };
    await setSubscriptionUse(t.context, A, NOBODY, use);
    expect(hub.puts.some(({ body: sent }) => 'logout' in sent)).toBe(false);
    await logoutSubscription(t.context, A);
    expect(await hub.opened(A)).toEqual({ ...one.out, name: 'New', use });
    // the hub, which cannot open the record, is told that the login ended
    expect(hub.puts.at(-1)!.body).toMatchObject({ use, logout: true });
    expect(hub.puts.at(-1)!.body).not.toHaveProperty('same_login');
    const kinds = hub.puts.map((put) => (put.body.record as Sealed).header as Record<string, unknown>);
    expect(new Set(kinds.map((header) => header.kind))).toEqual(new Set([kind]));
  });

  it.each(KINDS)('of the login of a $kind itself are no word of its owner, and no logout', async ({ kind, login }) => {
    const { t, hub } = await world();
    await hub.add(A, login({ name: 'Old' }), { kind });
    await changeSubscription(t.context, A, (found) => void (found.token = 'another-token-not-real'));
    expect(await hub.opened(A)).toEqual(login({ name: 'Old', token: 'another-token-not-real' }));
    // the hub takes a write that says neither for a new login
    const sent = hub.puts.at(-1)!.body;
    expect(['same_login', 'logout'].filter((said) => said in sent)).toEqual([]);
  });

  it('of a logout invent no address for a login of the second provider that names none', () => {
    const left = (found: Record<string, unknown>) => {
      loggedOut(found, 'openai', false);
      return found;
    };
    const words = { name: 'Seat', note: 'n' };
    expect(left(programBody(words))).toEqual({ ...words, relogin: 'logged_out' });
    const email = 'team@example.com';
    expect(left(programBody({ ...words, email }))).toEqual({ ...words, relogin: 'logged_out', email });
  });

  it.each(KINDS)('of a $kind keep the own sessions they serve when released to an organization', async (one) => {
    const { t, hub } = await world();
    const { kind } = one;
    const me = t.me.id;
    await hub.add(A, one.login({ name: 'First', use: { pool: false, orgs: [me] } }), { kind, primary: true });
    const login = await hub.opened(A);
    const use = { pool: false, orgs: [me, t.org].sort() };
    // "only measure" of somebody who did not see the own sessions is refused, and nothing is written
    const unseen = setSubscriptionUse(t.context, A, NOBODY, null);
    await expect(unseen).rejects.toMatchObject({ code: 'use_changed', use: { pool: false, orgs: [me] } });
    expect(hub.puts).toEqual([]);
    // the mark counts as the use that names the person, seen or not
    expect(await setSubscriptionUse(t.context, A, NOBODY, { pool: false, orgs: [t.org] })).toEqual(use);
    // by its ID with the use, whatever the program: the hub ends the mark
    expect(hub.puts).toHaveLength(1);
    expect(hub.puts[0]).toMatchObject({ id: A, body: { expected_version: 1, use: { ...use, own: true } } });
    expect(hub.puts[0]!.body.addresses).toHaveLength(1);
    expect(await hub.opened(A)).toEqual({ ...login, use });
    await labelSubscription(t.context, A, { name: 'Team' });
    expect((await hub.opened(A)).name).toBe('Team');
  });

  it.each(KINDS)('of the $kind of the own sessions are written by its kind, and it stays theirs', async (one) => {
    const { t, hub } = await world();
    const { kind } = one;
    await hub.add(A, one.login({ name: 'Old' }), { kind, primary: true });
    await labelSubscription(t.context, A, { name: 'New', note: 'for reviews' });
    const box = { imap_host: 'imap.example.com', imap_port: 993, imap_user: 'box', imap_password: 'not-real' };
    const mailbox = { ...box, email: 'box@example.com' };
    await changeSubscription(t.context, A, (found) => void (found.mailbox = mailbox));
    expect(await hub.opened(A)).toEqual({ ...one.login({ name: 'New', note: 'for reviews' }), mailbox });
    // the owner's words are no new login, and the hub, which cannot open the record, is told so
    expect(hub.puts.map(({ body: sent }) => [sent.same_login, sent.address, 'use' in sent])).toEqual([
      [true, undefined, false],
      [true, undefined, false],
    ]);
    expect(hub.puts.some(({ body: sent }) => 'logout' in sent)).toBe(false);
    // a logout is none either: the hub is told so, and an older one, which takes it for a login, gets the account again
    await logoutSubscription(t.context, A);
    expect(await hub.opened(A)).toEqual({ ...one.out, name: 'New', note: 'for reviews', mailbox });
    expect(hub.puts.at(-1)!.body).not.toHaveProperty('same_login');
    expect(hub.puts.at(-1)!.body.logout).toBe(true);
    expect(hub.puts.at(-1)!.body.address).toBeDefined();
    expect(hub.rows.get(A)!.primary).toBe(true);
    const writes = t.client.calls.filter(({ method }) => method === 'PUT').map(({ target }) => target);
    expect(new Set(writes)).toEqual(new Set([`/v1/me/credentials/${kind}`]));
  });

  it.each(KINDS)('of a $kind are signed no earlier than the version they replace', async ({ kind, login }) => {
    const { t, hub } = await world();
    const own = formatTime(t.clock.now);
    const [earlier, later] = [formatTime(t.clock.now - 60_000), formatTime(t.clock.now + 3_600_000)];
    const signed = () => ((hub.rows.get(A)!.record as Sealed).header as { ts: string }).ts;
    // by its ID a release withdrawn, by its kind a new name of the login of the own sessions
    const changes = [
      [false, () => setSubscriptionUse(t.context, A, orgs(ORG), NOBODY)],
      [true, () => labelSubscription(t.context, A, { name: 'New' })],
    ] as const;
    for (const [primary, change] of changes)
      for (const [ts, expected] of [
        [earlier, own],
        [later, later],
      ] as const) {
        hub.rows.clear();
        const content = login({ name: 'Old', ...(!primary && { use: orgs(ORG) }) });
        await hub.add(A, content, { kind, primary });
        const record = await sealed(t, { id: A, kind, body: content, ts });
        hub.rows.set(A, { ...hub.rows.get(A)!, record });
        await change();
        expect(signed()).toBe(expected);
        expect(hub.rows.get(A)!.version).toBe(2);
      }
  });

  it.each(KINDS)('of the $kind of the own sessions repeat only over the login they read', async ({ kind, login }) => {
    const { t, hub } = await world();
    const put = `PUT /v1/me/credentials/${kind}`;
    const stored = t.client.routes.get(put)!;
    let meanwhile: (() => Promise<HubError>) | null = null;
    // another writer comes first, and the hub refuses the write
    t.client.on(put, async (sent, target) => {
      const next = meanwhile;
      meanwhile = null;
      if (next !== null) throw await next();
      return stored(sent, target);
    });
    const [conflict, primary] = [new HubError('version_conflict', 409), { kind, primary: true }];
    const sigOf = () => (hub.rows.get(A)!.record as Sealed).sig;
    const sent = () => t.client.of(put).map((call) => (call.body as { expected_sig?: string }).expected_sig);
    const create = async (id: string, extra: Record<string, unknown>) => {
      hub.rows.clear();
      await hub.add(id, login(extra), primary);
    };
    const label = () => labelSubscription(t.context, A, { note: 'New' });
    for (const change of [label, () => logoutSubscription(t.context, A)]) {
      // renewed meanwhile: each write names the signature of the record it read
      await create(A, { name: 'Old' });
      const signatures = [...sent(), sigOf()];
      meanwhile = async () => {
        await hub.add(A, login({ name: 'Renewed' }), primary);
        signatures.push(sigOf());
        return conflict;
      };
      await change();
      expect(sent()).toEqual(signatures);
      expect((await hub.opened(A)).name).toBe('Renewed');
      // deleted and created again: the same ID and version, another login
      await create(A, { name: 'Old' });
      meanwhile = async () => {
        await create(A, { name: 'Newer' });
        return conflict;
      };
      await expect(change()).rejects.toMatchObject({ code: 'subscription_replaced' });
      expect(sent()).toHaveLength(signatures.length + 1);
      expect(await hub.opened(A)).toEqual(login({ name: 'Newer' }));
      // another record in its place, which the hub names by its ID
      await create(A, { name: 'Old' });
      meanwhile = async () => {
        await create(B, { name: 'Newer' });
        return new HubError('request_invalid', 400, { pointers: ['/record/header/id'] });
      };
      await expect(change()).rejects.toMatchObject({ code: 'not_found' });
      expect(sent()).toHaveLength(signatures.length + 2);
      expect(await hub.opened(B)).toEqual(login({ name: 'Newer' }));
    }
  });

  it.each(KINDS)('of the $kind of the own sessions get a first name once every device knows it', async (one) => {
    const { t, hub } = await world();
    const { kind } = one;
    await hub.add(A, one.login({}), { kind, primary: true });
    const row = { device_id: t.device.id, kind: 'platform', org_id: t.org, wg_ids: [t.wg], online: false };
    const listed = (features?: string[]) =>
      t.client.on('GET /v1/me/devices', () => ({
        devices: [{ ...row, last_seen_at: null, can: [], ...(features && { features }) }],
      }));
    // an older runner takes the first provider's record with a name or a note for a further one; the second's never
    for (const features of [undefined, ['subscriptions.parallel']]) {
      listed(features);
      for (const labels of [{ name: 'Mine' }, { note: 'for reviews' }]) {
        if (kind !== 'claude_subscription') continue;
        const saved = labelSubscription(t.context, A, labels);
        await expect(saved).rejects.toMatchObject({ code: 'own_words_device_outdated' });
      }
    }
    expect(hub.puts).toEqual([]);
    if (kind === 'claude_subscription') listed(['subscriptions.own_words']);
    await labelSubscription(t.context, A, { name: 'Mine' });
    // with the user's permission for the own sessions, in the body alone: a use in the request would end the mark
    const own = { pool: false, orgs: [t.me.id] };
    expect(await hub.opened(A)).toMatchObject({ name: 'Mine', use: own });
    expect(['use' in hub.puts.at(-1)!.body, hub.rows.get(A)!.primary]).toEqual([false, true]);
    // a record that has a name already loses nothing by a further word
    listed([]);
    await labelSubscription(t.context, A, { note: 'for reviews' });
    expect(await hub.opened(A)).toMatchObject({ note: 'for reviews', use: own });
    // chosen as a use, the own sessions are new to the hub: one from before that use refuses the write
    const named = { ...hub.rows.get(A)! };
    expect(await setSubscriptionUse(t.context, A, NOBODY, own)).toEqual(own);
    expect(hub.puts.at(-1)!.body.use).toEqual({ ...own, own: true });
    expect((await hub.opened(A)).use).toEqual(own);
    hub.rows.set(A, named);
    // a chosen use ends the mark, and the own sessions stay beside the organization
    const use = { pool: false, orgs: [t.me.id, t.org].sort() };
    expect(await setSubscriptionUse(t.context, A, NOBODY, { pool: false, orgs: [t.org] })).toEqual(use);
    expect(hub.puts.at(-1)!.body.use).toEqual({ ...use, own: true });
    expect(await hub.opened(A)).toMatchObject({ name: 'Mine', use });
  });

  it.each(KINDS)('of a $kind that has a name and no use get no permission by another name', async (one) => {
    // it may be a further one the user only measures, which the hub names as the primary one
    const { t, hub } = await world();
    await hub.add(A, one.login({ name: 'Old' }), { kind: one.kind, primary: true });
    await labelSubscription(t.context, A, { name: 'New', note: 'for reviews' });
    expect(await hub.opened(A)).toEqual(one.login({ name: 'New', note: 'for reviews' }));
  });

  it.each(KINDS)('of a $kind without their last note give the own sessions nothing new', async (one) => {
    // the note alone, without a use, keeps the first provider's record from them; the second's serves them either way
    const { t, hub } = await world();
    await hub.add(A, one.login({ note: 'measured only' }), { kind: one.kind, primary: true });
    await labelSubscription(t.context, A, { note: '' });
    const nobody = one.kind === 'claude_subscription' ? { use: NOBODY } : {};
    expect(await hub.opened(A)).toEqual({ ...one.login({}), ...nobody });
    expect('use' in hub.puts.at(-1)!.body).toBe(false);
  });

  it.each(KINDS)('of a $kind show and keep what they serve beside the own sessions', async (one) => {
    const { t, hub } = await world();
    const both = { pool: true, orgs: [t.me.id] };
    await hub.add(A, one.login({ name: 'First', use: both }), { kind: one.kind, primary: true });
    expect((await loadSubscriptions(t.context))[0]).toMatchObject({ primary: true, use: both });
    // a page that has seen the own sessions alone ends no release it did not show
    const own = { pool: false, orgs: [t.me.id] };
    await expect(setSubscriptionUse(t.context, A, own, null)).rejects.toMatchObject({ code: 'use_changed' });
    const wider = { pool: true, orgs: [t.me.id, t.org].sort() };
    expect(await setSubscriptionUse(t.context, A, own, { pool: false, orgs: [t.me.id, t.org] })).toEqual(wider);
    expect((await hub.opened(A)).use).toEqual(wider);
  });

  it.each(KINDS)('of a $kind lose the own sessions they serve only when the person ends them', async (one) => {
    const { t, hub } = await world();
    const { kind } = one;
    const own = { pool: false, orgs: [t.me.id] };
    for (const [id, wanted] of [
      [A, null],
      [B, { pool: false, orgs: [t.org] }],
    ] as const) {
      hub.rows.clear();
      await hub.add(id, one.login({ name: 'First', use: own }), { kind, primary: true });
      expect(await setSubscriptionUse(t.context, id, own, wanted)).toEqual(wanted ?? NOBODY);
      expect((await hub.opened(id)).use).toEqual(wanted ?? NOBODY);
      expect(hub.puts.at(-1)!.body.use).toEqual(wanted ?? NOBODY);
    }
  });

  it.each([
    ...KINDS.flatMap((one) => [
      { ...one, words: { use: NOBODY }, held: NOBODY },
      { ...one, words: { use: { pool: true, orgs: [] } }, held: { pool: true, orgs: [] } },
    ]),
    // a runner takes one of the first provider with a name and no use for one that is only measured
    ...KINDS.filter(({ kind }) => kind === 'claude_subscription').map((one) => ({
      ...one,
      words: { name: 'Team' },
      held: NOBODY,
    })),
  ])('of a marked $kind with $words give the own sessions only when chosen', async ({ kind, login, words, held }) => {
    const { t, hub } = await world();
    const own = { pool: held.pool, orgs: [t.me.id] };
    const org = { pool: held.pool, orgs: [t.org] };
    for (const [wanted, sent] of [
      [org, org],
      [own, { ...own, own: true }],
    ] as const) {
      hub.rows.clear();
      await hub.add(A, login(words), { kind, primary: true });
      expect((await loadSubscriptions(t.context))[0]).toMatchObject({ primary: true, use: held });
      expect(await setSubscriptionUse(t.context, A, held, wanted)).toEqual(wanted);
      expect((await hub.opened(A)).use).toEqual(wanted);
      expect(hub.puts.at(-1)!.body.use).toEqual(sent);
    }
  });

  it.each(KINDS)('of a $kind are shown as the record says once its mark ended after the list', async (one) => {
    const { t, hub } = await world();
    const mark = (primary: boolean) => {
      const list = hub.list();
      const subscriptions = (list.subscriptions as object[]).map((row) => ({ ...row, primary }));
      t.client.on('GET /v1/me/subscriptions', () => ({ ...list, subscriptions }));
    };
    // another device chose "Only measure" between the list and the record
    await hub.add(A, one.login({ use: NOBODY }), { kind: one.kind });
    mark(true);
    expect((await loadSubscriptions(t.context))[0]).toMatchObject({ primary: false, use: NOBODY });
    // the record of an older hub says nothing of it: the list counts
    hub.rows.clear();
    await hub.add(A, one.login({}), { kind: one.kind, primary: true });
    mark(true);
    const { record } = hub.rows.get(A)!;
    t.client.on(`GET /v1/subscriptions/${A}`, () => ({ owner_id: t.me.id, record }));
    expect((await loadSubscriptions(t.context))[0]).toMatchObject({ primary: true, use: null });
  });

  it("seals no change the contract of the record's program refuses", async () => {
    const { t, hub } = await world();
    await hub.add(A, programBody({ email: 'team@example.com' }), { kind: 'openai_subscription' });
    const change = changeSubscription(t.context, A, (found) => void (found.mailbox = {}));
    await expect(change).rejects.toMatchObject({ code: 'invalid_argument' });
    // a record of another kind is no subscription
    await hub.add(B, body(), { kind: 'mailbox' });
    await expect(labelSubscription(t.context, B, { name: 'x' })).rejects.toMatchObject({ code: 'header_invalid' });
    expect(hub.puts).toEqual([]);
  });

  it("mirrors the sealed use, and without one a person's record serves nobody", () => {
    const use = { pool: true, orgs: [ORG] };
    expect([mirrorOfUse({ use }, undefined), mirrorOfUse({ use }, ORG)]).toEqual([{ use }, { use }]);
    expect(mirrorOfUse({}, undefined)).toEqual({ use: { pool: false, orgs: [] } });
    // the organization's keeps the mirror the hub holds
    expect(mirrorOfUse({}, ORG)).toEqual({});
  });

  it('stores the address for an organization in the step that releases the subscription to it', async () => {
    const { t, hub } = await world();
    await hub.add(A, body({ name: 'Team' }));
    await setSubscriptionUse(t.context, A, NOBODY, { pool: false, orgs: [t.org] });
    const { epoch, key } = memberKey(t.store, t.org);
    const [sent] = hub.puts.at(-1)!.body.addresses as OrgAddress[];
    expect([sent!.org_id, sent!.epoch]).toEqual([t.org, epoch]);
    expect(await openAddress(key, { orgId: t.org, epoch, recordId: A }, sent!.sealed)).toBe('team@example.com');
    expect(JSON.stringify(hub.puts)).not.toContain('team@example.com');
    // to one whose key this browser does not hold nothing is sent
    const missing = { code: 'address_key_missing' };
    const writes = hub.puts.length;
    const save = setSubscriptionUse(t.context, A, orgs(t.org), orgs(t.org, ORG));
    await expect(save).rejects.toMatchObject(missing);
    expect(hub.puts).toHaveLength(writes);
  });

  it('stores a record from before again only with its address', async () => {
    const { t, hub } = await world();
    await hub.add(A, body({ email: null, name: 'Old' }));
    const own = async (email: string | null) => {
      const entry = await ownedEntry(t.me.id, t.credKey, A, email);
      t.client.on('GET /v1/me/subscriptions', () => ({ ...hub.list(), own_addresses: [entry] }));
    };
    await own(null);
    const renamed = labelSubscription(t.context, A, { name: 'New' });
    await expect(renamed).rejects.toMatchObject({ code: 'address_required' });
    expect(hub.puts).toEqual([]);
    await own('stored@example.com');
    expect((await loadSubscriptions(t.context))[0]!.email).toBe('stored@example.com');
    await labelSubscription(t.context, A, { name: 'New' });
    expect(await hub.opened(A)).toMatchObject({ name: 'New', email: 'stored@example.com' });
  });

  it('leaves out a record that names no address and for which the hub holds none, and no other one', async () => {
    const { t, hub } = await world();
    await hub.add(A, body({ email: null }));
    await hub.add(B, body());
    const { subscriptions } = hub.list();
    const serve = (more: object) => t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions, ...more }));
    const listed = async () => (await loadSubscriptions(t.context)).map((item) => item.id).sort();
    const entry = (email: string | null, more: object = {}) => ownedEntry(t.me.id, t.credKey, A, email, more);
    // the hub says that it holds none, with an entry or without one
    for (const own_addresses of [[], [await entry(null)]]) {
      serve({ own_addresses });
      expect(await listed()).toEqual([B]);
    }
    // it does not say so, or holds one that does not open here: the row stays
    for (const more of [{}, { own_addresses: [await entry('stored@example.com', { epoch: 9 })] }]) {
      serve(more);
      expect(await listed()).toEqual([A, B]);
    }
  });

  it('logs a full login out with both tokens and keeps its other fields when it is renamed', async () => {
    const { t, hub } = await world();
    const full = { kind: 'oauth_login', refresh_token: 'refresh-token-of-a-test', scopes: ['user:profile'] };
    await hub.add(A, body({ name: 'Old', ...full }));
    await labelSubscription(t.context, A, { name: 'New' });
    expect(await hub.opened(A)).toMatchObject({ name: 'New', ...full });
    await logoutSubscription(t.context, A);
    const after = await hub.opened(A);
    expect('token' in after || 'refresh_token' in after).toBe(false);
    expect(after.scopes).toEqual(['user:profile']);
  });

  it('refuses bad input and gone records, and retries one concurrent write', async () => {
    const { t, hub } = await world();
    await hub.add(A, body());
    expect(() => labelSubscription(t.context, A, { name: '' })).toThrow();
    expect(() => labelSubscription(t.context, A, { note: 'n'.repeat(501) })).toThrow();
    const bad = setSubscriptionUse(t.context, A, NOBODY, { pool: false, orgs: ['x'] });
    await expect(bad).rejects.toMatchObject({ code: 'invalid_argument' });
    await expect(labelSubscription(t.context, C, { name: 'x' })).rejects.toMatchObject({ code: 'not_found' });
    hub.failPut = [new HubError('version_conflict', 409)];
    await labelSubscription(t.context, A, { name: 'Again' });
    expect((await hub.opened(A)).name).toBe('Again');
    hub.failPut = [new HubError('epoch_stale', 409), new HubError('version_conflict', 409)];
    await expect(labelSubscription(t.context, A, { name: 'x' })).rejects.toMatchObject({ code: 'version_conflict' });
    hub.failPut = [new HubError('forbidden', 403)];
    await expect(labelSubscription(t.context, A, { name: 'x' })).rejects.toMatchObject({ code: 'forbidden' });
    await hub.add(C, body({ use: { pool: false, orgs: [ORG] } }));
    hub.rows.get(C)!.record = { header: {} };
    await expect(labelSubscription(t.context, C, { name: 'x' })).rejects.toMatchObject({ code: 'header_invalid' });
    t.store.update('me', (me) => ({ ...me, userId: null }));
    await expect(labelSubscription(t.context, A, { name: 'x' })).rejects.toMatchObject({ code: 'unauthorized' });
  });

  it('opens no record whose use repeats an organization, so a rename or a note never drops its use', async () => {
    // Review 2 of #2355 at dcc0ee5: such a record breaks the contract (`uniqueItems`); an edit of it would send the
    // empty use as its mirror and the hub would remove the stored one, so the editor refuses it and writes nothing
    const { t, hub } = await world();
    await hub.add(A, body({ name: 'Old', use: { pool: false, orgs: [ORG, ORG] } }));
    await expect(labelSubscription(t.context, A, { name: 'New' })).rejects.toMatchObject({ code: 'params_invalid' });
    await expect(labelSubscription(t.context, A, { note: 'for reviews' })).rejects.toMatchObject({
      code: 'params_invalid',
    });
    expect(hub.puts).toEqual([]);
    expect((await hub.opened(A)).use).toEqual({ pool: false, orgs: [ORG, ORG] });
  });

  it('removes a subscription, a gone one too', async () => {
    const { t, hub } = await world();
    await hub.add(A, body());
    await removeSubscription(t.context, A);
    await removeSubscription(t.context, A);
    expect(hub.rows.size).toBe(0);
    hub.failDelete = new HubError('forbidden', 403);
    await expect(removeSubscription(t.context, A)).rejects.toMatchObject({ code: 'forbidden' });
  });
});
