// Every model subscription of the user at a glance (rule E-30, KOR-68, ADR-091; data of KOR-69, ADR-090; twin of
// `agent_platform/subscriptions.py` `subscriptions list`), measured centrally – nothing runs on the user's computer:
//
// - `GET /v1/me/subscriptions`: every `claude_subscription` record of the user with its newest reading (windows,
//   reading device, `unreadable`). Each record is fetched (`GET /v1/subscriptions/{id}`; again only when its listed
//   version changed, `keptAnswers`) and opened here like every own
//   record (owner, ID and kind of the header, author the user, any active agent of the user or a device the verified logs
//   entitle to the user's `CK`, signature, `CK` of the record's epoch) for what only the owner may read: name, note,
//   address, whether it holds a token ("not logged in" without one) and its use. A record that does not open still
//   shows its reading (`unverifiable` with the code) but nothing the hub says about it: no state, no need – it is
//   never usable, in no count and never asks for a login (ADR-082 section 9.14; `unverifiable`).
// - The token files of the holder of the platform role `operator` (KOR-50, ADR-081 section 6) and every figure – the
//   one figure of each subscription, the totals per category and provider ("usable now: X of N", the next release, the
//   ONE count of the subscriptions on the platform, ADR-091 section 3b), the preview and the course – are the hub's
//   (`summary.ts`, `GET /v1/me/subscriptions/summary`, ADR-091 sections 3b-3d as of 2026-12-04): the browser brings what
//   only it knows of the own records (which do not verify, which it could not load, the keys of their sealed names) and
//   shows the figures as they are. A token file's row comes from its entry in that answer (`operatorRow`).
// - `shared` of the same answer (ADR-703, `sharedRows`): every subscription of another owner the user's sessions may
//   use (the operator's pool, an organization's share), never named by its owner, with the user's own use and tasks
//   on it. The hub counts them in "DFX Workspace" like the own ones (the headline, "usable now"); the page lists
//   them apart ("Used by your tasks, owned by others").
//
// What stays here: loading and opening the records, their status and need, the way to a login, the time to a reset,
// the age of a read and the colour of a share left (30 % left or less amber, 10 % or less red, `freeLevel`). Nothing
// missing is shown as 0 %. The page is the owner's own: nobody else reads it.
import { parseJson } from '../encoding/json';
import { openCredential, verifyCredential } from '../crypto/credential';
import type { Fields } from '../crypto/fields';
import { meOrgs } from '../account/session';
import type { OperatorSubscription } from '../credentials/orgQuotas';
import { orderedWindows, WINDOW_RE } from '../credentials/quotas';
import { listOwnKeys, type OwnKey } from '../credentials/records';
import { authorKey } from '../github/connection';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { type RequestsContext, RequestError, requestErrorCode } from '../requests/client';
import { logsIncomplete } from '../store/slices/orgs';

export const KIND = 'claude_subscription';
export const OPERATOR_ROLE = 'operator';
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
  /** `token_expiring`, `token_expired`, `token_refused`, `renewal_failed`; `unreadable` when only the reading says so
   *  (an older hub or device). */
  readonly cause: string;
  /** `mailbox_missing`, `human_check`, `login_failed`, `manual`; null while the platform logs it in itself. */
  readonly blocker: string | null;
  /** Unix ms since when the subscription needs something. */
  readonly since: number;
}

export const NEED_CAUSES = ['token_expiring', 'token_expired', 'token_refused', 'renewal_failed', 'unreadable'];
export const NEED_BLOCKERS = ['mailbox_missing', 'human_check', 'login_failed', 'manual'];

/** The status of a subscription that needs something (module comment of `Status`). */
export const needStatus = (found: Need): Status =>
  found.blocker === null ? 'renewing' : found.blocker === 'human_check' ? 'check_needed' : 'login_needed';

/** A status that asks its owner to act ("Needs your decision"). */
export const asksOwner = (status: Status): boolean => status === 'login_needed' || status === 'check_needed';

export interface Use {
  readonly pool: boolean;
  readonly orgs: readonly string[];
}

/** The user's own use of another owner's subscription in one running window (ADR-703; the hub's `mine`). */
export interface WindowUse {
  readonly window: 'five_hour' | 'week';
  /** Unix ms: the start of the running window. */
  readonly since: number;
  readonly requests: number;
  readonly tokens: number;
  readonly sessions: number;
  /** The user's tokens over every token on it in the window (0 to 1). */
  readonly tokenShare: number;
  /** The estimated share of the quota in percent (token share × measured use), null without a measured window. */
  readonly estimatedPercent: number | null;
}

/** A task of the user with its sessions on another owner's subscription in the running week (newest use first). */
export interface SharedTask {
  readonly taskId: string;
  /** The task's organization (its page `/o/<org>/t/<task>`). */
  readonly orgId: string;
  readonly sessions: readonly string[];
  /** Unix ms of its newest use. */
  readonly lastUsedAt: number;
}

/** What only a subscription of another owner carries (ADR-703): the user's use of it and the user's tasks on it. */
export interface SharedUse {
  readonly windows: readonly WindowUse[];
  readonly tasks: readonly SharedTask[];
  /** The hub's bound of sessions left some of the user's tasks out (`tasks_truncated`; ADR-086 section 2). */
  readonly tasksTruncated: boolean;
  /** The hub listed only the most recently changed of them (`shared_truncated`, its bound; ADR-086 section 2): the
   *  user's sessions may use more than the page counts. */
  readonly truncated: boolean;
}

export interface SubscriptionRow {
  /** The record ID, or `operator:<label>` for an operator subscription of a token file. */
  readonly key: string;
  readonly provider: string;
  /** `shared`: a subscription of another owner the user's sessions may use (ADR-703). */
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
  /** A subscription of another owner (`source` `shared`): the user's use of it; absent for every other row. */
  readonly shared?: SharedUse;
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
  readonly primary: boolean;
  readonly reading: Reading | null;
  readonly updatedAt: number | null;
  /** The hub's `need`, null without one (nothing needed, an older hub). */
  readonly need: Need | null;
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
      ? [
          {
            id: item.id,
            primary: item.primary,
            reading: reading(item.reading),
            updatedAt: time(item.updated_at),
            need: need(item.need),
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

const count = (value: unknown): number | null =>
  typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : null;

/** The user's use of one running window of `mine` (ADR-703), null when malformed. */
function windowUse(window: WindowUse['window'], value: unknown): WindowUse | null {
  if (!isRecord(value)) return null;
  const since = time(value.since);
  const requests = count(value.requests);
  const tokens = count(value.tokens);
  const sessions = count(value.sessions);
  const share = value.token_share;
  const estimated = value.estimated_percent;
  if (
    since === null ||
    requests === null ||
    tokens === null ||
    sessions === null ||
    typeof share !== 'number' ||
    !(estimated === null || typeof estimated === 'number')
  )
    return null;
  return { window, since, requests, tokens, sessions, tokenShare: share, estimatedPercent: estimated };
}

function sharedTask(value: unknown): SharedTask | null {
  const lastUsedAt = isRecord(value) ? time(value.last_used_at) : null;
  if (
    !isRecord(value) ||
    typeof value.task_id !== 'string' ||
    typeof value.org_id !== 'string' ||
    !Array.isArray(value.sessions) ||
    lastUsedAt === null
  )
    return null;
  const sessions = value.sessions.filter((session): session is string => typeof session === 'string');
  return { taskId: value.task_id, orgId: value.org_id, sessions, lastUsedAt };
}

/**
 * The rows of `shared` of `GET /v1/me/subscriptions` (ADR-703): every subscription of another owner the user's
 * sessions may use – the operator's pool, an organization's share. No name, address or owner: the page names them by a
 * sentence with their ID beside it (ADR-073); their use is `via` (the hub counts them in "DFX Workspace", never
 * "view only"); the reading (without its device) as for an own record – their figures are the hub's (`summary.ts`) –;
 * `shared` the user's use per running window and tasks. An older hub sends none; a malformed item and a repeated ID
 * are left out.
 */
export function sharedRows(body: unknown): SubscriptionRow[] {
  if (!isRecord(body) || !Array.isArray(body.shared)) return [];
  const truncated = body.shared_truncated === true;
  const seen = new Set<string>();
  return body.shared.flatMap((item): SubscriptionRow[] => {
    const use = isRecord(item) ? parseUse(item.via) : null;
    if (!isRecord(item) || typeof item.id !== 'string' || seen.has(item.id) || use === null || !isRecord(item.mine))
      return [];
    seen.add(item.id);
    const mine = item.mine;
    const windows = (['five_hour', 'week'] as const)
      .map((window) => windowUse(window, mine[window]))
      .filter((found) => found !== null);
    const tasks = Array.isArray(item.tasks) ? item.tasks.map(sharedTask).filter((found) => found !== null) : [];
    return [
      {
        key: item.id,
        provider: 'claude',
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
        shared: { windows, tasks, tasksTruncated: item.tasks_truncated === true, truncated },
      },
    ];
  });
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

export function openedBody(body: unknown): Opened {
  if (!isRecord(body)) throw new RequestError('params_invalid');
  return {
    name: text(body.name, 64),
    note: text(body.note, 500),
    email: text(body.email, 254),
    token: typeof body.token === 'string' && body.token.length > 0,
    use: parseUse(body.use),
    mailbox: isRecord(body.mailbox),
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

/** What an unreadable reading without the hub's `need` (an older hub or device) asks: its owner logs it in. */
const unreadableNeed = (reading: Reading): Need => ({
  cause: 'unreadable',
  blocker: 'manual',
  since: reading.fetchedAt,
});

function recordRow(item: Listed, opened: Opened | null, code: string | null): SubscriptionRow {
  // a record that does not open here is "not verifiable" and nothing else (ADR-082 section 9.14): never usable, never
  // counted, no login asked for – the hub's state and need come from plaintext no one signed for this owner
  if (opened === null) {
    return {
      key: item.id,
      provider: 'claude',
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
    };
  }
  // never "not readable" (2026-12-01): what is needed, else whether it is logged in
  const found = item.need ?? (opened.token && item.reading?.unreadable === true ? unreadableNeed(item.reading) : null);
  const status: Status = found !== null ? needStatus(found) : !opened.token ? 'not_logged_in' : 'logged_in';
  return {
    key: item.id,
    provider: 'claude',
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
  };
}

/** A record the browser could not load now - the hub refused or did not answer, the own keys could not be read, or an
 *  author the logs do not know while a log is missing: no verdict on the record, so it is not "not verifiable" (only a
 *  record that does not verify is, ADR-082 section 9.14), and its reading and the hub's need stay; but what the hub says
 *  about its use is no signed word of the owner, so it counts as usable nowhere until it opens (the query of
 *  `summary.ts` names it `unloaded`). */
function unloadedRow(item: Listed, code: string): SubscriptionRow {
  return {
    key: item.id,
    provider: 'claude',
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
  };
}

/** A record that does not verify (ADR-082 section 9.14): shown as "not verifiable" with its reason, never usable, in
 *  no count of the provider and never offered to a session (the runner refuses it before it caches it). */
export const unverifiable = (row: SubscriptionRow): boolean => row.status === 'unverifiable';

/** A record the browser could not load now (`unloadedRow`): no verdict, and what the hub says about its use counts
 *  nowhere (the query of `summary.ts` names it `unloaded`). */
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

/** The one alphabetical order of page and tool (the default of "Sorted by", 2026-12-04, and the order within one rank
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
  if (userId === null || platform === null || !platform.hasRole(userId, OPERATOR_ROLE)) return [];
  return meOrgs(profile)
    .map((org) => org.org_id)
    .filter((org) => platform.operatorSubscribed(org));
}

/**
 * The answers of `GET /v1/subscriptions/{id}` kept per store, by record ID (2026-12-04: up to 200 subscriptions per
 * user). The list is read again every minute; a record whose listed `version` is the version of its kept answer is
 * opened from that answer - verified and opened again like a fetched one - so a reload asks the hub only for the
 * records that changed, not once per subscription (the hub allows a browser session 600 requests a minute). A record
 * no longer listed is forgotten.
 */
const keptAnswers = new WeakMap<object, Map<string, unknown>>();

/** The version in the header of a kept answer, undefined for a malformed one. */
const answerVersion = (answer: unknown): unknown =>
  isRecord(answer) && isRecord(answer.record) && isRecord(answer.record.header)
    ? answer.record.header.version
    : undefined;

/** The listed `version` of every record of a checked list (`listedItems`), by ID. */
function listedVersions(body: unknown): Map<string, unknown> {
  const items = (body as { readonly subscriptions: readonly unknown[] }).subscriptions;
  return new Map(
    items.flatMap((item) => (isRecord(item) && typeof item.id === 'string' ? [[item.id, item.version]] : [])),
  );
}

/** The record `item` as the hub answers it: the kept answer while its version is the listed one, else fetched (and
 *  kept); `not_found` and every refusal are thrown. */
async function recordAnswer(
  context: RequestsContext,
  kept: Map<string, unknown>,
  item: Listed,
  version: unknown,
): Promise<unknown> {
  const known = kept.get(item.id);
  if (known !== undefined && typeof version === 'number' && answerVersion(known) === version) return known;
  kept.delete(item.id);
  const answer = await context.client.request('GET', `/v1/subscriptions/${encodeURIComponent(item.id)}`);
  kept.set(item.id, answer);
  return answer;
}

/** Every own subscription record of the user (module comment), in the alphabetical order (`byName`), then those of
 *  other owners the user's sessions may use (`sharedRows`, ADR-703); a reload opens a record unchanged since the last
 *  read from its kept answer (`recordAnswer`). */
export async function loadSubscriptions(context: LoadContext): Promise<SubscriptionRow[]> {
  const body = await context.client.request('GET', '/v1/me/subscriptions');
  const listed = listedItems(body);
  const versions = listedVersions(body);
  const kept = keptAnswers.get(context.store) ?? new Map<string, unknown>();
  keptAnswers.set(context.store, kept);
  for (const id of [...kept.keys()]) if (!versions.has(id)) kept.delete(id);
  const { userId, identity, profile } = context.store.getState().me;
  const rows: SubscriptionRow[] = [];
  if (listed.length > 0) {
    // the devices that log a subscription in write its record: their keys come from the verified logs
    for (const org of meOrgs(profile).map((item) => item.org_id))
      if (context.store.getState().orgs.byId[org]?.log == null) await context.refreshLog(org).catch(() => false);
    // an author the logs do not know is a verdict only when every log of the user's orgs is there and not blocked and
    // the platform log is where one of them needs it (the keys of a device that wrote a record come from them);
    // otherwise no verdict now
    const logsMissing = logsIncomplete(
      context.store.getState().orgs,
      meOrgs(profile).map((item) => item.org_id),
    );
    // without the own keys (or a session) no record can be opened now: each keeps the hub's view, never nothing
    let keysLoaded = true;
    const keys =
      userId === null || identity === null
        ? []
        : await listOwnKeys(context, userId, identity).then(
            (found) => found.opening,
            () => {
              keysLoaded = false;
              return [];
            },
          );
    for (const item of listed) {
      let answer: unknown;
      try {
        answer = await recordAnswer(context, kept, item, versions.get(item.id));
      } catch (error) {
        if (error instanceof HubError && error.code === 'not_found') continue;
        rows.push(unloadedRow(item, requestErrorCode(error)));
        continue;
      }
      try {
        rows.push(recordRow(item, await openSubscription(context, item.id, answer, keys), null));
      } catch (error) {
        const code = requestErrorCode(error);
        // the record itself does not verify - unless only the session, the own keys or the logs were missing
        const missing =
          code === 'unauthorized' ||
          (code === 'epoch_stale' && !keysLoaded) ||
          (code === 'author_not_writer' && logsMissing);
        rows.push(missing ? unloadedRow(item, code) : recordRow(item, null, code));
      }
    }
  }
  return [...rows.sort(byName), ...sharedRows(body)];
}

/** The subscriptions that ask their owner to act ("Needs your decision" of the home page), the longest waiting
 *  first. */
export function ownerRequests(rows: readonly SubscriptionRow[]): SubscriptionRow[] {
  const since = (row: SubscriptionRow): number => row.need?.since ?? 0;
  return rows.filter((row) => asksOwner(row.status)).sort((a, b) => since(a) - since(b) || a.key.localeCompare(b.key));
}

/** The search parameter of "My subscriptions" that starts the login of one subscription at once. */
export const LOGIN_PARAM = 'login';

/** Where one click leads to log a subscription in (or to its check for humans): a further subscription's login on
 *  "My subscriptions" (started at once), the own subscription's in its credentials on the page "Model access"
 *  (ADR-642), a token file's page. */
export function loginPath(row: Pick<SubscriptionRow, 'key' | 'source' | 'primary'>): string {
  if (row.source === 'operator') return '/subscriptions';
  if (row.primary) return '/subscriptions/access#settings-credentials';
  return `/subscriptions?${LOGIN_PARAM}=${encodeURIComponent(row.key)}`;
}

/** By what is left: `ok`, `warn` (30 % left or less, from 70 % used) or `low` (10 % left or less, from 90 % used). */
export const freeLevel = (freePercent: number): 'ok' | 'warn' | 'low' =>
  freePercent <= 10 ? 'low' : freePercent <= 30 ? 'warn' : 'ok';
/** The time until `at`: days and hours, hours and minutes, minutes, below a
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
