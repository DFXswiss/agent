// Direct messages between members of an organization (ADR-1050 C2, 04-crypto.md section 4.19), twin of
// `agent_hub.crypto.directmessage`.
//
// A message has the shape of the community's message (`./signed`, `./community`): header key set exactly `HEADER_KEYS`;
// `ct = AES-GCM(k_dm, body, AAD = canonical(header))` with `k_dm = HKDF(DMK, salt = header.salt, info = P ||
// "direct-message")`; `sig = Ed25519_author(P || "dm-sig\0" || canonical(header) || ct_raw)`. `DMK` is a fresh 32-byte
// key of this message alone; `header.keys` holds its wrap for every reader: `b64u(enc || ct)`, an HPKE base-mode seal
// of `DMK` to the reader's X25519 key with `info = P || "dm-key\0" || canonical({"id", "org", "recipient"})` and an
// empty AAD (exactly 80 bytes). The body is body JSON `{"text", "v"}` with the community's text rule (`checkText`).
import { b64uDecode, b64uEncode } from '../encoding/b64u';
import { concat } from '../encoding/bytes';
import { bodyJson, canonical, isPlainObject, parseJson } from '../encoding/json';
import { checkText } from './community';
import { fail } from './errors';
import * as F from './fields';
import * as hpke from './hpke';
import { hkdfAesKey, KEY_BYTES, SALT_BYTES } from './kdf';
import type { KeyPair } from './keys';
import { label } from './labels';
import { Secret } from './secret';
import * as signed from './signed';

export const VERSION = 1;
export const ALG = 'A256GCM-HKDF';
export const HEADER_KEYS = ['v', 'alg', 'id', 'org', 'author', 'to', 'reply_to', 'ts', 'keys', 'salt', 'nonce'];
export const BODY_KEYS = ['text', 'v'];
export const MAX_CT_BYTES = 16 * 1024;
/** The readers of one message: at least the two persons, at most 64 principals. */
export const MIN_READERS = 2;
export const MAX_READERS = 64;
/** `enc` (32) + `DMK` (32) + the AES-GCM tag (16). */
export const WRAP_BYTES = 80;
export const INFO = 'direct-message';
export const LABEL_SIG = 'dm-sig\0';
export const LABEL_KEY = 'dm-key\0';

/** The body of a message as readers accept it. */
export interface Body {
  readonly text: string;
  readonly v: 1;
}

/** `k_dm = HKDF(DMK, salt = header.salt, info = P || "direct-message")`. */
export function messageKey(key: Secret, salt: Uint8Array): Promise<CryptoKey> {
  if (key.length !== KEY_BYTES || salt.length !== SALT_BYTES) fail('header_invalid');
  return hkdfAesKey(key, label(INFO), salt);
}

/** `header.keys`: 2-64 readers, each a UUID with a wrap of exactly 80 bytes. */
function checkKeys(value: unknown): void {
  if (!isPlainObject(value)) fail('header_invalid');
  const readers = Object.entries(value);
  if (readers.length < MIN_READERS || readers.length > MAX_READERS) fail('header_invalid');
  for (const [reader, wrap] of readers) {
    F.uuid(reader);
    F.b64uBytes(wrap, WRAP_BYTES);
  }
}

/** Exact key set, `v`, `alg` and value formats (`header_invalid`). */
export function checkHeader(value: unknown): F.Fields {
  const header = F.headerDict(value, HEADER_KEYS);
  F.literal(header.v, VERSION);
  F.literal(header.alg, ALG);
  F.uuid(header.id);
  F.uuid(header.org);
  F.uuid(header.author);
  F.uuid(header.to);
  F.uuidOrEmpty(header.reply_to);
  F.time(header.ts);
  checkKeys(header.keys);
  F.b64uBytes(header.salt, SALT_BYTES);
  F.b64uBytes(header.nonce, 12);
  return header;
}

export const FORMAT: signed.Format = {
  checkHeader,
  deriveKey: messageKey,
  sigLabel: LABEL_SIG,
  maxCt: () => MAX_CT_BYTES,
};

/** The body JSON of a message: exact keys, `v` 1, a valid `text`. */
export function checkBody(value: unknown): Body {
  const body = F.requireKeys(value, BODY_KEYS);
  F.literal(body.v, VERSION);
  return { text: checkText(body.text), v: VERSION };
}

/** Body JSON (sorted keys, no white space, UTF-8) of a checked body. */
export function bodyBytes(text: string): Uint8Array<ArrayBuffer> {
  return bodyJson(checkBody({ text, v: VERSION }));
}

/** `P || "dm-key\0" || canonical({id, org, recipient})`: what a wrap of `DMK` is bound to. */
export function keyInfo(id: string, org: string, recipient: string): Uint8Array<ArrayBuffer> {
  return concat(label(LABEL_KEY), canonical({ id: F.uuid(id), org: F.uuid(org), recipient: F.uuid(recipient) }));
}

/** Wraps `DMK` for one reader; `ephemeral` only for test vectors. */
export async function wrapMessageKey(
  readerKemPublic: Uint8Array,
  id: string,
  org: string,
  reader: string,
  key: Secret,
  ephemeral?: Uint8Array,
): Promise<string> {
  if (key.length !== KEY_BYTES) fail('header_invalid');
  const info = keyInfo(id, org, reader);
  return b64uEncode(await key.reveal((raw) => hpke.seal(readerKemPublic, info, raw, ephemeral)));
}

/** Opens the wrap of `DMK` for one reader (`header_invalid` for a wrap that is not 80 bytes, so the key it opens is
 *  always 32 bytes; `decrypt_failed` for a wrap of another reader or another message). */
export async function unwrapMessageKey(
  reader: KeyPair,
  id: string,
  org: string,
  to: string,
  wrap: string,
): Promise<Secret> {
  return Secret.of(await hpke.open(reader, keyInfo(id, org, to), b64uDecode(wrap, WRAP_BYTES)));
}

/** One reader of a message: its principal ID and its X25519 key (b64u, from the verified log). */
export interface Reader {
  readonly id: string;
  readonly kem: string;
}

export interface HeaderInput {
  readonly id: string;
  readonly org: string;
  readonly author: string;
  readonly to: string;
  /** The message this one answers, `""` for none. */
  readonly reply_to: string;
  readonly ts: string;
}

/** Draws `DMK`, wraps it for every reader and seals and signs the body (fresh salt and nonce; fixed ones and the
 *  ephemeral keys of the wraps only for vectors). */
export async function sealMessage(
  input: HeaderInput,
  readers: readonly Reader[],
  text: string,
  author: CryptoKey,
  fixed?: {
    readonly key: Secret;
    readonly ephemeral: readonly Uint8Array[];
    readonly saltNonce: readonly [Uint8Array, Uint8Array];
  },
): Promise<signed.Sealed> {
  const key = fixed?.key ?? Secret.random(KEY_BYTES);
  const keys: Record<string, string> = {};
  for (const [index, reader] of readers.entries()) {
    const kem = b64uDecode(reader.kem, 32);
    keys[reader.id] = await wrapMessageKey(kem, input.id, input.org, reader.id, key, fixed?.ephemeral[index]);
  }
  const fields = { v: VERSION, alg: ALG, ...input, keys };
  return signed.seal(FORMAT, key, fields, bodyBytes(text), author, fixed?.saltNonce);
}

/** Structure, header, size and signature without any key; returns the checked header. */
export async function verifyMessage(message: unknown, authorSigPublic: Uint8Array): Promise<F.Fields> {
  return (await signed.verify(FORMAT, message, authorSigPublic)).header;
}

/**
 * `verifyMessage`, then the wrap of `reader` (`decrypt_failed` without one), the decryption (`decrypt_failed`) and the
 * body (`header_invalid`).
 */
export async function openMessage(
  message: unknown,
  authorSigPublic: Uint8Array,
  reader: string,
  readerKem: KeyPair,
): Promise<Body> {
  const header = await verifyMessage(message, authorSigPublic);
  const keys = header.keys as Record<string, string>;
  if (!Object.hasOwn(keys, reader)) fail('decrypt_failed');
  const key = await unwrapMessageKey(readerKem, header.id as string, header.org as string, reader, keys[reader]!);
  const plaintext = await signed.open(FORMAT, key, message, authorSigPublic);
  return checkBody(parseJson(plaintext));
}
