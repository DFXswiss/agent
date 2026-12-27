// U-WEB-ui-subscriptions: the own subscriptions of both providers as "Manage subscriptions" lists them
// (`core/subscriptions/ownmanage.ts`): one list with one shape, the own ChatGPT login beside the Claude records, its
// need the hub's own word, and no state claimed that nobody checked.
import { describe, expect, it, vi } from 'vitest';
import type { PlatformConfig } from '../../../src/core/config/check';
import { HubError } from '../../../src/core/net/signedFetch';
import { setConfig } from '../../../src/core/store/slices/config';
import { blockOrg } from '../../../src/core/store/slices/orgs';
import { programOf } from '../../../src/core/subscriptions/orgmanage';
import { loadOwnManaged, type OwnManaged, unreadCode } from '../../../src/core/subscriptions/ownmanage';
import { A, B, body, reading, world } from '../credentials/sub-hub';
import { seed } from '../credentials/world';
import { actor, TS } from '../log/world';
import { ownedEntry } from '../../ui/addresses-world';
import { account, answer, factor, iso, SUMMARY, variant, window } from './answer';

const RECORD = 'GET /v1/me/credentials/openai_subscription';
const KIND = 'openai_subscription';
const PROGRAM = '0190f000-0000-7000-8000-0000000000f9';
const LOGIN = {
  token: 'own-program-token-not-real',
  refresh_token: 'own-program-refresh-not-real',
  kind: 'oauth_login',
  email: 'own@example.com',
};
const LOGGED_OUT = { relogin: 'logged_out', name: 'Mine', note: 'a note', email: 'own@example.com' };
const AT = Date.parse(TS);

/** The world with the switch `multi_agent`, and the own login `content` (none without one). */
async function own(content: unknown = null, options: Parameters<typeof seed>[3] = {}, multiAgent = true) {
  const { t, hub } = await world();
  setConfig(t.store, { models: {}, defaults: {}, features: { multi_agent: multiAgent } } as unknown as PlatformConfig);
  t.client.on(RECORD, () => {
    const found = t.hub.records.get(KIND);
    if (found === undefined) throw new HubError('not_found', 404);
    return { record: found.record };
  });
  if (content !== null) await seed(t, KIND, content, { id: PROGRAM, ...options });
  const named = (need: unknown, overrides: Record<string, unknown> = {}) =>
    t.client.on(SUMMARY, () =>
      answer(
        AT,
        variant(AT, [account(PROGRAM, { source: 'program', provider: 'openai', program: { need }, ...overrides })]),
      ),
    );
  named(null);
  const load = async () => (await loadOwnManaged(t.context)).items;
  return { t, hub, named, load };
}

const LIST = 'GET /v1/me/subscriptions';
const unavailable = () => {
  throw new HubError('unavailable', 503);
};

/** An answer that is given when the test says so. */
function held(answer: () => unknown) {
  let release = () => undefined as void;
  const waited = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { route: () => waited.then(answer), release: () => release() };
}

/** A read that keeps its parts, each as the IDs and states of its rows. */
function parts(shown: OwnManaged | null = null) {
  const seen: OwnManaged[] = [];
  const reading = { shown, onPart: (part: OwnManaged) => void seen.push(part), live: () => true };
  return { seen, reading, last: () => states(seen.at(-1)!) };
}
const states = (found: OwnManaged) => found.items.map((item) => [item.id, item.status]);

describe('the own subscriptions of both providers in one list', () => {
  it('lists both with one shape, each with its provider, the ones with the most room first', async () => {
    const { t, hub, named, load } = await own(LOGIN);
    await hub.add(A, body({ name: 'Fuller' }), { reading: reading(80) });
    await hub.add(B, body({ name: 'Emptier' }), { reading: reading(10) });
    named(null, {
      measured_at: iso(AT),
      state: 'usable',
      figure: { free_percent: 60, usable: true, at: null },
      factors: [factor('seven_day', 40, AT + 3600_000, 60)],
      uncounted: [window('five_hour', 5, null)],
    });
    const found = await load();
    expect(found.map((item) => [item.id, programOf(item)])).toEqual([
      [B, 'claude'],
      [PROGRAM, 'openai'],
      [A, 'claude'],
    ]);
    expect(found[1]).toEqual({
      id: PROGRAM,
      program: 'openai',
      primary: true,
      use: null,
      mailbox: null,
      name: null,
      note: null,
      email: 'own@example.com',
      status: 'logged_in',
      code: null,
      reading: {
        measuredAt: iso(AT),
        deviceId: null,
        unreadable: false,
        weekPercent: 40,
        weekResetsAt: iso(AT + 3600_000),
        windowPercent: 5,
        windowResetsAt: null,
      },
      failure: null,
    });
    // no token leaves the module
    expect(JSON.stringify(found)).not.toContain('not-real');
    // one read of the figures without the course, and no second read of the record for its address
    expect(t.client.of(SUMMARY).map((call) => call.target)).toEqual(['/v1/me/subscriptions/summary?variant=general']);
    expect(t.client.of(RECORD)).toHaveLength(1);
  });

  it('reads nothing of the login while the hub has it switched off, and lists none without a record', async () => {
    const off = await own(LOGIN, {}, false);
    await off.hub.add(A, body());
    expect((await off.load()).map((item) => item.id)).toEqual([A]);
    expect(off.t.client.of(RECORD)).toHaveLength(0);
    const none = await own();
    await none.hub.add(A, body());
    expect((await none.load()).map((item) => item.id)).toEqual([A]);
    expect(none.t.client.of(SUMMARY)).toHaveLength(0);
  });

  it('fails as a whole only without an identity', async () => {
    const { t, load } = await own(LOGIN);
    t.store.update('me', (me) => ({ ...me, identity: null }));
    await expect(load()).rejects.toMatchObject({ code: 'unauthorized' });
  });

  it.each([
    { broken: 'claude', route: LIST, kept: PROGRAM },
    { broken: 'openai', route: RECORD, kept: A },
  ])(
    'keeps the other rows when it cannot read which subscriptions of $broken there are',
    async ({ route, kept, broken }) => {
      const { t, hub } = await own(LOGIN);
      await hub.add(A, body());
      const whole = await loadOwnManaged(t.context);
      expect(whole).toMatchObject({ whole: true, failed: null });
      expect(whole.items).toHaveLength(2);
      t.client.on(route, unavailable);
      const found = await loadOwnManaged(t.context);
      expect(found).toMatchObject({ whole: false, failed: 'unavailable' });
      expect(states(found)).toEqual([[kept, 'logged_in']]);
      // read again after the failure: it is over until the next answer, and the rows shown before stay
      const again = parts(whole);
      const next = await loadOwnManaged(t.context, again.reading);
      expect(again.seen[0]).toEqual({ ...whole, failed: null });
      expect(next.failed).toBe('unavailable');
      expect(next.items.map((item) => programOf(item)).sort()).toEqual(['claude', 'openai']);
      expect(broken).not.toBe(programOf(found.items[0]!));
    },
  );

  it('names the first failure when nothing can be read', async () => {
    const { t } = await own(LOGIN);
    t.client.on(LIST, unavailable);
    t.client.on(RECORD, unavailable);
    expect(await loadOwnManaged(t.context)).toEqual({ items: [], whole: false, failed: 'unavailable' });
  });

  it.each([
    { slow: 'claude', route: LIST, first: [[PROGRAM, 'logged_in']] },
    // before the summary is read nobody knows whether the login may be listed: no part has it
    { slow: 'openai', route: SUMMARY, first: [[A, 'logged_in']] },
  ])('shows what is read while the answer for $slow is still to come', async ({ slow, route, first }) => {
    const { t, hub } = await own(LOGIN);
    await hub.add(A, body());
    const row = account(PROGRAM, { source: 'program', provider: 'openai', program: { need: null } });
    const late = held(() => (slow === 'claude' ? hub.list() : answer(AT, variant(AT, [row]))));
    t.client.on(route, late.route);
    const { seen, reading, last } = parts();
    const read = loadOwnManaged(t.context, reading);
    await vi.waitFor(() => {
      expect(t.client.of(SUMMARY)).toHaveLength(1);
      expect(last()).toEqual(first);
    });
    expect(seen.every((part) => !part.whole && part.failed === null)).toBe(true);
    late.release();
    const found = await read;
    expect(found.whole).toBe(true);
    expect(states(found)).toEqual([
      [A, 'logged_in'],
      [PROGRAM, 'logged_in'],
    ]);
  });

  it('keeps the state it shows while the login is read again', async () => {
    const { t, named } = await own(LOGIN);
    named({ cause: 'token_refused', blocker: 'manual', since: TS });
    const shown = await loadOwnManaged(t.context);
    named(null);
    const { seen, reading } = parts(shown);
    expect(states(await loadOwnManaged(t.context, reading))).toEqual([[PROGRAM, 'logged_in']]);
    expect(seen.flatMap(states).map(([, status]) => status)).not.toContain('unchecked');
    expect(seen.every((part) => part.whole)).toBe(true);
  });

  it('asks for the figures no further once nobody waits for them', async () => {
    const { t } = await own(LOGIN);
    t.client.on(SUMMARY, () => ({ order: { id: 'order-1' } }));
    await loadOwnManaged(t.context, { ...parts().reading, live: () => false });
    expect(t.client.of(SUMMARY)).toHaveLength(1);
  });
});

describe('the state of the own ChatGPT login', () => {
  it('is "not logged in" without a token, whatever the summary names of it and also when it fails', async () => {
    const { t, named, load } = await own(LOGGED_OUT);
    const row = { status: 'not_logged_in', code: null, name: 'Mine', note: 'a note', email: 'own@example.com' };
    named({ cause: 'token_refused', blocker: 'manual', since: TS }, { measured_at: iso(AT) });
    expect(await load()).toMatchObject([{ ...row, reading: { measuredAt: iso(AT) }, failure: null }]);
    named(null, { failure: { cause: 'no_login', at: iso(AT) } });
    expect(await load()).toMatchObject([{ ...row, reading: null, failure: { cause: 'no_login', at: AT } }]);
    t.client.on(SUMMARY, unavailable);
    expect(await load()).toMatchObject([{ ...row, reading: null, failure: null }]);
  });

  it.each([
    ['asks for a person', { cause: 'token_refused', blocker: 'manual', since: TS }, 'login_needed'],
    ['is renewed by the platform', { cause: 'token_expired', blocker: null, since: TS }, 'logged_in'],
    ['names nothing', null, 'logged_in'],
  ])('follows the need of the hub: one that %s', async (_name, need, status) => {
    const { named, load } = await own(LOGIN);
    named(need);
    expect(await load()).toMatchObject([{ status, code: null, email: 'own@example.com', reading: null }]);
  });

  it('is named by the address the hub holds when its record names none, and is in no list without any', async () => {
    const { t, load } = await own({ token: LOGIN.token, kind: LOGIN.kind });
    const serve = async (email: string | null) => {
      const entry = await ownedEntry(t.me.id, t.credKey, PROGRAM, email);
      t.client.on(LIST, () => ({ subscriptions: [], own_addresses: [entry] }));
    };
    await serve('stored@example.com');
    expect(await load()).toMatchObject([{ id: PROGRAM, status: 'logged_in', email: 'stored@example.com' }]);
    await serve(null);
    expect(await loadOwnManaged(t.context)).toEqual({ items: [], whole: true, failed: null });
  });

  it('carries why its newest measurement failed', async () => {
    const { named, load } = await own(LOGIN);
    named(null, { failure: { cause: 'provider_error', at: iso(AT) } });
    expect((await load())[0]!.failure).toEqual({ cause: 'provider_error', at: AT });
  });

  it.each([
    { record: 'a login', content: LOGIN, status: 'logged_in' },
    { record: 'a record without a token', content: LOGGED_OUT, status: 'not_logged_in' },
    { record: 'a record that does not verify', content: { token: 7 }, status: 'unverifiable' },
  ])('is in no list, nor a part of one, until the summary names it: $record', async ({ content, status }) => {
    const { t, named } = await own(content);
    // its first measurement has no outcome yet (ADR-1892 section 6d)
    t.client.on(SUMMARY, () => answer(AT, variant(AT, [])));
    const { seen, reading } = parts();
    expect(await loadOwnManaged(t.context, reading)).toEqual({ items: [], whole: true, failed: null });
    expect(seen.flatMap(states)).toEqual([]);
    named(null);
    expect(states(await loadOwnManaged(t.context))).toEqual([[PROGRAM, status]]);
  });

  it('has a reading without the windows the provider did not name', async () => {
    const { named, load } = await own(LOGIN);
    named(null, { measured_at: iso(AT), unreadable: true });
    expect((await load())[0]!.reading).toEqual({
      measuredAt: iso(AT),
      deviceId: null,
      unreadable: true,
      weekPercent: null,
      weekResetsAt: null,
      windowPercent: null,
      windowResetsAt: null,
    });
  });

  it('is "not checked yet", never "logged in", when the summary fails; its record still names it', async () => {
    const { t, load } = await own(LOGIN);
    expect(unreadCode(await loadOwnManaged(t.context))).toBeNull();
    t.client.on(SUMMARY, unavailable);
    expect(await load()).toMatchObject([
      { status: 'unchecked', code: 'unavailable', name: null, email: 'own@example.com', reading: null },
    ]);
    // the page offers to read it again
    expect(unreadCode(await loadOwnManaged(t.context))).toBe('unavailable');
  });

  it('is "not verifiable" with the code of the record, named by its ID or its kind', async () => {
    const { t, load } = await own({ token: 7 });
    const broken = { status: 'unverifiable', name: null, email: null, reading: null, primary: true };
    expect(await load()).toMatchObject([{ ...broken, id: PROGRAM, code: 'params_invalid' }]);
    t.client.on(SUMMARY, unavailable);
    expect(await load()).toMatchObject([{ ...broken, id: PROGRAM, code: 'params_invalid' }]);
    expect(t.client.of(SUMMARY)).toHaveLength(2);
    // a record without a header has no ID the summary could name
    t.client.on(RECORD, () => ({ record: 'junk' }));
    expect(await load()).toMatchObject([{ ...broken, id: KIND, code: 'header_invalid' }]);
    expect(t.client.of(SUMMARY)).toHaveLength(2);
  });

  it('gives no verdict on an author the logs do not name while a log is missing', async () => {
    const { t, load } = await own(LOGIN, { author: await actor('stranger') });
    expect(await load()).toMatchObject([{ status: 'unverifiable', code: 'author_not_writer' }]);
    blockOrg(t.store, t.org, { code: 'log_fork', stored: null, served: null, lh: null });
    expect(await load()).toMatchObject([{ status: 'unchecked', code: 'author_not_writer' }]);
    // it was read: a second read does not bring the log
    expect(unreadCode(await loadOwnManaged(t.context))).toBeNull();
  });
});
