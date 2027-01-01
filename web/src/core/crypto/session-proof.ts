// The proof that a signed-in client of a person made a signature (04-crypto.md section 4.20, ADR-4880), twin of
// `agent_hub.crypto.sessionproof`. A browser signs with a session key that cannot leave it and that a passkey of the
// person certified at the sign-in; an agent never has such a key, also one that holds a copy of its person's identity.
// A text the identity alone must not decide therefore also carries the five values of that certificate and `sig`, the
// raw `r || s` of the session key over exactly the same text (`signSessionProof`). `requireSessionProof` checks it
// without the hub: the passkeys, the origin and the RP ID are the verifier's own. It returns the end of the session and
// leaves it to the caller how long after a sign-in the text may be made.
import { b64uDecode, b64uEncode } from '../encoding/b64u';
import { concat, equalBytes, fromUtf8, utf8 } from '../encoding/bytes';
import { isPlainObject, parseJson } from '../encoding/json';
import { parseSeconds } from '../encoding/time';
import type { CertificateJson } from '../passkey/response';
import { HUB_VALUE_BYTES, STATEMENT_LABEL } from '../passkey/statement';
import { fail } from './errors';
import { requireKeys } from './fields';
import { P256_POINT_BYTES, p256SignRaw, p256VerifyRaw } from './keys';
import { attempt, sha256 } from './subtle';

const AUTH_DATA_BYTES = 37;
const FLAG_UP = 0x01;
const FLAG_UV = 0x04;
const FLAG_AT = 0x40;
const FLAG_ED = 0x80;
const PROOF_KEYS = ['authenticator_data', 'client_data_json', 'credential_id', 'sig', 'signature', 'statement'];

/** The certificate of a browser's session key and that key's signature over a text (b64u). */
export interface SessionProof extends CertificateJson {
  sig: string;
}

/** What a signed-in browser proves itself with: its session key and the certificate of its sign-in. */
export interface SessionSigner {
  readonly privateKey: CryptoKey;
  readonly certificate: CertificateJson;
}

/** The passkeys a verifier accepts for one person (credential ID → 65-byte point), their origin and RP ID. */
export interface Passkeys {
  readonly points: ReadonlyMap<string, Uint8Array>;
  readonly origin: string;
  readonly rpId: string;
}

/** The lines of a statement: label, origin, session key, hub value and end (`header_invalid` for another form). */
async function statementLines(raw: Uint8Array): Promise<string[]> {
  const lines = (await attempt(async () => fromUtf8(raw)))?.split('\n') ?? [];
  if (lines.length !== 5 || lines[0] !== STATEMENT_LABEL) fail('header_invalid');
  return lines;
}

/** The end (Unix ms) of the session in a statement (b64u), as the browser itself reads its own certificate. */
export async function sessionEnd(statement: string): Promise<number> {
  return parseSeconds((await statementLines(b64uDecode(statement)))[4]) * 1000;
}

function checkClientData(raw: Uint8Array, challenge: Uint8Array, origin: string): void {
  const data = parseJson(raw);
  if (!isPlainObject(data)) fail('header_invalid');
  const named = data.type === 'webauthn.get' && data.challenge === b64uEncode(challenge) && data.origin === origin;
  const framed = 'topOrigin' in data || ('crossOrigin' in data && data.crossOrigin !== false);
  if (!named || framed) fail('signature_invalid');
}

async function checkAuthenticatorData(raw: Uint8Array, rpId: string): Promise<void> {
  if (raw.length < AUTH_DATA_BYTES) fail('header_invalid');
  const flags = raw[32]!;
  if (!equalBytes(raw.subarray(0, 32), await sha256(utf8(rpId)))) fail('signature_invalid');
  if ((flags & (FLAG_UP | FLAG_UV | FLAG_AT)) !== (FLAG_UP | FLAG_UV)) fail('signature_invalid');
  if (!(flags & FLAG_ED) && raw.length !== AUTH_DATA_BYTES) fail('signature_invalid');
}

/** The DER signature of a passkey as `r || s`; the range of both values is checked by `p256VerifyRaw`. */
export function rawSignature(der: Uint8Array): Uint8Array<ArrayBuffer> {
  const out = new Uint8Array(64);
  if (der[0] !== 0x30 || der[1] !== der.length - 2) fail('signature_invalid');
  let at = 2;
  for (const end of [32, 64]) {
    const size = der[at + 1] ?? 0;
    const value = der.subarray(at + 2, at + 2 + size);
    if (der[at] !== 0x02 || size === 0 || value.length !== size || value[0]! & 0x80) fail('signature_invalid');
    const scalar = size > 1 && value[0] === 0 ? value.subarray(1) : value;
    if (scalar.length > 32 || (scalar !== value && !(scalar[0]! & 0x80))) fail('signature_invalid');
    out.set(scalar, end - scalar.length);
    at += 2 + size;
  }
  if (at !== der.length) fail('signature_invalid');
  return out;
}

/** The proof of this browser over `text`. */
export async function signSessionProof(signer: SessionSigner, text: Uint8Array): Promise<SessionProof> {
  return { ...signer.certificate, sig: b64uEncode(await p256SignRaw(signer.privateKey, text)) };
}

/** The end (Unix ms) of the session whose key signed `text`, when one of `passkeys` certified that key; a malformed
 *  proof is `header_invalid`, everything else `signature_invalid`. */
export async function requireSessionProof(proof: unknown, text: Uint8Array, passkeys: Passkeys): Promise<number> {
  const value = requireKeys(proof, PROOF_KEYS);
  const statement = b64uDecode(value.statement);
  const authenticatorData = b64uDecode(value.authenticator_data);
  const clientData = b64uDecode(value.client_data_json);
  const [signature, sessionSignature] = [b64uDecode(value.signature), b64uDecode(value.sig)];
  b64uDecode(value.credential_id);
  const [, origin, key, hubValue, end] = await statementLines(statement);
  b64uDecode(hubValue, HUB_VALUE_BYTES);
  const [sessionKey, ends] = [b64uDecode(key, P256_POINT_BYTES), parseSeconds(end) * 1000];
  if (origin !== passkeys.origin) fail('signature_invalid');
  checkClientData(clientData, await sha256(statement), passkeys.origin);
  await checkAuthenticatorData(authenticatorData, passkeys.rpId);
  const point = passkeys.points.get(value.credential_id as string);
  if (point === undefined) fail('signature_invalid');
  await p256VerifyRaw(point, rawSignature(signature), concat(authenticatorData, await sha256(clientData)));
  await p256VerifyRaw(sessionKey, sessionSignature, text);
  return ends;
}
