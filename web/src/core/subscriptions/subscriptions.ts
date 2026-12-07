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
// - For the holder of the platform role `operator` only: the operator subscriptions that platform devices still read
//   from token files (KOR-50, ADR-081 section 6), from `GET /v1/orgs/{org}/quotas` of the organizations the verified
//   platform log grants them, once per label (the newest read wins); an organization whose answer fails is left out.
//   A token file named like an own record (ignoring case) is that subscription: only the record's row is listed, with
//   the file's reading when the record has none.
//   The hub gives only their binding window.
// - `shared` of the same answer (ADR-703, `sharedRows`): every subscription of another owner the user's sessions may
//   use (the operator's pool, an organization's share), never named by its owner, with its reading, the hub's
//   states and the user's own use and tasks on it. They count in "DFX Workspace" like the own ones (the headline,
//   "usable now"); the page lists them apart ("Used by your tasks, owned by others").
// - Whether a subscription is usable now and the release of an exhausted one are never computed here: they are the
//   hub's, by the rule of ADR-081 section 6 (`agent_hub.models.quotas`) – `state` (with the switch "Fable"
//   `fable_state`) of each record in `GET /v1/me/subscriptions`, the state and release (`until`, `fable.release`) of a
//   token file (`usage`, ADR-091 sections 3 and 3a).
// - Every subscription has ONE figure (`accountFree`, ADR-091 section 3): the product of the shares left of its counted
//   windows (5 hours × week; with "Fable" 5 hours × the fuller of the week and the week of Fable, `forFable`,
//   `factors`), 0 % while the hub counts it as not usable, and when it is usable again (the hub's release) or its
//   tightest counted window resets (`tightestReset`).
// - `providerGroups` groups the rows by provider (`PROVIDERS`; an unknown provider ID shows itself, so a further
//   provider needs no change here); its total – the first level of the page – is the mean of those figures over the
//   usable and the not usable subscriptions, never the product of window totals (unreadable ones are left out and
//   counted apart, one without a figure is left out), with "usable now: X of N" and the next release over the hub's
//   states of its rows. This is the ONE count of the subscriptions on the platform (ADR-091 section 3b): only the
//   browser knows which rows are listed – names are sealed, a token file named like a record is that record –, so the
//   hub gives no count of its own and no view shows another one. One only to look at (`viewOnly`,
//   "measure only") counts in none of these totals; it is listed and marked "view only". The second level is every
//   subscription with its figure, the third its counted windows (`countedWindows`).
// - The page splits the subscriptions into two categories by their use (`sections`, 2026-12-02): "DFX Workspace" (the
//   ones sessions may use) and "View only" (`viewOnly`); each has its own totals, so one only to look at never counts in
//   the headline or "usable now" of the workspace, and the headline of "View only" is the mean of its own figures.
// - The (i) of every figure shows its computation from the same functions: `factors` (the counted windows of a
//   subscription, each `freePercent`, multiplied by `windowProduct`) and `headlineParts` (the figures in the mean of a
//   headline, and why a subscription is left out).
//
// The readings carry the used share; the view shows what is left (`freePercent` of `credentials/quotas.ts`, shared
// with the settings sections: 100 % less the used share, at least 0 %, a window whose reset has passed free again)
// and colours it by that (30 % left or less amber, 10 % or less red, `freeLevel`). Nothing missing is shown as 0 %.
// The page is the owner's own: nobody else reads it.
import { parseJson } from '../encoding/json';
import { openCredential, verifyCredential } from '../crypto/credential';
import type { Fields } from '../crypto/fields';
import { meOrgs } from '../account/session';
import { type OperatorSubscription, parseOrgQuotas } from '../credentials/orgQuotas';
import { freePercent, orderedWindows, WINDOW_RE } from '../credentials/quotas';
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

/** The hub's state of a subscription (ADR-081 section 6; module comment). */
export interface Usage {
  /** `other`: an operator subscription that is neither (`blocked`, `deferred`, …): it counts as neither. */
  readonly state: 'usable' | 'exhausted' | 'other';
  /** The window that binds it now, null when none is named. */
  readonly binding: string | null;
  /** Unix ms of the release of an exhausted one, null when unknown. */
  readonly release: number | null;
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
  readonly reading: Reading | null;
  /** The hub's state, null without one (no reading, an older hub). */
  readonly usage: Usage | null;
  /** The hub's state for using Fable only, null without one (`forFable`). */
  readonly fableUsage: Usage | null;
  /** The windows for using Fable only when they differ from the reading's (a token file: the fullest of its 5 hours,
   *  week and week of Fable), else null. */
  readonly fableWindows: readonly QuotaWindow[] | null;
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

/** The hub's `state` (with `fable` its `fable_state`) of a listed record, or null when there is none or it is
 *  malformed. A binding window the rule cannot name is none. */
export function usage(value: unknown, fable = false): Usage | null {
  if (!isRecord(value) || typeof value.usable !== 'boolean') return null;
  const named =
    value.binding === 'five_hour' ||
    value.binding === 'seven_day' ||
    (fable && typeof value.binding === 'string' && isFable(value.binding));
  const binding = named ? (value.binding as string) : null;
  return { state: value.usable ? 'usable' : 'exhausted', binding, release: time(value.release) };
}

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
  readonly usage: Usage | null;
  /** The hub's state for using Fable only (`fable_state`), null without one (no reading, an older hub). */
  readonly fableUsage: Usage | null;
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
            usage: usage(item.state),
            fableUsage: usage(item.fable_state, true),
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
 * sentence with their ID beside it (ADR-073); their use is `via` (so they count in "DFX Workspace", never "view only"); the reading
 * (without its device) and the hub's states as for an own record; `shared` the user's use per running window and
 * tasks. An older hub sends none; a malformed item and a repeated ID are left out.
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
        usage: usage(item.state),
        fableUsage: usage(item.fable_state, true),
        fableWindows: null,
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
      usage: null,
      fableUsage: null,
      fableWindows: null,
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
    usage: item.usage,
    fableUsage: item.fableUsage,
    fableWindows: null,
    changedAt: item.updatedAt,
    need: found,
    mailbox: opened.mailbox,
  };
}

/** A record the browser could not load now - the hub refused or did not answer, the own keys could not be read, or an
 *  author the logs do not know while a log is missing: no verdict on the record, so it is not "not verifiable" (only a
 *  record that does not verify is, ADR-082 section 9.14), and its reading and the hub's need stay; but what the hub says
 *  about its use (`usage`) is no signed word of the owner, so it counts as usable nowhere until it opens. */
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
    usage: null,
    fableUsage: null,
    fableWindows: null,
    changedAt: item.updatedAt,
    need: item.need,
    mailbox: false,
  };
}

/** A record that does not verify (ADR-082 section 9.14): shown as "not verifiable" with its reason, never usable, in
 *  no count of the provider and never offered to a session (the runner refuses it before it caches it). */
export const unverifiable = (row: SubscriptionRow): boolean => row.status === 'unverifiable';

/** A record the browser could not load now (`unloadedRow`): no verdict, and what the hub says about its use counts
 *  nowhere - on the page and in the history of "net free" (`history.ts`). */
export const unloaded = (row: SubscriptionRow): boolean =>
  row.source === 'record' && row.status !== 'unverifiable' && row.code !== null;

/**
 * A token file for using Fable only (ADR-091 section 3a): the hub's fullest of its 5 hours, week and week of Fable
 * (2026-12-02: the week of Fable is a cap inside the week) as its one window, and its state – exhausted when the
 * file is (a limit binds every model) or one of its 5 hours, week or week of Fable is used up (`fable.release`: a
 * used-up week blocks Fable), released when the later of both ends; a state that counts as neither stays so. Nothing
 * for Fable from an older hub.
 */
export function fileFable(sub: OperatorSubscription): Pick<SubscriptionRow, 'fableUsage' | 'fableWindows'> {
  const fable = sub.fable;
  if (fable === null) return { fableUsage: null, fableWindows: [] };
  const counted = sub.state === 'usable' || sub.state === 'exhausted';
  const exhausted = sub.state === 'exhausted' || fable.release !== null;
  const releases = [sub.state === 'exhausted' ? sub.until : null, fable.release].filter((at) => at !== null);
  return {
    fableUsage: {
      state: !counted ? 'other' : exhausted ? 'exhausted' : 'usable',
      binding: fable.usedPercent === null ? null : FULLEST,
      release: !counted || !exhausted || releases.length === 0 ? null : Math.max(...releases),
    },
    fableWindows:
      fable.usedPercent === null ? [] : [{ window: FULLEST, usedPercent: fable.usedPercent, resetsAt: fable.resetsAt }],
  };
}

/** The row of one token file (an operator subscription, KOR-50): `GET /v1/orgs/{org}/quotas` and the samples of the
 *  course of "net free" (`history.ts`) both show it so. */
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
    // the hub's state of the file (ADR-081 section 6): `usable` and `exhausted` count, the others not
    usage: {
      state: sub.state === 'usable' || sub.state === 'exhausted' ? sub.state : 'other',
      binding: sub.usedPercent === null ? null : FULLEST,
      release: sub.state === 'exhausted' ? sub.until : null,
    },
    ...fileFable(sub),
    changedAt: null,
    need:
      sub.readable || sub.fetchedAt === null ? null : { cause: 'unreadable', blocker: 'manual', since: sub.fetchedAt },
    mailbox: false,
  };
}

/** The organizations whose token files the user is shown: none without the platform role `operator`, else those of
 *  the user's organizations the verified platform log grants the operator's subscriptions. */
export function operatorOrgs(context: RequestsContext): string[] {
  const { userId, profile } = context.store.getState().me;
  const platform = context.store.getState().orgs.platform?.state ?? null;
  if (userId === null || platform === null || !platform.hasRole(userId, OPERATOR_ROLE)) return [];
  return meOrgs(profile)
    .map((org) => org.org_id)
    .filter((org) => platform.operatorSubscribed(org));
}

/** The operator subscriptions of the token files, once per label (newest read), for the holder of the role. */
async function operatorRows(context: RequestsContext): Promise<SubscriptionRow[]> {
  const newest = new Map<string, SubscriptionRow>();
  for (const org of operatorOrgs(context)) {
    // an organization whose quotas cannot be read (refused, an older hub, a malformed answer) is left out: it never
    // hides the user's own subscriptions or those of the other organizations
    const answer = await context.client
      .request('GET', `/v1/orgs/${encodeURIComponent(org)}/quotas`)
      .then(parseOrgQuotas)
      .catch(() => null);
    for (const sub of answer?.operator.subscriptions ?? []) {
      const known = newest.get(sub.label);
      if (known !== undefined && (known.reading?.fetchedAt ?? -1) >= (sub.fetchedAt ?? -1)) continue;
      newest.set(sub.label, operatorRow(sub));
    }
  }
  return [...newest.values()].sort((a, b) => Number(a.key > b.key) - Number(a.key < b.key));
}

export type LoadContext = RequestsContext & { readonly refreshLog: (org: string) => Promise<boolean> };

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

/** Every subscription of the user (module comment): the records first (primary, then by name), then the operator's,
 *  then those of other owners the user's sessions may use (`sharedRows`, ADR-703). */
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
  rows.sort(
    (a, b) =>
      Number(b.primary) - Number(a.primary) ||
      (a.name ?? a.key).localeCompare(b.name ?? b.key) ||
      a.key.localeCompare(b.key),
  );
  // a token file whose name equals the name of an own record (ignoring case) is that subscription: the record's row
  // stays, with the file's reading when it has none of its own, and the file is not listed again (nothing twice)
  const byName = new Map(rows.flatMap((row) => (row.name === null ? [] : [[row.name.toLowerCase(), row] as const])));
  const files: SubscriptionRow[] = [];
  for (const file of await operatorRows(context)) {
    const record = byName.get(file.key.slice('operator:'.length).toLowerCase());
    if (record === undefined) files.push(file);
    else if (record.reading === null)
      rows[rows.indexOf(record)] = {
        ...record,
        reading: file.reading,
        usage: file.usage,
        fableUsage: file.fableUsage,
        fableWindows: file.fableWindows,
      };
  }
  return [...rows, ...files, ...sharedRows(body)];
}

// --- providers ---

/** The windows of the whole subscription: 5 hours, week, or the binding one of a token file; a window per model binds
 *  only its model (ADR-081 section 2). */
const WHOLE = new Set(['five_hour', 'seven_day', FULLEST]);

/**
 * The rows as the switch "Fable" shows them (ADR-091 section 3a). Off: no Fable information – every week of Fable is
 * left out of the readings and the hub's `state` counts (5 hours and week). On: everything computed only on what is
 * left for Fable (2026-11-30: "falls oben fable aktiviert ist, werden alle angeben ausschliesslich auf dem fable
 * restkontingent berechnet") – the hub's `fable_state` says usable or not and when (a used-up 5 hours, week or week of
 * Fable blocks Fable), and the readings keep every window Fable use counts in: the 5 hours, the week of all models and
 * the week of Fable (2026-12-02: the week of Fable is a cap inside the week – the provider's `weekly_scoped` limit beside
 * `seven_day`/`weekly_all`, `agent_runner/quota/parsers.py` –, so the week limits Fable as much as its own week, and the
 * Fable figure is never freer than the general one); a week of another model goes. A token file: the hub's fullest of
 * its 5 hours, week and week of Fable. Everything after (`providerGroups`, `sections`, the subscriptions) counts the
 * rows it is given, so free, usable now, next release, the totals and the order follow the switch.
 */
export function forFable(rows: readonly SubscriptionRow[], fable: boolean): SubscriptionRow[] {
  return rows.map((row) => {
    if (fable) {
      const windows =
        row.fableWindows ??
        row.reading?.windows.filter((window) => WHOLE.has(window.window) || isFable(window.window)) ??
        null;
      return {
        ...row,
        usage: row.fableUsage,
        reading: row.reading === null || windows === null ? row.reading : { ...row.reading, windows },
      };
    }
    return row.reading === null
      ? row
      : { ...row, reading: { ...row.reading, windows: row.reading.windows.filter((w) => !isFable(w.window)) } };
  });
}

/** The one figure of a subscription (ADR-091 section 3, rule of 2026-11-30): what is left, usable or not, and when. */
export interface AccountFree {
  /** What is left: the product of the shares left of the windows that count (5 hours × week), 0 % while the
   *  subscription is not usable (never a full bar for one that cannot be used). */
  readonly freePercent: number;
  /** The hub's state: usable now. */
  readonly usable: boolean;
  /** Unix ms: not usable, when it is usable again (the hub's release: the reset of the used-up window); usable, the
   *  next reset of its counted window with the least left; null when unknown. */
  readonly at: number | null;
}

/** The windows whose shares left make the figure of a subscription: the 5 hours and the week (a token file: its
 *  binding one); a week per model limits only its model (ADR-081 section 2) – with the switch "Fable" the readings
 *  `forFable` gives hold the week of Fable beside the week (ADR-091 §3a, `factors`). */
const counts = (window: string): boolean => WHOLE.has(window) || isFable(window);

/** The windows that count, once each, ordered (5 hours, week, …): the factors of the figure and the breakdown of the
 *  third level of the page (ADR-091 section 3). */
export function countedWindows(windows: readonly QuotaWindow[]): QuotaWindow[] {
  const seen = new Set<string>();
  return orderedWindows(
    windows.filter((window) => counts(window.window) && !seen.has(window.window) && seen.add(window.window)),
  );
}

/** A counted window as a factor of the figure of its subscription: what was measured and what is left of it. */
export interface Factor extends QuotaWindow {
  /** What is left in percent (`freePercent`: 100 % less the used share, at least 0 %; 100 % once the reset passed). */
  readonly free: number;
  /** Its reset has passed since the reading: free again. */
  readonly reset: boolean;
  /** It is multiplied into the figure. Every window is, but of the week and the week of Fable (with the switch
   *  "Fable": the same 7 days, the week of Fable a cap inside the week) only the fuller one – on a tie the week of
   *  Fable, as the hub's binding window –, so the figure is what is left of the one that binds Fable. */
  readonly binds: boolean;
}

/** A week of the whole subscription or of Fable: one period, so only the fuller of them binds (`Factor.binds`). */
const isWeek = (window: string): boolean => window === 'seven_day' || isFable(window);

/** The counted windows of a reading as factors (`countedWindows`, each `freePercent`): what the figure multiplies, and
 *  what the (i) of the figure and of each window shows. */
export function factors(windows: readonly QuotaWindow[], now: number): Factor[] {
  const found = countedWindows(windows).map((window) => ({
    ...window,
    free: freePercent(window.usedPercent, window.resetsAt, now),
    reset: window.resetsAt !== null && window.resetsAt <= now,
  }));
  let week: (typeof found)[number] | null = null;
  // ordered week before the week of Fable (`orderedWindows`): on a tie the later one, the week of Fable, binds
  for (const factor of found) if (isWeek(factor.window) && (week === null || factor.free <= week.free)) week = factor;
  return found.map((factor) => ({ ...factor, binds: !isWeek(factor.window) || factor === week }));
}

/** The windows of a reading that are no factor of its figure (a week per model that limits only its model, ADR-081
 *  section 2): the (i) of the figure names them as not counted. */
export const uncountedWindows = (windows: readonly QuotaWindow[]): QuotaWindow[] =>
  orderedWindows(windows.filter((window) => !counts(window.window)));

/** The product of the shares left of the binding windows in percent (each `freePercent`, `Factor.binds`), null when
 *  the reading has none of them. */
export function windowProduct(windows: readonly QuotaWindow[], now: number): number | null {
  const counted = factors(windows, now);
  if (counted.length === 0) return null;
  return counted.reduce((product, factor) => (factor.binds ? product * (factor.free / 100) : product), 1) * 100;
}

/** Unix ms of the reset of the counted window with the least left (on a tie the later reset: the one that binds
 *  longer), null when it names none. */
export function tightestReset(windows: readonly QuotaWindow[], now: number): number | null {
  let found: Factor | null = null;
  for (const factor of factors(windows, now)) {
    if (
      found === null ||
      factor.free < found.free ||
      (factor.free === found.free && (factor.resetsAt ?? -1) > (found.resetsAt ?? -1))
    )
      found = factor;
  }
  return found?.resetsAt ?? null;
}

/**
 * The one figure of a subscription (ADR-091 section 3, 2026-11-30: "kann ich es nutzen" und "wann wird es resettet";
 * "Das Restkontingent von einem Abo ist das Ergebnis aus den Faktoren miteinander multipliziert"): what is left is the
 * product of the shares left of the counted windows (`windowProduct`: 5 hours 50 % × week 50 % = 25 %), so a used-up
 * window makes it 0 %. Exhausted by the hub's state – a used-up window, a limit – it has 0 % and is usable again at the
 * hub's release; a state that counts as neither (a blocked token file) is not usable, 0 %, with no time. Usable, its
 * time is the reset of its tightest counted window (`tightestReset`). Null without a reading, for an unreadable one, without the
 * hub's state and without a counted window (unless the hub names it exhausted).
 */
export function accountFree(row: SubscriptionRow, now: number): AccountFree | null {
  const state = row.usage?.state ?? null;
  if (state === 'exhausted') {
    // a release already passed (a token file blocked without a known reset gives the time of the answer) is unknown
    const release = row.usage!.release;
    return { freePercent: 0, usable: false, at: release !== null && release > now ? release : null };
  }
  if (state === null || row.reading === null || row.reading.unreadable) return null;
  const product = windowProduct(row.reading.windows, now);
  if (product === null) return null;
  return state === 'usable'
    ? { freePercent: product, usable: true, at: tightestReset(row.reading.windows, now) }
    : { freePercent: 0, usable: false, at: null };
}

/** A subscription only to look at (use "measure only": no own sessions, no pool, no organization): it is shown, with
 *  its windows and their resets, and marked "view only", but never counted in the provider's totals – the headline,
 *  "usable now: X of N", the unreadable ones and the next release (2026-11-30). No session ever uses
 *  it: the runner binds only what the sealed use allows (ADR-090 section 3). */
export const viewOnly = (row: SubscriptionRow): boolean =>
  row.use !== null && row.use !== 'own' && !row.use.pool && row.use.orgs.length === 0;

/** The two categories of the page (2026-12-02), by the use alone (`viewOnly`), never by a flag of their own:
 *  `workspace` – the subscriptions sessions may use (own sessions, the pool or organizations) – and `view` – the ones
 *  only to look at ("measure only"). */
export type Category = 'workspace' | 'view';
export const CATEGORIES: readonly Category[] = ['workspace', 'view'];
export const categoryOf = (row: SubscriptionRow): Category => (viewOnly(row) ? 'view' : 'workspace');

/** The headline of a provider: the mean of the one figure of its subscriptions (`accountFree`). */
export interface Headline {
  /** The mean share left over the usable and the not usable subscriptions, every one weighted equally (one not usable
   *  counts 0 %); one of the other category (on the card and in `workspace`: one only to look at) does not count. */
  readonly freePercent: number;
  /** How many subscriptions it counts (at least 1). */
  readonly accounts: number;
  /** Unix ms of the oldest reading it counts. */
  readonly measuredAt: number;
}

/** Why a subscription is not counted in a headline: it belongs to the other category, it does not verify (ADR-082
 *  section 9.14: never usable), it has no reading yet, its reading cannot be read, or it has no figure (no counted
 *  window, no state of the hub). */
export type LeftOut = 'category' | 'unverifiable' | 'unmeasured' | 'unreadable' | 'no-figure';

/** One subscription in the mean of a headline: its figure, or why it is left out. */
export type HeadlinePart =
  | { readonly row: SubscriptionRow; readonly free: number; readonly fetchedAt: number; readonly left: null }
  | { readonly row: SubscriptionRow; readonly left: LeftOut };

/**
 * Every subscription of a headline with its part in the mean (the computation of `headlineOf` and of its (i)): the
 * figure (`accountFree`) of each subscription of the category (`view`: the ones only to look at; else every other one),
 * or why it is left out – unreadable ones are left out and counted apart, one without a reading has nothing to show.
 */
export function headlineParts(rows: readonly SubscriptionRow[], now: number, view = false): HeadlinePart[] {
  return rows.map((row): HeadlinePart => {
    if (viewOnly(row) !== view) return { row, left: 'category' };
    if (unverifiable(row)) return { row, left: 'unverifiable' };
    if (row.reading === null) return { row, left: 'unmeasured' };
    if (row.reading.unreadable) return { row, left: 'unreadable' };
    const found = accountFree(row, now);
    return found === null
      ? { row, left: 'no-figure' }
      : { row, free: found.freePercent, fetchedAt: row.reading.fetchedAt, left: null };
  });
}

function headlineOf(rows: readonly SubscriptionRow[], now: number, view = false): Headline | null {
  const counted = headlineParts(rows, now, view).flatMap((part) => (part.left === null ? [part] : []));
  if (counted.length === 0) return null;
  return {
    freePercent: counted.reduce((sum, part) => sum + part.free, 0) / counted.length,
    accounts: counted.length,
    measuredAt: Math.min(...counted.map((part) => part.fetchedAt)),
  };
}

/** The totals of a set of subscriptions: of a provider (`ProviderGroup`) or of a category (`Section`). */
export interface Totals {
  /** The mean of the one figure of its subscriptions (`accountFree`); null when none counts. */
  readonly headline: Headline | null;
  /** How many of its counted subscriptions cannot be measured (they are left out of the headline). */
  readonly unreadable: number;
  /** How many of its subscriptions ask their owner to act (`asksOwner`: a login or a check for humans). */
  readonly asking: number;
  /** Unix ms of the oldest reading the headline counts, null without a headline. */
  readonly headlineAt: number | null;
  /** Every subscription it holds, the ones only to look at included, in the order shown. */
  readonly rows: readonly SubscriptionRow[];
  /** How many of its subscriptions count – every one but those only to look at (`viewOnly`) and those that do not
   *  verify (`unverifiable`). */
  readonly counted: number;
  /** How many of its subscriptions are only to look at (`viewOnly`): shown, never counted. */
  readonly viewOnly: number;
  /** How many of its subscriptions do not verify (`unverifiable`): shown as "not verifiable", never counted. */
  readonly unverifiable: number;
  /** How many of its counted accounts the hub counts as usable now (`Usage`, ADR-081 section 6). */
  readonly usable: number;
  /** Unix ms of the next release: the earliest future release among its exhausted accounts; null when none waits for
   *  a known one. */
  readonly nextRelease: number | null;
}

export interface ProviderGroup extends Totals {
  readonly provider: string;
  readonly name: string;
}

/** The totals of `members`; `view`: the headline is the mean of the ones only to look at (the category "View only"),
 *  else of every other one. "Usable now", the unreadable ones and the next release never count one only to look at. */
function totals(members: readonly SubscriptionRow[], now: number, view: boolean): Totals {
  // one that does not verify has no hub state either: it is in no headline, no "usable now" and no release
  const counted = members.filter((row) => !viewOnly(row) && !unverifiable(row));
  const headline = headlineOf(members, now, view);
  const releases = counted.flatMap((row) =>
    row.usage?.state === 'exhausted' && row.usage.release !== null && row.usage.release > now
      ? [row.usage.release]
      : [],
  );
  return {
    headline,
    headlineAt: headline?.measuredAt ?? null,
    unreadable: counted.filter((row) => row.reading?.unreadable === true).length,
    asking: members.filter((row) => asksOwner(row.status)).length,
    rows: members,
    counted: counted.length,
    viewOnly: members.filter(viewOnly).length,
    unverifiable: members.filter(unverifiable).length,
    usable: counted.filter((row) => row.usage?.state === 'usable').length,
    nextRelease: releases.length === 0 ? null : Math.min(...releases),
  };
}

/** What is left of a subscription for "least free first": its figure, unknown last. */
const leftOf = (row: SubscriptionRow, now: number): number => accountFree(row, now)?.freePercent ?? Infinity;

/** The rows grouped by provider with their totals; providers by ID, or with `sortByUsed` by the share left of the
 *  headline total (least left first, unknown last) and the subscriptions of each by their figure the same way (on a
 *  tie in the order given). `view`: the totals of the category "View only" (`totals`). */
export function providerGroups(
  rows: readonly SubscriptionRow[],
  now: number,
  sortByUsed = false,
  view = false,
): ProviderGroup[] {
  const groups = new Map<string, SubscriptionRow[]>();
  for (const row of rows) groups.set(row.provider, [...(groups.get(row.provider) ?? []), row]);
  const made = [...groups.entries()].map(([provider, members]): ProviderGroup => ({
    provider,
    name: providerName(provider),
    ...totals(sortByUsed ? [...members].sort((a, b) => leftOf(a, now) - leftOf(b, now) || 0) : members, now, view),
  }));
  const byId = (a: ProviderGroup, b: ProviderGroup) =>
    Number(a.provider > b.provider) - Number(a.provider < b.provider);
  const free = (group: ProviderGroup) => group.headline?.freePercent ?? Infinity;
  return made.sort(sortByUsed ? (a, b) => free(a) - free(b) || byId(a, b) : byId);
}

/** A category of the page (`Category`) with its own totals – its headline counts only its own subscriptions – and its
 *  providers. */
export interface Section extends Totals {
  readonly category: Category;
  readonly groups: readonly ProviderGroup[];
}

/** The categories that hold a subscription, `workspace` first, each with its providers (`providerGroups`, sorted as
 *  they are) and its totals over the subscriptions in that order. */
export function sections(rows: readonly SubscriptionRow[], now: number, sortByUsed = false): Section[] {
  return CATEGORIES.flatMap((category): Section[] => {
    const members = rows.filter((row) => categoryOf(row) === category);
    if (members.length === 0) return [];
    const view = category === 'view';
    const groups = providerGroups(members, now, sortByUsed, view);
    return [
      {
        category,
        groups,
        ...totals(
          groups.flatMap((group) => group.rows),
          now,
          view,
        ),
      },
    ];
  });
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
