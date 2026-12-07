// The client side of the sign-in methods (ADR-563, 04-crypto.md sections 3, 4.1 and 4.17) beyond the shared vectors:
// a full OPAQUE registration and login against the library's own server half, the refusals of the client steps, the
// slot names of the sign-in methods and the slot keys.
import { describe, expect, it, vi } from 'vitest';
import { b64uDecode, b64uEncode } from '../../../src/core/encoding/b64u';
import * as bundle from '../../../src/core/crypto/bundle';
import { CryptoError } from '../../../src/core/crypto/errors';
import * as kdf from '../../../src/core/crypto/kdf';
import * as opaque from '../../../src/core/crypto/opaque';
import { Secret } from '../../../src/core/crypto/secret';

const USER = '0192f3a0-0000-7000-8000-000000000003';
const RECORD_ID = '0192f3a0-0000-7000-8000-000000000001';
const KEY_ID = '0192f3a0-0000-7000-8000-00000000000a';

async function code(run: () => unknown): Promise<string | null> {
  try {
    await run();
  } catch (error) {
    if (error instanceof CryptoError) return error.code;
    throw error;
  }
  return null;
}

describe('OPAQUE client', () => {
  it('registers and logs in against the server half of the library', async () => {
    const lib = await opaque.library();
    expect(await opaque.library()).toBe(lib);
    const setup = lib.server.createSetup();
    const identity = opaque.passwordIdentity('Alice@Example.org');
    const userIdentifier = opaque.recordIdentifier(RECORD_ID);
    const password = `Gr${String.fromCharCode(0xfc)}ne Wiese`;
    const started = await opaque.startRegistration(password.normalize('NFD'));
    expect(started.message.length).toBe(opaque.WIRE_BYTES.registration_request);
    const { registrationResponse } = lib.server.createRegistrationResponse({
      serverSetup: setup,
      userIdentifier,
      registrationRequest: b64uEncode(started.message),
    });
    const registered = await opaque.finishRegistration(
      started.state,
      password,
      b64uDecode(registrationResponse),
      identity,
    );
    expect(registered.record.length).toBe(opaque.WIRE_BYTES.registration_record);
    expect(registered.exportKey.length).toBe(kdf.EXPORT_KEY_BYTES);
    const login = await opaque.startLogin(password);
    const server = lib.server.startLogin({
      serverSetup: setup,
      userIdentifier,
      registrationRecord: b64uEncode(registered.record),
      startLoginRequest: b64uEncode(login.message),
      identifiers: { client: identity, server: opaque.SERVER_IDENTITY },
    });
    const done = await opaque.finishLogin(login.state, password, b64uDecode(server.loginResponse), identity);
    expect(done.exportKey.reveal(b64uEncode)).toBe(registered.exportKey.reveal(b64uEncode));
    const finished = lib.server.finishLogin({
      serverLoginState: server.serverLoginState,
      finishLoginRequest: b64uEncode(done.ke3),
      identifiers: { client: identity, server: opaque.SERVER_IDENTITY },
    });
    expect(finished.sessionKey).toBe(done.sessionKey.reveal(b64uEncode));
    expect(await code(() => opaque.finishLogin(login.state, 'wrong', b64uDecode(server.loginResponse), identity))).toBe(
      'decrypt_failed',
    );
  });

  it('loads the library again after a failed load', async () => {
    vi.resetModules();
    const fresh = await import('../../../src/core/crypto/opaque');
    const load = vi.spyOn(fresh.loader, 'load').mockRejectedValueOnce(new Error('chunk offline'));
    await expect(fresh.library()).rejects.toThrow('chunk offline');
    const lib = await fresh.library();
    expect(typeof lib.client.startLogin).toBe('function');
    expect(await fresh.library()).toBe(lib);
    expect(load).toHaveBeenCalledTimes(2);
    load.mockRestore();
  });

  it('refuses malformed states and messages', async () => {
    const started = await opaque.startLogin('pw');
    expect(await code(() => opaque.finishLogin('not a state', 'pw', new Uint8Array(320), 'x'))).toBe('header_invalid');
    expect(await code(() => opaque.finishLogin(started.state, 'pw', new Uint8Array(319), 'x'))).toBe('header_invalid');
    expect(await code(() => opaque.finishRegistration('not a state', 'pw', new Uint8Array(64), 'x'))).toBe(
      'header_invalid',
    );
    expect(await code(() => opaque.passphraseIdentity(new Uint8Array(0)))).toBe('header_invalid');
    expect(await code(() => opaque.recordIdentifier('record'))).toBe('header_invalid');
    expect(opaque.passphraseIdentity(new Uint8Array([0xfb, 0xff]))).toBe(
      'agent.dfx.swiss/v1/opaque-cid\0passphrase\0-_8',
    );
  });

  it('refuses no text, an empty password and a lone surrogate in every client step', async () => {
    const decomposed = `u${String.fromCharCode(0x308)}`;
    expect(opaque.passwordText(decomposed)).toBe(String.fromCharCode(0xfc));
    // real states and messages, so that only the password can make a finish step fail
    const lib = await opaque.library();
    const setup = lib.server.createSetup();
    const identity = opaque.passwordIdentity('alice@example.org');
    const userIdentifier = opaque.recordIdentifier(RECORD_ID);
    const registration = await opaque.startRegistration('pw');
    const response = b64uDecode(
      lib.server.createRegistrationResponse({
        serverSetup: setup,
        userIdentifier,
        registrationRequest: b64uEncode(registration.message),
      }).registrationResponse,
    );
    const registered = await opaque.finishRegistration(registration.state, 'pw', response, identity);
    const login = await opaque.startLogin('pw');
    const ke2 = b64uDecode(
      lib.server.startLogin({
        serverSetup: setup,
        userIdentifier,
        registrationRecord: b64uEncode(registered.record),
        startLoginRequest: b64uEncode(login.message),
        identifiers: { client: identity, server: opaque.SERVER_IDENTITY },
      }).loginResponse,
    );
    const steps: ((password: string) => Promise<unknown>)[] = [
      (password) => opaque.startRegistration(password),
      (password) => opaque.finishRegistration(registration.state, password, response, identity),
      (password) => opaque.startLogin(password),
      (password) => opaque.finishLogin(login.state, password, ke2, identity),
    ];
    for (const step of steps) expect(await code(() => step('pw'))).toBeNull();
    const bad = [7, '', `pw${String.fromCharCode(0xd800)}!`, String.fromCharCode(0xdc00)] as unknown as string[];
    for (const step of steps) {
      for (const password of bad) expect(await code(() => step(password))).toBe('header_invalid');
    }
  });

  it('normalises and refuses handles', async () => {
    const handle = `${String.fromCharCode(0x3000)}Alice@EXAMPLE.org${String.fromCharCode(0xfeff)}`;
    expect(opaque.normalizeHandle(handle)).toBe('alice@example.org');
    for (const text of [7, 'a@b@c.de', 'a@' + 'b'.repeat(249) + '.org', `a@b.c${String.fromCharCode(0xd800)}`]) {
      expect(await code(() => opaque.normalizeHandle(text))).toBe('header_invalid');
    }
  });
});

describe('slots and keys of the sign-in methods', () => {
  it('names the slots', async () => {
    expect(bundle.passphraseSlot(new Uint8Array([1]))).toBe('passphrase:AQ');
    expect(bundle.keySlot(KEY_ID)).toBe(`key:${KEY_ID}`);
    for (const slot of ['password', 'recovery', 'passkey:AQ', 'passphrase:AQ', `key:${KEY_ID}`]) {
      expect(bundle.checkSlot(slot)).toBe(slot);
    }
    for (const slot of ['passphrase:', 'key:', `key:${KEY_ID.toUpperCase()}`, 'email', 7]) {
      expect(await code(() => bundle.checkSlot(slot))).toBe('header_invalid');
    }
    expect(await code(() => bundle.passphraseSlot(new Uint8Array(0)))).toBe('header_invalid');
    const kek = await kdf.kekPassword(Secret.of(new Uint8Array(64)), USER);
    expect(await code(() => bundle.openBundle(kek, USER, `key:${KEY_ID}`, 'AAAA'))).toBe('header_invalid');
  });

  it('refuses malformed slot keys', async () => {
    const exportKey = Secret.of(new Uint8Array(64));
    expect(await code(() => kdf.kekPassword(Secret.of(new Uint8Array(32)), USER))).toBe('header_invalid');
    expect(await code(() => kdf.kekPassword(exportKey, 'user'))).toBe('header_invalid');
    expect(await code(() => kdf.kekPassphrase(exportKey, USER, new Uint8Array(0)))).toBe('header_invalid');
    expect(await code(() => kdf.bindKey(exportKey, 'ceremony'))).toBe('header_invalid');
  });
});
