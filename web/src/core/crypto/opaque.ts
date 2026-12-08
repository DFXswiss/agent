// The OPAQUE profile of the one account model on the client (04-crypto.md sections 3 and 4.17, ADR-563 sections 3
// and 4), twin of the client half of `agent_hub.crypto.opaque`.
//
// OPAQUE-3DH (RFC 9807) with ristretto255, SHA-512 and Argon2id (memory 65536 KiB, 3 passes, 4 lanes:
// `keyStretching: "memory-constrained"`) runs in `@serenity-kit/opaque`, a WebAssembly build of `opaque-ke` and the
// one exception of the "WebCrypto only" rule (04-crypto.md section 1). It is imported only here and only dynamically,
// so the build puts it into a lazily loaded, content-hashed chunk that SRI covers (06-web.md section 10.2); its
// WebAssembly is compiled under `script-src 'self' 'wasm-unsafe-eval'` (ADR-019 as amended by ADR-563 section 11.2).
//
// - `normalizeHandle`: the email handle of a password method, exactly as section 4.17 defines it.
// - `passwordIdentity`, `passphraseIdentity`: the OPAQUE client identities; `SERVER_IDENTITY`; the context is empty.
// - `message`: a wire message (b64u of the library serialisation) of its exact length (`WIRE_BYTES`).
// - `startRegistration`/`finishRegistration`, `startLogin`/`finishLogin`: the client steps. The password enters as
//   its NFC form, as in the agent tool; an empty text or one with a lone surrogate is `header_invalid`
//   (`passwordText`). A wrong password or an unknown identity fails `finishLogin` with `decrypt_failed`
//   (`login_failed` at the API); a malformed message or state is `header_invalid`.
// - `bind`: the session binding of a password login (section 5.14.2), HMAC-SHA-256 under `kdf.bindKey`.
import { b64uDecode, b64uEncode } from '../encoding/b64u';
import { concat, utf8 } from '../encoding/bytes';
import { canonical } from '../encoding/json';
import { fail } from './errors';
import { requireBytes, uuid } from './fields';
import { bindKey } from './kdf';
import { P256_POINT_BYTES } from './keys';
import * as L from './labels';
import { Secret } from './secret';
import { attempt, subtle } from './subtle';

type Opaque = typeof import('@serenity-kit/opaque');

export const SERVER_IDENTITY = L.PREFIX + L.LABEL_OPAQUE_SERVER;
/** Argon2id of the profile as `@serenity-kit/opaque` names it: 65536 KiB (`m`), 4 lanes (`p`), 3 passes (`t`). */
export const KEY_STRETCHING = 'memory-constrained';
export const KSF = { m: 65536, p: 4, t: 3 } as const;
/** The wire lengths of section 4.17. */
export const WIRE_BYTES = {
  registration_request: 32,
  registration_response: 64,
  registration_record: 192,
  ke1: 96,
  ke2: 320,
  ke3: 64,
} as const;
export const HANDLE_MAX_BYTES = 254;
export const LOCAL_MAX_BYTES = 64;
export const DOMAIN_MIN_BYTES = 3;
const CODES = [
  ...Array.from({ length: 5 }, (_, i) => 0x09 + i),
  0x20,
  0x85,
  0xa0,
  0x1680,
  ...Array.from({ length: 11 }, (_, i) => 0x2000 + i),
  0x2028,
  0x2029,
  0x202f,
  0x205f,
  0x3000,
  0xfeff,
];
/** Characters trimmed at both ends of a handle and refused inside it (section 4.17; no built-in trim function). */
export const HANDLE_SPACE: ReadonlySet<string> = new Set(CODES.map((code) => String.fromCharCode(code)));

let loading: Promise<Opaque> | null = null;

/** The library, loaded on first use (a chunk of its own); a failed load is forgotten, so the next call tries again. */
export function library(): Promise<Opaque> {
  loading ??= loader
    .load()
    .then(async (module) => {
      await module.ready;
      return module;
    })
    .catch((error: unknown) => {
      loading = null;
      throw error;
    });
  return loading;
}

/** The dynamic import of the library chunk; a seam of its own so a test can fail it once. */
export const loader = { load: (): Promise<Opaque> => import('@serenity-kit/opaque') };

const byteLength = (text: string) => utf8(text).length;

function handleValid(handle: string): boolean {
  for (const char of handle) {
    const code = char.codePointAt(0)!;
    if (code < 0x21 || code === 0x7f || HANDLE_SPACE.has(char) || (code >= 0xd800 && code <= 0xdfff)) return false;
  }
  const at = handle.indexOf('@');
  if (at < 0 || handle.indexOf('@', at + 1) >= 0 || byteLength(handle) > HANDLE_MAX_BYTES) return false;
  const local = handle.slice(0, at);
  const domain = handle.slice(at + 1);
  return (
    byteLength(local) >= 1 &&
    byteLength(local) <= LOCAL_MAX_BYTES &&
    byteLength(domain) >= DOMAIN_MIN_BYTES &&
    domain.slice(1, -1).includes('.')
  );
}

/** The normalised email handle: trimmed, NFC, `A`-`Z` lowered, then checked (`header_invalid`). */
export function normalizeHandle(text: unknown): string {
  if (typeof text !== 'string') fail('header_invalid');
  let start = 0;
  let end = text.length;
  while (start < end && HANDLE_SPACE.has(text[start]!)) start++;
  while (end > start && HANDLE_SPACE.has(text[end - 1]!)) end--;
  const handle = text
    .slice(start, end)
    .normalize('NFC')
    .replace(/[A-Z]/g, (char) => char.toLowerCase());
  if (!handleValid(handle)) fail('header_invalid');
  return handle;
}

/** The OPAQUE client identity of a password: `P || "opaque-cid\0password\0" || handle`. */
export function passwordIdentity(handle: unknown): string {
  return `${L.PREFIX}${L.LABEL_OPAQUE_CLIENT_IDENTITY}password\0${normalizeHandle(handle)}`;
}

/** The OPAQUE client identity of a passphrase: `P || "opaque-cid\0passphrase\0" || b64u(credential_id)`. */
export function passphraseIdentity(credentialId: Uint8Array): string {
  if (credentialId.length === 0) fail('header_invalid');
  return `${L.PREFIX}${L.LABEL_OPAQUE_CLIENT_IDENTITY}passphrase\0${b64uEncode(credentialId)}`;
}

/** The server credential identifier of a record: `P || "opaque-rid\0" || record_id` (the hub draws `record_id`). */
export function recordIdentifier(recordId: unknown): string {
  return `${L.PREFIX}${L.LABEL_OPAQUE_RECORD_ID}${uuid(recordId)}`;
}

/** A wire message of `WIRE_BYTES` from its b64u text (`header_invalid` for another length or form). */
export function message(kind: keyof typeof WIRE_BYTES, text: unknown): Uint8Array<ArrayBuffer> {
  return b64uDecode(text, WIRE_BYTES[kind]);
}

/** A step of the library; a throw (malformed message or state) is `header_invalid`. */
async function step<T>(run: (opaque: Opaque) => T): Promise<T> {
  const opaque = await library();
  const result = await attempt(async () => ({ value: run(opaque) }));
  if (result === null) fail('header_invalid');
  return result.value;
}

const identifiers = (client: string) => ({ client, server: SERVER_IDENTITY });

/** The OPAQUE input of a password or passphrase: its NFC form; no text, an empty text or one with a lone surrogate
 * (no UTF-8 form) is `header_invalid`, as in the agent tool (`agent_hub.crypto.opaque.password_bytes`). */
export function passwordText(password: unknown): string {
  if (typeof password !== 'string' || password === '' || !wellFormed(password)) fail('header_invalid');
  return password.normalize('NFC');
}

/** `String.prototype.isWellFormed` (ES2024, outside the build's `lib`): no lone surrogate. */
function wellFormed(text: string): boolean {
  for (const char of text) {
    const code = char.codePointAt(0)!;
    if (code >= 0xd800 && code <= 0xdfff) return false;
  }
  return true;
}

/** A client state (b64u, kept in memory only) and the message it sends (`request` or `ke1`). */
export interface Started {
  readonly state: string;
  readonly message: Uint8Array<ArrayBuffer>;
}

/** Blinds the password: the client state and the 32-byte registration request. */
export async function startRegistration(password: string): Promise<Started> {
  const secret = passwordText(password);
  const started = await step((opaque) => opaque.client.startRegistration({ password: secret }));
  return {
    state: started.clientRegistrationState,
    message: message('registration_request', started.registrationRequest),
  };
}

/** The 192-byte record and the export key from the server's registration response. */
export async function finishRegistration(
  state: string,
  password: string,
  response: Uint8Array,
  clientIdentity: string,
): Promise<{ readonly record: Uint8Array<ArrayBuffer>; readonly exportKey: Secret }> {
  const secret = passwordText(password);
  const finished = await step((opaque) =>
    opaque.client.finishRegistration({
      clientRegistrationState: state,
      registrationResponse: b64uEncode(requireBytes(response, WIRE_BYTES.registration_response)),
      password: secret,
      identifiers: identifiers(clientIdentity),
      keyStretching: KEY_STRETCHING,
    }),
  );
  return {
    record: message('registration_record', finished.registrationRecord),
    exportKey: Secret.of(b64uDecode(finished.exportKey)),
  };
}

/** The client state and the 96-byte `KE1` of a login. */
export async function startLogin(password: string): Promise<Started> {
  const secret = passwordText(password);
  const started = await step((opaque) => opaque.client.startLogin({ password: secret }));
  return { state: started.clientLoginState, message: message('ke1', started.startLoginRequest) };
}

/** `KE3` and the keys of a login; a wrong password or an unknown identity is `decrypt_failed`. */
export async function finishLogin(
  state: string,
  password: string,
  ke2: Uint8Array,
  clientIdentity: string,
): Promise<{ readonly ke3: Uint8Array<ArrayBuffer>; readonly sessionKey: Secret; readonly exportKey: Secret }> {
  const secret = passwordText(password);
  const finished = await step((opaque) =>
    opaque.client.finishLogin({
      clientLoginState: state,
      loginResponse: b64uEncode(requireBytes(ke2, WIRE_BYTES.ke2)),
      password: secret,
      identifiers: identifiers(clientIdentity),
      keyStretching: KEY_STRETCHING,
    }),
  );
  if (finished === undefined) fail('decrypt_failed');
  return {
    ke3: message('ke3', finished.finishLoginRequest),
    sessionKey: Secret.of(b64uDecode(finished.sessionKey)),
    exportKey: Secret.of(b64uDecode(finished.exportKey)),
  };
}

/** `P || "session-bind\0" || canonical({"ceremony","session_pub"})`: what `bind` authenticates. */
export function bindText(ceremonyId: unknown, sessionPub: Uint8Array): Uint8Array<ArrayBuffer> {
  const fields = {
    ceremony: uuid(ceremonyId),
    session_pub: b64uEncode(requireBytes(sessionPub, P256_POINT_BYTES)),
  };
  return concat(L.label(L.SESSION_BIND), canonical(fields));
}

/** `bind = b64u(HMAC-SHA-256(bind_key, bindText))`: the new browser session key bound to one OPAQUE login. */
export async function bind(sessionKey: Secret, ceremonyId: string, sessionPub: Uint8Array): Promise<string> {
  const text = bindText(ceremonyId, sessionPub);
  return b64uEncode(new Uint8Array(await subtle.sign('HMAC', await bindKey(sessionKey, ceremonyId), text)));
}
