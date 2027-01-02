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
//   is the request window or more ahead of this browser's clock), names the digest of its merge constraints in the
//   signed header field `ref` (`constraintsRef`; the hub sets the constraints of the event only for a publication with
//   that digest), and sends it with `POST /v1/events`. `base` is the signed order the form started from: when a newer event arrived
//   meanwhile the save is refused with `settings_conflict` unless `overwrite` is set (the concurrent-edit warning of
//   section 8.1). The own event is read back through the reader at the position the hub gave it; the save returns its
//   signed order, its `scope_seq` and the outcome of the publication of its merge constraints.
// - The merge constraints of the settings (criteria, separate duties, protected branches) go to the hub in the clear,
//   with the `scope_seq` and the ID of the settings event they mirror (`PUT /v1/workgroups/{wg}/merge-constraints`,
//   ADR-1316 D-7; no device publishes them, KONZEPT E-88). While the hub does not hold those of exactly its newest
//   settings event, it merges nothing for the workgroup, so a publication that failed is always an outcome of its own
//   (`Publication`) and never passes for a save that is complete:
//   - `publishConstraints`: the publication, asked again a few times after a failure that may pass (the request is
//     idempotent for one event and its values); saveSettings runs it after every save.
//   - `publishNewest`: publishes the constraints of the newest settings again, without a new settings event.
//   - `loadConstraints`: what the hub says about the constraints it keeps (`ConstraintsState`).
//   - `loadCompared`: the same for the settings page, which also compares constraints the hub calls current with the
//     settings this browser holds of that event (`keptDiffers`); on a difference a writer publishes the held ones, so
//     the hub disputes the kept ones and stops the workgroup's merges until the settings are saved again.
import { toHex } from '../encoding/bytes';
import { bodyJson, canonical } from '../encoding/json';
import { isUuid7, uuid7 } from '../encoding/ids';
import { formatTime, parseTime } from '../encoding/time';
import { newHeader, sealEvent } from '../crypto/event';
import { sha256 } from '../crypto/subtle';
import { TRANSIENT_CODES } from '../jobs';
import { epochKey, WG } from '../log/state';
import { WINDOW_SECONDS } from '../net/responseCheck';
import { HubError, unverified } from '../net/signedFetch';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import { memoize } from '../store/selectors';
import type { EventEntry, ScopeEvents } from '../store/slices/events';
import type { StoreState } from '../store/store';
import { pullEvents, type TasksContext } from '../tasks/pull';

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

/** Whether the hub took the merge constraints; if not, why: a reason of `PUBLICATION_REASONS` or a catalog code. */
export type Publication = { readonly published: true } | { readonly published: false; readonly reason: string };

/** The outcome of a publication with the `scope_seq` of the settings event it was for (0: the defaults of a workgroup
 *  without one); null when the hub did not even say which event is its newest. */
export interface PublicationOf {
  readonly scopeSeq: number | null;
  readonly publication: Publication;
}

/** A stored settings event: its signed order (`orderOf`), its position, and whether its constraints are published. */
export interface Saved extends PublicationOf {
  readonly order: string;
  readonly scopeSeq: number;
}

/** Seals and sends the settings and publishes their merge constraints (module comment), and reads the own event into
 *  the store (not after a sign-out). It resolves once the event is stored, also when the publication failed. */
export async function saveSettings(
  context: TasksContext,
  input: {
    readonly org: string;
    readonly wg: string;
    readonly settings: WorkgroupSettings;
    readonly base: string;
    readonly overwrite?: boolean;
  },
): Promise<Saved> {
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
    ref: await constraintsRef(input.settings),
  });
  const event = await sealEvent(key, header, bodyJson(input.settings), identity.sig.privateKey);
  const answer = await context.client.request('POST', '/v1/events', { body: { events: [{ event }] } });
  const result = isRecord(answer) && Array.isArray(answer.results) ? answer.results[0] : undefined;
  if (!isRecord(result) || result.id !== header.id || !Number.isSafeInteger(result.scope_seq)) {
    throw new HubError('unavailable', 200);
  }
  const scopeSeq = result.scope_seq as number;
  const saved = { order: orderKey(ts, id), scopeSeq };
  if (store.generation !== generation) return { ...saved, publication: { published: false, reason: 'unauthorized' } };
  const publication = await publishConstraints(context, input.wg, input.settings, scopeSeq, id);
  // an answer after a sign-out writes nothing into the next person's store
  if (store.generation === generation) {
    await context.ingest(input.org, input.wg, [{ scope_seq: scopeSeq, received_at: null, event }]);
  }
  return { ...saved, publication };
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

/** The signed header field `ref` of the settings event of `settings`: `mc1:` and the SHA-256, in hex, of the canonical
 *  JSON of their merge constraints in the form of the publication (`constraintsBody` without the event's `scope_seq`
 *  and ID). The hub sets the constraints of the event only for a publication with exactly this digest (twin of
 *  `agent_platform.wgsettings.constraints_ref`). */
export async function constraintsRef(settings: WorkgroupSettings): Promise<string> {
  const { merge_criteria, separate_duties, protected_branches } = constraintsBody(settings, 0, null);
  return `mc1:${toHex(await sha256(canonical({ merge_criteria, separate_duties, protected_branches })))}`;
}

/** Why constraints are not published, beside the codes of the error catalog: the hub's reasons of its `409 conflict`
 *  (`detail.reason`), and `settings_unread`: this browser holds no readable settings of exactly the hub's newest
 *  settings event, so it has nothing it may publish for it. */
export const PUBLICATION_REASONS = [
  'settings_stale',
  'constraints_mismatch',
  'not_settings_author',
  'constraints_not_of_event',
  'settings_event_unbound',
  'settings_unread',
] as const;

/** The pauses before a publication is asked again after a failure that may pass, in ms: one per further attempt. */
export const PUBLISH_PAUSES: readonly number[] = [500, 1500];
/** The longest pause a `Retry-After` may ask for, in ms: a longer one ends the publication with its failure. */
const PUBLISH_WAIT_MS = 5000;
/** How long one attempt may take, in ms, before it counts as lost. */
const PUBLISH_ATTEMPT_MS = 8000;

const constraintsPath = (wg: string): string => `/v1/workgroups/${encodeURIComponent(wg)}/merge-constraints`;

/** The reason of a refused publication: the hub's own one, else the catalog code. */
function publicationReason(failure: unknown): string {
  if (!(failure instanceof HubError)) return 'unavailable';
  const reason = isRecord(failure.detail) ? failure.detail.reason : undefined;
  return PUBLICATION_REASONS.find((known) => known === reason) ?? failure.code;
}

/** One attempt of the publication, given up after `PUBLISH_ATTEMPT_MS` as an unreachable hub. */
async function putConstraints(context: TasksContext, wg: string, body: unknown): Promise<void> {
  const attempt = new AbortController();
  const timer = setTimeout(() => attempt.abort(), PUBLISH_ATTEMPT_MS);
  try {
    await context.client.request('PUT', constraintsPath(wg), { body, signal: attempt.signal });
  } catch (failure) {
    if (attempt.signal.aborted) throw new HubError('unavailable', 0);
    throw failure;
  } finally {
    clearTimeout(timer);
  }
}

/** Publishes the merge constraints of the settings event `scopeSeq`/`eventId` (0 and null: the defaults of a workgroup
 *  without one) to the hub, which keeps them for its own merges (module comment). A failure that may pass is asked
 *  again after `pauses`, or after the hub's longer `Retry-After`; an answer that does not verify is final, whatever its
 *  status (`unverified`), and nothing is asked again after a sign-out. */
export async function publishConstraints(
  context: TasksContext,
  wg: string,
  settings: WorkgroupSettings,
  scopeSeq: number,
  eventId: string | null,
  pauses: readonly number[] = PUBLISH_PAUSES,
): Promise<Publication> {
  const generation = context.store.generation;
  const body = constraintsBody(settings, scopeSeq, eventId);
  for (let attempt = 0; ; attempt += 1) {
    try {
      await putConstraints(context, wg, body);
      return { published: true };
    } catch (failure) {
      const refused = { published: false, reason: publicationReason(failure) } as const;
      const passing =
        failure instanceof HubError &&
        !unverified(failure) &&
        (TRANSIENT_CODES.has(failure.code) || failure.status >= 500);
      if (!passing || attempt >= pauses.length) return refused;
      const wait = Math.max(pauses[attempt]!, (failure.retryAfter ?? 0) * 1000);
      if (wait > PUBLISH_WAIT_MS) return refused;
      await new Promise((resolve) => setTimeout(resolve, wait));
      if (context.store.generation !== generation) return refused;
    }
  }
}

/** The state of the constraints the hub keeps of a workgroup: they mirror its newest settings event (`current`), an
 *  older one or none although settings exist (`stale`), two publications for the newest event differ (`disputed`), or
 *  nothing was ever saved or published (`unpublished`). In every state but `current` the hub merges nothing for it. */
export const CONSTRAINTS_STATES = ['current', 'stale', 'disputed', 'unpublished'] as const;
export type ConstraintsState = (typeof CONSTRAINTS_STATES)[number];

export interface KeptConstraints {
  /** The state the hub answered; null when it named none this client knows. */
  readonly state: ConstraintsState | null;
  /** The `scope_seq` of the newest settings event the hub holds, 0 without one. */
  readonly newestSeq: number;
}

/** The hub's answer about the kept constraints. The state is the hub's own value and is never worked out here from the
 *  rest of the answer (KONZEPT E-101). */
export function parseConstraints(answer: unknown): KeptConstraints {
  if (!isRecord(answer) || !isCount(answer.newest_seq)) throw new HubError('unavailable', 200);
  const state = CONSTRAINTS_STATES.find((known) => known === answer.state) ?? null;
  return { state, newestSeq: answer.newest_seq as number };
}

/** What the hub says about the merge constraints it keeps of the workgroup (`wg:read`). */
export async function loadConstraints(context: TasksContext, wg: string): Promise<KeptConstraints> {
  return parseConstraints(await context.client.request('GET', constraintsPath(wg)));
}

/** Whether the hub's answer about the kept constraints (`answer`, of `GET .../merge-constraints`) names other
 *  constraints for the newest settings event this browser holds of `wg` than its settings hold. Both sides are compared
 *  in the form of the publication (`constraintsBody`: every criterion named with its default, the patterns in their
 *  order), so settings that name no criterion equal kept defaults. False whenever there is nothing to compare: the
 *  settings do not fit the contract, a settings event exists that this browser cannot read, the kept constraints are of
 *  another event, the hub's newest event is another one, or the answer does not name them. Twin of
 *  `agent_platform.wgsettings.kept_differs`. */
export function keptDiffers(context: TasksContext, wg: string, answer: unknown): boolean {
  const state = context.store.getState();
  const scope = state.events[wg];
  const current = selectCurrent(wg)(state);
  if (!isRecord(answer) || !isRecord(answer.constraints) || current.status === 'invalid') return false;
  if (current.status === 'none' && scope !== undefined && newestTsOf(scope) !== null) return false;
  const kept = answer.constraints;
  const seq = current.status === 'none' ? 0 : current.seq;
  const id = current.status === 'none' ? null : current.id;
  if (answer.newest_seq !== seq || kept.scope_seq !== seq || kept.event_id !== id) return false;
  const criteria = kept.merge_criteria ?? {};
  const patterns = kept.protected_branches ?? [];
  if (!isRecord(criteria) || !Array.isArray(patterns)) return false;
  const duties = kept.separate_duties ?? null;
  const named: WorkgroupSettings = {
    ...DEFAULTS,
    merge_criteria: criteria as MergeCriteria,
    protected_branches: patterns as string[],
    ...(duties === null ? {} : { separate_duties: duties as boolean }),
  };
  const theirs = JSON.stringify(constraintsBody(named, seq, id));
  return theirs !== JSON.stringify(constraintsBody(settingsOf(current), seq, id));
}

/** The hub's answer about the kept constraints, compared with the settings this browser holds. */
export interface ComparedConstraints extends KeptConstraints {
  /** The answer the state was read from, for a later `keptDiffers` once the settings are loaded. */
  readonly answer: unknown;
}

/** `loadConstraints`, and constraints the hub calls `current` are compared with the settings this browser holds
 *  (`keptDiffers`). On a difference a `writer` publishes the constraints of the held settings once: the hub then holds
 *  two publications of one event that differ, stops the workgroup's merges and tells the organization's admins, and
 *  the state is read again. It is only ever the hub's answer (KONZEPT E-101), except that `current` with a difference
 *  that stays is no state this client shows (null). */
export async function loadCompared(context: TasksContext, wg: string, writer: boolean): Promise<ComparedConstraints> {
  const path = constraintsPath(wg);
  const first = await context.client.request('GET', path);
  const found = parseConstraints(first);
  if (found.state !== 'current' || !keptDiffers(context, wg, first)) return { ...found, answer: first };
  const current = selectCurrent(wg)(context.store.getState());
  if (writer && current.status === 'none') await publishConstraints(context, wg, DEFAULTS, 0, null, []);
  if (writer && current.status === 'set') {
    await publishConstraints(context, wg, current.settings, current.seq, current.id, []);
  }
  const second = writer ? await context.client.request('GET', path) : first;
  const after = parseConstraints(second);
  const open = after.state === 'current' && keptDiffers(context, wg, second);
  return { ...after, state: open ? null : after.state, answer: second };
}

/** Publishes the constraints of the newest settings again, without a new settings event: those this browser decrypted
 *  for exactly the event the hub holds as the newest, or the defaults for a workgroup without one. Where the newest
 *  settings here (by their signed order) are another event, also after they were pulled again, or are not readable,
 *  nothing is published (`settings_unread`): only a new save settles that. */
export async function publishNewest(context: TasksContext, org: string, wg: string): Promise<PublicationOf> {
  let newestSeq: number;
  try {
    newestSeq = (await loadConstraints(context, wg)).newestSeq;
  } catch (failure) {
    return { scopeSeq: null, publication: { published: false, reason: publicationReason(failure) } };
  }
  return { scopeSeq: newestSeq, publication: await publishHeld(context, org, wg, newestSeq) };
}

/** Publishes the settings this browser holds of the event `newestSeq` (`publishNewest`). */
async function publishHeld(context: TasksContext, org: string, wg: string, newestSeq: number): Promise<Publication> {
  try {
    const read = () => selectCurrent(wg)(context.store.getState());
    const isNewest = (current: Current) => (current.status === 'none' ? 0 : current.seq) === newestSeq;
    if (!isNewest(read())) await pullEvents(context, org, wg, { kinds: [KIND] });
    const current = read();
    if (!isNewest(current) || current.status === 'invalid') return { published: false, reason: 'settings_unread' };
    if (current.status === 'none') return await publishConstraints(context, wg, DEFAULTS, 0, null);
    return await publishConstraints(context, wg, current.settings, current.seq, current.id);
  } catch (failure) {
    return { published: false, reason: publicationReason(failure) };
  }
}
