// The subscriptions of the organizations the user is an active admin of, on the page `/subscriptions/orgs` (ADR-1892, behind
// the hub's switch `org_subscriptions`; twin of `agent-platform subscriptions org`). Every active admin has the owner's
// access, so the page lists to each of them the organization's subscriptions that wait for a login or a check:
//
// - `adminOrgIds`: the user's organizations whose verified log names the user an active admin (`orgkeys.adminLog`);
//   none while the switch is off. Nobody else sees anything of an organization's subscriptions.
// - `orgRequests`: the hub's number of them that wait, for such an admin only.
// - `loadOrgSubscriptions`: ONE request, `GET /v1/orgs/{org}/subscriptions?records=sealed` - the rows with reading and
//   need as the own list has them (`listedItems`), `owner_requests` (the keys of the ones that ask an admin to act, by
//   the rule of the tile "Needs a decision", so the page lists exactly what the tile counts), `rotation_due`, every
//   record sealed as stored and its address for the owner (`addresses`) -, then only the records that ask an admin (the
//   hub's `owner_requests`; from an older hub that names none, a row whose need asks its owner) opened from that
//   answer with the organization's key (`orgKeys`, `openSubscription` with `org`) for what only an admin may read: its
//   name, address, own mailbox and whether it holds a token; no record is read one by one. The organization's records
//   of the second program the hub names (`program_records`) stand beside them alike, opened by `openProgramRecord`; they
//   have no own mailbox (ADR-1882 as amended on 2026-12-25). A record that does not open keeps the hub's need and names
//   its code; it is never logged in from here. One nobody can name has no row (`holdsNone`). The records whose
//   signature the hub has not checked yet (`unchecked`) are none of them: their number says that a later read may name
//   more.
// - `orgWaiting`: those rows, the longest waiting first.
import { meOrgs } from '../account/session';
import { openCredential, verifyCredential } from '../crypto/credential';
import type { Fields } from '../crypto/fields';
import { isUuid7 } from '../encoding/ids';
import { parseJson } from '../encoding/json';
import { isProgramSubscriptionBody, type ProgramSubscriptionBody } from '../credentials/records';
import { isMailbox, openSubscription, type Program } from '../credentials/subscriptions';
import { adminLog, orgAuthorKey, type OrgKey, orgKeys } from '../credentials/orgkeys';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { keysAre } from '../requests/bodies';
import { RequestError, type RequestsContext, requestErrorCode } from '../requests/client';
import type { StoreState } from '../store';
import { featureOn } from '../work/features';
import { addressEntries, holdsNone, isAddress, PROGRAM_KIND, programEmail, storedAddress } from './addresses';
import {
  asksOwner,
  type Failure,
  type Listed,
  listedItems,
  type Need,
  needStatus,
  type Reading,
} from './subscriptions';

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
  /** Its program and so its provider (`providerName`). */
  readonly program: Program;
  /** The second program's login names the record's ID: every record but the primary one without a name and a note,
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
  /** Why its newest measurement failed, also beside a reading (`failureOf`). */
  readonly failure: Failure | null;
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
}

interface SealedRecords {
  readonly records: ReadonlyMap<string, unknown>;
  readonly program: ReadonlyMap<string, unknown>;
}

const text = (value: unknown, most: number): string | null =>
  typeof value === 'string' && value.length > 0 && value.length <= most ? value : null;

function askingOf(body: Record<string, unknown>): string[] | null {
  const found = body.owner_requests;
  if (!isRecord(found) || !Array.isArray(found.subscriptions)) return null;
  return found.subscriptions.filter((item): item is string => typeof item === 'string');
}

/** The most records `unchecked` names (`contracts/api/org-subscriptions.response.json`): the limits of both programs. */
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

/** The records of the second program that ask an admin (`named`: `owner_requests`), checked as `listedItems` checks the
 *  first program's; `program_records` also holds logins that are no subscription, which the hub never names there. */
function programItems(body: Record<string, unknown>, named: ReadonlySet<string>): Listed[] {
  if (!Array.isArray(body.program_records)) return [];
  return listedItems({ subscriptions: body.program_records }).filter((item) => named.has(item.id));
}

/** The organization's subscriptions as its admin sees them (module comment): ONE request
 *  (`GET /v1/orgs/{org}/subscriptions?records=sealed`) brings the rows, every record sealed as stored and its address
 *  sealed for the organization (`addresses`); the records that wait for an admin are opened from that answer, never
 *  read again one by one. */
export async function loadOrgSubscriptions(context: RequestsContext, org: string): Promise<OrgSubscriptions> {
  const body = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/subscriptions?records=sealed`);
  if (!isRecord(body) || typeof body.rotation_due !== 'boolean') throw new HubError('unavailable', 200);
  const unchecked = uncheckedOf(body);
  // whether a record with an open check waits is not known yet: it is never listed as waiting, whatever else the answer
  // names
  const asking = askingOf(body)?.filter((id) => !unchecked.has(id)) ?? null;
  // only the records that wait for an admin are opened (the section shows no other); from an older hub that names none,
  // the ones whose need asks their owner
  const named = asking === null ? null : new Set(asking);
  const listed = listedItems(body).filter((item) =>
    named === null ? item.need !== null && asksOwner(needStatus(item.need)) : named.has(item.id),
  );
  const sealed = sealedOf(body);
  const stored = addressEntries(body.addresses);
  const programs = programItems(body, named ?? new Set());
  const nothing = listed.length === 0 && programs.length === 0;
  const keys = nothing ? [] : await orgKeys(context, org);
  const rows: OrgSubscriptionRow[] = [];
  // the address an opened record names, else the one the hub holds sealed for the organization in the same answer
  const addressOf = async (header: Fields, email: unknown, id: string): Promise<string | null> =>
    isAddress(email) ? email : storedAddress(org, keys, stored.get(id), header.version as number);
  for (const item of programs) {
    const base = {
      key: item.id,
      org,
      need: item.need,
      reading: item.reading,
      failure: item.failure,
      program: 'openai',
      mailbox: null,
    } as const;
    const record = sealed.program.get(item.id);
    try {
      const { header, body: opened } = await openProgramRecord(context, org, record, keys);
      const email = await addressOf(header, programEmail(opened), item.id);
      if (email === null && holdsNone(body.addresses, item.id)) continue;
      rows.push({
        ...base,
        byId: !item.primary || opened.name !== undefined || opened.note !== undefined,
        name: opened.name ?? null,
        email,
        token: opened.token !== undefined,
        code: null,
      });
    } catch (error) {
      rows.push({ ...base, byId: true, name: null, email: null, token: false, code: requestErrorCode(error) });
    }
  }
  for (const item of listed) {
    const base = {
      key: item.id,
      org,
      need: item.need,
      reading: item.reading,
      failure: item.failure,
      program: 'claude',
      byId: true,
    } as const;
    const record = sealed.records.get(item.id);
    // a record the answer does not carry was removed meanwhile
    if (record === undefined) continue;
    try {
      const found = await openSubscription(context, item.id, { owner_id: org, record }, keys, org);
      const opened = found.body;
      const email = await addressOf(found.header, opened.email, item.id);
      if (email === null && holdsNone(body.addresses, item.id)) continue;
      rows.push({
        ...base,
        name: text(opened.name, 64),
        email,
        mailbox: isMailbox(opened.mailbox) ? opened.mailbox.email : null,
        token: typeof opened.token === 'string',
        code: null,
      });
    } catch (error) {
      rows.push({ ...base, name: null, email: null, mailbox: null, token: false, code: requestErrorCode(error) });
    }
  }
  return { org, rows, asking, unchecked: unchecked.size, rotationDue: body.rotation_due };
}

/** The organization's records sealed as stored (`records` of `GET /v1/orgs/{org}/subscriptions?records=sealed`) and
 *  its record of the second program (`program_records`), by ID. */
function sealedOf(body: Record<string, unknown>): SealedRecords {
  const records = new Map<string, unknown>();
  const program = new Map<string, unknown>();
  for (const [list, into] of [
    [body.records, records],
    [body.program_records, program],
  ] as const) {
    if (!Array.isArray(list)) continue;
    for (const item of list) {
      const record = isRecord(item) ? item.record : null;
      const id = isRecord(record) && isRecord(record.header) ? record.header.id : null;
      if (typeof id === 'string') into.set(id, record);
    }
  }
  return { records, program };
}

/** Opens one of the organization's records of the second program with its key and an author its verified log names a
 *  reader of the key (`orgAuthorKey`), as `openSubscription` opens its subscriptions: the verified header and the body.
 *  A record that does not verify or open, whose signed header names another owner or kind, or whose body does not pass
 *  `contracts/credentials/openai_subscription.json` (`isProgramSubscriptionBody`) throws `RequestError` or
 *  `CryptoError` with the code `openSubscription` gives it, so it is never taken for one that names no address. */
export async function openProgramRecord(
  context: RequestsContext,
  org: string,
  record: unknown,
  keys: readonly OrgKey[],
): Promise<{ readonly header: Fields; readonly body: ProgramSubscriptionBody }> {
  const header = isRecord(record) && isRecord(record.header) ? record.header : {};
  if (header.owner !== org || header.kind !== PROGRAM_KIND) throw new RequestError('header_invalid');
  const sigKey = orgAuthorKey(context.store, org, header.author);
  if (sigKey === null) throw new RequestError('author_not_writer');
  const checked = await verifyCredential(record, sigKey);
  const secret = keys.find((item) => item.epoch === checked.epoch)?.key;
  if (secret === undefined) throw new RequestError('epoch_stale');
  const body = parseJson(await openCredential(secret, record, sigKey));
  if (!isProgramSubscriptionBody(body)) throw new RequestError('params_invalid');
  return { header: checked, body };
}

/** The rows that ask an admin to act (module comment) - the only ones `loadOrgSubscriptions` opens -, the longest
 *  waiting first. */
export function orgWaiting(found: OrgSubscriptions): OrgSubscriptionRow[] {
  const since = (row: OrgSubscriptionRow) => row.need?.since ?? 0;
  return [...found.rows].sort((a, b) => since(a) - since(b) || a.key.localeCompare(b.key));
}
