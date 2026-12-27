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
// - Reading (`hubAddress`, `openAddressOf`): a shared row of `GET /v1/me/subscriptions`, a served subscription of a
//   session and a counted subscription of the AI value overview (`core/costs/value.ts`) carry `address` - sealed for
//   one of the reader's organizations, or why there is none (`HubMissing`). The browser opens it with the member key of
//   that organization and epoch at every load of the page; nothing is kept across page loads (CONTRIBUTING.md: the
//   frontend shows what the database holds).
// - Writing (`addressWrites`, `writeAddresses`): the client that opened the record - the owner's for a person's record
//   (`own_addresses` of the same list), an admin's for an organization's (`addresses` of
//   `GET /v1/orgs/{org}/subscriptions?records=sealed`) - seals the record's address for every organization where the
//   hub names it due (missing, cleared by a login with a new account, sealed under an older epoch) or where the stored
//   one opens to another address (`PUT /v1/subscriptions/{id}/addresses`), each only while the load that read it is
//   still the newest of its page (`live`).
//   A record due in more organizations is written in requests of at most `MAX_WRITE` addresses, and every record ends
//   with an outcome (`AddressOutcome`) the page shows; a refused record never stops the others.
//   Each request names the version in the signed header of the record the writer opened and that record's signature
//   (`sig`), never the version a list names beside it (that list and the record are read apart, so a login may store a
//   new version in between); a stored record other than that one - also the same version of a record deleted and
//   created again under the same ID - is refused (`409 version_conflict`) and the page loads again. A record that did
//   not open, or whose body does not pass its contract, is never written.
// - The device that measures a subscription stores its address as well, with the address the provider names for the
//   login: so a record whose body names none (a setup token) has one all the same. The reader who opened such a record
//   takes the stored address (`storedAddress`): it titles the record, is written for every organization still due, and
//   is never ended. Only where no stored address opens is the record written without one (`sealed` null).
// - Limit 1: a login with a new account clears the stored addresses with the record's write (`admins_login`,
//   `owner_login`); the next measurement or the next visit of the writer stores new ones.
// - Limit 2: an organization with devices of its own keeps the platform's devices out, so there only the writer stores
//   the address; for the operator's pool that is the operator who owns the subscription, once a member (`outside`).
// - `absent`: neither the login nor the provider names an address.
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

/**
 * The address of a login of the second program: the one its access token names (`tokenAddress`), else the one kept in
 * the opened record (`email`, ADR-1882 as amended on 2026-12-24 - a logged-out record has no token any more). The twin
 * of `agent_platform.subaddresses.program_address`.
 */
export function programEmail(body: unknown): string | null {
  if (!isRecord(body)) return null;
  return tokenAddress(body.token) ?? (isAddress(body.email) ? body.email : null);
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
  /** The version the hub observed when it read the row, for information only: a write names the version in the
   *  signed header of the record it opened (`OpenedAddress`), which may be older than this one. */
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

/** The address the hub holds sealed for a record whose opened body names none (the twin of `stored_address` of
 *  `agent_platform.subaddresses`): the first one that opens with a member key the browser holds, null without one.
 *  `version` is the one of the opened record: an entry read for another version may name the account a login replaced
 *  in between, so it names nothing. */
export async function storedAddress(
  state: StoreState,
  entry: AddressEntry | undefined,
  version: number,
): Promise<string | null> {
  if (entry === undefined || entry.version !== version) return null;
  for (const sealed of entry.sealed) {
    const found = await openAddressOf(state, entry.id, { sealed });
    if (found.status === 'found' && isAddress(found.email)) return found.email;
  }
  return null;
}

/** The exact record a writer opened: the version in its verified, signed header and its signature (`sig`), which a
 *  record deleted and created again under the same ID and version never repeats. */
export interface OpenedRecord {
  readonly version: number;
  readonly sig: string;
}

/** What the writer opened of one record (`OpenedRecord`), and the address it names - null when it names none. */
export interface OpenedAddress extends OpenedRecord {
  readonly email: string | null;
}

/** What the writer opened of its records, by record ID (`OpenedAddress`). A record that did not open (a failed read, a
 *  record that does not verify) or whose body does not pass its contract is not named: nothing of it is written. */
export type OpenedAddresses = ReadonlyMap<string, OpenedAddress>;

/** The signature (`sig`) of a record that verified (`verifyCredential` checked it), which the hub binds an address
 *  write to. */
export const recordSig = (record: unknown): string => String((record as { readonly sig: unknown }).sig);

/** The addresses of one record to write: the record the writer opened (`OpenedRecord`), the organizations, and the
 *  address that record names or the hub holds for it (`storedAddress`) - null when there is neither. */
export interface AddressWrite extends OpenedRecord {
  readonly id: string;
  readonly email: string | null;
  readonly orgs: readonly string[];
}

/** The most addresses one request names (`MAX_WRITE` of `agent_hub.subscriptions.addresses`); a record due in more
 *  organizations is written in several requests. */
export const MAX_WRITE = 50;

/** What became of the addresses of one record: `written`; `stale` - the hub holds another record than the one the
 *  writer opened (`409 version_conflict`, or its list named another version), so the page loads again; `unreadable` -
 *  its record did not open, so nothing was written and its rows keep the hub's reason; `unwritable` - the browser holds
 *  no current member key of an organization it is due in; `failed` - the hub refused or did not answer (`code`). */
export type AddressOutcome =
  | { readonly id: string; readonly status: 'written' | 'stale' | 'unreadable' | 'unwritable' }
  | { readonly id: string; readonly status: 'failed'; readonly code: string };

/**
 * What the writer's browser writes (module comment): for every entry whose record it opened (`opened`), the
 * organizations the hub names due and those whose stored address opens to another one or not at all - only those
 * whose current member key the browser holds. A record that names no address is written with the one the hub holds for
 * it (`storedAddress`), so that one is never ended. Where none opens, `sealed` null is written for every organization
 * due or still holding one (`absent`), only those whose current epoch the browser knows from the verified log. Each
 * write names the version of the record it opened (`OpenedAddress`), never the entry's: a list whose `version` is newer
 * than the record the writer opened makes the hub refuse the write (`409 version_conflict`) instead of storing the
 * former account's address. A record without an address whose entry holds one of another version is `stale`: whose
 * address it is, the next load knows. An entry with work whose record did not open is `unreadable`; one with an
 * organization the browser cannot write is `unwritable` (its other organizations are written).
 */
export async function addressWrites(
  state: StoreState,
  entries: readonly AddressEntry[],
  opened: OpenedAddresses,
): Promise<{ readonly writes: AddressWrite[]; readonly outcomes: AddressOutcome[] }> {
  const writes: AddressWrite[] = [];
  const outcomes: AddressOutcome[] = [];
  for (const entry of entries) {
    const found = opened.get(entry.id);
    if (found === undefined) {
      if (entry.due.length > 0 || entry.sealed.length > 0) outcomes.push({ id: entry.id, status: 'unreadable' });
      continue;
    }
    const own = isAddress(found.email) ? found.email : null;
    if (own === null && entry.sealed.length > 0 && entry.version !== found.version) {
      outcomes.push({ id: entry.id, status: 'stale' });
      continue;
    }
    const email = own ?? (await storedAddress(state, entry, found.version));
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
    if (writable.length > 0)
      writes.push({ id: entry.id, version: found.version, sig: found.sig, email, orgs: writable });
  }
  return { writes, outcomes };
}

/** Whether the browser can write the address of `org`: the verified log names its current epoch and, for an address to
 *  seal, the browser holds that epoch's member key. */
function writableIn(state: StoreState, org: string, email: string | null): boolean {
  return email === null ? currentEpoch(state, org) !== null : currentKey(state, org) !== null;
}

/** The current epoch of `org`'s member key from its verified log, null without one - also when the log names no epoch
 *  of at least 1 (its state answers 0 for a scope it does not know), so neither form of item is written for it. */
function currentEpoch(state: StoreState, org: string): number | null {
  const log = orgEntry(state.orgs, org).log?.state ?? null;
  const epoch = log === null ? null : log.epoch(ORG, org);
  return epoch !== null && Number.isInteger(epoch) && epoch >= 1 ? epoch : null;
}

/** The current epoch of `org`'s member key and that key, null when the browser holds no verified log or key. */
function currentKey(state: StoreState, org: string) {
  const epoch = currentEpoch(state, org);
  if (epoch === null) return null;
  const key = memberKey(state, org, epoch);
  return key === null ? null : { epoch, key };
}

/** The items of one record's write: each organization's address sealed under its current epoch, or `sealed` null for a
 *  record that names none. The member keys and epochs are read again here: an organization whose verified log or
 *  current key the browser no longer holds (a log dropped since `addressWrites`) is left out. */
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

/** Seals and stores `writes`, each record in requests of at most `MAX_WRITE` addresses naming the version and the
 *  signature of the record its writer opened, each request only while `live()` (the load that read them is still the
 *  newest of its page and nobody signed out). A refused request ends that record's write with its outcome (`stale` for
 *  `409 version_conflict`, else `failed` with the code), and so does an address that cannot be sealed (`failed` with
 *  the crypto code); the other records are written all the same. Returns the outcome of every record it started.
 *  An organization `writeItems` left out (its verified log or current key went between planning and sending) makes the
 *  record `unwritable` as well, also when nothing of it was left to send; join it with the outcomes of `addressWrites`
 *  through `joinOutcomes`, which names one record with one status once. */
export async function writeAddresses(
  context: Pick<RequestsContext, 'client' | 'store'>,
  writes: readonly AddressWrite[],
  live: () => boolean,
): Promise<AddressOutcome[]> {
  const outcomes: AddressOutcome[] = [];
  for (const write of writes) {
    if (!live()) return outcomes;
    let items: Awaited<ReturnType<typeof writeItems>>;
    try {
      items = await writeItems(context.store.getState(), write);
    } catch (error) {
      // an address that cannot be sealed here ends this record's write with the code, never the others'
      outcomes.push({ id: write.id, status: 'failed', code: requestErrorCode(error) });
      continue;
    }
    if (items.length < write.orgs.length) outcomes.push({ id: write.id, status: 'unwritable' });
    let outcome: AddressOutcome | null = null;
    for (let start = 0; start < items.length && outcome === null; start += MAX_WRITE) {
      if (!live()) return outcomes;
      try {
        await context.client.request('PUT', `/v1/subscriptions/${encodeURIComponent(write.id)}/addresses`, {
          body: { version: write.version, sig: write.sig, addresses: items.slice(start, start + MAX_WRITE) },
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

/** The outcomes of several steps of one page in their order, one record with one status named once (the planning and
 *  the sending may both find a record `unwritable`). */
export function joinOutcomes(...lists: readonly (readonly AddressOutcome[])[]): AddressOutcome[] {
  const seen = new Set<string>();
  const joined: AddressOutcome[] = [];
  for (const outcome of lists.flat()) {
    const key = `${outcome.id}:${outcome.status}`;
    if (seen.has(key)) continue;
    seen.add(key);
    joined.push(outcome);
  }
  return joined;
}

/** Whether the page loads again: a write found another record than the one its writer opened (`stale`). */
export const reloadAfter = (outcomes: readonly AddressOutcome[]): boolean =>
  outcomes.some((outcome) => outcome.status === 'stale');

/** The owner's own login of the second program as its opened record names it. */
export interface ProgramAddress extends OpenedRecord {
  readonly id: string;
  /** The address its record names (`programEmail`), null when it names none. */
  readonly email: string | null;
}

/** The address of the owner's own login of the second program, opened from its stored record at every call (its
 *  address by `programEmail`): null without a record, `unopened` when it could not be read or
 *  opened (no session, a failed read, a record that does not open). */
export async function ownProgramAddress(context: RequestsContext): Promise<ProgramAddress | 'unopened' | null> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) return 'unopened';
  try {
    const record = await fetchRecord(context, PROGRAM_KIND);
    if (record === null) return null;
    const opened = await openRecord(context, PROGRAM_KIND, record, await ownKeys(context, userId, identity));
    return {
      id: String(opened.header.id),
      version: opened.header.version as number,
      sig: recordSig(record),
      email: programEmail(opened.body),
    };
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
