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

/** Rows of one page (`agent_hub.records.lists.PAGE`), findings of one record (`MAX_FINDINGS`), lanes of a review
 *  (`MAX_LANES`) and complete passes (`MAX_PASSES`). */
export const PAGE = 50;
export const MAX_FINDINGS = 50;
export const MAX_LANES = 8;
export const MAX_PASSES = 5;
/** Records at the head in the answer of the pull request: one review record of each of the two runs and the newest of
 *  each of the five other kinds (`head_records`, `contracts/api/pull.response.json` `maxItems`). */
export const HEAD_RECORDS = 7;
/** Blockers of a stored decision (the CHECK of `hub.core_pull_decision.blockers`). */
export const MAX_BLOCKERS = 64;

export interface ReviewFacts {
  readonly run: 1 | 2;
  readonly passes: number;
  /** The model number of each lane, in lane order. */
  readonly models: readonly string[];
  readonly counts: Readonly<Record<FindingClass, number>>;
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

/** A record in an answer ("Shapes"). */
export interface PullRecord {
  readonly id: string;
  readonly number: number;
  readonly kind: RecordKind;
  readonly head_sha: string;
  /** Null for a record of the hub (`closing`, `notice`). */
  readonly session_id: string | null;
  readonly task_id: string | null;
  readonly at: string;
  /** Null for every kind but `review`. */
  readonly review: ReviewFacts | null;
  /** The facts of a local CI record; null or absent for every other kind. */
  readonly local_ci?: LocalCiFacts | null;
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
}

/** The stored decision of a pull request (`decision` of `contracts/api/pull.response.json`, served only while the
 *  hub's switches `pull_decision_read` and `e93_agent_db_authority` are on; ADR-1869). The page reads only these
 *  fields; the others of the answer (`assessed_sha`, `rule_version`, the times of its facts, `covers`) are not shown. */
export interface Decision {
  readonly verdict: Verdict;
  readonly blockers: readonly string[];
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

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const SHA = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/;
const MODEL = /^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$/;
const REPO = /^[A-Za-z0-9_.-]{1,100}\/[A-Za-z0-9_.-]{1,100}$/;
/** The most characters of a blocker of the stored decision the page shows (the contract asks a non-empty text). */
const CODE_MAX = 128;

export const isUuid = (value: unknown): value is string => typeof value === 'string' && UUID.test(value);
export const isSha = (value: unknown): value is string => typeof value === 'string' && SHA.test(value);
const isTime = (value: unknown): value is string => typeof value === 'string' && !Number.isNaN(Date.parse(value));
const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const isNumber = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) > 0;
const isId = (value: unknown): value is string | null => value === null || isUuid(value);
const among = <T extends string>(list: readonly T[], value: unknown): value is T =>
  typeof value === 'string' && (list as readonly string[]).includes(value);

function isReview(value: unknown): value is ReviewFacts {
  if (!isRecord(value) || !(value.run === 1 || value.run === 2)) return false;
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

export function isPullRecord(value: unknown): value is PullRecord {
  if (!isRecord(value) || !isUuid(value.id) || !isNumber(value.number) || !among(RECORD_KINDS, value.kind))
    return false;
  if (!isSha(value.head_sha) || !isId(value.session_id) || !isId(value.task_id) || !isTime(value.at)) return false;
  // the facts of a local CI record only on one; absent or null from a hub before them, and the page then names only
  // who gave it
  const local = value.local_ci;
  if (local !== null && local !== undefined && (value.kind !== 'local_ci' || !isLocalCi(local))) return false;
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
    isSha(value.head_sha) &&
    isTime(value.assessed_at) &&
    typeof value.on_head === 'boolean' &&
    // a stored `merge` has no blocker (the CHECK of `hub.core_pull_decision`)
    (value.verdict !== 'merge' || value.blockers.length === 0)
  );
}

export const isPullCounts = (value: unknown): value is PullCounts =>
  isRecord(value) && isCount(value.open_blockers) && isCount(value.todos_left);

/** The findings in the page's order: merge blockers first, then the to-dos, then the hints; each class by position. */
export function blockersFirst(findings: readonly Finding[]): Finding[] {
  return [...findings].sort(
    (a, b) => FINDING_CLASSES.indexOf(a.class) - FINDING_CLASSES.indexOf(b.class) || a.position - b.position,
  );
}

/** Whether `todo` was left by the pull request `repo#number` (its pull request of origin), compared without case; a
 *  pull request without a named repository is no match. */
export const leftBy = (todo: Todo, repo: string, number: number): boolean =>
  todo.pull !== null &&
  todo.pull.repo !== null &&
  todo.pull.number === number &&
  todo.pull.repo.toLowerCase() === repo.toLowerCase();
