// The model-access records only the central executor opens (ADR-1027; ADR-538 sections 1 to 4): the form (sealed to
// every verified central executor and to nothing else), the browser's own check of the executors against the verified
// platform log, storing, replacing and removing through the hub, and the check and login requests that go to a central
// executor only.
import { describe, expect, it, vi } from 'vitest';
import { b64uDecode, b64uEncode } from '../../../src/core/encoding/b64u';
import { concat } from '../../../src/core/encoding/bytes';
import { canonical, parseJson } from '../../../src/core/encoding/json';
import { CryptoError } from '../../../src/core/crypto/errors';
import { open as hpkeOpen } from '../../../src/core/crypto/hpke';
import { ed25519Sign, Identity } from '../../../src/core/crypto/keys';
import { label } from '../../../src/core/crypto/labels';
import { Secret } from '../../../src/core/crypto/secret';
import * as signed from '../../../src/core/crypto/signed';
import {
  API_KEY_KINDS,
  centralDevice,
  centralExecutors,
  checkHeader,
  FORMAT,
  isModelKind,
  keyInfo,
  type ListedExecutor,
  listModelCredentials,
  MODEL_KINDS,
  putModelCredential,
  removeModelCredential,
  sealCentralCredential,
  startModelCheck,
  startModelLogin,
  verifiedExecutorKey,
} from '../../../src/core/credentials/central';
import { checkResponseBody, validRequestBody } from '../../../src/core/requests/bodies';
import { type Certification, PlatformState, VerifiedPlatformLog } from '../../../src/core/log/platform';
import { HubError } from '../../../src/core/net/signedFetch';
import { RequestError, type RequestsContext } from '../../../src/core/requests/client';
import { setPlatform } from '../../../src/core/store/slices/orgs';
import { createStore, type Store } from '../../../src/core/store/store';
import { actor, type Actor, T0 } from '../log/world';

const USER = '0190f000-0000-7000-8000-0000000000a1';
const SEQ = 7;

interface Fixture {
  readonly store: Store;
  readonly root: Identity;
  readonly executor: Actor;
  readonly other: Actor;
  readonly listed: ListedExecutor;
}

async function certificate(root: Identity, device: string, seq: number) {
  const cert = { device, seq, v: 1 };
  const sig = await ed25519Sign(root.sig.privateKey, concat(label('central-cert\0'), canonical(cert)));
  return { cert, sig: b64uEncode(sig) };
}

function platform(root: Identity, certifications: Certification[]): VerifiedPlatformLog {
  const state = new PlatformState({
    root: b64uEncode(root.sigPublic()),
    seq: 10,
    head: 'h',
    invites: new Map(),
    certifications: new Map(certifications.map((item) => [item.seq, item])),
    devices: new Map(certifications.map((item) => [item.device, item.seq])),
    roles: new Map(),
    orgAccess: new Map(),
    userCertifications: new Map(),
    users: new Map(),
    userInvites: new Map(),
    policies: new Map(),
    operatorSubscriptions: new Map(),
    supportBound: new Map(),
  });
  return new VerifiedPlatformLog([], [state]);
}

const cert = (device: Actor, seq: number, decertifiedSeq: number | null = null): Certification => ({
  device: device.id,
  kem: b64uEncode(device.identity.kemPublic()),
  sig: b64uEncode(device.identity.sigPublic()),
  seq,
  inviteId: 'invite',
  decertifiedSeq,
});

async function fixture(): Promise<Fixture> {
  const store = createStore();
  const root = await Identity.generate();
  const executor = await actor('central-executor');
  const other = await actor('runner-device');
  setPlatform(store, platform(root, [cert(executor, 3), cert(other, 4)]));
  const listed = {
    device: executor.id,
    kem: b64uEncode(executor.identity.kemPublic()),
    certificate: await certificate(root, executor.id, SEQ),
  };
  return { store, root, executor, other, listed };
}

async function code(work: () => Promise<unknown>): Promise<string> {
  try {
    await work();
  } catch (error) {
    if (error instanceof RequestError || error instanceof CryptoError || error instanceof HubError) return error.code;
    throw error;
  }
  throw new Error('no refusal');
}

describe('the form', () => {
  it('is opened by every recipient with its device key and binds the device', async () => {
    const author = await Identity.generate();
    const first = await actor('first');
    const second = await actor('second');
    const [a, b] = [first, second].sort((x, y) => (x.id < y.id ? -1 : 1)) as [Actor, Actor];
    const record = await sealCentralCredential({
      id: '0190f000-0000-7000-8000-0000000000b1',
      owner: USER,
      kind: 'google_api_key',
      version: 2,
      author: USER,
      ts: '2026-12-12T10:00:00.000Z',
      recipients: new Map([
        [b.id, b.identity.kemPublic()],
        [a.id, a.identity.kemPublic()],
      ]),
      body: { key: 'not-a-real-key' },
      signer: author.sig.privateKey,
    });
    const entries = record.header.recipients as { device: string; key: string }[];
    expect(entries.map((entry) => entry.device)).toEqual([a.id, b.id]);
    for (const [index, holder] of [a, b].entries()) {
      const info = keyInfo({
        device: holder.id,
        id: record.header.id as string,
        kind: 'google_api_key',
        owner: USER,
        version: 2,
      });
      const key = await hpkeOpen(holder.identity.kem, info, b64uDecode(entries[index]!.key));
      const body = await signed.open(FORMAT, Secret.of(key), record, author.sigPublic());
      expect(parseJson(body)).toEqual({ key: 'not-a-real-key' });
      // the entry of one device does not open for the other
      const other = index === 0 ? b : a;
      await expect(hpkeOpen(other.identity.kem, info, b64uDecode(entries[index]!.key))).rejects.toThrow();
    }
  });

  it('refuses a header out of form', async () => {
    const author = await Identity.generate();
    const holder = await actor('holder');
    const record = await sealCentralCredential({
      id: '0190f000-0000-7000-8000-0000000000b2',
      owner: USER,
      kind: 'openai_api_key',
      version: 1,
      author: USER,
      ts: '2026-12-12T10:00:00.000Z',
      recipients: new Map([[holder.id, holder.identity.kemPublic()]]),
      body: { key: 'k' },
      signer: author.sig.privateKey,
    });
    const header = record.header;
    const entry = (header.recipients as Record<string, unknown>[])[0]!;
    for (const change of [
      { recipients: [] },
      { recipients: 'x' },
      { recipients: [entry, entry] },
      { recipients: [{ ...entry, key: 'AAAA' }] },
      { recipients: Array.from({ length: 17 }, () => entry) },
      { kind: 'anthropic_api_key' },
      { alg: 'A256GCM-HKDF' },
      { version: 0 },
    ]) {
      expect(() => checkHeader({ ...header, ...change })).toThrow(CryptoError);
    }
    expect(checkHeader(header)).toEqual(header);
    await expect(FORMAT.deriveKey(Secret.of(new Uint8Array(31)), new Uint8Array(32))).rejects.toThrow(CryptoError);
    await expect(FORMAT.deriveKey(Secret.of(new Uint8Array(32)), new Uint8Array(31))).rejects.toThrow(CryptoError);
    expect(FORMAT.maxCt(header)).toBe(64 * 1024);
  });

  it('names the four kinds', () => {
    expect([...MODEL_KINDS]).toEqual([
      'openai_api_key',
      'openai_subscription',
      'google_api_key',
      'google_subscription',
    ]);
    expect(isModelKind('openai_api_key') && !isModelKind('anthropic_api_key')).toBe(true);
    expect(API_KEY_KINDS).toEqual(['openai_api_key', 'google_api_key']);
  });
});

describe('the central executors', () => {
  it('takes an executor only as the verified platform log names it', async () => {
    const f = await fixture();
    expect([...(await centralExecutors(f.store, [f.listed])).entries()]).toEqual([
      [f.executor.id, f.executor.identity.kemPublic()],
    ]);
    expect(await code(() => centralExecutors(f.store, []))).toBe('central_unavailable');
    const refused = async (item: ListedExecutor, store: Store = f.store) =>
      code(() => verifiedExecutorKey(store, item));
    // another root, another device, another kem, a version, a certificate older than the certification
    const foreign = await certificate(await Identity.generate(), f.executor.id, SEQ);
    expect(await refused({ ...f.listed, certificate: foreign })).toBe('device_not_assigned');
    expect(await refused({ ...f.listed, device: f.other.id })).toBe('device_not_assigned');
    expect(await refused({ ...f.listed, kem: b64uEncode(f.other.identity.kemPublic()) })).toBe('device_not_assigned');
    const v2 = { ...(f.listed.certificate as object), cert: { device: f.executor.id, seq: SEQ, v: 2 } };
    expect(await refused({ ...f.listed, certificate: v2 })).toBe('device_not_assigned');
    expect(await refused({ ...f.listed, certificate: { sig: 'x' } })).toBe('device_not_assigned');
    const early = await certificate(f.root, f.executor.id, 2);
    expect(await refused({ ...f.listed, certificate: early })).toBe('device_not_assigned');
    // a runner device of the platform log with a certificate the hub forged is no executor either
    const unknown = await actor('unknown');
    const forged = {
      device: unknown.id,
      kem: b64uEncode(unknown.identity.kemPublic()),
      certificate: await certificate(f.root, unknown.id, SEQ),
    };
    expect(await refused(forged)).toBe('device_not_assigned');
    // decertified, or no verified platform log at all
    const store = createStore();
    setPlatform(store, platform(f.root, [cert(f.executor, 3, 5)]));
    expect(await refused(f.listed, store)).toBe('device_not_assigned');
    expect(await refused(f.listed, createStore())).toBe('device_not_assigned');
  });
});

function context(
  f: Fixture,
  routes: Record<string, (body?: unknown) => unknown>,
): RequestsContext & {
  calls: string[];
} {
  const calls: string[] = [];
  return {
    store: f.store,
    now: () => T0,
    calls,
    client: {
      request: vi.fn(async (method: string, path: string, options?: { body?: unknown }) => {
        calls.push(`${method} ${path}`);
        const route = routes[`${method} ${path}`];
        if (route === undefined) throw new HubError('not_found', 404);
        return route(options?.body);
      }),
    } as never,
  };
}

async function signedIn(f: Fixture) {
  const me = await actor('me');
  f.store.update('me', (state) => ({ ...state, userId: me.id, identity: me.identity }));
  return me;
}

describe('the records', () => {
  it('stores a key sealed to the executors and keeps the ID of a replaced record', async () => {
    const f = await fixture();
    const me = await signedIn(f);
    const puts: { record: signed.Sealed; expected_version: number }[] = [];
    let listed: unknown[] = [];
    const ctx = context(f, {
      'GET /v1/me/model-credentials': () => ({ credentials: listed, executors: [f.listed] }),
      'PUT /v1/me/model-credentials/openai_api_key': (body) => {
        puts.push(body as never);
        return { version: (body as { expected_version: number }).expected_version + 1 };
      },
    });
    expect(await putModelCredential(ctx, 'openai_api_key', 'sk-first')).toBe(1);
    const first = puts[0]!.record;
    expect(first.header.owner).toBe(me.id);
    expect((first.header.recipients as { device: string }[]).map((item) => item.device)).toEqual([f.executor.id]);
    expect(JSON.stringify(first)).not.toContain('sk-first');
    listed = [
      {
        id: first.header.id,
        kind: 'openai_api_key',
        version: 1,
        usable: true,
        recipients: [f.executor.id],
        created_at: 't',
        updated_at: 't',
      },
    ];
    expect(await putModelCredential(ctx, 'openai_api_key', 'sk-second')).toBe(2);
    expect(puts[1]!.record.header.id).toBe(first.header.id);
    expect(puts[1]!.expected_version).toBe(1);
  });

  it('refuses what it may not seal and retries a conflict once', async () => {
    const f = await fixture();
    await signedIn(f);
    let attempts = 0;
    const ctx = context(f, {
      'GET /v1/me/model-credentials': () => ({ credentials: [], executors: [f.listed] }),
      'PUT /v1/me/model-credentials/google_api_key': () => {
        attempts += 1;
        if (attempts === 1) throw new HubError('conflict', 409);
        return { version: 1 };
      },
    });
    expect(await putModelCredential(ctx, 'google_api_key', 'g-key')).toBe(1);
    expect(attempts).toBe(2);
    expect(await code(() => putModelCredential(ctx, 'openai_subscription', 'x'))).toBe('params_invalid');
    expect(await code(() => putModelCredential(ctx, 'openai_api_key', 'with space'))).toBe('params_invalid');
    const empty = context(f, { 'GET /v1/me/model-credentials': () => ({ credentials: [], executors: [] }) });
    expect(await code(() => putModelCredential(empty, 'openai_api_key', 'k'))).toBe('central_unavailable');
    const denied = context(f, {
      'GET /v1/me/model-credentials': () => ({ credentials: [], executors: [f.listed] }),
      'PUT /v1/me/model-credentials/openai_api_key': () => {
        throw new HubError('forbidden', 403);
      },
    });
    expect(await code(() => putModelCredential(denied, 'openai_api_key', 'k'))).toBe('forbidden');
    const wrong = context(f, {
      'GET /v1/me/model-credentials': () => ({ credentials: [], executors: [f.listed] }),
      'PUT /v1/me/model-credentials/openai_api_key': () => ({ version: 5 }),
    });
    expect(await code(() => putModelCredential(wrong, 'openai_api_key', 'k'))).toBe('unavailable');
    const anonymous = context(await fixture(), {});
    expect(await code(() => putModelCredential(anonymous, 'openai_api_key', 'k'))).toBe('unauthorized');
  });

  it('lists only what the hub holds in form and removes', async () => {
    const f = await fixture();
    const ctx = (answer: unknown) => context(f, { 'GET /v1/me/model-credentials': () => answer });
    expect(await code(() => listModelCredentials(ctx({ credentials: [{ kind: 'github' }], executors: [] })))).toBe(
      'unavailable',
    );
    expect(await code(() => listModelCredentials(ctx({ credentials: [], executors: [{}] })))).toBe('unavailable');
    expect(await code(() => listModelCredentials(ctx(null)))).toBe('unavailable');
    const removed: string[] = [];
    const remove = context(f, {
      'DELETE /v1/me/model-credentials/openai_api_key': () => {
        removed.push('x');
        return {};
      },
      'DELETE /v1/me/model-credentials/google_api_key': () => {
        throw new HubError('forbidden', 403);
      },
    });
    await removeModelCredential(remove, 'openai_api_key');
    await removeModelCredential(remove, 'google_subscription'); // 404 counts as done
    expect(removed).toEqual(['x']);
    expect(await code(() => removeModelCredential(remove, 'google_api_key'))).toBe('forbidden');
  });
});

describe('check and login', () => {
  it('go to the central executor the hub prefers, else nowhere', async () => {
    const f = await fixture();
    const none = context(f, { 'GET /v1/me/devices?purpose=model_access': () => ({ devices: [], preferred: null }) });
    expect(await code(() => centralDevice(none))).toBe('central_unavailable');
    expect(await code(() => startModelCheck(none, 'openai_api_key'))).toBe('central_unavailable');
    expect(await code(() => startModelLogin(none, 'google_subscription'))).toBe('central_unavailable');
    expect(none.calls).toEqual([
      'GET /v1/me/devices?purpose=model_access',
      'GET /v1/me/devices?purpose=model_access',
      'GET /v1/me/devices?purpose=model_access',
    ]);
  });

  it('allow only the bodies of the contracts', () => {
    expect(validRequestBody('model.check', { kind: 'openai_api_key' }, false)).toBe(true);
    expect(validRequestBody('model.check', { kind: 'anthropic_api_key' }, false)).toBe(false);
    expect(validRequestBody('model.check', { kind: 'openai_api_key' }, true)).toBe(false);
    expect(validRequestBody('model.login', { kind: 'google_subscription' }, false)).toBe(true);
    expect(validRequestBody('model.login', { kind: 'google_api_key' }, false)).toBe(false);
    expect(validRequestBody('model.login', { kind: 'google_subscription', extra: 1 }, false)).toBe(false);
    // the second program's login is `program.login`, never `model.login` (the owner decision of 2026-12-14)
    expect(validRequestBody('model.login', { kind: 'openai_subscription' }, false)).toBe(false);
    expect(checkResponseBody('model.check', { step: 'done', valid: true })).not.toBeNull();
    expect(checkResponseBody('model.check', { step: 'done' })).toBeNull();
    expect(checkResponseBody('model.login', { step: 'authorize', url: 'https://auth.example/device' })).not.toBeNull();
    expect(
      checkResponseBody('model.login', { step: 'authorize', url: 'https://auth.example/d', user_code: 'ABCD-1234' }),
    ).not.toBeNull();
    expect(checkResponseBody('model.login', { step: 'authorize', url: 'http://plain' })).toBeNull();
    expect(checkResponseBody('model.login', { step: 'authorize', url: 'https://x', user_code: 'a b' })).toBeNull();
    expect(checkResponseBody('model.login', { step: 'done' })).not.toBeNull();
    expect(checkResponseBody('model.login', { step: 'done', token: 'never' })).toBeNull();
  });
});
