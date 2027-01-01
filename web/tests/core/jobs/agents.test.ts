// Job "agents" (ADR-082 sections 4 and 9): the user's revoked agent – superseded or removed elsewhere in the verified
// logs, or revoked at the hub – is removed from a log where it is still active, with R in the same batch, and the
// credential key is rotated after it; the hub's active own-identity agent is added where it is missing, with the
// certificate of a verified log or – for a pairing this browser confirmed – of the hub's list; the cases in which
// nothing is sent; the silent renewal of an agent's full access and the cases in which nothing is renewed (ADR-4880).
import { describe, expect, it, vi } from 'vitest';
import { Prefs } from '../../../src/core/account/prefs';
import type { Row } from '../../../src/core/agents/list';
import {
  CERT_VERSION,
  CERT_VERSION_ACCESS,
  CERT_VERSION_REPLACING,
  FRESH_MS,
  FRESH_SIGN_IN_MS,
  requireFresh,
  signCert,
  signFresh,
} from '../../../src/core/crypto/agent';
import type { SessionSigner } from '../../../src/core/crypto/session-proof';
import type { JobContext } from '../../../src/core/jobs';
import {
  agentAddOf,
  agentsPlanner,
  hubAgents,
  RENEW_BELOW_MS,
  renewAgents,
  syncAgents,
} from '../../../src/core/agents/sync';
import { job } from '../../../src/core/jobs/agents';
import { rewrap } from '../../../src/core/credentials/rotation';
import { entryHash, type LogFields, logBody, signLogEntry } from '../../../src/core/log/entries';
import { checkBatch } from '../../../src/core/log/rotation';
import type { Principal } from '../../../src/core/log/state';
import { appendEntries, type VerifiedLog } from '../../../src/core/log/verify';
import { HubError } from '../../../src/core/net/signedFetch';
import { setIdentity, setProfile } from '../../../src/core/store/slices/me';
import { ensureOrg, orgEntry, setLog } from '../../../src/core/store/slices/orgs';
import { credWorld, type CredWorld } from '../credentials/world';
import { actor, type Actor, idOf, TS, World } from '../log/world';
import { signedInBrowser } from '../signed-in-browser';

const T = '2026-11-21T12:00:00.000Z';

/** The `agent_add` fields of `agent` for `user`, certified by the user (in the form of ADR-082 unless `version`). */
async function agentAdd(user: Actor, agent: Actor, gen = 1, version = CERT_VERSION_REPLACING): Promise<LogFields> {
  const pub = agent.identity.public();
  const cert = await signCert(user.identity.sig.privateKey, { agent: agent.id, pub, user: user.id, gen }, version);
  return { type: 'agent_add', subject: agent.id, user: user.id, pub, gen, cert };
}

/** A row of `GET /v1/me/agents`. */
function row(agent: string, state: Row['state'], extra: Partial<Row> = {}): Row {
  return {
    agent_id: agent,
    state,
    label_ct: 'x',
    created_at: T,
    confirmed_at: T,
    claimed_at: T,
    last_used_at: null,
    revoked_at: null,
    replaces: null,
    own_identity: true,
    held_identity: false,
    gen: 1,
    revoked_reason: null,
    ...extra,
  };
}

/** A second org of `founder` (`World.create` always takes the same IDs). */
async function secondOrg(founder: Actor): Promise<World> {
  const world = new World(await idOf('second org'), await idOf('second default wg'));
  world.add(founder);
  await world.batch(founder, [
    {
      type: 'genesis',
      subject: founder.id,
      pub: founder.identity.public(),
      default_wg: world.defaultWg,
      private: true,
    },
  ]);
  return world;
}

/** The credential world with a hub that appends batches to its orgs and lists `rows` as the user's agents. */
async function setup(options: { member?: boolean } = {}) {
  const t = await credWorld(options);
  const worlds = new Map<string, World>([[t.org, t.world]]);
  const rows: Row[] = [];
  const serve = (world: World) => {
    t.client.on(`POST /v1/orgs/${world.org}/log`, async (raw) => {
      const body = raw as { expected_seq: number; entries: never[]; wraps: never[] };
      if (body.expected_seq !== world.log!.head.seq + 1) throw new HubError('seq_conflict', 409);
      const result = await checkBatch(world.log, body.entries, body.wraps, t.me.id, { platform: world.platform });
      world.log = result.log;
      await world.store(body.wraps);
      return { head: result.log.head };
    });
    t.client.on(`GET /v1/orgs/${world.org}/log`, async (_body, target) => ({
      entries: world
        .log!.entries.map((entry, seq) => ({ seq, entry }))
        .filter((item) => item.seq > Number(new URL(target, 'https://hub.example').searchParams.get('after') ?? -1)),
      head: world.log!.head,
      next_after: null,
    }));
  };
  serve(t.world);
  t.client.on('GET /v1/me/agents', () => ({ agents: rows }));
  const addOrg = async () => {
    const world = await secondOrg(t.me);
    worlds.set(world.org, world);
    serve(world);
    ensureOrg(t.store, world.org);
    setLog(t.store, world.org, world.log!);
    setProfile(t.store, { orgs: [...worlds.keys()].map((org) => ({ org_id: org })) });
    t.client.on('GET /v1/me', () => ({ user_id: t.me.id, orgs: [...worlds.keys()].map((org) => ({ org_id: org })) }));
    return world;
  };
  const sync = (world: World = t.world) => setLog(t.store, world.org, world.log!);
  return { t, rows, addOrg, sync };
}

function jobContext(t: CredWorld, prefs: Prefs = new Prefs(null), signer: SessionSigner | null = null): JobContext {
  return {
    prefs,
    signer: () => signer,
    store: t.store,
    client: t.client,
    rootKey: t.platform.root,
    now: () => t.clock.now,
    persist: {
      loadPinned: async () => null,
      savePinned: async () => undefined,
      loadPlatformHead: async () => null,
      savePlatformHead: async () => undefined,
    },
  };
}

const runOf = (t: CredWorld, org = t.org, generation = t.store.generation) => ({
  org,
  trigger: 'log' as const,
  generation,
});

const types = (t: CredWorld, world: World) =>
  t.client
    .of(`POST /v1/orgs/${world.org}/log`)
    .map((call) => (call.body as { entries: { body: { type: string } }[] }).entries.map((e) => e.body.type));

describe('hubAgents', () => {
  it('reads the revoked and expired agents and every active own-identity agent by generation', async () => {
    const sig = new Uint8Array(32);
    const rows = [
      row('a', 'active', { own_identity: false }),
      row('b', 'active', { gen: null }),
      row('d', 'active', { gen: 5 }),
      row('c', 'active', { gen: 4 }),
      row('e', 'revoked'),
      row('f', 'expired'),
      row('g', 'confirmed'),
    ];
    expect(await hubAgents(rows, 'me', sig)).toEqual({
      revoked: new Set(['e', 'f']),
      active: [
        { id: 'c', gen: 4, add: null },
        { id: 'd', gen: 5, add: null },
      ],
    });
    expect(await hubAgents([], 'me', sig)).toEqual({ revoked: new Set(), active: [] });
  });
});

describe('the agents job', () => {
  it('removes an agent the hub revoked with its rotations, then the credential key is rotated', async () => {
    const { t, rows, sync } = await setup();
    const bot = await actor('bot one');
    t.world.add(bot);
    await t.world.batch(t.me, [await agentAdd(t.me, bot)]);
    sync();
    const context = jobContext(t);
    // still active at the hub: nothing to do
    rows.push(row(bot.id, 'active'));
    expect(await syncAgents(context, runOf(t))).toBe(false);
    rows[0] = row(bot.id, 'revoked', { revoked_reason: 'revoked' });
    t.clock.now = Date.parse('2026-11-21T12:30:00.000Z');
    expect(await syncAgents(context, runOf(t))).toBe(true);
    expect(types(t, t.world)).toEqual([['remove', 'rotate', 'rotate']]);
    expect(orgEntry(t.store.getState().orgs, t.org).log!.state.member(bot.id)).toBeNull();
    // the job credential-rewrap runs after this one: the agent lost the credential key
    const result = await rewrap(context, runOf(t));
    expect(result).toMatchObject({ status: 'rotated', epoch: 2 });
    expect(t.hub.rotations[0]!.wraps.map((wrap) => wrap.recipient_id)).not.toContain(bot.id);
    // gone: nothing more to do
    expect(await syncAgents(context, runOf(t))).toBe(false);
  });

  it('lets a member without admin right remove its revoked agent with the rotations it owes', async () => {
    const { t, rows, sync } = await setup({ member: true });
    expect(t.world.state.isAdmin(t.me.id)).toBe(false);
    const bot = await actor('bot one');
    t.world.add(bot);
    await t.world.batch(t.me, [await agentAdd(t.me, bot)]);
    sync();
    rows.push(row(bot.id, 'revoked', { revoked_reason: 'revoked' }));
    expect(await syncAgents(jobContext(t), runOf(t))).toBe(true);
    expect(types(t, t.world)).toEqual([['remove', 'rotate', 'rotate']]);
    const state = orgEntry(t.store.getState().orgs, t.org).log!.state;
    expect(state.member(bot.id)).toBeNull();
    expect(state.agentOwed.size).toBe(0);
  });

  it('removes an agent superseded in another org, then adds the new one there with its certificate', async () => {
    const { t, rows, addOrg, sync } = await setup();
    const [first, second] = [await actor('bot one'), await actor('bot two')];
    t.world.add(first, second);
    const other = await addOrg();
    other.add(first, second);
    await t.world.batch(t.me, [await agentAdd(t.me, first, 1)]);
    sync();
    await other.batch(t.me, [await agentAdd(t.me, second, 2)]);
    sync(other);
    rows.push(row(second.id, 'active', { gen: 2 }), row(first.id, 'revoked', { revoked_reason: 'replaced' }));
    const context = jobContext(t);
    expect(await syncAgents(context, runOf(t))).toBe(true);
    expect(await syncAgents(context, runOf(t))).toBe(true);
    expect(types(t, t.world)).toEqual([['remove', 'rotate', 'rotate'], ['agent_add']]);
    const state = orgEntry(t.store.getState().orgs, t.org).log!.state;
    expect(state.activeAgents(t.me.id).map((agent) => agent.id)).toEqual([second.id]);
    expect(t.world.currentKey(second.id, 'org', t.org)).toBe(t.world.currentKey(t.me.id, 'org', t.org));
    expect(await syncAgents(context, runOf(t))).toBe(false);
    expect(await syncAgents(context, runOf(t, other.org))).toBe(false);
  });

  it('adds an agent added alongside in another org next to the agent of this log, which stays (ADR-432)', async () => {
    const { t, rows, addOrg, sync } = await setup();
    const [first, second] = [await actor('bot one'), await actor('bot two')];
    t.world.add(first, second);
    const other = await addOrg();
    other.add(first, second);
    const beside = async (agent: Actor, gen: number) =>
      ({ ...(await agentAdd(t.me, agent, gen)), alongside: true }) as LogFields;
    await t.world.batch(t.me, [await beside(first, 1)]);
    sync();
    await other.batch(t.me, [await beside(second, 2)]);
    sync(other);
    rows.push(row(second.id, 'active', { gen: 2 }), row(first.id, 'active', { gen: 1 }));
    const context = jobContext(t);
    expect(await syncAgents(context, runOf(t))).toBe(true);
    expect(await syncAgents(context, runOf(t, other.org))).toBe(true);
    expect(types(t, t.world)).toEqual([['agent_add']]);
    expect(types(t, other)).toEqual([['agent_add']]);
    for (const world of [t.world, other]) {
      const state = orgEntry(t.store.getState().orgs, world.org).log!.state;
      expect(state.activeAgents(t.me.id).map((agent) => agent.id)).toEqual([first.id, second.id]);
    }
    expect(await syncAgents(context, runOf(t))).toBe(false);
    expect(await syncAgents(context, runOf(t, other.org))).toBe(false);
  });

  it('adds an older agent where a newer one added itself, which the older one may not do itself (ADR-432)', async () => {
    const { t, rows, addOrg, sync } = await setup();
    const [first, second] = [await actor('bot one'), await actor('bot two')];
    t.world.add(first, second);
    const other = await addOrg();
    other.add(first, second);
    const beside = async (agent: Actor, gen: number) =>
      ({ ...(await agentAdd(t.me, agent, gen, CERT_VERSION)), alongside: true }) as LogFields;
    await t.world.batch(t.me, [await beside(first, 1)]);
    sync();
    await other.batch(second, [await beside(second, 2)]); // the newer agent adds itself
    sync(other);
    // the older agent adding itself below its sibling is refused by the log rule
    await expect(other.batch(first, [await beside(first, 1)])).rejects.toMatchObject({ code: 'log_agent' });
    rows.push(row(second.id, 'active', { gen: 2 }), row(first.id, 'active', { gen: 1 }));
    const context = jobContext(t);
    expect(await syncAgents(context, runOf(t, other.org))).toBe(true);
    expect(await syncAgents(context, runOf(t))).toBe(true);
    for (const world of [t.world, other]) {
      const state = orgEntry(t.store.getState().orgs, world.org).log!.state;
      expect(state.activeAgents(t.me.id).map((agent) => agent.id)).toEqual([first.id, second.id]);
    }
    const added = t.client.of(`POST /v1/orgs/${other.org}/log`)[0]!.body as {
      entries: { body: Record<string, unknown> }[];
    };
    expect(added.entries.map((entry) => [entry.body.by, entry.body.subject])).toEqual([[t.me.id, first.id]]);
  });

  it("adds the hub's active agent no log names yet when its certificate verifies under the user's key", async () => {
    const { t, rows } = await setup();
    const [bot, mallory] = [await actor('bot one'), await actor('mallory')];
    t.world.add(bot);
    const pub = bot.identity.public();
    const certBy = (signer: Actor) =>
      signCert(signer.identity.sig.privateKey, { agent: bot.id, pub, user: t.me.id, gen: 1 });
    const prefs = new Prefs(null);
    const context = jobContext(t, prefs);
    const genuine = await certBy(t.me);
    // a pairing this browser did not confirm: nothing is added, even with a genuine certificate
    rows.push(row(bot.id, 'active', { pub, cert: genuine }));
    expect(await syncAgents(context, runOf(t))).toBe(false);
    const { prefs: _prefs, ...withoutPrefs } = context;
    expect(await syncAgents(withoutPrefs, runOf(t))).toBe(false);
    // confirmed here, but keys without a certificate, a certificate the user did not sign, another certificate
    const forged = await certBy(mallory);
    const remembered = { [bot.id]: genuine };
    vi.spyOn(prefs, 'confirmedAgents').mockReturnValue(remembered);
    rows[0] = row(bot.id, 'active', { pub });
    expect(await syncAgents(context, runOf(t))).toBe(false);
    rows[0] = row(bot.id, 'active', { cert: genuine });
    expect(await syncAgents(context, runOf(t))).toBe(false);
    rows[0] = row(bot.id, 'active', { pub, cert: forged });
    expect(await syncAgents(context, runOf(t))).toBe(false);
    remembered[bot.id] = forged;
    expect(await syncAgents(context, runOf(t))).toBe(false);
    remembered[bot.id] = genuine;
    rows[0] = row(bot.id, 'active', { pub, cert: genuine });
    // another client appended first: the log is read again and the batch rebuilt
    await t.world.batch(t.me, [{ type: 'rotate', scope: 'org', scope_id: t.org, epoch: 2 }]);
    t.client.on('GET /v1/platform/log', async (_body, target) => ({
      entries: t.platform.entries
        .map((entry, seq) => ({ seq, entry }))
        .filter((item) => item.seq > Number(new URL(target, 'https://hub.example').searchParams.get('after') ?? -1)),
      head: { seq: t.platform.entries.length - 1, hash: await entryHash(t.platform.entries.at(-1)!) },
      next_after: null,
    }));
    expect(await syncAgents(context, runOf(t))).toBe(true);
    expect(types(t, t.world)).toEqual([['agent_add'], ['agent_add']]);
    const after = orgEntry(t.store.getState().orgs, t.org).log!.state;
    expect(after.activeAgents(t.me.id).map((agent) => agent.id)).toEqual([bot.id]);
    expect(after.member(bot.id)!.alongside).toBe(true);
    // every epoch the browser holds is wrapped to it (the epoch the other client created follows by catch-up)
    const sent = t.client.of(`POST /v1/orgs/${t.org}/log`).at(-1)!.body as { wraps: Record<string, unknown>[] };
    expect(sent.wraps.filter((w) => w.recipient_id === bot.id).map((w) => [w.scope, w.epoch])).toEqual([
      ['org', 1],
      ['wg', 1],
    ]);
  });

  it('removes an agent the logs revoke even while the hub still lists it as active', async () => {
    const { t, rows, sync } = await setup();
    const bot = await actor('bot one');
    t.world.add(bot);
    await t.world.batch(t.me, [await agentAdd(t.me, bot)]);
    await t.world.batch(t.me, [{ type: 'remove', subject: bot.id }]);
    sync();
    rows.push(row(bot.id, 'active'));
    // removed other than with its user: never added again
    expect(await syncAgents(jobContext(t), runOf(t))).toBe(false);
  });

  it('does nothing without an identity, a verified log or after a sign-out, and is registered', async () => {
    const { t, rows } = await setup();
    rows.push(row((await actor('bot one')).id, 'active'));
    const context = jobContext(t);
    const stale = runOf(t, t.org, t.store.generation - 1);
    expect(await syncAgents(context, stale)).toBe(false);
    expect(await syncAgents(context, runOf(t, 'unknown org'))).toBe(false);
    setIdentity(t.store, null);
    expect(await syncAgents(context, runOf(t))).toBe(false);
    expect(t.client.of('GET /v1/me/agents')).toHaveLength(1);
    expect(job).toMatchObject({ name: 'agents', order: 33, triggers: ['login', 'log', 'interval'], retry: true });
    t.client.on('GET /v1/me/agents', () => ({ agents: null }));
    setIdentity(t.store, t.me.identity);
    await expect(job.run(context, runOf(t))).rejects.toThrow('unavailable');
  });
});

describe('the renewal of full access (ADR-4880)', () => {
  /** An org with one agent per kind of access (null: a certificate that names none), all active at the hub. */
  async function renewable() {
    const s = await setup();
    const agents = { full: await actor('bot one'), session: await actor('bot two'), none: await actor('bot three') };
    s.t.world.add(agents.full, agents.session, agents.none);
    const kinds = [
      [agents.full, 'full'],
      [agents.session, 'session'],
      [agents.none, null],
    ] as const;
    for (const [index, [agent, access]] of kinds.entries()) {
      const pub = agent.identity.public();
      const certified = { agent: agent.id, pub, user: s.t.me.id, gen: index + 1 };
      const version = access === null ? CERT_VERSION : CERT_VERSION_ACCESS;
      const cert = await signCert(s.t.me.identity.sig.privateKey, certified, version, access);
      const fields = { type: 'agent_add', subject: agent.id, user: s.t.me.id, pub, gen: index + 1, cert };
      const named = access === null ? {} : { access };
      await s.t.world.batch(s.t.me, [{ ...fields, ...named, alongside: true } as LogFields]);
      s.rows.push(row(agent.id, 'active', { gen: index + 1 }));
      s.t.client.on(`PUT /v1/me/agents/${agent.id}/renewal`, (body) => {
        s.rows[index] = { ...s.rows[index]!, renewal: body };
        return {};
      });
    }
    s.sync();
    const fields = {
      agentId: agents.full.id,
      agentSig: agents.full.identity.sigPublic(),
      gen: 1,
      userId: s.t.me.id,
    };
    const sent = () =>
      Object.values(agents).map((agent) => s.t.client.of(`PUT /v1/me/agents/${agent.id}/renewal`).length);
    const browser = await signedInBrowser(s.t.clock.now);
    const context = (prefs?: Prefs) => jobContext(s.t, prefs, browser.signer);
    return { ...s, agents, fields, sent, context, browser };
  }

  it('renews only the agent the log names with full access, and again once less than 20 hours are left', async () => {
    const { t, rows, fields, sent, browser, context: contextOf } = await renewable();
    const context = contextOf();
    await syncAgents(context, runOf(t));
    expect(sent()).toEqual([1, 0, 0]);
    const start = t.clock.now;
    const end = await requireFresh(t.me.identity.sigPublic(), rows[0]!.renewal, fields, start, browser.passkeys);
    expect(end).toBe(start + FRESH_MS);
    await syncAgents(context, runOf(t));
    t.clock.now = end - RENEW_BELOW_MS;
    await syncAgents(context, runOf(t));
    expect(sent()).toEqual([1, 0, 0]);
    t.clock.now += 1;
    await syncAgents(context, runOf(t));
    expect(sent()).toEqual([2, 0, 0]);
  });

  it('never renews an agent the user disconnected here, whatever the hub still lists', async () => {
    const { t, agents, sent, context } = await renewable();
    const prefs = new Prefs(null);
    vi.spyOn(prefs, 'revokedAgents').mockReturnValue([agents.full.id]);
    await syncAgents(context(prefs), runOf(t));
    expect(sent()).toEqual([0, 0, 0]);
  });

  it('never renews an agent the hub revoked, or one the hub does not list', async () => {
    const { t, rows, agents, sent, context } = await renewable();
    rows[0] = row(agents.full.id, 'revoked', { revoked_reason: 'revoked' });
    await syncAgents(context(), runOf(t));
    rows.splice(0, 1);
    await syncAgents(context(), runOf(t));
    expect(sent()).toEqual([0, 0, 0]);
  });

  it('never renews an agent another org of the user removed, also while the hub lists it as active', async () => {
    const { t, agents, addOrg, sync, rows, sent, context } = await renewable();
    const other = await addOrg();
    other.add(agents.full);
    const pub = agents.full.identity.public();
    const certified = { agent: agents.full.id, pub, user: t.me.id, gen: 1 };
    const cert = await signCert(t.me.identity.sig.privateKey, certified, CERT_VERSION_ACCESS, 'full');
    const add = { type: 'agent_add', subject: agents.full.id, user: t.me.id, pub, gen: 1, cert };
    await other.batch(t.me, [{ ...add, access: 'full', alongside: true } as LogFields]);
    await other.batch(t.me, [{ type: 'remove', subject: agents.full.id }]);
    sync(other);
    expect(await renewAgents(context(), runOf(t), rows)).toEqual([]);
    expect(sent()).toEqual([0, 0, 0]);
  });

  it('replaces a renewal that is not the user’s own and signs nothing after a sign-out', async () => {
    const { t, rows, fields, agents, sent, browser, context } = await renewable();
    const mallory = await actor('mallory');
    const forged = await signFresh(mallory.identity.sig.privateKey, browser.signer, fields, t.clock.now);
    rows[0] = { ...rows[0]!, renewal: forged };
    expect(await renewAgents(context(), runOf(t), rows)).toEqual([agents.full.id]);
    expect(await renewAgents(context(), runOf(t, t.org, t.store.generation - 1), rows)).toEqual([]);
    setIdentity(t.store, null);
    expect(await renewAgents(context(), runOf(t), rows)).toEqual([]);
    expect(sent()).toEqual([1, 0, 0]);
  });

  it('reads the log up to its head before it signs: a removal another client wrote ends the renewal', async () => {
    const { t, rows, agents, sent, context } = await renewable();
    const held = orgEntry(t.store.getState().orgs, t.org).log!.head;
    // another client of the user removed the agent; this browser was not told and the hub still lists it as active
    await t.world.batch(t.me, [{ type: 'remove', subject: agents.full.id }]);
    expect(rows[0]!.state).toBe('active');
    expect(orgEntry(t.store.getState().orgs, t.org).log!.head).toEqual(held);
    expect(await renewAgents(context(), runOf(t), rows)).toEqual([]);
    expect(orgEntry(t.store.getState().orgs, t.org).log!.head).toEqual(t.world.log!.head);
    expect(sent()).toEqual([0, 0, 0]);
  });

  it('signs nothing while the log cannot be read, or when the hub serves a shorter one', async () => {
    const { t, rows, sent, context } = await renewable();
    const path = `GET /v1/orgs/${t.org}/log`;
    t.client.on(path, () => {
      throw new HubError('unavailable', 503);
    });
    await expect(renewAgents(context(), runOf(t), rows)).rejects.toMatchObject({ code: 'unavailable' });
    t.client.on(path, () => ({ entries: [], head: { seq: 0, hash: 'x' }, next_after: null }));
    await expect(renewAgents(context(), runOf(t), rows)).rejects.toMatchObject({ code: 'log_rollback' });
    expect(sent()).toEqual([0, 0, 0]);
  });

  it('signs nothing without a passkey sign-in, or later than seven days after the session it certified', async () => {
    const { t, rows, agents, sent, context } = await renewable();
    const end = t.clock.now;
    expect(await renewAgents(jobContext(t), runOf(t), rows)).toEqual([]);
    t.clock.now = end + FRESH_SIGN_IN_MS + 1000;
    expect(await renewAgents(context(), runOf(t), rows)).toEqual([]);
    expect(sent()).toEqual([0, 0, 0]);
    t.clock.now = end + FRESH_SIGN_IN_MS;
    expect(await renewAgents(context(), runOf(t), rows)).toEqual([agents.full.id]);
  });
});

describe('agentsPlanner and agentAddOf', () => {
  const principal = (id: string, extra: Partial<Principal> = {}): Principal =>
    ({ id, kind: 'agent', parent: 'me', gen: 1, removedSeq: null, removedWithUser: false, ...extra }) as Principal;

  /** A verified log with these principals, `active` as the user's active agents and `entries`. */
  const fake = (org: string, principals: Principal[], active: Principal[] = [], entries: unknown[] = []) =>
    ({
      state: {
        org,
        principals: new Map(principals.map((p) => [p.id, p])),
        activeAgents: () => active,
        agentsOf: (user: string) => principals.filter((p) => p.parent === user),
      },
      entries,
    }) as unknown as VerifiedLog;

  const added = (subject: string, gen: number, user = 'me') => ({
    body: { type: 'agent_add', subject, user, gen, pub: { kem: 'k', sig: 's' }, cert: 'c' },
  });
  const addOf = (subject: string, gen: number) => ({
    type: 'agent_add',
    subject,
    user: 'me',
    pub: { kem: 'k', sig: 's' },
    gen,
    cert: 'c',
    alongside: true,
  });
  const hub = (active: { id: string; gen: number }[], revoked: string[] = []) => ({
    revoked: new Set(revoked),
    active,
  });

  it('adds an agent that came back with its user and leaves every other case alone', () => {
    const elsewhere = fake(
      'o2',
      [],
      [],
      [
        { body: { type: 'rotate' } },
        added('x', 2),
        added('b', 2, 'other'),
        added('b', 1),
        added('b', 2),
        added('c', 3),
      ],
    );
    const back = principal('b', { gen: 2, removedSeq: 3, removedWithUser: true });
    const log = fake('o1', [back]);
    expect(agentsPlanner(hub([{ id: 'b', gen: 2 }]), [log, elsewhere])(log, 'me')).toEqual({
      entries: [addOf('b', 2)],
    });
    // no hub agent; one revoked by the hub; one the log never names
    expect(agentsPlanner(hub([]), [log])(log, 'me')).toBeNull();
    expect(agentsPlanner(hub([{ id: 'b', gen: 2 }], ['b']), [log])(log, 'me')).toBeNull();
    expect(agentsPlanner(hub([{ id: 'b', gen: 2 }]), [log])(log, 'me')).toBeNull();
    // the hub names an agent of another user of this log
    const foreign = principal('b', { parent: 'other', gen: 2 });
    const withForeign = fake('o1', [foreign]);
    expect(agentsPlanner(hub([{ id: 'b', gen: 2 }]), [withForeign, elsewhere])(withForeign, 'me')).toBeNull();
    // the active agent is it
    const active = principal('b', { gen: 2 });
    const withB = fake('o1', [active], [active]);
    expect(agentsPlanner(hub([{ id: 'b', gen: 2 }]), [withB])(withB, 'me')).toBeNull();
    // a newer agent that replaced its predecessors (no `alongside`) is never undercut; one added alongside is
    const newer = principal('n', { gen: 3 });
    const withNewer = fake('o1', [newer], [newer]);
    expect(agentsPlanner(hub([{ id: 'b', gen: 2 }]), [withNewer, elsewhere])(withNewer, 'me')).toBeNull();
    const beside = principal('n', { gen: 3, alongside: true });
    const withBeside = fake('o1', [beside], [beside]);
    expect(agentsPlanner(hub([{ id: 'b', gen: 2 }]), [withBeside, elsewhere])(withBeside, 'me')).toEqual({
      entries: [addOf('b', 2)],
    });
    // a generation is never reused
    const same = principal('n', { gen: 2, alongside: true });
    const withSame = fake('o1', [same], [same]);
    expect(agentsPlanner(hub([{ id: 'b', gen: 2 }]), [withSame, elsewhere])(withSame, 'me')).toBeNull();
    // an older active agent stays: the add is `alongside` and removes nobody (ADR-432)
    const older = principal('n', { gen: 1 });
    const withOlder = fake('o1', [older], [older]);
    expect(agentsPlanner(hub([{ id: 'b', gen: 2 }]), [withOlder, elsewhere])(withOlder, 'me')).toEqual({
      entries: [addOf('b', 2)],
    });
  });

  it('adds every missing active agent of the hub in one batch and removes every revoked one', () => {
    const elsewhere = fake('o2', [], [], [added('b', 2), added('c', 3)]);
    const empty = fake('o1', []);
    expect(
      agentsPlanner(
        hub([
          { id: 'b', gen: 2 },
          { id: 'c', gen: 3 },
          { id: 'd', gen: 3 },
        ]),
        [empty, elsewhere],
      )(empty, 'me'),
    ).toEqual({ entries: [addOf('b', 2), addOf('c', 3)] });
    // two agents of the user are revoked at the hub: both are removed, the third stays
    const [x, y, z] = [
      principal('x', { gen: 1, alongside: true }),
      principal('y', { gen: 2, alongside: true }),
      principal('z', { gen: 3, alongside: true }),
    ];
    const three = fake('o1', [x, y, z], [x, y, z]);
    expect(agentsPlanner(hub([{ id: 'z', gen: 3 }], ['x', 'y']), [three])(three, 'me')).toEqual({
      entries: [
        { type: 'remove', subject: 'x' },
        { type: 'remove', subject: 'y' },
      ],
    });
  });

  it('states the kind of access beside its certificate and never brings an agent back with another one (ADR-4880)', () => {
    const named = { body: { ...added('b', 2).body, alongside: true, access: 'full' } };
    const elsewhere = fake('o2', [], [], [named]);
    const empty = fake('o1', []);
    expect(agentsPlanner(hub([{ id: 'b', gen: 2 }]), [empty, elsewhere])(empty, 'me')).toEqual({
      entries: [{ ...addOf('b', 2), access: 'full' }],
    });
    const back = (access: 'full' | 'session' | null) =>
      fake('o1', [principal('b', { gen: 2, removedSeq: 3, removedWithUser: true, alongside: true, access })]);
    for (const [access, plan] of [
      ['full', { entries: [{ ...addOf('b', 2), access: 'full' }] }],
      [null, { entries: [{ ...addOf('b', 2), access: 'full' }] }],
      ['session', null],
    ] as const) {
      const log = back(access);
      expect(agentsPlanner(hub([{ id: 'b', gen: 2 }]), [log, elsewhere])(log, 'me')).toEqual(plan);
    }
  });

  it('reads the agent member of genesis and accept', async () => {
    const [user, bot] = [await actor('member user'), await actor('member bot')];
    const pub = bot.identity.public();
    const certified = { agent: bot.id, pub, user: user.id, gen: 1 };
    const cert = await signCert(user.identity.sig.privateKey, certified, CERT_VERSION_REPLACING);
    const org = await idOf('member org');
    const fields: LogFields = {
      type: 'genesis',
      subject: user.id,
      pub: user.identity.public(),
      default_wg: await idOf('member org wg'),
      private: true,
      agent: { id: bot.id, pub, gen: 1, cert },
    };
    const genesis = await signLogEntry(logBody({ org, head: null }, user.id, fields, TS), bot.identity.sig.privateKey);
    const log = await appendEntries(null, [genesis], user.identity.public().sig);
    expect(agentAddOf([log], user.id, bot.id, 1)).toEqual({
      type: 'agent_add',
      subject: bot.id,
      user: user.id,
      pub,
      gen: 1,
      cert,
    });
    expect(agentAddOf([log], user.id, bot.id, 2)).toBeNull();
  });
});
