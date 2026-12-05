// The throwaway TLS certificate of `npm run local` (docs/platform/runbooks/local-development-and-tests.md section 4):
// self-signed for the hub's host name, created once with `openssl` in the local state directory (never in the
// repository) and reused while it is valid. Chrome accepts it only through its SPKI hash
// (`--ignore-certificate-errors-spki-list`, local/chrome.ts), so nothing is added to a trust store.
import { execFileSync } from 'node:child_process';
import { createHash, createPrivateKey, X509Certificate } from 'node:crypto';
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

export const HUB_HOST = 'agent.dfx.swiss';
export const CERT_DAYS = 365;
/** A certificate that expires within this time is replaced. */
export const RENEW_BEFORE_MS = 7 * 24 * 60 * 60 * 1000;

export interface LocalCertificate {
  readonly key: string;
  readonly cert: string;
  /** base64 SHA-256 of the DER SubjectPublicKeyInfo, the value Chrome's SPKI list takes. */
  readonly spki: string;
  /** Whether this call created the certificate (false: an existing one was reused). */
  readonly created: boolean;
}

/** Runs a program with arguments and throws when it fails. */
export type Run = (file: string, args: readonly string[]) => void;

export const runProgram: Run = (file, args) => void execFileSync(file, args, { stdio: 'pipe' });

/** The `openssl req` configuration: a leaf certificate for `host` that Chrome accepts as a server certificate. */
export function opensslConfig(host: string): string {
  return [
    '[req]',
    'prompt = no',
    'distinguished_name = dn',
    'x509_extensions = ext',
    '[dn]',
    `CN = ${host}`,
    '[ext]',
    `subjectAltName = DNS:${host}`,
    'basicConstraints = critical, CA:FALSE',
    'keyUsage = critical, digitalSignature, keyEncipherment',
    'extendedKeyUsage = serverAuth',
    '',
  ].join('\n');
}

export function spkiHash(certPem: string): string {
  const der = new X509Certificate(certPem).publicKey.export({ type: 'spki', format: 'der' });
  return createHash('sha256').update(der).digest('base64');
}

/** Whether `certPem` with `keyPem` serves `host` at `now`: parseable, matching, naming the host and not expiring. */
export function usable(certPem: string, keyPem: string, host: string, now: number): boolean {
  try {
    const cert = new X509Certificate(certPem);
    return (
      cert.checkPrivateKey(createPrivateKey(keyPem)) &&
      cert.checkHost(host) === host &&
      Date.parse(cert.validFrom) <= now &&
      Date.parse(cert.validTo) - RENEW_BEFORE_MS > now
    );
  } catch {
    return false;
  }
}

export interface CertificateOptions {
  readonly now?: number;
  readonly run?: Run;
  readonly openssl?: string;
}

/** The certificate in `dir` (`key.pem`, `cert.pem`); creates it when it is missing or no longer usable. */
export function ensureCertificate(dir: string, options: CertificateOptions = {}): LocalCertificate {
  // read at each check: a certificate created now starts in the second openssl ran
  const now = () => options.now ?? Date.now();
  const keyPath = join(dir, 'key.pem');
  const certPath = join(dir, 'cert.pem');
  const read = () =>
    existsSync(keyPath) && existsSync(certPath)
      ? { key: readFileSync(keyPath, 'utf8'), cert: readFileSync(certPath, 'utf8') }
      : null;
  const existing = read();
  if (existing && usable(existing.cert, existing.key, HUB_HOST, now())) {
    return { ...existing, spki: spkiHash(existing.cert), created: false };
  }
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  const config = join(dir, 'openssl.cnf');
  writeFileSync(config, opensslConfig(HUB_HOST));
  (options.run ?? runProgram)(options.openssl ?? 'openssl', [
    'req',
    '-x509',
    '-newkey',
    'rsa:2048',
    '-nodes',
    '-keyout',
    keyPath,
    '-out',
    certPath,
    '-days',
    String(CERT_DAYS),
    '-config',
    config,
  ]);
  const created = read();
  if (!created || !usable(created.cert, created.key, HUB_HOST, now())) {
    throw new Error(`openssl did not create a usable certificate for ${HUB_HOST} in ${dir}`);
  }
  chmodSync(keyPath, 0o600);
  return { ...created, spki: spkiHash(created.cert), created: true };
}
