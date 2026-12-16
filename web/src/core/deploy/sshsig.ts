// The passkey signature format of deploy approvals (ADR-849 section 1), the browser twin of `agent_hub.deploy.sshsig`.
// An approval passkey is an `sk-ecdsa-sha2-nistp256@openssh.com` key whose `application` is the RP ID; the browser
// signs the SSHSIG signed-data blob of the request text as the WebAuthn challenge and wraps the assertion unchanged as
// an SSHSIG of type `webauthn-sk-ecdsa-sha2-nistp256@openssh.com`, which `ssh-keygen -Y verify` and the deploy gate
// accept. `wrapAssertion` refuses with `header_invalid` what OpenSSH or the gate would refuse and with
// `signature_invalid` an assertion whose P-256 signature does not verify, so the page never stores one.
import { fail } from '../crypto/errors';
import { P256_ORDER, p256VerifyRaw } from '../crypto/keys';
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
  namespace?: string;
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

/** The SSHSIG signed-data blob over `message`; it is the WebAuthn challenge. */
export async function signedData(message: Uint8Array, namespace: string = NS_PRD): Promise<Uint8Array<ArrayBuffer>> {
  if (!namespace) fail('header_invalid');
  const digest = new Uint8Array(await subtle.digest('SHA-512', copy(message)));
  return concat(utf8('SSHSIG'), string(namespace), string(''), string('sha512'), string(digest));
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
  let parsed: unknown = null;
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

/** The armored SSHSIG of one assertion over `signedData(message)`, unchanged in every byte, after verifying it. */
export async function wrapAssertion(approval: Approval, assertion: Assertion): Promise<string> {
  const { message, point, application, origin } = approval;
  const namespace = approval.namespace ?? NS_PRD;
  const keyBlob = skKeyBlob(point, application);
  const data = assertion.authenticatorData;
  if (data.length !== AUTH_DATA_BYTES || !equalBytes(data.subarray(0, 32), await sha256(utf8(application)))) {
    fail('header_invalid');
  }
  const flags = data[32]!;
  if (!(flags & FLAG_UP) || !(flags & FLAG_UV) || flags & (FLAG_AT | FLAG_ED)) fail('header_invalid');
  if (!isAscii(origin) || origin.includes('"')) fail('header_invalid');
  checkClientData(assertion.clientDataJSON, await signedData(message, namespace), origin);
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
  const head = concat(utf8('SSHSIG'), u32(1), string(keyBlob), string(namespace), string(''));
  return armor(concat(head, string('sha512'), string(inner)));
}
