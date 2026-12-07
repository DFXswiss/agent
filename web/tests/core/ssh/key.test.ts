// The key of a connection (`core/ssh/key.ts`): made in the page, its private part cannot be read out.
import { describe, expect, it } from 'vitest';
import { concat, toHex } from '../../../src/core/encoding/bytes';
import { subtle } from '../../../src/core/crypto/subtle';
import { SSH_KEY_RE } from '../../../src/core/requests/bodies';
import { connectionKey, KEY_TYPE, publicBlob } from '../../../src/core/ssh/key';
import { Reader, SshError, string } from '../../../src/core/ssh/wire';

const line = (blob: Uint8Array): string => `${KEY_TYPE} ${btoa(String.fromCharCode(...blob))}`;

describe('connectionKey', () => {
  it('makes a fresh Ed25519 key whose private part never leaves the page', async () => {
    const key = await connectionKey();
    expect(key.privateKey.type).toBe('private');
    expect(key.privateKey.extractable).toBe(false);
    for (const format of ['pkcs8', 'jwk', 'raw'] as const) {
      await expect(subtle.exportKey(format, key.privateKey)).rejects.toThrow();
    }
    // the line is the form the device request and the guest take
    expect(key.line).toMatch(SSH_KEY_RE);
    const fields = new Reader(key.blob);
    expect(fields.text()).toBe(KEY_TYPE);
    const raw = fields.string();
    fields.end();
    expect(raw).toHaveLength(32);
    expect(toHex(publicBlob(key.line))).toBe(toHex(key.blob));
    // the private key signs what the public key verifies
    const signature = await subtle.sign({ name: 'Ed25519' }, key.privateKey, new Uint8Array([1, 2, 3]));
    const imported = await subtle.importKey('raw', new Uint8Array(raw), { name: 'Ed25519' }, false, ['verify']);
    expect(await subtle.verify({ name: 'Ed25519' }, imported, signature, new Uint8Array([1, 2, 3]))).toBe(true);
    expect((await connectionKey()).line).not.toBe(key.line);
  });
});

describe('publicBlob', () => {
  it('refuses everything that is not an Ed25519 public line', async () => {
    const key = await connectionKey();
    const renamed = concat(string('ssh-ed25518'), key.blob.subarray(15));
    const short = concat(string(KEY_TYPE), string(new Uint8Array(31)), new Uint8Array(1));
    const long = concat(string(KEY_TYPE), new Uint8Array([0, 0, 0, 33]), new Uint8Array(32));
    for (const text of [
      '',
      `${key.line} comment`,
      key.line.replace('ssh-ed25519', 'ssh-rsa'),
      `${KEY_TYPE} ${'A'.repeat(67)}=`,
      line(renamed),
      line(short),
      line(long),
    ]) {
      expect(() => publicBlob(text), text).toThrow(new SshError('host_key'));
    }
  });
});
