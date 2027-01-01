// The shapes of the records of a pull request and the to-dos of a task in the web client
// (docs/platform/pull-request-records.md, "Shapes"; the twin of `agent_hub.records.lists` and the `api()` of the rows of
// `agent_hub.records.store`). Every answer of the hub is checked against them before a page shows it; an answer of
// another form is refused as a whole (`unavailable`), never shown in part.
//
// The closed lists are those of the hub, in its order: a value the hub adds is added here in the same change of the
// shared contract.
import { isRecord } from '../registry';

/** `hub.pull_record.kind`. */
export const RECORD_KINDS = ['review', 'local_ci', 'visual_review', 'release', 'closing', 'notice'] as const;
export type RecordKind = (typeof RECORD_KINDS)[number];

/** `hub.pull_record.codes` of a closing and a notice record (`agent_hub.records.lists.RECORD_CODES`), which the page
 *  words from its catalog (`records.code.<code>`). */
export const RECORD_CODES = [
  'finished',
  'review1_carried',
  'review2_carried',
  'told',
  'started',
  'gave_up',
  'waits_for_person',
  'review2_model',
  'closed',
  'waits_for',
] as const;
export type RecordCode = (typeof RECORD_CODES)[number];
/** Codes of one record at most (`MAX_CODES`). */
export const MAX_CODES = 3;

/** `hub.pull_finding.class`, in the order the page shows them: merge blockers first. */
export const FINDING_CLASSES = ['merge_blocker', 'task_todo', 'hint'] as const;
export type FindingClass = (typeof FINDING_CLASSES)[number];

/** `hub.pull_finding.harm`: what a merge blocker makes worse. */
export const HARMS = ['build', 'regression', 'security', 'data', 'money', 'rule', 'false_rule'] as const;
export type Harm = (typeof HARMS)[number];

/** `hub.task_todo_item.origin` and `.state`. */
export const TODO_ORIGINS = ['order', 'review', 'person', 'session'] as const;
export type TodoOrigin = (typeof TODO_ORIGINS)[number];
export const TODO_STATES = ['open', 'done', 'dropped'] as const;
export type TodoState = (typeof TODO_STATES)[number];

/** The verdicts of the stored decision (`hub.core_pull_decision.verdict`, ADR-1869). */
export const VERDICTS = ['merge', 'person', 'wait', 'blocked', 'unknown', 'ended'] as const;
export type Verdict = (typeof VERDICTS)[number];

/** Every code the hub writes into the blockers of the stored decision (`hub.core_pull_decision.blockers`) stands in one of
 *  two lists; `tests/platform/hub/evaluation/test_page_words.py` fails when the hub knows a code neither has, or a language
 *  has no words for one.
 *
 *  The rules the assessment takes from auto-merge with the same predicate (`agent_hub.automerge.conditions.CHECKS`): the
 *  same code means the same, so they are said in auto-merge's words (`pulls.auto-merge.reason.<code>`). */
export const AUTO_MERGE_BLOCKERS = [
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
  'checks',
  'migrations',
  'not_mergeable',
  'changes_requested',
  'pr_text',
  'protected_path',
  'rules_release',
  'merge_method',
  'approvals',
  'named_checks',
  'quiet_time',
] as const;
/** The codes with words of their own (`records.decision.blocker.<code>`): the gates and failures of
 *  `agent_hub.evaluation.decide` and the rules only the assessment has (`agent_hub.mergepolicy.assess.RULES`).
 *  `merge_criteria` is one of them because it also stands for criteria the hub does not check (`decide.gates`), which
 *  auto-merge's words do not say, and `rules_mixed` because the assessment names unknown changed files so as well, which
 *  auto-merge calls `files_unread`. */
export const DECISION_BLOCKERS = [
  'rules_mixed',
  'frozen',
  'assessment_unavailable',
  'assessment_failed',
  'decision_contradictory',
  'merge_criteria',
  'release_head',
  'release_reviews',
  'release_gate',
  'checks_without_ci',
  'stage',
  'facts',
  'merge_blockers',
] as const;

/** The key of a blocker's words; a code in neither list is shown with its code (`{code}`). */
export const blockerWords = (code: string): string =>
  among(AUTO_MERGE_BLOCKERS, code)
    ? `pulls.auto-merge.reason.${code}`
    : `records.decision.blocker.${among(DECISION_BLOCKERS, code) ? code : 'other'}`;

/** The holds of a pull request outside the core repositories with words of their own (`records.hold.reason.<code>`):
 *  what `agent_hub.records.outside_merge` names beside the rules of the assessment, and `not_admin`, which no merge
 *  order lifts there. */
export const OUTSIDE_HOLDS = [
  'not_admin',
  'person',
  'asked',
  'opt_out',
  'no_checks',
  'base_moved',
  'base_unread',
  'out_of_scope',
  'ready_refused',
  'light_refused',
] as const;

/** The key of the words of such a hold; every other code reads as a blocker of the stored decision. */
export const holdWords = (code: string): string =>
  among(OUTSIDE_HOLDS, code) ? `records.hold.reason.${code}` : blockerWords(code);

/** Rows of one page (`agent_hub.records.lists.PAGE`), findings of one record (`MAX_FINDINGS`), lanes of a review
 *  (`MAX_LANES`) and complete passes (`MAX_PASSES`). */
export const PAGE = 50;
export const MAX_FINDINGS = 50;
export const MAX_LANES = 8;
export const MAX_PASSES = 5;
/** Records at the head in the answer of the pull request: one review record of each of the two runs, one release record
 *  of each of its two types and the newest of each of the four other kinds (`head_records`,
 *  `contracts/api/pull.response.json` `maxItems`). */
export const HEAD_RECORDS = 8;
/** `hub.pull_record.release_type` and `.release_outcome` (kind `release`), and the most findings a release record
 *  counts (`agent_hub.records.lists.MAX_RELEASE_FINDINGS`). */
export const RELEASE_TYPES = ['release_review', 'security_review'] as const;
export type ReleaseType = (typeof RELEASE_TYPES)[number];
export const RELEASE_OUTCOMES = ['pass', 'fail'] as const;
export type ReleaseOutcome = (typeof RELEASE_OUTCOMES)[number];
export const MAX_RELEASE_FINDINGS = 1000;
/** Blockers of a stored decision (the CHECK of `hub.core_pull_decision.blockers`). */
export const MAX_BLOCKERS = 64;

/** What proved that a head only takes the base branch in or changes only CSV files, and leaves the pull request's own
 *  change as it was but for Markdown files in conflict (`hub.pull_record_comparison.proof`, ADR-2930, ADR-3588), and why
 *  a review lapsed at a new head (`.reason`). */
export const CARRY_PROOFS = ['patch', 'lists'] as const;
export type CarryProof = (typeof CARRY_PROOFS)[number];
export const CARRY_REASONS = [
  'own_commit',
  'other_branch',
  'too_many',
  'own_change',
  'too_large',
  'unreadable',
  'retargeted',
] as const;
export type CarryReason = (typeof CARRY_REASONS)[number];

/** The review a record carried over to a later head comes from: its record, the head that was reviewed and the proof. */
export interface Carried {
  readonly record_id: string;
  readonly head_sha: string;
  readonly proof: CarryProof;
}

/** The hub's comparison of a head with the head a review names (`review_carry` of the pull request's answer): `proof`
 *  when the review stays valid, else the `reason` it lapsed. */
export interface ReviewCarry {
  readonly run: 1 | 2;
  readonly reviewed_head: string;
  readonly record_id: string;
  readonly proof: CarryProof | null;
  readonly reason: CarryReason | null;
  readonly at: string;
}

export interface ReviewFacts {
  readonly run: 1 | 2;
  readonly passes: number;
  /** The model number of each lane, in lane order. */
  readonly models: readonly string[];
  readonly counts: Readonly<Record<FindingClass, number>>;
  /** Of a review carried over; null for a review of the head itself, absent from a hub before ADR-2930. */
  readonly carried?: Carried | null;
}

/** `hub.pull_record.ci_outcomes`: the result of one job of a local CI record. */
export const CI_OUTCOMES = ['pass', 'fail', 'error', 'timeout', 'not_applicable'] as const;
export type CiOutcome = (typeof CI_OUTCOMES)[number];
/** `hub.pull_record.ci_omitted`. */
export const CI_OMITTED = ['markdown', 'readme', 'guard_docs'] as const;
/** Jobs of one local CI record (`agent_hub.records.lists.MAX_JOBS`). */
export const MAX_JOBS = 32;

export interface CiJob {
  readonly id: string;
  readonly result: CiOutcome;
  readonly exit_code: number;
  readonly duration_ms: number;
  readonly timeout_ms: number;
}

/** The facts of a local CI record (`local_ci` of a record, docs/platform/pull-request-records.md, "The local CI
 *  record"). */
export interface LocalCiFacts {
  readonly base_sha: string;
  readonly ran_at: string;
  readonly runner_version: number | null;
  readonly private: boolean;
  readonly omitted: (typeof CI_OMITTED)[number] | null;
  /** Whether every job passed as the report's check counts it. */
  readonly passed: boolean;
  readonly counts: Readonly<Record<CiOutcome, number>>;
  readonly jobs: readonly CiJob[];
}

/** `hub.pull_record.visual_result` and the limits of a visual review record (`agent_hub.records.lists`). */
export const VISUAL_RESULTS = ['approved', 'rejected'] as const;
export type VisualResult = (typeof VISUAL_RESULTS)[number];
export const MAX_VISUAL_DEFECTS = 50;
export const MAX_VISUAL_FILES = 100;

/** The clear facts of a visual review record: the reviewed head whose code reviews it carries, its result, its defects
 *  and the number and digest of the changed baselines (their paths stay sealed). */
export interface VisualFacts {
  readonly base_sha: string;
  readonly result: VisualResult;
  readonly defects: number;
  readonly files: number;
  readonly digest: string;
}

/** A record in an answer ("Shapes"). */
export interface PullRecord {
  readonly id: string;
  readonly number: number;
  readonly kind: RecordKind;
  readonly head_sha: string;
  /** Null for a record of the hub (`closing`, `notice`); set for a session's notice. */
  readonly session_id: string | null;
  readonly task_id: string | null;
  readonly at: string;
  /** Null for every kind but `review`. */
  readonly review: ReviewFacts | null;
  /** The facts of a local CI record; null or absent for every other kind. */
  readonly local_ci?: LocalCiFacts | null;
  /** The codes of a closing or notice record; null (or absent, from an older hub) for every other kind and for a
   *  record written without codes. */
  readonly codes?: readonly RecordCode[] | null;
  /** The GitHub login a person-wait names (codes `waits_for`, `waits_for_person`). */
  readonly login?: string | null;
  /** Null for every kind but `release`; absent in an answer of a hub before it. */
  readonly release?: ReleaseFacts | null;
  /** Only for `visual_review`; null or absent (an older hub) for every other kind. */
  readonly visual?: VisualFacts | null;
}

/** The clear facts of a release record: its type, outcome, count of findings and the base branch the hub keeps. */
export interface ReleaseFacts {
  readonly type: ReleaseType;
  readonly outcome: ReleaseOutcome;
  readonly findings: number;
  readonly base: string;
}

/** A finding in an answer ("Shapes"). */
export interface Finding {
  readonly record_id: string;
  readonly position: number;
  readonly class: FindingClass;
  /** Only for a merge blocker. */
  readonly harm: Harm | null;
  readonly todo_id: string | null;
}

/** A pull request a to-do names, by `owner/name` as the route names it; `repo` null when the hub does not name the
 *  repository (`contracts/ops/objects.json` `task_todo`), then the pull request is shown by its number alone. */
export interface TodoPull {
  readonly repo: string | null;
  readonly number: number;
}

export interface TodoDone extends TodoPull {
  readonly head_sha: string;
  readonly session_id: string | null;
  readonly by: string | null;
}

/** A to-do in an answer ("Shapes"). */
export interface Todo {
  readonly id: string;
  readonly task_id: string;
  readonly position: number;
  readonly origin: TodoOrigin;
  readonly record_id: string | null;
  readonly finding_position: number | null;
  /** The pull request of origin (a review's to-do). */
  readonly pull: TodoPull | null;
  readonly session_id: string | null;
  readonly created_by: string | null;
  readonly created_at: string;
  readonly state: TodoState;
  readonly state_at: string;
  /** Null unless done. */
  readonly done: TodoDone | null;
  readonly dropped_by: string | null;
  /** For a to-do of origin `order`, the ID of the event `task.todo` the task's creation stored as its text; null for
   *  every other origin. The hub adds it to the list answer with DFXswiss/agent#2412: absent from a hub before it, and
   *  then an order's to-do has no text (`core/records/sealed.ts` `boundText`). */
  readonly text_event_id?: string | null;
}

/** The stored decision of a pull request (`decision` of `contracts/api/pull.response.json`, served only while the
 *  hub's switches `pull_decision_read` and `e93_agent_db_authority` are on; ADR-1869). The page reads only these
 *  fields; the others of the answer (`assessed_sha`, `rule_version`, the times of its facts, `covers`) are not shown. */
export interface Decision {
  readonly verdict: Verdict;
  readonly blockers: readonly string[];
  /** How many blockers the hub stores, when a read asked for the first ones only; absent when `blockers` holds all. */
  readonly blockers_total?: number;
  readonly head_sha: string;
  readonly assessed_at: string;
  /** True only when the decision is of the head of the same answer. */
  readonly on_head: boolean;
}

/** The counts the hub keeps for a pull request (`hub.core_pull`). */
export interface PullCounts {
  readonly open_blockers: number;
  readonly todos_left: number;
}

/** Who can merge a pull request outside the core repositories the hub holds (`agent_hub.records.outside_merge.merger`). */
export const MERGERS = ['person', 'hub'] as const;

/** Why the hub does not merge the head of a pull request outside the core repositories, and who can: a person, or the
 *  hub once nothing is open any more; `at` is the hub's build that says so. */
export interface PullHold {
  readonly reason: string;
  readonly merged_by: (typeof MERGERS)[number];
  readonly at: string;
}

/** The hub's row of a pull request outside the core repositories (`pull` of the first page of its records,
 *  `hub.pull_record_pull`): its head and task as the device named them at its creation or push, and its counts. */
export interface PullRecordPull {
  readonly repo: string;
  readonly number: number;
  readonly head_sha: string;
  readonly task_id: string;
  readonly counts: PullCounts;
  readonly created_at: string;
  readonly updated_at: string;
  /** Null while the hub holds nothing; absent from an older hub. */
  readonly hold?: PullHold | null;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const SHA = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/;
const MODEL = /^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$/;
const REPO = /^[A-Za-z0-9_.-]{1,100}\/[A-Za-z0-9_.-]{1,100}$/;
const LOGIN = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}$/;
/** The most characters of a blocker of the stored decision the page shows (the contract asks a non-empty text). */
const CODE_MAX = 128;

export const isUuid = (value: unknown): value is string => typeof value === 'string' && UUID.test(value);
export const isSha = (value: unknown): value is string => typeof value === 'string' && SHA.test(value);
export const isTime = (value: unknown): value is string =>
  typeof value === 'string' && !Number.isNaN(Date.parse(value));
const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const isNumber = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) > 0;
const isId = (value: unknown): value is string | null => value === null || isUuid(value);
const among = <T extends string>(list: readonly T[], value: unknown): value is T =>
  typeof value === 'string' && (list as readonly string[]).includes(value);

const isCarried = (value: unknown): value is Carried =>
  isRecord(value) && isUuid(value.record_id) && isSha(value.head_sha) && among(CARRY_PROOFS, value.proof);

export const isReviewCarry = (value: unknown): value is ReviewCarry =>
  isRecord(value) &&
  (value.run === 1 || value.run === 2) &&
  isSha(value.reviewed_head) &&
  isUuid(value.record_id) &&
  isTime(value.at) &&
  // exactly one of the two (the CHECK `pull_record_comparison_outcome`)
  (value.proof === null
    ? among(CARRY_REASONS, value.reason)
    : among(CARRY_PROOFS, value.proof) && value.reason === null);

function isReview(value: unknown): value is ReviewFacts {
  if (!isRecord(value) || !(value.run === 1 || value.run === 2)) return false;
  if (!(value.carried === undefined || value.carried === null || isCarried(value.carried))) return false;
  if (!Number.isSafeInteger(value.passes) || (value.passes as number) < 1 || (value.passes as number) > MAX_PASSES)
    return false;
  const models = value.models;
  if (!Array.isArray(models) || models.length < 1 || models.length > MAX_LANES) return false;
  if (!models.every((model) => typeof model === 'string' && MODEL.test(model))) return false;
  const counts = value.counts;
  return isRecord(counts) && FINDING_CLASSES.every((name) => isCount(counts[name]));
}

const JOB = /^[a-z0-9][a-z0-9-]{0,62}$/;

function isCiJob(value: unknown): value is CiJob {
  return (
    isRecord(value) &&
    typeof value.id === 'string' &&
    JOB.test(value.id) &&
    among(CI_OUTCOMES, value.result) &&
    Number.isSafeInteger(value.exit_code) &&
    isCount(value.duration_ms) &&
    isNumber(value.timeout_ms)
  );
}

function isLocalCi(value: unknown): value is LocalCiFacts {
  if (!isRecord(value) || !isSha(value.base_sha) || !isTime(value.ran_at)) return false;
  if (!(value.runner_version === null || isCount(value.runner_version))) return false;
  if (typeof value.private !== 'boolean' || typeof value.passed !== 'boolean') return false;
  if (!(value.omitted === null || among(CI_OMITTED, value.omitted))) return false;
  const counts = value.counts;
  if (!isRecord(counts) || !CI_OUTCOMES.every((name) => isCount(counts[name]))) return false;
  const jobs = value.jobs;
  return Array.isArray(jobs) && jobs.length <= MAX_JOBS && jobs.every(isCiJob);
}

/** The codes of a record: absent or null, or one to `MAX_CODES` distinct codes of the catalog, only on a closing or
 *  notice record. */
function isCodes(kind: unknown, value: unknown): boolean {
  if (value === undefined || value === null) return true;
  if (kind !== 'closing' && kind !== 'notice') return false;
  if (!Array.isArray(value) || value.length < 1 || value.length > MAX_CODES) return false;
  return new Set(value).size === value.length && value.every((code) => among(RECORD_CODES, code));
}

const isLogin = (value: unknown): boolean =>
  value === undefined || value === null || (typeof value === 'string' && LOGIN.test(value));

function isRelease(value: unknown): value is ReleaseFacts {
  if (!isRecord(value) || !among(RELEASE_TYPES, value.type) || !among(RELEASE_OUTCOMES, value.outcome)) return false;
  if (!isCount(value.findings) || (value.findings as number) > MAX_RELEASE_FINDINGS) return false;
  if (value.outcome === 'pass' && value.findings !== 0) return false;
  return typeof value.base === 'string' && value.base.length > 0 && value.base.length <= 255;
}

const DIGEST = /^[0-9a-f]{64}$/;
const VISUAL_KEYS = ['base_sha', 'defects', 'digest', 'files', 'result'];

function isVisual(value: unknown, head: unknown): value is VisualFacts {
  if (!isRecord(value) || Object.keys(value).length !== VISUAL_KEYS.length) return false;
  if (!VISUAL_KEYS.every((key) => key in value)) return false;
  if (!isSha(value.base_sha) || value.base_sha === head || !among(VISUAL_RESULTS, value.result)) return false;
  if (!isCount(value.defects) || (value.defects as number) > MAX_VISUAL_DEFECTS) return false;
  if (!isNumber(value.files) || (value.files as number) > MAX_VISUAL_FILES) return false;
  // an approval names no defect, a rejection at least one (the CHECK `pull_record_visual_approval`)
  if (typeof value.digest !== 'string' || !DIGEST.test(value.digest)) return false;
  return (value.result === 'approved') === (value.defects === 0);
}

const isAbsent = (value: unknown): boolean => value === null || value === undefined;

export function isPullRecord(value: unknown): value is PullRecord {
  if (!isRecord(value) || !isUuid(value.id) || !isNumber(value.number) || !among(RECORD_KINDS, value.kind))
    return false;
  if (!isSha(value.head_sha) || !isId(value.session_id) || !isId(value.task_id) || !isTime(value.at)) return false;
  // the facts of a local CI record only on one; absent or null from a hub before them, and the page then names only
  // who gave it
  const local = value.local_ci;
  if (local !== null && local !== undefined && (value.kind !== 'local_ci' || !isLocalCi(local))) return false;
  if (!isCodes(value.kind, value.codes) || !isLogin(value.login)) return false;
  // a hub before the release record names no `release`; a release record of a newer hub always names its facts
  const release = value.release;
  const named = release !== undefined && release !== null;
  if (value.kind === 'release' ? release !== undefined && !isRelease(release) : named) return false;
  if (value.kind === 'visual_review' ? !isVisual(value.visual, value.head_sha) : !isAbsent(value.visual)) return false;
  return value.kind === 'review' ? isReview(value.review) : value.review === null;
}

export function isFinding(value: unknown): value is Finding {
  if (!isRecord(value) || !isUuid(value.record_id) || !isNumber(value.position)) return false;
  if ((value.position as number) > MAX_FINDINGS || !among(FINDING_CLASSES, value.class) || !isId(value.todo_id))
    return false;
  // a merge blocker names its harm, no other class has one
  return value.class === 'merge_blocker' ? among(HARMS, value.harm) : value.harm === null || value.harm === undefined;
}

const isPull = (value: unknown): value is TodoPull =>
  isRecord(value) &&
  (value.repo === null || (typeof value.repo === 'string' && REPO.test(value.repo))) &&
  isNumber(value.number);

function isDone(value: unknown): value is TodoDone {
  return (
    isPull(value) &&
    isRecord(value) &&
    isSha(value.head_sha) &&
    isId(value.session_id) &&
    isId(value.by) &&
    // a session of the task or a person marked it
    (value.session_id !== null || value.by !== null)
  );
}

export function isTodo(value: unknown): value is Todo {
  if (!isRecord(value) || !isUuid(value.id) || !isUuid(value.task_id) || !isNumber(value.position)) return false;
  if (!among(TODO_ORIGINS, value.origin) || !among(TODO_STATES, value.state)) return false;
  if (!isId(value.record_id) || !(value.finding_position === null || isNumber(value.finding_position))) return false;
  if (!(value.pull === null || isPull(value.pull)) || !isId(value.session_id) || !isId(value.created_by)) return false;
  if (!isTime(value.created_at) || !isTime(value.state_at) || !isId(value.dropped_by)) return false;
  // the text's event of an order (absent from a hub before DFXswiss/agent#2412), never one of another origin
  const textEvent = value.text_event_id;
  if (textEvent !== undefined && !(isId(textEvent) && (textEvent === null || value.origin === 'order'))) return false;
  // `done` exactly for a done to-do, `dropped_by` exactly for a dropped one
  if (value.state === 'done' ? !isDone(value.done) : value.done !== null) return false;
  return value.state === 'dropped' ? value.dropped_by !== null : value.dropped_by === null;
}

export function isDecision(value: unknown): value is Decision {
  return (
    isRecord(value) &&
    among(VERDICTS, value.verdict) &&
    Array.isArray(value.blockers) &&
    value.blockers.length <= MAX_BLOCKERS &&
    value.blockers.every((code) => typeof code === 'string' && code.length > 0 && code.length <= CODE_MAX) &&
    (value.blockers_total === undefined ||
      (isCount(value.blockers_total) &&
        value.blockers_total >= value.blockers.length &&
        value.blockers_total <= MAX_BLOCKERS)) &&
    isSha(value.head_sha) &&
    isTime(value.assessed_at) &&
    typeof value.on_head === 'boolean' &&
    // a stored `merge` has no blocker (the CHECK of `hub.core_pull_decision`)
    (value.verdict !== 'merge' || value.blockers.length === 0)
  );
}

export const isPullCounts = (value: unknown): value is PullCounts =>
  isRecord(value) && isCount(value.open_blockers) && isCount(value.todos_left);

const HOLD_REASON = /^[a-z][a-z0-9_:]{0,58}$/;
const isPullHold = (value: unknown): value is PullHold =>
  isRecord(value) &&
  typeof value.reason === 'string' &&
  HOLD_REASON.test(value.reason) &&
  among(MERGERS, value.merged_by) &&
  isTime(value.at);

export const isPullRecordPull = (value: unknown): value is PullRecordPull =>
  isRecord(value) &&
  typeof value.repo === 'string' &&
  REPO.test(value.repo) &&
  isNumber(value.number) &&
  isSha(value.head_sha) &&
  isUuid(value.task_id) &&
  isPullCounts(value.counts) &&
  isTime(value.created_at) &&
  isTime(value.updated_at) &&
  (value.hold === undefined || value.hold === null || isPullHold(value.hold));

/** `hub.pull_note.class` (ADR-2925): the classes of a finding and a measurement. */
export const NOTE_CLASSES = [...FINDING_CLASSES, 'measurement'] as const;
export type NoteClass = (typeof NOTE_CLASSES)[number];

/** A note of a task about a pull request by its clear facts (`note_facts` of `contracts/ops/objects.json`); its text is
 *  the event with `ref` = `id` of the workgroup `wg_id`. */
export interface PullNote {
  readonly id: string;
  readonly wg_id: string;
  readonly class: NoteClass;
  readonly head_sha: string;
  readonly session_id: string;
  readonly task_id: string;
  readonly at: string;
}

export const isPullNote = (value: unknown): value is PullNote =>
  isRecord(value) &&
  isUuid(value.id) &&
  isUuid(value.wg_id) &&
  among(NOTE_CLASSES, value.class) &&
  isSha(value.head_sha) &&
  isUuid(value.session_id) &&
  isUuid(value.task_id) &&
  isTime(value.at);

/** Whether `todo` was left by the pull request `repo#number` (its pull request of origin), compared without case; a
 *  pull request without a named repository is no match. */
export const leftBy = (todo: Todo, repo: string, number: number): boolean =>
  todo.pull !== null &&
  todo.pull.repo !== null &&
  todo.pull.number === number &&
  todo.pull.repo.toLowerCase() === repo.toLowerCase();
