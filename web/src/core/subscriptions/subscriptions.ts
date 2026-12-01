// Every model subscription of the user at a glance (rule E-30, KOR-68, ADR-091; data of KOR-69, ADR-090; twin of
// `agent_platform/subscriptions.py` `subscriptions list`), measured centrally – nothing runs on the user's computer:
//
// - `GET /v1/me/subscriptions`: every `claude_subscription` record of the user with its newest reading (windows,
//   reading device, `unreadable`). Each record is fetched (`GET /v1/subscriptions/{id}`) and opened here like every own
//   record (owner, ID and kind of the header, author the user, the user's active agent or a device the verified logs
//   entitle to the user's `CK`, signature, `CK` of the record's epoch) for what only the owner may read: name, note,
//   address, whether it holds a token ("not logged in" without one) and its use. A record that does not open still
//   shows its reading (`unverifiable` with the code). The primary record carries the latest limit the runner observed
//   on the own subscription (`own.limited` of `GET /v1/orgs/{org}/quotas`, from the first organization that answers):
//   it is `exhausted` with that limit's release, also when its windows still show room.
// - For the holder of the platform role `operator` only: the operator subscriptions that platform devices still read
//   from token files (KOR-50, ADR-081 section 6), from `GET /v1/orgs/{org}/quotas` of the organizations the verified
//   platform log grants them, once per label (the newest read wins); an organization whose answer fails is left out.
//   A token file named like an own record (ignoring case) is that subscription: only the record's row is listed, with
//   the file's reading when the record has none and the file's lock and release when the file is `exhausted`.
//   The hub gives only their fullest window.
// - `providerGroups` groups the rows by provider (`PROVIDERS`; an unknown provider ID shows itself, so a further
//   provider needs no change here) and shows the total of all its accounts, never the fullest account (`totalWindows`,
//   ADR-091 section 3): each window (5 hours, week, week per model, fullest) counts the accounts that measured it – the
//   used share is their mean, every account weighted equally (an account without that window does not count), the
//   reset the next one of them. The headline is the total of the week (else the fullest total window); the details are
//   the total windows, then every account with its own bar. "sort by used" orders the providers by that headline.
// - `availabilityOf` says per account whether it is usable now: a used-up active window of the whole subscription (5
//   hours, week; not a week per model, as in the runner and the hub) locks the account until it resets, the bar is the
//   tightest active window, and an old reading that shows room is marked stale instead of free. An `exhausted` token
//   file or primary record is locked until the later of the hub's `until` and the reset of its used-up window, with or
//   without a reading; after it, its windows decide. A token file the runner does not use for another reason
//   (`blocked`, `deferred`, `ignored`) is held, whatever its last reading shows.
//
// Percentages are the used share as measured; the bars are coloured by what is left (from 70 % used amber = 30 %
// left, from 90 % red = 10 % left). Nothing missing is shown as 0 %. The page is the owner's own: nobody else reads it.
import { parseJson } from '../encoding/json';
import { openCredential, verifyCredential } from '../crypto/credential';
import type { Fields } from '../crypto/fields';
import { meOrgs } from '../account/session';
import { type Limited, loadOrgQuotas, type OrgQuotas } from '../credentials/orgQuotas';
import { listOwnKeys, type OwnKey } from '../credentials/records';
import { authorKey } from '../github/connection';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { type RequestsContext, RequestError, requestErrorCode } from '../requests/client';

export const KIND = 'claude_subscription';
export const OPERATOR_ROLE = 'operator';
const WINDOW_RE = /^(five_hour|seven_day|weekly:[A-Za-z0-9._-]{1,64})$/;
/** The window id of an operator subscription whose hub reading names only its fullest window (KOR-50). */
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

export type Status = 'logged_in' | 'not_logged_in' | 'not_readable' | 'unverifiable' | 'measured';

export interface Use {
  readonly pool: boolean;
  readonly orgs: readonly string[];
}

export interface SubscriptionRow {
  /** The record ID, or `operator:<label>` for an operator subscription of a token file. */
  readonly key: string;
  readonly provider: string;
  readonly source: 'record' | 'operator';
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
  /** `usable`, `exhausted`, … of an operator subscription; for a record null, or `exhausted` taken from the runner's
   *  limit of the own subscription (the primary record; the hub keeps that limit after its release, so only
   *  `availabilityOf` with the release tells whether it still locks) or from a token file of the same name. */
  readonly state: string | null;
  readonly reading: Reading | null;
  /** Unix ms of the end of the latest observed limit of an operator subscription (the hub's `until`), null when the
   *  hub names none; for a record null unless that limit of the own subscription or an exhausted token file of the
   *  same name passes its release. */
  readonly release: number | null;
  /** Unix ms of the newest change of the record, null for an operator subscription. */
  readonly changedAt: number | null;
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

const windowRank = (window: string): number => (window === 'five_hour' ? 0 : window === 'seven_day' ? 1 : 2);

/** Windows in the order 5 hours, week, week per model (by model). */
export function ordered<T extends QuotaWindow>(windows: readonly T[]): T[] {
  return [...windows].sort(
    (a, b) => windowRank(a.window) - windowRank(b.window) || Number(a.window > b.window) - Number(a.window < b.window),
  );
}

/** The reading of a listed record, or null when there is none or it is malformed. */
export function reading(value: unknown): Reading | null {
  const fetchedAt = isRecord(value) ? time(value.fetched_at) : null;
  if (!isRecord(value) || fetchedAt === null || !Array.isArray(value.windows)) return null;
  return {
    fetchedAt,
    deviceId: typeof value.device_id === 'string' ? value.device_id : null,
    unreadable: value.unreadable === true,
    windows: ordered(value.windows.map(quotaWindow).filter((window) => window !== null)),
  };
}

/** An item of `GET /v1/me/subscriptions`. */
export interface Listed {
  readonly id: string;
  readonly primary: boolean;
  readonly reading: Reading | null;
  readonly updatedAt: number | null;
}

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
      ? [{ id: item.id, primary: item.primary, reading: reading(item.reading), updatedAt: time(item.updated_at) }]
      : [],
  );
}

const text = (value: unknown, most: number): string | null =>
  typeof value === 'string' && value.length > 0 && value.length <= most ? value : null;

function parseUse(value: unknown): Use | null {
  if (!isRecord(value) || typeof value.pool !== 'boolean' || !Array.isArray(value.orgs)) return null;
  return { pool: value.pool, orgs: value.orgs.filter((org): org is string => typeof org === 'string') };
}

/** What the opened body says: name, note, address, token or none, use (lenient: a field it cannot read is null). */
export interface Opened {
  readonly name: string | null;
  readonly note: string | null;
  readonly email: string | null;
  readonly token: boolean;
  readonly use: Use | null;
}

export function openedBody(body: unknown): Opened {
  if (!isRecord(body)) throw new RequestError('params_invalid');
  return {
    name: text(body.name, 64),
    note: text(body.note, 500),
    email: text(body.email, 254),
    token: typeof body.token === 'string' && body.token.length > 0,
    use: parseUse(body.use),
  };
}

/** Verifies and opens an own subscription record (module comment); `RequestError`/`CryptoError` with the code. */
export async function openSubscription(
  context: RequestsContext,
  id: string,
  answer: unknown,
  keys: readonly OwnKey[],
): Promise<Opened> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  const record = isRecord(answer) ? answer.record : null;
  const header = isRecord(record) && isRecord(record.header) ? (record.header as Fields) : {};
  if (header.id !== id || header.owner !== userId || header.kind !== KIND) throw new RequestError('header_invalid');
  const sigKey = authorKey(context.store, userId, identity, header.author);
  if (sigKey === null) throw new RequestError('author_not_writer');
  const checked = await verifyCredential(record, sigKey);
  const key = keys.find((found) => found.epoch === checked.epoch);
  if (key === undefined) throw new RequestError('epoch_stale');
  return openedBody(parseJson(await openCredential(key.key, record, sigKey)));
}

function recordRow(item: Listed, opened: Opened | null, code: string | null): SubscriptionRow {
  const status: Status =
    opened === null
      ? 'unverifiable'
      : !opened.token
        ? 'not_logged_in'
        : item.reading?.unreadable === true
          ? 'not_readable'
          : 'logged_in';
  return {
    key: item.id,
    provider: 'claude',
    source: 'record',
    primary: item.primary,
    name: opened?.name ?? null,
    note: opened?.note ?? null,
    email: opened?.email ?? null,
    status,
    code,
    use: item.primary ? 'own' : (opened?.use ?? (opened === null ? null : { pool: false, orgs: [] })),
    state: null,
    reading: item.reading,
    release: null,
    changedAt: item.updatedAt,
  };
}

/** `GET /v1/orgs/{org}/quotas` of one load, read at most once per organization; null when it cannot be read (refused,
 *  an older hub, a malformed answer). */
type QuotasOf = (org: string) => Promise<OrgQuotas | null>;

function quotasOnce(context: RequestsContext): QuotasOf {
  const read = new Map<string, Promise<OrgQuotas | null>>();
  return (org) => {
    let answer = read.get(org);
    if (answer === undefined) {
      answer = loadOrgQuotas(context, org).catch(() => null);
      read.set(org, answer);
    }
    return answer;
  };
}

/** The latest observed limit of the user's own subscription (`own.limited`, the same in every organization of the
 *  user): from the first organization whose quotas can be read, null without one or without a limit. */
async function ownLimit(context: RequestsContext, quotasOf: QuotasOf): Promise<Limited | null> {
  for (const org of meOrgs(context.store.getState().me.profile).map((item) => item.org_id)) {
    const answer = await quotasOf(org);
    if (answer !== null) return answer.own.limited;
  }
  return null;
}

/** The operator subscriptions of the token files, once per label (newest read), for the holder of the role. */
async function operatorRows(context: RequestsContext, quotasOf: QuotasOf): Promise<SubscriptionRow[]> {
  const { userId, profile } = context.store.getState().me;
  const platform = context.store.getState().orgs.platform?.state ?? null;
  if (userId === null || platform === null || !platform.hasRole(userId, OPERATOR_ROLE)) return [];
  const granted = meOrgs(profile)
    .map((org) => org.org_id)
    .filter((org) => platform.operatorSubscribed(org));
  const newest = new Map<string, SubscriptionRow>();
  for (const org of granted) {
    // an organization whose quotas cannot be read is left out: it never hides the user's own subscriptions or those
    // of the other organizations
    const answer = await quotasOf(org);
    for (const sub of answer?.operator.subscriptions ?? []) {
      const known = newest.get(sub.label);
      if (known !== undefined && (known.reading?.fetchedAt ?? -1) >= (sub.fetchedAt ?? -1)) continue;
      newest.set(sub.label, {
        key: `operator:${sub.label}`,
        provider: 'claude',
        source: 'operator',
        primary: false,
        name: sub.label,
        note: null,
        email: null,
        status: sub.readable ? 'measured' : 'not_readable',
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
        release: sub.until,
        changedAt: null,
      });
    }
  }
  return [...newest.values()].sort((a, b) => Number(a.key > b.key) - Number(a.key < b.key));
}

export type LoadContext = RequestsContext & { readonly refreshLog: (org: string) => Promise<boolean> };

/** Every subscription of the user (module comment): the records first (primary, then by name), then the operator's. */
export async function loadSubscriptions(context: LoadContext): Promise<SubscriptionRow[]> {
  const listed = listedItems(await context.client.request('GET', '/v1/me/subscriptions'));
  const { userId, identity, profile } = context.store.getState().me;
  const rows: SubscriptionRow[] = [];
  if (listed.length > 0) {
    // the devices that log a subscription in write its record: their keys come from the verified logs
    for (const org of meOrgs(profile).map((item) => item.org_id))
      if (context.store.getState().orgs.byId[org]?.log == null) await context.refreshLog(org).catch(() => false);
    // without the own keys every record shows its reading as "cannot be opened" (epoch_stale), never nothing
    const keys =
      userId === null || identity === null
        ? []
        : await listOwnKeys(context, userId, identity).then(
            (found) => found.opening,
            () => [],
          );
    for (const item of listed) {
      try {
        const answer = await context.client.request('GET', `/v1/subscriptions/${encodeURIComponent(item.id)}`);
        rows.push(recordRow(item, await openSubscription(context, item.id, answer, keys), null));
      } catch (error) {
        if (error instanceof HubError && error.code === 'not_found') continue;
        rows.push(recordRow(item, null, requestErrorCode(error)));
      }
    }
  }
  rows.sort(
    (a, b) =>
      Number(b.primary) - Number(a.primary) ||
      (a.name ?? a.key).localeCompare(b.name ?? b.key) ||
      a.key.localeCompare(b.key),
  );
  const quotasOf = quotasOnce(context);
  // the runner also locks the own subscription after refused requests while its windows still show room
  // (`exhaustion.py`, `limits.PROBE_S`) and reports it as `own.limited`: the primary record carries that lock like an
  // exhausted token file, until its release (a limit without one locks until a newer limit names it, as at the hub)
  const primary = rows.findIndex((row) => row.primary);
  if (primary >= 0) {
    const limit = await ownLimit(context, quotasOf);
    if (limit !== null) rows[primary] = { ...rows[primary]!, state: 'exhausted', release: limit.until };
  }
  // a token file whose name equals the name of an own record (ignoring case) is that subscription: the record's row
  // stays, with the file's reading when it has none of its own and the file's lock when the file is `exhausted` (the
  // runner's lock may come from a refused request below 100 %), and the file is not listed again (nothing twice)
  const byName = new Map(rows.flatMap((row) => (row.name === null ? [] : [[row.name.toLowerCase(), row] as const])));
  const files: SubscriptionRow[] = [];
  for (const file of await operatorRows(context, quotasOf)) {
    const record = byName.get(file.key.slice('operator:'.length).toLowerCase());
    if (record === undefined) {
      files.push(file);
      continue;
    }
    const locked = file.state === 'exhausted';
    rows[rows.indexOf(record)] = {
      ...record,
      reading: record.reading ?? file.reading,
      state: locked ? file.state : record.state,
      release: locked ? file.release : record.release,
    };
  }
  return [...rows, ...files];
}

// --- providers ---

/** The headline of a list of windows: the week, else the fullest window. */
function headlineIn<T extends QuotaWindow>(windows: readonly T[]): T | null {
  return (
    windows.find((window) => window.window === 'seven_day') ??
    [...windows].sort((a, b) => b.usedPercent - a.usedPercent)[0] ??
    null
  );
}

/** From this used share on, a window is used up: the subscription is locked until the window resets. */
export const LIMIT_PERCENT = 100;
/** The windows of the whole subscription (the hub's `WHOLE`, `limits.py` `full_until`; `FULLEST` is the fullest of
 *  them): only these lock it. A used-up week per model does not, Claude Code changes the model itself. */
const WHOLE: readonly string[] = ['five_hour', 'seven_day', FULLEST];
/** Whether a window locks its subscription: a window of the whole subscription that is used up. */
export const locks = (window: QuotaWindow): boolean =>
  WHOLE.includes(window.window) && window.usedPercent >= LIMIT_PERCENT;
/** Older than this, a reading no longer tells what is free now. */
export const STALE_MS = 60 * 60 * 1000;

/** What one subscription offers now (`availabilityOf`). `state` – `limited`: an active window of the whole
 *  subscription is used up (`locks`), or the subscription is `exhausted` (`SubscriptionRow.state`); `held`: the runner
 *  does not use the operator subscription for another reason, its `reason` is the runner's state (`blocked`,
 *  `deferred`, `ignored` or a state of a newer hub); `stale`: nothing locks or holds it, but the reading is older than
 *  `STALE_MS` or every window of it has reset since; `usable` otherwise. `window` – `limited`: the used-up window that
 *  releases last, for an `exhausted` subscription without one the active window with the highest used share; else the
 *  active window with the highest used share (a week per model too); null when no window of the reading is still
 *  active. `release` (`limited` only) – Unix ms when the subscription frees up, null when unknown: for an `exhausted`
 *  subscription the later of the end of the latest observed limit the hub sends (the lock may come from a refused
 *  request, not from a window) and the reset of the used-up window, else the reset of the used-up window. */
export type Availability =
  | { readonly state: 'usable'; readonly window: QuotaWindow }
  | { readonly state: 'stale'; readonly window: QuotaWindow | null }
  | { readonly state: 'held'; readonly reason: string; readonly window: QuotaWindow | null }
  | { readonly state: 'limited'; readonly window: QuotaWindow | null; readonly release: number | null };

const releasesLater = (a: QuotaWindow, b: QuotaWindow): boolean => (a.resetsAt ?? Infinity) > (b.resetsAt ?? Infinity);

/** Whether and how much of a subscription is usable now, from every window of its reading that is still active (its
 *  reset lies ahead or is unknown; a window that has reset since the reading no longer binds). The 5-hour window and
 *  the week both count: whichever is used up locks the subscription (`locks`; a used-up week per model does not). The
 *  bar is the tightest of all active windows, the week per model included – never the week alone. A used share only
 *  grows until its window resets, so a used-up window stays `limited` however old the reading is; a reading that shows
 *  room is `stale` once it is older than `STALE_MS`. An `exhausted` subscription (a token file, or a record that
 *  carries the runner's limit) is `limited` until the release the hub sends, even without a reading or a window; once
 *  that release has passed, its windows decide like any other's. An operator subscription in any other state than
 *  `usable` and `exhausted` is `held`, whatever its last reading shows (the runner keeps sending it), even without a
 *  reading or a window. Null otherwise without a reading or without any window in it. */
export function availabilityOf(row: SubscriptionRow, now: number): Availability | null {
  // the hub passes on the runner's last report unchanged: a passed release no longer locks, the windows decide
  const exhausted = row.state === 'exhausted' && (row.release === null || row.release > now);
  // refused (`blocked`), deferred after a 429 (`deferred`), a token gone or malformed (`ignored`): not used, no release
  const held = row.state === null || row.state === 'usable' || row.state === 'exhausted' ? null : row.state;
  const read = row.reading;
  if (read === null) {
    if (exhausted) return { state: 'limited', window: null, release: row.release };
    return held === null ? null : { state: 'held', reason: held, window: null };
  }
  if (read.windows.length === 0 && !exhausted && held === null) return null;
  let tightest: QuotaWindow | null = null;
  let locking: QuotaWindow | null = null;
  for (const window of read.windows) {
    if (window.resetsAt !== null && window.resetsAt <= now) continue;
    if (tightest === null || window.usedPercent > tightest.usedPercent) tightest = window;
    if (locks(window) && (locking === null || releasesLater(window, locking))) locking = window;
  }
  if (exhausted) {
    // like the hub: the subscription frees up at the latest of its release and the reset of the used-up window
    const release =
      locking === null
        ? row.release
        : locking.resetsAt === null || row.release === null
          ? null
          : Math.max(row.release, locking.resetsAt);
    return { state: 'limited', window: locking ?? tightest, release };
  }
  // held before a used-up window: its reset does not free a file the runner refuses to use
  if (held !== null) return { state: 'held', reason: held, window: tightest };
  if (locking !== null) return { state: 'limited', window: locking, release: locking.resetsAt };
  if (tightest === null || now - read.fetchedAt > STALE_MS) return { state: 'stale', window: tightest };
  return { state: 'usable', window: tightest };
}

/** One window as the total of the accounts that measured it. */
export interface TotalWindow extends QuotaWindow {
  /** How many accounts measured this window (at least 1). */
  readonly accounts: number;
  /** Unix ms of the oldest reading among them. */
  readonly measuredAt: number;
}

/** Each window as the total of the accounts that measured it (module comment), ordered: the used share is their
 *  mean, every account weighted equally – an account without the window does not count –, the reset the next one of
 *  them (null when none of them knows it). Nothing measured gives no window. */
export function totalWindows(rows: readonly SubscriptionRow[]): TotalWindow[] {
  const sums = new Map<string, { used: number; accounts: number; resetsAt: number | null; measuredAt: number }>();
  for (const row of rows) {
    if (row.reading === null) continue;
    const seen = new Set<string>();
    for (const window of row.reading.windows) {
      // one value per account and window: a repeated window of the same reading does not weigh twice
      if (seen.has(window.window)) continue;
      seen.add(window.window);
      const known = sums.get(window.window);
      const resets = [known?.resetsAt ?? null, window.resetsAt].filter((at) => at !== null);
      sums.set(window.window, {
        used: (known?.used ?? 0) + window.usedPercent,
        accounts: (known?.accounts ?? 0) + 1,
        resetsAt: resets.length === 0 ? null : Math.min(...resets),
        measuredAt: Math.min(known?.measuredAt ?? Infinity, row.reading.fetchedAt),
      });
    }
  }
  return ordered(
    [...sums.entries()].map(([window, sum]) => ({
      window,
      usedPercent: sum.used / sum.accounts,
      resetsAt: sum.resetsAt,
      accounts: sum.accounts,
      measuredAt: sum.measuredAt,
    })),
  );
}

export interface ProviderGroup {
  readonly provider: string;
  readonly name: string;
  /** The total of the week of all accounts (else the fullest total window); null when nothing is measured. */
  readonly headline: TotalWindow | null;
  /** Unix ms of the oldest reading the headline counts, null without a headline. */
  readonly headlineAt: number | null;
  /** Each window as the total of the accounts that measured it, ordered. */
  readonly windows: readonly TotalWindow[];
  readonly rows: readonly SubscriptionRow[];
  /** Unix ms of the newest read of any account, null when none was read. */
  readonly newest: number | null;
}

/** The rows grouped by provider with their totals; providers by ID, or with `sortByUsed` by the used share of the
 *  headline total (descending, unknown last). */
export function providerGroups(rows: readonly SubscriptionRow[], sortByUsed = false): ProviderGroup[] {
  const groups = new Map<string, SubscriptionRow[]>();
  for (const row of rows) groups.set(row.provider, [...(groups.get(row.provider) ?? []), row]);
  const made = [...groups.entries()].map(([provider, members]): ProviderGroup => {
    const windows = totalWindows(members);
    const headline = headlineIn(windows);
    const reads = members.flatMap((row) => (row.reading === null ? [] : [row.reading.fetchedAt]));
    return {
      provider,
      name: providerName(provider),
      headline,
      headlineAt: headline?.measuredAt ?? null,
      windows,
      rows: members,
      newest: reads.length === 0 ? null : Math.max(...reads),
    };
  });
  const byId = (a: ProviderGroup, b: ProviderGroup) =>
    Number(a.provider > b.provider) - Number(a.provider < b.provider);
  const used = (group: ProviderGroup) => group.headline?.usedPercent ?? -1;
  return made.sort(sortByUsed ? (a, b) => used(b) - used(a) || byId(a, b) : byId);
}

/** `ok`, `warn` (from 70 % used, 30 % left) or `low` (from 90 % used, 10 % left). */
export const usedLevel = (usedPercent: number): 'ok' | 'warn' | 'low' =>
  usedPercent >= 90 ? 'low' : usedPercent >= 70 ? 'warn' : 'ok';

/** The time until `at` as the local dashboard writes it: days and hours, hours and minutes, minutes, below a
 *  minute, or due. */
export function untilParts(
  at: number,
  now: number,
): { readonly kind: 'due' | 'soon' | 'min' | 'h' | 'd'; readonly a: number; readonly b: number } {
  const seconds = Math.floor((at - now) / 1000);
  if (seconds <= 0) return { kind: 'due', a: 0, b: 0 };
  if (seconds < 60) return { kind: 'soon', a: 0, b: 0 };
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return { kind: 'min', a: minutes, b: 0 };
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return { kind: 'h', a: hours, b: minutes % 60 };
  return { kind: 'd', a: Math.floor(hours / 24), b: hours % 24 };
}

/** The age of `at` in whole seconds, minutes, hours or days (a future time counts as 0 s). */
export function ageParts(at: number, now: number): { readonly unit: 's' | 'min' | 'h' | 'd'; readonly value: number } {
  const seconds = Math.max(0, Math.floor((now - at) / 1000));
  if (seconds < 60) return { unit: 's', value: seconds };
  if (seconds < 3600) return { unit: 'min', value: Math.floor(seconds / 60) };
  if (seconds < 86400) return { unit: 'h', value: Math.floor(seconds / 3600) };
  return { unit: 'd', value: Math.floor(seconds / 86400) };
}
