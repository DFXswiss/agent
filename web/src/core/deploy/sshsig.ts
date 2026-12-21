// The passkey signature format of deploy approvals (ADR-849 section 1), the browser twin of `agent_hub.deploy.sshsig`.
// An approval passkey is an `sk-ecdsa-sha2-nistp256@openssh.com` key whose `application` is the RP ID; the browser
// signs the SSHSIG signed-data blob of the request text as the WebAuthn challenge and wraps the assertion unchanged as
// an SSHSIG of type `webauthn-sk-ecdsa-sha2-nistp256@openssh.com`, which `ssh-keygen -Y verify` and the deploy gate
// accept. `wrapAssertion` refuses with `header_invalid` what OpenSSH or the gate would refuse and with
// `signature_invalid` an assertion whose P-256 signature does not verify, so the page never stores one.
// `verifyDeviceSignature` checks the device's own Ed25519 SSHSIG over a proposal or a status (section 3.2), before the
// page shows a line of it. `verifyApproval` checks an approval signature the approval page counts (section 7): a wrapped
// passkey assertion with WebCrypto, or an Ed25519 SSH key of the agent tool.
import { fail } from '../crypto/errors';
import { ed25519Verify, P256_ORDER, p256VerifyRaw } from '../crypto/keys';
import { sha256, subtle } from '../crypto/subtle';
import { b64uEncode } from '../encoding/b64u';
import { concat, copy, equalBytes, fromUtf8, utf8 } from '../encoding/bytes';

export const NS_PRD = 'dfx-deploy-prd';
export const SK_ECDSA = 'sk-ecdsa-sha2-nistp256@openssh.com';
export const WEBAUTHN_SK = 'webauthn-sk-ecdsa-sha2-nistp256@openssh.com';
export const PRINCIPAL_PLACEHOLDER = '<principal>';
const AUTH_DATA_BYTES = 37;
const ARMOR_LINE = 70;
const FLAG_UP = 0x01;
const FLAG_UV = 0x04;
const FLAG_AT = 0x40;
const FLAG_ED = 0x80;

/** The fields of one WebAuthn assertion as the browser returns them. */
export interface Assertion {
  authenticatorData: Uint8Array;
  clientDataJSON: Uint8Array;
  signature: Uint8Array;
}

/** What a passkey approval is made for: the request text, the passkey's key, the RP ID and the page's origin. */
export interface Approval {
  message: Uint8Array;
  point: Uint8Array;
  application: string;
  origin: string;
}

function u32(value: number): Uint8Array<ArrayBuffer> {
  return new Uint8Array([(value >>> 24) & 255, (value >>> 16) & 255, (value >>> 8) & 255, value & 255]);
}

function string(data: Uint8Array | string): Uint8Array<ArrayBuffer> {
  const raw = typeof data === 'string' ? utf8(data) : data;
  return concat(u32(raw.length), raw);
}

function isAscii(text: string): boolean {
  return /^[\x20-\x7e]*$/.test(text);
}

/** Standard base64 with padding, as OpenSSH writes keys and signatures. */
export function b64(raw: Uint8Array): string {
  return btoa(Array.from(raw, (byte) => String.fromCharCode(byte)).join(''));
}

/** The SSHSIG signed-data blob over `message`; it is the WebAuthn challenge. `hash` is `sha512` (what the browser
 *  signs) or `sha256` (which `ssh-keygen -Y sign` may also write, ADR-849 section 3.2). */
export async function signedData(
  message: Uint8Array,
  namespace: string = NS_PRD,
  hash: SshsigHash = 'sha512',
): Promise<Uint8Array<ArrayBuffer>> {
  if (!namespace) fail('header_invalid');
  const digest = new Uint8Array(await subtle.digest(hash === 'sha512' ? 'SHA-512' : 'SHA-256', copy(message)));
  return concat(utf8('SSHSIG'), string(namespace), string(''), string(hash), string(digest));
}

/** The public key blob of an approval passkey: its 65-byte uncompressed P-256 point and the RP ID. */
export function skKeyBlob(point: Uint8Array, application: string): Uint8Array<ArrayBuffer> {
  if (point.length !== 65 || point[0] !== 0x04 || !application || !isAscii(application)) fail('header_invalid');
  return concat(string(SK_ECDSA), string('nistp256'), string(point), string(application));
}

/** `sk-ecdsa-sha2-nistp256@openssh.com <base64 blob>`. */
export function skKeyLine(point: Uint8Array, application: string): string {
  return `${SK_ECDSA} ${b64(skKeyBlob(point, application))}`;
}

/** The line the settings show for the operators (ADR-849 section 5); they replace the principal by hand. */
export function allowedSignersLine(point: Uint8Array, application: string): string {
  return `${PRINCIPAL_PLACEHOLDER} namespaces="${NS_PRD}" ${skKeyLine(point, application)}`;
}

/** `SHA256:<base64 without padding>` of a public key blob, as `ssh-keygen -l` prints it. */
export async function fingerprint(keyBlob: Uint8Array): Promise<string> {
  return `SHA256:${b64(await sha256(keyBlob)).replace(/=+$/, '')}`;
}

/** The start of a `clientDataJSON` that OpenSSH accepts: type, challenge (b64u) and origin, in this order. */
export function clientDataPrefix(challenge: Uint8Array, origin: string): Uint8Array<ArrayBuffer> {
  return utf8(`{"type":"webauthn.get","challenge":"${b64uEncode(challenge)}","origin":"${origin}"`);
}

/** The two INTEGER values of a strict DER ECDSA signature, each a positive minimal value below the P-256 order. */
function derScalars(der: Uint8Array): [Uint8Array, Uint8Array] | null {
  if (der[0] !== 0x30 || der[1] !== der.length - 2) return null;
  const values: Uint8Array[] = [];
  let at = 2;
  for (const _ of [0, 1]) {
    const size = der[at + 1] ?? 0;
    const value = der.subarray(at + 2, at + 2 + size);
    if (der[at] !== 0x02 || size === 0 || value.length !== size || value[0]! & 0x80) return null;
    if (size > 1 && value[0] === 0 && !(value[1]! & 0x80)) return null;
    const scalar = value.reduce((total, byte) => (total << 8n) | BigInt(byte), 0n);
    if (scalar < 1n || scalar >= P256_ORDER) return null;
    values.push(value);
    at += 2 + size;
  }
  return at === der.length ? [values[0]!, values[1]!] : null;
}

function padded(value: Uint8Array): Uint8Array<ArrayBuffer> {
  const out = new Uint8Array(32);
  const trimmed = value.length === 33 ? value.subarray(1) : value;
  out.set(trimmed, 32 - trimmed.length);
  return out;
}

function checkClientData(clientData: Uint8Array, challenge: Uint8Array, origin: string): void {
  const prefix = clientDataPrefix(challenge, origin);
  if (!equalBytes(clientData.subarray(0, prefix.length), prefix)) fail('header_invalid');
  let parsed: unknown;
  try {
    parsed = JSON.parse(fromUtf8(clientData));
  } catch {
    parsed = null;
  }
  if (typeof parsed !== 'object' || parsed === null || (parsed as { crossOrigin?: unknown }).crossOrigin === true) {
    fail('header_invalid');
  }
}

function armor(blob: Uint8Array): string {
  const text = b64(blob);
  const lines: string[] = [];
  for (let at = 0; at < text.length; at += ARMOR_LINE) lines.push(text.slice(at, at + ARMOR_LINE));
  return `-----BEGIN SSH SIGNATURE-----\n${lines.join('\n')}\n-----END SSH SIGNATURE-----\n`;
}

/**
 * The armored SSHSIG of one assertion over `signedData(message)`, unchanged in every byte, after verifying it.
 * Production only (ADR-849 Q5): the namespace is always `dfx-deploy-prd`.
 */
export async function wrapAssertion(approval: Approval, assertion: Assertion): Promise<string> {
  const { message, point, application, origin } = approval;
  const keyBlob = skKeyBlob(point, application);
  const data = assertion.authenticatorData;
  if (data.length !== AUTH_DATA_BYTES || !equalBytes(data.subarray(0, 32), await sha256(utf8(application)))) {
    fail('header_invalid');
  }
  const flags = data[32]!;
  if (!(flags & FLAG_UP) || !(flags & FLAG_UV) || flags & (FLAG_AT | FLAG_ED)) fail('header_invalid');
  if (!isAscii(origin) || origin.includes('"')) fail('header_invalid');
  checkClientData(assertion.clientDataJSON, await signedData(message), origin);
  const scalars = derScalars(assertion.signature);
  if (scalars === null) fail('header_invalid');
  const [r, s] = scalars;
  const signed = concat(data, await sha256(assertion.clientDataJSON));
  await p256VerifyRaw(point, concat(padded(r), padded(s)), signed);
  const inner = concat(
    string(WEBAUTHN_SK),
    string(concat(string(r), string(s))),
    data.subarray(32, 37),
    string(origin),
    string(assertion.clientDataJSON),
    string(new Uint8Array(0)),
  );
  const head = concat(utf8('SSHSIG'), u32(1), string(keyBlob), string(NS_PRD), string(''));
  return armor(concat(head, string('sha512'), string(inner)));
}

// --- the device's own Ed25519 signatures (ADR-849 sections 3.1 and 3.2) ---

export const SSH_ED25519 = 'ssh-ed25519';
/** The namespaces of the device's texts (ADR-849 section 3.2). */
export const NS_PROPOSAL = 'dfx-deploy-proposal';
export const NS_STATUS = 'dfx-deploy-status';
/** The largest armored signature a reader accepts (the gate's `MAX_SIGNATURE_BYTES`). */
export const MAX_SIGNATURE_BYTES = 16384;
const ARMOR_BEGIN = '-----BEGIN SSH SIGNATURE-----';
const ARMOR_END = '-----END SSH SIGNATURE-----';
const B64 = /^[A-Za-z0-9+/]+={0,2}$/;
const KEY_LINE = /^ssh-ed25519 ([A-Za-z0-9+/]+={0,2})(?: [\x21-\x7e][\x20-\x7e]*)?$/;

/** The hash algorithms an SSHSIG of the device may name. */
export type SshsigHash = 'sha512' | 'sha256';

/** Strict standard base64 (canonical, with padding), `header_invalid` otherwise. */
function fromB64(text: string): Uint8Array<ArrayBuffer> {
  if (!B64.test(text) || text.length % 4 !== 0) fail('header_invalid');
  const raw = Uint8Array.from(atob(text), (char) => char.charCodeAt(0));
  if (b64(raw) !== text) fail('header_invalid');
  return raw;
}

/** A reader of SSH wire strings; every overrun is `header_invalid`. */
class Reader {
  #at = 0;
  readonly raw: Uint8Array;

  constructor(raw: Uint8Array) {
    this.raw = raw;
  }

  bytes(size: number): Uint8Array {
    if (this.#at + size > this.raw.length) fail('header_invalid');
    const out = this.raw.subarray(this.#at, this.#at + size);
    this.#at += size;
    return out;
  }

  u32(): number {
    const [a, b, c, d] = this.bytes(4);
    return ((a! << 24) | (b! << 16) | (c! << 8) | d!) >>> 0;
  }

  string(): Uint8Array {
    return this.bytes(this.u32());
  }

  text(): string {
    const raw = this.string();
    const value = String.fromCharCode(...raw);
    if (!isAscii(value)) fail('header_invalid');
    return value;
  }

  end(): void {
    if (this.#at !== this.raw.length) fail('header_invalid');
  }
}

/** The public key blob of an Ed25519 key: `string("ssh-ed25519") || string(key)`. */
export function ed25519KeyBlob(key: Uint8Array): Uint8Array<ArrayBuffer> {
  if (key.length !== 32) fail('header_invalid');
  return concat(string(SSH_ED25519), string(key));
}

/** The 32-byte key of one `ssh-ed25519 <base64>[ comment]` line (the device signing key, ADR-849 section 3.1). */
export function parseEd25519Line(line: string): Uint8Array<ArrayBuffer> {
  const match = KEY_LINE.exec(line);
  if (match === null) fail('header_invalid');
  const reader = new Reader(fromB64(match[1]!));
  if (reader.text() !== SSH_ED25519) fail('header_invalid');
  const key = reader.string();
  reader.end();
  if (key.length !== 32) fail('header_invalid');
  return copy(key);
}

/** `SHA256:` and the standard base64 without padding of the SHA-256 of a raw X25519 key (ADR-849 section 3.1). */
export async function x25519Fingerprint(raw: Uint8Array): Promise<string> {
  if (raw.length !== 32) fail('header_invalid');
  return fingerprint(raw);
}

/** The SSHSIG blob of an armored signature (at most `MAX_SIGNATURE_BYTES` characters), as the readers of ADR-849's
 *  mailbox read it: `size_exceeded` above the size, `header_invalid` for every other fault. */
export function armoredBlob(armored: string): Uint8Array<ArrayBuffer> {
  if (armored.length > MAX_SIGNATURE_BYTES) fail('size_exceeded');
  const lines = armored.replace(/^\n+|\n+$/g, '').split('\n');
  if (lines.length < 3 || lines[0] !== ARMOR_BEGIN || lines[lines.length - 1] !== ARMOR_END) fail('header_invalid');
  return fromB64(lines.slice(1, -1).join(''));
}

/** What an SSHSIG names: its public key blob, namespace and hash algorithm, and its inner signature. */
export interface Sshsig {
  readonly keyBlob: Uint8Array;
  readonly namespace: string;
  readonly hash: SshsigHash;
  readonly signature: Uint8Array;
}

/** Parses an armored SSHSIG (version 1, empty reserved, `sha512` or `sha256`). */
export function parseSshsig(armored: string): Sshsig {
  const reader = new Reader(armoredBlob(armored));
  if (String.fromCharCode(...reader.bytes(6)) !== 'SSHSIG' || reader.u32() !== 1) fail('header_invalid');
  const keyBlob = reader.string();
  const namespace = reader.text();
  if (reader.string().length !== 0) fail('header_invalid');
  const hash = reader.text();
  if (hash !== 'sha512' && hash !== 'sha256') fail('header_invalid');
  const signature = reader.string();
  reader.end();
  return { keyBlob, namespace, hash, signature };
}

/**
 * Verifies a signature of the device (ADR-849 section 3.2): the key inside it is exactly `deviceKey` (32 bytes), the
 * namespace is `namespace`, the hash `sha512` or `sha256`, and the Ed25519 signature verifies over the signed-data blob
 * of `message`. A malformed signature is `header_invalid`, every other mismatch `signature_invalid`.
 */
export async function verifyDeviceSignature(
  armored: string,
  message: Uint8Array,
  namespace: string,
  deviceKey: Uint8Array,
): Promise<void> {
  const sig = parseSshsig(armored);
  if (!equalBytes(sig.keyBlob, ed25519KeyBlob(deviceKey)) || sig.namespace !== namespace) fail('signature_invalid');
  const inner = new Reader(sig.signature);
  if (inner.text() !== SSH_ED25519) fail('signature_invalid');
  const raw = inner.string();
  inner.end();
  await ed25519Verify(deviceKey, raw, await signedData(message, namespace, sig.hash));
}

// --- approval signatures on the approval page (ADR-849 sections 3.4 and 7) ---

/** The point and RP ID of an `sk-ecdsa-sha2-nistp256@openssh.com` key blob, or null for another key. */
export function skKeyOf(keyBlob: Uint8Array): { readonly point: Uint8Array; readonly application: string } | null {
  try {
    const reader = new Reader(keyBlob);
    if (reader.text() !== SK_ECDSA || reader.text() !== 'nistp256') return null;
    const point = copy(reader.string());
    const application = reader.text();
    reader.end();
    skKeyBlob(point, application);
    return { point, application };
  } catch {
    return null;
  }
}

/** A positive mpint below 2^256 as 32 bytes (at most 32 bytes after an optional leading zero). */
function scalarBytes(raw: Uint8Array): Uint8Array<ArrayBuffer> {
  if (raw.length === 0 || raw[0]! & 0x80 || raw.length > 33 || (raw.length === 33 && raw[0] !== 0)) {
    fail('header_invalid');
  }
  return padded(raw);
}

/**
 * Verifies a wrapped passkey approval over `message` as OpenSSH and the gate do (twin of
 * `agent_hub.deploy.sshsig.verify_webauthn`, with the key taken from the signature): the namespace `dfx-deploy-prd`,
 * user presence and verification without attested data or extensions, the origin `origin` in the signature and at the
 * start of `clientDataJSON` with the challenge of exactly `message`, no `crossOrigin` true, empty extensions, and the
 * P-256 signature over `SHA-256(application) || flags || counter || SHA-256(clientDataJSON)` (WebCrypto).
 */
export async function verifyWebauthn(armored: string, message: Uint8Array, origin: string): Promise<void> {
  const sig = parseSshsig(armored);
  const key = skKeyOf(sig.keyBlob);
  if (key === null || sig.namespace !== NS_PRD) fail('signature_invalid');
  const inner = new Reader(sig.signature);
  if (inner.text() !== WEBAUTHN_SK) fail('signature_invalid');
  const rs = new Reader(inner.string());
  const flags = inner.bytes(1)[0]!;
  const counter = copy(inner.bytes(4));
  const sigOrigin = inner.string();
  const clientData = copy(inner.string());
  const extensions = inner.string();
  inner.end();
  const raw = concat(scalarBytes(rs.string()), scalarBytes(rs.string()));
  rs.end();
  if (!(flags & FLAG_UP) || !(flags & FLAG_UV) || flags & (FLAG_AT | FLAG_ED)) fail('signature_invalid');
  if (!isAscii(origin) || origin.includes('"') || !equalBytes(sigOrigin, utf8(origin)) || extensions.length > 0) {
    fail('signature_invalid');
  }
  const prefix = clientDataPrefix(await signedData(message, NS_PRD, sig.hash), origin);
  if (!equalBytes(clientData.subarray(0, prefix.length), prefix)) fail('signature_invalid');
  let parsed: unknown = null;
  try {
    parsed = JSON.parse(fromUtf8(clientData));
  } catch {
    parsed = null;
  }
  if (typeof parsed !== 'object' || parsed === null || (parsed as { crossOrigin?: unknown }).crossOrigin === true) {
    fail('signature_invalid');
  }
  const authData = concat(await sha256(utf8(key.application)), new Uint8Array([flags]), counter);
  await p256VerifyRaw(key.point, raw, concat(authData, await sha256(clientData)));
}

/**
 * Verifies an approval signature over `message` in the namespace `dfx-deploy-prd` whatever key made it, as far as the
 * page can (ADR-849 section 7): an approval passkey (`verifyWebauthn`) or an Ed25519 SSH key (the agent tool's
 * `deploy sign`). Returns the fingerprint of the verified key; another key type is `signature_invalid` here, though the
 * device may still count it against its own list.
 */
export async function verifyApproval(armored: string, message: Uint8Array, origin: string): Promise<string> {
  const sig = parseSshsig(armored);
  if (skKeyOf(sig.keyBlob) !== null) {
    await verifyWebauthn(armored, message, origin);
  } else {
    const reader = new Reader(sig.keyBlob);
    if (reader.text() !== SSH_ED25519) fail('signature_invalid');
    const key = copy(reader.string());
    reader.end();
    if (key.length !== 32 || sig.namespace !== NS_PRD) fail('signature_invalid');
    await verifyDeviceSignature(armored, message, NS_PRD, key);
  }
  return fingerprint(sig.keyBlob);
}
