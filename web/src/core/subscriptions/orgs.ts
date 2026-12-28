// The subscriptions of the organizations the user is an active admin of, on the page `/subscriptions/orgs` (ADR-1892, behind
// the hub's switch `org_subscriptions`; twin of `agent-platform subscriptions org`). Every active admin has the owner's
// access, so the page lists to each of them the organization's subscriptions that wait for a login or a check:
//
// - `adminOrgIds`: the user's organizations whose verified log names the user an active admin (`orgkeys.adminLog`);
//   none while the switch is off. Nobody else sees anything of an organization's subscriptions.
// - `orgRequests`: the hub's number of them that wait, for such an admin only.
// - `loadOrgSubscriptions`: ONE request, the one list of both providers with its sealed records (`orgList`,
//   `GET /v1/orgs/{org}/subscriptions?records=sealed&list=one`) - the rows with reading and need as the own list has
//   them (`listedItems`), `owner_requests` (the keys of the ones that ask an admin to act, by the rule of the tile
//   "Needs a decision", so the page lists exactly what the tile counts), `rotation_due`, every record sealed as stored
//   and the members' addresses (`addresses`) -, then only the records that ask an admin (the hub's `owner_requests`;
//   from an older hub that names none, a row whose need names a blocker) opened from that answer with the
//   organization's key (`orgKeys`, `openSubscription` with `org`) for what only an admin may read: its name, address,
//   own mailbox and whether it holds a token; no record is read one by one. A record that does not open keeps the hub's
//   need and names its code; it is never logged in from here. The records whose signature the hub has not checked yet
//   (`unchecked`) are none of them: their number says that a later read may name more.
// - `syncOrgAddresses`: the admin's writes of the members' addresses from the same answer (ADR-1892 section 6c).
// - `orgWaiting`: those rows, the longest waiting first.
import { meOrgs } from '../account/session';
import type { Fields } from '../crypto/fields';
import { isUuid7 } from '../encoding/ids';
import { emailOf, isMailbox, listedProvider, openSubscription, type Program } from '../credentials/subscriptions';
import { adminLog, type OrgKey, orgKeys } from '../credentials/orgkeys';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { keysAre } from '../requests/bodies';
import { type RequestsContext, requestErrorCode } from '../requests/client';
import type { StoreState } from '../store';
import type { TasksContext } from '../tasks/pull';
import { featureOn } from '../work/features';
import {
  type AddressEntry,
  type AddressOutcome,
  addressEntries,
  addressWrites,
  isAddress,
  joinOutcomes,
  type OpenedAddress,
  type OpenedAddresses,
  recordSig,
  writeAddresses,
} from './addresses';
import { orgList, sealedRecords } from './onelist';
import { listedItems, type Need, type Reading } from './subscriptions';

export const ORG_SUBSCRIPTIONS = 'org_subscriptions';

/** Whether the hub has the subscriptions of an organization switched on (ADR-1892). */
export const orgSubscriptionsOn = (state: StoreState): boolean => featureOn(state.config.config, ORG_SUBSCRIPTIONS);

/** The organizations the user is an active admin of while the switch is on (module comment), sorted. */
export function adminOrgIds(state: StoreState): string[] {
  if (!orgSubscriptionsOn(state)) return [];
  return meOrgs(state.me.profile)
    .map((item) => item.org_id)
    .filter((org) => adminLog(state, org) !== null)
    .sort();
}

/** The hub's number of the organizations' subscriptions that wait for the user as an admin, as last read
 *  (`org_subscription_requests` of `GET /v1/me/attention/summary`). Null while it is not read, from an older hub, and
 *  for a user who is no active admin (any more): a number read before the role ended is not theirs. */
export const lastOrgRequests = (state: StoreState): number | null =>
  adminOrgIds(state).length === 0 ? null : (state.attention.across?.org_subscription_requests ?? null);

/** The same number while it is known: null also after a failed read of it. */
export const orgRequests = (state: StoreState): number | null =>
  state.attention.acrossFailed ? null : lastOrgRequests(state);

/** One subscription of an organization as an admin sees it. */
export interface OrgSubscriptionRow {
  readonly key: string;
  readonly org: string;
  /** Its provider (`providerName`), null when the hub names a provider or a kind this version does not know. */
  readonly provider: Program | null;
  /** The login names the record's ID: every record but the second provider's primary one without a name and a note,
   *  whose plain login every device takes. */
  readonly byId: boolean;
  readonly name: string | null;
  readonly email: string | null;
  /** The address of its own mailbox (never its password), null without one. */
  readonly mailbox: string | null;
  /** The record holds a token (it is logged in). */
  readonly token: boolean;
  /** The hub's need of the record, null when nothing. */
  readonly need: Need | null;
  readonly reading: Reading | null;
  /** The code of a record that does not open here, null when it opened. */
  readonly code: string | null;
}

export interface OrgSubscriptions {
  readonly org: string;
  readonly rows: readonly OrgSubscriptionRow[];
  /** The keys of the rows that ask an admin to act (`owner_requests`), null from a hub that names none. */
  readonly asking: readonly string[] | null;
  /** How many records' signature the hub has not checked yet (`unchecked`): whether one of them asks an admin to act is
   *  known on a later read. 0 from an older hub, which checks them all in the request. */
  readonly unchecked: number;
  /** A holder of the current epoch of the organization's key reads no more: an admin rotates it. */
  readonly rotationDue: boolean;
  /** What the admin's browser writes the members' addresses from (`syncOrgAddresses`): the hub's `addresses`, the
   *  records sealed as stored and the organization's keys, all of the same answer. */
  readonly addresses: OrgAddresses;
}

/** The addresses of an organization's records as one answer of its list names them (`loadOrgSubscriptions`). */
export interface OrgAddresses {
  readonly entries: readonly AddressEntry[];
  /** The records sealed as stored, by ID. */
  readonly sealed: ReadonlyMap<string, unknown>;
  readonly keys: readonly OrgKey[];
  /** The records the load opened for its rows: the version of each verified header and the address it names. */
  readonly opened: OpenedAddresses;
}

const text = (value: unknown, most: number): string | null =>
  typeof value === 'string' && value.length > 0 && value.length <= most ? value : null;

function askingOf(body: Record<string, unknown>): string[] | null {
  const found = body.owner_requests;
  if (!isRecord(found) || !Array.isArray(found.subscriptions)) return null;
  return found.subscriptions.filter((item): item is string => typeof item === 'string');
}

/** The most records `unchecked` names (`contracts/api/org-subscriptions.response.json`): the limits of both
 *  providers. */
const MAX_UNCHECKED = 401;

/** The records whose signature the hub has not checked yet (`unchecked`), none from an older hub, which sends no such
 *  field; one that breaks the contract, also one without `owner_requests` beside it, is refused like every malformed
 *  answer of this route. */
function uncheckedOf(body: Record<string, unknown>): ReadonlySet<string> {
  const found = body.unchecked;
  if (found === undefined) return new Set();
  if (!isRecord(found) || !keysAre(found, ['count', 'subscriptions']) || askingOf(body) === null)
    throw new HubError('unavailable', 200);
  const { count, subscriptions: named } = found;
  if (!Array.isArray(named) || named.length > MAX_UNCHECKED || !named.every(isUuid7) || count !== named.length)
    throw new HubError('unavailable', 200);
  return new Set(named);
}

/** The organization's subscriptions as its admin sees them (module comment): ONE request
 *  (`GET /v1/orgs/{org}/subscriptions?records=sealed`) brings the rows, every record sealed as stored and the
 *  addresses its members read (`addresses`); the records that wait for an admin are opened from that answer, never
 *  read again one by one. */
export async function loadOrgSubscriptions(context: RequestsContext, org: string): Promise<OrgSubscriptions> {
  const body = await orgList(context, org);
  if (!isRecord(body) || typeof body.rotation_due !== 'boolean') throw new HubError('unavailable', 200);
  const unchecked = uncheckedOf(body);
  // whether a record with an open check waits is not known yet: it is never listed as waiting, whatever else the answer
  // names
  const asking = askingOf(body)?.filter((id) => !unchecked.has(id)) ?? null;
  // only the records that wait for an admin are opened (the section shows no other); from an older hub that names none,
  // the ones whose need names a blocker
  const named = asking === null ? null : new Set(asking);
  const listed = listedItems(body).filter((item) =>
    named === null ? item.need !== null && item.need.blocker !== null : named.has(item.id),
  );
  const sealed = sealedRecords(body);
  const entries = addressEntries(body.addresses);
  const keys = listed.length === 0 && entries.length === 0 ? [] : await orgKeys(context, org);
  const rows: OrgSubscriptionRow[] = [];
  const versions = new Map<string, OpenedAddress>();
  for (const item of listed) {
    const base = {
      key: item.id,
      org,
      provider: listedProvider(item.provider),
      need: item.need,
      reading: item.reading,
    } as const;
    const record = sealed.get(item.id);
    // a record the answer does not carry was removed meanwhile
    if (record === undefined) continue;
    try {
      const found = await openSubscription(context, item.id, { owner_id: org, record }, keys, org);
      const opened = found.body;
      const email = emailOf(found.provider, opened);
      versions.set(item.id, opening(found.header, record, email));
      rows.push({
        ...base,
        // the signed kind of an opened record names its provider
        provider: found.provider,
        // the plain login of the primary record keeps none of what the owner set
        byId:
          found.provider === 'claude' ||
          !item.primary ||
          [opened.name, opened.note, opened.mailbox].some((value) => value !== undefined),
        name: text(opened.name, 64),
        email: text(email, 254),
        mailbox: isMailbox(opened.mailbox) ? opened.mailbox.email : null,
        token: typeof opened.token === 'string',
        code: null,
      });
    } catch (error) {
      const blank = { byId: true, name: null, email: null, mailbox: null, token: false };
      rows.push({ ...base, ...blank, code: requestErrorCode(error) });
    }
  }
  const addresses = { entries, sealed, keys, opened: versions };
  return { org, rows, asking, unchecked: unchecked.size, rotationDue: body.rotation_due, addresses };
}

/** The address an opened record names, null when it names none in the form of the record. */
const addressOf = (value: unknown): string | null => (isAddress(value) ? value : null);

/** What the admin opened of a record whose body passed its contract (`OpenedAddress`): the version of its verified
 *  header, its signature and the address it names. */
const opening = (header: Fields, record: unknown, email: unknown): OpenedAddress => ({
  version: header.version as number,
  sig: recordSig(record),
  email: addressOf(email),
});

/**
 * Writes the address of every record of the organization whose address the hub names due for its members (missing,
 * cleared by a login with a new account, sealed under an older epoch; ADR-1892 section 6c,
 * `core/subscriptions/addresses.ts`) or whose stored address opens to another one than its record names, from the
 * answer `loadOrgSubscriptions` read: an active admin's browser opens every record of that answer with the
 * organization's key, whatever its provider, compares the address with the stored ones (`addressWrites`), seals each
 * new one with the organization's current member key and
 * stores it under the version in the signed header of the record it opened - never the `version` of `addresses`, which
 * the hub reads apart from the records -, in requests of at most `MAX_WRITE` addresses, each only while `live()`. No
 * further read: the requests are the writes alone. A verified record that names no address ends the stored ones; a
 * record that does not open is written nothing (`unreadable`), and its rows keep saying why the address is missing.
 * Returns the outcome of every record with work (`stale` when the hub refused a record a login replaced since the
 * read); nothing for a non-admin or while the switch is off. `opened` receives, by ID, every record that opened (its
 * version, signature and the address it names), so the page titles the row of a record whose address was not stored
 * by that address; a record with work that is not in it did not open.
 */
export async function syncOrgAddresses(
  context: TasksContext,
  found: OrgSubscriptions,
  live: () => boolean,
  opened: Map<string, OpenedAddress> = new Map(),
): Promise<AddressOutcome[]> {
  const { org } = found;
  if (!adminOrgIds(context.store.getState()).includes(org)) return [];
  const { entries, sealed, keys } = found.addresses;
  for (const [id, record] of found.addresses.opened) opened.set(id, record);
  for (const entry of entries) {
    if (opened.has(entry.id)) continue;
    const record = sealed.get(entry.id);
    if (record === undefined) continue;
    try {
      const answer = { owner_id: org, record };
      const { header, provider, body } = await openSubscription(context, entry.id, answer, keys, org);
      opened.set(entry.id, opening(header, record, emailOf(provider, body)));
    } catch {
      // not opened: nothing of it is written (`unreadable`), and its rows keep the hub's reason
    }
  }
  const { writes, outcomes } = await addressWrites(context.store.getState(), entries, opened);
  return joinOutcomes(outcomes, await writeAddresses(context, writes, live));
}

/** The rows that ask an admin to act (module comment) - the only ones `loadOrgSubscriptions` opens -, the longest
 *  waiting first. */
export function orgWaiting(found: OrgSubscriptions): OrgSubscriptionRow[] {
  const since = (row: OrgSubscriptionRow) => row.need?.since ?? 0;
  return [...found.rows].sort((a, b) => since(a) - since(b) || a.key.localeCompare(b.key));
}
