// U-WEB-subscriptions (KOR-68, rule E-30; data of KOR-69, ADR-090): "My subscriptions" – the list of
// `GET /v1/me/subscriptions` checked item by item, every `claude_subscription` record fetched and opened like an own
// record (header, author, epoch), a record that does not open shown with its code, a record the hub no longer has left
// out; the operator subscriptions of the token files for the holder of the platform role `operator` only (once per
// label, the newest read wins); the provider groups, the colour levels and the time parts.
import { describe, expect, it } from 'vitest';
import { ed25519KeyPair } from '../../../src/core/crypto/keys';
import { buildPlatformEntries } from '../../../src/core/log/entries';
import { appendPlatform } from '../../../src/core/log/platform';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { setIdentity, setProfile } from '../../../src/core/store/slices/me';
import { setPlatform } from '../../../src/core/store/slices/orgs';
import {
  ageParts,
  availabilityOf,
  FULLEST,
  KIND,
  LIMIT_PERCENT,
  listedItems,
  loadSubscriptions,
  locks,
  OPERATOR_ROLE,
  openedBody,
  ordered,
  providerGroups,
  providerName,
  type QuotaWindow,
  reading,
  STALE_MS,
  type SubscriptionRow,
  totalWindows,
  untilParts,
  usedLevel,
} from '../../../src/core/subscriptions/subscriptions';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../credentials/world';
import { actor, idOf, seed } from '../log/world';

const AT = '2026-11-24T13:05:00.000Z';
const LATER = '2026-11-24T14:05:00.000Z';
const EARLIER = '2026-11-24T12:05:00.000Z';
const ms = Date.parse;
const DEVICE = '0190f000-0000-7000-8000-0000000000d1';

const id = (n: number) => `0190f000-0000-7000-8000-0000000005${String(n).padStart(2, '0')}`;

const win = (name: string, used: number, resets: string | null = LATER) => ({
  window: name,
  used_percent: used,
  resets_at: resets,
  severity: null,
});

const measured = (windows: unknown[], overrides: Record<string, unknown> = {}) => ({
  fetched_at: AT,
  device_id: DEVICE,
  unreadable: false,
  windows,
  ...overrides,
});

/** An item of `GET /v1/me/subscriptions`. */
const item = (n: number, overrides: Record<string, unknown> = {}) => ({
  id: id(n),
  owner_id: 'x',
  primary: false,
  version: 1,
  epoch: 1,
  created_at: AT,
  updated_at: AT,
  reading: null,
  ...overrides,
});

const codeOf = (run: () => unknown) => {
  try {
    run();
  } catch (error) {
    return (error as { code: string }).code;
  }
  return 'none';
};

/** Serves `record` at `GET /v1/subscriptions/{id}`. */
function serve(t: CredWorld, n: number, answer: () => unknown) {
  t.client.on(`GET /v1/subscriptions/${id(n)}`, answer);
}

async function serveRecord(
  t: CredWorld,
  n: number,
  body: unknown,
  options: Parameters<typeof storedRecord>[3] = {},
  primary = false,
) {
  const record = await storedRecord(t, KIND, body, { id: id(n), ...options });
  serve(t, n, () => ({ owner_id: t.me.id, primary, record }));
  return record;
}

describe('parsing', () => {
  it('reads a reading and its windows in the order 5 hours, week, week per model', () => {
    expect(reading('x')).toBeNull();
    expect(reading({ fetched_at: 5, windows: [] })).toBeNull();
    expect(reading({ fetched_at: 'soon', windows: [] })).toBeNull();
    expect(reading({ fetched_at: AT, windows: 'x' })).toBeNull();
    const found = reading(
      measured([
        win('weekly:sonnet', 3),
        win('seven_day', 50, null),
        win('weekly:opus', 4),
        win('five_hour', 20),
        'x',
        { ...win('monthly', 1) },
        { ...win('five_hour', 1), window: 5 },
        win('five_hour', 'full' as never),
        win('five_hour', -1),
        win('five_hour', Infinity),
        win('five_hour', 1, 'soon'),
        { window: 'five_hour', used_percent: 1 },
      ]),
    );
    expect(found).toEqual({
      fetchedAt: ms(AT),
      deviceId: DEVICE,
      unreadable: false,
      windows: [
        { window: 'five_hour', usedPercent: 20, resetsAt: ms(LATER) },
        { window: 'seven_day', usedPercent: 50, resetsAt: null },
        { window: 'weekly:opus', usedPercent: 4, resetsAt: ms(LATER) },
        { window: 'weekly:sonnet', usedPercent: 3, resetsAt: ms(LATER) },
      ],
    });
    expect(reading({ fetched_at: AT, device_id: null, unreadable: true, windows: [] })).toEqual({
      fetchedAt: ms(AT),
      deviceId: null,
      unreadable: true,
      windows: [],
    });
    const windows = (names: string[]) => names.map((name) => ({ window: name, usedPercent: 1, resetsAt: null }));
    expect(
      ordered(windows(['weekly:b', 'weekly:a', 'seven_day', 'weekly:a', 'five_hour'])).map((w) => w.window),
    ).toEqual(['five_hour', 'seven_day', 'weekly:a', 'weekly:a', 'weekly:b']);
  });

  it('refuses a malformed list and leaves malformed items out', () => {
    expect(codeOf(() => listedItems(null))).toBe('unavailable');
    expect(codeOf(() => listedItems({ subscriptions: 'x' }))).toBe('unavailable');
    const found = listedItems({
      subscriptions: [
        'x',
        item(1, { id: 1 }),
        item(2, { primary: 'yes' }),
        item(3, { primary: true, reading: measured([]) }),
        item(4, { updated_at: 'never' }),
      ],
    });
    expect(found).toEqual([
      {
        id: id(3),
        primary: true,
        reading: { fetchedAt: ms(AT), deviceId: DEVICE, unreadable: false, windows: [] },
        updatedAt: ms(AT),
      },
      { id: id(4), primary: false, reading: null, updatedAt: null },
    ]);
  });

  it('reads the opened body leniently', () => {
    expect(codeOf(() => openedBody('x'))).toBe('params_invalid');
    expect(
      openedBody({ ...SUBSCRIPTION, name: 'Team', note: 'for the night', use: { pool: true, orgs: ['a', 1] } }),
    ).toEqual({
      name: 'Team',
      note: 'for the night',
      email: 'claude@example.com',
      token: true,
      use: { pool: true, orgs: ['a'] },
    });
    expect(openedBody({ token: '', name: '', note: 'n'.repeat(501), email: 5, use: 'x' })).toEqual({
      name: null,
      note: null,
      email: null,
      token: false,
      use: null,
    });
    expect(openedBody({ token: 5, name: 'n'.repeat(65), use: { pool: 'yes', orgs: [] } })).toMatchObject({
      name: null,
      token: false,
      use: null,
    });
    expect(openedBody({ use: { pool: false, orgs: 'x' } }).use).toBeNull();
  });
});

describe('loadSubscriptions', () => {
  it('opens every record, shows one that does not open with its code and leaves out one the hub no longer has', async () => {
    const t = await credWorld();
    const other = await idOf('org other');
    setProfile(t.store, {
      orgs: [
        { org_id: t.org, role: 'admin', private: true, default_wg: t.wg },
        { org_id: other, role: 'member', private: false, default_wg: t.wg },
      ],
    });
    // the log of the further org cannot be read: the records are still opened
    t.context.refreshLog.mockRejectedValueOnce(new Error('offline'));
    const stranger = await actor('stranger');
    const list = [
      item(1, { reading: measured([win('five_hour', 20), win('seven_day', 50)]) }),
      item(2, { primary: true, reading: measured([win('seven_day', 80)]) }),
      item(3),
      item(4, { reading: measured([], { unreadable: true }) }),
      item(5),
      item(6),
      item(7),
      item(8),
      item(9),
      item(10),
      item(11),
      item(12),
      item(13),
      item(14),
      item(15, { updated_at: LATER }),
    ];
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: list }));
    // 1: a further subscription, logged in, measured, with its use
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Team', note: 'night', use: { pool: true, orgs: [t.org] } });
    // 2: the primary record, written by the device that logged it in
    await serveRecord(t, 2, SUBSCRIPTION, { author: t.device }, true);
    // 3: not logged in (no token), without use
    await serveRecord(t, 3, { kind: 'setup_token', email: null, name: 'Spare' });
    // 4: logged in, the usage endpoint refuses the token
    await serveRecord(t, 4, { ...SUBSCRIPTION, name: 'Beta' });
    // 5: logged in, not measured yet, same name as 4
    await serveRecord(t, 5, { ...SUBSCRIPTION, name: 'Beta' });
    // 6: gone at the hub (skipped); 7: refused otherwise
    serve(t, 6, () => {
      throw new HubError('not_found', 404);
    });
    serve(t, 7, () => {
      throw new HubError('forbidden', 403);
    });
    // 8: no answer the client understands
    serve(t, 8, () => {
      throw new Error('broken');
    });
    // 9–13: the header does not belong here
    serve(t, 9, () => 'x');
    serve(t, 10, () => ({ record: 'x' }));
    await serveRecord(t, 11, SUBSCRIPTION, { id: id(1) });
    const foreign = await storedRecord(t, KIND, SUBSCRIPTION, { id: id(12) });
    serve(t, 12, () => ({ record: { ...foreign, header: { ...foreign.header, owner: stranger.id } } }));
    const github = await storedRecord(t, 'github', SUBSCRIPTION, { id: id(13) });
    serve(t, 13, () => ({ record: github }));
    // 14: written by somebody who may not; 15: under a CK of an epoch the user has no key of
    await serveRecord(t, 14, SUBSCRIPTION, { author: stranger });
    await serveRecord(t, 15, SUBSCRIPTION, { epoch: 2 });

    const rows = await loadSubscriptions(t.context);
    expect(t.context.refreshLog).toHaveBeenCalledTimes(1);
    expect(t.context.refreshLog).toHaveBeenCalledWith(other);
    const byKey = Object.fromEntries(rows.map((row) => [row.key, row]));
    expect(rows.map((row) => row.key)).toEqual([
      id(2),
      id(7),
      id(8),
      id(9),
      id(10),
      id(11),
      id(12),
      id(13),
      id(14),
      id(15),
      id(4),
      id(5),
      id(3),
      id(1),
    ]);
    expect(byKey[id(2)]).toEqual({
      key: id(2),
      provider: 'claude',
      source: 'record',
      primary: true,
      name: null,
      note: null,
      email: 'claude@example.com',
      status: 'logged_in',
      code: null,
      use: 'own',
      state: null,
      reading: { fetchedAt: ms(AT), deviceId: DEVICE, unreadable: false, windows: [expect.anything()] },
      release: null,
      changedAt: ms(AT),
    });
    expect(byKey[id(1)]).toMatchObject({
      name: 'Team',
      note: 'night',
      status: 'logged_in',
      use: { pool: true, orgs: [t.org] },
    });
    expect(byKey[id(3)]).toMatchObject({
      name: 'Spare',
      email: null,
      status: 'not_logged_in',
      use: { pool: false, orgs: [] },
    });
    expect(byKey[id(4)]).toMatchObject({ status: 'not_readable' });
    expect(byKey[id(5)]).toMatchObject({ status: 'logged_in', reading: null });
    const codes = Object.fromEntries(
      rows.filter((row) => row.status === 'unverifiable').map((row) => [row.key, row.code]),
    );
    expect(codes).toEqual({
      [id(7)]: 'forbidden',
      [id(8)]: 'unavailable',
      [id(9)]: 'header_invalid',
      [id(10)]: 'header_invalid',
      [id(11)]: 'header_invalid',
      [id(12)]: 'header_invalid',
      [id(13)]: 'header_invalid',
      [id(14)]: 'author_not_writer',
      [id(15)]: 'epoch_stale',
    });
    expect(byKey[id(15)]).toMatchObject({ name: null, email: null, use: null, changedAt: ms(LATER) });
    expect(byKey[id(6)]).toBeUndefined();
  });

  it('opens nothing without a session or an unlocked identity', async () => {
    const t = await credWorld();
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [item(1)] }));
    await serveRecord(t, 1, SUBSCRIPTION);
    setIdentity(t.store, null);
    expect((await loadSubscriptions(t.context)).map((row) => [row.status, row.code])).toEqual([
      ['unverifiable', 'unauthorized'],
    ]);
    const context = { ...t.context, store: createStore() };
    expect((await loadSubscriptions(context)).map((row) => row.code)).toEqual(['unauthorized']);
  });

  it('reads no operator subscriptions without the platform log or the role', async () => {
    const empty = { subscriptions: [] };
    const without = await credWorld({ noPlatform: true });
    without.client.on('GET /v1/me/subscriptions', () => empty);
    expect(await loadSubscriptions(without.context)).toEqual([]);
    const t = await credWorld();
    t.client.on('GET /v1/me/subscriptions', () => empty);
    expect(await loadSubscriptions(t.context)).toEqual([]);
    expect(t.client.of(`GET /v1/orgs/${t.org}/quotas`)).toHaveLength(0);
    expect(t.context.refreshLog).not.toHaveBeenCalled();
  });

  it('reads the operator subscriptions of the granted organizations once per label, the newest read', async () => {
    const t = await credWorld();
    const [second, refused] = await Promise.all([idOf('org second'), idOf('org refused')]);
    const root = await ed25519KeyPair(await seed('platform root'));
    const fresh = await appendPlatform(null, t.platform.entries, t.platform.root);
    const entries = await buildPlatformEntries(t.platform.state.headValue(), root.privateKey, [
      { type: 'role_grant', subject: t.me.id, role: OPERATOR_ROLE },
      { type: 'org_operator_subscriptions', org: t.org, granted: true },
      { type: 'org_operator_subscriptions', org: second, granted: true },
      { type: 'org_operator_subscriptions', org: refused, granted: false },
    ]);
    setPlatform(t.store, await appendPlatform(fresh, entries, t.platform.root));
    setProfile(t.store, {
      orgs: [t.org, second, refused].map((org) => ({ org_id: org, role: 'admin', private: false, default_wg: t.wg })),
    });
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [] }));
    const sub = (label: string, fetched: string | null, used: number | null, readable = true) => ({
      label,
      state: 'usable',
      readable,
      used_percent: used,
      resets_at: used === null ? null : LATER,
      limited_at: null,
      until: null,
      fetched_at: fetched,
    });
    const quotas = (subscriptions: unknown[]) => ({
      own: { windows: [], unreadable: null, limited: null },
      operator: { granted: true, subscriptions },
      platform: { available: true },
      summary: { usable: 0, exhausted: 0, next_release: null },
    });
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () =>
      quotas([sub('d', AT, 10), sub('a', AT, 40), sub('b', null, null, false), sub('c', LATER, null)]),
    );
    t.client.on(`GET /v1/orgs/${second}/quotas`, () =>
      quotas([sub('a', LATER, 70), sub('b', AT, 5), sub('c', EARLIER, 99), sub('d', null, null)]),
    );
    const rows = await loadSubscriptions(t.context);
    expect(t.client.of(`GET /v1/orgs/${refused}/quotas`)).toHaveLength(0);
    expect(rows.map((row) => [row.key, row.status, row.reading?.windows ?? null])).toEqual([
      ['operator:a', 'measured', [{ window: FULLEST, usedPercent: 70, resetsAt: ms(LATER) }]],
      ['operator:b', 'measured', [{ window: FULLEST, usedPercent: 5, resetsAt: ms(LATER) }]],
      ['operator:c', 'measured', []],
      ['operator:d', 'measured', [{ window: FULLEST, usedPercent: 10, resetsAt: ms(LATER) }]],
    ]);
    expect(rows[0]).toEqual({
      key: 'operator:a',
      provider: 'claude',
      source: 'operator',
      primary: false,
      name: 'a',
      note: null,
      email: null,
      status: 'measured',
      code: null,
      use: { pool: true, orgs: [] },
      state: 'usable',
      reading: { fetchedAt: ms(LATER), deviceId: null, unreadable: false, windows: expect.anything() },
      release: null,
      changedAt: null,
    });
    // not readable and never read: no reading; the end of the latest observed limit is carried as the release
    t.client.on(`GET /v1/orgs/${second}/quotas`, () =>
      quotas([{ ...sub('e', null, null), state: 'exhausted', limited_at: AT, until: LATER }]),
    );
    const again = await loadSubscriptions(t.context);
    expect(again.find((row) => row.key === 'operator:b')).toMatchObject({ status: 'not_readable', reading: null });
    const locked = again.find((row) => row.key === 'operator:e')!;
    expect(locked).toMatchObject({ state: 'exhausted', reading: null, release: ms(LATER) });
    expect(availabilityOf(locked, ms(AT))).toEqual({ state: 'limited', window: null, release: ms(LATER) });
  });

  it("carries the runner's limit of the own subscription into the primary record, reading each org once", async () => {
    const t = await credWorld();
    const [refusing, second] = await Promise.all([idOf('org refusing'), idOf('org second')]);
    const root = await ed25519KeyPair(await seed('platform root'));
    const fresh = await appendPlatform(null, t.platform.entries, t.platform.root);
    const entries = await buildPlatformEntries(t.platform.state.headValue(), root.privateKey, [
      { type: 'role_grant', subject: t.me.id, role: OPERATOR_ROLE },
      { type: 'org_operator_subscriptions', org: t.org, granted: true },
    ]);
    setPlatform(t.store, await appendPlatform(fresh, entries, t.platform.root));
    const member = (org: string) => ({ org_id: org, role: 'member', private: false, default_wg: t.wg });
    setProfile(t.store, { orgs: [refusing, t.org, second].map(member) });
    // the windows of the own subscription still show room: the runner locked it after refused requests
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [
        item(1, { primary: true, reading: measured([win('five_hour', 40), win('seven_day', 10)]) }),
        item(2, { reading: measured([win('seven_day', 10)]) }),
      ],
    }));
    await serveRecord(t, 1, SUBSCRIPTION, { author: t.device }, true);
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Team' });
    const answer = (limited: unknown) => ({
      own: { windows: [], unreadable: null, limited },
      operator: { granted: true, subscriptions: [] },
      platform: { available: true },
      summary: { usable: 0, exhausted: 1, next_release: null },
    });
    const release = '2026-11-24T13:35:00.000Z';
    t.client.on(`GET /v1/orgs/${refusing}/quotas`, () => {
      throw new HubError('forbidden', 403);
    });
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () => answer({ at: AT, until: release, readable: false }));
    const rows = await loadSubscriptions(t.context);
    expect(rows.map((row) => [row.key, row.state, row.release])).toEqual([
      [id(1), 'exhausted', ms(release)],
      [id(2), null, null],
    ]);
    // the first organization that answers names it; the operator part reads the same answer, not a second one
    expect(t.client.of(`GET /v1/orgs/${t.org}/quotas`)).toHaveLength(1);
    expect(t.client.of(`GET /v1/orgs/${second}/quotas`)).toHaveLength(0);
    expect(availabilityOf(rows[0]!, ms(AT))).toEqual({
      state: 'limited',
      window: { window: 'five_hour', usedPercent: 40, resetsAt: ms(LATER) },
      release: ms(release),
    });
    // after its release the windows decide again
    expect(availabilityOf(rows[0]!, ms(release) + 5 * 60_000)?.state).toBe('usable');
    // a limit without a release locks until a newer limit names one, as at the hub
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () => answer({ at: AT, until: null, readable: false }));
    expect((await loadSubscriptions(t.context))[0]).toMatchObject({ key: id(1), state: 'exhausted', release: null });
    // no limit, or no organization that answers: nothing is carried
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () => answer(null));
    expect((await loadSubscriptions(t.context))[0]).toMatchObject({ key: id(1), state: null, release: null });
    setProfile(t.store, { orgs: [member(refusing)] });
    expect((await loadSubscriptions(t.context))[0]).toMatchObject({ key: id(1), state: null, release: null });
  });
});

describe('loadSubscriptions (review KOR-68)', () => {
  it('lists a repeated ID once and shows a record with a forged signature as "cannot be opened" with its reading', async () => {
    const t = await credWorld();
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [item(1, { reading: measured([win('seven_day', 130)]) }), item(1), item(2)],
    }));
    const record = (await serveRecord(t, 1, SUBSCRIPTION)) as { sig: string };
    serve(t, 1, () => ({ owner_id: t.me.id, primary: false, record: { ...record, sig: 'A'.repeat(86) } }));
    await serveRecord(t, 2, SUBSCRIPTION);
    const rows = await loadSubscriptions(t.context);
    expect(rows.map((row) => [row.key, row.status])).toEqual([
      [id(1), 'unverifiable'],
      [id(2), 'logged_in'],
    ]);
    expect(rows[0]!.code).not.toBeNull();
    // more than 100 % is kept as measured (the bar is full, the figure says it)
    expect(rows[0]!.reading?.windows).toEqual([{ window: 'seven_day', usedPercent: 130, resetsAt: ms(LATER) }]);
  });

  it('shows the readings when the own keys cannot be read', async () => {
    const t = await credWorld();
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [item(1, { reading: measured([win('seven_day', 40)]) })],
    }));
    await serveRecord(t, 1, SUBSCRIPTION);
    t.client.on('GET /v1/wraps', () => {
      throw new HubError('unavailable', 503);
    });
    const rows = await loadSubscriptions(t.context);
    expect(rows.map((row) => [row.status, row.code, row.reading?.windows.length])).toEqual([
      ['unverifiable', 'epoch_stale', 1],
    ]);
  });

  it('leaves out an organization whose quotas cannot be read, never the others', async () => {
    const t = await credWorld();
    const [refusing, malformed] = await Promise.all([idOf('org refusing'), idOf('org malformed')]);
    const root = await ed25519KeyPair(await seed('platform root'));
    const fresh = await appendPlatform(null, t.platform.entries, t.platform.root);
    const entries = await buildPlatformEntries(t.platform.state.headValue(), root.privateKey, [
      { type: 'role_grant', subject: t.me.id, role: OPERATOR_ROLE },
      ...[t.org, refusing, malformed].map((org) => ({ type: 'org_operator_subscriptions', org, granted: true })),
    ]);
    setPlatform(t.store, await appendPlatform(fresh, entries, t.platform.root));
    setProfile(t.store, {
      orgs: [refusing, malformed, t.org].map((org) => ({
        org_id: org,
        role: 'admin',
        private: false,
        default_wg: t.wg,
      })),
    });
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [] }));
    t.client.on(`GET /v1/orgs/${refusing}/quotas`, () => {
      throw new HubError('forbidden', 403);
    });
    t.client.on(`GET /v1/orgs/${malformed}/quotas`, () => ({ own: null }));
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () => ({
      own: { windows: [], unreadable: null, limited: null },
      operator: {
        granted: true,
        subscriptions: [
          {
            label: 'a',
            state: 'usable',
            readable: true,
            used_percent: 30,
            resets_at: LATER,
            limited_at: null,
            until: null,
            fetched_at: AT,
          },
        ],
      },
      platform: { available: true },
      summary: { usable: 1, exhausted: 0, next_release: null },
    }));
    expect((await loadSubscriptions(t.context)).map((row) => row.key)).toEqual(['operator:a']);
  });
});

describe('token files named like an own record', () => {
  it('lists only the record, with the reading of the file when the record has none', async () => {
    const t = await credWorld();
    const root = await ed25519KeyPair(await seed('platform root'));
    const fresh = await appendPlatform(null, t.platform.entries, t.platform.root);
    const entries = await buildPlatformEntries(t.platform.state.headValue(), root.privateKey, [
      { type: 'role_grant', subject: t.me.id, role: OPERATOR_ROLE },
      { type: 'org_operator_subscriptions', org: t.org, granted: true },
    ]);
    setPlatform(t.store, await appendPlatform(fresh, entries, t.platform.root));
    setProfile(t.store, { orgs: [{ org_id: t.org, role: 'admin', private: false, default_wg: t.wg }] });
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [item(1, { reading: measured([win('seven_day', 12)]) }), item(2), item(3)],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Kuno' });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Abo5' });
    await serveRecord(t, 3, { ...SUBSCRIPTION });
    const file = (label: string, used: number) => ({
      label,
      state: 'usable',
      readable: true,
      used_percent: used,
      resets_at: LATER,
      limited_at: null,
      until: null,
      fetched_at: AT,
    });
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () => ({
      own: { windows: [], unreadable: null, limited: null },
      operator: { granted: true, subscriptions: [file('kuno', 90), file('ABO5', 40), file('other', 5)] },
      platform: { available: true },
      summary: { usable: 3, exhausted: 0, next_release: null },
    }));
    const rows = await loadSubscriptions(t.context);
    expect(rows.map((row) => [row.key, row.source, row.reading?.windows[0]?.usedPercent ?? null])).toEqual([
      [id(3), 'record', null],
      [id(2), 'record', 40],
      [id(1), 'record', 12],
      ['operator:other', 'operator', 5],
    ]);
    expect(rows.slice(0, 3).map((row) => [row.state, row.release])).toEqual([
      [null, null],
      [null, null],
      [null, null],
    ]);
  });

  it('keeps the lock of an exhausted file on the record, with or without a reading of its own', async () => {
    const t = await credWorld();
    const root = await ed25519KeyPair(await seed('platform root'));
    const fresh = await appendPlatform(null, t.platform.entries, t.platform.root);
    const entries = await buildPlatformEntries(t.platform.state.headValue(), root.privateKey, [
      { type: 'role_grant', subject: t.me.id, role: OPERATOR_ROLE },
      { type: 'org_operator_subscriptions', org: t.org, granted: true },
    ]);
    setPlatform(t.store, await appendPlatform(fresh, entries, t.platform.root));
    setProfile(t.store, { orgs: [{ org_id: t.org, role: 'admin', private: false, default_wg: t.wg }] });
    // the own reading of 1 shows room: the runner's lock came from a refused request below 100 %
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [item(1, { reading: measured([win('seven_day', 12)]) }), item(2)],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Kuno' });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Abo5' });
    const exhausted = (label: string, used: number) => ({
      label,
      state: 'exhausted',
      readable: true,
      used_percent: used,
      resets_at: LATER,
      limited_at: AT,
      until: LATER,
      fetched_at: AT,
    });
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () => ({
      own: { windows: [], unreadable: null, limited: null },
      operator: { granted: true, subscriptions: [exhausted('kuno', 40), exhausted('abo5', 60)] },
      platform: { available: true },
      summary: { usable: 0, exhausted: 2, next_release: LATER },
    }));
    const rows = await loadSubscriptions(t.context);
    expect(rows.map((row) => [row.key, row.source, row.state, row.release])).toEqual([
      [id(2), 'record', 'exhausted', ms(LATER)],
      [id(1), 'record', 'exhausted', ms(LATER)],
    ]);
    expect(rows.map((row) => row.reading?.windows[0]?.usedPercent)).toEqual([60, 12]);
    const limited = { state: 'limited', release: ms(LATER) };
    for (const row of rows) expect(availabilityOf(row, ms(AT))).toMatchObject(limited);
  });
});

const rowOf = (key: string, provider: string, windows: QuotaWindow[] | null, fetchedAt = ms(AT)): SubscriptionRow => ({
  key,
  provider,
  source: 'record',
  primary: false,
  name: null,
  note: null,
  email: null,
  status: 'logged_in',
  code: null,
  use: null,
  state: null,
  reading: windows === null ? null : { fetchedAt, deviceId: null, unreadable: false, windows },
  release: null,
  changedAt: null,
});
const w = (name: string, used: number): QuotaWindow => ({ window: name, usedPercent: used, resetsAt: null });

describe('providers', () => {
  it('names a provider, an unknown one by its ID', () => {
    expect(providerName('claude')).toBe('Claude');
    expect(providerName('openai')).toBe('ChatGPT');
    expect(providerName('mistral')).toBe('mistral');
  });

  describe('what an account offers now', () => {
    const now = ms(AT);
    const at = (name: string, used: number, resetsAt: number | null): QuotaWindow => ({
      window: name,
      usedPercent: used,
      resetsAt,
    });
    const hours = (n: number) => now + n * 3600_000;

    it('is nothing without a reading or without a window', () => {
      expect(availabilityOf(rowOf('a', 'claude', null), now)).toBeNull();
      expect(availabilityOf(rowOf('a', 'claude', []), now)).toBeNull();
    });

    it('is locked until the 5-hour reset when the 5 hours are used up and the week is at 0 %', () => {
      const fiveHour = at('five_hour', 100, hours(3.8));
      const row = rowOf('a', 'claude', [fiveHour, at('seven_day', 0, hours(6 * 24 + 20))]);
      expect(availabilityOf(row, now)).toEqual({ state: 'limited', window: fiveHour, release: hours(3.8) });
    });

    it('shows the tightest active window, not the week', () => {
      const fiveHour = at('five_hour', 3, hours(4));
      expect(availabilityOf(rowOf('a', 'claude', [fiveHour, at('seven_day', 0, hours(100))]), now)).toEqual({
        state: 'usable',
        window: fiveHour,
      });
      const model = at('weekly:x', 60, null);
      expect(
        availabilityOf(rowOf('a', 'claude', [at('five_hour', 20, hours(1)), model, at('weekly:y', 5, null)]), now),
      ).toEqual({ state: 'usable', window: model });
      // a tie keeps the first window in order (5 hours before the week)
      const first = at('five_hour', 40, hours(1));
      expect(availabilityOf(rowOf('a', 'claude', [first, at('seven_day', 40, hours(50))]), now)?.window).toBe(first);
    });

    it('does not count a used-up week per model as a limit: only the windows of the whole subscription lock', () => {
      const model = at('weekly:x', 100, hours(30));
      expect(availabilityOf(rowOf('a', 'claude', [at('five_hour', 1, hours(1)), model]), now)).toEqual({
        state: 'usable',
        window: model,
      });
      expect(availabilityOf(rowOf('a', 'claude', [model]), now)).toEqual({ state: 'usable', window: model });
      expect(locks(model)).toBe(false);
      expect([at('five_hour', 100, null), at('seven_day', 100, null), at(FULLEST, 100, null)].map(locks)).toEqual([
        true,
        true,
        true,
      ]);
      expect(locks(at('seven_day', 99.9, null))).toBe(false);
    });

    it('names the used-up window that releases last, an unknown release last of all', () => {
      const week = at('seven_day', 100, hours(48));
      expect(availabilityOf(rowOf('a', 'claude', [at('five_hour', 100, hours(1)), week]), now)?.window).toBe(week);
      expect(availabilityOf(rowOf('a', 'claude', [week, at('five_hour', 120, hours(1))]), now)?.window).toBe(week);
      const open = at('five_hour', 100, null);
      expect(availabilityOf(rowOf('a', 'claude', [week, open]), now)?.window).toBe(open);
      expect(availabilityOf(rowOf('a', 'claude', [open, week]), now)?.window).toBe(open);
    });

    it('leaves out a window that has reset since the reading', () => {
      const week = at('seven_day', 20, hours(30));
      expect(availabilityOf(rowOf('a', 'claude', [at('five_hour', 100, now), week]), now)).toEqual({
        state: 'usable',
        window: week,
      });
      expect(availabilityOf(rowOf('a', 'claude', [at('five_hour', 100, hours(-1))]), now)).toEqual({
        state: 'stale',
        window: null,
      });
    });

    it('marks an old reading with room as stale, never as free; a used-up window stays locked', () => {
      const fiveHour = at('five_hour', 0, hours(4));
      const old = now - STALE_MS - 1;
      expect(availabilityOf(rowOf('a', 'claude', [fiveHour], old), now)).toEqual({ state: 'stale', window: fiveHour });
      expect(availabilityOf(rowOf('a', 'claude', [fiveHour], now - STALE_MS), now)?.state).toBe('usable');
      const used = at('five_hour', 100, hours(2));
      expect(availabilityOf(rowOf('a', 'claude', [used], old), now)).toEqual({
        state: 'limited',
        window: used,
        release: hours(2),
      });
    });

    it('holds an operator subscription the runner does not use for another reason, whatever its reading shows', () => {
      const inState = (state: string, windows: QuotaWindow[] | null): SubscriptionRow => ({
        ...rowOf('o', 'claude', windows),
        state,
      });
      const fullest = at(FULLEST, 20, hours(2));
      for (const state of ['blocked', 'deferred', 'ignored', 'paused'])
        expect(availabilityOf(inState(state, [fullest]), now)).toEqual({
          state: 'held',
          reason: state,
          window: fullest,
        });
      // a used-up window does not turn it into a lock with a release: the runner refuses the file anyway
      const used = at(FULLEST, 100, hours(2));
      expect(availabilityOf(inState('blocked', [used]), now)).toEqual({
        state: 'held',
        reason: 'blocked',
        window: used,
      });
      // an old reading, a reading without a quota value, a window that has reset since, or no reading at all
      expect(availabilityOf(inState('blocked', [fullest]), now + STALE_MS + 1)?.state).toBe('held');
      expect(availabilityOf(inState('deferred', []), now)).toEqual({ state: 'held', reason: 'deferred', window: null });
      expect(availabilityOf(inState('deferred', [at(FULLEST, 20, hours(-1))]), now)).toEqual({
        state: 'held',
        reason: 'deferred',
        window: null,
      });
      expect(availabilityOf(inState('ignored', null), now)).toEqual({ state: 'held', reason: 'ignored', window: null });
    });

    it('locks an exhausted operator subscription until the release the hub sends, with or without a reading', () => {
      const fullest = at(FULLEST, 80, hours(2));
      const exhausted = (windows: QuotaWindow[] | null, release: number | null = hours(5)): SubscriptionRow => ({
        ...rowOf('o', 'claude', windows),
        state: 'exhausted',
        release,
      });
      // locked by a refused request below 100 %: the release is the hub's, not the reset of the window
      expect(availabilityOf(exhausted([fullest]), now)).toEqual({
        state: 'limited',
        window: fullest,
        release: hours(5),
      });
      const used = at(FULLEST, 100, hours(2));
      expect(availabilityOf(exhausted([used]), now)).toEqual({ state: 'limited', window: used, release: hours(5) });
      // a used-up window that resets after the hub's release keeps the subscription locked until its reset
      const later = at(FULLEST, 100, hours(48));
      expect(availabilityOf(exhausted([later]), now)).toEqual({ state: 'limited', window: later, release: hours(48) });
      // an unknown reset or an unknown release of the hub leaves the release unknown
      const open = at(FULLEST, 100, null);
      expect(availabilityOf(exhausted([open]), now)).toEqual({ state: 'limited', window: open, release: null });
      expect(availabilityOf(exhausted([used], null), now)).toEqual({ state: 'limited', window: used, release: null });
      expect(availabilityOf(exhausted([]), now)).toEqual({ state: 'limited', window: null, release: hours(5) });
      expect(availabilityOf(exhausted([], null), now)).toEqual({ state: 'limited', window: null, release: null });
      // locked before the first read: still counted as locked
      expect(availabilityOf(exhausted(null), now)).toEqual({ state: 'limited', window: null, release: hours(5) });
      expect(availabilityOf({ ...rowOf('o', 'claude', null), state: 'usable' }, now)).toBeNull();
      expect(availabilityOf({ ...rowOf('o', 'claude', [fullest]), state: 'usable' }, now)?.state).toBe('usable');
    });

    it('no longer locks an exhausted operator subscription once the release has passed: the windows decide', () => {
      const exhausted = (windows: QuotaWindow[] | null, release: number): SubscriptionRow => ({
        ...rowOf('o', 'claude', windows),
        state: 'exhausted',
        release,
      });
      const fullest = at(FULLEST, 80, hours(2));
      expect(availabilityOf(exhausted([fullest], hours(-1)), now)).toEqual({ state: 'usable', window: fullest });
      expect(availabilityOf(exhausted([fullest], now), now)).toEqual({ state: 'usable', window: fullest });
      // the used-up window has reset since the measurement
      expect(availabilityOf(exhausted([at(FULLEST, 100, hours(-1))], hours(-1)), now)).toEqual({
        state: 'stale',
        window: null,
      });
      // without a measurement nothing is known any more
      expect(availabilityOf(exhausted([], hours(-1)), now)).toBeNull();
      expect(availabilityOf(exhausted(null, hours(-1)), now)).toBeNull();
    });

    it('locks from 100 % used on', () => {
      expect(LIMIT_PERCENT).toBe(100);
      expect(availabilityOf(rowOf('a', 'claude', [at('five_hour', 99.9, hours(1))]), now)?.state).toBe('usable');
    });
  });

  it('totals a window over several accounts: the mean, every account weighted equally', () => {
    const totals = totalWindows([
      rowOf('a', 'claude', [w('seven_day', 99), w('five_hour', 40)], ms(LATER)),
      rowOf('b', 'claude', [w('seven_day', 60), w('five_hour', 10)], ms(AT)),
      rowOf('c', 'claude', [w('seven_day', 81), w('weekly:opus', 30)], ms(LATER)),
    ]);
    expect(totals).toEqual([
      { window: 'five_hour', usedPercent: 25, resetsAt: null, accounts: 2, measuredAt: ms(AT) },
      { window: 'seven_day', usedPercent: 80, resetsAt: null, accounts: 3, measuredAt: ms(AT) },
      { window: 'weekly:opus', usedPercent: 30, resetsAt: null, accounts: 1, measuredAt: ms(LATER) },
    ]);
    // nine accounts, one of them nearly used up: the total, not the fullest account
    const nine = Array.from({ length: 9 }, (_, n) => rowOf(`s${n}`, 'claude', [w('seven_day', n === 0 ? 99 : 80)]));
    expect(totalWindows(nine)[0]).toMatchObject({ window: 'seven_day', accounts: 9 });
    expect(totalWindows(nine)[0]!.usedPercent).toBeCloseTo((99 + 8 * 80) / 9);
  });

  it('leaves an account without the window out of its total', () => {
    const totals = totalWindows([
      rowOf('a', 'claude', [w('five_hour', 90), w('seven_day', 20)]),
      rowOf('b', 'claude', [w('seven_day', 40)]),
      rowOf('c', 'claude', [w(FULLEST, 70)]),
      rowOf('d', 'claude', [], ms(LATER)),
    ]);
    expect(totals.map((total) => [total.window, total.usedPercent, total.accounts])).toEqual([
      ['five_hour', 90, 1],
      ['seven_day', 30, 2],
      [FULLEST, 70, 1],
    ]);
    // a window repeated in one reading counts once for that account
    expect(totalWindows([rowOf('a', 'claude', [w('seven_day', 10), w('seven_day', 90)])])[0]).toMatchObject({
      usedPercent: 10,
      accounts: 1,
    });
  });

  it('has no total when nothing is measured', () => {
    expect(totalWindows([])).toEqual([]);
    expect(totalWindows([rowOf('a', 'claude', null), rowOf('b', 'claude', [])])).toEqual([]);
    expect(providerGroups([rowOf('a', 'claude', null), rowOf('b', 'claude', [])])[0]).toMatchObject({
      headline: null,
      headlineAt: null,
      windows: [],
    });
  });

  it('takes the time to the next reset of the counted accounts', () => {
    const reset = (name: string, used: number, at: string | null): QuotaWindow => ({
      window: name,
      usedPercent: used,
      resetsAt: at === null ? null : ms(at),
    });
    const totals = totalWindows([
      rowOf('a', 'claude', [reset('seven_day', 50, LATER), reset('five_hour', 10, null)]),
      rowOf('b', 'claude', [reset('seven_day', 50, EARLIER)]),
      rowOf('c', 'claude', [reset('seven_day', 50, null), reset('five_hour', 10, null)]),
      // a reset of an account without the window does not count
      rowOf('d', 'claude', [reset('weekly:opus', 50, '2026-11-24T00:00:00.000Z')]),
    ]);
    expect(totals.find((total) => total.window === 'seven_day')?.resetsAt).toBe(ms(EARLIER));
    expect(totals.find((total) => total.window === 'five_hour')?.resetsAt).toBeNull();
  });

  it('groups by provider with the total per window, by ID or by the used share of the total', () => {
    const rows = [
      rowOf('c1', 'claude', [w('five_hour', 30), w('seven_day', 50)], ms(AT)),
      rowOf('c2', 'claude', [w('seven_day', 80), w('five_hour', 10)], ms(LATER)),
      rowOf('c3', 'claude', [w(FULLEST, 99)], ms(EARLIER)),
      rowOf('o1', 'openai', null),
      rowOf('z1', 'zeta', [w(FULLEST, 95)]),
      rowOf('y1', 'yota', [w('seven_day', 100)]),
      rowOf('y2', 'yota', [w('seven_day', 20)]),
      rowOf('a1', 'alpha', null),
    ];
    const groups = providerGroups(rows);
    expect(groups.map((group) => group.provider)).toEqual(['alpha', 'claude', 'openai', 'yota', 'zeta']);
    const claude = groups[1]!;
    expect(claude).toMatchObject({
      name: 'Claude',
      headline: { window: 'seven_day', usedPercent: 65, accounts: 2 },
      windows: [
        { window: 'five_hour', usedPercent: 20, accounts: 2 },
        { window: 'seven_day', usedPercent: 65, accounts: 2 },
        { window: FULLEST, usedPercent: 99, accounts: 1 },
      ],
      newest: ms(LATER),
      // the oldest reading the headline counts (c3 has no week)
      headlineAt: ms(AT),
    });
    expect(claude.rows.map((found) => found.key)).toEqual(['c1', 'c2', 'c3']);
    expect(groups[2]).toMatchObject({ name: 'ChatGPT', headline: null, headlineAt: null, windows: [], newest: null });
    // without a week the fullest total window is the headline
    expect(groups[4]!.headline).toMatchObject({ window: FULLEST, usedPercent: 95 });
    // sorted by the total: yota (60 %) after claude (65 %), although one of its accounts is used up
    expect(providerGroups(rows, true).map((group) => group.provider)).toEqual([
      'zeta',
      'claude',
      'yota',
      'alpha',
      'openai',
    ]);
    expect(providerGroups([])).toEqual([]);
  });

  it('takes the fullest of several total windows as the headline when no account measured the week', () => {
    const [group] = providerGroups([
      rowOf('a', 'claude', [w('five_hour', 30), w('weekly:opus', 60)], ms(EARLIER)),
      rowOf('b', 'claude', [w('five_hour', 50), w(FULLEST, 20)], ms(AT)),
    ]);
    expect(group!.windows.map((total) => [total.window, total.usedPercent])).toEqual([
      ['five_hour', 40],
      [FULLEST, 20],
      ['weekly:opus', 60],
    ]);
    expect(group!.headline).toMatchObject({ window: 'weekly:opus', usedPercent: 60, accounts: 1 });
    expect(group!.headlineAt).toBe(ms(EARLIER));
  });

  it('colours by what is left', () => {
    expect([0, 69.9, 70, 89.9, 90, 140].map(usedLevel)).toEqual(['ok', 'ok', 'warn', 'warn', 'low', 'low']);
  });

  it('writes the time to a reset and the age of a read', () => {
    const now = ms(AT);
    expect(untilParts(now - 1000, now)).toEqual({ kind: 'due', a: 0, b: 0 });
    expect(untilParts(now, now)).toEqual({ kind: 'due', a: 0, b: 0 });
    expect(untilParts(now + 30_000, now)).toEqual({ kind: 'soon', a: 0, b: 0 });
    expect(untilParts(now + 5 * 60_000, now)).toEqual({ kind: 'min', a: 5, b: 0 });
    expect(untilParts(now + 125 * 60_000, now)).toEqual({ kind: 'h', a: 2, b: 5 });
    expect(untilParts(now + 27 * 3600_000, now)).toEqual({ kind: 'd', a: 1, b: 3 });
    expect(ageParts(now + 5000, now)).toEqual({ unit: 's', value: 0 });
    expect(ageParts(now - 30_000, now)).toEqual({ unit: 's', value: 30 });
    expect(ageParts(now - 5 * 60_000, now)).toEqual({ unit: 'min', value: 5 });
    expect(ageParts(now - 3 * 3600_000, now)).toEqual({ unit: 'h', value: 3 });
    expect(ageParts(now - 50 * 3600_000, now)).toEqual({ unit: 'd', value: 2 });
  });
});
