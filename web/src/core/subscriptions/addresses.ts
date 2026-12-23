// The e-mail address of every subscription a reader may see, the one name of a subscription (owner order of
// 2026-12-23: every subscription shows its e-mail address, a placeholder name is not allowed; ADR-1892 section 6c as
// amended on 2026-12-23).
//
// The address stands in the subscription's sealed record, which only its owner opens - a person with the own `CK`, an
// organization's admins with the organization's credential key (ADR-1892 section 2). A member who sees a subscription
// only because its sessions may use it (ADR-703, ADR-788) opens nothing of the record. So the record carries its
// address once more, sealed for the members of each organization whose members may see a row of it, with that
// organization's member key (04-crypto.md section 4.4d, `core/crypto/subaddress.ts`). The hub stores the sealed text
// beside the record (`hub.subscription_address`) and returns it with each row of the answers that name the
// subscription - one more statement of the hub, no request of the browser per row:
//
// - Reading (`hubAddress`, `openAddressOf`): a shared row of `GET /v1/me/subscriptions` and a served subscription of a
//   session carry `address` - sealed for one of the reader's organizations, or why there is none (`HubMissing`). The
//   browser opens it with the member key of that organization and epoch at every load of the page; nothing is kept
//   across page loads (CONTRIBUTING.md: the frontend shows what the database holds).
// - Writing (`addressWrites`, `writeAddresses`): the client that opened the record - the owner's for a person's record
//   (`own_addresses` of the same list), an admin's for an organization's (`addresses` of
//   `GET /v1/orgs/{org}/subscriptions?records=sealed`) - seals the record's address for every organization where the
//   hub names it due (missing, cleared by a login with a new account, sealed under an older epoch) or where the stored
//   one opens to another address, in requests of at most `MAX_WRITE` addresses (`PUT /v1/subscriptions/{id}/addresses`)
//   that name the record version the load read, each only while the load that read it is still the newest of its page
//   (`live`). A version the hub no longer holds is refused (`stale`) and the page loads again; a verified record that
//   names no address ends the stored ones (`sealed` null); a record that did not open is never written. Every record
//   ends with an outcome (`AddressOutcome`) the page shows.
// - Limit 1: a login with a new account runs on a platform device that holds no member key; the hub clears the stored
//   addresses with the record's write (`admins_login`, `owner_login`) and the next visit of the writer stores new ones.
// - Limit 2: the operator's pool reaches organizations the operator is no member of; nobody can seal an address for
//   such an organization (`outside`), and the hub shows none stored before the operator left: only the operator who
//   owns the subscription can store it, once a member again.
// - `absent`: the writer's verified record names no address (a setup token), so the stored one ended.
import { isAddress, openAddress, sealAddress } from '../crypto/subaddress';
import { fetchRecord, openRecord, ownKeys } from '../credentials/records';
import { epochKey, ORG } from '../log/state';
import { isRecord } from '../registry';
import { type RequestsContext, requestErrorCode } from '../requests/client';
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
export const HUB_MISSING = ['admins', 'owner', 'admins_login', 'owner_login', 'outside', 'absent'] as const;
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
  /** The record's version the hub stored when it answered: the version every write of this load names. */
  readonly version: number;
  readonly sealed: readonly SealedAddress[];
  readonly due: readonly string[];
}

/** The checked entries of `own_addresses` or `addresses` (a malformed entry is left out; an older hub sends none). */
export function addressEntries(value: unknown): AddressEntry[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((item): AddressEntry[] => {
    if (!isRecord(item) || typeof item.id !== 'string' || typeof item.kind !== 'string') return [];
    if (!Number.isSafeInteger(item.version) || (item.version as number) < 1) return [];
    if (!Array.isArray(item.sealed) || !Array.isArray(item.due)) return [];
    const sealed = item.sealed.map(sealedOf).filter((found) => found !== null);
    const due = item.due.filter((org): org is string => typeof org === 'string');
    return [{ id: item.id, kind: item.kind, version: item.version as number, sealed, due }];
  });
}

/** What the writer opened of its records, by record ID: the address a verified record names, null when it names none.
 *  A record that did not open (a failed read, a record that does not verify) is not named: nothing of it is written. */
export type OpenedAddresses = ReadonlyMap<string, string | null>;

/** The addresses of one record to write: the version the load read, the organizations, and the address its opened
 *  record names - null when it names none, which ends the stored ones (`absent`). */
export interface AddressWrite {
  readonly id: string;
  readonly version: number;
  readonly email: string | null;
  readonly orgs: readonly string[];
}

/** The most addresses one request names (`MAX_WRITE` of `agent_hub.subscriptions.addresses`); a record due in more
 *  organizations is written in several requests. */
export const MAX_WRITE = 50;

/** What became of the addresses of one record: `written`; `stale` - the hub holds a newer version than the load read
 *  (`409 version_conflict`), so the page loads again; `unreadable` - its record did not open, so nothing was written
 *  and its rows keep the hub's reason; `unwritable` - the browser holds no current member key of an organization it is
 *  due in; `failed` - the hub refused or did not answer (`code`). */
export type AddressOutcome =
  | { readonly id: string; readonly status: 'written' | 'stale' | 'unreadable' | 'unwritable' }
  | { readonly id: string; readonly status: 'failed'; readonly code: string };

/**
 * What the writer's browser writes (module comment): for every entry whose record it opened (`opened`), the
 * organizations the hub names due and those whose stored address opens to another one or not at all - and, for a
 * record that names no address, every organization that still holds one -, only those whose current epoch the browser
 * knows from the verified log and, for an address to seal, whose current member key it holds. An entry with work whose
 * record did not open is `unreadable`; one with an organization the browser cannot write is `unwritable` (its other
 * organizations are written).
 */
export async function addressWrites(
  state: StoreState,
  entries: readonly AddressEntry[],
  opened: OpenedAddresses,
): Promise<{ readonly writes: AddressWrite[]; readonly outcomes: AddressOutcome[] }> {
  const writes: AddressWrite[] = [];
  const outcomes: AddressOutcome[] = [];
  for (const entry of entries) {
    if (!opened.has(entry.id)) {
      if (entry.due.length > 0 || entry.sealed.length > 0) outcomes.push({ id: entry.id, status: 'unreadable' });
      continue;
    }
    const found = opened.get(entry.id) ?? null;
    const email = isAddress(found) ? found : null;
    const orgs = new Set(entry.due);
    for (const item of entry.sealed) {
      if (email === null) {
        orgs.add(item.orgId);
        continue;
      }
      const shown = await openAddressOf(state, entry.id, { sealed: item });
      if (shown.status !== 'found' || shown.email !== email) orgs.add(item.orgId);
    }
    const writable = [...orgs].filter((org) => writableIn(state, org, email)).sort();
    if (writable.length < orgs.size) outcomes.push({ id: entry.id, status: 'unwritable' });
    if (writable.length > 0) writes.push({ id: entry.id, version: entry.version, email, orgs: writable });
  }
  return { writes, outcomes };
}

/** Whether the browser can write the address of `org`: the verified log names its current epoch and, for an address to
 *  seal, the browser holds that epoch's member key. */
function writableIn(state: StoreState, org: string, email: string | null): boolean {
  return email === null ? currentEpoch(state, org) !== null : currentKey(state, org) !== null;
}

/** The current epoch of `org`'s member key from its verified log, null without one. */
function currentEpoch(state: StoreState, org: string): number | null {
  const log = orgEntry(state.orgs, org).log?.state ?? null;
  return log === null ? null : log.epoch(ORG, org);
}

/** The current epoch of `org`'s member key and that key, null when the browser holds no verified log or key. */
function currentKey(state: StoreState, org: string) {
  const epoch = currentEpoch(state, org);
  if (epoch === null) return null;
  const key = memberKey(state, org, epoch);
  return key === null ? null : { epoch, key };
}

/** The items of one record's write: each organization's address sealed under its current epoch, or `sealed` null for a
 *  record that names none; an organization the browser can no longer write is left out. */
async function writeItems(state: StoreState, write: AddressWrite) {
  const items: { org_id: string; epoch: number; sealed: string | null }[] = [];
  for (const org of write.orgs) {
    if (write.email === null) {
      const epoch = currentEpoch(state, org);
      if (epoch !== null) items.push({ org_id: org, epoch, sealed: null });
      continue;
    }
    const found = currentKey(state, org);
    if (found === null) continue;
    const sealed = await sealAddress(found.key, { orgId: org, epoch: found.epoch, recordId: write.id }, write.email);
    items.push({ org_id: org, epoch: found.epoch, sealed });
  }
  return items;
}

/** Seals and stores `writes`, each record in requests of at most `MAX_WRITE` addresses naming the version its load
 *  read, each request only while `live()` (the load that read them is still the newest of its page and nobody signed
 *  out). A refused request ends that record's write with its outcome (`stale` for `409 version_conflict`, else
 *  `failed` with the code); the other records are written all the same. Returns the outcome of every record it
 *  started. */
export async function writeAddresses(
  context: Pick<RequestsContext, 'client' | 'store'>,
  writes: readonly AddressWrite[],
  live: () => boolean,
): Promise<AddressOutcome[]> {
  const outcomes: AddressOutcome[] = [];
  for (const write of writes) {
    if (!live()) return outcomes;
    const items = await writeItems(context.store.getState(), write);
    let outcome: AddressOutcome | null = null;
    for (let start = 0; start < items.length && outcome === null; start += MAX_WRITE) {
      if (!live()) return outcomes;
      try {
        await context.client.request('PUT', `/v1/subscriptions/${encodeURIComponent(write.id)}/addresses`, {
          body: { version: write.version, addresses: items.slice(start, start + MAX_WRITE) },
        });
      } catch (error) {
        const code = requestErrorCode(error);
        outcome =
          code === 'version_conflict' ? { id: write.id, status: 'stale' } : { id: write.id, status: 'failed', code };
      }
    }
    if (items.length > 0) outcomes.push(outcome ?? { id: write.id, status: 'written' });
  }
  return outcomes;
}

/** Whether the page loads again: a write found a newer version of its record than its load read (`stale`). */
export const reloadAfter = (outcomes: readonly AddressOutcome[]): boolean =>
  outcomes.some((outcome) => outcome.status === 'stale');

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
