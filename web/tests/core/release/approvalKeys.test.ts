// The inline enrollment of the release approval keys (`core/release/approvalKeys.ts`, ADR-849 section 5) against the
// simulated hub: enrollment from zero to two distinct keys on one account, the confirmation with a sign-in passkey
// first, the strict check of the hub's creation options before the authenticator is asked, replayed or foreign
// ceremonies, answers that do not belong to the enrollment, and the strict reading of the key list. The hub's own
// checks (attestation, user verification, duplicates, another user's ceremony) are tested in
// `tests/platform/hub/auth/test_approval_passkeys.py`.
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
  opensReleaseFlow,
  releaseKeyCount,
  REQUIRED_KEYS,
} from '../../../src/core/release/approvalKeys';
import { createStore } from '../../../src/core/store';
import { FakeAuthenticator } from '../account/authenticator';
import { CONFIG, HubFailure, ORIGIN, SimHub, T0 } from '../account/hub';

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
    expect(empty).toEqual({ rpId: RP, keys: [] });
    expect(releaseKeyCount(empty.keys)).toBe(0);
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
    expect(one.keys.map((key) => key.credentialId)).toEqual([first]);
    expect(releaseKeyCount(one.keys)).toBe(1);

    // the second key, on a security key or another device; the first is excluded so it cannot land twice
    const second = await enrollApprovalKey(request, auth, RP, 'other-device', [login.credentialId]);
    expect(second).not.toBe(first);
    expect(auth.lastCreate!.excludeCredentials!.map((item) => b64uEncode(item.id as Uint8Array))).toEqual([first]);
    expect(auth.lastCreate!.authenticatorSelection!.authenticatorAttachment).toBe('cross-platform');
    const two = await loadApprovalKeys(request);
    expect(two.keys.map((key) => key.credentialId)).toEqual([first, second]);
    expect(releaseKeyCount(two.keys, 2)).toBe(2);
    expect(releaseKeyCount(two.keys)).toBe(1);
    // each key's public fingerprint and allowed-signers line, as ssh-keygen and the gate read them
    for (const [index, key] of two.keys.entries()) {
      const point = b64uDecode(user.approvalKeys![index]!.point);
      expect(key.fingerprint).toBe(await fingerprint(skKeyBlob(point, RP)));
      expect(key.fingerprint).toMatch(/^SHA256:[A-Za-z0-9+/]{43}$/);
      expect(key.line).toBe(allowedSignersLine(point, RP));
      expect(key.line).toMatch(/^<principal> namespaces="dfx-deploy-prd" sk-ecdsa-sha2-nistp256@openssh\.com /);
    }
    expect(two.keys[0]!.fingerprint).not.toBe(two.keys[1]!.fingerprint);
    // an approval key is never a sign-in passkey
    expect(user.credentials.has(first)).toBe(false);
    expect(user.credentials.has(second)).toBe(false);
  });

  it('counts the same key once, and never more than the keys needed', () => {
    const key = { credentialId: 'a', createdAt: T0, fingerprint: 'SHA256:x', line: 'l', point: new Uint8Array(65) };
    expect(releaseKeyCount([key, { ...key, credentialId: 'b' }], 2)).toBe(1);
    const other = { ...key, credentialId: 'c', fingerprint: 'SHA256:y' };
    const third = { ...key, credentialId: 'd', fingerprint: 'SHA256:z' };
    expect(releaseKeyCount([key, other, third], 2)).toBe(2);
    expect(releaseKeyCount([key, other, third])).toBe(1);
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
    const good = await approvalKeysOf({ rp_id: RP, approval_passkeys: [key] });
    expect(good.keys[0]!.createdAt).toBe(Date.UTC(2026, 11, 19, 10));
    const bad: unknown[] = [
      null,
      { rp_id: RP },
      { rp_id: RP, approval_passkeys: [key], extra: 1 },
      { rp_id: '', approval_passkeys: [] },
      { rp_id: 'hub example', approval_passkeys: [] },
      { rp_id: RP, approval_passkeys: [key, key] },
      { rp_id: RP, approval_passkeys: [{ ...key, public_key: b64uEncode(new Uint8Array(64)) }] },
      { rp_id: RP, approval_passkeys: [{ ...key, public_key: b64uEncode(new Uint8Array(65)) }] },
      { rp_id: RP, approval_passkeys: [{ ...key, created_at: 'today' }] },
      { rp_id: RP, approval_passkeys: [{ ...key, name: 'mine' }] },
      { rp_id: RP, approval_passkeys: Array.from({ length: 21 }, () => key) },
      { rp_id: RP, approval_passkeys: 'none' },
      { rp_id: RP, approval_passkeys: [{ ...key, credential_id: '' }] },
      { rp_id: RP, approval_passkeys: [{ ...key, credential_id: b64uEncode(new Uint8Array(1024)) }] },
    ];
    for (const body of bad) {
      expect(await codeOf(() => approvalKeysOf(body))).toBe('header_invalid');
    }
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
