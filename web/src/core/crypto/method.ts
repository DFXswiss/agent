// The method-add signature and the proof text of the one account model (04-crypto.md section 4.18, ADR-563
// section 7), twin of `agent_hub.crypto.method`.
//
// `method_sig` is the identity's Ed25519 signature over
// `P || "method-add\0" || canonical({"bundle": b64u(SHA-256(bundle_ct_raw)), "kind", "material":
// b64u(SHA-256(material)), "method", "slot", "user"})` with the material of the kind (`MATERIAL_BYTES`): `passkey` –
// the 65-byte P-256 public key of the credential; `passphrase` – that key followed by the 192-byte OPAQUE record of its
// passphrase; `password` – the 192-byte OPAQUE record; `key` – `kem_pub || sig_pub`; `recovery` – the raw 16-byte
// `recovery_id`. `method` is the method's UUIDv7 (`""` for `recovery`), and the slot must be one of the kind.
// `methodText` takes the two hashes as `GET /v1/me` lists them, so a client checks a signature without the slot.
//
// `proofText`: `P || "method-proof\0" || canonical({"ceremony","challenge","key_id","user"})`, signed by an access
// key in a proof ceremony (section 5.14.5).
import { b64uDecode, b64uEncode } from '../encoding/b64u';
import { concat } from '../encoding/bytes';
import { canonical } from '../encoding/json';
import { checkSlot, KEY_SLOT_PREFIX, PASSWORD_SLOT, RECOVERY_SLOT } from './bundle';
import { fail } from './errors';
import { b64uBytes, literal, requireBytes, uuid } from './fields';
import { ed25519Sign, ed25519VerifyB64u, P256_POINT_BYTES } from './keys';
import * as L from './labels';
import { sha256 } from './subtle';

export const HASH_BYTES = 32;
export const CHALLENGE_BYTES = 32;
export const OPAQUE_RECORD_BYTES = 192;

/** The length of the material of every kind. */
export const MATERIAL_BYTES: Readonly<Record<string, number>> = {
  passkey: P256_POINT_BYTES,
  passphrase: P256_POINT_BYTES + OPAQUE_RECORD_BYTES,
  password: OPAQUE_RECORD_BYTES,
  key: 64,
  recovery: 16,
};
const SLOT_OF_KIND: Readonly<Record<string, string>> = {
  passkey: 'passkey:',
  passphrase: 'passphrase:',
  password: PASSWORD_SLOT,
  key: KEY_SLOT_PREFIX,
  recovery: RECOVERY_SLOT,
};

/** A kind of `MATERIAL_BYTES` (`header_invalid` otherwise). */
export function checkKind(kind: unknown): string {
  if (typeof kind !== 'string' || !Object.hasOwn(MATERIAL_BYTES, kind)) fail('header_invalid');
  return kind;
}

/** `b64u(SHA-256(material))` of a material of the kind's length (`header_invalid` otherwise). */
export async function materialHash(kind: string, material: Uint8Array): Promise<string> {
  return b64uEncode(await sha256(requireBytes(material, MATERIAL_BYTES[checkKind(kind)]!)));
}

/** `b64u(SHA-256(bundle_ct_raw))` of a slot ciphertext (b64u text; `header_invalid` otherwise). */
export async function bundleHash(bundleCt: unknown): Promise<string> {
  return b64uEncode(await sha256(b64uDecode(bundleCt)));
}

function slotOf(kind: string, slot: unknown): string {
  const checked = checkSlot(slot);
  const own = SLOT_OF_KIND[kind]!;
  if (checked !== own && !(own.endsWith(':') && checked.startsWith(own))) fail('header_invalid');
  return checked;
}

function methodOf(kind: string, methodId: unknown): string {
  if (kind === 'recovery') {
    literal(methodId, '');
    return '';
  }
  return uuid(methodId);
}

/** The fields of a method-add text with the two hashes. */
export interface MethodFields {
  readonly kind: unknown;
  readonly methodId: unknown;
  readonly materialHash: unknown;
  readonly slot: unknown;
  readonly bundleHash: unknown;
  readonly userId: unknown;
}

/** The method-add text from the two hashes (`header_invalid` for a malformed field). */
export function methodText(f: MethodFields): Uint8Array<ArrayBuffer> {
  const kind = checkKind(f.kind);
  const fields = {
    bundle: b64uBytes(f.bundleHash, HASH_BYTES),
    kind,
    material: b64uBytes(f.materialHash, HASH_BYTES),
    method: methodOf(kind, f.methodId),
    slot: slotOf(kind, f.slot),
    user: uuid(f.userId),
  };
  return concat(L.label(L.LABEL_METHOD_ADD), canonical(fields));
}

/** The method-add text of a method's material and the slot ciphertext it writes. */
export async function methodAddText(f: {
  readonly kind: string;
  readonly methodId: string;
  readonly material: Uint8Array;
  readonly slot: string;
  readonly bundleCt: string;
  readonly userId: string;
}): Promise<Uint8Array<ArrayBuffer>> {
  return methodText({
    kind: f.kind,
    methodId: f.methodId,
    materialHash: await materialHash(f.kind, f.material),
    slot: f.slot,
    bundleHash: await bundleHash(f.bundleCt),
    userId: f.userId,
  });
}

/** `method_sig` (b64u): the identity's signature over a method-add text. */
export async function signMethod(identitySig: CryptoKey, text: Uint8Array): Promise<string> {
  return b64uEncode(await ed25519Sign(identitySig, text));
}

/** `signature_invalid` unless `methodSig` is the identity's signature over the method-add text. */
export function verifyMethod(identitySigPub: Uint8Array, methodSig: unknown, text: Uint8Array): Promise<void> {
  return ed25519VerifyB64u(identitySigPub, methodSig, text);
}

/** The fields of `proofText`. */
export interface ProofFields {
  readonly ceremonyId: unknown;
  readonly challenge: Uint8Array;
  readonly keyId: unknown;
  readonly userId: unknown;
}

/** The text an access key signs in a proof ceremony. */
export function proofText(f: ProofFields): Uint8Array<ArrayBuffer> {
  const fields = {
    ceremony: uuid(f.ceremonyId),
    challenge: b64uEncode(requireBytes(f.challenge, CHALLENGE_BYTES)),
    key_id: uuid(f.keyId),
    user: uuid(f.userId),
  };
  return concat(L.label(L.LABEL_METHOD_PROOF), canonical(fields));
}
