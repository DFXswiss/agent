// The forms of merge requests, merge grants and the merge freeze as the hub serves them (ADR-1660; the clients' side in
// contracts/changes/HUB-MERGE-REQUESTS.md; the twin of `agent_platform/mergerequests.py`). Nothing here decides: a
// state, a reason or a right is the hub's, and a value out of form is refused as a whole (`HubError('unavailable')` at
// the call). Fields the client does not read are kept, because the hub's schemas of ADR-1660 are not final yet.
import { isRecord } from '../registry';

export const LIVE_STATES = ['queued', 'running'] as const;
export const ENDED_STATES = ['merged', 'refused', 'failed', 'cancelled'] as const;
export const REQUEST_STATES = [...LIVE_STATES, ...ENDED_STATES] as const;
export type RequestState = (typeof REQUEST_STATES)[number];
export const ACTORS = ['user', 'hub'] as const;
export const ORIGINS = ['api', 'auto_merge', 'merge_order', 'coordinator'] as const;
/** The release bases of ADR-1660 section 1: a request into one and a grant for one are confirmed as a release. */
export const RELEASE_BASES: readonly string[] = ['staging', 'main'];

/** The reasons the hub names (ADR-1660 sections 2, 4, 6 and 7); each has words in de and en (`merge.reason.<code>`).
 *  Any other code is "another reason" with the code on request. */
export const REASONS = [
  'no_grant',
  'stale_head',
  'base_mismatch',
  'not_open',
  'frozen',
  'duplicate',
  'idempotency_mismatch',
  'rights_lost',
  'grant_revoked',
  'policy_changed',
  'assessment_failed',
  'assessment_unavailable',
  'executor_unavailable',
  'attempts_exhausted',
  'cancelled',
] as const;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;
const SHA = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/;
const CODE = /^[a-z][a-z0-9_]{0,39}$/;
const REPO = /^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}$/;
const BRANCH = /^[A-Za-z0-9._/-]{1,255}$/;
/** An idempotency key of ADR-1660 section 2. */
export const KEY = /^[A-Za-z0-9_-]{8,64}$/;
const NUMBER_MAX = 2 ** 31 - 1;

const isId = (value: unknown): value is string => typeof value === 'string' && UUID.test(value);
const isTime = (value: unknown): value is string => typeof value === 'string' && TIME.test(value);
export const isSha = (value: unknown): value is string => typeof value === 'string' && SHA.test(value);
const isCode = (value: unknown): value is string => typeof value === 'string' && CODE.test(value);
export const isBranch = (value: unknown): value is string => typeof value === 'string' && BRANCH.test(value);
const isRepo = (value: unknown): value is string => typeof value === 'string' && REPO.test(value);
const isNumber = (value: unknown): value is number =>
  Number.isSafeInteger(value) && (value as number) >= 1 && (value as number) <= NUMBER_MAX;
const orNull = <T>(value: unknown, check: (item: unknown) => item is T): boolean => value === null || check(value);
const oneOf = <T extends string>(list: readonly T[], value: unknown): value is T =>
  typeof value === 'string' && (list as readonly string[]).includes(value);

/** A merge request (ADR-1660 section 2). */
export interface MergeRequest {
  readonly id: string;
  readonly repo: string;
  readonly number: number;
  readonly base: string;
  readonly head_sha: string;
  readonly actor_kind: (typeof ACTORS)[number];
  readonly actor_id: string | null;
  readonly origin: (typeof ORIGINS)[number];
  readonly state: RequestState;
  readonly reason: string | null;
  readonly cancel_requested: boolean;
  readonly created_at: string;
  readonly updated_at: string;
  readonly merge_sha: string | null;
}

export function isMergeRequest(value: unknown): value is MergeRequest {
  if (!isRecord(value)) return false;
  const actor = value.actor_kind;
  return (
    isId(value.id) &&
    isRepo(value.repo) &&
    isNumber(value.number) &&
    isBranch(value.base) &&
    isSha(value.head_sha) &&
    oneOf(ACTORS, actor) &&
    // a person's request names the person, the hub's names none
    (actor === 'user' ? isId(value.actor_id) : value.actor_id === null) &&
    oneOf(ORIGINS, value.origin) &&
    oneOf(REQUEST_STATES, value.state) &&
    orNull(value.reason, isCode) &&
    typeof value.cancel_requested === 'boolean' &&
    isTime(value.created_at) &&
    isTime(value.updated_at) &&
    orNull(value.merge_sha, isSha) &&
    // only a merged request names its merge commit
    (value.merge_sha === null || value.state === 'merged')
  );
}

/** One transition of a request's decision history (the audit `pr.merge_request`, ADR-1660 section 4). */
export interface MergeEvent {
  readonly at: string;
  readonly state: RequestState;
  readonly actor_kind: (typeof ACTORS)[number];
  readonly actor_id: string | null;
  readonly reason: string | null;
  readonly attempt: number | null;
}

export function isMergeEvent(value: unknown): value is MergeEvent {
  if (!isRecord(value)) return false;
  const actor = value.actor_kind;
  return (
    isTime(value.at) &&
    oneOf(REQUEST_STATES, value.state) &&
    oneOf(ACTORS, actor) &&
    (actor === 'user' ? isId(value.actor_id) : value.actor_id === null) &&
    orNull(value.reason, isCode) &&
    (value.attempt === null || value.attempt === undefined || Number.isSafeInteger(value.attempt))
  );
}

/** A merge grant (ADR-1660 section 1): one person, one repository, one base. */
export interface MergeGrant {
  readonly id: string;
  readonly person_id: string;
  readonly repo: string;
  readonly base: string;
  readonly release: boolean;
  readonly until: string | null;
  readonly set_by: string;
  readonly set_at: string;
  readonly revoked_by: string | null;
  readonly revoked_at: string | null;
}

export function isMergeGrant(value: unknown): value is MergeGrant {
  if (!isRecord(value)) return false;
  return (
    isId(value.id) &&
    isId(value.person_id) &&
    isRepo(value.repo) &&
    isBranch(value.base) &&
    typeof value.release === 'boolean' &&
    // a release grant names only a release base, and a release base needs a release grant
    value.release === RELEASE_BASES.includes(value.base) &&
    orNull(value.until, isTime) &&
    isId(value.set_by) &&
    isTime(value.set_at) &&
    orNull(value.revoked_by, isId) &&
    orNull(value.revoked_at, isTime) &&
    (value.revoked_by === null) === (value.revoked_at === null)
  );
}

/** The merge freeze of an organization (ADR-1660 section 6). */
export interface MergeFreeze {
  readonly frozen: boolean;
  readonly reason: string | null;
  readonly set_by: string | null;
  readonly set_at: string | null;
}

export function isMergeFreeze(value: unknown): value is MergeFreeze {
  if (!isRecord(value) || typeof value.frozen !== 'boolean') return false;
  const reason = value.reason ?? null;
  return (
    (reason === null || (typeof reason === 'string' && reason.length >= 1 && reason.length <= FREEZE_REASON_MAX)) &&
    orNull(value.set_by ?? null, isId) &&
    orNull(value.set_at ?? null, isTime)
  );
}

/** The longest reason of a freeze (`merge_freeze.reason` of ADR-1660 section 6). */
export const FREEZE_REASON_MAX = 200;

/** Whether a request still waits or runs (the live progress reads it again). */
export const isLive = (request: Pick<MergeRequest, 'state'>): boolean =>
  (LIVE_STATES as readonly string[]).includes(request.state);

/** The words key of a reason: its own, or "another reason" for a code the client has no words for. */
export const reasonKey = (code: string): string =>
  (REASONS as readonly string[]).includes(code) ? `merge.reason.${code}` : 'merge.reason.other';

/** Whether `base` is a release base (ADR-1660 section 1): only a confirmation of the person, never a decision. */
export const isReleaseBase = (base: string): boolean => RELEASE_BASES.includes(base);
