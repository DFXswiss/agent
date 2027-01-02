// U-WEB-subscriptions (KOR-68, rule E-30; data of KOR-69, ADR-090): "My subscriptions" – the list of
// `GET /v1/me/subscriptions` checked item by item, every `claude_subscription` record fetched and opened like an own
// record (header, author, epoch), a record that does not open shown with its code, a record the hub no longer has left
// out, the alphabetical order of the page; the provider names, the colour levels and the time parts. Every figure is
// the hub's (`summary.ts`, tests/core/subscriptions/summary.test.ts): nothing here computes one.
import { describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { setIdentity, setProfile } from '../../../src/core/store/slices/me';
import { blockOrg } from '../../../src/core/store/slices/orgs';
import { KIND } from '../../../src/core/credentials/subscriptions';
import { SUBSCRIPTIONS } from '../../../src/core/subscriptions/kinds';
import {
  ageParts,
  freeLevel,
  isFable,
  listedItems,
  listedRows,
  listSubscriptions,
  loadSubscriptions,
  need,
  needStatus,
  openedBody,
  opening,
  openSubscriptions,
  providerName,
  reading,
  RECORD_READS,
  renewProgram,
  sharedOrg,
  sharedRows,
  shownEmail,
  type SubscriptionRow,
} from '../../../src/core/subscriptions/subscriptions';
import { MAILBOX_FORMS } from '../credentials/mailbox-forms';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../credentials/world';
import { actor, idOf } from '../log/world';

const AT = '2026-11-24T13:05:00.000Z';
const LATER = '2026-11-24T14:05:00.000Z';
const ms = Date.parse;
const EARLIER = '2026-11-24T12:05:00.000Z';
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

  it('refuses a malformed list and leaves malformed items out', () => {
    expect(codeOf(() => listedItems(null))).toBe('unavailable');
    expect(codeOf(() => listedItems({ subscriptions: 'x' }))).toBe('unavailable');
    const found = listedItems({
      subscriptions: [
        'x',
        item(1, { id: 1 }),
        item(2, { primary: 'yes' }),
        item(3, {
          primary: true,
          reading: measured([]),
          state: { usable: true, binding: null, release: null },
          failure: { cause: 'rate_limited', at: AT },
        }),
        item(4, { updated_at: 'never', provider: 'openai', failure: { cause: 'unreachable', at: AT } }),
      ],
    });
    // the hub's `state` of an item is no figure of the page: the summary counts it (`summary.ts`)
    expect(found).toEqual([
      {
        id: id(3),
        // an older hub names no provider: its own list holds the first program's records only
        provider: 'claude',
        primary: true,
        reading: { fetchedAt: ms(AT), deviceId: DEVICE, unreadable: false, windows: [] },
        updatedAt: ms(AT),
        need: null,
        // also beside its reading
        failure: { cause: 'rate_limited', at: ms(AT) },
      },
      {
        id: id(4),
        provider: 'openai',
        primary: false,
        reading: null,
        updatedAt: null,
        need: null,
        failure: { cause: 'unreachable', at: ms(AT) },
      },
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
      mailbox: false,
    });
    // only an own mailbox a device signs in to makes the login automatic
    for (const provider of ['claude', 'openai'] as const)
      for (const { mailbox, signsIn } of MAILBOX_FORMS)
        expect(openedBody({ ...SUBSCRIPTION, mailbox }, provider).mailbox).toBe(signsIn);
    expect(openedBody({ token: 5, name: 'n'.repeat(65), use: { pool: 'yes', orgs: [] } })).toMatchObject({
      name: null,
      token: false,
      use: null,
    });
    expect(openedBody({ use: { pool: false, orgs: 'x' } }).use).toBeNull();
    // the second provider's login names its address in the record where its token names none
    const second = { token: 'not-a-jwt', email: 'second@example.com', name: 'Second' };
    expect(openedBody(second, 'openai')).toMatchObject({ name: 'Second', email: 'second@example.com', token: true });
  });

  it.each(SUBSCRIPTIONS)('reads the end of a login where the record names one ($family)', ({ family }) => {
    const login = { token: 'not-a-jwt', email: 'person@example.com' };
    expect(openedBody({ ...login, login_ends_at: AT }, family).loginEndsAt).toBe(ms(AT));
    expect(openedBody({ ...login, login_ends_at: 'soon' }, family)).not.toHaveProperty('loginEndsAt');
  });

  it('takes a login that ends soon as one its owner renews', () => {
    const ending = need({ cause: 'login_ending', blocker: 'manual', since: AT });
    expect(ending).toEqual({ cause: 'login_ending', blocker: 'manual', since: ms(AT) });
    expect(needStatus(ending!)).toBe('login_needed');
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
    // 5: logged in, without a reading, same name as 4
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
    // every log of the user's orgs is read again with the data, also one the store holds already
    expect(t.context.refreshLog.mock.calls).toEqual([[t.org], [other]]);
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
      reading: { fetchedAt: ms(AT), deviceId: DEVICE, unreadable: false, windows: [expect.anything()] },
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
    // an unreadable reading without the hub's need: the browser infers nothing (owner rule 2026-12-10) - the hub names
    // the need of such a reading itself (`need_of`), an answer without one shows the record as it is
    expect(byKey[id(4)]).toMatchObject({ status: 'logged_in', need: null });
    expect(byKey[id(5)]).toMatchObject({ status: 'logged_in', reading: null });
    const codes = Object.fromEntries(
      rows.filter((row) => row.status === 'unverifiable').map((row) => [row.key, row.code]),
    );
    // a record the hub refused or did not serve now is no verdict on it: it keeps the hub's view, with the code
    // - and so is an author the logs do not know while the log of an org (here `other`, which did not load) is missing
    // (what the hub says about its use is no signed word of the owner: the row names none; its figures are the hub's)
    expect([byKey[id(7)], byKey[id(8)], byKey[id(14)]].map((row) => [row?.status, row?.code, row?.use])).toEqual([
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

  it('reads every record from the hub at every load: nothing of an earlier load is kept (owner rule 2026-12-10)', async () => {
    const t = await credWorld();
    // a malformed item is left out of the list
    const list: unknown[] = [item(1), item(2), 'x'];
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: list }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'One' });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Two' });
    const reads = (n: number) => t.client.of(`GET /v1/subscriptions/${id(n)}`).length;
    const names = async () => (await loadSubscriptions(t.context)).map((row) => row.name);
    expect(await names()).toEqual(['One', 'Two']);
    expect([reads(1), reads(2)]).toEqual([1, 1]);
    // the listed version unchanged: read again all the same
    expect(await names()).toEqual(['One', 'Two']);
    expect([reads(1), reads(2)]).toEqual([2, 2]);
    // the hub's record changed under the same listed version (as the database holds it now): the page shows the new one
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Zwei' });
    expect(await names()).toEqual(['One', 'Zwei']);
    expect([reads(1), reads(2)]).toEqual([3, 3]);
  });

  it('opens a record of the second provider like every other one, primary or further', async () => {
    const t = await credWorld();
    const need = { cause: 'provider_refused', blocker: 'manual', since: AT };
    const second = (n: number, more: Record<string, unknown> = {}) => item(n, { provider: 'openai', ...more });
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [second(1, { primary: true, need }), second(2), second(3), second(4)],
    }));
    const serveSecond = async (n: number, body: unknown) => {
      const record = await storedRecord(t, 'openai_subscription', body, { id: id(n) });
      serve(t, n, () => ({ owner_id: t.me.id, primary: n === 1, record }));
    };
    const login = { token: 'second-token-not-real', kind: 'oauth_login', email: 'second@example.com' };
    await serveSecond(1, { ...login, login_ends_at: LATER });
    await serveSecond(2, { relogin: 'logged_out', name: 'Out' });
    // read leniently, though its body breaks the contract of its kind
    await serveSecond(3, { ...login, name: 'Zed', extra: 1 });
    // 4 is gone at a hub that serves it neither by its ID nor by its kind
    const rows = await openSubscriptions(t.context, await listSubscriptions(t.context));
    expect(rows.map((row) => [row.key, row.provider, row.source, row.name, row.email, row.status, row.use])).toEqual([
      [id(1), 'openai', 'record', null, 'second@example.com', 'login_needed', 'own'],
      [id(2), 'openai', 'record', 'Out', null, 'not_logged_in', { pool: false, orgs: [] }],
      [id(3), 'openai', 'record', 'Zed', 'second@example.com', 'logged_in', { pool: false, orgs: [] }],
    ]);
    expect(rows.map((row) => row.loginEndsAt)).toEqual([ms(LATER), undefined, undefined]);
  });

  it.each([KIND, 'openai_subscription'] as const)(
    'shows a primary record of %s by the use it names, as its card does',
    async (kind) => {
      const t = await credWorld();
      const uses = [undefined, { pool: false, orgs: [] }, { pool: true, orgs: [] }, { pool: true, orgs: [t.me.id] }];
      const provider = kind === KIND ? 'claude' : 'openai';
      const shown = [];
      for (const use of uses) {
        t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [item(1, { provider, primary: true })] }));
        const login = { token: 'a-token-not-real', kind: 'oauth_login', email: 'own@example.com' };
        const record = await storedRecord(t, kind, { ...login, ...(use && { use }) }, { id: id(1) });
        serve(t, 1, () => ({ owner_id: t.me.id, primary: true, record }));
        shown.push((await loadSubscriptions(t.context)).map((row) => row.use));
      }
      expect(shown).toEqual([['own'], ...uses.slice(1).map((use) => [use])]);
    },
  );

  it.each([KIND, 'openai_subscription'] as const)(
    'takes the mark of a record of %s from its own answer, read after the list',
    async (kind) => {
      const t = await credWorld();
      const provider = kind === KIND ? 'claude' : 'openai';
      const shown = [];
      for (const primary of [true, false]) {
        t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [item(1, { provider, primary: !primary })] }));
        const login = { token: 'a-token-not-real', kind: 'oauth_login', email: 'own@example.com' };
        const record = await storedRecord(t, kind, login, { id: id(1) });
        serve(t, 1, () => ({ owner_id: t.me.id, primary, record }));
        shown.push((await loadSubscriptions(t.context)).map((row) => [row.primary, row.use]));
      }
      expect(shown).toEqual([[[true, 'own']], [[false, { pool: false, orgs: [] }]]]);
    },
  );

  it.each(['unverifiable', 'unloaded'] as const)(
    'takes the mark of the answer also for a record that is %s here',
    async (how) => {
      const t = await credWorld();
      const shown = [];
      for (const primary of [true, false]) {
        t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [item(1, { primary: !primary })] }));
        const record = await storedRecord(t, KIND, SUBSCRIPTION, { id: id(1) });
        const sent = how === 'unverifiable' ? { ...record, sig: 'A'.repeat(86) } : record;
        serve(t, 1, () => ({ owner_id: t.me.id, primary, record: sent }));
        if (how === 'unloaded') {
          t.client.on('GET /v1/wraps', () => {
            throw new HubError('unavailable', 503);
          });
        }
        shown.push((await loadSubscriptions(t.context)).map((row) => [row.primary, row.code !== null]));
      }
      expect(shown).toEqual([[[true, true]], [[false, true]]]);
    },
  );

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
    const sealed = { org_id: t.org, epoch: 1, sealed: 'not-opening-here' };
    const shared = {
      id: id(70),
      via: { pool: true, orgs: [] },
      address: { sealed },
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
        { ...shared, id: id(75), address: null }, // no address is stored: in no list (ADR-1892 section 6e)
        { ...shared, id: id(76), address: undefined },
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
    });
    expect(row!.reading!.deviceId).toBeNull();
    // the hub's `mine` and `tasks` are not read: the user's own use and tasks are on "Who used how much" (rule E-61)
    // its address does not open here, so the page names it by its ID (ADR-1892 section 6e)
    const closed = { owner: null, hub: { orgId: t.org, epoch: 1, sealed: sealed.sealed }, address: null };
    expect(row!.shared).toEqual(closed);
    // the hub cuts none (ADR-788 section 2 l): an older hub's `shared_truncated` is not read
    expect(sharedRows({ shared: [shared], shared_truncated: true })[0]!.shared).toEqual(closed);
    // their figures are the hub's (`summary.ts`): the row carries the reading as listed and no state
    expect(unread).toMatchObject({ reading: null, shared: { owner: null } });
    expect(Object.keys(row!)).not.toContain('usage');
    // the provider family as the hub names it; from an older hub that names none it is not known
    const families = [
      { ...shared, provider: 'openai' },
      { ...shared, id: id(74) },
    ];
    expect(sharedRows({ shared: families }).map((found) => found.provider)).toEqual(['openai', null]);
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

  it('reads the need of a shared one as of an own one, from a refused reading itself when an older hub names none', () => {
    const address = { sealed: { org_id: id(91), epoch: 1, sealed: 'not-opening-here' } };
    const refused = { fetched_at: AT, unreadable: true, windows: [] };
    const base = { address, via: { pool: true, orgs: [] }, owner_id: null, reading: refused };
    const need = { cause: 'unreadable', blocker: 'manual', since: EARLIER };
    const row = (fields: Record<string, unknown>) => {
      const found = sharedRows({ shared: [{ ...base, id: id(70), ...fields }] })[0]!;
      return [found.status, found.need];
    };
    const own = { cause: 'unreadable', blocker: 'manual', since: ms(AT) };
    // since the first refusal, not since the newest reading
    expect(row({ need })).toEqual(['login_needed', { ...need, since: ms(EARLIER) }]);
    expect(row({ need: { ...need, cause: 'token_expired', blocker: 'human_check' } })[0]).toBe('check_needed');
    expect(row({ need: { ...need, cause: 'token_refused', blocker: null } })[0]).toBe('renewing');
    // absent from an older hub, and one that is none: the refused reading says it, with its own time
    expect(row({})).toEqual(['login_needed', own]);
    expect(row({ need: { ...need, blocker: 'nobody' } })).toEqual(['login_needed', own]);
    // nothing needed: a reading that worked, and none
    expect(row({ need: null, reading: { ...refused, unreadable: false } })).toEqual(['measured', null]);
    expect(row({ reading: null })).toEqual(['measured', null]);
  });

  it('reads the owner of an organization share and groups the shared ones by organization (ADR-754)', () => {
    const address = { sealed: { org_id: id(91), epoch: 1, sealed: 'not-opening-here' } };
    const base = { address, reading: null, state: null, fable_state: null, mine: {}, tasks: [] };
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
  });

  it('reads the log of every organization a shared one is listed under, once per load, also when it fails (ADR-754)', async () => {
    const t = await credWorld();
    const other = id(94);
    const address = (org: string) => ({ sealed: { org_id: org, epoch: 1, sealed: 'not-opening-here' } });
    const base = { address: address(other), reading: null, state: null, fable_state: null, mine: {}, tasks: [] };
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [],
      shared: [
        { ...base, id: id(70), via: { pool: false, orgs: [other] }, owner_id: id(93) },
        { ...base, id: id(71), via: { pool: false, orgs: [other] }, owner_id: id(93) },
        // its log is there already: read again all the same (owner rule 2026-12-10: nothing of an earlier load is kept)
        { ...base, address: address(t.org), id: id(72), via: { pool: false, orgs: [t.org] }, owner_id: id(93) },
        { ...base, id: id(73), via: { pool: true, orgs: [] } },
      ],
    }));
    t.context.refreshLog.mockClear();
    t.context.refreshLog.mockImplementation(async () => {
      throw new HubError('unavailable', 503);
    });
    // a log that cannot be read leaves the rows as they are: the page names an unknown person until it is read
    expect((await loadSubscriptions(t.context)).map((row) => row.key)).toEqual([id(70), id(71), id(72), id(73)]);
    expect(t.context.refreshLog.mock.calls.map(([org]) => org).sort()).toEqual([other, t.org].sort());
    // the next load reads them again
    await loadSubscriptions(t.context);
    expect(t.context.refreshLog).toHaveBeenCalledTimes(4);
  });

  it('names what the list says at once and reads the records, the keys and the logs side by side (owner rule 2026-12-12)', async () => {
    const t = await credWorld();
    const need = { cause: 'token_expired', blocker: 'human_check', since: AT };
    const records = Array.from({ length: RECORD_READS + 3 }, (_, index) => index + 1);
    const address = { sealed: { org_id: t.org, epoch: 1, sealed: 'not-opening-here' } };
    const pool = { address, via: { pool: true, orgs: [] }, reading: null, state: null, fable_state: null };
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: records.map((n) => item(n, n === 1 ? { primary: true, need } : {})),
      shared: [{ ...pool, id: id(70) }],
    }));
    const answers = new Map<number, (value: unknown) => void>();
    for (const n of records) {
      const record = await storedRecord(t, KIND, { ...SUBSCRIPTION, name: `Name ${n}` }, { id: id(n) });
      serve(t, n, () => new Promise((resolve) => answers.set(n, () => resolve({ owner_id: t.me.id, record }))));
    }
    let releaseLogs!: () => void;
    const logs = new Promise<boolean>((resolve) => (releaseLogs = () => resolve(true)));
    t.context.refreshLog.mockImplementation(() => logs);
    const list = await listSubscriptions(t.context);
    // without the own use and tasks of the subscriptions of other owners, which no page reads (SUB-SHARED-BRIEF)
    expect(t.client.of('GET /v1/me/subscriptions')[0]!.target).toBe('/v1/me/subscriptions?shared=brief&list=one');
    // the rows of the list: the hub's reading and need, nothing only the owner can read, still opening
    const listed = listedRows(list);
    expect(listed.map((row) => [row.key, row.name, row.status, row.use, opening(row)])).toEqual([
      [id(1), null, 'check_needed', 'own', true],
      ...records.slice(1).map((n) => [id(n), null, 'measured', null, true]),
      [id(70), null, 'measured', { pool: true, orgs: [] }, false],
    ]);
    const loading = openSubscriptions(t.context, list);
    // the records are asked for while the logs load, at most `RECORD_READS` at once
    await vi.waitFor(() => expect(answers.size).toBe(RECORD_READS));
    expect(t.context.refreshLog).toHaveBeenCalledWith(t.org);
    for (const n of records) answers.get(n)?.({});
    await vi.waitFor(() => expect(answers.size).toBe(records.length));
    for (const n of records) answers.get(n)!({});
    releaseLogs();
    const rows = await loading;
    expect(rows.map((row) => [row.key, row.name, opening(row)])).toEqual([
      [id(1), 'Name 1', false],
      ...records.slice(1).map((n) => [id(n), `Name ${n}`, false]),
      [id(70), null, false],
    ]);
    expect(rows.every((row) => !('opening' in row))).toBe(true);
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
    // the hub's word on its use is no signed word of the owner: no use until it opens
    expect(rows[1]!.use).toBeNull();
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
});

describe('names, colours and times', () => {
  it('names a provider, an unknown one by its ID', () => {
    expect(providerName('claude')).toBe('Claude');
    expect(providerName('openai')).toBe('ChatGPT');
    expect(providerName('mistral')).toBe('mistral');
    // a link to renew a login names its family; any other value means the first of the registry
    for (const { family } of SUBSCRIPTIONS) expect(renewProgram(family)).toBe(family);
    expect(renewProgram('1')).toBe(SUBSCRIPTIONS[0].family);
  });

  it('shows the address of an own record, also once its login expired, and no placeholder without one', () => {
    const record: SubscriptionRow = {
      key: id(1),
      provider: 'claude',
      source: 'record',
      primary: false,
      name: null,
      note: null,
      email: null,
      status: 'logged_in',
      code: null,
      use: { pool: true, orgs: [] },
      reading: null,
      changedAt: null,
      need: null,
      mailbox: false,
    };
    const known = { ...record, email: 'a@example.com' };
    // no address of its own (a setup token): nothing, no placeholder
    expect(shownEmail(record)).toBeNull();
    expect(shownEmail({ ...record, status: 'login_needed' })).toBeNull();
    expect(shownEmail(known)).toBe('a@example.com');
    // an expired login, one that needs a new login or holds no token any more keeps the address of its record
    expect(
      shownEmail({ ...known, status: 'login_needed', need: { cause: 'token_expired', blocker: 'manual', since: 0 } }),
    ).toBe('a@example.com');
    expect(shownEmail({ ...known, status: 'not_logged_in' })).toBe('a@example.com');
    expect(shownEmail({ ...known, status: 'renewing' })).toBe('a@example.com');
    // the browser could not load it now, it does not verify, or it is still opening: nothing is said
    expect(shownEmail({ ...known, code: 'unavailable' })).toBeNull();
    expect(shownEmail({ ...known, status: 'unverifiable' })).toBeNull();
    expect(shownEmail({ ...known, opening: true })).toBeNull();
    // a subscription of another owner shows no address of a record
    expect(shownEmail({ ...known, source: 'shared' })).toBeNull();
  });

  it('colours by what is left', () => {
    expect([100, 30.1, 30, 10.1, 10, 0].map(freeLevel)).toEqual(['ok', 'ok', 'warn', 'warn', 'low', 'low']);
  });

  it('writes the age of a read', () => {
    const now = ms(AT);
    expect(ageParts(now + 5000, now)).toEqual({ unit: 's', value: 0 });
    expect(ageParts(now - 30_000, now)).toEqual({ unit: 's', value: 30 });
    expect(ageParts(now - 5 * 60_000, now)).toEqual({ unit: 'min', value: 5 });
    expect(ageParts(now - 3 * 3600_000, now)).toEqual({ unit: 'h', value: 3 });
    expect(ageParts(now - 50 * 3600_000, now)).toEqual({ unit: 'd', value: 2 });
  });

  it('knows a week of Fable by its model name', () => {
    const FABLE = 'weekly:Fable';
    expect([FABLE, 'weekly:claude-fable-5-2', 'weekly:FABLE'].every(isFable)).toBe(true);
    expect(['weekly:opus', 'seven_day', 'five_hour', 'Fable'].some(isFable)).toBe(false);
  });
});
