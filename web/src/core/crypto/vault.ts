// Vault item records of the agent vault (04-crypto.md section 4.4a, ADR-101 decision 1, ADR-904 decision 2), twin of
// `agent_hub.crypto.vault` (and its runner copy, which the agent tool uses). The form of a credential record
// (`crypto/credential.ts`) with the collection in place of the owner: `scope` names the key the item is sealed under -
// `cred` (a personal collection, `scope_id` the user, the user's `CK_e`), `wg` (a workgroup's `WK_e`) or `org` (an
// organization's `OK_e`) - and `kind` the kind of the item (`KINDS`). `ct = AES-GCM(k_vault, body, AAD =
// canonical(header))` with `k_vault = HKDF(scope_key_e, salt = header.salt, info = P || "vault-item")`; `sig =
// Ed25519_author(P || "vault-sig\0" || canonical(header) || ct_raw)`. The body is opaque here (`vault/items.ts`).
// The shared vectors `contracts/vectors/vault.json` check both implementations against each other.
import { fail } from './errors';
import * as F from './fields';
import { SALT_BYTES, vaultKey } from './kdf';
import { LABEL_VAULT_SIG } from './labels';
import type { Secret } from './secret';
import * as signed from './signed';

export const VERSION = 1;
export const ALG = 'A256GCM-HKDF';
export const HEADER_KEYS = [
  'v',
  'alg',
  'id',
  'scope',
  'scope_id',
  'kind',
  'version',
  'epoch',
  'author',
  'ts',
  'salt',
  'nonce',
];
/** The keys a collection is sealed under: the owner's `CK` (personal), a workgroup's `WK`, an organization's `OK`. */
export const SCOPES = ['cred', 'wg', 'org'] as const;
/** The kinds of an item (ADR-101 decision 1; `api_key` holds an API key or a token). */
export const KINDS = [
  'login',
  'api_key',
  'mailbox',
  'ssh_key',
  'totp',
  'certificate',
  'secure_note',
  'telegram_account',
] as const;
/** The sealed body of one item (the `ct` bound of `contracts/common.json` `vault_record`). */
export const MAX_CT_BYTES = 64 * 1024;

/** Exact key set, `v`, `alg`, `scope` and `kind` from their closed lists and value formats (the reference's order). */
export function checkHeader(value: unknown): F.Fields {
  const header = F.headerDict(value, HEADER_KEYS);
  F.literal(header.v, VERSION);
  F.literal(header.alg, ALG);
  F.uuid(header.id);
  if (!(SCOPES as readonly unknown[]).includes(header.scope) || !(KINDS as readonly unknown[]).includes(header.kind)) {
    fail('header_invalid');
  }
  F.uuid(header.scope_id);
  F.requireInt(header.version, 1);
  F.requireInt(header.epoch, 1);
  F.uuid(header.author);
  F.time(header.ts);
  F.b64uBytes(header.salt, SALT_BYTES);
  F.b64uBytes(header.nonce, 12);
  return header;
}

export const FORMAT: signed.Format = {
  checkHeader,
  deriveKey: vaultKey,
  sigLabel: LABEL_VAULT_SIG,
  maxCt: () => MAX_CT_BYTES,
};

export interface HeaderInput {
  id: string;
  scope: string;
  scope_id: string;
  kind: string;
  version: number;
  epoch: number;
  author: string;
  ts: string;
}

/** The checked header fields without `salt` and `nonce` (`sealItem` draws those). */
export function newHeader(input: HeaderInput): F.Fields {
  return signed.checkFields(FORMAT, { v: VERSION, alg: ALG, ...input });
}

/** Encrypts the body JSON under the collection's scope key of the header's epoch and signs as the author. */
export function sealItem(
  scopeKey: Secret,
  fields: unknown,
  body: Uint8Array,
  author: CryptoKey,
  fixedSaltNonce?: readonly [Uint8Array, Uint8Array],
): Promise<signed.Sealed> {
  return signed.seal(FORMAT, scopeKey, fields, body, author, fixedSaltNonce);
}

/** Structure, header, size and signature without any key; returns the checked header. */
export async function verifyItem(record: unknown, authorSigPublic: Uint8Array): Promise<F.Fields> {
  return (await signed.verify(FORMAT, record, authorSigPublic)).header;
}

/** `verifyItem`, then decrypt. */
export function openItem(scopeKey: Secret, record: unknown, authorSigPublic: Uint8Array): Promise<Uint8Array> {
  return signed.open(FORMAT, scopeKey, record, authorSigPublic);
}
