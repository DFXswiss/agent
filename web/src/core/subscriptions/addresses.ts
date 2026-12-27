// The e-mail address of every subscription a reader may see, the one name of a subscription (owner order of
// 2026-12-23: every subscription shows its e-mail address; ADR-1892 section 6e: none is stored without it).
//
// The hub stores the address sealed beside the record, in the transaction that stores the record, and never sees it:
//
// - `address` for its owner, under the owner's credential key (04-crypto.md section 4.4d): the lists of the owner
//   return it with each record (`own_addresses` of `GET /v1/me/subscriptions`, `addresses` of an organization's list).
//   A record whose body names no address (an earlier setup token) is titled by it (`storedAddress`); only a record from
//   before the rule may have none, and that one asks its owner to log it in (`need`, cause `address_unknown`).
// - one per organization for its members, who open nothing of the record (ADR-703, ADR-788): a shared row of
//   `GET /v1/me/subscriptions`, a served subscription of a session, an entry of "Who used how much" (`usage.ts`) and a
//   counted subscription of the AI value overview (`core/costs/value.ts`) carry it (`hubAddress`), and the browser
//   opens it with the member key of that organization and epoch at every load of the page (`openAddressOf`); nothing is
//   kept across page loads (CONTRIBUTING.md: the frontend shows what the database holds). The hub names a row only
//   once its address is stored.
//
// This module only reads: the address is written with the record itself (`core/credentials/address.ts`), never by the
// visit of a page. An address that is not opened here (its key not loaded yet, or a text that does not open) is null,
// and the place that names the subscription shows its record ID (`subscriptionNames` of `ui/subscriptions/texts.ts`).
import { memberKey, PROGRAM_KIND, programEmail } from '../credentials/address';
import { fetchRecord, openRecord, ownKeys } from '../credentials/records';
import type { Secret } from '../crypto/secret';
import { openAddress, openOwnerAddress } from '../crypto/subaddress';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import type { StoreState } from '../store/store';

export { isAddress, PROFILE_CLAIM, PROGRAM_KIND, programEmail, tokenAddress } from '../credentials/address';

/** An address sealed for the members of one organization. */
export interface SealedAddress {
  readonly orgId: string;
  readonly epoch: number;
  readonly sealed: string;
}

/** The hub's `address` of a row; null for a malformed one. */
export function hubAddress(value: unknown): SealedAddress | null {
  const found = isRecord(value) ? value.sealed : null;
  return isRecord(found) &&
    typeof found.org_id === 'string' &&
    Number.isSafeInteger(found.epoch) &&
    typeof found.sealed === 'string'
    ? { orgId: found.org_id, epoch: found.epoch as number, sealed: found.sealed }
    : null;
}

/** The address of the subscription `recordId` as the reader may read it, null when it does not open here (module
 *  comment). */
export async function openAddressOf(
  state: StoreState,
  recordId: string,
  address: SealedAddress | null,
): Promise<string | null> {
  if (address === null) return null;
  const { orgId, epoch, sealed } = address;
  const key = memberKey(state, orgId, epoch);
  if (key === null) return null;
  try {
    return await openAddress(key, { orgId, epoch, recordId }, sealed);
  } catch {
    return null;
  }
}

/** The address of a record sealed for its owner, as the owner's lists return it. */
export interface AddressEntry {
  readonly id: string;
  /** The version of the record the hub read it with. */
  readonly version: number;
  /** Null only for a record from before the rule that has none. */
  readonly address: { readonly epoch: number; readonly sealed: string } | null;
}

/** The checked entries of `own_addresses` or `addresses`, by record ID (a malformed entry is left out). */
export function addressEntries(value: unknown): ReadonlyMap<string, AddressEntry> {
  const entries = new Map<string, AddressEntry>();
  for (const item of Array.isArray(value) ? value : []) {
    if (!isRecord(item) || typeof item.id !== 'string' || !Number.isSafeInteger(item.version)) continue;
    const found = item.address;
    const address =
      isRecord(found) && Number.isSafeInteger(found.epoch) && typeof found.sealed === 'string'
        ? { epoch: found.epoch as number, sealed: found.sealed }
        : null;
    entries.set(item.id, { id: item.id, version: item.version as number, address });
  }
  return entries;
}

/** A credential key of an owner by epoch (`OwnKey`, `OrgKey`). */
export interface EpochKey {
  readonly epoch: number;
  readonly key: Secret;
}

/** The address the hub holds for the record `owner` opened, opened with the owner's credential keys; null without one.
 *  `version` is the one of the opened record: an entry read for another version may name the account a login replaced
 *  in between, so it names nothing. */
export async function storedAddress(
  owner: string,
  keys: readonly EpochKey[],
  entry: AddressEntry | undefined,
  version: number,
): Promise<string | null> {
  if (entry === undefined || entry.address === null || entry.version !== version) return null;
  const { epoch, sealed } = entry.address;
  const key = keys.find((item) => item.epoch === epoch)?.key;
  if (key === undefined) return null;
  try {
    return await openOwnerAddress(key, { ownerId: owner, epoch, recordId: entry.id }, sealed);
  } catch {
    return null;
  }
}

/** The stored address of one record whose body names none, for a write of it: read from its owner's list (`org` for a
 *  record of that organization) and opened by `storedAddress`. */
export async function readStoredAddress(
  context: RequestsContext,
  record: { readonly id: string; readonly version: number; readonly owner: string; readonly org?: string | undefined },
  keys: readonly EpochKey[],
): Promise<string | null> {
  const { id, version, owner, org } = record;
  const path =
    org === undefined
      ? '/v1/me/subscriptions?shared=brief'
      : `/v1/orgs/${encodeURIComponent(org)}/subscriptions?records=sealed`;
  const body = await context.client.request('GET', path);
  const entries = isRecord(body) ? addressEntries(org === undefined ? body.own_addresses : body.addresses) : null;
  return storedAddress(owner, keys, entries?.get(id), version);
}

/** The owner's own login of the second program and its account's address. */
export interface ProgramAddress {
  readonly id: string;
  readonly email: string | null;
}

/** The address of the owner's own login of the second program at this read: the one its opened record names
 *  (`programEmail`), else the stored one (`readStoredAddress`); null without a record or when it does not open here. */
export async function ownProgramAddress(context: RequestsContext): Promise<ProgramAddress | null> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) return null;
  try {
    const record = await fetchRecord(context, PROGRAM_KIND);
    if (record === null) return null;
    const keys = await ownKeys(context, userId, identity);
    const { header, body } = await openRecord(context, PROGRAM_KIND, record, keys);
    const id = String(header.id);
    const target = { id, version: header.version as number, owner: userId };
    return { id, email: programEmail(body) ?? (await readStoredAddress(context, target, keys)) };
  } catch {
    return null;
  }
}
