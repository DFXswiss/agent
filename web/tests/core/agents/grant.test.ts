// The person confirms the full access of an agent (ADR-4749 group C, ADR-4880): one `agent_access` entry per log that
// names no kind, signed by the person's own key; never for an agent of a session, of another person or one that a log
// calls revoked; an organization that refuses does not keep the others from it.
import { describe, expect, it } from 'vitest';
import { carryFullAccess, grantable, grantFullAccess, owedStatements } from '../../../src/core/agents/grant';
import type { Row } from '../../../src/core/agents/list';
import { CERT_VERSION, CERT_VERSION_ACCESS, signCert } from '../../../src/core/crypto/agent';
import type { LogFields } from '../../../src/core/log/entries';
import { checkBatch } from '../../../src/core/log/rotation';
import { HubError } from '../../../src/core/net/signedFetch';
import { setIdentity, setSession } from '../../../src/core/store/slices/me';
import { ensureOrg, orgEntry, setLog } from '../../../src/core/store/slices/orgs';
import { credWorld } from '../credentials/world';
import { actor, type Actor, idOf, World } from '../log/world';

type Access = 'full' | 'session' | null;

async function added(user: Actor, agent: Actor, access: Access = null, gen = 1): Promise<LogFields> {
  const pub = agent.identity.public();
  const version = access === null ? CERT_VERSION : CERT_VERSION_ACCESS;
  const certified = { agent: agent.id, pub, user: user.id, gen };
  const cert = await signCert(user.identity.sig.privateKey, certified, version, access);
  const named = access === null ? {} : { access };
  return { type: 'agent_add', subject: agent.id, user: user.id, pub, gen, cert, ...named, alongside: true };
}

/** The person's two organizations, each with the agent `bot` whose certificate names `access`. */
async function setup(access: Access = null) {
  const t = await credWorld();
  const bot = await actor('bot one');
  const other = new World(await idOf('second org'), await idOf('second default wg'));
  other.add(t.me);
  const founding = { type: 'genesis', subject: t.me.id, pub: t.me.identity.public(), default_wg: other.defaultWg };
  await other.batch(t.me, [{ ...founding, private: true } as LogFields]);
  ensureOrg(t.store, other.org);
  const refusals = new Map<string, HubError>();
  for (const world of [t.world, other]) {
    world.add(bot);
    await world.batch(t.me, [await added(t.me, bot, access)]);
    setLog(t.store, world.org, world.log!);
    t.client.on(`POST /v1/orgs/${world.org}/log`, async (raw) => {
      const refusal = refusals.get(world.org);
      if (refusal !== undefined) throw refusal;
      const body = raw as { entries: never[]; wraps: never[] };
      const result = await checkBatch(world.log, body.entries, body.wraps, t.me.id, { platform: world.platform });
      world.log = result.log;
      return { head: result.log.head };
    });
  }
  const sent = () =>
    [t.world, other].map((world) =>
      t.client
        .of(`POST /v1/orgs/${world.org}/log`)
        .flatMap((call) => (call.body as { entries: { body: Record<string, unknown> }[] }).entries)
        .map(({ body }) => [body.type, body.by, body.subject, body.access]),
    );
  const stated = () =>
    [t.world, other].map((world) => orgEntry(t.store.getState().orgs, world.org).log!.state.member(bot.id)?.access);
  return { t, bot, other, refusals, sent, stated, context: t.context };
}

describe('the full access of an agent', () => {
  it('is stated by the person in every log that names no kind, which then runs its log job', async () => {
    const { t, bot, other, sent, stated, context } = await setup();
    expect(grantable(t.store, bot.id)).toBe(true);
    await grantFullAccess(context, bot.id);
    const entry = ['agent_access', t.me.id, bot.id, 'full'];
    expect(sent()).toEqual([[entry], [entry]]);
    expect(stated()).toEqual(['full', 'full']);
    expect(t.context.refreshLog.mock.calls.map(([org]) => String(org)).sort()).toEqual([t.org, other.org].sort());
    // nothing is left to state
    expect(grantable(t.store, bot.id)).toBe(false);
    await grantFullAccess(context, bot.id);
    expect(sent()).toEqual([[entry], [entry]]);
  });

  it('is never stated for an agent whose log names the limits of a session', async () => {
    const { t, bot, sent, stated, context } = await setup('session');
    expect(grantable(t.store, bot.id)).toBe(false);
    await grantFullAccess(context, bot.id);
    expect(sent()).toEqual([[], []]);
    expect(stated()).toEqual(['session', 'session']);
  });

  it('is never stated for an agent of another person, or without a signed-in person', async () => {
    const { t, bot, sent, context } = await setup();
    const stranger = await actor('stranger');
    setSession(t.store, stranger.id, { keyId: 'session.y', expiresAt: Date.now() + 3_600_000 });
    setIdentity(t.store, stranger.identity);
    expect(grantable(t.store, bot.id)).toBe(false);
    await grantFullAccess(context, bot.id);
    t.store.reset();
    expect(grantable(t.store, bot.id)).toBe(false);
    await expect(grantFullAccess(context, bot.id)).rejects.toMatchObject({ code: 'unauthorized' });
    expect(sent()).toEqual([[], []]);
  });

  it('is never stated for an agent removed from one of the logs', async () => {
    const there = await setup();
    await there.other.batch(there.t.me, [{ type: 'remove', subject: there.bot.id }]);
    setLog(there.t.store, there.other.org, there.other.log!);
    expect(grantable(there.t.store, there.bot.id)).toBe(false);
    await expect(grantFullAccess(there.context, there.bot.id)).rejects.toMatchObject({ code: 'key_revoked' });
    expect(there.sent()).toEqual([[], []]);
  });

  it('goes on past an organization that refuses, names the refusal and can be asked again', async () => {
    const { t, bot, refusals, stated, context } = await setup();
    refusals.set(t.org, new HubError('peer_outdated', 409));
    await expect(grantFullAccess(context, bot.id)).rejects.toMatchObject({ code: 'peer_outdated' });
    expect(stated()).toEqual([null, 'full']);
    expect(grantable(t.store, bot.id)).toBe(true);
    refusals.clear();
    await grantFullAccess(context, bot.id);
    expect(stated()).toEqual(['full', 'full']);
  });

  it('is stated for several agents of the person with one confirmation, without one that is removed', async () => {
    const { t, bot, other, sent, context } = await setup();
    const second = await actor('bot two');
    const gone = await actor('bot three');
    for (const world of [t.world, other]) {
      for (const [agent, gen] of [
        [second, 2],
        [gone, 3],
      ] as const) {
        world.add(agent);
        await world.batch(t.me, [await added(t.me, agent, null, gen)]);
      }
      if (world === other) await world.batch(t.me, [{ type: 'remove', subject: gone.id }]);
      setLog(t.store, world.org, world.log!);
    }
    await grantFullAccess(context, [bot.id, second.id, gone.id, bot.id]);
    const entry = (agent: Actor) => ['agent_access', t.me.id, agent.id, 'full'];
    expect(sent()).toEqual([
      [entry(bot), entry(second)],
      [entry(bot), entry(second)],
    ]);
    expect([bot, second].map((agent) => grantable(t.store, agent.id))).toEqual([false, false]);
    // with nobody left to state it for, the refusal names why
    await expect(grantFullAccess(context, [gone.id])).rejects.toMatchObject({ code: 'key_revoked' });
    await grantFullAccess(context, []);
    expect(sent().flat()).toHaveLength(4);
  });
});

/** The row of `GET /v1/me/agents` of an active agent with a key of its own and full access. */
const listed = (agent: Actor, extra: Partial<Row> = {}): Row =>
  ({ agent_id: agent.id, state: 'active', own_identity: true, full_access: true, ...extra }) as Row;

describe('the full access the person confirmed once, stated by the job', () => {
  it('is written where a log names no kind: remembered in this browser, then carried from a log that states it', async () => {
    const { t, bot, other, sent, stated, context } = await setup();
    const entry = ['agent_access', t.me.id, bot.id, 'full'];
    // neither remembered nor stated anywhere: the list of agents alone never suffices
    expect(await carryFullAccess(context, t.org, [listed(bot)], [])).toBe(false);
    expect(sent()).toEqual([[], []]);
    // the person confirmed it in this browser: the log gets the entry without a question
    expect(await carryFullAccess(context, t.org, [listed(bot)], [bot.id])).toBe(true);
    expect(sent()).toEqual([[entry], []]);
    // another browser of the person, which remembers nothing: the statement of one log is carried to the other
    expect(await carryFullAccess(context, other.org, [listed(bot)], [])).toBe(true);
    expect(sent()).toEqual([[entry], [entry]]);
    expect(stated()).toEqual(['full', 'full']);
    // nothing is left to state
    expect(await carryFullAccess(context, t.org, [listed(bot)], [bot.id])).toBe(false);
    expect(await carryFullAccess(context, other.org, [listed(bot)], [bot.id])).toBe(false);
    expect(sent().flat()).toHaveLength(2);
  });

  it('is never written for an agent the hub does not list as active with full access and a key of its own', async () => {
    const { bot, sent, context, t } = await setup();
    const remembered = [bot.id];
    for (const row of [
      listed(bot, { full_access: false }),
      listed(bot, { full_access: 'yes' }),
      listed(bot, { own_identity: false }),
      listed(bot, { state: 'confirmed' }),
      listed(bot, { state: 'revoked' }),
    ]) {
      expect(await carryFullAccess(context, t.org, [row], remembered)).toBe(false);
    }
    expect(await carryFullAccess(context, t.org, [], remembered)).toBe(false);
    // a run that is no longer current sends nothing
    expect(await carryFullAccess(context, t.org, [listed(bot)], remembered, () => false)).toBe(false);
    expect(sent()).toEqual([[], []]);
  });

  it('is never written for an agent of a session or one a log calls revoked', async () => {
    const session = await setup('session');
    const row = [listed(session.bot)];
    expect(await carryFullAccess(session.context, session.t.org, row, [session.bot.id])).toBe(false);
    expect(session.sent()).toEqual([[], []]);
    const there = await setup();
    await there.other.batch(there.t.me, [{ type: 'remove', subject: there.bot.id }]);
    setLog(there.t.store, there.other.org, there.other.log!);
    expect(await carryFullAccess(there.context, there.t.org, [listed(there.bot)], [there.bot.id])).toBe(false);
    expect(there.sent()).toEqual([[], []]);
  });

  it('leaves an organization that does not read the entry yet to the next run, and goes on there by itself', async () => {
    const { t, bot, other, refusals, stated, context } = await setup();
    refusals.set(t.org, new HubError('peer_outdated', 409));
    expect(await carryFullAccess(context, t.org, [listed(bot)], [bot.id])).toBe(false);
    expect(stated()).toEqual([null, null]);
    refusals.clear();
    expect(await carryFullAccess(context, t.org, [listed(bot)], [bot.id])).toBe(true);
    expect(stated()).toEqual(['full', null]);
    // every other refusal is the job's failure, which it retries
    refusals.set(other.org, new HubError('forbidden', 403));
    const failed = carryFullAccess(context, other.org, [listed(bot)], []);
    await expect(failed).rejects.toMatchObject({ code: 'forbidden' });
    expect(stated()).toEqual(['full', null]);
  });

  it('names the agents a log owes in the order of their IDs', async () => {
    const { t, bot, other } = await setup();
    const logs = [t.world.log!, other.log!];
    const all = new Set([bot.id]);
    expect(owedStatements(logs, t.org, t.me.id, all, all)).toEqual([bot.id]);
    expect(owedStatements(logs, t.org, t.me.id, all, new Set())).toEqual([]);
    expect(owedStatements(logs, t.org, t.me.id, new Set(), all)).toEqual([]);
    expect(owedStatements(logs, 'unknown org', t.me.id, all, all)).toEqual([]);
    expect(owedStatements(logs, t.org, 'another user', all, all)).toEqual([]);
  });
});
