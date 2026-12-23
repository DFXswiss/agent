// The e-mail address of every subscription a reader may see, the one name of a subscription (owner order of
// 2026-12-23: "bei all diesen abos muss die email addresse des abos stehen. 'name nocht nicht bekannt' ist nicht
// erlaubt"; ADR-1892 section 6c as amended on 2026-12-23).
//
// The address stands in the subscription's sealed record, which only its owner opens - a person with the own `CK`, an
// organization's admins with the organization's credential key (ADR-1892 section 2). A member who sees a subscription
// only because its sessions may use it (ADR-703, ADR-788) opens nothing of the record. So the record carries its address
// once more, sealed for the members of each organization whose members may see a row of it, with that organization's
// member key (04-crypto.md section 4.4d, `core/crypto/subaddress.ts`). The hub stores the sealed text beside the record
// (`hub.subscription_address`) and returns it with each row of the answers that name the subscription - one more
// statement of the hub, no request of the browser per row:
//
// - Reading (`hubAddress`, `openAddressOf`): a shared row of `GET /v1/me/subscriptions` and a served subscription of a
//   session carry `address` - sealed for one of the reader's organizations, or why there is none (`HubMissing`). The
//   browser opens it with the member key of that organization and epoch at every load of the page; nothing is kept
//   across page loads (owner rule 2026-12-10, "Das Frontend zeigt an, was in der Datenbank steht").
// - Writing (`addressWrites`, `writeAddresses`): the client that opened the record - the owner's for a person's record
//   (`own_addresses` of the same list), an admin's for an organization's (`addresses` of
//   `GET /v1/orgs/{org}/subscriptions?records=sealed`) - seals the record's address for every organization where the hub
//   names it due (missing, cleared by a login with a new account, sealed under an older epoch) or where the stored one
//   opens to another address, one request per record (`PUT /v1/subscriptions/{id}/addresses`), each only while the load
//   that read it is still the newest of its page (`live`).
// - Limit 1: a login with a new account runs on a platform device that holds no member key; the hub clears the stored
//   addresses with the record's write (`admins_login`, `owner_login`) and the next visit of the writer stores new ones.
// - Limit 2: the operator's pool reaches organizations the operator is no member of; nobody can seal an address for such
//   an organization (`outside`).
import { isAddress, openAddress, sealAddress } from '../crypto/subaddress';
import { fetchRecord, openRecord, ownKeys } from '../credentials/records';
import { epochKey, ORG } from '../log/state';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { orgEntry } from '../store/slices/orgs';
import type { StoreState } from '../store/store';

export { isAddress };

/** The record kind of the second program's subscription login (`contracts/credentials/openai_subscription.json`). */
export const PROGRAM_KIND = 'openai_subscription';
/** The claim of the provider's access token that names the account's profile (`{email}`), beside a plain `email`. */
export const PROFILE_CLAIM = 'https://api.openai.com/profile';

/**
 * The address the access token of the second program's login names (decision of 2026-12-23: no contract change): the
 * stored record (`openai_subscription`) holds the program's access token, a JWT whose payload names the account in
 * `https://api.openai.com/profile`.`email` (else a plain `email` claim). Its payload is only read, not verified: the
 * record itself is verified and opened with the owner's key before, and nothing but the address is taken from it. Null
 * for a token that is no JWT or names no address in the form of the record (a token pasted by hand may be neither).
 */
export function tokenAddress(token: unknown): string | null {
  if (typeof token !== 'string') return null;
  const parts = token.split('.');
  if (parts.length !== 3 || parts[1]!.length > 16384) return null;
  try {
    const base = parts[1]!.replace(/-/g, '+').replace(/_/g, '/');
    const text = new TextDecoder('utf-8', { fatal: true }).decode(
      Uint8Array.from(atob(base + '='.repeat((4 - (base.length % 4)) % 4)), (char) => char.charCodeAt(0)),
    );
    const claims: unknown = JSON.parse(text);
    if (!isRecord(claims)) return null;
    const profile = claims[PROFILE_CLAIM];
    const email = isRecord(profile) && isAddress(profile.email) ? profile.email : claims.email;
    return isAddress(email) ? email : null;
  } catch {
    return null;
  }
}

/** The reasons the hub names for a row without an address (`agent_hub.subscriptions.addresses.MISSING`). */
export const HUB_MISSING = ['admins', 'owner', 'admins_login', 'owner_login', 'outside'] as const;
export type HubMissing = (typeof HUB_MISSING)[number];

/** Why a subscription shows no address (`subscriptions.address.missing.*`): the hub's reasons (`HubMissing`),
 *  `unopened` a sealed address that does not open here, `unloaded` an answer without the address or a key of the
 *  organization the browser has not loaded, and the reasons of an own row: `none` an own record that names none,
 *  `unverifiable` one that does not verify, `program` the second program's login whose token names none, `file` a token
 *  file, `gone` a subscription no longer in the reader's list; `loading` while it is opened. */
export type MissingReason =
  HubMissing | 'unopened' | 'unloaded' | 'loading' | 'none' | 'unverifiable' | 'program' | 'file' | 'gone';

/** A sealed address as the hub returns it. */
export interface SealedAddress {
  readonly orgId: string;
  readonly epoch: number;
  readonly sealed: string;
}

/** The address of a row as the hub returns it: sealed, or why there is none. */
export type HubAddress = { readonly sealed: SealedAddress } | { readonly missing: HubMissing };

/** What the reader shows of an address. */
export type RowAddress =
  { readonly status: 'found'; readonly email: string } | { readonly status: 'missing'; readonly reason: MissingReason };

const sealedOf = (value: unknown): SealedAddress | null =>
  isRecord(value) &&
  typeof value.org_id === 'string' &&
  Number.isSafeInteger(value.epoch) &&
  typeof value.sealed === 'string'
    ? { orgId: value.org_id, epoch: value.epoch as number, sealed: value.sealed }
    : null;

/** The hub's `address` of a row; null for an answer without one (an older hub) or a malformed one. */
export function hubAddress(value: unknown): HubAddress | null {
  if (!isRecord(value)) return null;
  const sealed = sealedOf(value.sealed);
  if (sealed !== null && value.missing === null) return { sealed };
  if (value.sealed === null && HUB_MISSING.includes(value.missing as HubMissing))
    return { missing: value.missing as HubMissing };
  return null;
}

/** The member key of `org` at `epoch` the browser holds, null when it holds none (not loaded, or not a member). */
function memberKey(state: StoreState, org: string, epoch: number) {
  return orgEntry(state.orgs, org).keys.get(epochKey(ORG, org, epoch)) ?? null;
}

/** The address of the subscription `recordId` as the reader may read it (module comment). */
export async function openAddressOf(
  state: StoreState,
  recordId: string,
  address: HubAddress | null,
): Promise<RowAddress> {
  if (address === null) return { status: 'missing', reason: 'unloaded' };
  if ('missing' in address) return { status: 'missing', reason: address.missing };
  const { orgId, epoch, sealed } = address.sealed;
  const key = memberKey(state, orgId, epoch);
  if (key === null) return { status: 'missing', reason: 'unloaded' };
  try {
    return { status: 'found', email: await openAddress(key, { orgId, epoch, recordId }, sealed) };
  } catch {
    return { status: 'missing', reason: 'unopened' };
  }
}

/** A record whose addresses its writer keeps (`own_addresses`, `addresses` of an organization's list). */
export interface AddressEntry {
  readonly id: string;
  readonly kind: string;
  readonly sealed: readonly SealedAddress[];
  readonly due: readonly string[];
}

/** The checked entries of `own_addresses` or `addresses` (a malformed entry is left out; an older hub sends none). */
export function addressEntries(value: unknown): AddressEntry[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((item): AddressEntry[] => {
    if (!isRecord(item) || typeof item.id !== 'string' || typeof item.kind !== 'string') return [];
    if (!Array.isArray(item.sealed) || !Array.isArray(item.due)) return [];
    const sealed = item.sealed.map(sealedOf).filter((found) => found !== null);
    const due = item.due.filter((org): org is string => typeof org === 'string');
    return [{ id: item.id, kind: item.kind, sealed, due }];
  });
}

/** The addresses of one record to write: the organizations and the address its opened record names. */
export interface AddressWrite {
  readonly id: string;
  readonly email: string;
  readonly orgs: readonly string[];
}

/**
 * What the writer's browser writes (module comment): for every entry whose opened record names an address (`emails`,
 * by record ID), the organizations the hub names due and those whose stored address opens to another one or not at
 * all - only those whose current member key the browser holds.
 */
export async function addressWrites(
  state: StoreState,
  entries: readonly AddressEntry[],
  emails: ReadonlyMap<string, string>,
): Promise<AddressWrite[]> {
  const writes: AddressWrite[] = [];
  for (const entry of entries) {
    const email = emails.get(entry.id);
    if (email === undefined || !isAddress(email)) continue;
    const orgs = new Set(entry.due);
    for (const item of entry.sealed) {
      const opened = await openAddressOf(state, entry.id, { sealed: item });
      if (opened.status !== 'found' || opened.email !== email) orgs.add(item.orgId);
    }
    const writable = [...orgs].filter((org) => currentKey(state, org) !== null).sort();
    if (writable.length > 0) writes.push({ id: entry.id, email, orgs: writable });
  }
  return writes;
}

/** The current epoch of `org`'s member key and that key, null when the browser holds no verified log or key. */
function currentKey(state: StoreState, org: string) {
  const log = orgEntry(state.orgs, org).log?.state ?? null;
  if (log === null) return null;
  const epoch = log.epoch(ORG, org);
  const key = memberKey(state, org, epoch);
  return key === null ? null : { epoch, key };
}

/** Seals and stores `writes`, one request per record, each only while `live()` (the load that read them is still the
 *  newest of its page and nobody signed out); a record whose write fails keeps its rows saying why. Returns the number
 *  of records written. */
export async function writeAddresses(
  context: Pick<RequestsContext, 'client' | 'store'>,
  writes: readonly AddressWrite[],
  live: () => boolean,
): Promise<number> {
  let written = 0;
  for (const write of writes) {
    if (!live()) return written;
    const state = context.store.getState();
    const addresses = [];
    for (const org of write.orgs) {
      const found = currentKey(state, org);
      if (found === null) continue;
      const sealed = await sealAddress(found.key, { orgId: org, epoch: found.epoch, recordId: write.id }, write.email);
      addresses.push({ org_id: org, epoch: found.epoch, sealed });
    }
    if (addresses.length === 0 || !live()) continue;
    try {
      await context.client.request('PUT', `/v1/subscriptions/${encodeURIComponent(write.id)}/addresses`, {
        body: { addresses },
      });
      written += 1;
    } catch {
      // the rows of the record keep naming the reason; the next load writes it again
    }
  }
  return written;
}

/** The owner's own login of the second program as its opened record names it. */
export interface ProgramAddress {
  readonly id: string;
  /** The address its access token names (`tokenAddress`), null when it names none. */
  readonly email: string | null;
}

/** The address of the owner's own login of the second program, opened from its stored record at every call (its
 *  address from its access token, `tokenAddress`): null without a record, `unopened` when it could not be read or
 *  opened (no session, a failed read, a record that does not open). */
export async function ownProgramAddress(context: RequestsContext): Promise<ProgramAddress | 'unopened' | null> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) return 'unopened';
  try {
    const record = await fetchRecord(context, PROGRAM_KIND);
    if (record === null) return null;
    const opened = await openRecord(context, PROGRAM_KIND, record, await ownKeys(context, userId, identity));
    return { id: String(opened.header.id), email: tokenAddress(isRecord(opened.body) ? opened.body.token : null) };
  } catch {
    return 'unopened';
  }
}

/** The address a row of the owner's own login of the second program shows (`ownProgramAddress`). */
export function programAddress(found: ProgramAddress | 'unopened' | null, id: string): RowAddress {
  if (found === 'unopened') return { status: 'missing', reason: 'unopened' };
  if (found === null || found.id !== id) return { status: 'missing', reason: 'unloaded' };
  return found.email === null ? { status: 'missing', reason: 'program' } : { status: 'found', email: found.email };
}
