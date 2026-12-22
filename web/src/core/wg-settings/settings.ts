// Workgroup settings (06-web.md section 8.1, 03-api.md sections 9 and 10, ADR-015, ADR-054): the optional
// repository allow-list (empty = every repository of the GitHub connection; `owner/name`, the regex of section 9,
// stored lower case), the protected branch patterns (no default since ADR-079: GitHub's own branch protection
// applies) and the PR draft default (true). They are a `settings.workgroup` event of
// the workgroup scope, written by users with `wg:write`; the newest verified one wins by its signed header (`ts`,
// then the event ID), never by the hub's `scope_seq`, as the runner decides (ADR-039). As the runner does, an event
// signed more than the hub's request window (120 seconds) after the hub received it, or for a frame of the live stream
// after this browser's clock when the frame arrived (`arrivedAt`), counts nowhere here (`signedInTime`).
//
// - merge criteria and separate duties (KOR-51, ADR-094 sections 5 and 6): optional, off by default; the body carries
//   `merge_criteria` only when one criterion is set and `separate_duties` only when it is on, so a workgroup that sets
//   nothing writes the same body as before.
// - `unsigned_commits` (FIX-03): optional, off by default; whether a task may leave a commit unsigned on request. The
//   form has no field for it (the agent tool sets it, `wg settings --unsigned-commits`); a stored value is kept.
// - `fixed_tasks` (CI-04): optional; the fixed task of a repository (`owner/name` lower case → task ID). The form has no
//   field for it (the agent tool sets it, `wg settings --fixed-task`); a stored value is kept.
// - `parseSettings`: the form input (one repository and one pattern per line) → the event body, or the errors per
//   line. Repositories must match the section 9 regex (`repo_invalid`), patterns the contract's character set
//   (`pattern_invalid`); duplicates (after lower-casing repositories) are dropped; at most 500 repositories and 100
//   patterns (`too_many`).
// - `selectCurrent`: the newest verified `settings.workgroup` of the workgroup in the store, its `scope_seq`, its
//   signed `ts` and ID and the body (a body that does not fit the contract is reported, the defaults are shown
//   instead); `orderOf` its signed order, which decides "newer" everywhere, also for the form.
// - `saveSettings`: seals the body with the workgroup's current key (`lh` = verified head), signed now but at least one
//   millisecond after the latest signed event of the scope, also one under an epoch this user holds no key of
//   (`locked`; so it wins also when this browser's clock is behind the one that wrote it; `time_skew` when that event
//   is the request window or more ahead of this browser's clock),
//   and sends it with `POST /v1/events`. `base` is the signed order the form started from: when a newer event arrived
//   meanwhile the save is refused with `settings_conflict` unless `overwrite` is set (the concurrent-edit warning of
//   section 8.1). The own event is read back through the reader at the position the hub gave it; the save returns its
//   signed order.
// - `publishConstraints`: after the save, the merge constraints of the saved settings (criteria, separate duties,
//   protected branches) go to the hub in the clear with the event's `scope_seq` and ID
//   (`PUT /v1/workgroups/{wg}/merge-constraints`, ADR-1316 D-7), which applies them to its own merges; a refusal never
//   undoes the save, and until a person saves the settings again the workgroup has no current kept constraints and its
//   finished links wait `constraints_unjudged` (ADR-1660, amendment of 2026-12-19; WP-29a; no device publishes them,
//   KONZEPT E-88).
import { bodyJson } from '../encoding/json';
import { isUuid7, uuid7 } from '../encoding/ids';
import { formatTime, parseTime } from '../encoding/time';
import { newHeader, sealEvent } from '../crypto/event';
import { epochKey, WG } from '../log/state';
import { WINDOW_SECONDS } from '../net/responseCheck';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import { memoize } from '../store/selectors';
import type { EventEntry, ScopeEvents } from '../store/slices/events';
import type { StoreState } from '../store/store';
import type { TasksContext } from '../tasks/pull';

export const KIND = 'settings.workgroup';
/** No default (ADR-079 section 3, A17): GitHub's own branch protection applies; a workgroup may set its own list. */
export const DEFAULT_PROTECTED: readonly string[] = [];
export const MAX_REPOSITORIES = 500;
export const MAX_PATTERNS = 100;
/** `owner/name` of 03-api.md section 9 (any case; stored lower case). */
export const REPO_RE = /^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}$/;
/** Branch names or glob patterns with `*` (`contracts/events/objects.json` `body_settings_workgroup`). */
export const PATTERN_RE = /^[A-Za-z0-9._/*+-]{1,200}$/;

export interface MergeCriteria {
  readonly passed_verdicts?: number;
  readonly verdict_profile?: string;
  readonly checks_green?: boolean;
  readonly github_approvals?: number;
}

export interface WorkgroupSettings {
  readonly repositories: readonly string[];
  readonly protected_branches: readonly string[];
  readonly pr_draft_default: boolean;
  readonly merge_criteria?: MergeCriteria;
  readonly separate_duties?: boolean;
  readonly unsigned_commits?: boolean;
  readonly fixed_tasks?: Readonly<Record<string, string>>;
}

const PROFILE_RE = /^[a-z][a-z0-9_-]{0,39}$/;
const CRITERIA_KEYS = ['passed_verdicts', 'verdict_profile', 'checks_green', 'github_approvals'];
const OPTIONAL_KEYS = ['merge_criteria', 'separate_duties', 'unsigned_commits', 'fixed_tasks'];

export const DEFAULTS: WorkgroupSettings = {
  repositories: [],
  protected_branches: [...DEFAULT_PROTECTED],
  pr_draft_default: true,
};

export interface SettingsInput {
  readonly repositories: string;
  readonly protectedBranches: string;
  readonly prDraftDefault: boolean;
  /** Merge criteria and separation (ADR-094); absent: unchanged defaults. */
  readonly mergeVerdicts?: number;
  readonly mergeVerdictProfile?: string;
  readonly mergeChecksGreen?: boolean;
  readonly mergeApprovals?: number;
  readonly separateDuties?: boolean;
  /** Unsigned commits on request (FIX-03); no form field, kept as stored so a save never drops it. */
  readonly unsignedCommits?: boolean;
  /** Fixed tasks of repositories (CI-04); no form field, kept as stored so a save never drops them. */
  readonly fixedTasks?: Readonly<Record<string, string>>;
}

export interface FieldError {
  readonly field: 'repositories' | 'protected_branches' | 'merge_criteria';
  /** 1-based line of the input, 0 for the whole field. */
  readonly line: number;
  readonly code: 'repo_invalid' | 'pattern_invalid' | 'too_many' | 'profile_invalid' | 'count_invalid';
  readonly value: string;
}

export type Parsed =
  | { readonly ok: true; readonly settings: WorkgroupSettings }
  | { readonly ok: false; readonly errors: readonly FieldError[] };

/** Non-empty trimmed lines with their 1-based line numbers. */
function lines(text: string): [number, string][] {
  return text
    .split(/\r?\n/)
    .map((line, index): [number, string] => [index + 1, line.trim()])
    .filter(([, line]) => line !== '');
}

function parseList(
  text: string,
  field: FieldError['field'],
  re: RegExp,
  code: FieldError['code'],
  max: number,
  normalize: (value: string) => string,
  errors: FieldError[],
): string[] {
  const values: string[] = [];
  for (const [line, value] of lines(text)) {
    if (!re.test(value)) errors.push({ field, line, code, value });
    else if (!values.includes(normalize(value))) values.push(normalize(value));
  }
  if (values.length > max) errors.push({ field, line: 0, code: 'too_many', value: String(values.length) });
  return values;
}

/** The form input as an event body, or its errors (module comment). */
export function parseSettings(input: SettingsInput): Parsed {
  const errors: FieldError[] = [];
  const repositories = parseList(
    input.repositories,
    'repositories',
    REPO_RE,
    'repo_invalid',
    MAX_REPOSITORIES,
    (value) => value.toLowerCase(),
    errors,
  );
  const patterns = parseList(
    input.protectedBranches,
    'protected_branches',
    PATTERN_RE,
    'pattern_invalid',
    MAX_PATTERNS,
    (value) => value,
    errors,
  );
  const criteria = mergeCriteria(input, errors);
  if (errors.length > 0) return { ok: false, errors };
  return {
    ok: true,
    settings: {
      repositories,
      protected_branches: patterns,
      pr_draft_default: input.prDraftDefault,
      ...(criteria === null ? {} : { merge_criteria: criteria }),
      ...(input.separateDuties === true ? { separate_duties: true } : {}),
      ...(input.unsignedCommits === true ? { unsigned_commits: true } : {}),
      ...(input.fixedTasks !== undefined && Object.keys(input.fixedTasks).length > 0
        ? { fixed_tasks: input.fixedTasks }
        : {}),
    },
  };
}

/** The merge fields of the input with their defaults (nothing set: no rule). */
export function mergeValues(input: SettingsInput) {
  return {
    verdicts: input.mergeVerdicts ?? 0,
    profile: input.mergeVerdictProfile ?? 'review',
    approvals: input.mergeApprovals ?? 0,
    green: input.mergeChecksGreen ?? false,
    separate: input.separateDuties ?? false,
  };
}

/** The merge criteria of the input, null when none is set (module comment). */
function mergeCriteria(input: SettingsInput, errors: FieldError[]): MergeCriteria | null {
  const verdicts = input.mergeVerdicts ?? 0;
  const approvals = input.mergeApprovals ?? 0;
  const profile = (input.mergeVerdictProfile ?? 'review').trim() || 'review';
  for (const value of [verdicts, approvals]) {
    if (!Number.isSafeInteger(value) || value < 0) {
      errors.push({ field: 'merge_criteria', line: 0, code: 'count_invalid', value: String(value) });
    }
  }
  if (!PROFILE_RE.test(profile))
    errors.push({ field: 'merge_criteria', line: 0, code: 'profile_invalid', value: profile });
  const green = input.mergeChecksGreen === true;
  if (verdicts === 0 && approvals === 0 && !green && profile === 'review') return null;
  return { passed_verdicts: verdicts, verdict_profile: profile, checks_green: green, github_approvals: approvals };
}

/** The form input for stored settings. */
export function toInput(settings: WorkgroupSettings): SettingsInput {
  return {
    repositories: settings.repositories.join('\n'),
    protectedBranches: settings.protected_branches.join('\n'),
    prDraftDefault: settings.pr_draft_default,
    mergeVerdicts: settings.merge_criteria?.passed_verdicts ?? 0,
    mergeVerdictProfile: settings.merge_criteria?.verdict_profile ?? 'review',
    mergeChecksGreen: settings.merge_criteria?.checks_green ?? false,
    mergeApprovals: settings.merge_criteria?.github_approvals ?? 0,
    separateDuties: settings.separate_duties ?? false,
    unsignedCommits: settings.unsigned_commits ?? false,
    fixedTasks: settings.fixed_tasks ?? {},
  };
}

const LOWER_REPO_RE = /^[a-z0-9-]{1,39}\/[a-z0-9._-]{1,100}$/;

/** A body exactly as `contracts/events/settings.workgroup.json` allows it, else null. */
export function checkBody(body: unknown): WorkgroupSettings | null {
  if (!isRecord(body)) return null;
  const keys = Object.keys(body)
    .filter((key) => !OPTIONAL_KEYS.includes(key))
    .sort();
  if (keys.join(',') !== 'pr_draft_default,protected_branches,repositories') return null;
  const { repositories, protected_branches: patterns, pr_draft_default: draft } = body;
  const criteria = 'merge_criteria' in body ? checkCriteria(body.merge_criteria) : undefined;
  if (criteria === null) return null;
  const separate = body.separate_duties;
  if (separate !== undefined && typeof separate !== 'boolean') return null;
  const unsigned = body.unsigned_commits;
  if (unsigned !== undefined && typeof unsigned !== 'boolean') return null;
  const fixed = 'fixed_tasks' in body ? checkFixedTasks(body.fixed_tasks) : undefined;
  if (fixed === null) return null;
  const list = (value: unknown, re: RegExp, max: number): value is string[] =>
    Array.isArray(value) && value.length <= max && value.every((item) => typeof item === 'string' && re.test(item));
  if (!list(repositories, LOWER_REPO_RE, MAX_REPOSITORIES) || !list(patterns, PATTERN_RE, MAX_PATTERNS)) return null;
  if (typeof draft !== 'boolean') return null;
  return {
    repositories,
    protected_branches: patterns,
    pr_draft_default: draft,
    ...(criteria === undefined ? {} : { merge_criteria: criteria }),
    ...(separate === undefined ? {} : { separate_duties: separate }),
    ...(unsigned === undefined ? {} : { unsigned_commits: unsigned }),
    ...(fixed === undefined ? {} : { fixed_tasks: fixed }),
  };
}

/** `fixed_tasks` as the contract allows it (lower-case `owner/name` → task ID, at most 500), else null. */
function checkFixedTasks(value: unknown): Readonly<Record<string, string>> | null {
  if (!isRecord(value)) return null;
  const entries = Object.entries(value);
  if (entries.length > MAX_REPOSITORIES) return null;
  const valid = entries.every(([repo, task]) => LOWER_REPO_RE.test(repo) && isUuid7(task));
  return valid ? (value as Record<string, string>) : null;
}

const isCount = (value: unknown): boolean => Number.isSafeInteger(value) && (value as number) >= 0;

/** `merge_criteria` as the contract allows it, else null. */
function checkCriteria(value: unknown): MergeCriteria | null {
  if (!isRecord(value) || !Object.keys(value).every((key) => CRITERIA_KEYS.includes(key))) return null;
  const {
    passed_verdicts: verdicts,
    verdict_profile: profile,
    checks_green: green,
    github_approvals: approvals,
  } = value;
  if (verdicts !== undefined && !isCount(verdicts)) return null;
  if (approvals !== undefined && !isCount(approvals)) return null;
  if (profile !== undefined && (typeof profile !== 'string' || !PROFILE_RE.test(profile))) return null;
  if (green !== undefined && typeof green !== 'boolean') return null;
  return value as MergeCriteria;
}

export type Current =
  | { readonly status: 'none' }
  | {
      readonly status: 'set';
      readonly seq: number;
      readonly ts: string;
      readonly id: string;
      readonly settings: WorkgroupSettings;
      readonly author: string;
    }
  | { readonly status: 'invalid'; readonly seq: number; readonly ts: string; readonly id: string };

const NONE: Current = { status: 'none' };

/** The signed order (`ts`, then the event ID) of a header as one text: `ts` of a verified header has one fixed length,
 *  so comparing these texts compares the pairs. */
const orderKey = (ts: string, id: string): string => `${ts} ${id}`;

/** The signed order of a `Current` (`orderKey`; the empty text, before every event, when none). */
export const orderOf = (current: Current): string =>
  current.status === 'none' ? '' : orderKey(current.ts, current.id);

/** True when the signed `ts` is at most the hub's request window (`WINDOW_SECONDS`) after `receivedAt`, the time the
 *  hub received the event; an event without one (a frame of the live stream, or this browser's own event read back
 *  after the save) is bounded by `arrived`, this browser's clock when the event arrived, instead; a time that does not
 *  parse is not in time. */
export function signedInTime(ts: unknown, receivedAt: string | null, arrived: number): boolean {
  try {
    return parseTime(ts) <= (receivedAt === null ? arrived : parseTime(receivedAt)) + WINDOW_SECONDS * 1000;
  } catch {
    return false;
  }
}

/** A checked `settings.workgroup` entry signed in time (`signedInTime`): a frame of the live stream is measured against
 *  the time the reader stored it (`arrivedAt`), which never moves, so an event left out stays left out when this
 *  browser's clock goes on; an entry stored without that time is measured against the clock of this read. */
const counts = (entry: EventEntry): boolean =>
  entry.header!.kind === KIND && signedInTime(entry.header!.ts, entry.receivedAt, entry.arrivedAt ?? Date.now());

const currentOf = memoize((scope: ScopeEvents): Current => {
  let newest: Current = NONE;
  for (const entry of scope.entries.values()) {
    if (entry.status !== 'verified' || !counts(entry)) continue;
    const ts = entry.header!.ts as string;
    const id = entry.header!.id as string;
    if (orderKey(ts, id) <= orderOf(newest)) continue;
    const settings = checkBody(entry.body);
    newest =
      settings === null
        ? { status: 'invalid', seq: entry.scopeSeq, ts, id }
        : { status: 'set', seq: entry.scopeSeq, ts, id, settings, author: entry.header!.author as string };
  }
  return newest;
});

/** The newest verified `settings.workgroup` event of `wg` in the store (module comment; stable per scope state). */
export const selectCurrent =
  (wg: string) =>
  (state: StoreState): Current => {
    const scope = state.events[wg];
    return scope === undefined ? NONE : currentOf(scope);
  };

/** The latest signed `ts` of the scope's checked `settings.workgroup` events, also of one sealed under an epoch this
 *  user holds no key of (`locked`): a new event is signed after it (module comment); null when there is none. */
const newestTsOf = memoize((scope: ScopeEvents): string | null => {
  let newest: string | null = null;
  for (const entry of scope.entries.values()) {
    if ((entry.status !== 'verified' && entry.status !== 'locked') || !counts(entry)) continue;
    const ts = entry.header!.ts as string;
    if (newest === null || ts > newest) newest = ts;
  }
  return newest;
});

/** Settings of a `Current` (the defaults when none or invalid). */
export const settingsOf = (current: Current): WorkgroupSettings =>
  current.status === 'set' ? current.settings : DEFAULTS;

/** A refused save with a catalog code. */
export class SettingsError extends Error {
  readonly code: string;

  constructor(code: string) {
    super(code);
    this.name = 'SettingsError';
    this.code = code;
  }
}

function refuse(code: string): never {
  throw new SettingsError(code);
}

/** Seals and sends the settings (module comment) and reads them into the store (not after a sign-out); returns the
 *  signed order of the own event (`orderOf`). */
export async function saveSettings(
  context: TasksContext,
  input: {
    readonly org: string;
    readonly wg: string;
    readonly settings: WorkgroupSettings;
    readonly base: string;
    readonly overwrite?: boolean;
  },
): Promise<string> {
  const { store } = context;
  const generation = store.generation;
  const { userId, identity } = store.getState().me;
  const entry = orgEntry(store.getState().orgs, input.org);
  if (userId === null || identity === null) refuse('unauthorized');
  if (entry.blocked !== null) refuse(entry.blocked.code);
  const log = entry.log ?? refuse('log_empty');
  if (!log.state.canWriteWg(userId, input.wg)) refuse('forbidden');
  if (checkBody(input.settings) === null) refuse('params_invalid');
  const current = selectCurrent(input.wg)(store.getState());
  if (!input.overwrite && orderOf(current) > input.base) refuse('settings_conflict');
  const epoch = log.state.epoch(WG, input.wg);
  const key = entry.keys.get(epochKey(WG, input.wg, epoch)) ?? refuse('epoch_stale');
  const scope = store.getState().events[input.wg];
  const newest = scope === undefined ? null : newestTsOf(scope);
  const clock = context.now();
  const latest = newest === null ? null : parseTime(newest);
  if (latest !== null && latest >= clock + WINDOW_SECONDS * 1000) refuse('time_skew');
  const now = latest === null ? clock : Math.max(clock, latest + 1);
  const id = uuid7(now);
  const ts = formatTime(now);
  const header = newHeader({
    id,
    org: input.org,
    scope: WG,
    scope_id: input.wg,
    epoch,
    author: userId,
    kind: KIND,
    ts,
    lh: log.head.seq,
    wg: input.wg,
  });
  const event = await sealEvent(key, header, bodyJson(input.settings), identity.sig.privateKey);
  const answer = await context.client.request('POST', '/v1/events', { body: { events: [{ event }] } });
  const result = isRecord(answer) && Array.isArray(answer.results) ? answer.results[0] : undefined;
  if (!isRecord(result) || result.id !== header.id || !Number.isSafeInteger(result.scope_seq)) {
    throw new HubError('unavailable', 200);
  }
  // an answer after a sign-out writes nothing into the next person's store
  if (store.generation !== generation) return orderKey(ts, id);
  await publishConstraints(context, input.wg, input.settings, result.scope_seq as number, id);
  await context.ingest(input.org, input.wg, [{ scope_seq: result.scope_seq as number, received_at: null, event }]);
  return orderKey(ts, id);
}

/** The publication of the merge constraints of `settings` (`PUT /v1/workgroups/{wg}/merge-constraints`, ADR-1316
 *  D-7): the settings event's `scope_seq` and ID, every criterion named with its default. */
export function constraintsBody(settings: WorkgroupSettings, scopeSeq: number, eventId: string | null) {
  const criteria = settings.merge_criteria ?? {};
  return {
    scope_seq: scopeSeq,
    event_id: eventId,
    merge_criteria: {
      passed_verdicts: criteria.passed_verdicts ?? 0,
      verdict_profile: criteria.verdict_profile ?? 'review',
      checks_green: criteria.checks_green ?? false,
      github_approvals: criteria.github_approvals ?? 0,
    },
    separate_duties: settings.separate_duties ?? false,
    protected_branches: [...settings.protected_branches],
  };
}

/** Publishes the merge constraints of the settings just saved to the hub, which keeps them for its own merges
 *  (ADR-1316 D-7); true when the hub took them. A refusal (a newer settings event meanwhile, an older hub) never undoes
 *  the save; until a person saves the settings again, the workgroup has no current kept constraints and its finished
 *  links wait `constraints_unjudged` (ADR-1660, amendment of 2026-12-19; WP-29a). No device publishes them (KONZEPT
 *  E-88). */
export async function publishConstraints(
  context: TasksContext,
  wg: string,
  settings: WorkgroupSettings,
  scopeSeq: number,
  eventId: string,
): Promise<boolean> {
  try {
    await context.client.request('PUT', `/v1/workgroups/${wg}/merge-constraints`, {
      body: constraintsBody(settings, scopeSeq, eventId),
    });
    return true;
  } catch {
    return false;
  }
}
