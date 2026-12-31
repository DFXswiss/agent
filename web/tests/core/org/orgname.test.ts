// The default workgroup is named like its organization (`core/org/orgname.ts`): renaming the org takes the default
// workgroup along while it still has the old org name or "Default", leaves a name chosen on purpose, and an admin's
// opening renames a default workgroup still called "Default" once; a private org and its default workgroup are named
// "Privat <own name>" and follow a new own name.
import { describe, expect, it } from 'vitest';
import { openCheckedEvent } from '../../../src/core/log/events';
import { ORG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  ensureNames,
  ensureNamesOnce,
  followsOrg,
  LEGACY_WG_NAMES,
  planNames,
  renameOrg,
  selectOwnNames,
} from '../../../src/core/org/orgname';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import { type Actor, actors } from '../log/world';
import { agentAdd } from './trust-world';
import { type OrgWorld, orgWorld } from './world';

/** ada (founder, admin), bob (member), cy (a second admin), in a team org or a private one; the hub answers profile
 * pulls with empty pages. */
async function setup(as: 'ada' | 'bob' | 'cy' = 'ada', isPrivate = false) {
  const w = await orgWorld({
    as,
    private: isPrivate,
    setup: async (world, a) => {
      await world.admitUser(a.ada, a.bob, 'member', {});
      await world.admitUser(a.ada, a.cy, 'admin', {});
    },
  });
  w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null }));
  return { w, a: w.others as Record<'ada' | 'bob', Actor> };
}

let seq = 0;

/** The names of the org and its default workgroup as the reader put them into the store. */
function names(w: OrgWorld, org: string | null, wg: string | null): void {
  const entry = (kind: string, name: string, wg = ''): EventEntry => {
    seq += 1;
    return {
      org: w.org,
      scopeId: w.org,
      scopeSeq: seq,
      receivedAt: null,
      event: {},
      status: 'verified',
      code: null,
      header: { kind, author: w.me.id, lh: 0, wg, id: `n${seq}` },
      body: { name },
    };
  };
  putEvents(w.store, w.org, [
    ...(org === null ? [] : [entry('org.profile', org)]),
    ...(wg === null ? [] : [entry('wg.profile', wg, w.world.defaultWg)]),
  ]);
}

/** The opened events of every `POST /v1/events`, as bob reads them. */
async function sent(w: OrgWorld, bob: Actor) {
  const key = w.world.ring(bob.id)(ORG, w.org, w.world.state.epoch(ORG, w.org))!;
  const events = w.client
    .of('POST /v1/events')
    .flatMap((call) => (call.body as { events: { event: unknown }[] }).events.map((item) => item.event));
  return Promise.all(
    events.map(async (event) => {
      const { checked, plaintext } = await openCheckedEvent(event, w.world.log!, key);
      return {
        kind: checked.header.kind,
        wg: checked.header.wg,
        body: JSON.parse(new TextDecoder().decode(plaintext)),
      };
    }),
  );
}

describe('followsOrg', () => {
  it('follows the old org name and the earlier default names, nothing else', () => {
    expect([...LEGACY_WG_NAMES].sort()).toEqual(['Default', 'Standard']);
    expect(followsOrg('Example', 'Example')).toBe(true);
    expect(followsOrg('Default', 'Example')).toBe(true);
    expect(followsOrg('Standard', null)).toBe(true);
    expect(followsOrg('Operations', 'Example')).toBe(false);
    expect(followsOrg(null, null)).toBe(false);
  });
});

describe('renameOrg', () => {
  it('takes a default workgroup with the old org name along, in one request readable by every member', async () => {
    const { w, a } = await setup();
    names(w, 'Example', 'Example');
    expect(await renameOrg(w.context, w.org, '  Example Labs ')).toEqual({ defaultWgRenamed: true });
    expect(w.client.of('POST /v1/events')).toHaveLength(1);
    expect(await sent(w, a.bob)).toEqual([
      { kind: 'org.profile', wg: '', body: { name: 'Example Labs' } },
      { kind: 'wg.profile', wg: w.world.defaultWg, body: { name: 'Example Labs' } },
    ]);
    expect(w.ingested.at(-1)!.items.map((item) => item.scope_seq)).toEqual([100, 101]);
  });

  it.each([...LEGACY_WG_NAMES])('takes a default workgroup still called %s along', async (legacy) => {
    const { w, a } = await setup();
    names(w, 'Example', legacy);
    expect(await renameOrg(w.context, w.org, 'Example Labs')).toEqual({ defaultWgRenamed: true });
    expect((await sent(w, a.bob)).map((event) => [event.kind, event.body.name])).toEqual([
      ['org.profile', 'Example Labs'],
      ['wg.profile', 'Example Labs'],
    ]);
  });

  it('leaves a name chosen on purpose and writes nothing twice', async () => {
    const { w, a } = await setup();
    names(w, 'Example', 'Operations');
    expect(await renameOrg(w.context, w.org, 'Example Labs')).toEqual({ defaultWgRenamed: false });
    expect((await sent(w, a.bob)).map((event) => event.kind)).toEqual(['org.profile']);
    // the default workgroup has the new name already
    const next = await setup();
    names(next.w, 'Example', 'Example Labs');
    expect(await renameOrg(next.w.context, next.w.org, 'Example Labs')).toEqual({ defaultWgRenamed: false });
  });

  it('needs an admin, a valid name, the org key and a matching answer', async () => {
    const member = await setup('bob');
    await expect(renameOrg(member.w.context, member.w.org, 'Mine')).rejects.toMatchObject({ code: 'forbidden' });
    const { w } = await setup();
    names(w, 'Example', 'Example');
    await expect(renameOrg(w.context, w.org, ' ')).rejects.toMatchObject({ code: 'params_invalid' });
    await expect(renameOrg(w.context, w.org, 'x'.repeat(81))).rejects.toMatchObject({ code: 'params_invalid' });
    w.client.on('POST /v1/events', () => ({ results: [{ scope_id: w.org, scope_seq: 1 }] }));
    await expect(renameOrg(w.context, w.org, 'Example Labs')).rejects.toBeInstanceOf(HubError);
    w.client.on('POST /v1/events', () => null);
    await expect(renameOrg(w.context, w.org, 'Example Labs')).rejects.toBeInstanceOf(HubError);
    const keys = w.store.getState().orgs.byId[w.org]!.keys as Map<string, unknown>;
    keys.clear();
    await expect(renameOrg(w.context, w.org, 'Example Labs')).rejects.toMatchObject({ code: 'epoch_stale' });
    expect(w.ingested.flatMap((item) => item.items)).toHaveLength(0);
  });

  it('reads nothing in when the hub answers after a sign-out', async () => {
    const { w } = await setup();
    names(w, 'Example', 'Example');
    w.client.on('POST /v1/events', () => {
      // a sign-out while the names are sent
      w.store.reset();
      return { results: [0, 1].map((i) => ({ id: 'x', scope_id: w.org, scope_seq: 100 + i, replayed: false })) };
    });
    expect(await renameOrg(w.context, w.org, 'Example Labs')).toEqual({ defaultWgRenamed: true });
    expect(w.ingested.flatMap((item) => item.items)).toHaveLength(0);
  });

  it('renames nothing from the next person’s store after a sign-out during the profile pull', async () => {
    const { w } = await setup();
    names(w, 'Example', 'Example');
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => {
      // a sign-out while the profiles are pulled, and the next sign-in (here the same admin) before the answer: the
      // admin check would pass on the new store, only the generation tells the pull belongs to the old one
      const { me, orgs } = w.store.getState();
      w.store.reset();
      w.store.update('me', () => me);
      w.store.update('orgs', () => orgs);
      return { events: [], next_after: null };
    });
    await expect(renameOrg(w.context, w.org, 'Example Labs')).rejects.toMatchObject({ code: 'unauthorized' });
    expect(w.client.of('POST /v1/events')).toHaveLength(0);
    expect(w.ingested.flatMap((item) => item.items)).toHaveLength(0);
  });
});

describe('planNames', () => {
  const own = ['Ada', 'Ada Example'];
  const target = 'Privat Ada Example';

  it('names a default workgroup with an earlier default name like a team org', () => {
    expect(planNames(false, 'Example', 'Default', own)).toEqual({ org: null, wg: 'Example' });
    expect(planNames(false, 'Example', 'Operations', own)).toEqual({ org: null, wg: null });
    expect(planNames(false, 'Example', 'Example', own)).toEqual({ org: null, wg: null });
    expect(planNames(false, null, 'Default', own)).toEqual({ org: null, wg: null });
    expect(planNames(false, 'Example', null, own)).toEqual({ org: null, wg: null });
  });

  it('names a private org and its default workgroup "Privat <own name>" and follows a new own name', () => {
    expect(planNames(true, 'Private', 'Default', own)).toEqual({ org: target, wg: target });
    expect(planNames(true, 'Privat', 'Private', own)).toEqual({ org: target, wg: target });
    expect(planNames(true, 'Privat Ada', 'Privat Ada', own)).toEqual({ org: target, wg: target });
    expect(planNames(true, 'Private', target, own)).toEqual({ org: target, wg: null });
    expect(planNames(true, target, 'Standard', own)).toEqual({ org: null, wg: target });
    expect(planNames(true, target, target, own)).toEqual({ org: null, wg: null });
    expect(planNames(true, 'Private', 'Operations', own)).toEqual({ org: target, wg: null });
    expect(planNames(true, 'Private', null, own)).toEqual({ org: target, wg: null });
  });

  it('leaves a private org named on purpose, and needs an own name and an org name', () => {
    expect(planNames(true, 'Family', 'Default', own)).toEqual({ org: null, wg: 'Family' });
    expect(planNames(true, 'Family', 'Privat Ada', own)).toEqual({ org: null, wg: null });
    expect(planNames(true, 'Private', 'Default', [])).toEqual({ org: null, wg: 'Private' });
    expect(planNames(true, null, 'Default', own)).toEqual({ org: null, wg: null });
  });
});

/** Own display names of `user` as the reader put them into the store (and events that are none). */
function ownNames(w: OrgWorld, user: string, ...display: string[]): void {
  const entry = (name: unknown, ref = user, status: EventEntry['status'] = 'verified'): EventEntry => {
    seq += 1;
    return {
      org: w.org,
      scopeId: w.org,
      scopeSeq: seq,
      receivedAt: null,
      event: {},
      status,
      code: null,
      header: { kind: 'member.profile', author: user, ref, lh: 0, wg: '', id: `o${seq}` },
      body: { display_name: name },
    };
  };
  seq += 1;
  const pending: EventEntry = { ...entry(null), scopeSeq: seq, status: 'pending', header: null, body: null };
  putEvents(w.store, w.org, [
    pending,
    { ...entry(null), body: null },
    entry('Not verified', user, 'unverifiable'),
    entry('Someone else', 'someone-else'),
    entry(5),
    ...display.map((name) => entry(name)),
  ]);
}

/** A display name of `user` that `author` signed, as the reader put it into the store. */
function nameSignedBy(w: OrgWorld, author: string, user: string, name: string): void {
  seq += 1;
  putEvents(w.store, w.org, [
    {
      org: w.org,
      scopeId: w.org,
      scopeSeq: seq,
      receivedAt: null,
      event: {},
      status: 'verified',
      code: null,
      header: { kind: 'member.profile', author, ref: user, lh: 0, wg: '', id: `s${seq}` },
      body: { display_name: name },
    },
  ]);
}

/** The user's agents as the hub names them: `[id, session, state]`, and the agent of the hosted orchestrator. */
function agentsOf(w: OrgWorld, rows: readonly [string, string | null, string?][], hosted: string | null = null): void {
  w.client.on('GET /v1/me/agents', () => ({
    agents: rows.map(([agent_id, session_id, state = 'active']) => ({ agent_id, session_id, state })),
  }));
  w.client.on('GET /v1/me/orchestrator', () => ({
    orchestrator: hosted === null ? null : { agent: { agent_id: hosted, state: 'active' } },
    orchestrators: [],
  }));
}

describe('ensureNames', () => {
  /** A private org of ada, named after "Ada", in which the agent `bot` of ada signed the name "Ada Example". */
  async function named() {
    const { w, a } = await setup('ada', true);
    const [bot] = await actors('orgname session bot');
    w.world.add(bot!);
    await w.world.batch(a.ada, [await agentAdd(a.ada, bot!, 1)]);
    await w.sync();
    names(w, 'Privat Ada', 'Privat Ada');
    ownNames(w, w.me.id, 'Ada');
    nameSignedBy(w, bot!.id, w.me.id, 'Ada Example');
    return { w, bot: bot!.id };
  }

  it.each([
    ['a local agent', null, false, 'active', 'renamed'],
    ['the hosted orchestrator', 'session-1', true, 'active', 'renamed'],
    ['the agent of an ordinary session', 'session-1', false, 'active', 'kept'],
    ['an agent the hub revoked', null, false, 'revoked', 'kept'],
  ] as const)('takes the name %s set only with full access', async (_, session, hosted, state, result) => {
    const { w, bot } = await named();
    agentsOf(w, [[bot, session, state]], hosted ? bot : null);
    expect(await ensureNames(w.context, w.org)).toBe(result);
    expect(w.client.of('POST /v1/events')).toHaveLength(result === 'renamed' ? 1 : 0);
  });

  it.each([
    ['GET /v1/me/agents', null],
    ['GET /v1/me/agents', { agents: null }],
    ['GET /v1/me/orchestrator', null],
  ])('writes nothing while %s does not say which agents have full access', async (route, answer) => {
    const { w, bot } = await named();
    agentsOf(w, [[bot, null]]);
    w.client.on(route, () => answer);
    await expect(ensureNames(w.context, w.org)).rejects.toMatchObject({ code: 'unavailable' });
    expect(w.client.of('POST /v1/events')).toHaveLength(0);
    // tried again at the next opening
    expect(await ensureNamesOnce(w.context, w.org)).toBeNull();
    agentsOf(w, [[bot, null]]);
    expect(await ensureNamesOnce(w.context, w.org)).toBe('renamed');
  });

  it('plans nothing from the next person’s store after a sign-out while the agents are read', async () => {
    const { w, bot } = await named();
    agentsOf(w, [[bot, null]]);
    w.client.on('GET /v1/me/agents', () => {
      w.store.reset();
      return { agents: [] };
    });
    await expect(ensureNames(w.context, w.org)).rejects.toMatchObject({ code: 'unauthorized' });
    expect(w.client.of('POST /v1/events')).toHaveLength(0);
  });

  it("follows a name the person's active agent set, never one of another agent or a replaced one", async () => {
    const { w, a } = await setup('ada', true);
    const [bot, next, foreign] = await actors('orgname bot', 'orgname bot 2', 'orgname foreign bot');
    w.world.add(bot!, next!, foreign!);
    await w.world.batch(a.ada, [await agentAdd(a.ada, bot!, 1)]);
    await w.world.batch(a.bob, [await agentAdd(a.bob, foreign!, 1)]);
    await w.sync();
    const own = () => selectOwnNames(w.org, w.me.id, new Set([bot!.id, next!.id, foreign!.id]))(w.store.getState());
    agentsOf(w, [[bot!.id, null]]);
    names(w, 'Privat Ada', 'Privat Ada');
    ownNames(w, w.me.id, 'Ada');
    nameSignedBy(w, foreign!.id, w.me.id, 'Set by the agent of another person');
    nameSignedBy(w, a.bob.id, w.me.id, 'Set by another person');
    expect(own()).toEqual(['Ada']);
    nameSignedBy(w, bot!.id, w.me.id, 'Ada Example');
    expect(own()).toEqual(['Ada', 'Ada Example']);
    expect(await ensureNames(w.context, w.org)).toBe('renamed');
    expect((await sent(w, a.bob)).map((event) => [event.kind, event.body.name])).toEqual([
      ['org.profile', 'Privat Ada Example'],
      ['wg.profile', 'Privat Ada Example'],
    ]);
    // the next agent replaces the first one: what the replaced one wrote counts no longer
    await w.world.batch(a.ada, [await agentAdd(a.ada, next!, 2)]);
    await w.sync();
    expect(own()).toEqual(['Ada']);
  });

  it("names a default workgroup still called Default like the org, once per admin's sign-in", async () => {
    const { w, a } = await setup();
    names(w, 'Example', 'Default');
    expect(await ensureNamesOnce(w.context, w.org)).toBe('renamed');
    expect(await ensureNamesOnce(w.context, w.org)).toBeNull();
    expect(await sent(w, a.bob)).toEqual([{ kind: 'wg.profile', wg: w.world.defaultWg, body: { name: 'Example' } }]);
  });

  it('names a private org still called Private "Privat <own name>", and follows a new own name', async () => {
    const { w, a } = await setup('ada', true);
    expect(selectOwnNames(w.org, w.me.id, new Set())(w.store.getState())).toEqual([]);
    names(w, 'Private', 'Default');
    ownNames(w, w.me.id, 'Ada');
    expect(selectOwnNames(w.org, w.me.id, new Set())(w.store.getState())).toEqual(['Ada']);
    expect(await ensureNames(w.context, w.org)).toBe('renamed');
    expect(await sent(w, a.bob)).toEqual([
      { kind: 'org.profile', wg: '', body: { name: 'Privat Ada' } },
      { kind: 'wg.profile', wg: w.world.defaultWg, body: { name: 'Privat Ada' } },
    ]);
    // what the store holds after it, and a new own name
    names(w, 'Privat Ada', 'Privat Ada');
    expect(await ensureNames(w.context, w.org)).toBe('kept');
    ownNames(w, w.me.id, 'Ada Example');
    expect(await ensureNames(w.context, w.org)).toBe('renamed');
    expect((await sent(w, a.bob)).slice(2).map((event) => event.body.name)).toEqual([
      'Privat Ada Example',
      'Privat Ada Example',
    ]);
  });

  it("leaves the name of a private org to its founder: another admin's opening keeps it", async () => {
    const { w, a } = await setup('cy', true);
    names(w, 'Private', 'Operations');
    ownNames(w, w.me.id, 'Cy');
    expect(await ensureNames(w.context, w.org)).toBe('kept');
    expect(w.client.of('POST /v1/events')).toHaveLength(0);
    // only the workgroup rule applies for another admin
    names(w, 'Private', 'Default');
    expect(await ensureNames(w.context, w.org)).toBe('renamed');
    expect(await sent(w, a.bob)).toEqual([{ kind: 'wg.profile', wg: w.world.defaultWg, body: { name: 'Private' } }]);
  });

  it('renames only the org when its default workgroup was renamed by hand', async () => {
    const { w, a } = await setup('ada', true);
    names(w, 'Private', 'Privat Ada');
    ownNames(w, w.me.id, 'Ada');
    expect(await ensureNames(w.context, w.org)).toBe('renamed');
    expect(await sent(w, a.bob)).toEqual([{ kind: 'org.profile', wg: '', body: { name: 'Privat Ada' } }]);
  });

  it('keeps other names and the name of an unnamed org, and leaves members alone', async () => {
    const unnamed = await setup();
    names(unnamed.w, 'Example', null);
    expect(await ensureNames(unnamed.w.context, unnamed.w.org)).toBe('kept');
    expect(await renameOrg(unnamed.w.context, unnamed.w.org, 'Example Labs')).toEqual({ defaultWgRenamed: false });
    const { w } = await setup();
    names(w, null, 'Default');
    expect(await ensureNames(w.context, w.org)).toBe('kept');
    names(w, 'Example', 'Operations');
    expect(await ensureNames(w.context, w.org)).toBe('kept');
    names(w, 'Default', 'Default');
    expect(await ensureNames(w.context, w.org)).toBe('kept');
    expect(w.client.of('POST /v1/events')).toHaveLength(0);
    const member = await setup('bob', true);
    names(member.w, 'Private', 'Default');
    ownNames(member.w, member.w.me.id, 'Bob');
    expect(await ensureNames(member.w.context, member.w.org)).toBe('not-admin');
    expect(member.w.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('writes nothing when the pull fails and tries again at the next opening', async () => {
    const { w } = await setup();
    names(w, 'Example', 'Default');
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await ensureNamesOnce(w.context, w.org)).toBeNull();
    expect(w.client.of('POST /v1/events')).toHaveLength(0);
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null }));
    expect(await ensureNamesOnce(w.context, w.org)).toBe('renamed');
    expect(await ensureNamesOnce(w.context, 'unverified')).toBeNull();
  });

  it('plans nothing from the next person’s store after a sign-out during the pull, and reads nothing in', async () => {
    const { w } = await setup();
    names(w, 'Example', 'Default');
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => {
      // a sign-out while the profiles are pulled
      w.store.reset();
      return { events: [], next_after: null };
    });
    await expect(ensureNames(w.context, w.org)).rejects.toMatchObject({ code: 'unauthorized' });
    expect(w.client.of('POST /v1/events')).toHaveLength(0);
    expect(w.ingested.flatMap((item) => item.items)).toHaveLength(0);
  });
});
