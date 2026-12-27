// The keys a person approves with (`core/release/approvalKeys.ts`, ADR-849 section 5) against the simulated hub: the
// sign-in passkeys that need no enrollment, the enrollment of two distinct dedicated keys on one account, the
// confirmation with a sign-in passkey first, the strict check of the hub's creation options before the
// authenticator is asked, replayed or foreign ceremonies, answers that do not belong to the enrollment, and the strict
// reading of the key list. The hub's own checks (attestation, user verification, duplicates, another user's ceremony)
// are tested in `tests/platform/hub/auth/test_approval_passkeys.py`.
import { IDBFactory } from 'fake-indexeddb';
import { describe, expect, it } from 'vitest';
import { CeremonyCancelled } from '../../../src/core/account/ceremony';
import { signIn } from '../../../src/core/account/login';
import { Prefs } from '../../../src/core/account/prefs';
import { register } from '../../../src/core/account/register';
import { AppSession } from '../../../src/core/account/session';
import { CryptoError } from '../../../src/core/crypto/errors';
import { allowedSignersLine, fingerprint, skKeyBlob } from '../../../src/core/deploy/sshsig';
import { b64uDecode, b64uEncode } from '../../../src/core/encoding/b64u';
import { HubError } from '../../../src/core/net/signedFetch';
import { Persist } from '../../../src/core/persist';
import {
  APPROVAL_USER_NAME,
  approvalCreationOptions,
  approvalKeysOf,
  enrollApprovalKey,
  keyPlaceOptions,
  loadApprovalKeys,
  loadEveryKey,
  opensReleaseFlow,
  REQUIRED_KEYS,
} from '../../../src/core/release/approvalKeys';
import { createStore } from '../../../src/core/store';
import { FakeAuthenticator } from '../account/authenticator';
import { CONFIG, HubFailure, ORIGIN, SimHub, T0 } from '../account/hub';
import { keysAnswer } from './key-pages';

const RP = 'hub.example';
const BEGIN = 'POST /v1/me/approval-passkeys/register/begin';
const FINISH = 'POST /v1/me/approval-passkeys/register/finish';

const codeOf = async (run: () => Promise<unknown>): Promise<string> => {
  try {
    await run();
  } catch (error) {
    if (error instanceof CryptoError || error instanceof HubError) return error.code;
    throw error;
  }
  throw new Error('no error');
};

async function signedIn() {
  const hub = new SimHub();
  const auth = new FakeAuthenticator();
  const app = new AppSession({
    store: createStore(),
    fetch: hub.fetch,
    config: CONFIG,
    rootKey: CONFIG.platform_root_key,
    persist: await Persist.open(new IDBFactory()),
    prefs: new Prefs(null),
    now: () => T0,
  });
  const registration = await register(app.anon, auth, hub.addInvite());
  const login = await signIn({ anon: app.anon, credentials: auth, origin: ORIGIN, now: () => T0 });
  await app.begin(login);
  await app.unlock(registration.identity);
  // the registration's own create() is no approval key
  auth.lastCreate = null;
  const request = (method: string, target: string, options?: { body: unknown }) =>
    app.client.request(method, target, options);
  return { hub, auth, request, login, user: hub.users.get(registration.userId)! };
}

/** Valid approval options as the hub writes them (`agent_hub.auth.approval_passkeys.creation_options`). */
function hubOptions(): Record<string, unknown> {
  return {
    rp: { id: RP, name: 'agent.dfx.swiss' },
    user: { id: b64uEncode(new Uint8Array(16).fill(7)), name: APPROVAL_USER_NAME, displayName: APPROVAL_USER_NAME },
    challenge: b64uEncode(new Uint8Array(32).fill(1)),
    pubKeyCredParams: [{ type: 'public-key', alg: -7 }],
    authenticatorSelection: { residentKey: 'required', userVerification: 'required', requireResidentKey: true },
    timeout: 300000,
    attestation: 'none',
    excludeCredentials: [],
  };
}

describe('enrollment from zero', () => {
  it('enrolls two distinct keys on one account, each after a confirmation with a sign-in passkey', async () => {
    const { hub, auth, request, login, user } = await signedIn();
    const empty = await loadApprovalKeys(request);
    expect(empty).toEqual({ rpId: RP, keys: [], signInUnusable: 0, total: 0 });
    expect(REQUIRED_KEYS).toBe(1);

    const sent = hub.log.length;
    const first = await enrollApprovalKey(request, auth, RP, 'this-device', [login.credentialId]);
    expect(hub.log.slice(sent).map((entry) => entry.target)).toEqual([
      '/v1/me/recovery/begin',
      '/v1/me/approval-passkeys/register/begin',
      '/v1/me/approval-passkeys/register/finish',
    ]);
    // the confirmation is the sign-in passkey's own get(), restricted to the account's sign-in passkeys
    expect(auth.lastGet!.allowCredentials).toHaveLength(1);
    const begin = JSON.parse(hub.log[sent + 1]!.body) as { assertion: Record<string, string> };
    expect(Object.keys(begin)).toEqual(['assertion']);
    expect(begin.assertion.credential_id).toBe(login.credentialId);
    // the key itself: ES256, personal user verification, a resident key, no extension at all (no PRF)
    const created = auth.lastCreate!;
    expect(created.extensions).toBeUndefined();
    expect(created.authenticatorSelection).toEqual({
      residentKey: 'required',
      requireResidentKey: true,
      userVerification: 'required',
    });
    expect(created.pubKeyCredParams).toEqual([{ type: 'public-key', alg: -7 }]);
    expect(created.user.name).toBe(APPROVAL_USER_NAME);
    expect(created.excludeCredentials).toEqual([]);
    const one = await loadApprovalKeys(request);
    expect(one.keys.map((key) => [key.kind, key.credentialId])).toEqual([['dedicated', first]]);

    // the second key, on a security key or another device; the first is excluded so it cannot land twice
    const second = await enrollApprovalKey(request, auth, RP, 'other-device', [login.credentialId]);
    expect(second).not.toBe(first);
    expect(auth.lastCreate!.excludeCredentials!.map((item) => b64uEncode(item.id as Uint8Array))).toEqual([first]);
    expect(auth.lastCreate!.authenticatorSelection!.authenticatorAttachment).toBe('cross-platform');
    const two = await loadApprovalKeys(request);
    expect(two.keys.map((key) => key.credentialId)).toEqual([first, second]);
    // each key's public fingerprint and allowed-signers line, as ssh-keygen and the gate read them
    for (const [index, key] of two.keys.entries()) {
      const point = b64uDecode(user.approvalKeys![index]!.point);
      expect(key.fingerprint).toBe(await fingerprint(skKeyBlob(point, RP)));
      expect(key.fingerprint).toMatch(/^SHA256:[A-Za-z0-9+/]{43}$/);
      expect(key.line).toBe(allowedSignersLine(point, RP));
      expect(key.line).toMatch(/^<principal> namespaces="dfx-deploy-prd" sk-ecdsa-sha2-nistp256@openssh\.com /);
    }
    expect(two.keys[0]!.fingerprint).not.toBe(two.keys[1]!.fingerprint);
    // a dedicated key is never a sign-in passkey
    expect(user.credentials.has(first)).toBe(false);
    expect(user.credentials.has(second)).toBe(false);
  });
});

describe('what the enrollment refuses', () => {
  it('asks for no key when the confirmation is cancelled', async () => {
    const { hub, auth, request } = await signedIn();
    const sent = hub.log.length;
    auth.refuse = 'NotAllowedError';
    await expect(enrollApprovalKey(request, auth, RP, 'this-device')).rejects.toBeInstanceOf(CeremonyCancelled);
    expect(hub.log.slice(sent).some((entry) => entry.target.includes('approval-passkeys'))).toBe(false);
    expect(auth.lastCreate).toBeNull();
  });

  it('stores nothing when the key gesture is cancelled', async () => {
    const { auth, request, user } = await signedIn();
    const original = auth.create.bind(auth);
    auth.create = async () => {
      auth.refuse = 'AbortError';
      return original({ publicKey: {} as PublicKeyCredentialCreationOptions });
    };
    await expect(enrollApprovalKey(request, auth, RP, 'this-device')).rejects.toBeInstanceOf(CeremonyCancelled);
    expect(user.approvalKeys ?? []).toEqual([]);
  });

  it('never asks the authenticator for options that would not make a dedicated approval key', async () => {
    const { hub, auth, request, user } = await signedIn();
    const variants: Record<string, unknown>[] = [
      { ...hubOptions(), extensions: { prf: { eval: { first: 'AA' } } } },
      { ...hubOptions(), extensions: {} },
      { ...hubOptions(), rp: { id: 'evil.example', name: 'agent.dfx.swiss' } },
      { ...hubOptions(), user: { id: b64uEncode(new Uint8Array(16)), name: 'someone', displayName: 'someone' } },
      { ...hubOptions(), pubKeyCredParams: [{ type: 'public-key', alg: -257 }] },
      {
        ...hubOptions(),
        pubKeyCredParams: [
          { type: 'public-key', alg: -7 },
          { type: 'public-key', alg: -8 },
        ],
      },
      {
        ...hubOptions(),
        authenticatorSelection: { residentKey: 'required', userVerification: 'preferred', requireResidentKey: true },
      },
      { ...hubOptions(), authenticatorSelection: { residentKey: 'discouraged', userVerification: 'required' } },
      { ...hubOptions(), attestation: 'direct' },
      { ...hubOptions(), challenge: b64uEncode(new Uint8Array(16)) },
    ];
    for (const options of variants) {
      hub.override.set(BEGIN, () => ({ ceremony_id: '0193002d-0000-7000-8000-000000000042', options }));
      expect(await codeOf(() => enrollApprovalKey(request, auth, RP, 'this-device'))).toBe('header_invalid');
    }
    hub.override.set(BEGIN, () => ({ ceremony_id: 'not-a-ceremony', options: hubOptions() }));
    expect(await codeOf(() => enrollApprovalKey(request, auth, RP, 'this-device'))).toBe('header_invalid');
    hub.override.set(BEGIN, () => ({
      ceremony_id: '0193002d-0000-7000-8000-000000000042',
      options: hubOptions(),
      user_id: user.id,
    }));
    expect(await codeOf(() => enrollApprovalKey(request, auth, RP, 'this-device'))).toBe('header_invalid');
    expect(auth.lastCreate).toBeNull();
  });

  it('refuses a finish that names another key', async () => {
    const { hub, auth, request, login } = await signedIn();
    // the confirmation always comes from the sign-in passkey, not from a key an earlier attempt created
    const enroll = () => enrollApprovalKey(request, auth, RP, 'this-device', [login.credentialId]);
    hub.override.set(FINISH, () => ({ credential_id: 'b3RoZXI' }));
    expect(await codeOf(enroll)).toBe('header_invalid');
    hub.override.set(FINISH, new HubFailure(400, 'user_verification_missing'));
    expect(await codeOf(enroll)).toBe('user_verification_missing');
  });

  it('does not accept a confirmation or a ceremony twice', async () => {
    const { request, auth } = await signedIn();
    const proof = (await request('POST', '/v1/me/recovery/begin', { body: {} })) as { ceremony_id: string };
    const assertion = {
      ceremony_id: proof.ceremony_id,
      credential_id: b64uEncode(auth.credentials[0]!.id),
      authenticator_data: 'AA',
      client_data_json: 'AA',
      signature: 'AA',
    };
    const begun = (await request('POST', '/v1/me/approval-passkeys/register/begin', { body: { assertion } })) as {
      ceremony_id: string;
    };
    // the same confirmation again: its ceremony was consumed
    expect(
      await codeOf(() => request('POST', '/v1/me/approval-passkeys/register/begin', { body: { assertion } })),
    ).toBe('ceremony_invalid');
    const credential = { id: 'a2V5', clientDataJSON: 'AA', attestationObject: 'AA', transports: [] };
    await request('POST', '/v1/me/approval-passkeys/register/finish', {
      body: { ceremony_id: begun.ceremony_id, credential },
    });
    // the same ceremony again, also with another key
    expect(
      await codeOf(() =>
        request('POST', '/v1/me/approval-passkeys/register/finish', {
          body: { ceremony_id: begun.ceremony_id, credential: { ...credential, id: 'a2V5Mg' } },
        }),
      ),
    ).toBe('ceremony_invalid');
  });
});

describe('the entry of the release flow', () => {
  it('opens only for a live release grant of DFXswiss/agent into main of the person', () => {
    const grant = {
      person_id: 'p',
      repo: 'dfxswiss/agent',
      base: 'main',
      release: true,
      until: null,
      revoked_at: null,
    };
    expect(opensReleaseFlow(grant, 'p', T0)).toBe(true);
    expect(opensReleaseFlow({ ...grant, repo: 'DFXswiss/agent' }, 'p', T0)).toBe(true);
    expect(opensReleaseFlow({ ...grant, until: '2027-01-01T00:00:00.000Z' }, 'p', T0)).toBe(true);
    expect(opensReleaseFlow(grant, 'q', T0)).toBe(false);
    expect(opensReleaseFlow({ ...grant, repo: 'dfxswiss/app' }, 'p', T0)).toBe(false);
    expect(opensReleaseFlow({ ...grant, base: 'staging' }, 'p', T0)).toBe(false);
    expect(opensReleaseFlow({ ...grant, base: 'develop', release: false }, 'p', T0)).toBe(false);
    expect(opensReleaseFlow({ ...grant, release: false }, 'p', T0)).toBe(false);
    expect(opensReleaseFlow({ ...grant, revoked_at: '2026-11-01T00:00:00.000Z' }, 'p', T0)).toBe(false);
    expect(opensReleaseFlow({ ...grant, until: '2026-11-01T00:00:00.000Z' }, 'p', T0)).toBe(false);
  });
});

describe('the key list', () => {
  it('reads it strictly', async () => {
    const pair = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign']);
    const point = b64uEncode(new Uint8Array(await crypto.subtle.exportKey('raw', pair.publicKey)));
    const key = { credential_id: 'a2V5', public_key: point, created_at: '2026-12-19T10:00:00.000Z' };
    const lists = { rp_id: RP, approval_passkeys: [], sign_in_passkeys: [], sign_in_unusable: 0 };
    const empty = { ...lists, total: 200, next_after: null };
    const many = (count: number) =>
      Array.from({ length: count }, (_, index) => ({ ...key, credential_id: b64uEncode(new Uint8Array([index])) }));
    const bad: unknown[] = [
      null,
      { rp_id: RP },
      { ...empty, extra: 1 },
      { ...empty, rp_id: '' },
      { ...empty, rp_id: 'hub example' },
      // the answer without the sign-in passkeys, or with a count that is none
      { rp_id: RP, approval_passkeys: [key] },
      { rp_id: RP, approval_passkeys: [key], sign_in_passkeys: [] },
      { rp_id: RP, approval_passkeys: [key], sign_in_unusable: 0 },
      { ...empty, sign_in_unusable: -1 },
      { ...empty, sign_in_unusable: 0.5 },
      { ...empty, sign_in_unusable: '1' },
      { ...empty, sign_in_unusable: null },
      // without the total or the cursor of the next page, or with one that is none
      lists,
      { ...lists, total: 0 },
      { ...lists, next_after: null },
      { ...empty, total: -1 },
      { ...empty, total: '1' },
      { ...empty, approval_passkeys: [key], total: 0 },
      { ...empty, next_after: '' },
      { ...empty, next_after: 'a b' },
      { ...empty, next_after: 7 },
      // more than one page over both lists together
      { ...empty, approval_passkeys: many(60), sign_in_passkeys: many(101).slice(60) },
      // a credential has exactly one kind
      { ...empty, approval_passkeys: [key], sign_in_passkeys: [key] },
    ];
    // both lists are read alike
    for (const list of ['approval_passkeys', 'sign_in_passkeys']) {
      const good = await approvalKeysOf({ ...empty, [list]: [key] });
      expect(good.keys[0]!.createdAt).toBe(Date.UTC(2026, 11, 19, 10));
      expect((await approvalKeysOf({ ...empty, [list]: many(100) })).keys).toHaveLength(100);
      expect(await codeOf(() => approvalKeysOf({ ...empty, [list]: many(11) }, 10))).toBe('header_invalid');
      bad.push(
        { ...empty, [list]: [key, key] },
        { ...empty, [list]: [{ ...key, public_key: b64uEncode(new Uint8Array(64)) }] },
        { ...empty, [list]: [{ ...key, public_key: b64uEncode(new Uint8Array(65)) }] },
        { ...empty, [list]: [{ ...key, created_at: 'today' }] },
        { ...empty, [list]: [{ ...key, name: 'mine' }] },
        { ...empty, [list]: many(101) },
        { ...empty, [list]: 'none' },
        { ...empty, [list]: [{ ...key, credential_id: '' }] },
        { ...empty, [list]: [{ ...key, credential_id: b64uEncode(new Uint8Array(1024)) }] },
      );
    }
    for (const body of bad) {
      expect(await codeOf(() => approvalKeysOf(body))).toBe('header_invalid');
    }
  });

  it('offers the sign-in passkeys first in the order of the hub, then the dedicated keys, each with its kind', async () => {
    const { hub, auth, request, login, user } = await signedIn();
    const point = async () => {
      const pair = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign']);
      return b64uEncode(new Uint8Array(await crypto.subtle.exportKey('raw', pair.publicKey)));
    };
    user.signInKeys = [
      { id: login.credentialId, point: await point() },
      { id: 'b2xkZXI', point: await point() },
    ];
    user.signInUnusable = 2;
    // nothing is registered for a sign-in passkey: it is there with the first read
    const sent = hub.log.length;
    expect((await loadApprovalKeys(request)).keys.map((key) => key.credentialId)).toEqual([
      login.credentialId,
      'b2xkZXI',
    ]);
    expect(hub.log.slice(sent)).toHaveLength(1);
    const dedicated = await enrollApprovalKey(request, auth, RP, 'this-device', [login.credentialId]);
    const found = await loadApprovalKeys(request);
    expect(found.keys.map((key) => [key.kind, key.credentialId])).toEqual([
      ['sign-in', login.credentialId],
      ['sign-in', 'b2xkZXI'],
      ['dedicated', dedicated],
    ]);
    expect(found.signInUnusable).toBe(2);
    // the operator's data of a sign-in passkey has the form of every other key
    const own = b64uDecode(user.signInKeys[0]!.point);
    expect(found.keys[0]!.fingerprint).toBe(await fingerprint(skKeyBlob(own, RP)));
    expect(found.keys[0]!.line).toBe(allowedSignersLine(own, RP));
  });

  it('reads ten keys with the chosen one in front, and every page of the full list', async () => {
    const pair = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign']);
    const public_key = b64uEncode(new Uint8Array(await crypto.subtle.exportKey('raw', pair.publicKey)));
    const keys = (kind: number, count: number) =>
      Array.from({ length: count }, (_, index) => ({
        credential_id: b64uEncode(new Uint8Array([kind, index])),
        public_key,
        created_at: '2026-12-19T10:00:00.000Z',
      }));
    const held = { rpId: RP, signIn: keys(1, 190), dedicated: keys(2, 20), unusable: 0 };
    const sent: string[] = [];
    const request = async (_method: string, target: string) => {
      sent.push(target.split('?')[1]!);
      return keysAnswer(held, target);
    };
    const ids = (found: { keys: readonly { credentialId: string }[] }) => found.keys.map((key) => key.credentialId);
    const all = [...held.signIn, ...held.dedicated].map((key) => key.credential_id);
    const ten = await loadApprovalKeys(request);
    expect(ids(ten)).toEqual(all.slice(0, 10));
    expect(ten.total).toBe(210);
    // a dedicated key too stands before the sign-in passkeys once it is chosen; an unknown one changes nothing
    expect(ids(await loadApprovalKeys(request, all[205]))).toEqual([all[205], ...all.slice(0, 9)]);
    expect(ids(await loadApprovalKeys(request, 'dW5rbm93bg'))).toEqual(all.slice(0, 10));
    expect(ids(await loadApprovalKeys(request, all[150], 1))).toEqual([all[150]]);
    expect(sent).toEqual([
      'limit=10',
      `limit=10&first=${all[205]}`,
      'limit=10&first=dW5rbm93bg',
      `limit=1&first=${all[150]}`,
    ]);
    sent.length = 0;
    const read: number[] = [];
    const every = await loadEveryKey(request, (count) => void read.push(count));
    expect(ids(every)).toEqual(all);
    expect(every.total).toBe(210);
    expect(sent).toEqual(['limit=100', 'limit=100&after=k100', 'limit=100&after=k200']);
    // the number read so far, whenever a further page follows
    expect(read).toEqual([100, 200]);

    // a page of nothing but passkeys that cannot approve is read past; both numbers are the hub's, final on every page
    const page = (answer: Record<string, unknown>) => ({
      ...keysAnswer({ ...held, signIn: [], dedicated: [] }),
      ...answer,
    });
    const past = async (_method: string, target: string) =>
      target.includes('after=')
        ? page({ sign_in_passkeys: keys(1, 1), sign_in_unusable: 11, total: 1 })
        : page({ sign_in_unusable: 11, total: 1, next_after: 'k10' });
    for (const found of [await loadApprovalKeys(past), await loadEveryKey(past)]) {
      expect(ids(found)).toEqual([all[0]]);
      expect(found.signInUnusable).toBe(11);
      expect(found.total).toBe(1);
    }
    // a passkey that cannot approve takes no key's place among the ten: the key after it is read as well
    const asked: string[] = [];
    const nine = keys(1, 9);
    const mixed = (more: string | null) => async (_method: string, target: string) => {
      asked.push(target.split('?')[1]!);
      const numbers = { sign_in_unusable: 1, total: more === null ? 10 : 11 };
      return target.includes('after=')
        ? page({ ...numbers, approval_passkeys: keys(2, 1), next_after: more })
        : page({ ...numbers, sign_in_passkeys: nine, next_after: 'k10' });
    };
    const last = keys(2, 1)[0]!.credential_id;
    const whole = await loadApprovalKeys(mixed(null));
    expect(ids(whole)).toEqual([...all.slice(0, 9), last]);
    expect([whole.signInUnusable, whole.total]).toEqual([1, 10]);
    expect(asked).toEqual(['limit=10', 'limit=1&after=k10']);
    // with a further key behind them the total says so, and "Show all" leads to it
    expect((await loadApprovalKeys(mixed('k11'))).total).toBe(11);
    // a list that never ends or names a key twice is no list
    const round = async () => page({ next_after: 'k1' });
    expect(await codeOf(() => loadEveryKey(round))).toBe('header_invalid');
    expect(await codeOf(() => loadApprovalKeys(round))).toBe('header_invalid');
    const twice = async (_method: string, target: string) =>
      page({ sign_in_passkeys: keys(1, 1), total: 2, next_after: target.includes('after=') ? null : 'k1' });
    expect(await codeOf(() => loadEveryKey(twice))).toBe('header_invalid');
  });

  it('checks every member of the options and of the excluded keys', () => {
    const descriptor = { type: 'public-key', id: 'a2V5' };
    const ok = (options: Record<string, unknown>) => approvalCreationOptions(options, RP);
    const { attestation: _a, excludeCredentials: _e, ...minimal } = hubOptions();
    expect(ok(minimal).excludeCredentials).toEqual([]);
    expect(
      ok({ ...hubOptions(), authenticatorSelection: { residentKey: 'required', userVerification: 'required' } })
        .authenticatorSelection,
    ).toEqual({ residentKey: 'required', requireResidentKey: true, userVerification: 'required' });
    const transports = ok({ ...hubOptions(), excludeCredentials: [{ ...descriptor, transports: ['usb', 'hybrid'] }] });
    expect(transports.excludeCredentials![0]!.transports).toEqual(['usb', 'hybrid']);
    expect(
      ok({ ...hubOptions(), excludeCredentials: [descriptor] }).excludeCredentials![0]!.transports,
    ).toBeUndefined();
    const bad: unknown[] = [
      null,
      [],
      { ...hubOptions(), timeout: 60000 },
      { ...hubOptions(), pubKeyCredParams: { type: 'public-key', alg: -7 } },
      { ...hubOptions(), authenticatorSelection: null },
      { ...hubOptions(), authenticatorSelection: { residentKey: 'required', userVerification: 'required', x: 1 } },
      {
        ...hubOptions(),
        authenticatorSelection: { residentKey: 'required', userVerification: 'required', requireResidentKey: false },
      },
      { ...hubOptions(), excludeCredentials: {} },
      { ...hubOptions(), excludeCredentials: Array.from({ length: 21 }, () => descriptor) },
      { ...hubOptions(), excludeCredentials: [null] },
      { ...hubOptions(), excludeCredentials: [{ ...descriptor, name: 'x' }] },
      { ...hubOptions(), excludeCredentials: [{ ...descriptor, type: 'password' }] },
      { ...hubOptions(), excludeCredentials: [{ ...descriptor, id: '' }] },
      { ...hubOptions(), excludeCredentials: [{ ...descriptor, id: b64uEncode(new Uint8Array(1024)) }] },
      { ...hubOptions(), excludeCredentials: [{ ...descriptor, transports: 'usb' }] },
      { ...hubOptions(), excludeCredentials: [{ ...descriptor, transports: ['carrier-pigeon'] }] },
    ];
    for (const options of bad) {
      expect(() => approvalCreationOptions(options, RP)).toThrow(CryptoError);
    }
  });

  it('refuses a register/begin answer that is no object', async () => {
    const { hub, auth, request, login } = await signedIn();
    hub.override.set(BEGIN, () => null);
    expect(await codeOf(() => enrollApprovalKey(request, auth, RP, 'this-device', [login.credentialId]))).toBe(
      'header_invalid',
    );
    hub.override.set(BEGIN, () => ({ ceremony_id: 7, options: hubOptions() }));
    expect(await codeOf(() => enrollApprovalKey(request, auth, RP, 'this-device', [login.credentialId]))).toBe(
      'header_invalid',
    );
    hub.override.set(FINISH, () => null);
    hub.override.delete(BEGIN);
    expect(await codeOf(() => enrollApprovalKey(request, auth, RP, 'this-device', [login.credentialId]))).toBe(
      'header_invalid',
    );
  });

  it('rebuilds the checked options and asks a roaming authenticator only on another device', () => {
    const options = approvalCreationOptions(hubOptions(), RP);
    expect(options.extensions).toBeUndefined();
    expect(keyPlaceOptions(options, 'this-device')).toBe(options);
    expect(keyPlaceOptions(options, 'other-device')).toMatchObject({
      authenticatorSelection: { authenticatorAttachment: 'cross-platform', userVerification: 'required' },
      hints: ['security-key', 'hybrid'],
    });
  });
});
