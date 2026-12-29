// Every subscription of an organization of both providers as its active admin manages them on "Manage subscriptions"
// (ADR-1892, PR-3381; the twin of `agent-platform subscriptions org` and of its `rename`, `note`, `logout` and
// `remove`):
//
// - `loadOrgManaged`: ONE request, the one list with its sealed records (`orgList`), then every record of that answer
//   opened here with the organization's key (`orgKeys`, `entryFrom`), whatever its provider. A record is a
//   `Subscription` like an own one with its organization (`owned`); one that does not open is `unverifiable` with its
//   code, or `unchecked` while a log it needs is missing. No token leaves this module. The landing page reads the
//   first ones alone (`first`, `orgFirst`): at most ten, what waits for a person first, with the hub's numbers of all.
//   One whose card has an open form (`open`) and which they no longer name is read again by its ID and stands last.
// - Two logins of one provider with one account share one quota, which the hub cannot see (`sameAccount`): the later row
//   names the earlier one (`owned.sameAs`), among the rows that were read. A login learns its account only at the
//   provider, so once it ended `refuseSameAccount` compares it and takes a second login of one account back (ADR-1882,
//   "One account, one record"); it names the records it was not compared with (`NotCompared`).
// - A subscription whose first measurement has no outcome yet (ADR-1892 section 6d) and one without an address (section
//   6e, `entryFrom`) is in no list.
// - `labelManaged`, `mailboxManaged` and `logoutManaged` change an own subscription and an organization's of either
//   provider alike (`changeSubscription` of `credentials/subscriptions.ts`).
import { orgKeys } from '../credentials/orgkeys';
import {
  beyondList,
  changeSubscription,
  emailOf,
  entryFrom,
  fetchSubscription,
  type FirstNumbers,
  holdsWaiting,
  type Labels,
  labelSubscription,
  listedProvider,
  loggedOut,
  logoutSubscription,
  type Mailbox,
  type Meta,
  NO_FORMS,
  type OpenForms,
  openSubscription,
  type Program,
  readBeyond,
  removeSubscription,
  REVOKE_URL,
  setSubscriptionMailbox,
  type Subscription,
} from '../credentials/subscriptions';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { type RequestsContext, RequestError, requestErrorCode } from '../requests/client';
import { logsIncomplete } from '../store/slices/orgs';
import { programAccount } from './addresses';
import { isSeen, older, type Only, orgFirst, orgList, sealedRecords } from './onelist';
import type { Reading } from './ownmanage';

/** Where the user ends a login of the second provider there (the platform cannot; `PROGRAM_REVOKE_AT` of the
 *  agent tool). */
export const PROGRAM_REVOKE_URL = 'https://chatgpt.com/';

/** Where a login ends at its provider. */
export const revokeUrl = (provider: Program): string => (provider === 'openai' ? PROGRAM_REVOKE_URL : REVOKE_URL);

/** Whether a login of the provider names its account, which shows two of one account: the second provider's. */
const namesAccount = (provider: Program): boolean => provider === 'openai';

/** What tells two logins of one provider apart: the address in lower case and the account the login names, for a pasted
 *  token the one the token names (`programAccount`). A login of the first provider names no account and its token no
 *  address, so its stored address alone tells. */
export interface ProgramAccount {
  readonly email: string | null;
  readonly account: string | null;
}

export function accountOf(body: unknown, provider: Program): ProgramAccount {
  const found = isRecord(body) ? body : {};
  return {
    email: emailOf(provider, found)?.toLowerCase() ?? null,
    account: namesAccount(provider) ? programAccount(found) : null,
  };
}

/** Whether two logins are of one account, which has one quota (ADR-1882, "One account, one record"): the same address,
 *  and no two different accounts. The account alone says nothing: the members of a team share it, each with a quota of
 *  their own; a login that names no address is compared with none. */
export const sameAccount = (one: ProgramAccount, other: ProgramAccount): boolean =>
  one.email !== null &&
  one.email === other.email &&
  (one.account === null || other.account === null || one.account === other.account);

/** How another login of the same account is named: by its address, its own name beside it (both logins have that
 *  address, the name tells which one is meant). */
const accountTitle = (email: string, name: string | null): string => (name === null ? email : `${email} (${name})`);

const textOr = (value: unknown): string | null => (typeof value === 'string' ? value : null);

/** An organization's subscriptions of both providers (module comment). */
export interface OrgManaged {
  readonly org: string;
  readonly items: readonly Subscription[];
  /** Only for the first ones: the hub's numbers of all. */
  readonly numbers?: FirstNumbers;
  /** A former holder still has the organization's key: an admin rotates it. */
  readonly rotationDue: boolean;
}

/** A row of the one list with its sealed record. */
export interface OrgRow extends Meta {
  /** Null for one this version does not know (`listedProvider`). */
  readonly provider: Program | null;
  readonly record: unknown;
}

/** The rows of an answer of `orgList` with the sealed record of each; one the answer does not carry was removed
 *  meanwhile. */
export function orgRows(body: Record<string, unknown>): OrgRow[] {
  const sealed = sealedRecords(body);
  const rows = Array.isArray(body.subscriptions) ? body.subscriptions.filter(isRecord) : [];
  return rows.flatMap(({ id, provider, primary, reading, need, failure }): OrgRow[] =>
    typeof id === 'string' && sealed.has(id)
      ? [
          {
            id,
            provider: listedProvider(provider),
            primary: primary === true,
            reading,
            need,
            failure,
            record: sealed.get(id),
          },
        ]
      : [],
  );
}

/** The organization's subscriptions of both providers as its admin manages them (module comment), or with `first` the
 *  first ones and those of `shown` with an open form (`open`); `readAt`: when this read was started
 *  (`Subscription.readAt`). */
export async function loadOrgManaged(
  context: RequestsContext,
  org: string,
  first = false,
  { shown, live, readAt }: Omit<Reading<OrgManaged>, 'onPart'> = { shown: null, live: () => true },
  open: OpenForms = NO_FORMS,
): Promise<OrgManaged> {
  const page = first ? await orgFirst(context, org) : null;
  const body = page === null ? await orgList(context, org) : page.body;
  if (!isRecord(body) || !Array.isArray(body.subscriptions) || typeof body.rotation_due !== 'boolean')
    throw new HubError('unavailable', 200);
  const rows = orgRows(body);
  // asked for each time: a form opens and closes while the list is read
  const again: Pick<Subscription, 'id'>[] = [];
  const next = () =>
    page !== null && live() ? beyondList(shown?.items ?? [], [...rows, ...again], open)[0] : undefined;
  const keys = rows.length === 0 && next() === undefined ? [] : await orgKeys(context, org);
  const incomplete = logsIncomplete(context.store.getState().orgs, [org]);
  const accounts: { readonly provider: Program; readonly title: string; readonly account: ProgramAccount }[] = [];
  const items: Subscription[] = [];
  const add = (found: Awaited<ReturnType<typeof entryFrom>>) => {
    if (found === null) return;
    const { item, body: opened } = found;
    let sameAs: string | null = null;
    // one that holds no login shares no quota
    if (item.provider !== null && opened !== null && opened.token !== undefined) {
      const { provider } = item;
      // two logins are compared by what each login itself names, as the tool does
      const account = accountOf(opened, provider);
      const others = accounts.filter((known) => known.provider === provider);
      sameAs = others.find((known) => sameAccount(known.account, account))?.title ?? null;
      const own = emailOf(provider, opened);
      if (own !== null) accounts.push({ provider, title: accountTitle(own, item.name), account });
    }
    items.push({ ...item, owned: { org, sameAs }, ...(readAt !== undefined && { readAt }) });
  };
  for (const row of rows)
    add(await entryFrom(context, row, { owner_id: org, record: row.record }, keys, incomplete, body.addresses, org));
  const settled = page !== null && holdsWaiting(page.waiting, rows.length);
  for (let before = next(); before !== undefined; before = next()) {
    again.push(before);
    add(await readBeyond(context, before, keys, incomplete, settled, org));
  }
  return {
    org,
    items,
    ...(page !== null && { numbers: { total: page.total, waiting: page.waiting, unlisted: page.unlisted } }),
    rotationDue: body.rotation_due,
  };
}

// --- changes ---

/** A subscription of the page: an own one, or one of an organization (`owned`), of either provider. */
export type Managed = Pick<Subscription, 'id' | 'owned'>;

/** Writes the name, the note (removed for an empty text) or both at once. */
export const labelManaged = (context: RequestsContext, item: Managed, labels: Partial<Labels>): Promise<void> =>
  labelSubscription(context, item.id, labels, item.owned?.org);

/** Sets the own mailbox, or removes it (`null`). */
export function mailboxManaged(context: RequestsContext, item: Managed, mailbox: Mailbox | null): Promise<void> {
  return setSubscriptionMailbox(context, item.id, mailbox, item.owned?.org);
}

/** Drops the login and keeps the record. */
export const logoutManaged = (context: RequestsContext, item: Managed): Promise<void> =>
  logoutSubscription(context, item.id, item.owned?.org);

/** Why two opened logins were not compared: one of them names no address, so its account is unknown. */
export const NO_ADDRESS = 'no_address';

/** A subscription of the organization that was not compared, and why: its record does not open here, or one of the two
 *  logins names no address (`NO_ADDRESS`). It may be of the compared account. */
export interface NotCompared {
  readonly id: string;
  /** The provider of the compared login, known without opening the record. */
  readonly provider: Program;
  readonly code: string;
}

/** What the check after a login found: the title of the record this login was taken back for (null: the login stays),
 *  and the records it was not compared with. */
export interface AccountCheck {
  /** The organization's list names the login's record: false until its first measurement ended (ADR-1892 section 6d),
   *  so nothing was compared yet and the caller checks again. */
  readonly listed: boolean;
  readonly refused: string | null;
  readonly notCompared: readonly NotCompared[];
}

/** The check after a login of the organization's subscription `id` of `provider` ended (null: its primary one; the
 *  twin of `refuse_same_account` of the agent tool): when another logged-in one of its provider is of the same account
 *  and was written before this one (the time in its header), this login is taken back - the record it created is
 *  removed, one that existed is logged out like any other (`loggedOut`: it keeps what its owner set and names this
 *  account until its next login). A renewal or a new name signs that time again: when the other one was written since,
 *  both stay and the list marks them. A login whose own record does not open is compared with none, so the check fails
 *  with its code. One whose record the list does not name yet is compared with none either (`listed` false): the caller
 *  asks again. A record that holds no login any more has no account to compare, so nothing is named.
 *
 *  Of two written in the same millisecond the one with the smaller ID stays, as the agent tool decides it. Only the
 *  compared login is ever taken back (`takenBack`): when another write reached it or the one it was compared with
 *  meanwhile, it is compared again from the start, `COMPARISONS` times at most, then `version_conflict`. */
export async function refuseSameAccount(
  context: RequestsContext,
  org: string,
  id: string | null,
  provider: Program,
): Promise<AccountCheck> {
  for (let attempt = 0; attempt < COMPARISONS; attempt += 1) {
    const found = await compareLogin(context, org, id, provider);
    // one that went after it was compared is in no list any more: nothing is left to ask again for
    if (found !== null) return attempt > 0 ? { ...found, listed: true } : found;
  }
  throw new RequestError('version_conflict');
}

/** How often `refuseSameAccount` compares a login whose record changes between the comparison and the way back. */
export const COMPARISONS = 3;

/** Takes the compared login back: removes the record it created, logs out one that existed. Only while the record and the
 *  one it was compared with (`seen.compared`) are in their compared states, at this organization: false when one of them
 *  changed, moved or went meanwhile, and nothing is done. A hub that cannot remove one state alone (`older`) logs the
 *  new record out instead, or refuses that too (`signature_hub_outdated`), which the check then says; for one that
 *  compares no other record it is read once more right before. */
async function takenBack(
  context: RequestsContext,
  org: string,
  id: string,
  seen: Only & Required<Pick<Only, 'compared'>>,
): Promise<boolean> {
  const held = await fetchSubscription(context, seen.compared.id);
  if (!isRecord(held) || held.owner_id !== org || !isSeen(held.record, seen.compared)) return false;
  try {
    if (seen.version === 1) {
      try {
        await removeSubscription(context, id, false, seen);
        return true;
      } catch (error) {
        if (!older(error)) throw error;
      }
    }
    await changeSubscription(context, id, loggedOut, org, seen);
  } catch (error) {
    if (['version_conflict', 'not_found'].includes(requestErrorCode(error))) return false;
    throw error;
  }
  return true;
}

/** An opened login of the organization's list, to compare. */
interface Login {
  readonly row: ReturnType<typeof orgRows>[number];
  readonly version: number;
  readonly ts: string;
  readonly account: ProgramAccount;
  readonly title: string | null;
}

/** One comparison of `refuseSameAccount`; null when the login changed before it was taken back. */
async function compareLogin(
  context: RequestsContext,
  org: string,
  id: string | null,
  provider: Program,
): Promise<AccountCheck | null> {
  const body = await orgList(context, org);
  if (!isRecord(body) || !Array.isArray(body.subscriptions)) throw new HubError('unavailable', 200);
  const rows = orgRows(body).filter((row) => row.provider === provider);
  const own = rows.find((row) => (id === null ? row.primary : row.id === id));
  if (own === undefined) return { listed: false, refused: null, notCompared: [] };
  const keys = await orgKeys(context, org);
  const logins: Login[] = [];
  const notCompared: NotCompared[] = [];
  for (const row of rows) {
    let opened;
    try {
      opened = await openSubscription(context, row.id, { owner_id: org, record: row.record }, keys, org);
    } catch (error) {
      if (row === own) throw error;
      notCompared.push({ id: row.id, provider, code: requestErrorCode(error) });
      continue;
    }
    // one that holds no login has no account to compare
    if (opened.body.token === undefined) continue;
    const account = accountOf(opened.body, provider);
    const { version, ts } = opened.header as { version: number; ts: string };
    const email = emailOf(provider, opened.body);
    const title = email === null ? null : accountTitle(email, textOr(opened.body.name));
    logins.push({ row, version, ts, account, title });
  }
  const mine = logins.find(({ row }) => row === own);
  if (mine === undefined) return { listed: true, refused: null, notCompared: [] };
  for (const { row, account } of logins)
    if (row !== own && (mine.account.email === null || account.email === null))
      notCompared.push({ id: row.id, provider, code: NO_ADDRESS });
  // in the same millisecond the ID decides, so of two logins exactly one is taken back
  const earlier = (item: Login) => item.ts < mine.ts || (item.ts === mine.ts && item.row.id < mine.row.id);
  const other = logins.find((item) => earlier(item) && sameAccount(mine.account, item.account));
  if (other === undefined) return { listed: true, refused: null, notCompared };
  const state = ({ row, version }: Login) => ({
    version,
    sig: (row.record as { sig: string }).sig, // checked when the record was opened
  });
  const seen = { ...state(mine), compared: { id: other.row.id, ...state(other) } };
  if (!(await takenBack(context, org, mine.row.id, seen))) return null;
  return { listed: true, refused: other.title, notCompared };
}
