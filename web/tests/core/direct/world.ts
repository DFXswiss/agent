// Test world of the direct messages (ADR-1050): an org with a verified log built through `buildBatch`
// (tests/core/log/world.ts) - ada (admin, the signed-in user), bob (member) with his agent, carol (member) and a
// device -, a store holding ada's session, identity and the log, a scriptable signed client (`FakeClient`) and the
// rows the hub would serve, sealed with the real format.
import { vi } from 'vitest';
import { CERT_VERSION_REPLACING, signCert } from '../../../src/core/crypto/agent';
import * as D from '../../../src/core/crypto/direct';
import type { Sealed } from '../../../src/core/crypto/signed';
import { formatTime } from '../../../src/core/encoding/time';
import type { LogFields } from '../../../src/core/log/entries';
import { createStore } from '../../../src/core/store';
import { setIdentity, setSession } from '../../../src/core/store/slices/me';
import { ensureOrg, setLog } from '../../../src/core/store/slices/orgs';
import { type Actor, actors, idOf, T0, World } from '../log/world';
import { FakeClient } from '../tasks/world';

/** The `agent_add` fields of `agent` for `user` (certificate signed by the user). */
export async function agentAdd(user: Actor, agent: Actor, gen = 1): Promise<LogFields> {
  const pub = agent.identity.public();
  const cert = await signCert(
    user.identity.sig.privateKey,
    { agent: agent.id, pub, user: user.id, gen },
    CERT_VERSION_REPLACING,
  );
  return { type: 'agent_add', subject: agent.id, user: user.id, pub, gen, cert };
}

export async function directWorld() {
  const [ada, bob, carol, dev, bobBot, stranger] = await actors('ada', 'bob', 'carol', 'dev', 'bob bot', 'stranger');
  const world = await World.create(ada);
  await world.admitUser(ada, bob);
  await world.admitUser(ada, carol);
  await world.admitDevice(ada, dev, [world.defaultWg]);
  world.add(bobBot);
  await world.batch(bob, [await agentAdd(bob, bobBot)]);
  const store = createStore();
  setSession(store, ada.id, { keyId: 'session.x', expiresAt: T0 + 3_600_000 });
  setIdentity(store, ada.identity);
  ensureOrg(store, world.org);
  setLog(store, world.org, world.log!);
  const client = new FakeClient();
  const clock = { now: T0 };
  const context = {
    store,
    client,
    now: () => clock.now,
    refreshLog: vi.fn(async () => true),
    ingest: vi.fn(async () => undefined),
  };
  const org = world.org;

  /** The readers of a message between two persons in the current log: both and their active agents. */
  const readers = (a: Actor, b: Actor): D.Reader[] =>
    [
      a.id,
      b.id,
      ...world.state.activeAgents(a.id).map((p) => p.id),
      ...world.state.activeAgents(b.id).map((p) => p.id),
    ].map((id) => ({ id, kem: world.state.principals.get(id)!.kem }));

  /** A message sealed by `author` (acting for `from`) to `to`, at `T0 + minutes`. */
  async function seal(
    author: Actor,
    to: Actor,
    text: string,
    options: {
      readonly from?: Actor;
      readonly minutes?: number;
      readonly replyTo?: string;
      readonly label?: string;
    } = {},
  ): Promise<{ id: string; sealed: Sealed; at: string }> {
    const from = options.from ?? author;
    const id = await idOf(options.label ?? `${author.name} ${to.name} ${text}`);
    const at = formatTime(T0 + (options.minutes ?? 0) * 60_000);
    const input = { id, org, author: author.id, to: to.id, reply_to: options.replyTo ?? '', ts: at };
    const sealed = await D.sealMessage(input, readers(from, to), text, author.identity.sig.privateKey);
    return { id, sealed, at };
  }

  /** The row of the hub for a sealed message. */
  function row(
    message: { id: string; sealed: Sealed; at: string },
    from: Actor,
    author: Actor,
    to: Actor,
    patch: Record<string, unknown> = {},
  ): Record<string, unknown> {
    return {
      id: message.id,
      org,
      from: from.id,
      author: author.id,
      to: to.id,
      reply_to: (message.sealed.header.reply_to as string) || null,
      thread: message.id,
      created_at: message.at,
      read_at: null,
      message: message.sealed,
      ...patch,
    };
  }

  return { world, ada, bob, carol, dev, bobBot, stranger, store, client, context, clock, org, readers, seal, row };
}

export type DirectWorld = Awaited<ReturnType<typeof directWorld>>;
