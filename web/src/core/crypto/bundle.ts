// Identity bundle (04-crypto.md section 4.1), twin of `agent_hub.crypto.bundle`, after Spike D `web/e2ee.js`.
// Plaintext `canonical({"kem","sig","v":1})`, ciphertext `b64u(nonce12 || AES-GCM(KEK, plaintext, AAD))` with
// `AAD = P || "bundle\0" || user_id || "\0" || slot`. Slots: `passkey:<b64u(credential_id)>` and `recovery`, and the
// slots of the sign-in methods (ADR-563 section 2): `password` (under `KEK_pw`), `passphrase:<b64u(credential_id)>`
// (under `KEK_pp`) and `key:<key_id>`. The access-key slot is HPKE-sealed to the access key instead (`accesskey.ts`);
// `sealBundle` and `openBundle` refuse it.
import { b64uDecode, b64uEncode } from '../encoding/b64u';
import { concat, equalBytes, utf8 } from '../encoding/bytes';
import { isUuid7 } from '../encoding/ids';
import { canonical, isPrintableAscii, parseJson } from '../encoding/json';
import * as aead from './aead';
import { fail } from './errors';
import { requireInt, requireKeys } from './fields';
import { Identity, RAW_KEY_BYTES } from './keys';
import { label, LABEL_BUNDLE } from './labels';

export const RECOVERY_SLOT = 'recovery';
export const PASSWORD_SLOT = 'password';
export const KEY_SLOT_PREFIX = 'key:';
const CREDENTIAL_SLOT_RE = /^(?:passkey|passphrase):[A-Za-z0-9_-]+$/;
const BUNDLE_KEYS = ['kem', 'sig', 'v'];

function credentialSlot(prefix: string, credentialId: Uint8Array): string {
  if (credentialId.length === 0) fail('header_invalid');
  return `${prefix}${b64uEncode(credentialId)}`;
}

/** The slot name of a passkey: `passkey:<b64u(credential_id)>`. */
export function passkeySlot(credentialId: Uint8Array): string {
  return credentialSlot('passkey:', credentialId);
}

/** The slot name of the passphrase of a passkey without PRF: `passphrase:<b64u(credential_id)>`. */
export function passphraseSlot(credentialId: Uint8Array): string {
  return credentialSlot('passphrase:', credentialId);
}

/** The slot name of an access key: `key:<key_id>` with the access key's UUIDv7 (`header_invalid` otherwise). */
export function keySlot(keyId: unknown): string {
  if (!isUuid7(keyId)) fail('header_invalid');
  return `${KEY_SLOT_PREFIX}${keyId}`;
}

/**
 * `recovery`, `password`, a passkey or passphrase slot with a canonical, non-empty credential ID, or an access-key
 * slot with a UUIDv7 (`header_invalid` otherwise).
 */
export function checkSlot(slot: unknown): string {
  if (slot === RECOVERY_SLOT || slot === PASSWORD_SLOT) return slot;
  if (typeof slot === 'string' && slot.startsWith(KEY_SLOT_PREFIX)) return keySlot(slot.slice(KEY_SLOT_PREFIX.length));
  if (typeof slot !== 'string' || !CREDENTIAL_SLOT_RE.test(slot)) fail('header_invalid');
  b64uDecode(slot.slice(slot.indexOf(':') + 1));
  return slot;
}

/** A slot sealed under a KEK (every slot but `key:`). */
function kekSlot(slot: unknown): string {
  if (checkSlot(slot).startsWith(KEY_SLOT_PREFIX)) fail('header_invalid');
  return slot as string;
}

/** `P || "bundle\0" || user_id || "\0" || slot`; both parts printable ASCII (`non_ascii`). */
export function bundleAad(userId: unknown, slot: unknown): Uint8Array<ArrayBuffer> {
  if (typeof userId !== 'string' || userId === '') fail('header_invalid');
  if (!isPrintableAscii(userId)) fail('non_ascii');
  return concat(label(LABEL_BUNDLE), utf8(`${userId}\0${checkSlot(slot)}`));
}

/** `canonical({"kem": b64u(x25519 private), "sig": b64u(ed25519 seed), "v": 1})`. */
export function bundlePlaintext(identity: Identity): Uint8Array<ArrayBuffer> {
  return identity.revealPrivate((kem, sig) => canonical({ kem: b64uEncode(kem), sig: b64uEncode(sig), v: 1 }));
}

/** The identity of a bundle plaintext; exact key set, `v == 1`, canonical bytes (`header_invalid`). */
export async function parseBundlePlaintext(plaintext: Uint8Array): Promise<Identity> {
  const data = requireKeys(parseJson(plaintext), BUNDLE_KEYS);
  requireInt(data.v, 1, 1);
  if (!equalBytes(canonical(data), plaintext)) fail('header_invalid');
  return Identity.fromRaw(b64uDecode(data.kem, RAW_KEY_BYTES), b64uDecode(data.sig, RAW_KEY_BYTES));
}

/** Encrypts the identity for one slot; `nonce` only for test vectors. */
export async function sealBundle(
  kek: CryptoKey,
  userId: string,
  slot: string,
  identity: Identity,
  nonce?: Uint8Array,
): Promise<string> {
  const aad = bundleAad(userId, kekSlot(slot));
  return b64uEncode(await aead.sealBlob(kek, bundlePlaintext(identity), aad, nonce));
}

/** Decrypts a slot (`decrypt_failed` for a wrong KEK, user or slot) and parses the identity. */
export async function openBundle(kek: CryptoKey, userId: string, slot: string, sealed: string): Promise<Identity> {
  const aad = bundleAad(userId, kekSlot(slot));
  return parseBundlePlaintext(await aead.openBlob(kek, b64uDecode(sealed), aad));
}
