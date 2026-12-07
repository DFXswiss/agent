// U-WEB-subscriptions (KOR-68, rule E-30; data of KOR-69, ADR-090): "My subscriptions" – the list of
// `GET /v1/me/subscriptions` checked item by item, every `claude_subscription` record fetched and opened like an own
// record (header, author, epoch), a record that does not open shown with its code, a record the hub no longer has left
// out; the operator subscriptions of the token files for the holder of the platform role `operator` only (once per
// label, the newest read wins); the provider groups, the colour levels and the time parts.
import { describe, expect, it } from 'vitest';
import { ed25519KeyPair } from '../../../src/core/crypto/keys';
import { buildPlatformEntries } from '../../../src/core/log/entries';
import { appendPlatform } from '../../../src/core/log/platform';
import type { OperatorSubscription } from '../../../src/core/credentials/orgQuotas';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { setIdentity, setProfile } from '../../../src/core/store/slices/me';
import { blockOrg, setPlatform } from '../../../src/core/store/slices/orgs';
import {
  accountFree,
  ageParts,
  categoryOf,
  countedWindows,
  factors,
  headlineParts,
  sections,
  uncountedWindows,
  tightestReset,
  fileFable,
  forFable,
  freeLevel,
  FULLEST,
  isFable,
  KIND,
  listedItems,
  loadSubscriptions,
  OPERATOR_ROLE,
  openedBody,
  providerGroups,
  providerName,
  type QuotaWindow,
  reading,
  sharedGroups,
  sharedOrg,
  sharedRows,
  type SubscriptionRow,
  untilParts,
  unverifiable,
  usage,
  type Usage,
  viewOnly,
  windowProduct,
} from '../../../src/core/subscriptions/subscriptions';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../credentials/world';
import { actor, idOf, seed } from '../log/world';

const AT = '2026-11-24T13:05:00.000Z';
const LATER = '2026-11-24T14:05:00.000Z';
const EARLIER = '2026-11-24T12:05:00.000Z';
const ms = Date.parse;
const NOW_SHARED = ms(AT);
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
  });

  it("reads the hub's state of a subscription; it never derives one itself", () => {
    expect(usage(null)).toBeNull();
    expect(usage({ usable: 'yes', binding: null, release: null })).toBeNull();
    expect(usage({ usable: true, binding: 'seven_day', release: null })).toEqual({
      state: 'usable',
      binding: 'seven_day',
      release: null,
    });
    expect(usage({ usable: false, binding: 'five_hour', release: LATER })).toEqual({
      state: 'exhausted',
      binding: 'five_hour',
      release: ms(LATER),
    });
    // an unknown window or a malformed time is left out
    expect(usage({ usable: false, binding: 'weekly:opus', release: 'soon' })).toEqual({
      state: 'exhausted',
      binding: null,
      release: null,
    });
  });

  it('refuses a malformed list and leaves malformed items out', () => {
    expect(codeOf(() => listedItems(null))).toBe('unavailable');
    expect(codeOf(() => listedItems({ subscriptions: 'x' }))).toBe('unavailable');
    const found = listedItems({
      subscriptions: [
        'x',
        item(1, { id: 1 }),
        item(2, { primary: 'yes' }),
        item(3, { primary: true, reading: measured([]), state: { usable: true, binding: null, release: null } }),
        item(4, { updated_at: 'never' }),
      ],
    });
    expect(found).toEqual([
      {
        id: id(3),
        primary: true,
        reading: { fetchedAt: ms(AT), deviceId: DEVICE, unreadable: false, windows: [] },
        usage: { state: 'usable', binding: null, release: null },
        fableUsage: null,
        updatedAt: ms(AT),
        need: null,
      },
      // an older hub without `state`
      { id: id(4), primary: false, reading: null, usage: null, fableUsage: null, updatedAt: null, need: null },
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
      mailbox: false,
    });
    expect(openedBody({ token: '', name: '', note: 'n'.repeat(501), email: 5, use: 'x', mailbox: {} })).toEqual({
      name: null,
      note: null,
      email: null,
      token: false,
      use: null,
      mailbox: true,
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
      // the answer names no state (an older hub)
      usage: null,
      fableUsage: null,
      fableWindows: null,
      changedAt: ms(AT),
      need: null,
      mailbox: false,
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
    // never "not readable" (2026-12-01): an unreadable reading without the hub's need (an older hub) asks for a login
    expect(byKey[id(4)]).toMatchObject({
      status: 'login_needed',
      need: { cause: 'unreadable', blocker: 'manual', since: byKey[id(4)]!.reading!.fetchedAt },
    });
    expect(byKey[id(5)]).toMatchObject({ status: 'logged_in', reading: null });
    const codes = Object.fromEntries(
      rows.filter((row) => row.status === 'unverifiable').map((row) => [row.key, row.code]),
    );
    // a record the hub refused or did not serve now is no verdict on it: it keeps the hub's view, with the code
    // - and so is an author the logs do not know while the log of an org (here `other`, which did not load) is missing
    // (what the hub says about its use is no signed word of the owner: usable nowhere until it opens)
    expect([byKey[id(7)], byKey[id(8)], byKey[id(14)]].map((row) => [row?.status, row?.code, row?.usage])).toEqual([
      ['measured', 'forbidden', null],
      ['measured', 'unavailable', null],
      ['measured', 'author_not_writer', null],
    ]);
    expect(codes).toEqual({
      [id(9)]: 'header_invalid',
      [id(10)]: 'header_invalid',
      [id(11)]: 'header_invalid',
      [id(12)]: 'header_invalid',
      [id(13)]: 'header_invalid',
      [id(15)]: 'epoch_stale',
    });
    expect(byKey[id(15)]).toMatchObject({ name: null, email: null, use: null, changedAt: ms(LATER) });
    expect(byKey[id(6)]).toBeUndefined();
  });

  it('asks the hub again only for the records whose listed version changed (up to 200 per user)', async () => {
    const t = await credWorld();
    // a malformed item is left out of the list and of the versions
    let list: unknown[] = [item(1), item(2), 'x'];
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: list }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'One' });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Two' });
    const reads = (n: number) => t.client.of(`GET /v1/subscriptions/${id(n)}`).length;
    const names = async () => (await loadSubscriptions(t.context)).map((row) => row.name);
    expect(await names()).toEqual(['One', 'Two']);
    expect([reads(1), reads(2)]).toEqual([1, 1]);
    // nothing changed: nothing is read again, the kept answers are verified and opened again
    expect(await names()).toEqual(['One', 'Two']);
    expect([reads(1), reads(2)]).toEqual([1, 1]);
    // the second in a new version: only it is read
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Zwei' }, { version: 2 });
    list = [item(1), item(2, { version: 2 })];
    expect(await names()).toEqual(['One', 'Zwei']);
    expect([reads(1), reads(2)]).toEqual([1, 2]);
    // a record no longer listed is forgotten: listed again, it is read again
    list = [item(2, { version: 2 })];
    expect(await names()).toEqual(['Zwei']);
    list = [item(1), item(2, { version: 2 })];
    expect(await names()).toEqual(['One', 'Zwei']);
    expect([reads(1), reads(2)]).toEqual([2, 2]);
    // a refused read keeps nothing (the next load reads it again), and a list without a version reads every time
    serve(t, 1, () => {
      throw new HubError('forbidden', 403);
    });
    list = [item(1, { version: 2 }), item(2, { version: undefined })];
    expect((await loadSubscriptions(t.context)).map((row) => row.code)).toEqual(['forbidden', null]);
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'One' }, { version: 2 });
    expect(await names()).toEqual(['One', 'Zwei']);
    expect([reads(1), reads(2)]).toEqual([4, 4]);
    // a kept answer that is not a record is read again
    serve(t, 2, () => 'x');
    list = [item(2, { version: 3 })];
    await loadSubscriptions(t.context);
    await loadSubscriptions(t.context);
    expect(reads(2)).toBe(6);
  });

  it('opens nothing without a session or an unlocked identity', async () => {
    const t = await credWorld();
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [item(1)] }));
    await serveRecord(t, 1, SUBSCRIPTION);
    setIdentity(t.store, null);
    // nothing is opened, nothing judged: the hub's view stays
    expect((await loadSubscriptions(t.context)).map((row) => [row.status, row.code])).toEqual([
      ['measured', 'unauthorized'],
    ]);
    const context = { ...t.context, store: createStore() };
    expect((await loadSubscriptions(context)).map((row) => row.code)).toEqual(['unauthorized']);
  });

  it('lists the subscriptions of other owners the sessions may use after the own ones (ADR-703)', async () => {
    const t = await credWorld();
    const mineOf = (tokens: number, estimated: number | null) => ({
      since: EARLIER,
      until: AT,
      measured: null,
      requests: tokens > 0 ? 2 : 0,
      tokens,
      sessions: tokens > 0 ? 1 : 0,
      token_share: tokens > 0 ? 0.25 : 0,
      estimated_percent: estimated,
    });
    const task = { task_id: id(80), org_id: t.org, sessions: [id(81), 7], last_used_at: AT };
    const shared = {
      id: id(70),
      via: { pool: true, orgs: [] },
      reading: { fetched_at: AT, unreadable: false, windows: [win('five_hour', 40), win('seven_day', 20)] },
      state: { usable: true, binding: 'five_hour', release: null },
      fable_state: { usable: true, binding: 'five_hour', release: null },
      mine: { five_hour: mineOf(4000, 10), week: mineOf(0, null) },
      tasks: [
        task,
        { ...task, org_id: 1 },
        { ...task, task_id: 2 },
        { ...task, sessions: null },
        { task_id: id(82) },
        'x',
      ],
    };
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [item(1)],
      shared: [
        shared,
        shared, // a repeated ID: once
        { ...shared, id: id(71), via: null }, // malformed: left out
        { ...shared, id: id(72), mine: null }, // read: the page shows no `mine` (rule E-61)
        { id: 5 },
        'noise',
        { ...shared, id: id(73), reading: null, state: null, fable_state: null, tasks: null, mine: { week: 'x' } },
      ],
    }));
    await serveRecord(t, 1, SUBSCRIPTION);
    const rows = await loadSubscriptions(t.context);
    expect(rows.map((row) => [row.key, row.source])).toEqual([
      [id(1), 'record'],
      [id(70), 'shared'],
      [id(72), 'shared'],
      [id(73), 'shared'],
    ]);
    const [, row, , unread] = rows;
    expect(row).toMatchObject({
      name: null,
      email: null,
      primary: false,
      status: 'measured',
      use: { pool: true, orgs: [] },
      usage: { state: 'usable', binding: 'five_hour', release: null },
    });
    expect(row!.reading!.deviceId).toBeNull();
    // the hub's `mine` and `tasks` are not read: the user's own use and tasks are on "Who used how much" (rule E-61)
    expect(row!.shared).toEqual({ truncated: false, owner: null });
    expect(sharedRows({ shared: [shared], shared_truncated: true })[0]!.shared!.truncated).toBe(true);
    expect(categoryOf(row!)).toBe('workspace');
    expect(unread).toMatchObject({ reading: null, usage: null, shared: { truncated: false, owner: null } });
    // the headline counts them with the own ones
    const [workspace] = sections(rows, NOW_SHARED);
    expect(workspace!.rows.map((found) => found.key)).toContain(id(70));
    // an older hub sends none; an item without its use or ID is left out, one without `mine` is read
    expect(sharedRows({ subscriptions: [] })).toEqual([]);
    expect(sharedRows({ subscriptions: [], shared: 'x' })).toEqual([]);
    expect(
      sharedRows({
        shared: [
          { ...shared, via: null },
          { ...shared, id: 7 },
        ],
      }),
    ).toEqual([]);
    expect(
      sharedRows({ shared: [{ ...shared, mine: undefined, tasks: undefined }] }).map((found) => found.key),
    ).toEqual([id(70)]);
  });

  it('reads the owner of an organization share and groups the shared ones by organization (ADR-754)', () => {
    const base = { reading: null, state: null, fable_state: null, mine: {}, tasks: [] };
    const [orgA, orgB, owner] = [id(91), id(92), id(93)];
    const rows = sharedRows({
      shared: [
        { ...base, id: id(70), via: { pool: true, orgs: [] }, owner_id: null },
        { ...base, id: id(71), via: { pool: false, orgs: [orgB] }, owner_id: owner },
        // usable through both: listed once, under the first organization by ID
        { ...base, id: id(72), via: { pool: true, orgs: [orgB, orgA] }, owner_id: owner },
        { ...base, id: id(73), via: { pool: false, orgs: [orgA] } }, // an older hub: no owner
        { ...base, id: id(74), via: { pool: true, orgs: [] }, owner_id: owner }, // an owner without organization
        { ...base, id: id(75), via: { pool: false, orgs: [orgA] }, owner_id: 7 }, // an owner that is no ID
      ],
    });
    expect(rows.map((row) => [row.key, row.shared!.owner])).toEqual([
      [id(70), null],
      [id(71), owner],
      [id(72), owner],
      [id(73), null],
    ]);
    expect(rows.map(sharedOrg)).toEqual([null, orgB, orgA, orgA]);
    expect(sharedOrg({ ...rows[0]!, use: null })).toBeNull();
    expect(sharedGroups(rows).map((group) => [group.org, group.rows.map((row) => row.key)])).toEqual([
      [orgA, [id(72), id(73)]],
      [orgB, [id(71)]],
      [null, [id(70)]],
    ]);
    // without a pool row there is no pool group; nothing at all, no group
    expect(sharedGroups(rows.slice(1)).map((group) => group.org)).toEqual([orgA, orgB]);
    expect(sharedGroups([])).toEqual([]);
  });

  it('reads the log of every organization a shared one is listed under, once, also when it fails (ADR-754)', async () => {
    const t = await credWorld();
    const other = id(94);
    const base = { reading: null, state: null, fable_state: null, mine: {}, tasks: [] };
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [],
      shared: [
        { ...base, id: id(70), via: { pool: false, orgs: [other] }, owner_id: id(93) },
        { ...base, id: id(71), via: { pool: false, orgs: [other] }, owner_id: id(93) },
        { ...base, id: id(72), via: { pool: false, orgs: [t.org] }, owner_id: id(93) }, // its log is there already
        { ...base, id: id(73), via: { pool: true, orgs: [] } },
      ],
    }));
    t.context.refreshLog.mockClear();
    t.context.refreshLog.mockImplementation(async () => {
      throw new HubError('unavailable', 503);
    });
    // a log that cannot be read leaves the rows as they are: the page names an unknown person until it is read
    expect((await loadSubscriptions(t.context)).map((row) => row.key)).toEqual([id(70), id(71), id(72), id(73)]);
    expect(t.context.refreshLog.mock.calls).toEqual([[other]]);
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
    });
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () =>
      quotas([
        sub('d', AT, 10),
        sub('a', AT, 40),
        sub('b', null, null, false),
        sub('c', LATER, null),
        sub('e', EARLIER, null, false),
      ]),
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
      // read, but the file is not readable: a login is needed (by the operator) since that read, never "not readable"
      ['operator:e', 'login_needed', []],
    ]);
    expect(rows[4]!.need).toEqual({ cause: 'unreadable', blocker: 'manual', since: ms(EARLIER) });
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
      usage: { state: 'usable', binding: FULLEST, release: null },
      // an answer without `fable` (an older hub): nothing for Fable
      fableUsage: null,
      fableWindows: [],
      changedAt: null,
      need: null,
      mailbox: false,
    });
    // a token file that cannot be read and was never read: a login is needed (by the operator), no reading, no since
    t.client.on(`GET /v1/orgs/${second}/quotas`, () => quotas([]));
    const again = await loadSubscriptions(t.context);
    expect(again.find((row) => row.key === 'operator:b')).toMatchObject({
      status: 'login_needed',
      reading: null,
      need: null,
    });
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

  it('shows the readings and keeps the need when the own keys cannot be read', async () => {
    // a key list that does not load is no verdict on a record (ADR-082 section 9.14): not "not verifiable", the hub's
    // state and need stay - so a login it needs is still asked for
    const t = await credWorld();
    const need = { cause: 'token_refused', blocker: 'manual', since: AT };
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [
        item(1, {
          reading: measured([win('seven_day', 40)]),
          state: { usable: true, binding: 'five_hour', release: null },
        }),
        item(2, { need }),
        item(3, { primary: true }),
      ],
    }));
    await serveRecord(t, 1, SUBSCRIPTION);
    await serveRecord(t, 2, SUBSCRIPTION);
    await serveRecord(t, 3, SUBSCRIPTION, {}, true);
    t.client.on('GET /v1/wraps', () => {
      throw new HubError('unavailable', 503);
    });
    const rows = await loadSubscriptions(t.context);
    // the primary first; it stays the one of the own sessions
    expect(rows.map((row) => [row.key, row.status, row.code, row.use, row.reading?.windows.length ?? 0])).toEqual([
      [id(3), 'measured', 'epoch_stale', 'own', 0],
      [id(1), 'measured', 'epoch_stale', null, 1],
      [id(2), 'login_needed', 'epoch_stale', null, 0],
    ]);
    expect(rows[2]!.need).not.toBeNull();
    // the hub's word on its use is no signed word of the owner: it counts as usable nowhere until it opens
    expect(rows[1]!.usage).toBeNull();
  });

  it('gives no verdict on an author the logs do not know while a log is missing or blocked', async () => {
    // a device's keys come from the verified logs: without all of them an unknown author is no verdict on the record
    // (ADR-082 section 9.14) - it keeps the hub's view; with all of them it is "not verifiable". Without a platform
    // device in the org logs, a platform log that is empty (never stored) is no gap (`logsIncomplete`).
    const scenarios = ['missing', 'blocked', 'platform', 'complete'] as const;
    for (const scenario of scenarios) {
      const t = await credWorld(scenario === 'platform' ? { noPlatform: true } : {});
      t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [item(1)] }));
      await serveRecord(t, 1, SUBSCRIPTION, { author: await actor('unknown writer') });
      if (scenario === 'blocked') blockOrg(t.store, t.org, { code: 'log_fork', stored: null, served: null, lh: null });
      if (scenario === 'missing') {
        const other = await idOf('org not loaded');
        setProfile(t.store, {
          orgs: [t.org, other].map((org) => ({ org_id: org, role: 'admin', private: false, default_wg: t.wg })),
        });
      }
      const [row] = await loadSubscriptions(t.context);
      expect([row!.status, row!.code], scenario).toEqual([
        scenario === 'complete' || scenario === 'platform' ? 'unverifiable' : 'measured',
        'author_not_writer',
      ]);
    }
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
    const file = (label: string, used: number | null, state = 'usable', until: string | null = null) => ({
      label,
      state,
      readable: true,
      used_percent: used,
      resets_at: LATER,
      limited_at: null,
      until,
      fetched_at: AT,
    });
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () => ({
      own: { windows: [], unreadable: null, limited: null },
      operator: {
        granted: true,
        subscriptions: [
          file('kuno', 90),
          file('ABO5', 100, 'exhausted', LATER),
          file('other', 5),
          file('off', null, 'blocked'),
        ],
      },
      platform: { available: true },
    }));
    const rows = await loadSubscriptions(t.context);
    expect(rows.map((row) => [row.key, row.source, row.reading?.windows[0]?.usedPercent ?? null])).toEqual([
      [id(3), 'record', null],
      [id(2), 'record', 100],
      [id(1), 'record', 12],
      ['operator:off', 'operator', null],
      ['operator:other', 'operator', 5],
    ]);
    // the hub's state of a file: the record that takes its reading takes its state too
    expect(rows.map((row) => row.usage)).toEqual([
      null,
      { state: 'exhausted', binding: FULLEST, release: ms(LATER) },
      null,
      { state: 'other', binding: null, release: null },
      { state: 'usable', binding: FULLEST, release: null },
    ]);
  });
});

const rowOf = (
  key: string,
  provider: string,
  windows: QuotaWindow[] | null,
  fetchedAt = ms(AT),
  usage: Usage | null = null,
  fableUsage: Usage | null = null,
): SubscriptionRow => ({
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
  usage,
  fableUsage,
  fableWindows: null,
  changedAt: null,
  need: null,
  mailbox: false,
});
const w = (name: string, used: number): QuotaWindow => ({ window: name, usedPercent: used, resetsAt: null });
const NOW = ms(AT);

describe('providers', () => {
  it('names a provider, an unknown one by its ID', () => {
    expect(providerName('claude')).toBe('Claude');
    expect(providerName('openai')).toBe('ChatGPT');
    expect(providerName('mistral')).toBe('mistral');
  });

  it("counts the hub's states: usable now and the earliest future release of an exhausted account", () => {
    const state = (kind: Usage['state'], release: string | null = null): Usage => ({
      state: kind,
      binding: null,
      release: release === null ? null : ms(release),
    });
    const group = providerGroups(
      [
        rowOf('a', 'claude', [w('five_hour', 100), w('seven_day', 13)], NOW, state('exhausted', LATER)),
        rowOf('b', 'claude', [w('seven_day', 100)], NOW, state('exhausted', '2026-11-24T13:35:00.000Z')),
        // a release already passed or unknown names nothing
        rowOf('c', 'claude', [w('seven_day', 100)], NOW, state('exhausted', EARLIER)),
        rowOf('d', 'claude', [w('seven_day', 100)], NOW, state('exhausted')),
        rowOf('e', 'claude', [w('seven_day', 40)], NOW, state('usable')),
        // neither counts: a blocked token file, a record without a state
        rowOf('f', 'claude', [w(FULLEST, 10)], NOW, state('other')),
        rowOf('g', 'claude', null),
      ],
      NOW,
    )[0]!;
    expect(group.usable).toBe(1);
    expect(group.rows).toHaveLength(7);
    expect(group.nextRelease).toBe(ms('2026-11-24T13:35:00.000Z'));
    expect(providerGroups([rowOf('a', 'claude', [w('seven_day', 40)], NOW, state('usable'))], NOW)[0]).toMatchObject({
      usable: 1,
      nextRelease: null,
    });
  });

  it('totals the provider as the mean of the product of each subscription', () => {
    // the readings of 27.11. 09:24, under invented names: a subscription whose 5 hours or week are used up counts 0 %
    const sub = (key: string, five: number, week: number, binding: 'five_hour' | 'seven_day', usable = true) =>
      rowOf(key, 'claude', [w('five_hour', five), w('seven_day', week)], NOW, {
        state: usable ? 'usable' : 'exhausted',
        binding,
        release: usable ? null : ms(LATER),
      });
    const unreadable: SubscriptionRow = {
      ...rowOf('x', 'claude', null),
      status: 'check_needed',
      reading: { fetchedAt: NOW, deviceId: null, unreadable: true, windows: [] },
      need: { cause: 'token_expired', blocker: 'human_check', since: NOW },
    };
    const group = providerGroups(
      [
        sub('a', 10, 17, 'seven_day'), // 83
        sub('b', 10, 18, 'seven_day'), // 82
        sub('c', 10, 21, 'seven_day'), // 79
        sub('d', 10, 28, 'seven_day'), // 72
        sub('e', 53, 20, 'five_hour'), // 47: the 5 hours bind
        sub('f', 10, 67, 'seven_day'), // 33
        sub('g', 10, 89, 'seven_day'), // 11
        sub('h', 10, 99, 'seven_day'), // 1
        sub('i', 100, 15, 'five_hour', false), // 0: 5 hours full, the week nearly free
        sub('j', 100, 15, 'five_hour', false), // 0
        sub('k', 0, 100, 'seven_day', false), // 0: week full
        sub('l', 0, 100, 'seven_day', false), // 0
        unreadable,
      ],
      NOW,
    )[0]!;
    expect(group.headline).toMatchObject({ accounts: 12 });
    // the products 5 hours × week (decision of 2026-11-30): 74.7 + 73.8 + 71.1 + 64.8 + 37.6 + 29.7 + 9.9 + 0.9 + 4 × 0
    // = 362.5, / 12 – not the week alone (48.3 % used on the old view) nor the smaller window (34 %)
    expect(group.headline!.freePercent).toBeCloseTo(362.5 / 12, 10);
    expect(group.unreadable).toBe(1);
    expect(group.usable).toBe(8);
    expect(group.nextRelease).toBe(ms(LATER));
    // without the hub's state (an older hub), unreadable or without a reading: no figure
    expect(accountFree(rowOf('p', 'claude', [w('five_hour', 53), w('seven_day', 20)]), NOW)).toBeNull();
    expect(accountFree(unreadable, NOW)).toBeNull();
    const unread: SubscriptionRow = {
      ...rowOf('p', 'claude', null),
      usage: { state: 'usable', binding: 'seven_day', release: null },
    };
    expect(accountFree(unread, NOW)).toBeNull();
    // exhausted with a release already passed: no time (unknown)
    const passed = rowOf('q', 'claude', [w('seven_day', 100)], NOW, {
      state: 'exhausted',
      binding: 'seven_day',
      release: NOW,
    });
    expect(accountFree(passed, NOW)).toEqual({ freePercent: 0, usable: false, at: null });
  });

  describe('one figure per subscription (rule of 2026-11-30)', () => {
    // 22:00 local time after NOW; the hub's state for the readings: exhausted until that reset
    const ten = (() => {
      const at = new Date(NOW);
      at.setHours(22, 0, 0, 0);
      return at.getTime() <= NOW ? at.getTime() + 86_400_000 : at.getTime();
    })();
    const later = NOW + 5 * 86_400_000;
    const at = (name: string, used: number, resets: number): QuotaWindow => ({
      window: name,
      usedPercent: used,
      resetsAt: resets,
    });
    const used = (key: string, windows: QuotaWindow[], usage: Usage) => rowOf(key, 'claude', windows, NOW, usage);

    it('5 hours 100 % free, the week 0 % free: 0 %, not usable, usable again at 22:00', () => {
      const row = used('t', [at('five_hour', 0, NOW + 3_600_000), at('seven_day', 100, ten)], {
        state: 'exhausted',
        binding: 'seven_day',
        release: ten,
      });
      expect(accountFree(row, NOW)).toEqual({ freePercent: 0, usable: false, at: ten });
      const group = providerGroups([row], NOW)[0]!;
      expect(group.headline).toMatchObject({ freePercent: 0 });
      expect(group.usable).toBe(0);
      expect(group.nextRelease).toBe(ten);
    });

    it('the other way round: the 5 hours 0 % free, the week 100 % free – the same', () => {
      const row = used('t', [at('five_hour', 100, ten), at('seven_day', 0, later)], {
        state: 'exhausted',
        binding: 'five_hour',
        release: ten,
      });
      expect(accountFree(row, NOW)).toEqual({ freePercent: 0, usable: false, at: ten });
      expect(providerGroups([row], NOW)[0]).toMatchObject({
        usable: 0,
        nextRelease: ten,
        headline: { freePercent: 0 },
      });
    });

    it('never a full bar for a subscription that cannot be used; usable: the tightest window and its reset', () => {
      // a limit exhausts it while every window has room: 0 %, not 100 %
      const limited = used('l', [at('five_hour', 0, ten), at('seven_day', 0, later)], {
        state: 'exhausted',
        binding: 'seven_day',
        release: null,
      });
      expect(accountFree(limited, NOW)).toEqual({ freePercent: 0, usable: false, at: null });
      // a state that counts as neither (a blocked token file): not usable, 0 %
      const blocked = used('b', [w(FULLEST, 10)], { state: 'other', binding: FULLEST, release: null });
      expect(accountFree(blocked, NOW)).toEqual({ freePercent: 0, usable: false, at: null });
      // usable: the product of its windows, its time the reset of the binding window
      const free = used('f', [at('five_hour', 50, ten), at('seven_day', 50, later)], {
        state: 'usable',
        binding: 'seven_day',
        release: null,
      });
      expect(accountFree(free, NOW)).toEqual({ freePercent: 25, usable: true, at: later });
      // nothing to show without a reading, an unreadable one, without a state or without a counted window
      expect(accountFree(rowOf('n', 'claude', null), NOW)).toBeNull();
      expect(accountFree(rowOf('n', 'claude', [w('seven_day', 10)]), NOW)).toBeNull();
      expect(accountFree({ ...free, reading: { ...free.reading!, unreadable: true } }, NOW)).toBeNull();
      expect(accountFree({ ...free, reading: { ...free.reading!, windows: [w('weekly:opus', 10)] } }, NOW)).toBeNull();
      // the time is the reset of the counted window with the least left – chosen here, whatever window the hub names
      // (on a tie the later reset); without a known reset none
      expect(accountFree({ ...free, usage: { state: 'usable', binding: null, release: null } }, NOW)).toEqual({
        freePercent: 25,
        usable: true,
        at: later,
      });
      expect(tightestReset([at('five_hour', 80, ten), at('seven_day', 10, later)], NOW)).toBe(ten);
      expect(tightestReset([at('five_hour', 10, ten), at('seven_day', 80, later)], NOW)).toBe(later);
      expect(tightestReset([w('five_hour', 10)], NOW)).toBeNull();
      expect(tightestReset([w('weekly:opus', 10)], NOW)).toBeNull();
      expect(countedWindows([w('weekly:opus', 1), w('seven_day', 2), w('five_hour', 3), w('five_hour', 4)])).toEqual([
        w('five_hour', 3),
        w('seven_day', 2),
      ]);
      // the total and the order follow the one figure: 0 % and 25 % → 12.5 %, the next time the earliest
      const [first, second] = providerGroups([limited, free, { ...free, key: 'o', provider: 'openai' }], NOW, true);
      expect(first!.provider).toBe('claude');
      expect(first!.headline).toMatchObject({ freePercent: 12.5 });
      expect(second!.headline!.freePercent).toBe(25);
    });
  });

  describe('the figure is the product of the windows (decision of 2026-11-30)', () => {
    const usable: Usage = { state: 'usable', binding: 'seven_day', release: null };
    const figure = (five: number, week: number) =>
      accountFree(rowOf('p', 'claude', [w('five_hour', 100 - five), w('seven_day', 100 - week)], NOW, usable), NOW);

    it('multiplies what is left: 50 % × 50 % = 25 %, 100 % × 30 % = 30 %, 100 % × 0 % = 0 %', () => {
      expect(figure(50, 50)!.freePercent).toBeCloseTo(25, 10);
      expect(figure(100, 30)!.freePercent).toBeCloseTo(30, 10);
      expect(figure(100, 0)!.freePercent).toBe(0);
      expect(figure(0, 100)!.freePercent).toBe(0);
      // a week per model does not count, a window repeated in a reading counts once, a used share above 100 % is 0 %
      expect(windowProduct([w('five_hour', 50), w('five_hour', 90), w('weekly:opus', 99)], NOW)).toBeCloseTo(50, 10);
      expect(windowProduct([w('five_hour', 140), w('seven_day', 10)], NOW)).toBe(0);
      expect(windowProduct([w('weekly:opus', 10)], NOW)).toBeNull();
    });

    it('the total is the mean of the products per account, never the product of the window totals', () => {
      // A: 5 hours 100 %, week 0 %; B: 5 hours 0 %, week 100 % – the hub counts both as used up
      const later = ms(LATER);
      const a = rowOf('a', 'claude', [w('five_hour', 0), w('seven_day', 100)], NOW, {
        state: 'exhausted',
        binding: 'seven_day',
        release: later,
      });
      const b = rowOf('b', 'claude', [w('five_hour', 100), w('seven_day', 0)], NOW, {
        state: 'exhausted',
        binding: 'five_hour',
        release: later,
      });
      const group = providerGroups([a, b], NOW)[0]!;
      // the window totals would be 50 % each, their product 25 % – the total is the mean of the products: 0 %
      expect(group.headline!.freePercent).toBe(0);
      // the same with the products alone, whatever state the hub names
      const usable = (row: SubscriptionRow): SubscriptionRow => ({
        ...row,
        usage: { state: 'usable', binding: 'seven_day', release: null },
      });
      expect(providerGroups([usable(a), usable(b)], NOW)[0]!.headline!.freePercent).toBe(0);
      // and per account first, then the mean: (100 × 50 + 50 × 100) / 2 = 50, not 75 × 75 = 56.25
      const c = usable(rowOf('c', 'claude', [w('five_hour', 0), w('seven_day', 50)], NOW));
      const d = usable(rowOf('d', 'claude', [w('five_hour', 50), w('seven_day', 0)], NOW));
      expect(providerGroups([c, d], NOW)[0]!.headline!.freePercent).toBe(50);
    });

    it('averages the products over the usable and the not usable ones, never one only to look at', () => {
      const exhausted: Usage = { state: 'exhausted', binding: 'seven_day', release: ms(LATER) };
      const rows: SubscriptionRow[] = [
        { ...rowOf('a', 'claude', [w('five_hour', 50), w('seven_day', 50)], NOW, usable), use: 'own' }, // 25
        {
          ...rowOf('b', 'claude', [w('five_hour', 0), w('seven_day', 70)], NOW, usable),
          use: { pool: true, orgs: [] },
        }, // 30
        {
          ...rowOf('c', 'claude', [w('five_hour', 0), w('seven_day', 100)], NOW, exhausted),
          use: { pool: false, orgs: ['o'] },
        }, // 0
        // only to look at ("measure only"): shown, not counted
        {
          ...rowOf('d', 'claude', [w('five_hour', 0), w('seven_day', 0)], NOW, usable),
          use: { pool: false, orgs: [] },
        },
      ];
      expect(viewOnly(rows[3]!)).toBe(true);
      expect(rows.slice(0, 3).some(viewOnly)).toBe(false);
      const group = providerGroups(rows, NOW)[0]!;
      expect(group.headline!.accounts).toBe(3);
      expect(group.headline!.freePercent).toBeCloseTo(55 / 3, 10);
      // "usable now: 2 of 3" – the one only to look at is never usable and not one of N
      expect(group.usable).toBe(2);
      expect(group.counted).toBe(3);
      expect(group.viewOnly).toBe(1);
      expect(group.rows).toHaveLength(4);
    });

    it('leaves the ones only to look at out of every total, whatever they measured', () => {
      const exhausted: Usage = { state: 'exhausted', binding: 'seven_day', release: ms(LATER) };
      const measureOnly = { pool: false, orgs: [] };
      const used: SubscriptionRow = {
        ...rowOf('v1', 'claude', [w('five_hour', 100), w('seven_day', 100)], NOW, exhausted),
        use: measureOnly,
      };
      const unreadable: SubscriptionRow = {
        ...rowOf('v2', 'claude', [], NOW),
        reading: { windows: [], fetchedAt: NOW, deviceId: null, unreadable: true },
        use: measureOnly,
      };
      const own: SubscriptionRow = {
        ...rowOf('a', 'claude', [w('five_hour', 20), w('seven_day', 20)], NOW, usable),
        use: 'own',
      };
      const group = providerGroups([used, unreadable, own], NOW)[0]!;
      expect([group.counted, group.viewOnly, group.usable, group.unreadable]).toEqual([1, 2, 1, 0]);
      expect(group.nextRelease).toBeNull(); // the used-up one only to look at is no release to wait for
      expect(group.headline!.freePercent).toBeCloseTo(64, 10);
      // still listed, with its own figure and its release
      expect(group.rows.map((row) => row.key)).toEqual(['v1', 'v2', 'a']);
      expect(accountFree(used, NOW)).toEqual({ freePercent: 0, usable: false, at: ms(LATER) });
      // only to look at alone: nothing counts, nothing is usable
      const alone = providerGroups([used], NOW)[0]!;
      expect([alone.counted, alone.viewOnly, alone.usable, alone.headline]).toEqual([0, 1, 0, null]);
    });
  });

  it('never counts a subscription that does not verify, whatever the hub says (ADR-082 section 9.14)', () => {
    // the incident of 2026-12-02: the hub counted the record usable from its plaintext mirror, the record did not open
    const usable: Usage = { state: 'usable', binding: 'seven_day', release: null };
    const broken: SubscriptionRow = {
      ...rowOf('x', 'claude', [w('five_hour', 10), w('seven_day', 10)], NOW, usable),
      status: 'unverifiable',
      code: 'author_not_writer',
    };
    const fine = rowOf('a', 'claude', [w('five_hour', 50), w('seven_day', 50)], NOW, usable);
    expect(unverifiable(broken)).toBe(true);
    expect(unverifiable(fine)).toBe(false);
    const group = providerGroups([broken, fine], NOW)[0]!;
    expect([group.counted, group.usable, group.unverifiable, group.viewOnly]).toEqual([1, 1, 1, 0]);
    expect(group.headline!.freePercent).toBeCloseTo(25, 10); // the one that verifies only
    expect(group.rows.map((row) => row.key)).toEqual(['x', 'a']); // still listed
    const alone = providerGroups([broken], NOW)[0]!;
    expect([alone.counted, alone.usable, alone.unverifiable, alone.headline]).toEqual([0, 0, 1, null]);
  });

  it('counts a window whose reset has passed as free in the figure', () => {
    const at = (name: string, used: number, resets: string): QuotaWindow => ({
      window: name,
      usedPercent: used,
      resetsAt: ms(resets),
    });
    // the 5 hours used up but reset since: 100 % × week 40 %
    expect(windowProduct([at('five_hour', 100, EARLIER), at('seven_day', 60, LATER)], NOW)).toBeCloseTo(40, 10);
  });

  it('has no total when nothing is measured', () => {
    expect(providerGroups([rowOf('a', 'claude', null), rowOf('b', 'claude', [])], NOW)[0]).toMatchObject({
      headline: null,
      headlineAt: null,
    });
  });

  it('groups by provider with its total, by ID or least left first', () => {
    // the hub's binding window of each (the one with the least left)
    const binds = (binding: string): Usage => ({ state: 'usable', binding, release: null });
    const rows = [
      rowOf('c1', 'claude', [w('five_hour', 30), w('seven_day', 50)], ms(AT), binds('seven_day')),
      rowOf('c2', 'claude', [w('seven_day', 80), w('five_hour', 10)], ms(LATER), binds('seven_day')),
      rowOf('c3', 'claude', [w(FULLEST, 99)], ms(EARLIER), binds(FULLEST)),
      rowOf('o1', 'openai', null),
      rowOf('z1', 'zeta', [w(FULLEST, 95)], ms(AT), binds(FULLEST)),
      rowOf('y1', 'yota', [w('seven_day', 100)], ms(AT), binds('seven_day')),
      rowOf('y2', 'yota', [w('seven_day', 20)], ms(AT), binds('seven_day')),
      rowOf('a1', 'alpha', null),
    ];
    const groups = providerGroups(rows, NOW);
    expect(groups.map((group) => group.provider)).toEqual(['alpha', 'claude', 'openai', 'yota', 'zeta']);
    const claude = groups[1]!;
    expect(claude).toMatchObject({
      name: 'Claude',
      // the product of each subscription's counted windows: (70 × 50 + 90 × 20 + 1) / 3 = (35 + 18 + 1) / 3
      headline: { accounts: 3, measuredAt: ms(EARLIER) },
      // the oldest reading the headline counts
      headlineAt: ms(EARLIER),
      unreadable: 0,
    });
    expect(claude.headline!.freePercent).toBeCloseTo(18);
    expect(claude.rows.map((found) => found.key)).toEqual(['c1', 'c2', 'c3']);
    expect(groups[2]).toMatchObject({ name: 'ChatGPT', headline: null, headlineAt: null });
    expect(groups[4]!.headline).toMatchObject({ freePercent: 5, accounts: 1 });
    // a week per model never counts: 5 hours 80 % × fullest 30 %, whatever window the hub names
    const quux = [w('five_hour', 20), w(FULLEST, 70), w('weekly:opus', 95)];
    for (const binding of [FULLEST, 'weekly:opus']) {
      const headline = providerGroups([rowOf('q1', 'quux', quux, ms(AT), binds(binding))], NOW)[0]!.headline;
      expect(headline!.freePercent).toBeCloseTo(24, 10);
      expect(headline!.accounts).toBe(1);
    }
    // least left first: zeta (5 %), claude (18 %), yota (40 %)
    expect(providerGroups(rows, NOW, true).map((group) => group.provider)).toEqual([
      'zeta',
      'claude',
      'yota',
      'alpha',
      'openai',
    ]);
    expect(providerGroups([], NOW)).toEqual([]);
  });

  it('colours by what is left', () => {
    expect([100, 30.1, 30, 10.1, 10, 0].map(freeLevel)).toEqual(['ok', 'ok', 'warn', 'warn', 'low', 'low']);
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

describe('the switch "Fable" (ADR-091 section 3a)', () => {
  const FABLE = 'weekly:Fable';
  const at = (name: string, used: number): QuotaWindow => ({ window: name, usedPercent: used, resetsAt: ms(LATER) });
  const state = (kind: Usage['state'], binding: string, release: string | null = null): Usage => ({
    state: kind,
    binding,
    release: release === null ? null : ms(release),
  });
  // A: the week of Fable used up; B: half of it left. Without Fable both are bound by their week.
  const rows = [
    rowOf(
      'a',
      'claude',
      [at('five_hour', 20), at('seven_day', 40), at(FABLE, 100), at('weekly:opus', 5)],
      NOW,
      state('usable', 'seven_day'),
      state('exhausted', FABLE, LATER),
    ),
    rowOf(
      'b',
      'claude',
      [at('five_hour', 10), at('seven_day', 30), at(FABLE, 50)],
      NOW,
      state('usable', 'seven_day'),
      state('usable', FABLE),
    ),
    rowOf('c', 'openai', [at('five_hour', 60)], NOW, state('usable', 'five_hour'), state('usable', 'five_hour')),
  ];

  it('knows a week of Fable by its model name', () => {
    expect([FABLE, 'weekly:claude-fable-5-2', 'weekly:FABLE'].every(isFable)).toBe(true);
    expect(['weekly:opus', 'seven_day', 'five_hour', 'Fable', FULLEST].some(isFable)).toBe(false);
  });

  it('reads the fable_state with a week of Fable as its binding window; the state never binds by it', () => {
    expect(usage({ usable: false, binding: FABLE, release: LATER }, true)).toEqual(state('exhausted', FABLE, LATER));
    expect(usage({ usable: true, binding: 'weekly:opus', release: null }, true)?.binding).toBeNull();
    expect(usage({ usable: true, binding: FABLE, release: null })?.binding).toBeNull();
    expect(usage({ usable: true, binding: null, release: null }, true)?.binding).toBeNull();
    const found = listedItems({
      subscriptions: [
        item(1, {
          reading: measured([win('five_hour', 1), win(FABLE, 100)]),
          state: { usable: true, binding: 'five_hour', release: null },
          fable_state: { usable: false, binding: FABLE, release: LATER },
        }),
        item(2), // an older hub: no fable_state
      ],
    });
    expect(found.map((listed) => listed.fableUsage)).toEqual([state('exhausted', FABLE, LATER), null]);
  });

  it('off: no Fable information, everything counted without Fable', () => {
    const shown = forFable(rows, false);
    expect(shown.flatMap((row) => row.reading?.windows ?? []).some((window) => isFable(window.window))).toBe(false);
    // a week of another model stays
    expect(shown[0]!.reading!.windows.map((window) => window.window)).toEqual([
      'five_hour',
      'seven_day',
      'weekly:opus',
    ]);
    const [openai, claude] = providerGroups(shown, NOW, true);
    // least free first: ChatGPT 40 % before Claude (5 hours × week: 80 × 60 = 48 and 90 × 70 = 63: 55.5 %); the week
    // of Fable is no factor
    expect(openai!.provider).toBe('openai');
    expect(claude!.headline!.freePercent).toBeCloseTo(55.5, 10);
    expect(accountFree(shown[0]!, NOW)!.freePercent).toBeCloseTo(48, 10);
    expect(claude!.usable).toBe(2);
    expect(claude!.nextRelease).toBeNull();
    expect(countedWindows(shown[0]!.reading!.windows).map((window) => window.window)).toEqual([
      'five_hour',
      'seven_day',
    ]);
  });

  it('on: everything as if only Fable were used', () => {
    const shown = forFable(rows, true);
    expect(shown[0]!.usage).toEqual(state('exhausted', FABLE, LATER));
    const [claude, openai] = providerGroups(shown, NOW, true);
    // 5 hours × the fuller of the week and the week of Fable: A 0 % (its week of Fable used up), B 90 × min(70, 50) =
    // 45 %: Claude 22.5 % now comes before ChatGPT 40 %
    expect(claude!.provider).toBe('claude');
    expect(claude!.headline!.freePercent).toBeCloseTo(22.5, 10);
    expect(accountFree(shown[0]!, NOW)).toEqual({ freePercent: 0, usable: false, at: ms(LATER) });
    expect(accountFree(shown[1]!, NOW)!.freePercent).toBeCloseTo(45, 10);
    // the readings keep every window Fable use counts in – the 5 hours, the week and the week of Fable; the week of
    // another model goes
    expect(shown[0]!.reading!.windows.map((window) => window.window)).toEqual(['five_hour', 'seven_day', FABLE]);
    expect(countedWindows(shown[1]!.reading!.windows).map((window) => window.window)).toEqual([
      'five_hour',
      'seven_day',
      FABLE,
    ]);
    expect(claude!.usable).toBe(1);
    expect(claude!.nextRelease).toBe(ms(LATER));
    expect(openai!.headline!.freePercent).toBe(40);
    // without the hub's fable_state (an older hub) a subscription counts nowhere
    expect(providerGroups(forFable([{ ...rows[1]!, fableUsage: null }], true), NOW)[0]!.headline).toBeNull();
  });

  it('on: the 5 hours and the week both used up, the 5 hours fuller – the week shows as the reason of its release', () => {
    const reset = (name: string, used: number, at: number | null): QuotaWindow => ({
      window: name,
      usedPercent: used,
      resetsAt: at,
    });
    const week = ms(LATER) + 86_400_000;
    // the hub binds the fullest (the 5 hours), the release is the later reset: the week's
    const both = rowOf(
      'b',
      'claude',
      [reset('five_hour', 120, ms(LATER)), reset('seven_day', 100, week), reset(FABLE, 20, week)],
      NOW,
      state('exhausted', 'five_hour', new Date(week).toISOString()),
      state('exhausted', 'five_hour', new Date(week).toISOString()),
    );
    const [shown] = forFable([both], true);
    expect(shown!.reading!.windows.map((window) => window.window)).toEqual(['five_hour', 'seven_day', FABLE]);
    expect(accountFree(shown!, NOW)).toEqual({ freePercent: 0, usable: false, at: week });
  });

  it('on: the week at 100 % without a known reset blocks Fable, with no time', () => {
    // the hub counts it as exhausted for Fable without a release
    const open = rowOf(
      'o',
      'claude',
      [at('five_hour', 10), { window: 'seven_day', usedPercent: 100, resetsAt: null }, at(FABLE, 20)],
      NOW,
      state('usable', 'seven_day'),
      state('exhausted', 'seven_day'),
    );
    const [shown] = forFable([open], true);
    expect(accountFree(shown!, NOW)).toEqual({ freePercent: 0, usable: false, at: null });
    expect(shown!.reading!.windows.map((window) => window.window)).toEqual(['five_hour', 'seven_day', FABLE]);
    expect(providerGroups([shown!], NOW)[0]).toMatchObject({ usable: 0, nextRelease: null });
  });

  it('on: the week of all models limits Fable as much as its own week – never freer than without the switch', () => {
    const windows = [at('five_hour', 10), at('seven_day', 100), at(FABLE, 20)];
    // used up: the hub's fable_state names the week – 0 %, not usable until it resets, and the week stays in the details
    const blocked = rowOf(
      'g',
      'claude',
      windows,
      NOW,
      state('exhausted', 'seven_day', LATER),
      state('exhausted', 'seven_day', LATER),
    );
    const [shownBlocked] = forFable([blocked], true);
    expect(accountFree(shownBlocked!, NOW)).toEqual({ freePercent: 0, usable: false, at: ms(LATER) });
    expect(shownBlocked!.reading!.windows.map((window) => window.window)).toEqual(['five_hour', 'seven_day', FABLE]);
    // the general week fuller than the week of Fable (95 % against 20 % used): before 2026-12-02 the week was dropped
    // and Fable showed 90 × 80 = 72 % while the general view showed 90 × 5 = 4.5 %; now the fuller week binds Fable
    // too: 90 × min(5, 80) = 4.5 %
    const nearly = rowOf(
      'h',
      'claude',
      [at('five_hour', 10), at('seven_day', 95), at(FABLE, 20)],
      NOW,
      state('usable', 'seven_day'),
      state('usable', 'seven_day'),
    );
    const [shownNearly] = forFable([nearly], true);
    const [generalNearly] = forFable([nearly], false);
    expect(accountFree(shownNearly!, NOW)!.freePercent).toBeCloseTo(4.5, 10);
    expect(accountFree(generalNearly!, NOW)!.freePercent).toBeCloseTo(4.5, 10);
    expect(shownNearly!.reading!.windows.map((window) => window.window)).toEqual(['five_hour', 'seven_day', FABLE]);
    expect(factors(shownNearly!.reading!.windows, NOW).map((factor) => [factor.window, factor.binds])).toEqual([
      ['five_hour', true],
      ['seven_day', true],
      [FABLE, false],
    ]);
    // the week of Fable fuller than the general week (90 % against 30 % used): it binds Fable, 90 × min(70, 10) = 9 %,
    // below the general 90 × 70 = 63 %
    const capped = rowOf(
      'k',
      'claude',
      [at('five_hour', 10), at('seven_day', 30), at(FABLE, 90)],
      NOW,
      state('usable', 'seven_day'),
      state('usable', FABLE),
    );
    expect(accountFree(forFable([capped], true)[0]!, NOW)!.freePercent).toBeCloseTo(9, 10);
    expect(accountFree(forFable([capped], false)[0]!, NOW)!.freePercent).toBeCloseTo(63, 10);
    // equal: the week of Fable binds (the hub's tie rule), the figure is the same either way
    const tie = factors([at('seven_day', 40), at(FABLE, 40), at('five_hour', 0)], NOW);
    expect(tie.map((factor) => [factor.window, factor.binds])).toEqual([
      ['five_hour', true],
      ['seven_day', false],
      [FABLE, true],
    ]);
    // like the owner's report (15 subscriptions, 9.8 % without and 47.3 % with the switch): 15 subscriptions whose general
    // weeks are fuller than their weeks of Fable – without the switch 9.64 %; with it before the fix 5 hours × week of
    // Fable = 44.18 % (the week dropped), now 9.64 % as well: never above the general value
    const fifteen = Array.from({ length: 15 }, (_, index) =>
      rowOf(
        `s${index}`,
        'claude',
        [at('five_hour', 10 + index), at('seven_day', 85 + index / 2), at(FABLE, 40 + index)],
        NOW,
        state('usable', 'seven_day'),
        state('usable', 'seven_day'),
      ),
    );
    const general = providerGroups(forFable(fifteen, false), NOW)[0]!.headline!.freePercent;
    const onlyFable = providerGroups(forFable(fifteen, true), NOW)[0]!.headline!.freePercent;
    expect(onlyFable).toBeCloseTo(general, 10);
    expect(general).toBeCloseTo(9.64, 2);
    // the value the switch showed before: what is left of the 5 hours × the week of Fable alone
    const before =
      fifteen.reduce((sum, row) => {
        const [five, , fable] = row.reading!.windows;
        return sum + (100 - five!.usedPercent) * ((100 - fable!.usedPercent) / 100);
      }, 0) / 15;
    expect(before).toBeCloseTo(44.18, 2);
  });

  it('keeps a row without a reading and takes the windows of a token file for Fable', () => {
    const unread = rowOf('n', 'claude', null);
    expect(forFable([unread], false)).toEqual([unread]);
    expect(forFable([unread], true)).toEqual([unread]);
    const file: SubscriptionRow = {
      ...rowOf('operator:max-01', 'claude', [w(FULLEST, 40)], NOW, state('usable', FULLEST)),
      fableUsage: state('exhausted', FULLEST, LATER),
      fableWindows: [w(FULLEST, 100)],
    };
    const [onFile] = forFable([file], true);
    expect(onFile!.reading!.windows).toEqual([w(FULLEST, 100)]);
    expect(accountFree(onFile!, NOW)).toEqual({ freePercent: 0, usable: false, at: ms(LATER) });
    expect(forFable([file], false)[0]!.reading!.windows).toEqual([w(FULLEST, 40)]);
  });

  it('counts a window used up as 0 % free in both modes, also above 100 %', () => {
    const over = rowOf(
      'x',
      'claude',
      [at('five_hour', 120), at('seven_day', 10), at(FABLE, 5)],
      NOW,
      state('exhausted', 'five_hour', LATER),
      state('exhausted', 'five_hour', LATER),
    );
    for (const fable of [false, true]) {
      const group = providerGroups(forFable([over], fable), NOW)[0]!;
      expect(group.headline!.freePercent).toBe(0);
      expect(group.usable).toBe(0);
      expect(windowProduct(forFable([over], fable)[0]!.reading!.windows, NOW)).toBe(0);
    }
  });

  it('shows a token file for Fable by the fullest of its 5 hours, week and week of Fable', () => {
    const sub = (state: string, fable: OperatorSubscription['fable'], until: number | null = null) =>
      fileFable({
        label: 'max-01',
        state,
        readable: true,
        usedPercent: 40,
        resetsAt: null,
        limitedAt: null,
        until,
        fetchedAt: NOW,
        fable,
      });
    expect(sub('usable', { usedPercent: 70, resetsAt: ms(LATER), release: null })).toEqual({
      fableUsage: { state: 'usable', binding: FULLEST, release: null },
      fableWindows: [{ window: FULLEST, usedPercent: 70, resetsAt: ms(LATER) }],
    });
    // the week of Fable used up: exhausted for Fable until it resets
    expect(sub('usable', { usedPercent: 100, resetsAt: ms(LATER), release: ms(LATER) }).fableUsage).toEqual({
      state: 'exhausted',
      binding: FULLEST,
      release: ms(LATER),
    });
    // a limit binds every model: exhausted for Fable as well, until the later of both
    expect(sub('exhausted', { usedPercent: 30, resetsAt: null, release: null }, ms(LATER)).fableUsage).toEqual({
      state: 'exhausted',
      binding: FULLEST,
      release: ms(LATER),
    });
    // exhausted without a known release
    expect(sub('exhausted', { usedPercent: 30, resetsAt: null, release: null }).fableUsage).toEqual({
      state: 'exhausted',
      binding: FULLEST,
      release: null,
    });
    expect(sub('blocked', { usedPercent: null, resetsAt: null, release: null })).toEqual({
      fableUsage: { state: 'other', binding: null, release: null },
      fableWindows: [],
    });
    expect(sub('usable', null)).toEqual({ fableUsage: null, fableWindows: [] });
  });
});

describe('the categories of the page and the computation behind every figure (2026-12-02)', () => {
  const usable: Usage = { state: 'usable', binding: null, release: null };
  const use = (row: SubscriptionRow, value: SubscriptionRow['use']): SubscriptionRow => ({ ...row, use: value });
  const POOL = { pool: true, orgs: [] };
  const MEASURE = { pool: false, orgs: [] };

  it('gives the factors of a figure with what is left, the reset ones free again, and the windows that do not count', () => {
    const windows = [
      { window: 'weekly:opus', usedPercent: 30, resetsAt: null },
      { window: 'seven_day', usedPercent: 50, resetsAt: ms(LATER) },
      { window: 'five_hour', usedPercent: 72, resetsAt: ms(EARLIER) },
      { window: 'five_hour', usedPercent: 10, resetsAt: null },
    ];
    expect(factors(windows, NOW)).toEqual([
      { window: 'five_hour', usedPercent: 72, resetsAt: ms(EARLIER), free: 100, reset: true, binds: true },
      { window: 'seven_day', usedPercent: 50, resetsAt: ms(LATER), free: 50, reset: false, binds: true },
    ]);
    expect(uncountedWindows(windows)).toEqual([{ window: 'weekly:opus', usedPercent: 30, resetsAt: null }]);
    // the figure is their product
    expect(windowProduct(windows, NOW)).toBe(50);
    expect(factors([], NOW)).toEqual([]);
  });

  it('names every subscription of a headline with its figure or why it is left out', () => {
    const counted = use(rowOf('a', 'claude', [w('seven_day', 40)], NOW, usable), POOL);
    const look = use(rowOf('b', 'claude', [w('seven_day', 0)], NOW, usable), MEASURE);
    const none = rowOf('c', 'claude', null);
    const unreadable: SubscriptionRow = {
      ...counted,
      key: 'd',
      reading: { ...counted.reading!, unreadable: true },
    };
    // a reading without a state of the hub: no figure
    const nostate = rowOf('e', 'claude', [w('seven_day', 10)]);
    const rows = [counted, look, none, unreadable, nostate];
    expect(headlineParts(rows, NOW).map((part) => [part.row.key, part.left])).toEqual([
      ['a', null],
      ['b', 'category'],
      ['c', 'unmeasured'],
      ['d', 'unreadable'],
      ['e', 'no-figure'],
    ]);
    expect(headlineParts(rows, NOW)[0]).toMatchObject({ free: 60, fetchedAt: NOW });
    // the category "View only" counts only the ones only to look at
    expect(headlineParts(rows, NOW, true).map((part) => [part.row.key, part.left])).toEqual([
      ['a', 'category'],
      ['b', null],
      ['c', 'category'],
      ['d', 'category'],
      ['e', 'category'],
    ]);
  });

  it('splits the subscriptions by their use into DFX Workspace and View only, each with its own totals', () => {
    expect(categoryOf(use(rowOf('a', 'claude', null), 'own'))).toBe('workspace');
    expect(categoryOf(use(rowOf('a', 'claude', null), { pool: false, orgs: ['o'] }))).toBe('workspace');
    expect(categoryOf(rowOf('a', 'claude', null))).toBe('workspace');
    expect(categoryOf(use(rowOf('a', 'claude', null), MEASURE))).toBe('view');
    const exhausted: Usage = { state: 'exhausted', binding: 'seven_day', release: ms(LATER) };
    const rows = [
      use(rowOf('w1', 'claude', [w('seven_day', 40)], NOW, usable), POOL),
      use(rowOf('v1', 'claude', [w('seven_day', 0)], NOW, usable), MEASURE),
      use(rowOf('w2', 'claude', [w('seven_day', 100)], NOW, exhausted), 'own'),
      use(rowOf('v2', 'claude', [w('seven_day', 80)], NOW, usable), MEASURE),
    ];
    const [workspace, view] = sections(rows, NOW);
    expect(workspace).toMatchObject({ category: 'workspace', counted: 2, usable: 1, viewOnly: 0 });
    expect(workspace!.rows.map((row) => row.key)).toEqual(['w1', 'w2']);
    // the mean of its own: 60 and 0 – the ones only to look at (100, 20) never count here
    expect(workspace!.headline!.freePercent).toBe(30);
    expect(workspace!.nextRelease).toBe(ms(LATER));
    expect(workspace!.groups.map((group) => group.provider)).toEqual(['claude']);
    // View only: the mean of its own figures, never usable, no release
    expect(view).toMatchObject({ category: 'view', counted: 0, usable: 0, viewOnly: 2, nextRelease: null });
    expect(view!.headline!.freePercent).toBe(60);
    expect(view!.groups[0]!.headline!.freePercent).toBe(60);
    // a category without a subscription is left out
    expect(sections([rows[0]!], NOW).map((section) => section.category)).toEqual(['workspace']);
    expect(sections([rows[1]!], NOW).map((section) => section.category)).toEqual(['view']);
    expect(sections([], NOW)).toEqual([]);
  });

  it('"least free first" orders the subscriptions of each provider by their figure, the unknown ones last in order', () => {
    const rows = [
      use(rowOf('none1', 'claude', null), POOL),
      use(rowOf('high', 'claude', [w('seven_day', 10)], NOW, usable), POOL),
      use(rowOf('none2', 'claude', null), POOL),
      use(rowOf('low', 'claude', [w('seven_day', 90)], NOW, usable), POOL),
      use(rowOf('same', 'claude', [w('seven_day', 90)], NOW, usable), POOL),
    ];
    expect(providerGroups(rows, NOW, true)[0]!.rows.map((row) => row.key)).toEqual([
      'low',
      'same',
      'high',
      'none1',
      'none2',
    ]);
    expect(sections(rows, NOW, true)[0]!.rows.map((row) => row.key)).toEqual(['low', 'same', 'high', 'none1', 'none2']);
    // without it: as given
    expect(sections(rows, NOW)[0]!.rows.map((row) => row.key)).toEqual(['none1', 'high', 'none2', 'low', 'same']);
  });
});
