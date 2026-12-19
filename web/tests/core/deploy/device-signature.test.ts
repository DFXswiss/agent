// The device's own Ed25519 signatures (ADR-849 sections 3.1 and 3.2, `core/deploy/sshsig.ts`): signatures that
// `ssh-keygen -Y sign` made (the fixture `fixtures/deploy/release-mailbox.json`, built with OpenSSH and the device
// client `deploy_mailbox.py` of DFXServer/server at bd70587), the key line and both fingerprints, and every refusal.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import * as sshsig from '../../../src/core/deploy/sshsig';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { concat, utf8 } from '../../../src/core/encoding/bytes';
import { WEB_DIR } from '../../helpers';
import { codeOf } from '../crypto/helpers';
import { armor, device, sshsigBlob } from './world';

const FIXTURE = JSON.parse(readFileSync(join(WEB_DIR, 'tests/fixtures/deploy/release-mailbox.json'), 'utf8'));
const TEXT = utf8(FIXTURE.text);
const DEVICE = sshsig.parseEd25519Line(FIXTURE.device_sig);

describe('signatures of ssh-keygen', () => {
  it('verifies the device signature with sha512 and sha256', async () => {
    await sshsig.verifyDeviceSignature(FIXTURE.sig_sha512, TEXT, sshsig.NS_PROPOSAL, DEVICE);
    await sshsig.verifyDeviceSignature(FIXTURE.sig_sha256, TEXT, sshsig.NS_PROPOSAL, DEVICE);
    expect(sshsig.parseSshsig(FIXTURE.sig_sha256).hash).toBe('sha256');
  });

  it('refuses another key, another namespace and another text', async () => {
    const refused = (sig: string, text = TEXT, ns = sshsig.NS_PROPOSAL) =>
      codeOf(() => sshsig.verifyDeviceSignature(sig, text, ns, DEVICE));
    expect(await refused(FIXTURE.sig_other_key)).toBe('signature_invalid');
    expect(await refused(FIXTURE.sig_other_namespace)).toBe('signature_invalid');
    // the same signature holds in its own namespace only
    expect(await refused(FIXTURE.sig_other_namespace, TEXT, sshsig.NS_STATUS)).toBe('none');
    expect(await refused(FIXTURE.sig_sha512, utf8(`${FIXTURE.text}x`))).toBe('signature_invalid');
  });
});

describe('keys and fingerprints', () => {
  it('reads a key line with and without a comment, and prints both fingerprints', async () => {
    const one = await device('one');
    expect(sshsig.parseEd25519Line(one.line)).toEqual(one.sig.publicKey);
    expect(sshsig.parseEd25519Line(one.line.replace(/ root@device$/, ''))).toEqual(one.sig.publicKey);
    expect(await sshsig.fingerprint(sshsig.ed25519KeyBlob(one.sig.publicKey))).toMatch(/^SHA256:[A-Za-z0-9+/]{43}$/);
    // X25519: SHA256 and standard base64 without padding of the raw 32 bytes (the installer's form)
    expect(await sshsig.x25519Fingerprint(b64uDecode(FIXTURE.reader_kem))).toMatch(/^SHA256:[A-Za-z0-9+/]{43}$/);
  });

  it.each([
    ['another type', `ssh-rsa ${'A'.repeat(68)}`],
    ['no key', 'ssh-ed25519'],
    ['bad base64', 'ssh-ed25519 AAAA=AAA'],
    ['non-canonical base64', 'ssh-ed25519 AB=='],
  ])('refuses a key line with %s', async (_name, line) => {
    expect(await codeOf(() => sshsig.parseEd25519Line(line))).toBe('header_invalid');
  });

  it('refuses a key blob of another type, of a short key and with trailing bytes', async () => {
    const str = (raw: Uint8Array) => concat(new Uint8Array([0, 0, 0, raw.length]), raw);
    const line = (blob: Uint8Array) => `ssh-ed25519 ${sshsig.b64(blob)}`;
    const key = new Uint8Array(32).fill(1);
    for (const blob of [
      concat(str(utf8('ssh-ed25518')), str(key)),
      concat(str(utf8('ssh-ed25519')), str(key.subarray(1))),
      concat(str(utf8('ssh-ed25519')), str(key), new Uint8Array(1)),
      concat(str(utf8('ssh-ed2551é'))),
    ]) {
      expect(await codeOf(() => sshsig.parseEd25519Line(line(blob)))).toBe('header_invalid');
    }
    expect(await codeOf(() => sshsig.ed25519KeyBlob(new Uint8Array(31)))).toBe('header_invalid');
    expect(await codeOf(() => sshsig.x25519Fingerprint(new Uint8Array(31)))).toBe('header_invalid');
  });
});

describe('the armored form', () => {
  it('reads the blob between the armor lines, also with surrounding line feeds', async () => {
    const one = await device();
    const sig = await one.sign('text\n');
    expect(sshsig.armoredBlob(`\n${sig}\n`)).toEqual(sshsig.armoredBlob(sig));
  });

  it.each([
    ['too large', 'x'.repeat(16385), 'size_exceeded'],
    ['no armor', 'AAAA\nAAAA\nAAAA', 'header_invalid'],
    ['no end', '-----BEGIN SSH SIGNATURE-----\nAAAA\nAAAA', 'header_invalid'],
    ['only the armor', '-----BEGIN SSH SIGNATURE-----\n-----END SSH SIGNATURE-----', 'header_invalid'],
    ['no base64', '-----BEGIN SSH SIGNATURE-----\n!!!!\n-----END SSH SIGNATURE-----', 'header_invalid'],
    ['bad length', '-----BEGIN SSH SIGNATURE-----\nAAAAA\n-----END SSH SIGNATURE-----', 'header_invalid'],
  ])('refuses an armor with %s', async (_name, text, code) => {
    expect(await codeOf(() => sshsig.armoredBlob(text))).toBe(code);
  });
});

describe('the SSHSIG blob of a device signature', () => {
  it.each([
    ['another magic', { magic: utf8('SSHSIH') }],
    ['another version', { version: 2 }],
    ['a reserved value', { reserved: 'x' }],
    ['another hash', { hash: 'sha384' }],
    ['a namespace outside ASCII', { namespace: new Uint8Array([0xc3, 0xa9]) }],
    ['trailing bytes', { tail: new Uint8Array(1) }],
  ])('refuses a blob with %s as header_invalid', async (_name, parts) => {
    const one = await device();
    const sig = await one.sign('text\n', sshsig.NS_PROPOSAL, 'sha512', parts);
    expect(
      await codeOf(() => sshsig.verifyDeviceSignature(sig, utf8('text\n'), sshsig.NS_PROPOSAL, one.sig.publicKey)),
    ).toBe('header_invalid');
  });

  it('refuses a truncated blob', async () => {
    const blob = sshsigBlob({
      magic: utf8('SSHSIG'),
      version: 1,
      keyBlob: new Uint8Array(0),
      namespace: '',
      reserved: '',
      hash: 'sha512',
      inner: new Uint8Array(0),
    });
    expect(await codeOf(() => sshsig.parseSshsig(armor(blob.subarray(0, blob.length - 2))))).toBe('header_invalid');
  });

  it('refuses another inner type, an inner signature with trailing bytes and a wrong signature', async () => {
    const one = await device();
    const str = (raw: Uint8Array | string) => {
      const bytes = typeof raw === 'string' ? utf8(raw) : raw;
      return concat(new Uint8Array([0, 0, 0, bytes.length]), bytes);
    };
    for (const [inner, code] of [
      [concat(str('ssh-rsa'), str(new Uint8Array(64))), 'signature_invalid'],
      [concat(str('ssh-ed25519'), str(new Uint8Array(64)), new Uint8Array(1)), 'header_invalid'],
      [concat(str('ssh-ed25519'), str(new Uint8Array(64))), 'signature_invalid'],
    ] as const) {
      const sig = await one.sign('text\n', sshsig.NS_PROPOSAL, 'sha512', { inner });
      expect(
        await codeOf(() => sshsig.verifyDeviceSignature(sig, utf8('text\n'), sshsig.NS_PROPOSAL, one.sig.publicKey)),
      ).toBe(code);
    }
  });
});
