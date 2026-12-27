// Every subscription of an organization of both agent programs as its active admin manages them on "Manage
// subscriptions" (ADR-1892, ADR-1882 as amended on 2026-12-25; the twin of `agent-platform subscriptions org` and of
// its `rename`, `note`, `logout` and `remove`):
//
// - `loadOrgManaged`: ONE request, `GET /v1/orgs/{org}/subscriptions?records=sealed`, then every record of that answer
//   opened here with the organization's key (`orgKeys`): the first program's as `openSubscription` opens them, the
//   second program's as `openProgramRecord` - the primary one first. A record is a `Subscription` like an own one with
//   its organization and program (`owned`); one that does not open is `unverifiable` with its code, or `unchecked`
//   while a log it needs is missing. No token leaves this module.
// - Two logins of the second program with one account share one quota, which the hub cannot see (`sameAccount`): the
//   later row names the earlier one (`owned.sameAs`). A login learns its account only at the provider, so once it ended
//   `refuseSameAccount` compares it and takes a second login of one account back (ADR-1882, "One account, one record");
//   the records that do not open here were not compared, and it names them (`NotCompared`).
// - A change of the sealed body: for the first program `changeSubscription` of `credentials/subscriptions.ts`, for the
//   second one `changeProgram`, the same steps without a use (its primary record included, which is managed by its ID
//   like a further one), one retry after a concurrent write. `renameManaged`, `noteManaged` and `logoutManaged` build
//   on it for an own subscription and an organization's of either program alike. Every one of them stores the record
//   with its account's address in the body, also of a login that ended or was taken back; the addresses the hub holds
//   stay with it (ADR-1892 section 6e).
import { newHeader, sealCredential } from '../crypto/credential';
import { bodyJson } from '../encoding/json';
import { formatTime } from '../encoding/time';
import { ADDRESS_REQUIRED } from '../credentials/address';
import { orgKeys } from '../credentials/orgkeys';
import {
  type Edit,
  fetchSubscription,
  isMailbox,
  logoutSubscription,
  nameEdit,
  noteEdit,
  noteSubscription,
  openSubscription,
  type Program,
  readingOf,
  removeSubscription,
  renameSubscription,
  REVOKE_URL,
  type Subscription,
  type SubscriptionStatus,
} from '../credentials/subscriptions';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { RequestError, type RequestsContext, requestErrorCode } from '../requests/client';
import { logsIncomplete } from '../store/slices/orgs';
import { addressEntries, holdsNone, PROGRAM_KIND, programEmail, readStoredAddress, storedAddress } from './addresses';
import { openProgramRecord } from './orgs';
import { failureOf, need as listedNeed, unnamed } from './subscriptions';

/** Where the user ends a login of the second program at its provider (the platform cannot; `PROGRAM_REVOKE_AT` of the
 *  agent tool). */
export const PROGRAM_REVOKE_URL = 'https://chatgpt.com/';

/** Where the login of a program ends at its provider. */
export const revokeUrl = (program: Program): string => (program === 'openai' ? PROGRAM_REVOKE_URL : REVOKE_URL);

/** The program of a managed subscription: an own one of the page is always the first program's. */
export const programOf = (item: Pick<Subscription, 'owned'>): Program => item.owned?.program ?? 'claude';

/** What tells two logins of the second program apart: its address in lower case and the account it names. */
export interface ProgramAccount {
  readonly email: string | null;
  readonly account: string | null;
}

export const accountOf = (body: unknown): ProgramAccount => ({
  email: programEmail(body)?.toLowerCase() ?? null,
  account: isRecord(body) && typeof body.account_id === 'string' ? body.account_id : null,
});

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

/** An organization's subscriptions of both programs (module comment). */
export interface OrgManaged {
  readonly org: string;
  readonly items: readonly Subscription[];
  /** The organization holds its primary subscription of the second program. */
  readonly primaryHeld: boolean;
  /** A former holder still has the organization's key: an admin rotates it. */
  readonly rotationDue: boolean;
}

/** A row of the hub's answer with its sealed record, of either program. */
interface Row {
  readonly id: string;
  readonly program: Program;
  readonly primary: boolean;
  readonly record: unknown;
  readonly meta: Record<string, unknown>;
}

const rowsOf = (value: unknown): Record<string, unknown>[] => (Array.isArray(value) ? value.filter(isRecord) : []);

/** The rows of both programs (module comment); a KAS login among `program_records` is no subscription. */
function listed(body: Record<string, unknown>): Row[] {
  const sealed = new Map(rowsOf(body.records).map((item) => [item.id, item.record]));
  const first = rowsOf(body.subscriptions).flatMap((meta): Row[] =>
    // a record the answer does not carry was removed meanwhile
    typeof meta.id === 'string' && sealed.has(meta.id)
      ? [{ id: meta.id, program: 'claude', primary: false, record: sealed.get(meta.id), meta }]
      : [],
  );
  const second = rowsOf(body.program_records).flatMap((meta): Row[] => {
    const record = isRecord(meta.record) ? meta.record : {};
    const id = isRecord(record.header) ? record.header.id : null;
    if (meta.kind !== PROGRAM_KIND || typeof id !== 'string') return [];
    // a hub from before the further ones lists the primary one alone and names no `primary`
    return [{ id, program: 'openai', primary: meta.primary !== false, record, meta }];
  });
  return [...second, ...first];
}

/** The organization's subscriptions of the second program in an answer's `program_records`. */
export const programRows = (records: unknown): Row[] => listed({ program_records: records });

const textOr = (value: unknown): string | null => (typeof value === 'string' ? value : null);

type Keys = Awaited<ReturnType<typeof orgKeys>>;

/** The opened body of a row's record and the version of its verified header. */
async function openedRow(
  context: RequestsContext,
  org: string,
  row: Row,
  keys: Keys,
): Promise<{ readonly body: Record<string, unknown>; readonly version: number }> {
  const { header, body } =
    row.program === 'openai'
      ? await openProgramRecord(context, org, row.record, keys)
      : await openSubscription(context, row.id, { owner_id: org, record: row.record }, keys, org);
  return { body: { ...body } as Record<string, unknown>, version: header.version as number };
}

/** The organization's subscriptions of both programs as its admin manages them (module comment). */
export async function loadOrgManaged(context: RequestsContext, org: string): Promise<OrgManaged> {
  const body = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/subscriptions?records=sealed`);
  if (!isRecord(body) || !Array.isArray(body.subscriptions) || typeof body.rotation_due !== 'boolean')
    throw new HubError('unavailable', 200);
  const rows = listed(body);
  const keys = rows.length === 0 ? [] : await orgKeys(context, org);
  const incomplete = logsIncomplete(context.store.getState().orgs, [org]);
  const accounts: { readonly title: string; readonly account: ProgramAccount }[] = [];
  const items: Subscription[] = [];
  // a login whose body names no address shows the one the hub holds sealed for the organization (`storedAddress`);
  // without one there it is in no list (`holdsNone`, `unnamed`)
  const stored = addressEntries(body.addresses);
  for (const row of rows) {
    // whether a login is needed is the hub's `need`, never a guess of the browser (owner rule 2026-12-10)
    const need = listedNeed(row.meta.need);
    if (unnamed(need)) continue;
    const reading = readingOf(row.meta.reading);
    const base = { id: row.id, primary: row.primary, reading, failure: failureOf(row.meta.failure), use: null };
    let opened: Record<string, unknown>;
    let version: number;
    try {
      ({ body: opened, version } = await openedRow(context, org, row, keys));
    } catch (error) {
      const code = requestErrorCode(error);
      // an author the logs do not name is no verdict while a log is missing (ADR-082 section 9.14)
      const status: SubscriptionStatus = code === 'author_not_writer' && incomplete ? 'unchecked' : 'unverifiable';
      const blank = { name: null, note: null, email: null, mailbox: null };
      items.push({ ...base, ...blank, status, code, owned: { org, program: row.program, sameAs: null } });
      continue;
    }
    const second = row.program === 'openai';
    const own = second ? programEmail(opened) : textOr(opened.email);
    const email = own ?? (await storedAddress(org, keys, stored.get(row.id), version));
    if (email === null && holdsNone(body.addresses, row.id)) continue;
    let sameAs: string | null = null;
    // one that holds no login shares no quota
    if (second && opened.token !== undefined) {
      // two logins are compared by what each login itself names, as the tool does
      const account = accountOf(opened);
      sameAs = accounts.find((known) => sameAccount(known.account, account))?.title ?? null;
      if (own !== null) accounts.push({ title: accountTitle(own, textOr(opened.name)), account });
    }
    const status: SubscriptionStatus =
      opened.token === undefined
        ? 'not_logged_in'
        : need !== null && need.blocker !== null
          ? 'login_needed'
          : 'logged_in';
    items.push({
      ...base,
      status,
      code: null,
      name: textOr(opened.name),
      note: textOr(opened.note),
      email,
      mailbox: isMailbox(opened.mailbox) ? opened.mailbox.email : null,
      owned: { org, program: row.program, sameAs },
    });
  }
  return {
    org,
    items,
    primaryHeld: rows.some((row) => row.program === 'openai' && row.primary),
    rotationDue: body.rotation_due,
  };
}

// --- changes ---

const CONCURRENT = new Set(['version_conflict', 'epoch_stale']);

async function changeProgramOnce(context: RequestsContext, org: string, id: string, edit: Edit): Promise<boolean> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  const answer = await fetchSubscription(context, id);
  if (answer === null) throw new RequestError('not_found');
  const record = isRecord(answer) ? answer.record : null;
  const keys = await orgKeys(context, org);
  const opened = await openProgramRecord(context, org, record, keys);
  if (opened.header.id !== id) throw new RequestError('header_invalid');
  // the record opened with one of them, so there is a newest one
  const latest = keys[0]!;
  const version = opened.header.version as number;
  // the address of its account, which its body keeps also without a login; of a record from before that names none the
  // one the hub holds for the organization
  const email = programEmail(opened.body) ?? (await readStoredAddress(context, { id, version, owner: org, org }, keys));
  if (email === null) throw new RequestError(ADDRESS_REQUIRED);
  const body: Record<string, unknown> = { ...opened.body, email };
  edit(body);
  const header = newHeader({
    id,
    owner: org,
    kind: PROGRAM_KIND,
    version: version + 1,
    epoch: latest.epoch,
    author: userId,
    ts: formatTime(context.now()),
  });
  const sealed = await sealCredential(latest.key, header, bodyJson(body), identity.sig.privateKey);
  try {
    await context.client.request('PUT', `/v1/subscriptions/${encodeURIComponent(id)}`, {
      body: { record: sealed, expected_version: version },
    });
    return true;
  } catch (error) {
    if (error instanceof HubError && CONCURRENT.has(error.code)) return false;
    throw error;
  }
}

/** Changes one of the organization's subscriptions of the second program (module comment). */
export async function changeProgram(context: RequestsContext, org: string, id: string, edit: Edit): Promise<void> {
  if (await changeProgramOnce(context, org, id, edit)) return;
  if (!(await changeProgramOnce(context, org, id, edit))) throw new RequestError('version_conflict');
}

/** A subscription of the page: an own one, or one of an organization of either program (`owned`). */
export type Managed = Pick<Subscription, 'id' | 'owned'>;

export function renameManaged(context: RequestsContext, item: Managed, name: string): Promise<void> {
  return programOf(item) === 'openai'
    ? changeProgram(context, item.owned!.org, item.id, nameEdit(name))
    : renameSubscription(context, item.id, name, item.owned?.org);
}

/** Sets the note, or removes it for an empty text. */
export function noteManaged(context: RequestsContext, item: Managed, note: string): Promise<void> {
  return programOf(item) === 'openai'
    ? changeProgram(context, item.owned!.org, item.id, noteEdit(note))
    : noteSubscription(context, item.id, note, item.owned?.org);
}

/** The body of a logged-out login of the second program: only the owner's words and the account's address stay, with
 *  why there is no token (`logged_out`; the tool's `subscriptions logout`). */
export const loggedOut: Edit = (body) => {
  const email = programEmail(body);
  for (const key of Object.keys(body)) if (key !== 'name' && key !== 'note') delete body[key];
  body.relogin = 'logged_out';
  if (email !== null) body.email = email;
};

/** Drops the login and keeps the record. */
export function logoutManaged(context: RequestsContext, item: Managed): Promise<void> {
  return programOf(item) === 'openai'
    ? changeProgram(context, item.owned!.org, item.id, loggedOut)
    : logoutSubscription(context, item.id, item.owned?.org);
}

/** A subscription of the organization whose account is unknown here, since its record does not open, and why: it may be
 *  of the compared account. */
export interface NotCompared {
  readonly id: string;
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

/** The check after a login of the organization's subscription `id` of the second program ended (null: its primary one;
 *  the twin of `refuse_same_account` of the agent tool): when another logged-in one is of the same account and was
 *  written before this one (the time in its header), this login is taken back - the record it created is removed, one
 *  that existed is logged out like any other (`loggedOut`: it names this account until its next login). A renewal or a
 *  new name signs that time again: when the other one was written since, both stay and the list marks them. A login whose own record does not open is compared
 *  with none, so the check fails with its code. One whose record the list does not name yet is compared with none
 *  either (`listed` false): the caller asks again. A record that holds no login any more has no account to compare, so
 *  nothing is named. */
export async function refuseSameAccount(
  context: RequestsContext,
  org: string,
  id: string | null,
): Promise<AccountCheck> {
  const body = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/subscriptions`);
  if (!isRecord(body) || !Array.isArray(body.program_records)) throw new HubError('unavailable', 200);
  const rows = programRows(body.program_records);
  const own = rows.find((row) => (id === null ? row.primary : row.id === id));
  if (own === undefined) return { listed: false, refused: null, notCompared: [] };
  const keys = await orgKeys(context, org);
  const logins = [];
  const notCompared: NotCompared[] = [];
  for (const row of rows) {
    let opened;
    try {
      opened = await openProgramRecord(context, org, row.record, keys);
    } catch (error) {
      if (row === own) throw error;
      notCompared.push({ id: row.id, code: requestErrorCode(error) });
      continue;
    }
    // one that holds no login has no account to compare
    if (opened.body.token === undefined) continue;
    const account = accountOf(opened.body);
    const { version, ts } = opened.header as { version: number; ts: string };
    const email = programEmail(opened.body);
    const title = email === null ? null : accountTitle(email, opened.body.name ?? null);
    logins.push({ row, version, ts, account, title });
  }
  const mine = logins.find(({ row }) => row === own);
  if (mine === undefined) return { listed: true, refused: null, notCompared: [] };
  const other = logins.find((item) => item.ts < mine.ts && sameAccount(mine.account, item.account));
  if (other === undefined) return { listed: true, refused: null, notCompared };
  if (mine.version === 1) await removeSubscription(context, mine.row.id);
  else await changeProgram(context, org, mine.row.id, loggedOut);
  return { listed: true, refused: other.title, notCompared };
}
