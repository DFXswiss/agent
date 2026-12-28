// U-WEB-credentials (KOR-69, ADR-090, ADR-1882 as amended on 2026-12-27): subscriptions in the browser – the list with
// each record verified and opened (only label, note, address, status, use and the reading leave), the devices that can
// log one in, the login request of a further subscription, the owner's changes of a record of either program sealed
// again with the mirror of the use, and removal.
import { describe, expect, it, vi } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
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
  loginDevices,
  loginIsPlain,
  logoutSubscription,
  mirrorOfUse,
  newSubscriptionId,
  noteSubscription,
  openSubscription,
  OWN_RECORDS,
  plainLoginDevices,
  plainProgramLoginDevices,
  PROGRAM_PERSONAL,
  programLoginDevices,
  programRecordDevices,
  providerOfKind,
  readingOf,
  removeSubscription,
  renameSubscription,
  servesOwn,
  setSubscriptionUse,
  startSubscriptionLogin,
  subscriptionDevices,
} from '../../../src/core/credentials/subscriptions';
import { isLabel, validRequestBody } from '../../../src/core/requests/bodies';
import { HubError } from '../../../src/core/net/signedFetch';
import { Secret } from '../../../src/core/crypto/secret';
import { openAddress, openOwnerAddress } from '../../../src/core/crypto/subaddress';
import { blockOrg, logsIncomplete, type OrgsState, setLog } from '../../../src/core/store/slices/orgs';
import { memberKey, ownedEntry } from '../../ui/addresses-world';
import { actor, TS } from '../log/world';
import { sealed } from '../github/identity-hub';
import type { AddressedWrite, OrgAddress } from './address-rule';
import { manageWorld, MINE, programBody } from './manage-hub';
import { A, B, body, C, ORG, reading, TOKEN, world } from './sub-hub';
import { programWorld } from './full-records';
import { seed, SUBSCRIPTION } from './world';

describe('bodies', () => {
  it('accepts the bodies of further subscriptions and their uses', () => {
    expect(isSubscriptionRecord(body({ name: 'Team', note: 'n', use: { pool: true, orgs: [ORG] } }))).toBe(true);
    expect(isSubscriptionRecord({ email: null, kind: 'setup_token' })).toBe(true);
    for (const own of [true, false]) expect(isSubscriptionRecord(body({ own_sessions: own }))).toBe(true);
    expect(isSubscriptionRecord({ ...body(), expires_at: TS, kind: 'login_token' })).toBe(true);
    const full = {
      ...body(),
      kind: 'oauth_login',
      expires_at: TS,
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
      { ...body(), own_sessions: 'yes' },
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

  it('reads whether a record serves the own sessions, and whether an older device may log it in without its ID', () => {
    expect([servesOwn({ own_use: true, primary: false }), servesOwn({ own_use: false, primary: true })]).toEqual([
      true,
      false,
    ]);
    // an older hub names no `own_use`: there the record it marks serves them
    expect([servesOwn({ primary: true }), servesOwn({ primary: false }), servesOwn({})]).toEqual([true, false, false]);
    expect([loginIsPlain(true, body(), 'claude'), loginIsPlain(false, body(), 'claude')]).toEqual([true, false]);
    // what a login without the ID would lose
    for (const held of [{ name: 'N' }, { note: 'n' }, { use: {} }, { mailbox: {} }, { own_sessions: true }])
      expect(loginIsPlain(true, body(held), 'claude')).toBe(false);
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
      [B, 'logged_in', null, { pool: false, orgs: [] }],
      [A, 'logged_in', 'Team', { pool: false, orgs: [ORG] }],
      [C, 'not_logged_in', 'Out', { pool: false, orgs: [] }],
      [unread, 'logged_in', null, { pool: false, orgs: [] }],
    ]);
    // the own sessions are a use beside the others, never a record of another kind
    expect(found.map((item) => [item.ownSessions, item.plainLogin])).toEqual([
      [true, true],
      [false, false],
      [false, false],
      [false, false],
    ]);
    hub.rows.get(A)!.own = true;
    expect((await loadSubscriptions(t.context)).filter((item) => item.ownSessions).map((item) => item.id)).toEqual([
      B,
      A,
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
    expect((await subscriptionDevices(t.context)).preselected).toBeNull();
    // a runner that would store the login without its account's address (ADR-1892 section 6e)
    t.client.on('GET /v1/me/devices', () => ({ devices: [item(['subscriptions', 'login.program'], true)] }));
    expect(await loginDevices(t.context)).toMatchObject({ devices: [], preselected: null, cause: 'device_outdated' });
    expect(await programLoginDevices(t.context)).toEqual({ devices: [], preselected: null, cause: 'device_outdated' });
    const logins = ['subscriptions', 'subscriptions.addresses'];
    t.client.on('GET /v1/me/devices', () => ({ devices: [item(logins, false)] }));
    expect(await subscriptionDevices(t.context)).toMatchObject({ preselected: null });
    t.client.on('GET /v1/me/devices', () => ({ devices: [item(logins, true)] }));
    expect((await subscriptionDevices(t.context)).preselected).toBe(t.device.id);
    t.client.on('POST /v1/device-requests', (sent) => ({
      request_id: (sent as { envelope: { header: { id: string } } }).envelope.header.id,
      state: 'pending',
    }));
    const id = newSubscriptionId();
    await startSubscriptionLogin(t.context, t.device.id, {
      subscriptionId: id,
      mode: 'manual',
      name: ' Team ',
      note: '',
    });
    await startSubscriptionLogin(t.context, t.device.id, {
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

  it('names no ID to an older device for a record that holds nothing such a login would lose', async () => {
    const { t } = await world();
    const features = (found: string[] | undefined, device = t.device.id) =>
      t.client.on('GET /v1/me/devices', () => ({
        devices: [
          {
            device_id: device,
            kind: 'platform',
            org_id: t.org,
            wg_ids: [t.wg],
            online: true,
            last_seen_at: null,
            ...(found !== undefined && { features: found }),
          },
        ],
      }));
    t.client.on('POST /v1/device-requests', (sent) => ({
      request_id: (sent as { envelope: { header: { id: string } } }).envelope.header.id,
      state: 'pending',
    }));
    const login = async (plain: boolean) => {
      const email = 'a@example.com';
      await startSubscriptionLogin(t.context, t.device.id, { subscriptionId: A, mode: 'manual', email, plain });
      const { envelope } = t.client.of('POST /v1/device-requests').at(-1)!.body as { envelope: never };
      const sig = b64uDecode(t.me.identity.public().sig);
      return JSON.parse(fromUtf8(await openRequest(t.device.identity.kem, envelope, sig))) as unknown;
    };
    const byId = { mode: 'manual', subscription_id: A };
    // the relay of a form without an ID asks for the address of the account
    const named = { mode: 'manual', email: 'a@example.com' };
    features(['subscriptions']);
    expect(await login(true)).toEqual(named);
    // every other record, and every record on a device that keeps them all, by its ID
    expect(await login(false)).toEqual(byId);
    features(['subscriptions', OWN_RECORDS]);
    expect(await login(true)).toEqual(byId);
    // what another device or none announces says nothing of the asked one
    features(undefined);
    expect(await login(true)).toEqual(named);
    features(['subscriptions', OWN_RECORDS], ORG);
    expect(await login(true)).toEqual(named);
    // without one nothing is sent
    const sent = t.client.of('POST /v1/device-requests').length;
    const nameless = { subscriptionId: A, mode: 'manual' as const, plain: true };
    await expect(startSubscriptionLogin(t.context, t.device.id, nameless)).rejects.toMatchObject({
      code: 'address_required',
    });
    expect(t.client.of('POST /v1/device-requests')).toHaveLength(sent);
  });
});

describe('the devices of a login that names no record', () => {
  const PROGRAMS = [
    ['claude_subscription', plainLoginDevices, 'subscriptions', SUBSCRIPTION],
    ['openai_subscription', plainProgramLoginDevices, 'login.program', { token: 'double-program' }],
  ] as const;

  it.each(PROGRAMS)('of a stored %s with a name are only the ones that keep it', async (kind, load, feature, plain) => {
    const t = await programWorld();
    const other = await actor('newer-device');
    await t.world.admitDevice(t.me, other, [t.wg]);
    setLog(t.store, t.org, t.world.log!);
    const item = (device: string, features: string[], online = true) => ({
      device_id: device,
      kind: 'org',
      org_id: t.org,
      wg_ids: [t.wg],
      online,
      last_seen_at: null,
      // every device of a login stores the account's address with the record
      features: ['subscriptions.addresses', ...features],
    });
    const listed = (...devices: ReturnType<typeof item>[]) => t.client.on('GET /v1/me/devices', () => ({ devices }));
    const found = async () => {
      const { devices, preselected, cause } = await load(t.context);
      return [devices.map((device) => device.device), preselected, cause];
    };
    const older = item(t.device.id, [feature]);
    // no record, and one that holds nothing such a login would lose: an older device runs it
    listed(older);
    expect(await found()).toEqual([[t.device.id], t.device.id, null]);
    await seed(t, kind, plain);
    expect(await found()).toEqual([[t.device.id], t.device.id, null]);
    // with a name only a device that keeps it, and none is an outdated one
    await seed(t, kind, { ...plain, name: 'Mine' });
    expect(await found()).toEqual([[], null, 'device_outdated']);
    listed(older, item(other.id, [feature, OWN_RECORDS]));
    expect(await found()).toEqual([[other.id], other.id, null]);
    // the one that keeps it is offline: no device is outdated
    listed(older, item(other.id, [feature, OWN_RECORDS], false));
    expect(await found()).toEqual([[other.id], null, null]);
    // a record that does not open here may hold a name
    await seed(t, kind, plain, { key: Secret.random() });
    listed(older);
    expect(await found()).toEqual([[], null, 'device_outdated']);
  });

  it('of a further record of the second provider are only the ones that take it', async () => {
    const t = await programWorld();
    const listed = (...features: string[]) =>
      t.client.on('GET /v1/me/devices', () => ({
        devices: [
          {
            device_id: t.device.id,
            kind: 'org',
            org_id: t.org,
            wg_ids: [t.wg],
            online: true,
            last_seen_at: null,
            features: ['login.program', 'subscriptions.addresses', ...features],
          },
        ],
      }));
    const found = async (id: string | undefined) => {
      const { preselected, cause } = await programRecordDevices(t.context, id);
      return [preselected, cause];
    };
    listed();
    const { header } = (await seed(t, 'openai_subscription', { token: 'double-program' })) as Sealed;
    const unnamed = (header as Record<string, unknown>).id as string;
    // the one a form without an ID means holds nothing such a login would lose
    expect([await found(undefined), await found(unnamed)]).toEqual([
      [t.device.id, null],
      [t.device.id, null],
    ]);
    // any other one, also beside one that loses something, needs a device that takes a person's further records
    expect(await found(A)).toEqual([null, 'device_outdated']);
    listed(OWN_RECORDS);
    expect(await found(A)).toEqual([null, 'device_outdated']);
    listed(PROGRAM_PERSONAL);
    expect(await found(A)).toEqual([t.device.id, null]);
    await seed(t, 'openai_subscription', { token: 'double-program', own_sessions: true });
    expect([await found(unnamed), await found(A)]).toEqual([
      [null, 'device_outdated'],
      [t.device.id, null],
    ]);
  });
});

/** A login of either program: its body, the one of a record from before that names no address, what stays of it when
 *  it is logged out, and whether one from before `own_sessions` with a name serves the own sessions. */
const KINDS = [
  {
    kind: 'claude_subscription',
    login: body,
    bare: (extra: Record<string, unknown> = {}) => body({ email: null, ...extra }),
    out: { email: 'team@example.com', kind: 'setup_token' },
    named: false,
  },
  {
    kind: 'openai_subscription',
    bare: programBody,
    login: (extra: Record<string, unknown> = {}) => programBody({ email: 'team@example.com', ...extra }),
    out: { email: 'team@example.com', relogin: 'logged_out' },
    named: true,
  },
];

describe('changes', () => {
  it.each(KINDS)('of a $kind are sealed again under its kind with the mirror of its use', async (one) => {
    const { t, hub } = await world();
    const { kind } = one;
    await hub.add(A, one.login({ name: 'Old', note: 'n' }), { kind });
    await renameSubscription(t.context, A, ' New ');
    expect((await hub.opened(A)).name).toBe('New');
    expect(hub.puts.at(-1)!.body).toMatchObject({ expected_version: 1, use: { pool: false, orgs: [] } });
    await noteSubscription(t.context, A, 'for reviews');
    expect((await hub.opened(A)).note).toBe('for reviews');
    await noteSubscription(t.context, A, ' ');
    expect('note' in (await hub.opened(A))).toBe(false);
    // the account stays, and with it the stored addresses: a write that named it anew would end them
    expect(hub.puts.every((put) => put.body.address === undefined && put.body.addresses === undefined)).toBe(true);
    await setSubscriptionUse(t.context, A, { pool: false, orgs: [t.org, t.org] });
    expect((await hub.opened(A)).use).toEqual({ pool: false, orgs: [t.org] });
    expect(hub.puts.at(-1)!.body.use).toEqual({ pool: false, orgs: [t.org] });
    await setSubscriptionUse(t.context, A, { pool: true, orgs: [] });
    expect((await hub.opened(A)).use).toEqual({ pool: true, orgs: [] });
    await setSubscriptionUse(t.context, A, null);
    expect((await hub.opened(A)).use).toEqual({ pool: false, orgs: [] });
    // logged out it keeps what its owner set: the name and whom it serves
    const use = { pool: false, orgs: [t.org] };
    await setSubscriptionUse(t.context, A, use);
    await logoutSubscription(t.context, A);
    expect(await hub.opened(A)).toEqual({ ...one.out, name: 'New', use, own_sessions: one.named });
    expect(hub.puts.at(-1)!.body.use).toEqual(use);
    const kinds = hub.puts.map((put) => (put.body.record as Sealed).header as Record<string, unknown>);
    expect(new Set(kinds.map((header) => header.kind))).toEqual(new Set([kind]));
  });

  it("seals no change the contract of the record's program refuses", async () => {
    const { t, hub } = await world();
    await hub.add(A, programBody({ email: 'team@example.com' }), { kind: 'openai_subscription' });
    const change = changeSubscription(t.context, A, (found) => void (found.mailbox = {}));
    await expect(change).rejects.toMatchObject({ code: 'invalid_argument' });
    // a record of another kind is no subscription
    await hub.add(B, body(), { kind: 'mailbox' });
    await expect(renameSubscription(t.context, B, 'x')).rejects.toMatchObject({ code: 'header_invalid' });
    expect(hub.puts).toEqual([]);
  });

  it("mirrors the sealed use, and without one a person's record serves nobody", () => {
    const use = { pool: true, orgs: [ORG] };
    expect([mirrorOfUse({ use }, undefined), mirrorOfUse({ use }, ORG)]).toEqual([{ use }, { use }]);
    expect(mirrorOfUse({}, undefined)).toEqual({ use: { pool: false, orgs: [] } });
    // the organization's keeps the mirror the hub holds
    expect(mirrorOfUse({}, ORG)).toEqual({});
  });

  it.each(KINDS)('store the address of a $kind for an organization in the step of its release', async (one) => {
    const { t, hub } = await world();
    await hub.add(A, one.login({ name: 'Team' }), { kind: one.kind });
    await setSubscriptionUse(t.context, A, { pool: false, orgs: [t.org] });
    const { epoch, key } = memberKey(t.store, t.org);
    const [sent] = hub.puts.at(-1)!.body.addresses as OrgAddress[];
    expect([sent!.org_id, sent!.epoch]).toEqual([t.org, epoch]);
    expect(await openAddress(key, { orgId: t.org, epoch, recordId: A }, sent!.sealed)).toBe('team@example.com');
    expect(JSON.stringify(hub.puts)).not.toContain('team@example.com');
    // to one whose key this browser does not hold nothing is sent
    const missing = { code: 'address_key_missing' };
    const writes = hub.puts.length;
    await expect(setSubscriptionUse(t.context, A, { pool: false, orgs: [t.org, ORG] })).rejects.toMatchObject(missing);
    expect(hub.puts).toHaveLength(writes);
  });

  it.each(KINDS)('store a $kind from before again only with its address', async ({ kind, bare }) => {
    const { t, hub } = await world();
    await hub.add(A, bare({ name: 'Old' }), { kind });
    const own = async (email: string | null) => {
      const entry = await ownedEntry(t.me.id, t.credKey, A, email);
      t.client.on('GET /v1/me/subscriptions', () => ({ ...hub.list(), own_addresses: [entry] }));
    };
    await own(null);
    await expect(renameSubscription(t.context, A, 'New')).rejects.toMatchObject({ code: 'address_required' });
    expect(hub.puts).toEqual([]);
    await own('stored@example.com');
    expect((await loadSubscriptions(t.context))[0]!.email).toBe('stored@example.com');
    await renameSubscription(t.context, A, 'New');
    expect(await hub.opened(A)).toMatchObject({ name: 'New', email: 'stored@example.com' });
  });

  it.each(KINDS)('leave out a $kind without an address anywhere, and no other one', async ({ kind, bare }) => {
    const { t, hub } = await world();
    await hub.add(A, bare(), { kind });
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
    await renameSubscription(t.context, A, 'New');
    expect(await hub.opened(A)).toMatchObject({ name: 'New', ...full });
    await logoutSubscription(t.context, A);
    const after = await hub.opened(A);
    expect('token' in after || 'refresh_token' in after).toBe(false);
    expect(after.scopes).toEqual(['user:profile']);
  });

  it.each(KINDS)('of a $kind set and keep whether it serves the own sessions', async ({ kind, login, named }) => {
    const { t, hub } = await world();
    const none = { pool: false, orgs: [] };
    const mirror = () => hub.puts.at(-1)!.body.use;
    // the forms without an ID mean another one, so every write here goes by the record's ID
    await hub.add('0190f000-0000-7000-8000-0000000000c4', login(), { kind, primary: true });
    // a body from before the field that holds no name, note or use serves them, and every edit seals what it finds
    await hub.add(A, login(), { kind, own: true });
    await logoutSubscription(t.context, A);
    expect(await hub.opened(A)).toMatchObject({ own_sessions: true });
    await renameSubscription(t.context, A, 'Mine');
    expect(await hub.opened(A)).toMatchObject({ name: 'Mine', own_sessions: true });
    // the mirror names it only when it is set
    expect(mirror()).toEqual(none);
    const shared = { pool: false, orgs: [t.org] };
    await setSubscriptionUse(t.context, A, shared, false);
    expect(await hub.opened(A)).toMatchObject({ own_sessions: false, use: shared });
    expect([mirror(), hub.rows.get(A)!.own]).toEqual([{ ...shared, own: false }, false]);
    await setSubscriptionUse(t.context, A, null, true);
    expect(await hub.opened(A)).toMatchObject({ own_sessions: true, use: none });
    expect([mirror(), hub.rows.get(A)!.own]).toEqual([{ ...none, own: true }, true]);
    // another edit leaves the sealed word as it is
    await noteSubscription(t.context, A, 'docs');
    expect(await hub.opened(A)).toMatchObject({ note: 'docs', own_sessions: true });
    // from before the field one with a name serves them only of the second provider, and one with a use of neither
    await hub.add(B, login({ name: 'Team' }), { kind });
    await noteSubscription(t.context, B, 'docs');
    expect(await hub.opened(B)).toMatchObject({ own_sessions: named });
    await hub.add(C, login({ use: none }), { kind });
    await noteSubscription(t.context, C, 'docs');
    expect(await hub.opened(C)).toMatchObject({ own_sessions: false });
  });

  it("refuses the own sessions for an organization's record", async () => {
    const { t, hub } = await world();
    const change = changeSubscription(t.context, A, () => undefined, ORG, true);
    await expect(change).rejects.toMatchObject({ code: 'invalid_argument' });
    expect(hub.puts).toEqual([]);
  });

  it('writes the use of the own login a form without an ID means by its ID, its words by its kind', async () => {
    const w = await manageWorld();
    const email = 'mine@example.com';
    await w.put(MINE, programBody({ email }), { program: true, own: true, primary: true });
    const writes = () => w.t.client.of('PUT /v1/me/credentials/openai_subscription');
    const byKind = () => writes().length;
    await renameSubscription(w.t.context, MINE, 'Mine');
    expect([byKind(), await w.opened(MINE)]).toEqual([1, programBody({ email, name: 'Mine', own_sessions: true })]);
    // only the route by its ID takes the mirror of the use
    const use = { pool: false, orgs: [w.t.org] };
    await setSubscriptionUse(w.t.context, MINE, use);
    expect([byKind(), w.hub.puts.at(-1)!.body.use]).toEqual([1, use]);
    await setSubscriptionUse(w.t.context, MINE, use, false);
    expect([byKind(), w.hub.puts.at(-1)!.body.use]).toEqual([1, { ...use, own: false }]);
    expect(await w.opened(MINE)).toEqual(programBody({ email, name: 'Mine', use, own_sessions: false }));
    // by its kind a changed login counts as a new one, so a logout names its account again
    await logoutSubscription(w.t.context, MINE);
    expect(byKind()).toBe(2);
    const { address, addresses } = writes()[1]!.body as AddressedWrite;
    const binding = { ownerId: w.t.me.id, epoch: 1, recordId: MINE };
    expect(await openOwnerAddress(w.t.credKey, binding, address!.sealed)).toBe(email);
    expect(addresses!.map((item) => item.org_id)).toEqual([w.t.org]);
    expect(await w.opened(MINE)).toEqual({ email, name: 'Mine', use, own_sessions: false, relogin: 'logged_out' });
  });

  it('refuses bad input and gone records, and retries one concurrent write', async () => {
    const { t, hub } = await world();
    await hub.add(A, body());
    await hub.add(B, body(), { primary: true });
    expect(() => renameSubscription(t.context, A, '')).toThrow();
    expect(() => noteSubscription(t.context, A, 'n'.repeat(501))).toThrow();
    expect(() => setSubscriptionUse(t.context, A, { pool: false, orgs: ['x'] })).toThrow();
    // the one of the own sessions is changed like every other
    await renameSubscription(t.context, B, 'x');
    expect((await hub.opened(B)).name).toBe('x');
    await expect(renameSubscription(t.context, C, 'x')).rejects.toMatchObject({ code: 'not_found' });
    hub.failPut = [new HubError('version_conflict', 409)];
    await renameSubscription(t.context, A, 'Again');
    expect((await hub.opened(A)).name).toBe('Again');
    hub.failPut = [new HubError('epoch_stale', 409), new HubError('version_conflict', 409)];
    await expect(renameSubscription(t.context, A, 'x')).rejects.toMatchObject({ code: 'version_conflict' });
    hub.failPut = [new HubError('forbidden', 403)];
    await expect(renameSubscription(t.context, A, 'x')).rejects.toMatchObject({ code: 'forbidden' });
    await hub.add(C, body({ use: { pool: false, orgs: [ORG] } }));
    hub.rows.get(C)!.record = { header: {} };
    await expect(renameSubscription(t.context, C, 'x')).rejects.toMatchObject({ code: 'header_invalid' });
    t.store.update('me', (me) => ({ ...me, userId: null }));
    await expect(renameSubscription(t.context, A, 'x')).rejects.toMatchObject({ code: 'unauthorized' });
  });

  it('opens no record whose use repeats an organization, so a rename or a note never drops its use', async () => {
    // Review 2 of #2355 at dcc0ee5: such a record breaks the contract (`uniqueItems`); an edit of it would send the
    // empty use as its mirror and the hub would remove the stored one, so the editor refuses it and writes nothing
    const { t, hub } = await world();
    await hub.add(A, body({ name: 'Old', use: { pool: false, orgs: [ORG, ORG] } }));
    await expect(renameSubscription(t.context, A, 'New')).rejects.toMatchObject({ code: 'params_invalid' });
    await expect(noteSubscription(t.context, A, 'for reviews')).rejects.toMatchObject({ code: 'params_invalid' });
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
