// The address of a subscription sealed for the members of one organization (04-crypto.md section 4.4d, ADR-1892
// section 6c as amended on 2026-12-23): the twin of `agent_hub.crypto.subaddress`.
//
// - `k_sa = HKDF(ikm=OK_e, info=P || "subscription-address")`,
// - plaintext `canonical({"email": email})` padded with zero bytes to `PLAIN_BYTES`,
// - `sealed = b64u(nonce(12) || AES-256-GCM(k_sa, padded, AAD))` with
//   `AAD = P || "subscription-address\0" || org_id || "\0" || epoch || "\0" || record_id`.
//
// `openAddress` refuses another length or malformed b64u (`header_invalid`), a text that does not open
// (`decrypt_failed`), and a padding or plaintext that is not exactly the sealed form (`header_invalid`).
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

/** `k_sa` as a non-extractable AES-256-GCM key; the organization key 32 bytes (`header_invalid`). */
export function addressKey(orgKey: Secret): Promise<CryptoKey> {
  if (orgKey.length !== KEY_BYTES) fail('header_invalid');
  return hkdfAesKey(orgKey, label(SUBSCRIPTION_ADDRESS));
}

/** `P || "subscription-address\0" || org_id || "\0" || epoch || "\0" || record_id`. */
export function addressAad(orgId: unknown, epoch: unknown, recordId: unknown): Uint8Array<ArrayBuffer> {
  const parts = [F.uuid(orgId), String(F.requireInt(epoch, 1, MAX_EPOCH)), F.uuid(recordId)];
  return concat(label(LABEL_SUBSCRIPTION_ADDRESS), utf8(parts.join('\0')));
}

/** `canonical({"email": email})` of an address in the record's form (`header_invalid` otherwise). */
export function addressText(email: unknown): Uint8Array<ArrayBuffer> {
  if (!isAddress(email)) fail('header_invalid');
  return canonical({ email });
}

/** What an address is sealed for. */
export interface AddressBinding {
  readonly orgId: string;
  readonly epoch: number;
  readonly recordId: string;
}

/** The b64u sealed address; `nonce` is fixed only by the test vectors. */
export async function sealAddress(
  orgKey: Secret,
  binding: AddressBinding,
  email: string,
  nonce?: Uint8Array,
): Promise<string> {
  const aad = addressAad(binding.orgId, binding.epoch, binding.recordId);
  const text = addressText(email);
  const padded = concat(text, new Uint8Array(PLAIN_BYTES - text.length));
  return b64uEncode(await aead.sealBlob(await addressKey(orgKey), padded, aad, nonce));
}

/** The address of a sealed address bound to `binding` (twin of `open_address`). */
export async function openAddress(orgKey: Secret, binding: AddressBinding, sealed: unknown): Promise<string> {
  const aad = addressAad(binding.orgId, binding.epoch, binding.recordId);
  const blob = b64uDecode(sealed, SEALED_BYTES);
  const padded = await aead.openBlob(await addressKey(orgKey), blob, aad);
  let end = padded.length;
  while (end > 0 && padded[end - 1] === 0) end -= 1;
  const text = padded.subarray(0, end);
  const data = parseJson(text);
  const body = F.requireKeys(data, ['email']);
  if (fromUtf8(addressText(body.email)) !== fromUtf8(text)) fail('header_invalid');
  return body.email as string;
}
