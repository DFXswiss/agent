// The community client (14-community.md section 4.2) against a simulated hub: bootstrap of epoch 1, key requests
// served by a holder and opened by the requester (wrong keys and forged wraps rejected), self-wraps after a new
// sign-in, reading with pinned author keys and every check that makes a message unverifiable, live frames, posting
// (429, mute, retry with the same bytes), read position, deletion, moderation, the display name, a hub without the
// community, failures and sign-outs in flight.
import { describe, expect, it } from 'vitest';
import { Prefs, type PrefStorage } from '../../../src/core/account/prefs';
import { signCert } from '../../../src/core/crypto/agent';
import { codeOf } from '../../../src/core/community/codes';
import {
  Community,
  community,
  communityOf,
  POLL_MS,
  RETRY_FALLBACK_S,
  SERVE_ROUNDS,
  TICK_MS,
} from '../../../src/core/community/engine';
import * as C from '../../../src/core/crypto/community';
import { CryptoError } from '../../../src/core/crypto/errors';
import { Secret } from '../../../src/core/crypto/secret';
import { random } from '../../../src/core/crypto/subtle';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { uuid7 } from '../../../src/core/encoding/ids';
import { bodyJson } from '../../../src/core/encoding/json';
import { HubError } from '../../../src/core/net/signedFetch';
import { frames, putMessages } from '../../../src/core/store/slices/community';
import { putEvents } from '../../../src/core/store/slices/events';
import { setIdentity } from '../../../src/core/store/slices/me';
import { setActiveOrg } from '../../../src/core/store/slices/session';
import { ManualTimers, settle } from '../net/stream';
import { CommunityHub, seedKey, T0, until, type User } from './hub';

class MemoryStorage implements PrefStorage {
  readonly items = new Map<string, string>();
  getItem(key: string) {
    return this.items.get(key) ?? null;
  }
  setItem(key: string, value: string) {
    this.items.set(key, value);
  }
  removeItem(key: string) {
    this.items.delete(key);
  }
}

interface Client {
  readonly engine: Community;
  readonly timers: ManualTimers;
  readonly prefs: Prefs;
  readonly user: User;
}

/** A client whose community screen is open (`watch`), or one behind another page (`open` false). */
function connect(hub: CommunityHub, user: User, withPrefs = true, open = true): Client {
  const timers = new ManualTimers();
  const prefs = new Prefs(new MemoryStorage());
  const engine = new Community({
    store: user.store,
    client: user.client,
    now: () => hub.now,
    timers,
    random: () => 0.5,
    ...(withPrefs && { prefs }),
  });
  if (open) engine.watch();
  return { engine, timers, prefs, user };
}

const state = (client: Client | User) => ('engine' in client ? client.user : client).store.getState().community;
const frame = (client: Client, change: string, seq = 0) => frames.community(client.user.store, { change, seq });
const body = (name: string, text: string) => bodyJson({ name, text, v: 1 });

async function failure(run: () => Promise<unknown>): Promise<string> {
  try {
    await run();
  } catch (error) {
    return codeOf(error);
  }
  return 'none';
}

/** A holder `a` (with the known key `raw`, started) and a hub. */
async function withHolder(raw = random(32)) {
  const hub = new CommunityHub();
  const a = await hub.user();
  await seedKey(hub, a, raw);
  const A = connect(hub, a);
  await A.engine.start();
  return { hub, a, A, raw };
}

/** `b` started without the key (its request open), plus the holder of `withHolder`. */
async function withRequester() {
  const setup = await withHolder();
  const b = await setup.hub.user();
  const B = connect(setup.hub, b);
  await B.engine.start();
  return { ...setup, b, B };
}

/** Wraps `key` to the open request of `user` as `wrapper` would, with any wrapper key and epoch. */
async function forgeWrap(hub: CommunityHub, user: User, wrapper: User, key: Secret, overrides: object = {}) {
  const request = hub.requests.get(user.id)!;
  const wrap = await C.wrapCommunityKey(b64uDecode(request.kem_pub), 1, request.id, key);
  request.wrapped = {
    epoch: 1,
    wrap,
    sig: await C.signCommunityWrap(wrapper.identity.sig.privateKey, 1, request.id, wrap),
    wrapped_by: wrapper.id,
    wrapper_sig: hub.keys.get(wrapper.id)!,
    ...overrides,
  };
}

describe('key distribution', () => {
  it('creates epoch 1 on an empty hub', async () => {
    const hub = new CommunityHub();
    const a = await hub.user();
    const A = connect(hub, a);
    const started = A.engine.start();
    expect(A.engine.start()).toBe(started);
    expect(state(A).phase).toBe('loading');
    await started;
    expect(state(A)).toMatchObject({
      phase: 'ready',
      key: 'ready',
      loaded: true,
      older: false,
      me: a.id,
      messages: [],
    });
    expect(hub.epoch?.epoch).toBe(1);
    expect(hub.wraps.has(a.id)).toBe(true);
    expect(hub.calls).toEqual([
      'POST /v1/community/join',
      'GET /v1/community',
      'POST /v1/community/epochs',
      'GET /v1/community/messages?limit=50',
      'GET /v1/community/requests?limit=10',
    ]);
  });

  it('requests the key, gets it from a holder and reads what was written before', async () => {
    const { hub, a, A, b, B } = await withRequester();
    expect(state(B)).toMatchObject({ phase: 'ready', key: 'waiting', waitingSince: T0 });
    expect(hub.requests.has(b.id)).toBe(true);
    await A.engine.post('Anna', 'before');
    frame(B, 'message', 1);
    await until(() => state(B).messages.length === 1);
    expect(state(B).messages.map((m) => m.status)).toEqual(['pending']);

    frame(A, 'request', 1);
    expect(A.timers.pending).toEqual([1500]);
    A.timers.advance(1500);
    await until(() => hub.requests.get(b.id)?.wrapped != null);
    expect(hub.requests.get(b.id)?.wrapped?.wrapped_by).toBe(a.id);

    frame(B, 'key', 1);
    await until(() => state(B).key === 'ready' && hub.calls.at(-1) === 'GET /v1/community/requests?limit=10');
    expect(state(B)).toMatchObject({ key: 'ready', keyCode: null, waitingSince: null });
    expect(state(B).messages).toMatchObject([{ status: 'verified', name: 'Anna', text: 'before', author: a.id }]);
    expect(hub.wraps.has(b.id)).toBe(true);
    expect(hub.requests.has(b.id)).toBe(false);
    expect(B.timers.pending).toEqual([]);
    expect(hub.calls.at(-1)).toBe('GET /v1/community/requests?limit=10');
  });

  it('opens its self-wrap after a new sign-in', async () => {
    const { hub, a, raw } = await withHolder();
    hub.insert(a.id, null);
    const again = connect(hub, hub.signIn(a));
    hub.calls.length = 0;
    await again.engine.start();
    expect(state(again).key).toBe('ready');
    expect(hub.calls).not.toContain('PUT /v1/community/request');
    // the key is the one of the epoch: a message sealed under it opens
    await hub.sealed(a, raw, body('Anna', 'x'));
    await again.engine.pullNew();
    expect(state(again).messages.at(-1)).toMatchObject({ status: 'verified', text: 'x' });
  });

  it('marks a broken self-wrap as failed', async () => {
    const { hub, a } = await withHolder();
    const sw = hub.wraps.get(a.id)!;
    hub.wraps.set(a.id, { ...sw, sig: sw.sig.slice(0, -4) + 'AAAA' });
    const again = connect(hub, hub.signIn(a));
    await again.engine.start();
    expect(state(again)).toMatchObject({ key: 'failed', keyCode: 'signature_invalid' });

    const wrap = await C.wrapCommunityKey(a.identity.kemPublic(), 1, a.id, Secret.random());
    const sig = await C.signCommunityWrap(a.identity.sig.privateKey, 1, a.id, wrap);
    hub.wraps.set(a.id, { epoch: 1, wrap, sig });
    const third = connect(hub, hub.signIn(a));
    await third.engine.start();
    expect(state(third)).toMatchObject({ key: 'failed', keyCode: 'decrypt_failed' });
  });

  it('rejects a wrong key, a forged wrap and a wrap of another epoch', async () => {
    const { hub, a, A, b, B } = await withRequester();
    const m = await hub.user();
    const cases: [object, Secret][] = [
      [{}, Secret.random()],
      [{ wrapper_sig: hub.keys.get(a.id) }, Secret.random()],
      [{ epoch: 2 }, Secret.random()],
    ];
    for (const [index, [overrides, key]] of cases.entries()) {
      await forgeWrap(hub, b, m, key, overrides);
      frame(B, 'key');
      await until(() => hub.rejects.length === index + 1);
      expect(state(B).key).toBe('waiting');
      expect(hub.requests.get(b.id)?.wrapped).toBeNull();
    }
    expect(hub.rejects).toEqual([
      [m.id, b.id],
      [m.id, b.id],
      [m.id, b.id],
    ]);
    await A.engine.serve();
    frame(B, 'key');
    await until(() => state(B).key === 'ready');
  });

  it('tolerates a wrap that is gone at the reject, and fails on other reject errors', async () => {
    const { hub, b, B } = await withRequester();
    const m = await hub.user();
    await forgeWrap(hub, b, m, Secret.random());
    hub.failWith('POST /v1/community/request/reject', new HubError('not_found', 404));
    await B.engine.refresh();
    expect(state(B).key).toBe('waiting');
    hub.failWith('POST /v1/community/request/reject', new HubError('unavailable', 503));
    expect(await failure(() => B.engine.refresh())).toBe('unavailable');
  });

  it('reads the state again after losing an epoch race', async () => {
    const hub = new CommunityHub();
    const a = await hub.user();
    const b = await hub.user();
    hub.failWith('POST /v1/community/epochs', () =>
      seedKey(hub, a, random(32)).then(() => {
        throw new HubError('community_epoch_exists', 409);
      }),
    );
    const B = connect(hub, b);
    await B.engine.start();
    expect(state(B)).toMatchObject({ phase: 'ready', key: 'waiting' });
    expect(hub.requests.has(b.id)).toBe(true);
  });

  it('gives a wrapped request of another browser a minute, then replaces it', async () => {
    const { hub, a, b } = await withRequester();
    const request = hub.requests.get(b.id)!;
    await forgeWrap(hub, b, a, Secret.random());
    const other = connect(hub, hub.signIn(b));
    hub.calls.length = 0;
    await other.engine.start();
    expect(hub.calls).not.toContain('PUT /v1/community/request');
    expect(state(other).key).toBe('waiting');
    other.timers.advance(POLL_MS);
    await until(() => hub.calls.includes('PUT /v1/community/request'));
    // the call is recorded before the double stores it: wait for the replacement itself
    await until(() => hub.requests.get(b.id)?.id !== request.id);
    expect(hub.requests.get(b.id)?.id).not.toBe(request.id);
  });

  it('replaces an unwrapped request it does not know, and keeps its own', async () => {
    const { hub, b, B } = await withRequester();
    const first = hub.requests.get(b.id)!.id;
    hub.calls.length = 0;
    frame(B, 'mute');
    await until(() => hub.calls.length === 1);
    await settle();
    expect(hub.requests.get(b.id)!.id).toBe(first);
    const other = connect(hub, hub.signIn(b));
    await other.engine.start();
    expect(hub.requests.get(b.id)!.id).not.toBe(first);
  });

  it('polls every minute while waiting, also after a failed poll', async () => {
    const { hub, B } = await withRequester();
    expect(B.timers.pending).toEqual([POLL_MS]);
    hub.failWith('GET /v1/community', new HubError('unavailable', 503));
    hub.calls.length = 0;
    B.timers.advance(POLL_MS);
    await until(() => hub.calls.length === 1 && B.timers.pending.length === 1);
    expect(B.timers.pending).toEqual([POLL_MS]);
    hub.calls.length = 0;
    B.timers.advance(POLL_MS);
    await until(() => hub.calls.length > 0);
    expect(hub.calls[0]).toBe('GET /v1/community');
  });

  it('runs no key flow without an identity', async () => {
    const hub = new CommunityHub();
    const a = await hub.user();
    setIdentity(a.store, null);
    const A = connect(hub, a);
    await A.engine.start();
    expect(state(A)).toMatchObject({ phase: 'ready', key: 'none' });
    expect(hub.epoch).toBeNull();
    expect(await failure(() => A.engine.post('A', 'x'))).toBe('community_no_key');
  });
});

describe('serving requests', () => {
  it('skips entries that cannot be sealed', async () => {
    const { hub, a, A, b } = await withRequester();
    const real = hub.requests.get(b.id)!;
    hub.answer.set('GET /v1/community/requests', () => ({
      requests: [null, { id: 'x', kem_pub: 'AAAA' }, { id: real.id, kem_pub: real.kem_pub }],
    }));
    await A.engine.serve();
    expect(hub.requests.get(b.id)?.wrapped?.wrapped_by).toBe(a.id);
    expect(hub.sent.at(-1)).toMatchObject({ wraps: [{ request: real.id, epoch: 1 }] });
  });

  it('serves full pages up to the round limit, once at a time, and quietly on failures', async () => {
    const { hub, A } = await withHolder();
    const full = { requests: Array.from({ length: 10 }, () => ({ id: uuid7(), kem_pub: 'AAAA' })) };
    hub.answer.set('GET /v1/community/requests', () => full);
    hub.calls.length = 0;
    const first = A.engine.serve();
    expect(A.engine.serve()).toBe(first);
    await first;
    expect(hub.calls).toEqual(Array(SERVE_ROUNDS).fill('GET /v1/community/requests?limit=10'));
    hub.answer.set('GET /v1/community/requests', () => ({}));
    hub.calls.length = 0;
    await A.engine.serve();
    expect(hub.calls).toEqual(['GET /v1/community/requests?limit=10']);
    hub.failWith('GET /v1/community/requests', new HubError('unavailable', 503));
    await A.engine.serve();
  });

  it('does not serve without the key or an identity', async () => {
    const { hub, B } = await withRequester();
    hub.calls.length = 0;
    await B.engine.serve();
    frame(B, 'request');
    expect(B.timers.pending).toEqual([POLL_MS]);
    const { hub: hub2, a, A } = await withHolder();
    setIdentity(a.store, null);
    hub2.calls.length = 0;
    await A.engine.serve();
    expect([...hub.calls, ...hub2.calls]).toEqual([]);
  });
});

describe('reading', () => {
  it('loads older pages and pulls new messages page by page', async () => {
    const hub = new CommunityHub();
    const a = await hub.user();
    await seedKey(hub, a, random(32));
    for (let i = 0; i < 60; i += 1) hub.insert(a.id, null);
    const A = connect(hub, a);
    expect(await A.engine.loadOlder()).toBeUndefined();
    await A.engine.start();
    expect(state(A).messages).toHaveLength(50);
    expect(state(A)).toMatchObject({ older: true, loaded: true });
    expect(state(A).messages[0]).toMatchObject({ seq: 11, removed: true, status: 'verified', text: null });
    await A.engine.loadOlder();
    expect(state(A).messages).toHaveLength(60);
    expect(state(A).older).toBe(false);
    for (let i = 0; i < 150; i += 1) hub.insert(a.id, null);
    hub.calls.length = 0;
    frame(A, 'message');
    await until(() => state(A).messages.length === 210);
    expect(hub.calls).toEqual([
      'GET /v1/community/messages?after=60&limit=100',
      'GET /v1/community/messages?after=160&limit=100',
    ]);
    expect(state(A).messages).toHaveLength(210);
  });

  it('pulls from the hub head before the first page was loaded', async () => {
    const hub = new CommunityHub();
    const a = await hub.user();
    const A = connect(hub, a);
    await A.engine.pullNew();
    expect(hub.calls).toEqual(['GET /v1/community/messages?after=0&limit=100']);
  });

  it('reads the newest page at a visit and shows it, however far the reader went back', async () => {
    const hub = new CommunityHub();
    const a = await hub.user();
    await seedKey(hub, a, random(32));
    const A = connect(hub, a);
    // an empty community: one page, nothing shown
    await A.engine.readLatest();
    expect(hub.calls).toEqual(['GET /v1/community/messages?limit=50']);
    expect(state(A)).toMatchObject({ messages: [], loaded: true, older: false });
    for (let i = 0; i < 260; i += 1) hub.insert(a.id, null);
    await A.engine.start();
    for (let i = 0; i < 4; i += 1) await A.engine.loadOlder();
    expect(state(A).messages).toHaveLength(250);
    hub.insert(a.id, null);
    hub.calls.length = 0;
    await A.engine.readLatest();
    // one request; the window is the newest page again, the older pages are dropped
    expect(hub.calls).toEqual(['GET /v1/community/messages?limit=50']);
    expect(state(A).messages.map((m) => m.seq)).toEqual(Array.from({ length: 50 }, (_, index) => 212 + index));
    expect(state(A)).toMatchObject({ loaded: true, older: true, head: 261 });
  });

  it('keeps the messages a pull brought that are newer than the page of a visit', async () => {
    const hub = new CommunityHub();
    const a = await hub.user();
    await seedKey(hub, a, random(32));
    for (let i = 0; i < 3; i += 1) hub.insert(a.id, null);
    const A = connect(hub, a);
    await A.engine.start();
    // the visit's page is the one of its time; before it is applied a newer message arrived through a frame's pull
    hub.answer.set('GET /v1/community/messages', (result) => {
      hub.answer.delete('GET /v1/community/messages');
      const late = hub.insert(a.id, null);
      putMessages(a.store, [{ ...state(A).messages[0]!, seq: late.seq, id: late.id }]);
      return result;
    });
    await A.engine.readLatest();
    expect(state(A).messages.map((m) => m.seq)).toEqual([1, 2, 3, 4]);
  });

  it('shows a removal another browser made while no frame arrived once a visit reads the page again', async () => {
    const { hub, a, A, raw } = await withHolder();
    const row = await hub.sealed(a, raw, body('Anna', 'x'));
    await A.engine.pullNew();
    expect(state(A).messages[0]).toMatchObject({ removed: false, text: 'x' });
    // a removal whose frame lands while the visit's page is on its way stays removed when the older page arrives
    const later = await hub.sealed(a, raw, body('Anna', 'y'));
    await A.engine.pullNew();
    // (the page was built before the removal: it still carries the text)
    hub.answer.set('GET /v1/community/messages', (result) => {
      hub.answer.delete('GET /v1/community/messages');
      later.deleted = 'moderator';
      frame(A, 'delete', later.seq);
      return result;
    });
    await A.engine.readLatest();
    expect(state(A).messages.find((m) => m.seq === later.seq)).toMatchObject({ removed: true, text: null });
    // the frame's pull runs after the visit's read: let it end
    await A.engine.pullNew();
    expect(state(A).messages.find((m) => m.seq === later.seq)).toMatchObject({ removed: true, text: null });
    // a removed row read again takes the hub's new moderator mark of its author
    expect(state(A).messages.find((m) => m.seq === later.seq)!.moderator).toBe(false);
    hub.moderators.add(a.id);
    await A.engine.readLatest();
    expect(state(A).messages.find((m) => m.seq === later.seq)).toMatchObject({ removed: true, moderator: true });
    hub.moderators.delete(a.id);
    // a pull that failed before does not stop the visit's read, which comes after it
    hub.failWith('GET /v1/community/messages', new HubError('unavailable', 503));
    const failed = A.engine.pullNew();
    row.deleted = 'moderator';
    await A.engine.readLatest();
    expect(await failure(() => failed)).toBe('unavailable');
    expect(state(A).messages[0]).toMatchObject({ removed: true, text: null });
  });

  it('checks every row of a visit again from the bytes the hub holds now', async () => {
    const { hub, a, A, raw } = await withHolder();
    const row = await hub.sealed(a, raw, body('Anna', 'x'));
    const signed = row.message as { ct: string };
    await A.engine.pullNew();
    expect(state(A).messages[0]).toMatchObject({ status: 'verified', text: 'x' });
    // other bytes under the same ID and signature: refused at the visit; the moderator mark is the new row's
    hub.moderators.add(a.id);
    row.message = { ...signed, ct: 'AAAA' };
    await A.engine.readLatest();
    expect(state(A).messages[0]).toMatchObject({ status: 'unverifiable', text: null, moderator: true });
    row.message = signed;
    await A.engine.readLatest();
    expect(state(A).messages[0]).toMatchObject({ status: 'verified', text: 'x' });
  });

  it('pins author keys on first sight and refuses a changed key', async () => {
    const { hub, a, A, b, B, raw } = await withRequester();
    await A.engine.serve();
    frame(B, 'key');
    await until(() => state(B).key === 'ready');
    await hub.sealed(a, raw, body('Anna', 'one'));
    await B.engine.pullNew();
    expect(B.prefs.communityKeys(b.id)).toEqual({ [a.id]: hub.keys.get(a.id) });
    const again = connect(hub, hub.signIn(b));
    again.prefs.setCommunityKeys(b.id, { [a.id]: hub.keys.get(b.id)! });
    await again.engine.start();
    expect(state(again).messages.at(-1)).toMatchObject({ status: 'unverifiable', name: null, text: null });
  });

  it("shows an agent's message when its certificate verifies under its user's pinned key (ADR-082)", async () => {
    const { hub, a, raw } = await withHolder();
    const agentOf = async (user: User, signer: User = user) => {
      const bot = await hub.user();
      const pub = bot.identity.public();
      const cert = await signCert(signer.identity.sig.privateKey, { agent: bot.id, pub, user: user.id, gen: 1 });
      const info = { user: user.id, user_sig_pub: hub.keys.get(user.id)!, kem_pub: pub.kem, gen: 1, cert };
      hub.agents.set(bot.id, info);
      return { bot, info };
    };
    const { bot } = await agentOf(a);
    await hub.sealed(bot, raw, body('Anna', 'from the agent'));
    // a certificate the user did not sign, a malformed agent member
    const { bot: forged } = await agentOf(a, await hub.user());
    await hub.sealed(forged, raw, body('Anna', 'x'));
    const { bot: odd } = await agentOf(a);
    hub.agents.set(odd.id, 'x');
    await hub.sealed(odd, raw, body('Anna', 'x'));
    const reader = connect(hub, hub.signIn(a));
    await reader.engine.start();
    expect(state(reader).messages.map((m) => [m.status, m.agent ?? false])).toEqual([
      ['verified', true],
      ['unverifiable', false],
      ['unverifiable', false],
    ]);
    // the user's own agent's message is the user's own: the hub offers `delete` on it (ADR-082)
    expect(state(reader).messages[0]).toMatchObject({ name: 'Anna', text: 'from the agent', actions: ['delete'] });
    expect(reader.prefs.communityKeys(a.id)[a.id]).toBe(hub.keys.get(a.id));
    // the user's key is pinned like a user author's: another key of that user makes the agent unverifiable
    const pinned = connect(hub, hub.signIn(a));
    pinned.prefs.setCommunityKeys(a.id, { [a.id]: hub.keys.get(bot.id)! });
    await pinned.engine.start();
    expect(state(pinned).messages[0]).toMatchObject({ status: 'unverifiable', name: null, text: null });
    expect(state(pinned).messages[0]).not.toHaveProperty('agent');
    // the action the hub names is the one it grants: the user deletes its agent's message as its author
    await reader.engine.remove(hub.rows[0]!.id);
    expect(hub.rows[0]!.deleted).toBe('author');
    expect(state(reader).messages[0]).toMatchObject({ removed: true, actions: [] });
  });

  it('shows no content of a message that fails any check', async () => {
    const { hub, a, raw } = await withHolder();
    const c = await hub.user();
    const good = await hub.sealed(a, raw, body('Anna', 'ok'));
    hub.insert(a.id, good.message); // another row ID than the header's
    hub.insert(c.id, good.message, good.id); // another author than the header's
    hub.servedKeys.set(c.id, hub.keys.get(a.id)!);
    await hub.sealed(a, raw, body('Anna', 'x'), { epoch: 2 });
    await hub.sealed(a, raw, body('Anna', ''));
    await hub.sealed(a, random(32), body('Anna', 'x'));
    const d = await hub.user();
    hub.servedKeys.set(d.id, null);
    await hub.sealed(d, raw, body('Dora', 'x'));
    const e = await hub.user();
    hub.servedKeys.set(e.id, 'not a key');
    await hub.sealed(e, raw, body('Emil', 'x'));
    const tampered = await hub.sealed(a, raw, body('Anna', 'x'));
    tampered.message = { ...(tampered.message as object), sig: (good.message as { sig: string }).sig };
    const late = hub.insert(a.id, null);
    late.created_at = 'yesterday';
    const reader = connect(hub, hub.signIn(a), false);
    await reader.engine.start();
    expect(state(reader).messages.map((m) => m.status)).toEqual([
      'verified',
      ...Array(8).fill('unverifiable'),
      'verified',
    ]);
    expect(state(reader).messages.at(-1)).toMatchObject({ removed: true, at: 0 });
    expect(state(reader).messages[0]!.at).toBe(T0);
  });

  it('drops the waiting rows of the pages a visit dropped, so the key does not bring them back', async () => {
    const { hub, a, A, B, raw } = await withRequester();
    for (let i = 0; i < 55; i += 1) await hub.sealed(a, raw, body('Anna', `m${i}`));
    await B.engine.pullNew();
    expect(state(B).messages).toHaveLength(55);
    await B.engine.readLatest();
    expect(state(B).messages).toHaveLength(50);
    await A.engine.serve();
    frame(B, 'key');
    await until(() => state(B).messages.every((m) => m.status !== 'pending'));
    expect(state(B).messages.map((m) => m.seq)).toEqual(Array.from({ length: 50 }, (_, index) => 6 + index));
    // an empty page drops every waiting row
    const { hub: other, a: c, A: holder, B: D, raw: key } = await withRequester();
    await other.sealed(c, key, body('Anna', 'x'));
    await D.engine.pullNew();
    expect(state(D).messages).toHaveLength(1);
    other.answer.set('GET /v1/community/messages', (result) => ({ ...(result as object), messages: [] }));
    await D.engine.readLatest();
    expect(state(D).messages).toEqual([]);
    other.answer.clear();
    await holder.engine.serve();
    frame(D, 'key');
    await until(() => state(D).key === 'ready');
    await settle();
    expect(state(D).messages).toEqual([]);
  });

  it('opens pending messages when the key arrives, unless another epoch', async () => {
    const { hub, a, A, b, B, raw } = await withRequester();
    await hub.sealed(a, raw, body('Anna', 'x'), { epoch: 2 });
    await hub.sealed(a, raw, body('Anna', 'y'));
    await B.engine.pullNew();
    expect(state(B).messages.map((m) => m.status)).toEqual(['pending', 'pending']);
    await A.engine.serve();
    frame(B, 'key');
    await until(() => state(B).messages.every((m) => m.status !== 'pending'));
    expect(state(B).messages.map((m) => m.status)).toEqual(['unverifiable', 'verified']);
    expect(b.id).not.toBe(a.id);
  });

  it('refuses malformed pages', async () => {
    const { hub, A } = await withHolder();
    hub.insert(hub.keys.keys().next().value!, null);
    await A.engine.pullNew();
    hub.answer.set('GET /v1/community/messages', () => ({ messages: [{ seq: 'x' }], authors: {} }));
    expect(await failure(() => A.engine.loadOlder())).toBe('request_invalid');
    hub.answer.set('GET /v1/community/messages', () => null);
    expect(await failure(() => A.engine.pullNew())).toBe('request_invalid');
    const figures = { unread: 0, head_seq: 1, last_read_seq: 0, posted: false };
    const row = { seq: 1, id: 'i', author: 'u', created_at: 't', deleted: 'author', message: null };
    // the old forms: a row without the hub's actions or with an unknown one, a page without the reader's figures
    const pages = [
      { messages: [row], authors: {}, ...figures },
      { messages: [{ ...row, actions: ['ban'] }], authors: {}, ...figures },
      { messages: [], authors: {} },
      { messages: [], authors: {}, ...figures, unread: -1 },
      { messages: [], authors: {}, ...figures, head_seq: 'x' },
      { messages: [], authors: {}, ...figures, last_read_seq: null },
      { messages: [], authors: {}, ...figures, posted: 'yes' },
    ];
    for (const page of pages) {
      hub.answer.set('GET /v1/community/messages', () => page);
      expect(await failure(() => A.engine.pullNew())).toBe('request_invalid');
    }
    hub.answer.set('GET /v1/community/messages', () => ({
      messages: [],
      authors: { x: null, y: { sig_pub: 1 } },
      next_before: 5,
      ...figures,
    }));
    await A.engine.pullNew();
  });

  it('marks moderators, drops removed messages and takes the hub figures the frame pull brings', async () => {
    const { hub, a, A, raw } = await withHolder();
    const b = await hub.user();
    hub.moderators.add(a.id);
    const row = await hub.sealed(a, raw, body('Anna', 'x'));
    const other = await hub.sealed(b, raw, body('Bea', 'y'));
    await A.engine.pullNew();
    expect(state(A).messages[0]).toMatchObject({ moderator: true, status: 'verified', actions: ['delete'] });
    expect(state(A).messages[1]!.actions).toEqual(['remove', 'mute']);
    expect(state(A).unread).toBe(1);
    // another browser removes both: the frame drops the content at once, the pull brings the hub's count
    row.deleted = 'author';
    other.deleted = 'moderator';
    frame(A, 'delete', row.seq);
    expect(state(A).messages[0]).toMatchObject({ removed: true, text: null, name: null, actions: [] });
    frame(A, 'delete', other.seq);
    await until(() => state(A).unread === 0);
  });
});

describe('a client behind another page', () => {
  const messageReads = (hub: CommunityHub) => hub.calls.filter((call) => call.startsWith('GET /v1/community/messages'));

  it('reads no message, and keeps the unread count through the state on every frame', async () => {
    const { hub, a, raw } = await withHolder();
    const b = await hub.user();
    const B = connect(hub, b, true, false);
    hub.calls.length = 0;
    await B.engine.start();
    expect(state(B)).toMatchObject({ phase: 'ready', loaded: false, messages: [], unread: 0 });
    const row = await hub.sealed(a, raw, body('Anna', 'x'));
    frame(B, 'message', row.seq);
    await until(() => state(B).unread === 1);
    row.deleted = 'author';
    frame(B, 'delete', row.seq);
    await until(() => state(B).unread === 0);
    await hub.sealed(a, raw, body('Anna', 'y'));
    frames.hello(b.store);
    await until(() => state(B).unread === 1);
    // a changed moderator role reads no message again either
    hub.moderators.add(b.id);
    await B.engine.refresh();
    expect(state(B)).toMatchObject({ moderator: true, loaded: false, messages: [] });
    await settle();
    expect(messageReads(hub)).toEqual([]);
    // a failed read of the state is left to the next frame
    hub.failWith('GET /v1/community', new HubError('unavailable', 503));
    frame(B, 'message');
    await until(() => hub.fail.get('GET /v1/community')!.times === 0);
    await settle();
    expect(state(B)).toMatchObject({ phase: 'ready', unread: 1 });
  });

  it('reads the newest page at a visit and follows the messages until the screen is left', async () => {
    const { hub, a, raw } = await withHolder();
    await hub.sealed(a, raw, body('Anna', 'one'));
    const reader = connect(hub, hub.signIn(a), true, false);
    // the client is new: the visit starts it, and the start reads the page once
    const leave = reader.engine.watch();
    hub.calls.length = 0;
    await reader.engine.visit();
    expect(messageReads(hub)).toEqual(['GET /v1/community/messages?limit=50']);
    expect(state(reader).messages.map((m) => m.text)).toEqual(['one']);
    await hub.sealed(a, raw, body('Anna', 'two'));
    frame(reader, 'message');
    await until(() => state(reader).messages.length === 2);
    // left twice counts once: a second open screen keeps following
    const other = reader.engine.watch();
    leave();
    leave();
    await hub.sealed(a, raw, body('Anna', 'three'));
    frame(reader, 'message');
    await until(() => state(reader).messages.length === 3);
    other();
    await hub.sealed(a, raw, body('Anna', 'four'));
    hub.calls.length = 0;
    frame(reader, 'message');
    await until(() => state(reader).head === 4);
    expect(hub.calls).toEqual(['GET /v1/community']);
    // the next visit of the running client reads the state and the newest page
    reader.engine.watch();
    hub.calls.length = 0;
    await reader.engine.visit();
    expect([...hub.calls].sort()).toEqual(['GET /v1/community', 'GET /v1/community/messages?limit=50']);
    expect(state(reader).messages.map((m) => m.text)).toEqual(['one', 'two', 'three', 'four']);
  });

  it('reads the names for the muted users like a visit, and keeps the messages the screen loaded', async () => {
    const { hub, a, raw } = await withHolder();
    for (let i = 0; i < 55; i += 1) await hub.sealed(a, raw, body('Anna', `m${i}`));
    const reader = connect(hub, hub.signIn(a), true, false);
    const leave = reader.engine.watch();
    hub.calls.length = 0;
    // opened directly: the newest page of messages
    await reader.engine.visitNames();
    expect(messageReads(hub)).toEqual(['GET /v1/community/messages?limit=50']);
    expect(state(reader).messages.at(-1)).toMatchObject({ author: a.id, name: 'Anna' });
    await reader.engine.loadOlder();
    leave();
    await hub.sealed(a, raw, body('Anna B.', 'new'));
    // after the screen: its older pages stay, and what is newer is pulled
    reader.engine.watch();
    hub.calls.length = 0;
    await reader.engine.visitNames();
    expect(hub.calls).toEqual(['GET /v1/community/messages?after=55&limit=100']);
    expect(state(reader).messages).toHaveLength(56);
    expect(state(reader).messages.at(-1)).toMatchObject({ name: 'Anna B.' });
  });

  it('reads the page with a start that runs already, and none after a failed start', async () => {
    const { hub, a } = await withHolder();
    const late = connect(hub, hub.signIn(a), true, false);
    // the background job started the client: its start reads the page of the screen opened meanwhile, once
    hub.calls.length = 0;
    const starting = late.engine.start();
    late.engine.watch();
    await Promise.all([starting, late.engine.visit()]);
    expect(messageReads(hub)).toEqual(['GET /v1/community/messages?limit=50']);
    expect(state(late).loaded).toBe(true);
    const failed = connect(hub, hub.signIn(a));
    hub.failWith('POST /v1/community/join', new HubError('unavailable', 503));
    hub.calls.length = 0;
    await failed.engine.visit();
    expect(state(failed)).toMatchObject({ phase: 'error', code: 'unavailable', loaded: false });
    expect(messageReads(hub)).toEqual([]);
  });

  it('reads no message for a screen left before the start or the read before it ended', async () => {
    const { hub, a, raw } = await withHolder();
    const reader = connect(hub, hub.signIn(a), true, false);
    const left = reader.engine.watch();
    hub.calls.length = 0;
    const visit = reader.engine.visit();
    // the join is still on its way
    left();
    await visit;
    expect(state(reader)).toMatchObject({ phase: 'ready', loaded: false, messages: [] });
    expect(messageReads(hub)).toEqual([]);
    // a pull ends with the page during which the screen was left, and the reads that wait behind it read nothing
    for (let i = 0; i < 101; i += 1) await hub.sealed(a, raw, body('Anna', `m${i}`));
    const leave = reader.engine.watch();
    hub.answer.set('GET /v1/community/messages', (result) => {
      leave();
      return result;
    });
    await Promise.all([reader.engine.pullNew(), reader.engine.readLatest(), reader.engine.pullNew()]);
    expect(messageReads(hub)).toEqual(['GET /v1/community/messages?after=0&limit=100']);
    // the next visit reads the newest page
    hub.calls.length = 0;
    reader.engine.watch();
    await reader.engine.visit();
    expect(messageReads(hub)).toEqual(['GET /v1/community/messages?limit=50']);
    expect(state(reader).messages.at(-1)).toMatchObject({ seq: 101, text: 'm100' });
  });

  it('brings the unread count of a frame whose pull waited until the screen was left', async () => {
    const { hub, a, raw } = await withHolder();
    const first = await hub.sealed(a, raw, body('Anna', 'one'));
    const B = connect(hub, await hub.user(), true, false);
    const leave = B.engine.watch();
    await B.engine.visit();
    expect(state(B).unread).toBe(1);
    // while a visit's page is on its way, a message arrives, its frame queues a pull, and the screen is left
    hub.answer.set('GET /v1/community/messages', (result) => {
      hub.answer.clear();
      hub.insert(a.id, first.message);
      frame(B, 'message');
      leave();
      return result;
    });
    hub.calls.length = 0;
    await B.engine.readLatest();
    await until(() => state(B).unread === 2);
    await settle();
    expect(hub.calls).toEqual(['GET /v1/community/messages?limit=50', 'GET /v1/community']);
  });

  it('reads the rows of a changed role again at the next visit when the screen was left during the reading', async () => {
    const { hub, a, raw } = await withHolder();
    await hub.sealed(a, raw, body('Anna', 'one'));
    const b = await hub.user();
    const B = connect(hub, b, true, false);
    const leave = B.engine.watch();
    await B.engine.visit();
    hub.moderators.add(b.id);
    hub.answer.set('GET /v1/community', (result) => {
      leave();
      hub.answer.clear();
      return result;
    });
    await B.engine.refresh();
    expect(state(B)).toMatchObject({ moderator: true });
    expect(state(B).messages[0]!.actions).toEqual([]);
    const again = B.engine.watch();
    hub.answer.set('GET /v1/community/messages', (result) => {
      again();
      hub.answer.clear();
      return result;
    });
    const reload = 'GET /v1/community/messages?after=0&limit=100';
    hub.calls.length = 0;
    await B.engine.refresh();
    expect(messageReads(hub)).toEqual([reload]);
    B.engine.watch();
    await B.engine.refresh();
    expect(messageReads(hub)).toEqual([reload, reload]);
    await B.engine.refresh();
    expect(messageReads(hub)).toEqual([reload, reload]);
    expect(state(B).messages[0]!.actions).toEqual(['remove', 'mute']);
  });
});

describe('live frames', () => {
  it('ignores frames before the start and unknown changes', async () => {
    const hub = new CommunityHub();
    const a = await hub.user();
    const A = connect(hub, a);
    frame(A, 'message');
    await settle();
    expect(hub.calls).toEqual([]);
    await A.engine.start();
    hub.calls.length = 0;
    frame(A, 'other');
    await settle();
    expect(hub.calls).toEqual([]);
    frame(A, 'delete', 99); // an unknown removal: nothing to drop, the pull brings the hub's figures
    await settle();
    expect(hub.calls).toEqual(['GET /v1/community/messages?after=0&limit=100']);
  });

  it('reads state and new messages again after a reconnect or resync', async () => {
    const { hub, A } = await withHolder();
    hub.calls.length = 0;
    frames.hello(A.user.store);
    await until(() => hub.calls.length === 2);
    expect(hub.calls).toEqual(['GET /v1/community', 'GET /v1/community/messages?after=0&limit=100']);
    hub.calls.length = 0;
    frames.resync(A.user.store);
    await until(() => hub.calls.length === 2);
    expect(hub.calls).toEqual(['GET /v1/community', 'GET /v1/community/messages?after=0&limit=100']);
  });

  it('swallows failures of frame-driven work and of the pull after a post', async () => {
    const { hub, A } = await withHolder();
    const down = new HubError('unavailable', 503);
    for (const [change, route] of [
      ['message', 'GET /v1/community/messages'],
      ['key', 'GET /v1/community'],
      ['hello', 'GET /v1/community'],
    ] as const) {
      hub.failWith(route, down);
      hub.calls.length = 0;
      frame(A, change);
      await until(() => hub.fail.get(route)!.times === 0);
      await settle();
    }
    hub.failWith('GET /v1/community/messages', down);
    await A.engine.post('Anna', 'x');
    expect(hub.rows).toHaveLength(1);
    expect(hub.fail.get('GET /v1/community/messages')!.times).toBe(0);
  });

  it('follows a mute', async () => {
    const { hub, a, A } = await withHolder();
    hub.members.get(a.id)!.muted = '2026-11-23T12:00:00.000Z';
    frame(A, 'mute');
    await until(() => state(A).muted);
  });

  it('follows a read position that an agent of the person or another browser moved', async () => {
    const { hub, a, A, raw } = await withHolder();
    const b = await hub.user();
    await hub.sealed(b, raw, body('Bea', 'x'));
    await A.engine.refresh();
    expect(state(A).unread).toBe(1);
    hub.members.get(a.id)!.last_read = 1;
    hub.calls.length = 0;
    frame(A, 'read');
    await until(() => state(A).unread === 0);
    expect(hub.calls).toEqual(['GET /v1/community']);
  });
});

describe('posting', () => {
  it('cleans name and text, remembers the name and shows the message', async () => {
    const { hub, a, A } = await withHolder();
    await A.engine.post('  Anna​ ', '\r\nHallo\r\nWelt ‮');
    expect(state(A)).toMatchObject({ posted: true, retryAt: null });
    expect(state(A).messages).toMatchObject([{ status: 'verified', name: 'Anna', text: 'Hallo\nWelt', author: a.id }]);
    expect(A.prefs.communityName(a.id)).toBe('Anna');
    expect(A.engine.defaultName()).toBe('Anna');
    expect(hub.rows).toHaveLength(1);
    expect(await failure(() => A.engine.post('Anna', ' \n '))).toBe('header_invalid');
  });

  it('keeps the sealed message for a retry after 429 or an unreachable hub', async () => {
    const { hub, A } = await withHolder();
    hub.failWith('POST /v1/community/messages', new HubError('rate_limited', 429, null, 4));
    expect(await failure(() => A.engine.post('Anna', 'x'))).toBe('rate_limited');
    expect(state(A).retryAt).toBe(T0 + 4000);
    hub.failWith('POST /v1/community/messages', new HubError('rate_limited', 429));
    expect(await failure(() => A.engine.post('Anna', 'x'))).toBe('rate_limited');
    expect(state(A).retryAt).toBe(T0 + RETRY_FALLBACK_S * 1000);
    hub.failWith('POST /v1/community/messages', new HubError('unavailable', 0));
    expect(await failure(() => A.engine.post('Anna', 'x'))).toBe('unavailable');
    await A.engine.post('Anna', 'x');
    const posts = hub.sent.filter((_, i) => hub.calls[i] === 'POST /v1/community/messages');
    expect(new Set(posts.map((p) => JSON.stringify(p))).size).toBe(1);
    expect(state(A).retryAt).toBeNull();
    // a changed text is a new message
    hub.failWith('POST /v1/community/messages', new HubError('unavailable', 0));
    await failure(() => A.engine.post('Anna', 'y'));
    await A.engine.post('Anna', 'z');
    expect(hub.rows.map((r) => r.seq)).toEqual([1, 2]);
  });

  it('notes a mute and drops the sealed message after a refusal', async () => {
    const { hub, a, A } = await withHolder();
    hub.members.get(a.id)!.muted = '2026-11-23T12:00:00.000Z';
    expect(await failure(() => A.engine.post('Anna', 'x'))).toBe('community_muted');
    expect(state(A).muted).toBe(true);
    hub.members.get(a.id)!.muted = null;
    hub.failWith('POST /v1/community/messages', () => {
      throw new Error('boom');
    });
    expect(await failure(() => A.engine.post('Anna', 'x'))).toBe('unavailable');
    await A.engine.post('Anna', 'x');
    const posts = hub.sent.filter((_, i) => hub.calls[i] === 'POST /v1/community/messages');
    expect(new Set(posts.map((p) => JSON.stringify(p))).size).toBe(2);
  });
});

describe('read position, deletion and moderation', () => {
  it('moves the read position forward only', async () => {
    const { hub, a, raw } = await withHolder();
    const b = await hub.user();
    await hub.sealed(a, raw, body('Anna', '1'));
    await hub.sealed(a, raw, body('Anna', '2'));
    const B = connect(hub, b);
    await B.engine.start();
    expect(state(B).unread).toBe(2);
    await B.engine.markRead(1);
    expect(state(B)).toMatchObject({ lastRead: 1, unread: 1 });
    hub.calls.length = 0;
    await B.engine.markRead(1);
    expect(hub.calls).toEqual([]);
    await B.engine.markRead(9);
    expect(state(B)).toMatchObject({ lastRead: 2, unread: 0 });
    hub.answer.set('PUT /v1/community/read', () => ({ last_read_seq: 3 })); // the old answer form
    expect(await failure(() => B.engine.markRead(3))).toBe('request_invalid');
    expect(state(B).lastRead).toBe(2);
    hub.answer.set('PUT /v1/community/read', (b) => ({ ...(b as object), last_read_seq: 1, unread: 5 }));
    await B.engine.markRead(4);
    expect(state(B)).toMatchObject({ lastRead: 2, unread: 0 }); // an older answer is left out
  });

  it("reads the loaded rows again when the reader's moderator role changes between two refreshes", async () => {
    const { hub, a, raw } = await withHolder();
    const b = await hub.user();
    const B = connect(hub, b);
    await B.engine.start();
    const pulls = () => hub.calls.filter((call) => call.startsWith('GET /v1/community/messages'));
    const actions = () => state(B).messages.map((m) => m.actions);
    // a grant while nothing is loaded yet: the empty window is read again from the start
    hub.moderators.add(b.id);
    hub.calls.length = 0;
    await B.engine.refresh();
    expect(pulls()).toEqual(['GET /v1/community/messages?after=0&limit=100']);
    await hub.sealed(a, raw, body('Anna', 'x'));
    await hub.sealed(a, raw, body('Anna', 'y'));
    await B.engine.pullNew();
    expect(actions()).toEqual([
      ['remove', 'mute'],
      ['remove', 'mute'],
    ]);
    // a revocation: the loaded rows lose the moderator's actions at the next refresh
    hub.moderators.delete(b.id);
    hub.calls.length = 0;
    await B.engine.refresh();
    expect(pulls()).toEqual(['GET /v1/community/messages?after=0&limit=100']);
    expect(state(B).moderator).toBe(false);
    expect(actions()).toEqual([[], []]);
    // a grant whose reading fails: the role is shown, the rows stay stale and the next refresh reads them again
    hub.moderators.add(b.id);
    hub.failWith('GET /v1/community/messages', new HubError('unavailable', 503));
    hub.calls.length = 0;
    await B.engine.refresh();
    expect(state(B).moderator).toBe(true);
    expect(actions()).toEqual([[], []]);
    expect(pulls()).toEqual(['GET /v1/community/messages?after=0&limit=100']);
    hub.calls.length = 0;
    await B.engine.refresh();
    expect(pulls()).toEqual(['GET /v1/community/messages?after=0&limit=100']);
    expect(actions()).toEqual([
      ['remove', 'mute'],
      ['remove', 'mute'],
    ]);
    // an unchanged role reads nothing again
    hub.calls.length = 0;
    await B.engine.refresh();
    expect(pulls()).toEqual([]);
  });

  it('deletes own messages and lets moderators remove and mute', async () => {
    const { hub, a, A, raw } = await withHolder();
    const b = await hub.user();
    hub.members.set(b.id, { last_read: 0, muted: null });
    const own = await hub.sealed(a, raw, body('Anna', 'x'));
    const other = await hub.sealed(b, raw, body('Bea', 'y'));
    await A.engine.pullNew();
    expect(state(A).unread).toBe(1);
    await A.engine.remove(own.id);
    expect(state(A).messages[0]!.removed).toBe(true);
    expect(await failure(() => A.engine.remove(other.id))).toBe('forbidden');
    hub.moderators.add(a.id);
    await A.engine.remove(other.id);
    expect(hub.rows[1]!.deleted).toBe('moderator');
    expect(state(A).unread).toBe(0); // the hub's count after the removal
    hub.failWith('DELETE /v1/community/messages/x', () => ({ deleted: 'author' })); // the old answer form
    expect(await failure(() => A.engine.remove('x'))).toBe('request_invalid');
    const mutes = async () => (await A.engine.mutes(10)).rows;
    await A.engine.setMuted(b.id, true);
    expect(await mutes()).toEqual([{ user: b.id, mutedAt: T0 }]);
    await A.engine.setMuted(b.id, false);
    expect(await mutes()).toEqual([]);
    expect(hub.calls).toContain(`DELETE /v1/community/mutes/${b.id}`);
    // moderation is the person's (ADR-082): a moderator's agent is not muted, a mute named through an agent binds
    // its user, and an unmute through the user frees both
    const agentOf = async (user: User) => {
      const bot = await hub.user();
      hub.agents.set(bot.id, { user: user.id });
      hub.members.set(bot.id, { last_read: 0, muted: null });
      return bot;
    };
    expect(await failure(async () => A.engine.setMuted((await agentOf(a)).id, true))).toBe('forbidden');
    expect(await failure(() => A.engine.setMuted('nobody', true))).toBe('not_found');
    const bot = await agentOf(b);
    await A.engine.setMuted(bot.id, true);
    expect(await hub.request(b.id, 'GET', '/v1/community', undefined)).toMatchObject({ member: { muted: true } });
    await A.engine.setMuted(b.id, true); // already muted through the agent: no second row
    expect(await mutes()).toEqual([{ user: bot.id, mutedAt: T0 }]);
    await A.engine.setMuted(b.id, false);
    expect(await mutes()).toEqual([]);
    // the person is a member when any of its IDs joined: a mute through the user's ID while only its agent joined is
    // stored and listed on the agent's row; the stored mute of a moderator's person binds nobody and is not listed
    const c = await hub.user();
    const solo = await agentOf(c);
    await A.engine.setMuted(c.id, true);
    expect(await mutes()).toEqual([{ user: solo.id, mutedAt: T0 }]);
    hub.moderators.add(c.id);
    expect(await mutes()).toEqual([]);
    hub.moderators.delete(c.id);
    expect(await mutes()).toEqual([{ user: solo.id, mutedAt: T0 }]);
    // page by page with the hub's number; above the bound of its count the number says "more"
    await A.engine.setMuted(b.id, true);
    const first = await A.engine.mutes(1);
    expect(first).toMatchObject({ total: 2, nextBefore: '1' });
    expect(await A.engine.mutes(1, first.nextBefore)).toMatchObject({ total: 2, nextBefore: null });
    hub.answer.set('GET /v1/community/mutes', (answer) => ({ ...(answer as object), total: 1_001 }));
    expect((await A.engine.mutes(1)).total).toBe(1_001);
    hub.answer.clear();
    await A.engine.setMuted(b.id, false);
    await A.engine.setMuted(c.id, false);
    expect(await mutes()).toEqual([]);
    hub.answer.set('GET /v1/community/mutes', () => ({ mutes: [null, { user: 1 }, { user: 'x', muted_at: 5 }] }));
    expect(await mutes()).toEqual([{ user: 'x', mutedAt: 0 }]);
    hub.answer.set('GET /v1/community/mutes', () => ({ mutes: [{ user: 'y', muted_at: 'bad' }] }));
    expect(await mutes()).toEqual([{ user: 'y', mutedAt: 0 }]);
    hub.answer.set('GET /v1/community/mutes', () => null);
    expect(await failure(() => A.engine.mutes(10))).toBe('request_invalid');
  });
});

describe('display name', () => {
  it('offers the remembered name, the newest own message, the member profile, else nothing', async () => {
    const { hub, a, raw } = await withHolder();
    const reader = connect(hub, hub.signIn(a), false);
    await reader.engine.start();
    expect(reader.engine.defaultName()).toBe('');
    const org = uuid7();
    setActiveOrg(reader.user.store, org);
    expect(reader.engine.defaultName()).toBe('');
    const entry = (displayName: string) => ({
      org,
      scopeId: org,
      scopeSeq: 1,
      receivedAt: null,
      event: null,
      status: 'verified' as const,
      code: null,
      header: { kind: 'member.profile', ref: a.id, author: a.id },
      body: { display_name: displayName },
    });
    putEvents(reader.user.store, org, [entry(' Zoë​ Müller ')]);
    expect(reader.engine.defaultName()).toBe('Zoë Müller');
    putEvents(reader.user.store, org, [entry(`${'x'.repeat(63)} y`)]);
    expect(reader.engine.defaultName()).toBe('x'.repeat(63));
    await hub.sealed(a, raw, body('Anna', 'x'));
    await hub.sealed(a, raw, body('Anja', 'x'));
    await reader.engine.pullNew();
    expect(reader.engine.defaultName()).toBe('Anja');
    reader.engine.rememberName('Bea');

    const A = connect(hub, hub.signIn(a));
    A.engine.rememberName(' Bea ');
    expect(A.engine.defaultName()).toBe('Bea');
    A.engine.rememberName('');
    expect(A.prefs.communityName(a.id)).toBeNull();
  });
});

describe('start, tick and failures', () => {
  it('stops for good on a hub without the community', async () => {
    const hub = new CommunityHub();
    hub.absent = true;
    const a = await hub.user();
    const A = connect(hub, a);
    await A.engine.tick();
    expect(state(A).phase).toBe('absent');
    hub.now += TICK_MS;
    await A.engine.tick();
    frame(A, 'message');
    await settle();
    expect(hub.calls).toEqual(['POST /v1/community/join']);
  });

  it('stops when a route is missing after a wait was armed', async () => {
    const { hub } = await withHolder();
    const b = await hub.user();
    const B = connect(hub, b);
    hub.failWith('GET /v1/community/messages', new HubError('not_found', 404));
    await B.engine.start();
    expect(state(B)).toMatchObject({ phase: 'absent', key: 'waiting' });
    expect(B.timers.pending).toEqual([]);
  });

  it('shows a failed start and starts again on the next tick', async () => {
    const hub = new CommunityHub();
    const a = await hub.user();
    const A = connect(hub, a);
    hub.failWith('POST /v1/community/epochs', new HubError('unavailable', 503));
    const started = A.engine.start();
    const ticked = A.engine.tick();
    await Promise.all([started, ticked]);
    expect(state(A)).toMatchObject({ phase: 'error', code: 'unavailable' });
    await A.engine.tick();
    hub.now += TICK_MS;
    await A.engine.tick();
    expect(state(A)).toMatchObject({ phase: 'ready', key: 'ready' });
    hub.calls.length = 0;
    hub.now += TICK_MS;
    await A.engine.tick();
    expect(hub.calls).toEqual(['GET /v1/community', 'GET /v1/community/requests?limit=10']);
    hub.failWith('GET /v1/community', new HubError('unavailable', 503));
    hub.now += TICK_MS;
    await A.engine.tick();
  });

  it('maps unknown failures and malformed state', async () => {
    const hub = new CommunityHub();
    const a = await hub.user();
    const A = connect(hub, a);
    hub.failWith('POST /v1/community/join', () => {
      throw new Error('boom');
    });
    await A.engine.start();
    expect(state(A)).toMatchObject({ phase: 'error', code: 'unavailable' });
    await A.engine.start();
    expect(state(A)).toMatchObject({ phase: 'ready', key: 'ready' });
    const patched = (patch: object) => (b: unknown) => ({ ...(b as object), ...patch });
    const variants = [
      () => null,
      patched({ member: null }),
      patched({ limits: null }),
      patched({ epoch: { epoch: '1', key_check: 'x' } }),
      patched({ epoch: {} }),
      patched({ wrap: { wrap: 1 } }),
      patched({ wrap: 5 }),
      patched({ request: { id: 1 } }),
      patched({ request: 'x' }),
      // the reader's figures are the hub's and must be there
      patched({ member: { last_read_seq: -1, posted: false } }),
      patched({ member: { last_read_seq: 0 } }),
      patched({ unread: 'x' }),
      patched({ head_seq: 1.5 }),
    ];
    for (const variant of variants) {
      hub.answer.set('GET /v1/community', variant);
      expect(await failure(() => A.engine.refresh())).toBe('request_invalid');
    }
    hub.answer.set('GET /v1/community', patched({ limits: {} }));
    await A.engine.refresh();
    expect(state(A)).toMatchObject({ lastRead: 0, unread: 0, head: 0, textChars: 2000, nameChars: 64 });
    expect(codeOf(new CryptoError('decrypt_failed'))).toBe('decrypt_failed');
  });

  it('writes nothing after a sign-out', async () => {
    const hub = new CommunityHub();
    const a = await hub.user();
    const A = connect(hub, a);
    hub.answer.set('GET /v1/community', (b) => {
      a.store.reset();
      return b;
    });
    await A.engine.start();
    expect(state(A).phase).toBe('idle');
    expect(communityOf(a.store)).toBeNull();

    const b = await hub.user();
    hub.answer.clear();
    const B = connect(hub, b);
    hub.answer.set('GET /v1/community/messages', () => {
      b.store.reset();
      throw new HubError('unavailable', 503);
    });
    await B.engine.start();
    expect(state(B).phase).toBe('idle');
    hub.answer.clear();
    const row = hub.insert(b.id, null);
    await B.engine.pullNew();
    await B.engine.markRead(5);
    await B.engine.remove(row.id);
    await B.engine.loadOlder();
    expect(state(B)).toMatchObject({ phase: 'idle', lastRead: 0 });
    frame(B, 'message');
    B.timers.advance(POLL_MS);
    await settle();
    // a refusal that arrives after a sign-out writes nothing either
    const { hub: other, a: c, A: C } = await withHolder();
    other.failWith('POST /v1/community/messages', () => {
      c.store.reset();
      throw new HubError('community_muted', 403);
    });
    expect(await failure(() => C.engine.post('Anna', 'x'))).toBe('community_muted');
    expect(state(C)).toMatchObject({ phase: 'idle', muted: false });
    // the page of a visit that arrives after a sign-out writes nothing
    const { hub: third, a: d, A: D } = await withHolder();
    third.insert(d.id, null);
    third.answer.set('GET /v1/community/messages', (result) => {
      d.store.reset();
      return result;
    });
    await D.engine.readLatest();
    expect(state(D)).toMatchObject({ phase: 'idle', messages: [], loaded: false });
  });

  it('stops serving and polling after a sign-out', async () => {
    const { hub, b, B } = await withRequester();
    b.store.reset();
    hub.calls.length = 0;
    B.timers.advance(POLL_MS);
    await settle();
    expect(hub.calls).toEqual([]);
  });
});

describe('the client of a store', () => {
  it('is one per sign-in', async () => {
    const hub = new CommunityHub();
    const a = await hub.user();
    expect(communityOf(a.store)).toBeNull();
    const first = community({ store: a.store, client: a.client });
    expect(communityOf(a.store)).toBe(first);
    expect(community({ store: a.store, client: a.client })).toBe(first);
    a.store.reset();
    expect(communityOf(a.store)).toBeNull();
    expect(community({ store: a.store, client: a.client })).not.toBe(first);
  });
});
