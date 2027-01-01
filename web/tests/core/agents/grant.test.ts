// The person confirms the full access of an agent (ADR-4749 group C, ADR-4880): one `agent_access` entry per log that
// names no kind, signed by the person's own key; never for an agent of a session, of another person, one that was
// disconnected or revoked; an organization that refuses does not keep the others from it.
import { describe, expect, it } from 'vitest';
import { Prefs } from '../../../src/core/account/prefs';
import { grantable, grantFullAccess } from '../../../src/core/agents/grant';
import { CERT_VERSION, CERT_VERSION_ACCESS, signCert } from '../../../src/core/crypto/agent';
import type { LogFields } from '../../../src/core/log/entries';
import { checkBatch } from '../../../src/core/log/rotation';
import { HubError } from '../../../src/core/net/signedFetch';
import { setIdentity, setSession } from '../../../src/core/store/slices/me';
import { ensureOrg, orgEntry, setLog } from '../../../src/core/store/slices/orgs';
import { credWorld } from '../credentials/world';
import { actor, type Actor, idOf, World } from '../log/world';

type Access = 'full' | 'session' | null;

async function added(user: Actor, agent: Actor, access: Access = null): Promise<LogFields> {
  const pub = agent.identity.public();
  const version = access === null ? CERT_VERSION : CERT_VERSION_ACCESS;
  const certified = { agent: agent.id, pub, user: user.id, gen: 1 };
  const cert = await signCert(user.identity.sig.privateKey, certified, version, access);
  const named = access === null ? {} : { access };
  return { type: 'agent_add', subject: agent.id, user: user.id, pub, gen: 1, cert, ...named, alongside: true };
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
  const prefs = new Prefs(null);
  return { t, bot, other, refusals, sent, stated, prefs, context: { ...t.context, prefs } };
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

  it('is never stated for an agent disconnected in this browser or removed from one of the logs', async () => {
    const here = await setup();
    here.prefs.revokedAgents = () => [here.bot.id];
    await expect(grantFullAccess(here.context, here.bot.id)).rejects.toMatchObject({ code: 'key_revoked' });
    expect(here.sent()).toEqual([[], []]);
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

  it('is stated for several agents of the person with one confirmation, without one that is disconnected', async () => {
    const { t, bot, other, sent, prefs, context } = await setup();
    const second = await actor('bot two');
    const gone = await actor('bot three');
    for (const world of [t.world, other]) {
      for (const agent of [second, gone]) {
        world.add(agent);
        await world.batch(t.me, [await added(t.me, agent)]);
      }
      setLog(t.store, world.org, world.log!);
    }
    prefs.revokedAgents = () => [gone.id];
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
