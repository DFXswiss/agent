// The subscriptions of the organizations the user is an active admin of, on "My subscriptions" (ADR-1892, behind the
// hub's switch `org_subscriptions`; twin of `agent-platform subscriptions org`). Every active admin has the owner's
// access, so the page lists to each of them the organization's subscriptions that wait for a login or a check:
//
// - `adminOrgIds`: the user's organizations whose verified log names the user an active admin (`orgkeys.adminLog`);
//   none while the switch is off. Nobody else sees anything of an organization's subscriptions.
// - `loadOrgSubscriptions`: `GET /v1/orgs/{org}/subscriptions` - the rows with reading and need as the own list has
//   them (`listedItems`), `owner_requests` (the keys of the ones that ask an admin to act, by the rule of the tile
//   "Needs a decision", so the page lists exactly what the tile counts) and `rotation_due` -, then only the records that
//   ask an admin (the hub's `owner_requests`; from an older hub that names none, a row whose need names a blocker)
//   opened with the organization's key (`orgKeys`, `openSubscription` with `org`) for what only an admin may read: its
//   name, address, own mailbox and whether it holds a token. A record that does not open keeps the hub's need and names
//   its code; it is never logged in from here.
// - `orgWaiting`: those rows, the longest waiting first.
import { meOrgs } from '../account/session';
import { openCredential, verifyCredential } from '../crypto/credential';
import { parseJson } from '../encoding/json';
import { isMailbox, openSubscription } from '../credentials/subscriptions';
import { adminLog, orgAuthorKey, orgKeys } from '../credentials/orgkeys';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { type RequestsContext, requestErrorCode } from '../requests/client';
import type { StoreState } from '../store';
import type { TasksContext } from '../tasks/pull';
import { featureOn } from '../work/features';
import {
  type AddressWrite,
  isAddress,
  orgAddressesMissing,
  PROGRAM_KIND,
  tokenAddress,
  writeAddresses,
} from './addresses';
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

/** One subscription of an organization as an admin sees it. */
export interface OrgSubscriptionRow {
  readonly key: string;
  readonly org: string;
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
  /** A holder of the current epoch of the organization's key reads no more: an admin rotates it. */
  readonly rotationDue: boolean;
}

const text = (value: unknown, most: number): string | null =>
  typeof value === 'string' && value.length > 0 && value.length <= most ? value : null;

function askingOf(body: Record<string, unknown>): string[] | null {
  const found = body.owner_requests;
  if (!isRecord(found) || !Array.isArray(found.subscriptions)) return null;
  return found.subscriptions.filter((item): item is string => typeof item === 'string');
}

/** The organization's subscriptions as its admin sees them (module comment). */
export async function loadOrgSubscriptions(context: RequestsContext, org: string): Promise<OrgSubscriptions> {
  const body = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/subscriptions`);
  if (!isRecord(body) || typeof body.rotation_due !== 'boolean') throw new HubError('unavailable', 200);
  const asking = askingOf(body);
  // only the records that wait for an admin are read and opened (the section shows no other); from an older hub that
  // names none, the ones whose need names a blocker
  const named = asking === null ? null : new Set(asking);
  const listed = listedItems(body).filter((item) =>
    named === null ? item.need !== null && item.need.blocker !== null : named.has(item.id),
  );
  const keys = listed.length === 0 ? [] : await orgKeys(context, org);
  const rows: OrgSubscriptionRow[] = [];
  for (const item of listed) {
    const base = { key: item.id, org, need: item.need, reading: item.reading };
    try {
      const answer = await context.client.request('GET', `/v1/subscriptions/${encodeURIComponent(item.id)}`);
      const { body: opened } = await openSubscription(context, item.id, answer, keys, org);
      rows.push({
        ...base,
        name: text(opened.name, 64),
        email: text(opened.email, 254),
        mailbox: isMailbox(opened.mailbox) ? opened.mailbox.email : null,
        token: typeof opened.token === 'string',
        code: null,
      });
    } catch (error) {
      if (error instanceof HubError && error.code === 'not_found') continue;
      rows.push({ ...base, name: null, email: null, mailbox: null, token: false, code: requestErrorCode(error) });
    }
  }
  return { org, rows, asking, rotationDue: body.rotation_due };
}

/** The organization's records sealed as stored (`records` of `GET /v1/orgs/{org}/subscriptions?records=sealed`) and
 *  its record of the second program, by ID. `program_records` may also hold the organization's KAS login (kind
 *  `kas`, ADR-418 as amended on 2026-12-23), which is no subscription and has no address: only the item of the kind
 *  `PROGRAM_KIND` is taken, as the agent tool's `orgsubs._program_rows` does. */
function sealedOf(body: unknown): { readonly records: Map<string, unknown>; readonly program: Map<string, unknown> } {
  const records = new Map<string, unknown>();
  const program = new Map<string, unknown>();
  if (!isRecord(body)) return { records, program };
  for (const [list, into, kind] of [
    [body.records, records, null],
    [body.program_records, program, PROGRAM_KIND],
  ] as const) {
    if (!Array.isArray(list)) continue;
    for (const item of list) {
      if (kind !== null && (!isRecord(item) || item.kind !== kind)) continue;
      const record = isRecord(item) ? item.record : null;
      const id = isRecord(record) && isRecord(record.header) ? record.header.id : null;
      if (typeof id === 'string') into.set(id, record);
    }
  }
  return { records, program };
}

/** Opens the organization's record of the second program with its key and an author its verified log names a reader
 *  of the key (`orgAuthorKey`), as `openSubscription` opens its subscriptions; the address its access token carries
 *  (`tokenAddress`), null without one. */
async function programAddress(
  context: RequestsContext,
  org: string,
  record: unknown,
  keys: readonly { readonly epoch: number; readonly key: Parameters<typeof openCredential>[0] }[],
): Promise<string | null> {
  const header = isRecord(record) && isRecord(record.header) ? record.header : {};
  if (header.owner !== org || header.kind !== PROGRAM_KIND) return null;
  const sigKey = orgAuthorKey(context.store, org, header.author);
  if (sigKey === null) return null;
  const checked = await verifyCredential(record, sigKey);
  const secret = keys.find((item) => item.epoch === checked.epoch)?.key;
  if (secret === undefined) return null;
  const body = parseJson(await openCredential(secret, record, sigKey));
  return isRecord(body) ? tokenAddress(body.token) : null;
}

/**
 * Writes the address of every subscription of `org` that has no trusted address in the organization's scope yet,
 * sealed for its members (ADR-1892 amendment of 2026-12-23, `core/subscriptions/addresses.ts`): an active admin's
 * browser reads the organization's subscriptions with every record sealed as stored in ONE request
 * (`GET /v1/orgs/{org}/subscriptions?records=sealed`), opens the records without an address with the organization's
 * key - also its record of the second program, whose address its access token carries; the organization's KAS login,
 * which `program_records` may hold as well, is no subscription and is left out (`sealedOf`) - and sends their addresses in
 * one request. So the sync is a fixed number of requests (the key's wraps, the list, the write) whatever the number of
 * records. A record that does not open, or names no address, is left out: its rows keep saying that the address is
 * missing. Returns the number written; nothing for a non-admin or while the switch is off. The organization's
 * addresses must have been read first (`loadAddresses`), so nothing is written twice.
 */
export async function syncOrgAddresses(context: TasksContext, org: string): Promise<number> {
  if (!adminOrgIds(context.store.getState()).includes(org)) return 0;
  const body = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/subscriptions?records=sealed`);
  const sealed = sealedOf(body);
  const keys = [...listedItems(body).map((item) => item.id), ...sealed.program.keys()];
  const missing = orgAddressesMissing(context.store.getState(), org, keys);
  if (missing.length === 0) return 0;
  const orgKeyList = await orgKeys(context, org);
  const found: AddressWrite[] = [];
  for (const id of missing) {
    try {
      const program = sealed.program.get(id);
      const email =
        program !== undefined
          ? await programAddress(context, org, program, orgKeyList)
          : sealed.records.has(id)
            ? (await openSubscription(context, id, { owner_id: org, record: sealed.records.get(id) }, orgKeyList, org))
                .body.email
            : null;
      if (isAddress(email)) found.push({ org, ref: id, email });
    } catch {
      // the row says that its address is missing and how it is repaired
    }
  }
  return found.length === 0
    ? 0
    : writeAddresses(
        context,
        org,
        found.sort((a, b) => a.ref.localeCompare(b.ref)),
      );
}

/** The rows that ask an admin to act (module comment) - the only ones `loadOrgSubscriptions` opens -, the longest
 *  waiting first. */
export function orgWaiting(found: OrgSubscriptions): OrgSubscriptionRow[] {
  const since = (row: OrgSubscriptionRow) => row.need?.since ?? 0;
  return [...found.rows].sort((a, b) => since(a) - since(b) || a.key.localeCompare(b.key));
}
