// The certificate of `npm run local` (local/cert.ts): created once with openssl, reused while usable, replaced when
// broken or not matching, and its SPKI hash as Chrome computes it.
import { createHash, createPublicKey, X509Certificate } from 'node:crypto';
import { readFileSync, statSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  CERT_DAYS,
  ensureCertificate,
  HUB_HOST,
  opensslConfig,
  RENEW_BEFORE_MS,
  runProgram,
  spkiHash,
  usable,
} from '../../local/cert.ts';
import { scratch, testCertificate } from './local-helpers';

const DAY = 24 * 60 * 60 * 1000;

describe('local certificate', () => {
  it('creates a certificate for the hub host once and reuses it', () => {
    const dir = join(scratch('local-cert'), 'tls');
    const first = ensureCertificate(dir);
    expect(first.created).toBe(true);
    const cert = new X509Certificate(first.cert);
    expect(cert.checkHost(HUB_HOST)).toBe(HUB_HOST);
    expect(cert.checkHost('example.org')).toBeUndefined();
    expect(cert.ca).toBe(false);
    expect(Date.parse(cert.validTo) - Date.parse(cert.validFrom)).toBeGreaterThanOrEqual((CERT_DAYS - 1) * DAY);
    expect(statSync(join(dir, 'key.pem')).mode & 0o777).toBe(0o600);
    expect(statSync(dir).mode & 0o777).toBe(0o700);
    const again = ensureCertificate(dir, { run: () => expect.unreachable('openssl must not run again') });
    expect(again).toEqual({ ...first, created: false });
  });

  it('computes the SPKI hash of the public key (the value of Chrome --ignore-certificate-errors-spki-list)', () => {
    const tls = testCertificate();
    const der = createPublicKey(tls.key).export({ type: 'spki', format: 'der' });
    expect(tls.spki).toBe(createHash('sha256').update(der).digest('base64'));
    expect(spkiHash(tls.cert)).toBe(tls.spki);
  });

  it('replaces a broken certificate and one whose key does not match', () => {
    const dir = scratch('local-cert-replace');
    const first = ensureCertificate(dir);
    writeFileSync(join(dir, 'cert.pem'), 'broken');
    const second = ensureCertificate(dir);
    expect(second.created).toBe(true);
    expect(second.cert).not.toBe(first.cert);
    writeFileSync(join(dir, 'key.pem'), testCertificate().key);
    expect(ensureCertificate(dir).created).toBe(true);
  });

  it('judges validity, host and the renewal window', () => {
    const { cert, key } = testCertificate();
    const x509 = new X509Certificate(cert);
    const from = Date.parse(x509.validFrom);
    const to = Date.parse(x509.validTo);
    expect(usable(cert, key, HUB_HOST, from + DAY)).toBe(true);
    expect(usable(cert, key, HUB_HOST, from - DAY)).toBe(false);
    expect(usable(cert, key, HUB_HOST, to - RENEW_BEFORE_MS + 1)).toBe(false);
    expect(usable(cert, key, 'example.org', from + DAY)).toBe(false);
    expect(usable(cert, 'no key', HUB_HOST, from + DAY)).toBe(false);
  });

  it('refuses when openssl leaves no usable certificate', () => {
    const dir = scratch('local-cert-fail');
    expect(() => ensureCertificate(dir, { run: () => {} })).toThrow(
      `openssl did not create a usable certificate for ${HUB_HOST}`,
    );
    const { cert, key } = testCertificate();
    const late = Date.parse(new X509Certificate(cert).validTo);
    const copy = (_file: string, args: readonly string[]) => {
      writeFileSync(args[args.indexOf('-keyout') + 1]!, key);
      writeFileSync(args[args.indexOf('-out') + 1]!, cert);
    };
    expect(() => ensureCertificate(dir, { run: copy, now: late })).toThrow('did not create a usable certificate');
  });

  it('calls the named openssl with the configuration it wrote', () => {
    const dir = scratch('local-cert-args');
    const calls: [string, readonly string[]][] = [];
    expect(() =>
      ensureCertificate(dir, { openssl: '/opt/openssl', run: (file, args) => calls.push([file, args]) }),
    ).toThrow();
    expect(calls).toEqual([
      [
        '/opt/openssl',
        [
          'req',
          '-x509',
          '-newkey',
          'rsa:2048',
          '-nodes',
          '-keyout',
          join(dir, 'key.pem'),
          '-out',
          join(dir, 'cert.pem'),
          '-days',
          String(CERT_DAYS),
          '-config',
          join(dir, 'openssl.cnf'),
        ],
      ],
    ]);
    expect(readFileSync(join(dir, 'openssl.cnf'), 'utf8')).toBe(opensslConfig(HUB_HOST));
  });

  it('writes a leaf server certificate configuration', () => {
    expect(opensslConfig('example.org').split('\n')).toEqual([
      '[req]',
      'prompt = no',
      'distinguished_name = dn',
      'x509_extensions = ext',
      '[dn]',
      'CN = example.org',
      '[ext]',
      'subjectAltName = DNS:example.org',
      'basicConstraints = critical, CA:FALSE',
      'keyUsage = critical, digitalSignature, keyEncipherment',
      'extendedKeyUsage = serverAuth',
      '',
    ]);
  });

  it('runs a program and throws when it fails', () => {
    expect(() => runProgram(process.execPath, ['-e', ''])).not.toThrow();
    expect(() => runProgram(process.execPath, ['-e', 'process.exit(3)'])).toThrow();
  });
});
