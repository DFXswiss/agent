// Every model subscription of the user at a glance (rule E-30, KOR-68, ADR-091; data of KOR-69, ADR-090; twin of
// `agent_platform/subscriptions.py` `subscriptions list`), measured centrally – nothing runs on the user's computer:
//
// - `GET /v1/me/subscriptions`: every subscription of the user of both providers (`ownList`) with its newest reading
//   (windows, reading device, `unreadable`). The page shows what the list names at once (`listedRows`: the hub's
//   reading and need, no name yet, owner rule 2026-12-12: everything within 100 ms) and the opened rows of the same
//   load once they are there. Each record is fetched at every load (`GET /v1/subscriptions/{id}`, side by side with the
//   logs and the own keys, `openSubscriptions`; nothing of an earlier load is kept, owner rule 2026-12-10) and opened
//   here like every own record (owner, ID and kind of the header, author the user, any active agent of the user or a
//   device the verified logs entitle to the user's `CK`, signature, `CK` of the record's epoch) for what only the owner
//   may read: name, note, address, whether it holds a token ("not logged in" without one) and its use. A record that
//   does not open still shows its reading (`unverifiable` with the code) but nothing the hub says about it: no state,
//   no need, never a login (ADR-082 section 9.14; `unverifiable`). Whether it counts is the hub's verdict from the
//   database.
// - The token files of the holder of the platform role `operator` (KOR-50, ADR-081 section 6) and every figure – the
//   one figure of each subscription, the totals per category and provider ("usable now: X of N", the next release, the
//   ONE count of the subscriptions on the platform, ADR-091 section 3b), the preview and the course – are the hub's
//   (`summary.ts`, `GET /v1/me/subscriptions/summary`, ADR-091 sections 3b-3d as of 2026-12-04): they depend only on
//   the database - the hub decides itself which records verify; what the browser could open or load is its display
//   only and changes no figure - and the page shows them as they are. A token file's row comes from its entry in that
//   answer (`operatorRow`).
// - `shared` of the same answer (ADR-703, `sharedRows`): every subscription of another owner the user's sessions may
//   use (the operator's pool, an organization's share); one shared with an organization names its owner by ID
//   (ADR-754), the pool's names nobody. The hub counts them in "DFX Workspace" like the own ones (the headline, "usable
//   now"), each once; the page lists them after the own ones, by the organization they are usable through
//   (`sharedOrg`, `inOrder` of `overview-view.ts`), and the user's own use of them and tasks on them are on "Who used
//   how much" (rule E-61).
//
// What stays here: loading and opening the records, their status and need, the way to a login, the age of a read and
// the colour of a share left (30 % left or less amber, 10 % or less red, `freeLevel`). The time to a reset is written
// by the shared `untilLabel` of `core/calm/time.ts`. Nothing missing is shown as 0 %. The page is the owner's own:
// nobody else reads it.
import { parseJson } from '../encoding/json';
import { openCredential, verifyCredential } from '../crypto/credential';
import type { Fields } from '../crypto/fields';
import { meOrgs } from '../account/session';
import type { OperatorSubscription } from '../credentials/orgQuotas';
import { isBodyOf, type Program, providerOfKind } from '../credentials/subscriptions';
import { orderedWindows, WINDOW_RE } from '../credentials/quotas';
import { listOwnKeys, type OwnKey } from '../credentials/records';
import { authorKey } from '../github/connection';
import { HubError } from '../net/signedFetch';
import { isPlatformOperator } from '../platform/admin';
import { isRecord } from '../registry';
import { type RequestsContext, RequestError, requestErrorCode } from '../requests/client';
import { logsIncomplete } from '../store/slices/orgs';
import type { StoreState } from '../store/store';
import {
  type AddressOutcome,
  addressEntries,
  addressWrites,
  type HubAddress,
  hubAddress,
  joinOutcomes,
  openAddressOf,
  type OpenedAddress,
  type OpenedRecord,
  programEmail,
  recordSig,
  type RowAddress,
  writeAddresses,
} from './addresses';
import { NEED_LOADING, needIn, ownList, readById } from './onelist';

/** The platform role `operator` (its one definition is `core/platform/admin.ts`). */
export { OPERATOR_ROLE } from '../platform/admin';
/** The window id of an operator subscription whose hub reading names only its binding window (KOR-50). */
export const FULLEST = 'fullest';

/** A provider (driver) by ID: its display name. A further provider is one more entry; unknown IDs show themselves. */
export const PROVIDERS: Readonly<Record<string, { readonly name: string }>> = {
  claude: { name: 'Claude' },
  openai: { name: 'ChatGPT' },
};
export const providerName = (provider: string): string => PROVIDERS[provider]?.name ?? provider;

export interface QuotaWindow {
  /** `five_hour`, `seven_day`, `weekly:<model>` or `FULLEST`. */
  readonly window: string;
  readonly usedPercent: number;
  /** Unix ms, null when unknown. */
  readonly resetsAt: number | null;
}

export interface Reading {
  /** Unix ms of the read. */
  readonly fetchedAt: number;
  readonly deviceId: string | null;
  /** The usage endpoint refused the token (`fetchedAt` is the time of the refusal). */
  readonly unreadable: boolean;
  readonly windows: readonly QuotaWindow[];
}

/**
 * What a subscription shows (2026-12-01: ""nicht lesbar" darf es nicht geben"): never "not readable". One that cannot be
 * measured, or soon will not be, says what is to be done: `login_needed` (its owner logs it in), `check_needed` (its
 * owner passes the provider's check for humans), `renewing` (the platform logs it in again by itself).
 */
export type Status =
  'logged_in' | 'not_logged_in' | 'login_needed' | 'check_needed' | 'renewing' | 'unverifiable' | 'measured';

/** Why a subscription cannot be measured (or soon will not be) and what stops the platform (`need` of the hub). */
export interface Need {
  /** `token_expiring`, `token_expired`, `token_refused`, `renewal_failed`, `provider_refused` (the provider refused
   *  its use, `401`/`403`: a new login is needed, unless for a further record whose block is not confirmed a reading
   *  or an answered request shows its current version works); `unreadable` when only the reading says so (an older
   *  hub or device). */
  readonly cause: string;
  /** `mailbox_missing`, `human_check`, `login_failed`, `manual`; null while the platform logs it in itself. */
  readonly blocker: string | null;
  /** Unix ms since when the subscription needs something. */
  readonly since: number;
}

export const NEED_CAUSES = [
  'token_expiring',
  'token_expired',
  'token_refused',
  'renewal_failed',
  'provider_refused',
  'unreadable',
];
export const NEED_BLOCKERS = ['mailbox_missing', 'human_check', 'login_failed', 'manual'];

/** The status of a subscription that needs something (module comment of `Status`). */
export const needStatus = (found: Need): Status =>
  found.blocker === null ? 'renewing' : found.blocker === 'human_check' ? 'check_needed' : 'login_needed';

/** A status that asks its owner to act ("Needs your decision"). */
export const asksOwner = (status: Status): boolean => status === 'login_needed' || status === 'check_needed';

/** The one rule of every number and list of the subscriptions that ask their owner to act: a row whose key the hub
 *  names in `owner_requests` of its summary (`asking`, `Summary.asking`; the hub counts the tile "Needs a decision" by
 *  the same rule) - never what the browser derives itself. Only from a hub that names none (`asking` null: an older
 *  hub, or its summary not read) a row whose status asks (`asksOwner`). */
export function ownerAsks(asking: readonly string[] | null): (row: SubscriptionRow) => boolean {
  if (asking === null) return (row) => asksOwner(row.status);
  const named = new Set(asking);
  return (row) => named.has(row.key);
}

export interface Use {
  readonly pool: boolean;
  readonly orgs: readonly string[];
}

/** What only a subscription of another owner carries (ADR-703). The user's own use of it and tasks on it are on
 *  "Who used how much" (rule E-61, ADR-642: one place), not here. */
export interface SharedUse {
  /** The owner's user ID of one shared with an organization (`owner_id`, ADR-754): the page names the owner as that
   *  organization's member list does; null for one of the operator's pool and from an older hub. */
  readonly owner: string | null;
  /** Its address as the hub returns it (`address`, ADR-1892 section 6c): sealed for one of the reader's organizations
   *  or why there is none; null from an older hub. */
  readonly hub: HubAddress | null;
  /** Its address as the reader shows it: `loading` until the load opened it (`openSubscriptions`). */
  readonly address: RowAddress;
}

export interface SubscriptionRow {
  /** The record ID, or `operator:<label>` for an operator subscription of a token file. */
  readonly key: string;
  readonly provider: string;
  /** What the row is to the user, never its provider: `record` an own subscription, `operator` a token file, `shared`
   *  a subscription of another owner the user's sessions may use (ADR-703). */
  readonly source: 'record' | 'operator' | 'shared';
  /** The record that serves the user's own sessions. */
  readonly primary: boolean;
  readonly name: string | null;
  readonly note: string | null;
  /** The address the subscription signed in with. */
  readonly email: string | null;
  readonly status: Status;
  /** The code of an `unverifiable` record. */
  readonly code: string | null;
  /** Which sessions besides the own ones may use it: `own` for the primary record, null when unknown. */
  readonly use: Use | 'own' | null;
  /** `usable`, `exhausted`, … of an operator subscription; null for a record. */
  readonly state: string | null;
  /** The newest reading as the list names it: whether it can be read says what the subscription needs (`Status`); its
   *  figures are the hub's (`summary.ts`). */
  readonly reading: Reading | null;
  /** Unix ms of the newest change of the record, null for an operator subscription. */
  readonly changedAt: number | null;
  /** What it needs before it can be measured again (`Status` says what to do), null when nothing. */
  readonly need: Need | null;
  /** The record holds its own mailbox: its login runs automatically, with the check for humans shown here. */
  readonly mailbox: boolean;
  /** A subscription of another owner (`source` `shared`): what only it carries; absent for every other row. */
  readonly shared?: SharedUse;
  /** An own record of the list the load is still opening (`listedRow`): no name, no use, no login yet; absent for
   *  every other row. */
  readonly opening?: true;
  /** This hub serves the record by its kind alone (`onelist.ts`), so its limits have no page; absent otherwise. */
  readonly byKind?: true;
  /** Why what it needs is not known (`Listed.needCode`): the row has no verdict, everything else of it stands. */
  readonly needCode?: string;
  /** An older hub listed it (`ownList`), whose figures may come late: the row stands without them; absent otherwise. */
  readonly late?: true;
}

const time = (value: unknown): number | null => {
  const parsed = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? parsed : null;
};

function quotaWindow(value: unknown): QuotaWindow | null {
  if (!isRecord(value) || typeof value.window !== 'string' || !WINDOW_RE.test(value.window)) return null;
  const used = value.used_percent;
  if (typeof used !== 'number' || !Number.isFinite(used) || used < 0) return null;
  const resetsAt = time(value.resets_at);
  if (value.resets_at !== null && resetsAt === null) return null;
  return { window: value.window, usedPercent: used, resetsAt };
}

/** The reading of a listed record, or null when there is none or it is malformed. */
export function reading(value: unknown): Reading | null {
  const fetchedAt = isRecord(value) ? time(value.fetched_at) : null;
  if (!isRecord(value) || fetchedAt === null || !Array.isArray(value.windows)) return null;
  return {
    fetchedAt,
    deviceId: typeof value.device_id === 'string' ? value.device_id : null,
    unreadable: value.unreadable === true,
    windows: orderedWindows(value.windows.map(quotaWindow).filter((window) => window !== null)),
  };
}

/** A week per model whose model names Fable (`weekly:Fable`, `weekly:claude-fable-5-2`, …; as `is_fable` of the hub). */
export const isFable = (window: string): boolean =>
  window.startsWith('weekly:') && window.slice('weekly:'.length).toLowerCase().includes('fable');

/** The hub's `need` of a listed record, null when there is none or it is malformed. */
export function need(value: unknown): Need | null {
  if (!isRecord(value) || typeof value.cause !== 'string' || !NEED_CAUSES.includes(value.cause)) return null;
  const blocker = value.blocker === null ? null : typeof value.blocker === 'string' ? value.blocker : undefined;
  const since = time(value.since);
  if (blocker === undefined || (blocker !== null && !NEED_BLOCKERS.includes(blocker)) || since === null) return null;
  return { cause: value.cause, blocker, since };
}

/** An item of `GET /v1/me/subscriptions`. */
export interface Listed {
  readonly id: string;
  /** The provider family as the hub names it (SUB-PROVIDER); an older hub names none and lists the first one's. */
  readonly provider: string;
  readonly primary: boolean;
  readonly reading: Reading | null;
  readonly updatedAt: number | null;
  /** The hub's `need`, null without one (nothing needed, an older hub). */
  readonly need: Need | null;
  /** Why the need is not known, `NEED_LOADING` until it is read (`ownNeeds`; an older hub alone); absent otherwise. */
  readonly needCode?: string;
  readonly byKind?: true;
  readonly late?: true;
}

type Marks = 'byKind' | 'needCode' | 'late';

/** The marks of a record an older hub lists (`SubscriptionRow.late`) or serves by its kind alone (`byKind`, `needCode`). */
const served = (item: Pick<Listed, Marks>): Pick<SubscriptionRow, Marks> => ({
  ...(item.late === true && { late: true as const }),
  ...(item.byKind === true && { byKind: true as const }),
  ...(item.needCode !== undefined && { needCode: item.needCode }),
});

/** The checked items of the list (a malformed answer is `unavailable`, a malformed item and a repeated ID are left
 *  out: nothing is listed twice). */
export function listedItems(body: unknown): Listed[] {
  if (!isRecord(body) || !Array.isArray(body.subscriptions)) throw new HubError('unavailable', 200);
  const seen = new Set<string>();
  return body.subscriptions.flatMap((item): Listed[] =>
    isRecord(item) &&
    typeof item.id === 'string' &&
    typeof item.primary === 'boolean' &&
    !seen.has(item.id) &&
    seen.add(item.id)
      ? [
          {
            id: item.id,
            provider: typeof item.provider === 'string' ? item.provider : 'claude',
            primary: item.primary,
            reading: reading(item.reading),
            updatedAt: time(item.updated_at),
            need: need(item.need),
            ...(typeof item.need_code === 'string' && { needCode: item.need_code }),
            ...(item.by_kind === true && { byKind: true as const }),
            ...(body.older === true && { late: true as const }),
          },
        ]
      : [],
  );
}

const text = (value: unknown, most: number): string | null =>
  typeof value === 'string' && value.length > 0 && value.length <= most ? value : null;

function parseUse(value: unknown): Use | null {
  if (!isRecord(value) || typeof value.pool !== 'boolean' || !Array.isArray(value.orgs)) return null;
  return { pool: value.pool, orgs: value.orgs.filter((org): org is string => typeof org === 'string') };
}

/** The owner of a shared row as the hub names it (`owner_id`, ADR-754): a user ID beside an organization, null for
 *  none (the pool, an older hub); undefined for a malformed one (an owner that is no text, or one without an
 *  organization), which leaves the item out. */
function sharedOwner(value: unknown, use: Use): string | null | undefined {
  if (value === undefined || value === null) return null;
  return typeof value === 'string' && use.orgs.length > 0 ? value : undefined;
}

/**
 * The rows of `shared` of `GET /v1/me/subscriptions` (ADR-703): every subscription of another owner the user's
 * sessions may use – the operator's pool, an organization's share. No name: each row carries the hub's `address`
 * (`shared.hub`, sealed for one of the reader's organizations or the reason there is none; ADR-1892 section 6c) and is
 * titled by that address once the load opened it (`shared.address`), else by the sentence of its reason with its ID;
 * the owner of one shared with an organization is named by its member name of that organization (`shared.owner`,
 * ADR-754); their use is `via` (the hub counts them in "DFX Workspace", never
 * "view only"); the reading (without its device) as for an own record – their figures are the hub's (`summary.ts`) –;
 * the hub lists every one, never cut (ADR-788 section 2 l; the page windows them). The hub's `mine` and `tasks` are not
 * read: the user's own use and tasks are on "Who used how much" (rule E-61). An older hub sends none (and its
 * `shared_truncated` is not read); a malformed item and a repeated ID are left out.
 */
export function sharedRows(body: unknown): SubscriptionRow[] {
  if (!isRecord(body) || !Array.isArray(body.shared)) return [];
  const seen = new Set<string>();
  return body.shared.flatMap((item): SubscriptionRow[] => {
    const use = isRecord(item) ? parseUse(item.via) : null;
    if (!isRecord(item) || typeof item.id !== 'string' || seen.has(item.id) || use === null) return [];
    const owner = sharedOwner(item.owner_id, use);
    if (owner === undefined) return [];
    seen.add(item.id);
    const hub = hubAddress(item.address);
    return [
      {
        key: item.id,
        ...(body.older === true && { late: true as const }),
        // the provider family as the hub names it (ADR-1882 amendment of 2026-12-25). A hub before it names none: the
        // row then counts as the first program's, although a hub of 2026-12-23 to 25 listed records of the second one
        // here; the pages show the provider the hub's summary names for the entry, not this one
        provider: typeof item.provider === 'string' ? item.provider : 'claude',
        source: 'shared',
        primary: false,
        name: null,
        note: null,
        email: null,
        status: 'measured',
        code: null,
        use,
        state: null,
        reading: reading(item.reading),
        changedAt: null,
        need: null,
        mailbox: false,
        shared: {
          owner,
          hub,
          // a reason the hub names is known at once; a sealed one is opened by the load
          address:
            hub !== null && 'missing' in hub
              ? { status: 'missing', reason: hub.missing }
              : { status: 'missing', reason: hub === null ? 'unloaded' : 'loading' },
        },
      },
    ];
  });
}

/** The shared rows with their addresses opened with the member keys the browser holds now (`openAddressOf`). */
export async function openSharedAddresses(
  state: StoreState,
  rows: readonly SubscriptionRow[],
): Promise<SubscriptionRow[]> {
  return Promise.all(
    rows.map(async (row) =>
      row.shared === undefined || row.shared.hub === null || 'missing' in row.shared.hub
        ? row
        : { ...row, shared: { ...row.shared, address: await openAddressOf(state, row.key, row.shared.hub) } },
    ),
  );
}

/**
 * The owner's writes after a load opened its records (`core/subscriptions/addresses.ts`): the addresses of `rows` (the
 * opened own records of both providers, by the address each names) for every organization `own_addresses` of `list`
 * names due or where the stored one is another; each request only while `live()`. Each write names the version in the
 * verified header of the record the load opened and its signature (`opened`, filled by `openSubscriptions`), never the
 * `version` of `own_addresses`: the list and the records are read apart. `opened` names only a record whose body passes
 * its contract (`isBodyOf`): a verified record that names no address (`email` null) ends its stored ones; a record that
 * did not open, or whose body the lenient display reads but the contract refuses, is written nothing (`unreadable`).
 * Returns the outcome of every record with work (`AddressOutcome`); `stale` when the hub refused a version a login
 * replaced since the load: the page loads again.
 */
export async function syncOwnAddresses(
  context: RequestsContext,
  list: SubscriptionList,
  rows: readonly SubscriptionRow[],
  opened: ReadonlyMap<string, OpenedRecord>,
  live: () => boolean,
): Promise<AddressOutcome[]> {
  // an address of a record the list does not name (its provider switched off) is nobody's to write now
  const listed = new Set(list.listed.map((item) => item.id));
  const entries = addressEntries(isRecord(list.body) ? list.body.own_addresses : undefined).filter((entry) =>
    listed.has(entry.id),
  );
  if (entries.length === 0) return [];
  const writable = new Map<string, OpenedAddress>();
  for (const row of rows) {
    // a verified, opened own record whose body passes its contract: its version, its signature and its address, or
    // null when it names none (`shownEmail` checks it opened); any other row is never written
    const found = opened.get(row.key);
    if (found === undefined) continue;
    if (row.source === 'record' && row.code === null && row.status !== 'unverifiable' && !opening(row))
      writable.set(row.key, { ...found, email: shownEmail(row) });
  }
  const { writes, outcomes } = await addressWrites(context.store.getState(), entries, writable);
  return joinOutcomes(outcomes, await writeAddresses(context, writes, live));
}

/** The organization a shared row is listed under (ADR-754): the first of the organizations its use names (by ID), null
 *  when only the operator's pool makes it usable – the rule of the agent tool (`shared_org` of
 *  `agent_platform/subscriptions.py`), so page and tool order alike. */
export function sharedOrg(row: SubscriptionRow): string | null {
  const orgs = row.use === null || row.use === 'own' ? [] : [...row.use.orgs].sort();
  return orgs[0] ?? null;
}

/** What the opened body says: name, note, address, token or none, use (lenient: a field it cannot read is null). */
export interface Opened {
  readonly name: string | null;
  readonly note: string | null;
  readonly email: string | null;
  readonly token: boolean;
  readonly use: Use | null;
  /** The record holds its own mailbox (KOR-73). */
  readonly mailbox: boolean;
}

export function openedBody(body: unknown, provider: Program = 'claude'): Opened {
  if (!isRecord(body)) throw new RequestError('params_invalid');
  return {
    name: text(body.name, 64),
    note: text(body.note, 500),
    email: provider === 'openai' ? programEmail(body) : text(body.email, 254),
    token: typeof body.token === 'string' && body.token.length > 0,
    use: parseUse(body.use),
    mailbox: isRecord(body.mailbox),
  };
}

/** Verifies and opens an own subscription record of either provider (module comment), with the version of its verified
 *  header and its signature (`OpenedRecord`); `contract` whether its body passes the contract of its kind (`isBodyOf`):
 *  only such a body may end its stored addresses. `RequestError`/`CryptoError` with the
 *  code. */
export async function openSubscription(
  context: RequestsContext,
  id: string,
  answer: unknown,
  keys: readonly OwnKey[],
): Promise<Opened & OpenedRecord & { readonly contract: boolean }> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  const record = isRecord(answer) ? answer.record : null;
  const header = isRecord(record) && isRecord(record.header) ? (record.header as Fields) : {};
  const provider = providerOfKind(header.kind);
  if (header.id !== id || header.owner !== userId || provider === null) throw new RequestError('header_invalid');
  const sigKey = authorKey(context.store, userId, identity, header.author);
  if (sigKey === null) throw new RequestError('author_not_writer');
  const checked = await verifyCredential(record, sigKey);
  const key = keys.find((found) => found.epoch === checked.epoch);
  if (key === undefined) throw new RequestError('epoch_stale');
  const body = parseJson(await openCredential(key.key, record, sigKey));
  const opened = openedBody(body, provider);
  return {
    ...opened,
    version: checked.version as number,
    sig: recordSig(record),
    contract: isBodyOf(provider, body),
  };
}

function recordRow(item: Listed, opened: Opened | null, code: string | null): SubscriptionRow {
  // a record that does not open here shows "not verifiable" and nothing else (ADR-082 section 9.14): no use, no login
  // asked for – the hub's state and need come from plaintext no one signed for this owner. Its figures and whether it
  // counts are the hub's (`summary.ts`), from the database alone.
  if (opened === null) {
    return {
      key: item.id,
      provider: item.provider,
      source: 'record',
      primary: item.primary,
      name: null,
      note: null,
      email: null,
      status: 'unverifiable',
      code,
      use: null,
      state: null,
      reading: item.reading,
      changedAt: item.updatedAt,
      need: null,
      mailbox: false,
      ...served(item),
    };
  }
  // never "not readable" (2026-12-01): what is needed - the hub's `need`, also for an unreadable reading (owner rule
  // 2026-12-10: the browser infers no state) -, else whether it is logged in
  const found = item.need;
  // - and no verdict, never "logged in", while an older hub's word on it is not read
  const fine: Status = item.needCode === undefined ? 'logged_in' : 'measured';
  const status: Status = found !== null ? needStatus(found) : opened.token ? fine : 'not_logged_in';
  return {
    key: item.id,
    provider: item.provider,
    source: 'record',
    primary: item.primary,
    name: opened.name,
    note: opened.note,
    email: opened.email,
    status,
    code,
    use: item.primary ? 'own' : (opened.use ?? { pool: false, orgs: [] }),
    state: null,
    reading: item.reading,
    changedAt: item.updatedAt,
    need: found,
    mailbox: opened.mailbox,
    ...served(item),
  };
}

/** A record the browser could not load now - the hub refused or did not answer, the own keys could not be read, or an
 *  author the logs do not know while a log is missing: no verdict on the record, so it is not "not verifiable" (only a
 *  record that does not verify is, ADR-082 section 9.14), and its reading and the hub's need stay; what the hub says
 *  about its use is no signed word of the owner, so the row names no use until it opens. Its figures are the hub's as
 *  for every record: that the browser could not load it is a matter of the display only. */
function unloadedRow(item: Listed, code: string): SubscriptionRow {
  return {
    key: item.id,
    provider: item.provider,
    source: 'record',
    primary: item.primary,
    name: null,
    note: null,
    email: null,
    status: item.need !== null ? needStatus(item.need) : 'measured',
    code,
    use: item.primary ? 'own' : null,
    state: null,
    reading: item.reading,
    changedAt: item.updatedAt,
    need: item.need,
    mailbox: false,
    ...served(item),
  };
}

/** A record that does not open here (ADR-082 section 9.14): shown as "not verifiable" with its reason; never offered
 *  to a session (the runner refuses it before it caches it). Its count is the hub's. */
export const unverifiable = (row: SubscriptionRow): boolean => row.status === 'unverifiable';

/** A record the browser could not load now (`unloadedRow`): no verdict of the browser, no name or use shown. */
export const unloaded = (row: SubscriptionRow): boolean =>
  row.source === 'record' && row.status !== 'unverifiable' && row.code !== null;

/** The row of one token file (an operator subscription, KOR-50) from its entry of `GET /v1/orgs/{org}/quotas` as the
 *  summary names it (`summary.ts`): its label, its plan state and what it needs; its figures are the summary's. */
export function operatorRow(sub: OperatorSubscription): SubscriptionRow {
  return {
    key: `operator:${sub.label}`,
    provider: 'claude',
    source: 'operator',
    primary: false,
    name: sub.label,
    note: null,
    email: null,
    // a token file that cannot be read is replaced by the operator: a login, never "not readable"
    status: sub.readable ? 'measured' : 'login_needed',
    code: null,
    use: { pool: true, orgs: [] },
    state: sub.state,
    reading:
      sub.fetchedAt === null
        ? null
        : {
            fetchedAt: sub.fetchedAt,
            deviceId: null,
            unreadable: !sub.readable,
            windows:
              sub.usedPercent === null
                ? []
                : [{ window: FULLEST, usedPercent: sub.usedPercent, resetsAt: sub.resetsAt }],
          },
    changedAt: null,
    need:
      sub.readable || sub.fetchedAt === null ? null : { cause: 'unreadable', blocker: 'manual', since: sub.fetchedAt },
    mailbox: false,
  };
}

export type LoadContext = RequestsContext & { readonly refreshLog: (org: string) => Promise<boolean> };

/** What "alphabetical" sorts a subscription by: a token file its label, a record its own sealed name; a record that
 *  does not verify, that the browser could not load or without a name its key (`_sort_name` of the tool). */
const sortName = (row: SubscriptionRow): string =>
  (row.source === 'record' && (unverifiable(row) || unloaded(row)) ? null : row.name) ?? row.key;

/** Unicode code point order, as Python compares strings (never the locale's, and never UTF-16 code units, which put a
 *  character outside the BMP before U+E000-U+FFFF): the page and the tool, `agent_platform/subsummary.py`, sort alike. */
function compare(a: string, b: string): number {
  const left = Array.from(a, (char) => char.codePointAt(0)!);
  const right = Array.from(b, (char) => char.codePointAt(0)!);
  for (let index = 0; index < Math.min(left.length, right.length); index += 1) {
    if (left[index] !== right[index]) return left[index]! - right[index]!;
  }
  return left.length - right.length;
}

/** The one alphabetical order of page and tool (the default of "Sort by", 2026-12-04, and the order within one rank
 *  of the hub's orders): the own subscription first, then by the name in lower case (`sortName`), then by key. The
 *  names are sealed: only the client can sort by them. */
export const byName = (a: SubscriptionRow, b: SubscriptionRow): number =>
  Number(b.primary) - Number(a.primary) ||
  compare(sortName(a).toLowerCase(), sortName(b).toLowerCase()) ||
  compare(a.key, b.key);

/** The organizations whose token files the hub shows the user: none without the platform role `operator`, else those
 *  of the user's organizations the verified platform log grants the operator's subscriptions. Only then can the hub use
 *  the keys of the names (`summary.ts`: a token file named like a record is that record). */
export function operatorOrgs(context: RequestsContext): string[] {
  const { userId, profile } = context.store.getState().me;
  const platform = context.store.getState().orgs.platform?.state ?? null;
  if (platform === null || !isPlatformOperator(platform, userId)) return [];
  return meOrgs(profile)
    .map((org) => org.org_id)
    .filter((org) => platform.operatorSubscribed(org));
}

/** The record `item` as the hub answers it now (owner rule 2026-12-10: "Das Frontend zeigt an, was in der Datenbank
 *  steht."): read at every load, never an answer kept from an earlier one; `not_found` and every refusal are thrown. */
const recordAnswer = (context: RequestsContext, item: Listed): Promise<unknown> =>
  readById(context, item.id, item.provider === 'openai');

/** The most records read from the hub at once by one load (the rest wait for a free place): a load of many records
 *  does not crowd out the other reads of the page. */
export const RECORD_READS = 6;

/** `work` for every item, at most `limit` at once, the results in the order of `items`. */
export async function inTurn<T, R>(items: readonly T[], limit: number, work: (item: T) => Promise<R>): Promise<R[]> {
  const results: R[] = new Array<R>(items.length);
  let next = 0;
  const lane = async (): Promise<void> => {
    while (next < items.length) {
      const index = next;
      next += 1;
      results[index] = await work(items[index]!);
    }
  };
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, lane));
  return results;
}

/** The list of the user's subscriptions as the hub answers it now (`GET /v1/me/subscriptions`): the own records and
 *  the subscriptions of other owners. */
export interface SubscriptionList {
  readonly listed: readonly Listed[];
  readonly body: unknown;
}

/** Whether an older hub answered `list` (`ownList`): its figures may take up to a minute. */
export const figuresLate = (list: SubscriptionList): boolean => isRecord(list.body) && list.body.older === true;

/** Reads the one list of both providers (`ownList`, one request): everything the hub names of the subscriptions, before
 *  a record is opened. */
export async function listSubscriptions(context: RequestsContext): Promise<SubscriptionList> {
  const body = await ownList(context);
  return { listed: listedItems(body), body };
}

/** A record of the list while its load is still opening it (`openSubscriptions`): what the hub names of it - its
 *  reading, its need, primary or not - and nothing only the owner can read (no name, no use, `opening`). It is no
 *  verdict on the record and no answer of an earlier load: the next rows of the same load replace it. */
function listedRow(item: Listed): SubscriptionRow {
  return {
    key: item.id,
    provider: item.provider,
    source: 'record',
    primary: item.primary,
    name: null,
    note: null,
    email: null,
    status: item.need !== null ? needStatus(item.need) : 'measured',
    code: null,
    use: item.primary ? 'own' : null,
    state: null,
    reading: item.reading,
    changedAt: item.updatedAt,
    need: item.need,
    mailbox: false,
    opening: true,
    ...served(item),
  };
}

/** A row whose record the load is still opening (`listedRow`). */
export const opening = (row: SubscriptionRow): boolean => row.opening === true;

/** The address of its account a row shows: the one its own opened record names (`email`), the same through an expired
 *  or refused login (a renewal and its refusal keep the record's address). A record without one - a setup token, whose
 *  account the provider never names, or a login whose program reported none - shows nothing: no placeholder such as
 *  "e-mail unknown", which read as a lost account beside "login needed", and never an address taken from another
 *  record or account. A row still opening, one the browser could not load now, one that does not verify and a row of
 *  another owner show none either. */
export const shownEmail = (row: SubscriptionRow): string | null =>
  row.source === 'record' && row.code === null && row.status !== 'unverifiable' && !opening(row) ? row.email : null;

/** The rows the list names at once (`listedRow` for every own record, `sharedRows`), in the order of the loaded rows:
 *  what the page shows while the records are opened. */
export function listedRows(list: SubscriptionList): SubscriptionRow[] {
  return [...list.listed.map(listedRow).sort(byName), ...sharedRows(list.body)];
}

/** Opens the records of `list` (module comment): the logs of the user's organizations, the own keys and every record
 *  are read side by side (the records at most `RECORD_READS` at once), then each record is verified and opened.
 *  Every load reads each record and the logs it needs from the hub again: nothing of an earlier load is reused.
 *  `writable` receives, by ID, the version in the verified header and the signature of every record that opened and
 *  whose body passes its contract: the record the owner's writes of its addresses name (`syncOwnAddresses`). */
export async function openSubscriptions(
  context: LoadContext,
  list: SubscriptionList,
  writable?: Map<string, OpenedRecord>,
): Promise<SubscriptionRow[]> {
  const { listed, body } = list;
  const { userId, identity, profile } = context.store.getState().me;
  const own = meOrgs(profile).map((item) => item.org_id);
  const shared = sharedRows(body);
  // the page names the organization and the owner of a shared one from that organization's verified log and names
  // (ADR-754): its log is read like the logs of the own records' organizations (each once per load), and so is the log
  // of the organization a shared row's address is sealed for, whose member key opens it (`openSharedAddresses`)
  const sealedFor = (row: SubscriptionRow): string[] =>
    row.shared?.hub != null && 'sealed' in row.shared.hub ? [row.shared.hub.sealed.orgId] : [];
  const orgs = new Set([
    ...(listed.length > 0 ? own : []),
    ...shared.flatMap((row) => sharedOrg(row) ?? []),
    ...shared.flatMap(sealedFor),
  ]);
  // the devices that log a subscription in write its record: their keys come from the verified logs, read again with
  // the data (a log loaded earlier may name a device no longer entitled, or miss a new one); every log has its own
  // queue (`core/jobs`), so they are read side by side
  const logs = Promise.all([...orgs].map((org) => context.refreshLog(org).catch(() => false)));
  if (listed.length === 0) {
    await logs;
    return openSharedAddresses(context.store.getState(), shared);
  }
  // without the own keys (or a session) no record can be opened now: each keeps the hub's view, never nothing
  let keysLoaded = true;
  const keys: Promise<readonly OwnKey[]> =
    userId === null || identity === null
      ? Promise.resolve([])
      : listOwnKeys(context, userId, identity).then(
          (found) => found.opening,
          () => {
            keysLoaded = false;
            return [];
          },
        );
  // the records are read while the logs and the keys load; a record is verified once both are there
  const answers = inTurn(listed, RECORD_READS, (item) =>
    recordAnswer(context, item).then(
      (answer) => ({ answer, error: null }),
      (error: unknown) => ({ answer: null, error }),
    ),
  );
  const [read, opened] = await Promise.all([answers, keys, logs]);
  // an author the logs do not know is a verdict only when every log of the user's orgs is there and not blocked and
  // the platform log is where one of them needs it (the keys of a device that wrote a record come from them);
  // otherwise no verdict now
  const logsMissing = logsIncomplete(context.store.getState().orgs, own);
  const rows = await Promise.all(
    listed.map(async (item, index): Promise<SubscriptionRow | null> => {
      const { answer, error } = read[index]!;
      if (error !== null) {
        if (error instanceof HubError && error.code === 'not_found') return null;
        return unloadedRow(item, requestErrorCode(error));
      }
      try {
        const found = await openSubscription(context, item.id, answer, opened);
        if (found.contract) writable?.set(item.id, { version: found.version, sig: found.sig });
        return recordRow(item, found, null);
      } catch (failure) {
        const code = requestErrorCode(failure);
        // the record itself does not verify - unless only the session, the own keys or the logs were missing
        const missing =
          code === 'unauthorized' ||
          (code === 'epoch_stale' && !keysLoaded) ||
          (code === 'author_not_writer' && logsMissing);
        return missing ? unloadedRow(item, code) : recordRow(item, null, code);
      }
    }),
  );
  // the addresses of the shared rows open with the member keys the logs of this load brought (`openSharedAddresses`)
  return [
    ...rows.filter((row) => row !== null).sort(byName),
    ...(await openSharedAddresses(context.store.getState(), shared)),
  ];
}

/** What the logins of `list` need that an older hub names in its figures alone (`needIn`), by ID: the need, or the code
 *  when it could not be read; empty from every other hub. Asked for only while `live`. */
export async function ownNeeds(
  context: RequestsContext,
  list: SubscriptionList,
  live: () => boolean,
): Promise<ReadonlyMap<string, Need | string | null>> {
  const waiting = list.listed.filter((item) => item.needCode === NEED_LOADING);
  const found = waiting.map(async ({ id }) => {
    const answer = await needIn(context, id, live);
    return [id, 'need_code' in answer ? answer.need_code : need(answer.need)] as const;
  });
  return new Map(await Promise.all(found));
}

/** `rows` with what `ownNeeds` found: only a row that waits for its need changes. */
export const withNeeds = (
  rows: readonly SubscriptionRow[],
  needs: ReadonlyMap<string, Need | string | null>,
): SubscriptionRow[] => rows.map((row) => settled(row, needs.get(row.key)));

function settled(row: SubscriptionRow, found: Need | string | null | undefined): SubscriptionRow {
  if (row.needCode === undefined || found === undefined || unverifiable(row)) return row;
  const { needCode: _waited, ...rest } = row;
  const without = row.status === 'not_logged_in';
  if (typeof found === 'string')
    return { ...rest, status: without ? row.status : 'measured', need: null, needCode: found };
  if (found !== null) return { ...rest, status: needStatus(found), need: found };
  // a record that is not opened has no verdict of the browser either
  const fine: Status = row.code === null && !opening(row) ? 'logged_in' : 'measured';
  return { ...rest, status: without ? row.status : fine, need: null };
}

/** `rows` of a new load in which a login that waits for its need keeps the verdict `held` has on the same version of its
 *  record, so a page that reads again does not lose it for the time the figures take. */
export function keptNeeds(rows: readonly SubscriptionRow[], held: readonly SubscriptionRow[]): SubscriptionRow[] {
  const before = new Map(held.map((row) => [row.key, row]));
  return rows.map((row) => {
    const known = before.get(row.key);
    const waits = row.needCode === NEED_LOADING && row.status === 'measured' && row.code === null;
    if (!waits || known === undefined || known.code !== null || opening(known)) return row;
    return known.changedAt === row.changedAt ? { ...row, status: known.status, need: known.need } : row;
  });
}

/** Every own subscription record of the user (module comment), in the alphabetical order (`byName`), then those of
 *  other owners the user's sessions may use (`sharedRows`, ADR-703): the list, then its records opened
 *  (`openSubscriptions`). It waits for no need of an older hub's figures (`ownNeeds`): its callers name the
 *  subscriptions only. */
export async function loadSubscriptions(context: LoadContext): Promise<SubscriptionRow[]> {
  return openSubscriptions(context, await listSubscriptions(context));
}

/** The search parameter of the list `/subscriptions/all` that starts the login of one subscription at once. */
export const LOGIN_PARAM = 'login';

/** Whether an own subscription logs in on the page "Model access": the one of the own sessions, and every login of the
 *  second provider, whose device login stands there. */
export const onAccessPage = (row: Pick<SubscriptionRow, 'primary' | 'provider'>): boolean =>
  row.primary || row.provider === 'openai';

/** Where one click leads to log a subscription in (or to its check for humans): a further subscription's login on
 *  the list of the subscriptions (started at once), the own subscription's in its credentials on the page "Model access"
 *  (ADR-642), a token file's place in the list. */
export function loginPath(row: Pick<SubscriptionRow, 'key' | 'source' | 'primary' | 'provider'>): string {
  if (row.source === 'operator') return '/subscriptions/all';
  if (onAccessPage(row)) return '/subscriptions/access#settings-credentials';
  return `/subscriptions/all?${LOGIN_PARAM}=${encodeURIComponent(row.key)}`;
}

/** The search parameter of the page "Model access" that opens the own subscription's login at once ("Log in again"). */
export const RENEW_PARAM = 'renew';

/** The value of `RENEW_PARAM` that opens the own ChatGPT login; every other value opens the own Claude one. */
export const RENEW_OPENAI = 'openai';

/** Where one click starts a login (an action, a notification): `loginPath`, for the own subscription of either provider
 *  with `RENEW_PARAM`, so its login opens at once on "Model access" (its way to manage it stays `loginPath`). */
export function startLoginPath(row: Pick<SubscriptionRow, 'key' | 'source' | 'primary' | 'provider'>): string {
  const own = row.source === 'record' && row.primary;
  if (!own) return loginPath(row);
  const value = row.provider === 'openai' ? RENEW_OPENAI : '1';
  return `/subscriptions/access?${RENEW_PARAM}=${value}#settings-credentials`;
}

/** By what is left: `ok`, `warn` (30 % left or less, from 70 % used) or `low` (10 % left or less, from 90 % used). */
export const freeLevel = (freePercent: number): 'ok' | 'warn' | 'low' =>
  freePercent <= 10 ? 'low' : freePercent <= 30 ? 'warn' : 'ok';
/** The age of `at` in whole seconds, minutes, hours or days (a future time counts as 0 s). */
export function ageParts(at: number, now: number): { readonly unit: 's' | 'min' | 'h' | 'd'; readonly value: number } {
  const seconds = Math.max(0, Math.floor((now - at) / 1000));
  if (seconds < 60) return { unit: 's', value: seconds };
  if (seconds < 3600) return { unit: 'min', value: Math.floor(seconds / 60) };
  if (seconds < 86400) return { unit: 'h', value: Math.floor(seconds / 3600) };
  return { unit: 'd', value: Math.floor(seconds / 86400) };
}
