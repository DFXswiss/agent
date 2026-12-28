// The address of a subscription sealed for the members of one organization (04-crypto.md section 4.4d, ADR-1892
// section 6c as amended on 2026-12-23): the twin of `agent_hub.crypto.subaddress`.
//
// - `k_sa = HKDF(ikm=OK_e, info=P || "subscription-address")`,
// - plaintext `canonical({"email": email})` padded with zero bytes to `PLAIN_BYTES`,
// - `sealed = b64u(nonce(12) || AES-256-GCM(k_sa, padded, AAD))` with
//   `AAD = P || "subscription-address\0" || org_id || "\0" || epoch || "\0" || record_id`.
//
// The same address sealed for the owner of the record (ADR-1892 section 6e), under the owner's credential key (`CK` of a
// person, `OCK` of an organization), with the same plaintext, padding and length:
//
// - `k_oa = HKDF(ikm=cred_key, info=P || "owner-subscription-address")`,
// - `AAD = P || "owner-subscription-address\0" || owner_id || "\0" || epoch || "\0" || record_id`.
//
// `openAddress` and `openOwnerAddress` refuse another length or malformed b64u (`header_invalid`), a text that does not
// open (`decrypt_failed`), and a padding or plaintext that is not exactly the sealed form (`header_invalid`).
import { b64uDecode, b64uEncode } from '../encoding/b64u';
import { concat, fromUtf8, utf8 } from '../encoding/bytes';
import { canonical, parseJson } from '../encoding/json';
import * as aead from './aead';
import { fail } from './errors';
import * as F from './fields';
import { hkdfAesKey, KEY_BYTES } from './kdf';
import { label } from './labels';
import type { Secret } from './secret';

/** Info label of `k_sa` (without the prefix P). */
export const SUBSCRIPTION_ADDRESS = 'subscription-address';
export const LABEL_SUBSCRIPTION_ADDRESS = 'subscription-address\0';
/** Info label of `k_oa` (without the prefix P). */
export const OWNER_SUBSCRIPTION_ADDRESS = 'owner-subscription-address';
export const LABEL_OWNER_SUBSCRIPTION_ADDRESS = 'owner-subscription-address\0';
/** The padded plaintext: `{"email":""}` and an address of at most 254 characters with an escape for each of the at
 *  most 64 characters of its local part. */
export const PLAIN_BYTES = 344;
/** The decoded length of every sealed address. */
export const SEALED_BYTES = aead.NONCE_BYTES + PLAIN_BYTES + aead.TAG_BYTES;
/** The length of every sealed address as b64u text. */
export const SEALED_CHARS = 496;
export const MAX_EPOCH = 2 ** 31 - 1;
const EMAIL_RE = /^[!-?A-~]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63}){0,8}$/;

/** An address in the form of the subscription record (the pattern of
 *  `contracts/credentials/claude_subscription.json`). */
export const isAddress = (value: unknown): value is string =>
  typeof value === 'string' && value.length <= 254 && EMAIL_RE.test(value);

/** One of the two keys as a non-extractable AES-256-GCM key; the input key 32 bytes (`header_invalid`). */
function derived(key: Secret, info: string): Promise<CryptoKey> {
  if (key.length !== KEY_BYTES) fail('header_invalid');
  return hkdfAesKey(key, label(info));
}

/** `P || <name> || reader || "\0" || epoch || "\0" || record_id`: the reader an organization or the owner. */
function bound(name: string, reader: unknown, epoch: unknown, recordId: unknown): Uint8Array<ArrayBuffer> {
  const parts = [F.uuid(reader), String(F.requireInt(epoch, 1, MAX_EPOCH)), F.uuid(recordId)];
  return concat(label(name), utf8(parts.join('\0')));
}

/** `k_sa` of an organization key (`header_invalid` for one that is not 32 bytes). */
export const addressKey = (orgKey: Secret): Promise<CryptoKey> => derived(orgKey, SUBSCRIPTION_ADDRESS);

/** `P || "subscription-address\0" || org_id || "\0" || epoch || "\0" || record_id`. */
export const addressAad = (orgId: unknown, epoch: unknown, recordId: unknown): Uint8Array<ArrayBuffer> =>
  bound(LABEL_SUBSCRIPTION_ADDRESS, orgId, epoch, recordId);

/** `k_oa` of the owner's credential key (`header_invalid` for one that is not 32 bytes). */
export const ownerAddressKey = (credKey: Secret): Promise<CryptoKey> => derived(credKey, OWNER_SUBSCRIPTION_ADDRESS);

/** `P || "owner-subscription-address\0" || owner_id || "\0" || epoch || "\0" || record_id`. */
export const ownerAddressAad = (ownerId: unknown, epoch: unknown, recordId: unknown): Uint8Array<ArrayBuffer> =>
  bound(LABEL_OWNER_SUBSCRIPTION_ADDRESS, ownerId, epoch, recordId);

/** `canonical({"email": email})` of an address in the record's form (`header_invalid` otherwise). */
export function addressText(email: unknown): Uint8Array<ArrayBuffer> {
  if (!isAddress(email)) fail('header_invalid');
  return canonical({ email });
}

/** What an address is sealed for: the members of an organization. */
export interface AddressBinding {
  readonly orgId: string;
  readonly epoch: number;
  readonly recordId: string;
}

/** What an address is sealed for: the owner of the record, a user or an organization. */
export interface OwnerAddressBinding {
  readonly ownerId: string;
  readonly epoch: number;
  readonly recordId: string;
}

async function seal(key: Promise<CryptoKey>, aad: Uint8Array, email: string, nonce?: Uint8Array): Promise<string> {
  const text = addressText(email);
  const padded = concat(text, new Uint8Array(PLAIN_BYTES - text.length));
  return b64uEncode(await aead.sealBlob(await key, padded, aad, nonce));
}

async function open(key: Promise<CryptoKey>, aad: Uint8Array, sealed: unknown): Promise<string> {
  const secret = await key;
  const padded = await aead.openBlob(secret, b64uDecode(sealed, SEALED_BYTES), aad);
  let end = padded.length;
  while (end > 0 && padded[end - 1] === 0) end -= 1;
  const text = padded.subarray(0, end);
  const data = parseJson(text);
  const body = F.requireKeys(data, ['email']);
  if (fromUtf8(addressText(body.email)) !== fromUtf8(text)) fail('header_invalid');
  return body.email as string;
}

/** The b64u address sealed for an organization's members; `nonce` is fixed only by the test vectors. */
export async function sealAddress(
  orgKey: Secret,
  binding: AddressBinding,
  email: string,
  nonce?: Uint8Array,
): Promise<string> {
  const aad = addressAad(binding.orgId, binding.epoch, binding.recordId);
  return seal(addressKey(orgKey), aad, email, nonce);
}

/** The address of a sealed address bound to `binding` (twin of `open_address`). */
export async function openAddress(orgKey: Secret, binding: AddressBinding, sealed: unknown): Promise<string> {
  const aad = addressAad(binding.orgId, binding.epoch, binding.recordId);
  return open(addressKey(orgKey), aad, sealed);
}

/** The b64u address sealed for the owner of the record (twin of `seal_owner_address`). */
export async function sealOwnerAddress(
  credKey: Secret,
  binding: OwnerAddressBinding,
  email: string,
  nonce?: Uint8Array,
): Promise<string> {
  const aad = ownerAddressAad(binding.ownerId, binding.epoch, binding.recordId);
  return seal(ownerAddressKey(credKey), aad, email, nonce);
}

/** The address of a sealed address of the owner (twin of `open_owner_address`). */
export async function openOwnerAddress(
  credKey: Secret,
  binding: OwnerAddressBinding,
  sealed: unknown,
): Promise<string> {
  const aad = ownerAddressAad(binding.ownerId, binding.epoch, binding.recordId);
  return open(ownerAddressKey(credKey), aad, sealed);
}
