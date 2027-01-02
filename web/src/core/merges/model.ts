// The forms of merge requests, merge grants and the merge freeze as the hub serves them (ADR-1660; the clients' side in
// contracts/changes/HUB-MERGE-REQUESTS.md; the twin of `agent_platform/mergerequests.py`). Nothing here decides: a
// state, a reason or a right is the hub's, and a value out of form is refused as a whole (`HubError('unavailable')` at
// the call). Fields the client does not read are kept, so a later field of the hub breaks no client; the hub's
// contract is contracts/changes/ADR-1660.md.
import { isRecord } from '../registry';

export const LIVE_STATES = ['queued', 'running'] as const;
export const ENDED_STATES = ['merged', 'refused', 'failed', 'cancelled'] as const;
export const REQUEST_STATES = [...LIVE_STATES, ...ENDED_STATES] as const;
export type RequestState = (typeof REQUEST_STATES)[number];
export const ACTORS = ['user', 'hub'] as const;
/** `release`: the merge request the release approval of DFXswiss/agent created (ADR-1821 section 5).
 * `records_outside`: the hub asked it for a pull request outside the core repositories (switch
 * `pull_records_outside_hub`, `agent_hub.records.outside_merge`).
 * `owner`: the hub asked it for a finished pull request of a person whose pull requests it merges at once and that no
 * task links (`agent_hub.automerge.unlinked`). */
export const ORIGINS = [
  'api',
  'auto_merge',
  'merge_order',
  'coordinator',
  'release',
  'records_outside',
  'owner',
] as const;
/** The release bases of ADR-1660 section 1: a request into one and a grant for one are confirmed as a release. */
export const RELEASE_BASES: readonly string[] = ['staging', 'main'];

/** The reasons the hub names (ADR-1660 sections 2, 4, 6 and 7); each has words in de and en (`merge.reason.<code>`).
 *  Any other code is "another reason" with the code on request. */
export const REASONS = [
  'no_grant',
  'not_merge_manager',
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
  'branch_protected',
  'checks_not_green',
  'approvals_missing',
  'assessment_unavailable',
  'switch_off',
  'order_ended',
  'opt_out',
  'task_closed',
  'no_merge_account',
  'link_conditions',
  // a merge owner's pull request (ADR-695, addendum of 2026-12-29)
  'link_opened',
  'owner_changed',
  'review_rule_changed',
  'pull_unknown',
  // the release of a pull request whose ID the hub has not read yet (ADR-1153, `PUT …/merge-release`)
  'pull_unread',
  'lease_expired',
  'facts_pending',
  // the GitHub approval of a release (ADR-1821 section 7)
  'github_approval_pending',
  'review_not_connected',
  'review_no_access',
  'review_refused',
  'review_stale',
  'review_invalid',
  'review_unreachable',
  'review_facts_missing',
  'review_unanswered',
  // the merge of a person's own account did not happen (ADR-3726)
  'act_not_connected',
  'act_no_access',
  'act_refused',
  'act_stale',
  'act_invalid',
  'act_unclear',
  'act_unanswered',
  'act_unconfirmed',
  'enqueued',
  'writer_unavailable',
  'read_failed',
  'unclear',
  'github_refused',
  // ADR-1759 section 3: GitHub refused a merge that changes a workflow file for the missing `workflows` permission
  'workflows_permission_missing',
  // KONZEPT E-93: a refusal that may hide a merge waits for the hub's own facts, then ends refused or failed
  'merge_unconfirmed',
  'merge_unconfirmed_workflows',
  'not_found',
  'attempts_exhausted',
  'cancelled',
  // ADR-1660 section 4: a request that only waited, ended for the merge a person asked for
  'superseded',
  // ADR-1660 section 4: the hub takes the base in before the merge, the waits and then the ends
  'base_taking',
  'base_place',
  'base_session',
  'base_unread',
  'base_unconfirmed',
  'base_rounds',
  'base_unwritable',
  'base_unverified',
  'base_refused',
  'base_unknown',
  'base_occupied',
  'base_unsent',
  'base_lost',
  // ADR-1821: the release of DFXswiss/agent into main
  'release_approval_required',
  'release_unapproved',
  'release_untrusted',
  'release_expired',
  'release_stale',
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

/** What a request with the reason `base_place` waits for (contracts/changes/MERGE-REQUEST-PLACE.md): the pull request
 *  that goes first and since when, since when this one waits and when its turn comes at the latest. */
export interface WaitsBehind {
  readonly number: number;
  readonly since: string;
  readonly waits_since: string;
  readonly turn_by: string;
}

const isWaitsBehind = (value: unknown): value is WaitsBehind =>
  isRecord(value) &&
  isNumber(value.number) &&
  isTime(value.since) &&
  isTime(value.waits_since) &&
  isTime(value.turn_by);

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
  /** Only while it waits behind another pull request. */
  readonly waits_behind?: WaitsBehind;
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
    (actor === 'user' ? isId(value.actor_id) : (value.actor_id ?? null) === null) &&
    oneOf(ORIGINS, value.origin) &&
    oneOf(REQUEST_STATES, value.state) &&
    orNull(value.reason ?? null, isCode) &&
    typeof (value.cancel_requested ?? false) === 'boolean' &&
    isTime(value.created_at) &&
    isTime(value.updated_at) &&
    (value.waits_behind === undefined || isWaitsBehind(value.waits_behind)) &&
    orNull(value.merge_sha ?? null, isSha) &&
    // only a merged request names its merge commit
    ((value.merge_sha ?? null) === null || value.state === 'merged')
  );
}

/** The audit action of a request's transitions (ADR-1660 section 4, `contracts/audit/pr.merge_request.json`). */
export const AUDIT_ACTION = 'pr.merge_request';

/** One transition of a request's decision history: an audit row `pr.merge_request`. */
export interface MergeEvent {
  readonly at: string;
  readonly event: string;
  readonly state: RequestState;
  readonly origin: (typeof ORIGINS)[number];
  /** `user` for a person, else the hub's own kind of actor (`hub`). */
  readonly actorKind: string;
  readonly actorId: string | null;
  readonly reason: string | null;
  readonly attempts: number;
}

/** The transition of an audit row `pr.merge_request`, or null for a row out of the contract's form. */
export function eventOfAuditRow(row: unknown): MergeEvent | null {
  if (!isRecord(row) || row.action !== AUDIT_ACTION || !isRecord(row.detail)) return null;
  const { detail } = row;
  const actor = row.actor_kind;
  const actorId = row.actor_id ?? null;
  const attempts = detail.attempts;
  const ok =
    isTime(row.at) &&
    isCode(actor) &&
    // a person's transition names the person
    (actor === 'user' ? isId(actorId) : orNull(actorId, isId)) &&
    isCode(detail.event) &&
    oneOf(REQUEST_STATES, detail.state) &&
    oneOf(ORIGINS, detail.origin) &&
    orNull(detail.reason ?? null, isCode) &&
    Number.isSafeInteger(attempts) &&
    (attempts as number) >= 0;
  if (!ok) return null;
  return {
    at: row.at as string,
    event: detail.event as string,
    state: detail.state as RequestState,
    origin: detail.origin as (typeof ORIGINS)[number],
    actorKind: actor as string,
    actorId: actorId as string | null,
    reason: (detail.reason as string | null | undefined) ?? null,
    attempts: attempts as number,
  };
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
    value.release === isReleaseBase(value.base) &&
    orNull(value.until ?? null, isTime) &&
    isId(value.set_by) &&
    isTime(value.set_at) &&
    orNull(value.revoked_by ?? null, isId) &&
    orNull(value.revoked_at ?? null, isTime) &&
    ((value.revoked_by ?? null) === null) === ((value.revoked_at ?? null) === null)
  );
}

/** The merge freeze of an organization (ADR-1660 section 6): on or off, who set it and when; it holds no text.
 *  `can_manage`: whether the reader may set it, an admin or a merge manager (the hub's answer; absent on a hub
 *  before the merge-manager right). */
export interface MergeFreeze {
  readonly frozen: boolean;
  readonly set_by: string | null;
  readonly set_at: string | null;
  readonly can_manage?: boolean;
}

/** The hub's `can_manage` is absent or a boolean, never another value. */
export const isCanManage = (value: unknown): boolean => value === undefined || typeof value === 'boolean';

export function isMergeFreeze(value: unknown): value is MergeFreeze {
  if (!isRecord(value) || typeof value.frozen !== 'boolean') return false;
  return orNull(value.set_by ?? null, isId) && orNull(value.set_at ?? null, isTime) && isCanManage(value.can_manage);
}

/** A merge manager of an organization: a person who sets merge grants and the freeze beside its admins, a right
 *  an admin gives and ends (the owner's decision of 2026-12-18, amending ADR-1660); ended, never deleted. */
export interface MergeManager {
  readonly id: string;
  readonly person_id: string;
  readonly set_by: string;
  readonly set_at: string;
  readonly ended_by: string | null;
  readonly ended_at: string | null;
}

export function isMergeManager(value: unknown): value is MergeManager {
  if (!isRecord(value)) return false;
  const endedBy = value.ended_by ?? null;
  const endedAt = value.ended_at ?? null;
  return (
    isId(value.id) &&
    isId(value.person_id) &&
    isId(value.set_by) &&
    isTime(value.set_at) &&
    orNull(endedBy, isId) &&
    orNull(endedAt, isTime) &&
    // an end names its time
    (endedBy === null || endedAt !== null)
  );
}

/** Whether a request still waits or runs (the live progress reads it again). */
export const isLive = (request: Pick<MergeRequest, 'state'>): boolean =>
  (LIVE_STATES as readonly string[]).includes(request.state);

/** The rules of the hub's assessment (`agent_hub.mergepolicy.assess`): the blockers of the stored decision, and the
 *  reasons of a request the assessment refused; each has words as the reasons above. */
export const RULES = [
  'closed',
  'waits_for',
  'earlier_open',
  'no_change_yet',
  'draft',
  'fork',
  'release_base',
  'base_not_allowed',
  'draft_hold',
  'guard',
  'review1',
  'review2',
  'merge_blockers',
  'checks',
  'checks_without_ci',
  'migrations',
  'not_mergeable',
  'changes_requested',
  'pr_text',
  'merge_criteria',
  'protected_path',
  'rules_mixed',
  'rules_release',
  'files_unread',
  'merge_method',
  'approvals',
  'named_checks',
  'quiet_time',
  'not_admin',
  'release_head',
  'release_reviews',
  'release_gate',
  'stage',
  'facts',
  'decision_contradictory',
] as const;

/** The prefix of a reason that names a protection rule the hub does not know (`agent_hub.automerge.release_hold`). */
const RULE = 'rule_';

/** The words key of a reason: its own, or "another reason" for a code the client has no words for. */
export const reasonKey = (code: string): string =>
  (REASONS as readonly string[]).includes(code) || (RULES as readonly string[]).includes(code)
    ? `merge.reason.${code}`
    : code.startsWith(RULE)
      ? 'merge.reason.unknown_rule'
      : 'merge.reason.other';

/** The values of those words: the type of the unknown protection rule. */
export const reasonValues = (code: string): Record<string, string> =>
  code.startsWith(RULE) ? { rule: code.slice(RULE.length) } : {};

/** A release base, compared in lower case as the hub compares it (`agent_hub.merging.is_release`). */
export const isReleaseBase = (base: string): boolean => RELEASE_BASES.includes(base.toLowerCase());
