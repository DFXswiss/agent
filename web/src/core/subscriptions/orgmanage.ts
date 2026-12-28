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
// - Two logins of the second provider with one account share one quota, which the hub cannot see (`sameAccount`): the
//   later row names the earlier one (`owned.sameAs`), among the rows that were read. A login learns its account only
//   at the provider, so once it ended `refuseSameAccount` compares it and takes a second login of one account back
//   (ADR-1882, "One account, one record"); the records that do not open here were not compared, and it names them
//   (`NotCompared`).
// - `renameManaged`, `noteManaged` and `logoutManaged` change an own subscription and an organization's of either
//   provider alike (`changeSubscription` of `credentials/subscriptions.ts`).
import { orgKeys } from '../credentials/orgkeys';
import {
  beyondList,
  changeSubscription,
  type Edit,
  emailOf,
  entryFrom,
  type FirstNumbers,
  holdsWaiting,
  listedProvider,
  logoutSubscription,
  type Meta,
  NO_FORMS,
  noteSubscription,
  type OpenForms,
  openSubscription,
  type Program,
  readBeyond,
  removeSubscription,
  renameSubscription,
  REVOKE_URL,
  type Subscription,
  wordsOnly,
} from '../credentials/subscriptions';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { type RequestsContext, requestErrorCode } from '../requests/client';
import { logsIncomplete } from '../store/slices/orgs';
import { orgFirst, orgList, sealedRecords } from './onelist';
import type { Reading } from './ownmanage';

/** Where the user ends a login of the second provider there (the platform cannot; `PROGRAM_REVOKE_AT` of the
 *  agent tool). */
export const PROGRAM_REVOKE_URL = 'https://chatgpt.com/';

/** Where a login ends at its provider. */
export const revokeUrl = (provider: Program): string => (provider === 'openai' ? PROGRAM_REVOKE_URL : REVOKE_URL);

/** Whether a login of the provider names its account, which shows two of one account: the second provider's. */
const namesAccount = (provider: Program): boolean => provider === 'openai';

/** What tells two logins of one provider apart: the address in lower case and the account the login names. A login of
 *  the first provider names no account and its token no address, so its stored address alone tells. */
export interface ProgramAccount {
  readonly email: string | null;
  readonly account: string | null;
}

export function accountOf(body: unknown, provider: Program): ProgramAccount {
  const found = isRecord(body) ? body : {};
  return {
    email: emailOf(provider, found)?.toLowerCase() ?? null,
    account: namesAccount(provider) && typeof found.account_id === 'string' ? found.account_id : null,
  };
}

/** Whether two logins are of one account, which has one quota (ADR-1882, "One account, one record"): the same address,
 *  and no two different accounts. The account alone says nothing: the members of a team share it, each with a quota of
 *  their own; a login that names no address is compared with none. */
export const sameAccount = (one: ProgramAccount, other: ProgramAccount): boolean =>
  one.email !== null &&
  one.email === other.email &&
  (one.account === null || other.account === null || one.account === other.account);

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
  return rows.flatMap(({ id, provider, primary, reading, need }): OrgRow[] =>
    typeof id === 'string' && sealed.has(id)
      ? [
          {
            id,
            provider: listedProvider(provider),
            primary: primary === true,
            reading,
            need,
            record: sealed.get(id),
          },
        ]
      : [],
  );
}

/** The organization's subscriptions of both providers as its admin manages them (module comment), or with `first` the
 *  first ones and those of `shown` with an open form (`open`). */
export async function loadOrgManaged(
  context: RequestsContext,
  org: string,
  first = false,
  { shown, live }: Pick<Reading<OrgManaged>, 'shown' | 'live'> = { shown: null, live: () => true },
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
  const accounts: { readonly title: string; readonly account: ProgramAccount }[] = [];
  const items: Subscription[] = [];
  const add = ({ item, body: opened }: Awaited<ReturnType<typeof entryFrom>>) => {
    let sameAs: string | null = null;
    if (item.provider !== null && namesAccount(item.provider) && opened !== null) {
      const account = accountOf(opened, item.provider);
      sameAs = accounts.find((known) => sameAccount(known.account, account))?.title ?? null;
      if (item.email !== null) accounts.push({ title: item.name ?? item.email, account });
    }
    items.push({ ...item, owned: { org, sameAs } });
  };
  for (const row of rows)
    add(await entryFrom(context, row, { owner_id: org, record: row.record }, keys, incomplete, org));
  const settled = page !== null && holdsWaiting(page.waiting, rows.length);
  for (let before = next(); before !== undefined; before = next()) {
    again.push(before);
    const found = await readBeyond(context, before, keys, incomplete, settled, org);
    if (found !== null) add(found);
  }
  return {
    org,
    items,
    ...(page !== null && { numbers: { total: page.total, waiting: page.waiting } }),
    rotationDue: body.rotation_due,
  };
}

// --- changes ---

/** A subscription of the page: an own one, or one of an organization (`owned`), of either provider. */
export type Managed = Pick<Subscription, 'id' | 'owned'>;

export const renameManaged = (context: RequestsContext, item: Managed, name: string): Promise<void> =>
  renameSubscription(context, item.id, name, item.owned?.org);

/** Sets the note, or removes it for an empty text. */
export const noteManaged = (context: RequestsContext, item: Managed, note: string): Promise<void> =>
  noteSubscription(context, item.id, note, item.owned?.org);

/** Drops the login and keeps the record. */
export const logoutManaged = (context: RequestsContext, item: Managed): Promise<void> =>
  logoutSubscription(context, item.id, item.owned?.org);

/** The logged-out form of a record whose new login was refused: only the owner's words stay, not the address, which is
 *  the other record's. */
const refusedLogin: Edit = (body) => wordsOnly(body);

/** A subscription of the organization that was not compared, and why: its record does not open here, or one of the two
 *  logins names no address (`no_address`, a move only). It may be of the compared account. */
export interface NotCompared {
  readonly id: string;
  /** The provider of the compared login, known without opening the record. */
  readonly provider: Program;
  readonly code: string;
}

/** What the check after a login found: the title of the record this login was taken back for (null: the login stays),
 *  and the records it was not compared with. */
export interface AccountCheck {
  readonly refused: string | null;
  readonly notCompared: readonly NotCompared[];
}

/** The check after a login of the organization's subscription `id` of the second provider ended (null: its primary one;
 *  the twin of `refuse_same_account` of the agent tool): when another logged-in one is of the same account and was
 *  written before this one (the time in its header), this login is taken back - the record it created is removed, one
 *  that existed keeps its name and note and is logged out. A renewal or a new name signs that time again: when the
 *  other one was written since, both stay and the list marks them. A login whose own record does not open is compared
 *  with none, so the check fails with its code. One whose record the list does not name is compared with none either:
 *  the answer names the records that do not open here, as the tool does. A record that holds no login any more has no
 *  account to compare, so nothing is named. */
export async function refuseSameAccount(
  context: RequestsContext,
  org: string,
  id: string | null,
): Promise<AccountCheck> {
  const body = await orgList(context, org);
  if (!isRecord(body) || !Array.isArray(body.subscriptions)) throw new HubError('unavailable', 200);
  const rows = orgRows(body).flatMap(({ provider, ...row }) =>
    provider !== null && namesAccount(provider) ? [{ ...row, provider }] : [],
  );
  const own = rows.find((row) => (id === null ? row.primary : row.id === id));
  const keys = await orgKeys(context, org);
  const logins = [];
  const notCompared: NotCompared[] = [];
  for (const row of rows) {
    let opened;
    try {
      opened = await openSubscription(context, row.id, { owner_id: org, record: row.record }, keys, org);
    } catch (error) {
      if (row === own) throw error;
      notCompared.push({ id: row.id, provider: row.provider, code: requestErrorCode(error) });
      continue;
    }
    // one that holds no login has no account to compare
    if (opened.body.token === undefined) continue;
    const account = accountOf(opened.body, row.provider);
    const { version, ts } = opened.header as { version: number; ts: string };
    const title = typeof opened.body.name === 'string' ? opened.body.name : account.email;
    logins.push({ row, version, ts, account, title });
  }
  // the login's record is not in the list, so nothing was compared: the ones that do not open here are still named
  if (own === undefined) return { refused: null, notCompared };
  const mine = logins.find(({ row }) => row === own);
  if (mine === undefined) return { refused: null, notCompared: [] };
  const other = logins.find((item) => item.ts < mine.ts && sameAccount(mine.account, item.account));
  if (other === undefined) return { refused: null, notCompared };
  if (mine.version === 1) await removeSubscription(context, mine.row.id);
  else await changeSubscription(context, mine.row.id, refusedLogin, org);
  return { refused: other.title, notCompared };
}
