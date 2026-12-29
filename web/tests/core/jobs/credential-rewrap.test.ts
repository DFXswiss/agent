// U-WEB-sync (WEB-10): job 5 of 06-web.md section 11 – the rotation planning from the verified logs (losses of
// eligibility by unassignment, removal, ungrant, platform decertification and the user's own removal from an org; the
// start of the current CK epoch with the clock-skew margin; unknown or future starts fail closed; losses handled once
// per sign-in) and the CK rotation itself (wraps for every reader now, records re-encrypted by the user, records of a
// device that lost eligibility deleted, unreadable records block the rotation, version conflicts retried once, one
// acting queue and one rotation at a time, nothing after a sign-out).
import { describe, expect, it } from 'vitest';
import { parseJson } from '../../../src/core/encoding/json';
import { formatTime } from '../../../src/core/encoding/time';
import { openCredential } from '../../../src/core/crypto/credential';
import { CERT_VERSION_REPLACING, signCert } from '../../../src/core/crypto/agent';
import { Secret } from '../../../src/core/crypto/secret';
import { signWrap, wrapKey } from '../../../src/core/crypto/wrap';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { currentKey, listOwnKeys, ownKeys, putCredential, sealingKey } from '../../../src/core/credentials/records';
import { credentialKey, formerAgentKey, selfWrapperKey } from '../../../src/core/github/connection';
import { ownCredentialKey } from '../../../src/core/jobs/catch-up';
import { ed25519KeyPair } from '../../../src/core/crypto/keys';
import { unwrapKey, verifyWrap } from '../../../src/core/crypto/wrap';
import { backgroundJobs, type JobContext } from '../../../src/core/jobs';
import {
  credentialLosses,
  handledFor,
  holderLosses,
  KEPT_LOSSES,
  rememberHandled,
  type Loss,
  ownAgentKey,
  removalLosses,
  rewrap,
  rotateCredentialKey,
  rotationOwed,
  SKEW_MS,
} from '../../../src/core/credentials/rotation';
import { exclusive, job, verifiedLogs } from '../../../src/core/jobs/credential-rewrap';
import { buildPlatformEntries, entryHash } from '../../../src/core/log/entries';
import { verifyPlatformLog } from '../../../src/core/log/platform';
import { HubError } from '../../../src/core/net/signedFetch';
import { Prefs } from '../../../src/core/account/prefs';
import { createStore } from '../../../src/core/store';
import { setProfile, setSession } from '../../../src/core/store/slices/me';
import { blockOrg, ensureOrg, setLog, setPlatform } from '../../../src/core/store/slices/orgs';
import { actor, type Actor, idOf, seed as seedOf, T0, World } from '../log/world';
import { ITEM as VAULT_ITEM, VaultHub } from '../vault/vault-hub';
import { LATER_FIELDS, MAILBOX_FORMS } from '../credentials/mailbox-forms';
import {
  API_KEY,
  credWorld,
  type CredWorld,
  LOGIN_TOKEN,
  MAILBOX,
  seed,
  selfWrap,
  SUBSCRIPTION,
} from '../credentials/world';

/** The epoch start of the world's CK_1 self-wrap (`credWorld`). */
const START = Date.parse('2026-11-21T11:00:00.000Z');
const AFTER = '2026-11-21T12:30:00.000Z';
const BEFORE = '2026-11-21T10:00:00.000Z';
/** The second agent program's API key and subscription login (contracts/credentials/openai_*.json). */
const PROGRAM_KEY = { key: 'test-program-key-not-real-0201' };
const PROGRAM_LOGIN = { token: 'test-program-login-not-real-0202', expires_at: '2026-12-31T12:00:00.000Z' };

async function unassign(t: CredWorld, ts = AFTER, device = t.device.id) {
  await t.world.batch(t.me, [{ type: 'device_unassign', device, wg: t.wg }], { ts });
  setLog(t.store, t.org, t.world.log!);
}

function jobContext(t: CredWorld): JobContext {
  return {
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

const run = (t: CredWorld, generation = t.store.generation, org = t.org) => ({
  org,
  trigger: 'log' as const,
  generation,
});

async function decertify(t: CredWorld, device: string, ts: string) {
  const root = await ed25519KeyPair(await seedOf('platform root'));
  const last = t.platform.entries.at(-1)!;
  const head = { seq: t.platform.entries.length - 1, hash: await entryHash(last) };
  const more = await buildPlatformEntries(head, root.privateKey, [{ type: 'device_decertify', device }], ts);
  const log = await verifyPlatformLog([...t.platform.entries, ...more], t.platform.root);
  setPlatform(t.store, log);
  return log;
}

async function assignPlatform(t: CredWorld) {
  const [dev1] = t.devices;
  await t.world.batch(
    t.me,
    [{ type: 'device_assign', device: dev1!.id, wg: t.wg, platform_seq: t.platform.seqs.get(dev1!.id)! }],
    { ts: BEFORE },
  );
  setLog(t.store, t.org, t.world.log!);
  return dev1!;
}

/** A second org of `founder` (`World.create` always takes the same IDs). */
async function secondOrg(founder: CredWorld['me']): Promise<World> {
  const world = new World(await idOf('second org'), await idOf('second default wg'));
  world.add(founder);
  await world.batch(founder, [
    {
      type: 'genesis',
      subject: founder.id,
      pub: founder.identity.public(),
      default_wg: world.defaultWg,
      private: false,
    },
  ]);
  return world;
}

const loss = (at: number, key = `k${at}`): Loss => ({ at, key });

/** A `localStorage` stand-in. */
const memoryStorage = () => {
  const items = new Map<string, string>();
  return {
    getItem: (key: string) => items.get(key) ?? null,
    setItem: (key: string, value: string) => void items.set(key, value),
    removeItem: (key: string) => void items.delete(key),
  };
};

describe('credentialLosses', () => {
  it('finds devices that lost eligibility and when', async () => {
    const t = await credWorld();
    expect(credentialLosses(verifiedLogs(t.store), t.store.getState().orgs.platform, t.me.id).size).toBe(0);
    await unassign(t);
    const losses = credentialLosses(verifiedLogs(t.store), t.store.getState().orgs.platform, t.me.id);
    expect([...losses]).toEqual([[t.device.id, { at: Date.parse(AFTER), key: `${t.device.id} ${Date.parse(AFTER)}` }]]);
  });

  it('forgets a device that is a reader again and keeps the newest loss', async () => {
    const t = await credWorld();
    await unassign(t, BEFORE);
    await t.world.batch(t.me, [{ type: 'device_assign', device: t.device.id, wg: t.wg }], { ts: BEFORE });
    setLog(t.store, t.org, t.world.log!);
    expect(credentialLosses(verifiedLogs(t.store), null, t.me.id).size).toBe(0);
    await unassign(t, AFTER);
    expect(credentialLosses(verifiedLogs(t.store), null, t.me.id).get(t.device.id)!.at).toBe(Date.parse(AFTER));
  });

  it('counts a decertified platform device from its decertification', async () => {
    const t = await credWorld();
    const dev1 = await assignPlatform(t);
    expect(credentialLosses(verifiedLogs(t.store), t.store.getState().orgs.platform, t.me.id).size).toBe(0);
    const log = await decertify(t, dev1.id, AFTER);
    expect(credentialLosses(verifiedLogs(t.store), log, t.me.id).get(dev1.id)!.at).toBe(Date.parse(AFTER));
    // an excluded device without a decertification entry (impossible with a verified platform log) is no loss
    const fake = { ...log, entries: [], state: log.state } as unknown as typeof log;
    expect(credentialLosses(verifiedLogs(t.store), fake, t.me.id).size).toBe(0);
  });

  it('leaves blocked orgs out and orders the logs by org', async () => {
    const t = await credWorld();
    const other = await secondOrg(t.me);
    ensureOrg(t.store, other.org);
    setLog(t.store, other.org, other.log!);
    expect(verifiedLogs(t.store).map((log) => log.state.org)).toEqual([t.org, other.org].sort());
    blockOrg(t.store, t.org, { code: 'log_fork', evidence: {} } as never);
    expect(verifiedLogs(t.store).map((log) => log.state.org)).toEqual([other.org]);
  });
});

describe('removalLosses', () => {
  it('counts the devices of an org the user no longer belongs to, unless another org keeps them', async () => {
    const t = await credWorld();
    const logs = verifiedLogs(t.store);
    expect(removalLosses(logs, new Set([t.org]), t.me.id, 5).size).toBe(0);
    expect([...removalLosses(logs, new Set(), t.me.id, 5)]).toEqual([
      [t.device.id, { at: 5, key: `${t.device.id} left ${t.org}` }],
    ]);
    const other = await secondOrg(t.me);
    await other.admitDevice(t.me, t.device, [other.defaultWg]);
    expect(other.org).not.toBe(t.org);
    expect(removalLosses([...logs, other.log!], new Set([other.org]), t.me.id, 5).size).toBe(0);
  });
});

describe('holderLosses', () => {
  const holders = (epoch: number, ...devices: string[]) => ({ epoch, devices });
  const member = (org: string, seq?: number) => ({ org_id: org, ...(seq === undefined ? {} : { log_head: { seq } }) });

  it('counts the holders of the current CK that no verified log of a member org entitles', async () => {
    const t = await credWorld();
    const gone = await actor('device of a left org');
    const losses = holderLosses(
      t.store.getState().orgs,
      [member(t.org)],
      holders(1, t.device.id, gone.id, t.me.id),
      t.me.id,
      9,
    );
    expect([...losses]).toEqual([[gone.id, { at: 9, key: `${gone.id} holds` }]]);
    expect(holderLosses(t.store.getState().orgs, [member(t.org)], null, t.me.id, 9).size).toBe(0);
    const u = await credWorld({ noPlatform: true });
    expect([
      ...holderLosses(u.store.getState().orgs, [member(u.org)], holders(1, u.device.id, gone.id), u.me.id, 9).keys(),
    ]).toEqual([gone.id]);
  });

  it('waits while an org the hub lists is not verified yet or its log is behind the hub', async () => {
    const t = await credWorld();
    const gone = await actor('device of a left org');
    const head = verifiedLogs(t.store)[0]!.head.seq;
    const current = holders(1, gone.id);
    expect(holderLosses(t.store.getState().orgs, [member(t.org, head)], current, t.me.id, 9).size).toBe(1);
    expect(holderLosses(t.store.getState().orgs, [member(t.org, head + 1)], current, t.me.id, 9).size).toBe(0);
    expect(holderLosses(t.store.getState().orgs, [member(t.org), member('not-loaded')], current, t.me.id, 9).size).toBe(
      0,
    );
    ensureOrg(t.store, 'loading');
    expect(holderLosses(t.store.getState().orgs, [member(t.org), member('loading')], current, t.me.id, 9).size).toBe(0);
    // a blocked org entitles nobody (fail closed): its devices count as lost
    blockOrg(t.store, 'loading', { code: 'log_fork', evidence: {} } as never);
    expect(holderLosses(t.store.getState().orgs, [member(t.org), member('loading')], current, t.me.id, 9).size).toBe(1);
    blockOrg(t.store, t.org, { code: 'log_fork', evidence: {} } as never);
    expect([
      ...holderLosses(t.store.getState().orgs, [member(t.org)], holders(1, t.device.id), t.me.id, 9).keys(),
    ]).toEqual([t.device.id]);
  });

  it('leaves out a decertified platform device as a reader', async () => {
    const t = await credWorld();
    const dev1 = await assignPlatform(t);
    expect(holderLosses(t.store.getState().orgs, [member(t.org)], holders(1, dev1.id), t.me.id, 9).size).toBe(0);
    await decertify(t, dev1.id, AFTER);
    expect([...holderLosses(t.store.getState().orgs, [member(t.org)], holders(1, dev1.id), t.me.id, 9).keys()]).toEqual(
      [dev1.id],
    );
  });
});

describe('rotationOwed', () => {
  it('owes a rotation for a pending loss not clearly older than the epoch start; unknown starts fail closed', () => {
    const now = START + 3600_000;
    expect(rotationOwed(new Map(), START, now)).toBe(false);
    expect(rotationOwed(new Map([['d', loss(START + 1)]]), START, now)).toBe(true);
    // a signer's clock behind the hub's by up to SKEW_MS still owes the rotation
    expect(rotationOwed(new Map([['d', loss(START - SKEW_MS)]]), START, now)).toBe(true);
    expect(rotationOwed(new Map([['d', loss(START - SKEW_MS - 1)]]), START, now)).toBe(false);
    expect(rotationOwed(new Map([['d', loss(START - SKEW_MS - 1)]]), null, now)).toBe(true);
    expect(rotationOwed(new Map([['d', loss(0)]]), now + SKEW_MS + 1, now)).toBe(true);
    expect(rotationOwed(new Map([['d', loss(START + 1, 'x')]]), START, now, new Set(['x']))).toBe(false);
  });
});

describe('rotateCredentialKey', () => {
  it('re-signs the records of an agent of the user, also of one that was removed (ADR-082 section 9.5)', async () => {
    const t = await credWorld();
    const bot = await actor('cred bot');
    const pub = bot.identity.public();
    const certified = { agent: bot.id, pub, user: t.me.id, gen: 1 };
    const cert = await signCert(t.me.identity.sig.privateKey, certified, CERT_VERSION_REPLACING);
    t.world.add(bot);
    await t.world.batch(t.me, [{ type: 'agent_add', subject: bot.id, user: t.me.id, pub, gen: 1, cert }]);
    await seed(t, 'anthropic_api_key', API_KEY, { author: bot });
    await t.world.batch(t.me, [{ type: 'remove', subject: bot.id }], { ts: AFTER });
    setLog(t.store, t.org, t.world.log!);
    expect(await rotateCredentialKey(t.context)).toEqual({ status: 'rotated', epoch: 2, records: 1, dropped: 0 });
    const record = t.hub.rotations[0]!.records[0]!;
    expect((record.header as { author: string }).author).toBe(t.me.id);
    const states = [t.world.state];
    expect(ownAgentKey(states, t.me.id, bot.id)).toEqual(bot.identity.sigPublic());
    expect(ownAgentKey(states, (await actor('someone')).id, bot.id)).toBeNull();
    expect(ownAgentKey(states, t.me.id, t.device.id)).toBeNull();
    expect(ownAgentKey(states, t.me.id, 'unknown')).toBeNull();
  });

  it('does nothing without a user, logs, losses or own key, or for a loss clearly older than the epoch', async () => {
    const bare = await credWorld();
    expect(await rotateCredentialKey({ ...bare.context, store: createStore() })).toBeNull();
    const t = await credWorld();
    expect(await rotateCredentialKey(t.context)).toBeNull();
    expect(t.client.of('GET /v1/wraps')).toHaveLength(0);
    await unassign(t, BEFORE);
    expect(await rotateCredentialKey(t.context)).toBeNull();
    t.client.on('GET /v1/wraps', () => ({ wraps: [] }));
    expect(await rotateCredentialKey(t.context)).toBeNull();
    blockOrg(t.store, t.org, { code: 'log_fork', evidence: {} } as never);
    expect(await rotateCredentialKey(t.context)).toBeNull();
    expect(t.client.of('POST /v1/me/credentials/rotate')).toHaveLength(0);
  });

  it('rotates for a loss signed by a clock behind the hub (within the margin)', async () => {
    const t = await credWorld();
    await unassign(t, formatTime(START - 120_000));
    expect(await rotateCredentialKey(t.context)).toMatchObject({ status: 'rotated', epoch: 2 });
  });

  it('fails closed without or with a future epoch start, once per sign-in', async () => {
    const t = await credWorld();
    await unassign(t, BEFORE);
    t.hub.wraps[0] = { ...t.hub.wraps[0], created_at: undefined };
    const handled = new Set<string>();
    expect(await rotateCredentialKey(t.context, handled)).toMatchObject({ status: 'rotated', epoch: 2 });
    // the hub keeps hiding the start: the handled loss is not rotated again in this sign-in
    t.hub.wraps.forEach((wrap, index) => (t.hub.wraps[index] = { ...wrap, created_at: undefined }));
    expect(await rotateCredentialKey(t.context, handled)).toBeNull();
    const u = await credWorld();
    await unassign(u, BEFORE);
    u.hub.wraps[0] = { ...u.hub.wraps[0], created_at: '2027-01-01T00:00:00.000Z' };
    expect(await rotateCredentialKey(u.context)).toMatchObject({ status: 'rotated' });
  });

  it('wraps for every reader now, re-encrypts the records and deletes those of the device that left', async () => {
    const t = await credWorld();
    const stay = await actor('staying-device');
    await t.world.admitDevice(t.me, stay, [t.wg]);
    await seed(t, 'anthropic_api_key', API_KEY);
    await seed(t, 'claude_subscription', SUBSCRIPTION, { author: stay, version: 3 });
    // the second agent program's records are re-sealed under the new CK like the first program's (owner decision
    // of 2026-12-14)
    for (const kind of ['openai_api_key', 'openai_subscription']) {
      t.client.on(`GET /v1/me/credentials/${kind}`, () => ({ record: t.hub.records.get(kind)!.record }));
    }
    await seed(t, 'openai_api_key', PROGRAM_KEY);
    await seed(t, 'openai_subscription', PROGRAM_LOGIN, { author: stay, version: 2 });
    await seed(t, 'mailbox', MAILBOX, { author: t.device, ts: BEFORE });
    await unassign(t);
    t.clock.now = T0 + 3600_000;
    const handled = new Set<string>();
    expect(await rotateCredentialKey(t.context, handled)).toEqual({
      status: 'rotated',
      epoch: 2,
      records: 4,
      dropped: 1,
    });
    expect(handled.has(`${t.device.id} ${Date.parse(AFTER)}`)).toBe(true);
    expect(t.client.of('DELETE /v1/me/credentials/mailbox')).toHaveLength(1);
    const [rotation] = t.hub.rotations;
    expect(rotation!.wraps.map((wrap) => wrap.recipient_id).sort()).toEqual([t.me.id, stay.id].sort());
    const mine = rotation!.wraps.find((wrap) => wrap.recipient_id === t.me.id)!;
    const slot = { scope: 'cred', scope_id: t.me.id, epoch: 2, recipient: t.me.id };
    await verifyWrap(t.me.identity.sigPublic(), slot, mine.wrap as string, mine.sig);
    const key = await unwrapKey(t.me.identity.kem, slot, mine.wrap as string);
    const byKind = Object.fromEntries(rotation!.records.map((record) => [record.header.kind, record]));
    expect(byKind.claude_subscription!.header).toMatchObject({
      version: 4,
      epoch: 2,
      author: t.me.id,
      ts: formatTime(T0 + 3600_000),
    });
    expect(parseJson(await openCredential(key, byKind.anthropic_api_key, t.me.identity.sigPublic()))).toEqual(API_KEY);
    expect(byKind.openai_subscription!.header).toMatchObject({ version: 3, epoch: 2, author: t.me.id });
    const sigPublic = t.me.identity.sigPublic();
    expect(parseJson(await openCredential(key, byKind.openai_api_key, sigPublic))).toEqual(PROGRAM_KEY);
    expect(parseJson(await openCredential(key, byKind.openai_subscription, sigPublic))).toEqual(PROGRAM_LOGIN);
    for (const secret of [API_KEY.key, SUBSCRIPTION.token, PROGRAM_KEY.key, PROGRAM_LOGIN.token]) {
      expect(JSON.stringify(rotation)).not.toContain(secret);
    }
    // the next run finds the epoch newer than the loss
    expect(await rotateCredentialKey(t.context)).toBeNull();
  });

  it('re-seals the further GitHub identities right after the rotation, and rotates even when that fails', async () => {
    const t = await credWorld();
    await seed(t, 'anthropic_api_key', API_KEY);
    await unassign(t);
    t.clock.now = T0 + 3600_000;
    // without the identity list (an older hub) the rotation stands; the job github-rewrap repeats the re-sealing
    expect(await rotateCredentialKey(t.context)).toMatchObject({ status: 'rotated', epoch: 2 });
    expect(t.client.of('GET /v1/me/github-identities')).toHaveLength(1);
    const again = await credWorld();
    await seed(again, 'anthropic_api_key', API_KEY);
    await unassign(again);
    again.clock.now = T0 + 3600_000;
    again.client.on('GET /v1/me/github-identities', () => ({ identities: [], defaults: [] }));
    expect(await rotateCredentialKey(again.context)).toMatchObject({ status: 'rotated', epoch: 2 });
    expect(again.client.of('GET /v1/me/github-identities')).toHaveLength(1);
  });

  it('re-seals the personal vault items under the new CK right after the rotation (ADR-904 S1e)', async () => {
    const t = await credWorld();
    const hub = new VaultHub(t);
    await seed(t, 'anthropic_api_key', API_KEY);
    await hub.add(VAULT_ITEM);
    await unassign(t);
    t.clock.now = T0 + 3600_000;
    expect(await rotateCredentialKey(t.context)).toMatchObject({ status: 'rotated', epoch: 2 });
    const row = hub.rows.get(VAULT_ITEM)!;
    expect(row).toMatchObject({ version: 2, epoch: 2 });
    expect((row.record as { header: { author: string } }).header.author).toBe(t.me.id);
    // a vault the hub cannot list leaves the rotation standing; the job vault-reseal repeats the re-sealing
    const again = await credWorld();
    new VaultHub(again).failList = new HubError('unavailable', 503);
    await seed(again, 'anthropic_api_key', API_KEY);
    await unassign(again);
    again.clock.now = T0 + 3600_000;
    expect(await rotateCredentialKey(again.context)).toMatchObject({ status: 'rotated', epoch: 2 });
  });

  it('signs a subscription no earlier than the version it replaces, every other record at the own time', async () => {
    const t = await credWorld();
    const kind = 'openai_subscription';
    t.client.on(`GET /v1/me/credentials/${kind}`, () => ({ record: t.hub.records.get(kind)!.record }));
    await unassign(t);
    t.clock.now = T0 + 3600_000;
    // signed by a clock that ran ahead
    const later = { ts: formatTime(t.clock.now + 3600_000) };
    await seed(t, kind, PROGRAM_LOGIN, later);
    await seed(t, 'claude_subscription', SUBSCRIPTION, later);
    await seed(t, 'mailbox', MAILBOX, later);
    expect(await rotateCredentialKey(t.context)).toMatchObject({ status: 'rotated', records: 3 });
    const signed = t.hub.rotations[0]!.records.map(({ header }) => [header.kind, header.ts]);
    expect(Object.fromEntries(signed)).toEqual({
      [kind]: later.ts,
      claude_subscription: later.ts,
      mailbox: formatTime(t.clock.now),
    });
  });

  it('re-encrypts a login token of the agent tool unchanged, with its expiry (ADR-056 section 7)', async () => {
    const t = await credWorld();
    await seed(t, 'claude_subscription', LOGIN_TOKEN);
    await unassign(t);
    t.clock.now = T0 + 3600_000;
    expect(await rotateCredentialKey(t.context)).toMatchObject({ status: 'rotated', epoch: 2, records: 1 });
    const [rotation] = t.hub.rotations;
    const mine = rotation!.wraps.find((wrap) => wrap.recipient_id === t.me.id)!;
    const slot = { scope: 'cred', scope_id: t.me.id, epoch: 2, recipient: t.me.id };
    const key = await unwrapKey(t.me.identity.kem, slot, mine.wrap as string);
    const [record] = rotation!.records;
    expect(parseJson(await openCredential(key, record!, t.me.identity.sigPublic()))).toEqual(LOGIN_TOKEN);
  });

  it.each([
    ['claude_subscription', SUBSCRIPTION],
    ['openai_subscription', PROGRAM_LOGIN],
  ] as const)('re-encrypts what a %s holds beside its contract unchanged', async (kind, login) => {
    const wide = [...MAILBOX_FORMS.map(({ mailbox }) => ({ mailbox })), ...LATER_FIELDS.map((one) => one.extra)];
    for (const extra of wide) {
      const t = await credWorld();
      t.client.on(`GET /v1/me/credentials/${kind}`, () => ({ record: t.hub.records.get(kind)!.record }));
      await seed(t, kind, { ...login, ...extra });
      await unassign(t);
      t.clock.now = T0 + 3600_000;
      expect(await rotateCredentialKey(t.context)).toMatchObject({ status: 'rotated', records: 1 });
      const [rotation] = t.hub.rotations;
      const mine = rotation!.wraps.find((wrap) => wrap.recipient_id === t.me.id)!;
      const slot = { scope: 'cred', scope_id: t.me.id, epoch: 2, recipient: t.me.id };
      const key = await unwrapKey(t.me.identity.kem, slot, mine.wrap as string);
      const opened = await openCredential(key, rotation!.records[0]!, t.me.identity.sigPublic());
      expect(parseJson(opened)).toEqual({ ...login, ...extra });
    }
  });

  it.each([
    ['claude_subscription', SUBSCRIPTION],
    ['openai_subscription', PROGRAM_LOGIN],
  ])('never writes over a login stored again meanwhile, and rotates at an older hub (%s)', async (kind, login) => {
    const served = async () => {
      const world = await credWorld();
      world.client.on(`GET /v1/me/credentials/${kind}`, () => ({ record: world.hub.records.get(kind)!.record }));
      return world;
    };
    const t = await served();
    const first = await seed(t, kind, login);
    await unassign(t);
    const next = { ...login, token: 'test-program-login-not-real-0203' };
    let again: unknown = null;
    t.client.on('POST /v1/me/credentials/rotate', async (body) => {
      // deleted and stored again since it was read: the same ID and the same version, another login
      again ??= await seed(t, kind, next);
      const { replaced } = body as { replaced: { sig: string }[] };
      if (replaced[0]!.sig !== t.hub.records.get(kind)!.record.sig) throw new HubError('version_conflict', 409);
      return t.hub.rotate(body as never);
    });
    await expect(rotateCredentialKey(t.context)).rejects.toMatchObject({ code: 'version_conflict' });
    expect(t.hub.records.get(kind)!.record).toBe(again);
    expect(await rotateCredentialKey(t.context)).toMatchObject({ status: 'rotated', records: 1 });
    const sent = t.client.of('POST /v1/me/credentials/rotate').map((call) => call.body as { replaced?: unknown });
    expect(sent.map((body) => body.replaced)).toEqual([
      [{ id: (first.header as { id: string }).id, sig: first.sig }],
      [{ id: (first.header as { id: string }).id, sig: (again as unknown as { sig: string }).sig }],
    ]);
    const u = await served();
    await seed(u, kind, login);
    await unassign(u);
    u.client.on('POST /v1/me/credentials/rotate', (body) => {
      if ('replaced' in (body as object)) throw new HubError('request_invalid', 400, { pointers: [''] });
      return u.hub.rotate(body as never);
    });
    expect(await rotateCredentialKey(u.context)).toMatchObject({ status: 'rotated', records: 1 });
    expect(u.client.of('POST /v1/me/credentials/rotate')).toHaveLength(2);
  });

  it('is blocked by a record it cannot open: nothing is deleted or rotated, the notice comes once', async () => {
    const t = await credWorld();
    await seed(t, 'anthropic_api_key', { key: 'a', extra: 1 });
    await seed(t, 'mailbox', MAILBOX, { author: t.device, ts: BEFORE });
    const stranger = await actor('stranger');
    await seed(t, 'github', { token: 'x' }, { author: stranger });
    t.hub.records.set('claude_subscription', { ...t.hub.records.get('github')!, record: 'junk' as never });
    await unassign(t);
    const handled = new Set<string>();
    expect(await rotateCredentialKey(t.context, handled)).toEqual({
      status: 'blocked',
      kinds: ['github', 'anthropic_api_key', 'claude_subscription'],
    });
    expect(await rotateCredentialKey(t.context, handled)).toBeNull();
    expect(t.client.of('DELETE /v1/me/credentials/mailbox')).toHaveLength(0);
    expect(t.client.of('POST /v1/me/credentials/rotate')).toHaveLength(0);
  });

  it('rotates after the user was removed from an org (the hub no longer lists it), for the user alone', async () => {
    const t = await credWorld();
    await seed(t, 'anthropic_api_key', API_KEY);
    t.client.on('GET /v1/me', () => ({ orgs: [] }));
    expect(await rotateCredentialKey(t.context)).toMatchObject({ status: 'rotated', records: 1 });
    expect(t.hub.rotations[0]!.wraps.map((wrap) => wrap.recipient_id)).toEqual([t.me.id]);
    const u = await credWorld();
    u.client.on('GET /v1/me', () => null);
    expect(await rotateCredentialKey(u.context)).toMatchObject({ status: 'rotated' });
    const v = await credWorld();
    v.client.on('GET /v1/me', () => ({ orgs: ['x', { org_id: 3 }] }));
    expect(await rotateCredentialKey(v.context)).toMatchObject({ status: 'rotated' });
  });

  it('rotates when a device of an org the user left holds the CK although no browser held that log', async () => {
    // the user is in two orgs, this browser holds only the first; the user is removed from the second
    const t = await credWorld();
    await seed(t, 'anthropic_api_key', API_KEY);
    const second = await secondOrg(t.me);
    const other = await actor('device of the second org');
    await second.admitDevice(t.me, other, [second.defaultWg]);
    let holders = [t.device.id, other.id];
    t.client.on('GET /v1/me', () => ({
      user_id: t.me.id,
      orgs: [{ org_id: t.org }],
      cred_holders: { epoch: t.hub.epoch, devices: holders },
    }));
    const handled = new Set<string>();
    expect(await rotateCredentialKey(t.context, handled)).toEqual({
      status: 'rotated',
      epoch: 2,
      records: 1,
      dropped: 0,
    });
    const recipients = t.hub.rotations[0]!.wraps.map((wrap) => wrap.recipient_id).sort();
    expect(recipients).toEqual([t.me.id, t.device.id].sort());
    expect(recipients).not.toContain(other.id);
    // the hub now names the holders of CK_2: nothing is owed any more
    holders = [t.device.id];
    expect(await rotateCredentialKey(t.context, handled)).toBeNull();
    expect(t.hub.rotations).toHaveLength(1);
  });

  it('deletes a record written by a holder of the left org instead of blocking, and waits for unverified orgs', async () => {
    const t = await credWorld();
    const second = await secondOrg(t.me);
    const other = await actor('device of the second org');
    await second.admitDevice(t.me, other, [second.defaultWg]);
    await seed(t, 'github', { token: 'x' }, { author: other });
    const me = (orgs: unknown[]) => () => ({
      user_id: t.me.id,
      orgs,
      cred_holders: { epoch: t.hub.epoch, devices: [t.device.id, other.id] },
    });
    // a fresh sign-in: the second org is still listed and not verified yet – nothing happens
    t.client.on('GET /v1/me', me([{ org_id: t.org }, { org_id: second.org }]));
    expect(await rotateCredentialKey(t.context)).toBeNull();
    // the log of the first org is behind the hub's head – nothing happens either
    const head = verifiedLogs(t.store)[0]!.head.seq;
    t.client.on('GET /v1/me', me([{ org_id: t.org, log_head: { seq: head + 1 } }]));
    expect(await rotateCredentialKey(t.context)).toBeNull();
    expect(t.client.of('POST /v1/me/credentials/rotate')).toHaveLength(0);
    t.client.on('GET /v1/me', me([{ org_id: t.org, log_head: { seq: head } }]));
    expect(await rotateCredentialKey(t.context)).toEqual({ status: 'rotated', epoch: 2, records: 0, dropped: 1 });
    expect(t.client.of('DELETE /v1/me/credentials/github')).toHaveLength(1);
  });

  it('rotates once per holder and sign-in, also when another view wraps the next CK for it again', async () => {
    const t = await credWorld();
    const gone = await actor('device of a blocked org');
    t.client.on('GET /v1/me', () => ({
      user_id: t.me.id,
      orgs: [{ org_id: t.org }],
      cred_holders: { epoch: t.hub.epoch, devices: [t.device.id, gone.id] },
    }));
    const handled = new Set<string>();
    expect(await rotateCredentialKey(t.context, handled)).toMatchObject({ status: 'rotated', epoch: 2 });
    expect(await rotateCredentialKey(t.context, handled)).toBeNull();
    expect(t.hub.rotations).toHaveLength(1);
  });

  it('counts only the log losses when the hub names holders of another epoch, even lagging after a rotation', async () => {
    const t = await credWorld();
    const gone = await actor('gone');
    await unassign(t);
    t.clock.now = T0 + 3600_000;
    let epoch = 5;
    t.client.on('GET /v1/me', () => ({
      user_id: t.me.id,
      orgs: [{ org_id: t.org }],
      cred_holders: { epoch, devices: [gone.id] },
    }));
    const handled = new Set<string>();
    expect(await rotateCredentialKey(t.context, handled)).toMatchObject({ status: 'rotated', epoch: 2 });
    expect(handled.has(`${gone.id} holds`)).toBe(false);
    // the hub still lists the holders of CK_1 after the rotation: a new sign-in does not rotate for them
    epoch = 1;
    expect(await rotateCredentialKey(t.context, new Set())).toBeNull();
    expect(t.hub.rotations).toHaveLength(1);
  });

  it('ignores holders of another epoch than the newest own CK and malformed holder lists', async () => {
    for (const cred_holders of [
      { epoch: 2, devices: ['gone'] },
      { epoch: '1', devices: ['gone'] },
      { epoch: 1, devices: 'gone' },
      { epoch: 1, devices: [3] },
      'gone',
    ]) {
      const t = await credWorld();
      t.client.on('GET /v1/me', () => ({ user_id: t.me.id, orgs: [{ org_id: t.org }], cred_holders }));
      expect(await rotateCredentialKey(t.context)).toBeNull();
    }
  });

  it('excludes a decertified platform device from the new epoch', async () => {
    const t = await credWorld();
    const dev1 = await assignPlatform(t);
    await decertify(t, dev1.id, AFTER);
    expect(await rotateCredentialKey(t.context)).toEqual({ status: 'rotated', epoch: 2, records: 0, dropped: 0 });
    const recipients = t.hub.rotations[0]!.wraps.map((wrap) => wrap.recipient_id).sort();
    expect(recipients).toEqual([t.me.id, t.device.id].sort());
  });

  it('works without a platform log and skips a record deleted in between', async () => {
    const t = await credWorld({ noPlatform: true });
    await seed(t, 'mailbox', MAILBOX);
    t.client.on('GET /v1/me/credentials/mailbox', () => {
      t.hub.records.delete('mailbox');
      throw new HubError('not_found', 404);
    });
    await unassign(t);
    expect(await rotateCredentialKey(t.context)).toEqual({ status: 'rotated', epoch: 2, records: 0, dropped: 0 });
    expect(t.hub.rotations[0]!.wraps.map((wrap) => wrap.recipient_id)).toEqual([t.me.id]);
  });

  it('stops before writing after a sign-out', async () => {
    const t = await credWorld();
    await seed(t, 'mailbox', MAILBOX, { author: t.device, ts: BEFORE });
    await unassign(t);
    expect(await rotateCredentialKey(t.context, new Set(), () => false)).toBeNull();
    let calls = 0;
    expect(await rotateCredentialKey(t.context, new Set(), () => calls++ === 0)).toBeNull();
    expect(t.client.of('POST /v1/me/credentials/rotate')).toHaveLength(0);
  });
});

describe('credential-key epochs created by an agent of the user (ADR-082 section 9.5)', () => {
  /** A self-wrap of the user's CK of `epoch` made by `wrapper` (as the agent tool's rotation stores it). */
  async function agentSelfWrap(t: CredWorld, wrapper: Actor, epoch: number, key: Secret) {
    const slot = { scope: 'cred', scope_id: t.me.id, epoch, recipient: t.me.id };
    const wrap = await wrapKey(b64uDecode(t.me.identity.public().kem), slot, key);
    const sig = await signWrap(wrapper.identity.sig.privateKey, slot, wrap);
    return {
      ...slot,
      recipient_id: t.me.id,
      wrap,
      sig,
      wrapped_by: wrapper.id,
      created_at: '2026-11-21T12:10:00.000Z',
    };
  }

  async function withAgent() {
    const t = await credWorld();
    const bot = await actor('rotating bot');
    const pub = bot.identity.public();
    const certified = { agent: bot.id, pub, user: t.me.id, gen: 1 };
    const cert = await signCert(t.me.identity.sig.privateKey, certified, CERT_VERSION_REPLACING);
    t.world.add(bot);
    await t.world.batch(t.me, [{ type: 'agent_add', subject: bot.id, user: t.me.id, pub, gen: 1, cert }]);
    setLog(t.store, t.org, t.world.log!);
    return { t, bot };
  }

  it("takes the active agent's epoch as the user's own, a removed agent's only up to the user's newest", async () => {
    const { t, bot } = await withAgent();
    const stranger = await actor('stranger wrapper');
    const key2 = Secret.of(new Uint8Array(32).fill(2));
    t.hub.wraps.push(await agentSelfWrap(t, bot, 2, key2), await agentSelfWrap(t, stranger, 3, key2));
    expect(selfWrapperKey(t.store, t.me.id, t.me.identity, t.me.id)).toEqual(t.me.identity.sigPublic());
    expect(selfWrapperKey(t.store, t.me.id, t.me.identity, bot.id)).toEqual(bot.identity.sigPublic());
    expect(selfWrapperKey(t.store, t.me.id, t.me.identity, stranger.id)).toBeNull();
    expect((await ownKeys(t.context, t.me.id, t.me.identity)).map((k) => k.epoch)).toEqual([2, 1]);
    expect((await ownCredentialKey(jobContext(t), t.me.id, t.me.identity))?.epoch).toBe(2);
    expect(await credentialKey(t.context, t.me.id, t.me.identity, 2)).not.toBeNull();
    expect(await credentialKey(t.context, t.me.id, t.me.identity, 3)).toBeNull();
    // the agent stored a record under its epoch
    await seed(t, 'anthropic_api_key', API_KEY, { author: bot, key: key2, epoch: 2 });
    // removed: its epoch 2 is above the user's newest own epoch 1, so it opens nothing (ADR-082 section 9.15); the
    // stranger's never
    await t.world.batch(t.me, [{ type: 'remove', subject: bot.id }], { ts: AFTER });
    setLog(t.store, t.org, t.world.log!);
    ensureOrg(t.store, 'an org not verified yet');
    expect(formerAgentKey(t.store, t.me.id, bot.id)).toEqual(bot.identity.sigPublic());
    expect(formerAgentKey(t.store, t.me.id, stranger.id)).toBeNull();
    expect((await ownKeys(t.context, t.me.id, t.me.identity)).map((k) => k.epoch)).toEqual([1]);
    const listed = await listOwnKeys(t.context, t.me.id, t.me.identity);
    expect(listed.opening.map((k) => k.epoch)).toEqual([1]);
    expect(listed.beyond).toEqual([2]);
    expect(listed.listed).toBe(3);
    expect(await ownCredentialKey(jobContext(t), t.me.id, t.me.identity)).toMatchObject({ epoch: 1 });
    expect(await credentialKey(t.context, t.me.id, t.me.identity, 2)).toBeNull();
    expect(await credentialKey(t.context, t.me.id, t.me.identity, 3)).toBeNull();
    // a self-wrap of a later epoch that does not verify raises no bound
    const unsigned = { ...(await selfWrap(t, 5, key2, null)), sig: 'AAAA' };
    t.client.on('GET /v1/wraps', () => ({ wraps: [...t.hub.wraps, unsigned] }));
    expect(await credentialKey(t.context, t.me.id, t.me.identity, 2)).toBeNull();
    t.client.on('GET /v1/wraps', () => ({ wraps: t.hub.wraps }));
    // the rotation its removal owes deletes the record under epoch 2 (it opens for no reader) and re-signs nothing
    t.hub.epoch = 3;
    const handled = new Set<string>();
    expect(await rotateCredentialKey(t.context, handled)).toEqual({
      status: 'rotated',
      epoch: 4,
      records: 0,
      dropped: 1,
    });
    expect(t.hub.records.size).toBe(0);
    expect(await rotateCredentialKey(t.context, handled)).toBeNull();
    // the user's epoch 4 is above it: epoch 2 opens again for what is still sealed under it
    expect((await listOwnKeys(t.context, t.me.id, t.me.identity)).opening.map((k) => k.epoch)).toEqual([4, 2, 1]);
    expect(await credentialKey(t.context, t.me.id, t.me.identity, 2)).not.toBeNull();
    t.client.on('GET /v1/wraps', () => ({ wraps: [] }));
    expect(await listOwnKeys(t.context, t.me.id, t.me.identity)).toEqual({
      keys: [],
      opening: [],
      beyond: [],
      listed: 0,
      userEpoch: 0,
    });
    // a blocked log names no former agent
    blockOrg(t.store, t.org, { code: 'log_chain', stored: null, served: null, lh: null });
    expect(formerAgentKey(t.store, t.me.id, bot.id)).toBeNull();
  });

  it('builds on no epoch only a former agent wrapped: without an own epoch nothing rotates', async () => {
    const { t, bot } = await withAgent();
    const key2 = Secret.of(new Uint8Array(32).fill(2));
    t.hub.wraps.splice(0, t.hub.wraps.length, await agentSelfWrap(t, bot, 2, key2));
    await t.world.batch(t.me, [{ type: 'remove', subject: bot.id }], { ts: BEFORE });
    setLog(t.store, t.org, t.world.log!);
    t.hub.epoch = 2;
    expect(await listOwnKeys(t.context, t.me.id, t.me.identity)).toMatchObject({ keys: [], opening: [], beyond: [2] });
    expect(await rotateCredentialKey(t.context)).toBeNull();
    expect(t.hub.rotations).toEqual([]);
  });

  it("waits while a log is blocked when the current epoch is one only the user's agent wrapped", async () => {
    const { t, bot } = await withAgent();
    const key2 = Secret.of(new Uint8Array(32).fill(2));
    t.hub.wraps.push(await agentSelfWrap(t, bot, 2, key2));
    await seed(t, 'anthropic_api_key', API_KEY);
    t.hub.epoch = 2;
    const holder = await actor('holder of the agent epoch');
    const me = (orgs: { org_id: string }[]) => () => ({
      user_id: t.me.id,
      orgs,
      cred_holders: { epoch: 2, devices: [holder.id] },
    });
    // the log of another org of the user is blocked: it may revoke the agent, so its epoch 2 is no verdict yet
    blockOrg(t.store, 'a blocked org', { code: 'log_chain', stored: null, served: null, lh: null });
    t.client.on('GET /v1/me', me([{ org_id: t.org }, { org_id: 'a blocked org' }]));
    expect(await listOwnKeys(t.context, t.me.id, t.me.identity)).toMatchObject({ beyond: [], userEpoch: 1 });
    expect(await rotateCredentialKey(t.context)).toBeNull();
    expect(t.hub.rotations).toEqual([]);
    // with every log verified the agent is active: the rotation builds on its epoch
    t.client.on('GET /v1/me', me([{ org_id: t.org }]));
    expect(await rotateCredentialKey(t.context)).toMatchObject({ status: 'rotated', epoch: 3 });
  });

  it("seals nothing under an epoch only the user's agent wrapped while a log is blocked", async () => {
    const { t, bot } = await withAgent();
    const key2 = Secret.of(new Uint8Array(32).fill(2));
    t.hub.wraps.push(await agentSelfWrap(t, bot, 2, key2));
    t.hub.epoch = 2;
    const org = (id: string) => ({ org_id: id, default_wg: `${id} wg`, private: false, role: 'member', name: id });
    setProfile(t.store, { orgs: [org(t.org), org('a blocked org')] });
    // the log of another org of the user is blocked: it may revoke the agent, so no record goes under its epoch 2
    blockOrg(t.store, 'a blocked org', { code: 'log_chain', stored: null, served: null, lh: null });
    const owned = await listOwnKeys(t.context, t.me.id, t.me.identity);
    expect([owned.keys[0]!.epoch, owned.userEpoch]).toEqual([2, 1]);
    const refused = async (run: () => unknown) => {
      try {
        await run();
      } catch (error) {
        return (error as { code?: string }).code;
      }
      return 'none';
    };
    expect(await refused(() => sealingKey(t.store, owned))).toBe('epoch_stale');
    expect(await refused(() => currentKey(t.context, t.me.id, t.me.identity))).toBe('epoch_stale');
    expect(await refused(() => putCredential(t.context, 'anthropic_api_key', API_KEY))).toBe('epoch_stale');
    expect(t.client.of('PUT /v1/me/credentials/anthropic_api_key')).toEqual([]);
    // an epoch the user wrapped itself needs no verdict: with a blocked log the user's own newest epoch is built on
    expect(sealingKey(t.store, { keys: owned.keys.slice(1), userEpoch: 1 }).epoch).toBe(1);
    // with every log verified the agent is active: records go under its epoch
    setProfile(t.store, { orgs: [org(t.org)] });
    expect(sealingKey(t.store, owned).epoch).toBe(2);
    expect(await putCredential(t.context, 'anthropic_api_key', API_KEY)).toBe(1);
    expect(t.hub.records.get('anthropic_api_key')!.record.header.epoch).toBe(2);
  });

  it("deletes a record under an epoch a removed agent wrapped above the user's newest, never re-signs it", async () => {
    const { t, bot } = await withAgent();
    await t.world.batch(t.me, [{ type: 'remove', subject: bot.id }], { ts: BEFORE });
    setLog(t.store, t.org, t.world.log!);
    // after its removal, with the removed agent's key: a self-wrap of a new epoch and a record of a high version
    const key5 = Secret.of(new Uint8Array(32).fill(5));
    t.hub.wraps.push(await agentSelfWrap(t, bot, 5, key5));
    await seed(t, 'mailbox', MAILBOX, { author: bot, key: key5, epoch: 5, version: 900 });
    await seed(t, 'anthropic_api_key', API_KEY);
    t.hub.epoch = 5;
    const own = await listOwnKeys(t.context, t.me.id, t.me.identity);
    expect([own.opening.map((k) => k.epoch), own.beyond]).toEqual([[1], [5]]);
    // its removal is older than the user's epoch: nothing is owed
    expect(await rotateCredentialKey(t.context)).toBeNull();
    // a holder the hub names makes the rotation owed; while the log of another org of the user is blocked, epoch 5 is
    // no verdict yet: nothing is deleted or rotated
    const holder = await actor('holder named by the hub');
    blockOrg(t.store, 'a blocked org', { code: 'log_chain', stored: null, served: null, lh: null });
    t.client.on('GET /v1/me', () => ({
      user_id: t.me.id,
      orgs: [{ org_id: t.org }, { org_id: 'a blocked org' }],
      cred_holders: { epoch: 1, devices: [holder.id] },
    }));
    expect(await rotateCredentialKey(t.context)).toBeNull();
    expect([...t.hub.records.keys()].sort()).toEqual(['anthropic_api_key', 'mailbox']);
    expect(t.hub.rotations).toEqual([]);
    // with every log verified the record under epoch 5 is deleted, the user's re-signed
    t.client.on('GET /v1/me', () => ({
      user_id: t.me.id,
      orgs: [{ org_id: t.org }],
      cred_holders: { epoch: 1, devices: [holder.id] },
    }));
    expect(await rotateCredentialKey(t.context)).toEqual({ status: 'rotated', epoch: 6, records: 1, dropped: 1 });
    const header = t.hub.rotations[0]!.records[0]!.header as Record<string, unknown>;
    expect([header.kind, header.author, header.version, header.epoch]).toEqual(['anthropic_api_key', t.me.id, 2, 6]);
    expect([...t.hub.records.keys()]).toEqual(['anthropic_api_key']);
  });
});

describe('the job', () => {
  it('rotates silently, retries a version conflict once and passes other failures on', async () => {
    const t = await credWorld();
    await seed(t, 'anthropic_api_key', API_KEY);
    await unassign(t);
    let conflicts = 1;
    t.client.on('POST /v1/me/credentials/rotate', (body) => {
      if (conflicts-- > 0) throw new HubError('version_conflict', 409);
      return t.hub.rotate(body as never);
    });
    expect(await rewrap(jobContext(t), run(t))).toEqual({ status: 'rotated', epoch: 2, records: 1, dropped: 0 });
    expect(t.store.getState().credentials.notices).toEqual([]);
    expect(t.client.of('POST /v1/me/credentials/rotate')).toHaveLength(2);
    const u = await credWorld();
    await unassign(u);
    u.client.on('POST /v1/me/credentials/rotate', () => {
      throw new HubError('version_conflict', 409);
    });
    await expect(rewrap(jobContext(u), run(u))).rejects.toMatchObject({ code: 'version_conflict' });
    u.client.on('POST /v1/me/credentials/rotate', () => {
      throw new HubError('forbidden', 403);
    });
    await expect(rewrap(jobContext(u), run(u))).rejects.toMatchObject({ code: 'forbidden' });
    u.client.on('POST /v1/me/credentials/rotate', () => {
      throw new TypeError('network');
    });
    await expect(rewrap(jobContext(u), run(u))).rejects.toBeInstanceOf(TypeError);
    expect(u.store.getState().credentials.notices).toEqual([]);
  });

  it('leaves a notice when the renewal is blocked (the user must act)', async () => {
    const t = await credWorld();
    const stranger = await actor('stranger of the job');
    await seed(t, 'github', { token: 'x' }, { author: stranger });
    await unassign(t);
    expect(await rewrap(jobContext(t), run(t))).toEqual({ status: 'blocked', kinds: ['github'] });
    expect(t.store.getState().credentials.notices).toMatchObject([
      { result: { status: 'blocked', kinds: ['github'] } },
    ]);
  });

  it('acts only in the queue of the first verified org and leaves no toast after a sign-out', async () => {
    const t = await credWorld();
    expect(await rewrap(jobContext(t), run(t))).toBeNull();
    await unassign(t);
    expect(await rewrap(jobContext(t), run(t, t.store.generation, 'another-org'))).toBeNull();
    expect(await rewrap(jobContext(t), run(t, t.store.generation + 1))).toBeNull();
    expect(t.store.getState().credentials.notices).toEqual([]);
    const bare = createStore();
    expect(await rewrap({ ...jobContext(t), store: bare }, run(t, bare.generation))).toBeNull();
  });

  it('keeps handled losses per sign-in', () => {
    const store = createStore();
    const first = handledFor(store);
    first.add('x');
    expect(handledFor(store)).toBe(first);
    store.reset();
    expect(handledFor(store).has('x')).toBe(false);
  });

  it('rotates once for a loss within the margin of its own new epoch, also after a new sign-in in this browser', async () => {
    const t = await credWorld();
    // the loss is signed two minutes before the hub creates the next epoch (13:00): within the margin
    await unassign(t, '2026-11-21T12:58:00.000Z');
    const prefs = new Prefs(memoryStorage());
    const context = { ...jobContext(t), prefs };
    expect(await rewrap(context, run(t))).toMatchObject({ status: 'rotated', epoch: 2 });
    const key = `${t.device.id} ${Date.parse('2026-11-21T12:58:00.000Z')}`;
    expect(prefs.handledLosses(t.me.id)).toEqual([key]);
    // a new sign-in of this browser remembers it: nothing is owed
    expect(await rotateCredentialKey(t.context, new Set(prefs.handledLosses(t.me.id)))).toBeNull();
    // without the remembered loss the same check would rotate again
    expect(await rotateCredentialKey(t.context, new Set())).toMatchObject({ status: 'rotated', epoch: 3 });
  });

  it('starts the handled losses of a sign-in from the browser and remembers only lasting ones', () => {
    const store = createStore();
    const prefs = new Prefs(memoryStorage());
    prefs.setHandledLosses('u1', ['d1 5']);
    expect([...handledFor(store, prefs)]).toEqual([]);
    rememberHandled(store, new Set(['x']), prefs);
    expect(prefs.handledLosses('u1')).toEqual(['d1 5']);
    store.reset();
    setSession(store, 'u1', { keyId: 'k', expiresAt: 0 });
    const handled = handledFor(store, prefs);
    expect([...handled]).toEqual(['d1 5']);
    handled.add('blocked github');
    handled.add('d2 holds');
    handled.add('d3 left o1');
    rememberHandled(store, handled);
    expect(prefs.handledLosses('u1')).toEqual(['d1 5']);
    rememberHandled(store, handled, prefs);
    expect(prefs.handledLosses('u1')).toEqual(['d1 5', 'd3 left o1']);
    rememberHandled(store, new Set(Array.from({ length: KEPT_LOSSES + 2 }, (_, i) => `d ${i}`)), prefs);
    expect(prefs.handledLosses('u1')).toHaveLength(KEPT_LOSSES);
    expect(prefs.handledLosses('u1')[0]).toBe('d 2');
    store.reset();
    expect(handledFor(store).size).toBe(0);
  });

  it('runs one rotation at a time per store', async () => {
    const t = await credWorld();
    await unassign(t);
    const [first, second] = await Promise.all([rewrap(jobContext(t), run(t)), rewrap(jobContext(t), run(t))]);
    expect(first).toMatchObject({ epoch: 2 });
    expect(second).toBeNull();
    expect(t.hub.rotations).toHaveLength(1);
    const order: string[] = [];
    await Promise.all([
      exclusive(t.store, async () => {
        await new Promise((resolve) => setTimeout(resolve, 5));
        order.push('a');
        throw new Error('fails');
      }).catch(() => order.push('a failed')),
      exclusive(t.store, async () => order.push('b')),
    ]);
    expect(order).toEqual(['a', 'a failed', 'b']);
  });

  it('is registered after catch-up on sign-in, log changes and the interval', async () => {
    const t = await credWorld();
    expect(job).toMatchObject({ name: 'credential-rewrap', order: 35, triggers: ['login', 'log', 'interval'] });
    const names = backgroundJobs().map((item) => item.name);
    expect(names.indexOf('credential-rewrap')).toBeGreaterThan(names.indexOf('catch-up'));
    await job.run(jobContext(t), run(t));
  });
});
