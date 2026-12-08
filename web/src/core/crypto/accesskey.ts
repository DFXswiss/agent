// The access key of the one account model (04-crypto.md section 4.16, ADR-563 section 5), twin of
// `agent_hub.crypto.accesskey`. An access key is an X25519 `kem` + Ed25519 `sig` key pair with a UUIDv7 `key_id`:
// the Ed25519 half signs in, the X25519 half opens the slot `key:<key_id>`.
//
// - `fingerprint`: `b64u(SHA-256(P || "access-key\0" || kem_pub || sig_pub)[:16])` (22 characters).
// - `requestKeyId`: `key.<32 hex>`, the key ID of a request signed with the access key (`agent-request-v1`).
// - `keyFile`/`parseKeyFile`: `canonical({"kem","key_id","sig","user","v":1})` with both 32-byte seeds; anything else
//   is `header_invalid` (shown as `key_file_invalid`).
// - `sealSlot`/`openSlot`: the identity bundle plaintext HPKE-sealed to `kem` with
//   `info = P || "bundle-key\0" || canonical({"slot","user"})` and `aad = P || "bundle\0" || user || "\0" || slot`.
// - `registerText`: `P || "key-register\0" || canonical({"invite_id","key":{"id","kem","sig"},"pub":{"kem","sig"},
//   "user"})`, signed by `sk_inv`, the new identity and the access key.
// - `loginText`: `P || "key-login\0" || canonical({"ceremony","challenge","key_id","session_pub","user"})`, signed by
//   the access key; `session_pub` is the 65-byte uncompressed P-256 point of the new browser session.
import { b64uDecode, b64uEncode } from '../encoding/b64u';
import { concat, equalBytes } from '../encoding/bytes';
import { canonical, parseJson } from '../encoding/json';
import { bundleAad, bundlePlaintext, keySlot, parseBundlePlaintext } from './bundle';
import { fail } from './errors';
import { b64uBytes, literal, requireBytes, requireKeys, uuid } from './fields';
import * as hpke from './hpke';
import { ed25519Sign, ed25519VerifyB64u, Identity, type KeyPair, P256_POINT_BYTES, RAW_KEY_BYTES } from './keys';
import * as L from './labels';
import { sha256 } from './subtle';

export const FINGERPRINT_BYTES = 16;
export const CHALLENGE_BYTES = 32;
export const INVITE_ID_BYTES = 16;
export const KEY_FILE_VERSION = 1;
export const REQUEST_KEY_PREFIX = 'key.';
const KEY_FILE_KEYS = ['kem', 'key_id', 'sig', 'user', 'v'];

/** The content of a key file: the access key's ID, the user it signs in and both key pairs. */
export interface KeyFile {
  readonly keyId: string;
  readonly userId: string;
  readonly keys: Identity;
}

/** The 22-character fingerprint of an access key's public keys. */
export async function fingerprint(kemPub: Uint8Array, sigPub: Uint8Array): Promise<string> {
  const keys = concat(requireBytes(kemPub, RAW_KEY_BYTES), requireBytes(sigPub, RAW_KEY_BYTES));
  const digest = await sha256(concat(L.label(L.LABEL_ACCESS_KEY), keys));
  return b64uEncode(digest.subarray(0, FINGERPRINT_BYTES));
}

/** `key.<32 hex>`: the key ID of a request signed with the access key. */
export function requestKeyId(keyId: unknown): string {
  return REQUEST_KEY_PREFIX + uuid(keyId).replaceAll('-', '');
}

/** The canonical key file of an access key. */
export function keyFile(keyId: string, userId: string, keys: Identity): Uint8Array<ArrayBuffer> {
  return keys.revealPrivate((kem, sig) =>
    canonical({ kem: b64uEncode(kem), key_id: uuid(keyId), sig: b64uEncode(sig), user: uuid(userId), v: 1 }),
  );
}

/** The content of a key file: exactly the canonical form of `keyFile` (`header_invalid` otherwise). */
export async function parseKeyFile(raw: Uint8Array): Promise<KeyFile> {
  const data = requireKeys(parseJson(raw), KEY_FILE_KEYS);
  literal(data.v, KEY_FILE_VERSION);
  const keys = await Identity.fromRaw(b64uDecode(data.kem, RAW_KEY_BYTES), b64uDecode(data.sig, RAW_KEY_BYTES));
  const parsed = { keyId: uuid(data.key_id), userId: uuid(data.user), keys };
  if (!equalBytes(keyFile(parsed.keyId, parsed.userId, keys), raw)) fail('header_invalid');
  return parsed;
}

/** The HPKE `info` of the access-key slot: `P || "bundle-key\0" || canonical({"slot","user"})`. */
export function slotInfo(userId: string, keyId: string): Uint8Array<ArrayBuffer> {
  return concat(L.label(L.LABEL_BUNDLE_KEY), canonical({ slot: keySlot(keyId), user: uuid(userId) }));
}

/** `bundle_ct` of the slot `key:<key_id>`: the identity sealed to the access key (`ephemeral` only for vectors). */
export async function sealSlot(
  kemPub: Uint8Array,
  userId: string,
  keyId: string,
  identity: Identity,
  ephemeral?: Uint8Array,
): Promise<string> {
  const info = slotInfo(userId, keyId);
  const aad = bundleAad(userId, keySlot(keyId));
  return b64uEncode(await hpke.seal(kemPub, info, bundlePlaintext(identity), ephemeral, aad));
}

/** The inverse of `sealSlot` (`hpke_short`, `decrypt_failed`, `header_invalid`). */
export async function openSlot(kem: KeyPair, userId: string, keyId: string, sealed: string): Promise<Identity> {
  const info = slotInfo(userId, keyId);
  const aad = bundleAad(userId, keySlot(keyId));
  return parseBundlePlaintext(await hpke.open(kem, info, b64uDecode(sealed), aad));
}

const publicKeys = (kemPub: Uint8Array, sigPub: Uint8Array) => ({
  kem: b64uEncode(requireBytes(kemPub, RAW_KEY_BYTES)),
  sig: b64uEncode(requireBytes(sigPub, RAW_KEY_BYTES)),
});

/** The fields of `registerText` (raw 32-byte public keys). */
export interface RegisterFields {
  readonly inviteId: string;
  readonly keyId: string;
  readonly keyKem: Uint8Array;
  readonly keySig: Uint8Array;
  readonly userId: string;
  readonly userKem: Uint8Array;
  readonly userSig: Uint8Array;
}

/** The text the invitation key, the new identity and the new access key sign at a registration. */
export function registerText(f: RegisterFields): Uint8Array<ArrayBuffer> {
  const fields = {
    invite_id: b64uBytes(f.inviteId, INVITE_ID_BYTES),
    key: { id: uuid(f.keyId), ...publicKeys(f.keyKem, f.keySig) },
    pub: publicKeys(f.userKem, f.userSig),
    user: uuid(f.userId),
  };
  return concat(L.label(L.LABEL_KEY_REGISTER), canonical(fields));
}

/** The fields of `loginText`. */
export interface LoginFields {
  readonly ceremonyId: string;
  readonly challenge: Uint8Array;
  readonly keyId: string;
  readonly sessionPub: Uint8Array;
  readonly userId: string;
}

/** The text the access key signs at a sign-in. */
export function loginText(f: LoginFields): Uint8Array<ArrayBuffer> {
  const fields = {
    ceremony: uuid(f.ceremonyId),
    challenge: b64uEncode(requireBytes(f.challenge, CHALLENGE_BYTES)),
    key_id: uuid(f.keyId),
    session_pub: b64uEncode(requireBytes(f.sessionPub, P256_POINT_BYTES)),
    user: uuid(f.userId),
  };
  return concat(L.label(L.LABEL_KEY_LOGIN), canonical(fields));
}

/** The b64u Ed25519 signature of a key pair's `sig` half over a text of this module. */
export async function signText(keys: Identity, text: Uint8Array): Promise<string> {
  return b64uEncode(await ed25519Sign(keys.sig.privateKey, text));
}

/** `signature_invalid` unless `signature` is the signature of `sigPub` over `text`. */
export function verifyText(sigPub: Uint8Array, signature: unknown, text: Uint8Array): Promise<void> {
  return ed25519VerifyB64u(sigPub, signature, text);
}
