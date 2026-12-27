// U-WEB-ui-subscriptions: the own subscriptions of both providers as "Manage subscriptions" lists them
// (`core/subscriptions/ownmanage.ts`): one list with one shape, the own ChatGPT login beside the Claude records, its
// need the hub's own word, and no state claimed that nobody checked.
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../../src/core/config/check';
import { HubError } from '../../../src/core/net/signedFetch';
import { setConfig } from '../../../src/core/store/slices/config';
import { blockOrg } from '../../../src/core/store/slices/orgs';
import { programOf } from '../../../src/core/subscriptions/orgmanage';
import { loadOwnManaged, SUMMARY_MS } from '../../../src/core/subscriptions/ownmanage';
import { A, B, body, reading, world } from '../credentials/sub-hub';
import { seed } from '../credentials/world';
import { actor, TS } from '../log/world';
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
  const load = () => loadOwnManaged(t.context);
  return { t, hub, named, load };
}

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

  it('fails as a whole without an identity, and where the record cannot be read', async () => {
    const { t, load } = await own(LOGIN);
    t.client.on(RECORD, () => {
      throw new HubError('unavailable', 503);
    });
    await expect(load()).rejects.toMatchObject({ code: 'unavailable' });
    t.store.update('me', (me) => ({ ...me, identity: null }));
    await expect(load()).rejects.toMatchObject({ code: 'unauthorized' });
  });
});

describe('the state of the own ChatGPT login', () => {
  it('is "not logged in" without a token, and asks the hub for nothing', async () => {
    const { t, load } = await own({ relogin: 'logged_out', name: 'Mine', note: 'a note', email: 'own@example.com' });
    expect(await load()).toMatchObject([
      { status: 'not_logged_in', code: null, name: 'Mine', note: 'a note', email: 'own@example.com', reading: null },
    ]);
    expect(t.client.of(SUMMARY)).toHaveLength(0);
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

  it('is "logged in" for a stored login the summary does not name yet', async () => {
    const { t, load } = await own(LOGIN);
    t.client.on(SUMMARY, () => answer(AT, variant(AT, [])));
    expect(await load()).toMatchObject([{ status: 'logged_in', reading: null }]);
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

  it('is "not checked yet", never "logged in", when the summary fails or does not come in time', async () => {
    const { t, load } = await own(LOGIN);
    t.client.on(SUMMARY, () => {
      throw new HubError('unavailable', 503);
    });
    const unchecked = { status: 'unchecked', code: 'unavailable', name: null, email: null, reading: null };
    expect(await load()).toMatchObject([unchecked]);
    // the hub names an order until the figures are there: the list stops asking after `SUMMARY_MS`
    t.client.on(SUMMARY, () => {
      t.clock.now += SUMMARY_MS / 2;
      return { order: { id: 'order-1' } };
    });
    const before = t.client.of(SUMMARY).length;
    expect(await load()).toMatchObject([unchecked]);
    expect(t.client.of(SUMMARY).length - before).toBe(2);
  });

  it('is "not verifiable" with the code of the record, named by its ID or its kind', async () => {
    const { t, load } = await own({ token: 7 });
    const broken = { status: 'unverifiable', name: null, email: null, reading: null, primary: true };
    expect(await load()).toMatchObject([{ ...broken, id: PROGRAM, code: 'params_invalid' }]);
    // a record without a header
    t.client.on(RECORD, () => ({ record: 'junk' }));
    expect(await load()).toMatchObject([{ ...broken, id: KIND, code: 'header_invalid' }]);
    expect(t.client.of(SUMMARY)).toHaveLength(0);
  });

  it('gives no verdict on an author the logs do not name while a log is missing', async () => {
    const { t, load } = await own(LOGIN, { author: await actor('stranger') });
    expect(await load()).toMatchObject([{ status: 'unverifiable', code: 'author_not_writer' }]);
    blockOrg(t.store, t.org, { code: 'log_fork', stored: null, served: null, lh: null });
    expect(await load()).toMatchObject([{ status: 'unchecked', code: 'author_not_writer' }]);
  });
});
