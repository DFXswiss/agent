// The task at a glance (`GET /v1/tasks/{task}/glance`, `contracts/api/task-glance.response.json`,
// contracts/changes/TASK-GLANCE.md; feature `task_glance`): the task row, its attention record and usage totals, the one
// state word with since when, the last step, what it waits for, the model, the subagents at work, and the pull requests
// of the core repositories the task is responsible for, each with its state, reviews on the current head, CI, merge
// state and, once merged, the stages of its repository's release flow. The hub computes every value from its database
// at request time; the web shows them as answered and computes none of its own (CONTRIBUTING.md "The frontend shows
// what the database holds"); nothing here keeps an answer across loads.
//
// - `glanceOf(value)`: a `glance` of the contract (the checks of the glance's own fields; the task row, attention
//   record are passed on as the hub answered them, the usage totals in the store's form of `taskUsageOf`), else null.
// - `loadTaskGlance`: `GET /v1/tasks/{task}/glance`; null for `404 not_found` (an unknown task, one the user may not
//   read, or a hub whose feature `task_glance` is off).
import { holdOf, type MergeHold } from '../merges/tree';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import type { AttentionRow } from '../store/slices/attention';
import type { TaskRow } from '../store/slices/tasks';
import { type TaskUsage, taskUsageOf } from '../store/slices/usage';

export const GLANCE_STATES = ['working', 'waiting', 'done', 'failed', 'unknown'] as const;
export type GlanceState = (typeof GLANCE_STATES)[number];
/** The words of `state_word` (ADR-4759): `pending` goes on by itself, of `unknown` the hub cannot tell. */
export const GLANCE_WORDS = [...GLANCE_STATES, 'pending'] as const;
export type GlanceWord = (typeof GLANCE_WORDS)[number];
export const PULL_STATES = ['draft', 'open', 'merged', 'closed'] as const;
export type PullState = (typeof PULL_STATES)[number];
export const CI_STATES = ['success', 'failure', 'pending', 'none'] as const;
export type CiState = (typeof CI_STATES)[number];
export const MERGEABLE_STATES = ['clean', 'conflict', 'unknown'] as const;
export type MergeableState = (typeof MERGEABLE_STATES)[number];
export const REVIEW_RESULTS = ['no_defect', 'defects', 'invalid'] as const;
export type ReviewResult = (typeof REVIEW_RESULTS)[number];
export const STAGE_STATES = ['reached', 'outstanding', 'unknown'] as const;
export type StageState = (typeof STAGE_STATES)[number];
export const STAGE_VIAS = ['merge', 'ancestor', 'release_pull'] as const;
export type StageVia = (typeof STAGE_VIAS)[number];
/** Why a stage is unknown (the contract's `stage.reason`). */
export const STAGE_REASONS = [
  'base_not_listed',
  'reader_not_configured',
  'throttled',
  'not_installed',
  'forbidden',
  'alias_unmapped',
  'compare_failed',
  'merge_commit_unknown',
  'history_rewritten',
  'carrier_unknown',
  'not_checked',
] as const;
export type StageReason = (typeof STAGE_REASONS)[number];
export const WAITING_ACTIONS = [
  'answer',
  'approve',
  'connect',
  'assign',
  'model',
  'continue',
  'consent',
  'automatic',
  'retry',
] as const;
export type WaitingAction = (typeof WAITING_ACTIONS)[number];
export const PULL_LINKS = ['operation', 'title'] as const;
export type PullLink = (typeof PULL_LINKS)[number];

export interface GlanceStep {
  readonly operation_id: string;
  readonly type: string;
  readonly state: string;
  readonly at: string;
}

/** Why a `pending` or `unknown` task does not work, and since when. */
export interface GlanceWait {
  readonly cause: string;
  readonly since: string;
}

export interface GlanceWaiting {
  readonly reason: string;
  readonly action: WaitingAction | null;
  readonly operation_id: string | null;
  readonly operation_type: string | null;
  /** The sealed event with the question's or approval's text: the client opens it, the hub cannot. */
  readonly params_event_id: string | null;
  readonly since: string;
}

export interface GlanceReview {
  readonly count: number;
  readonly result: ReviewResult | null;
  readonly head_sha: string | null;
  readonly on_head: boolean;
  readonly done: boolean;
}

export interface GlanceReleasePull {
  readonly number: number;
  readonly url: string;
  readonly state: PullState;
  readonly merged_at: string | null;
}

export interface GlanceStage {
  readonly branch: string;
  readonly state: StageState;
  readonly via: StageVia | null;
  readonly at: string | null;
  readonly reason: StageReason | null;
  readonly release_pull: GlanceReleasePull | null;
  readonly checked_at: string | null;
}

export interface GlanceRevert {
  readonly number: number;
  readonly url: string;
  readonly merged_at: string;
}

export interface GlancePull {
  readonly repo: string;
  readonly alias: string | null;
  readonly number: number;
  readonly title: string;
  readonly url: string;
  readonly author: string;
  readonly state: PullState;
  readonly base: string;
  readonly head: string;
  readonly head_sha: string;
  readonly link: PullLink;
  readonly created_at: string;
  readonly merged_at: string | null;
  readonly closed_at: string | null;
  readonly review1: GlanceReview;
  readonly review2: GlanceReview;
  readonly ci: CiState;
  readonly mergeable: MergeableState;
  readonly merge_ready: boolean;
  /** What the hub's merge waits for although the reviews, the checks and the merge state are clean; null also for a hub
   *  from before the field. */
  readonly merge_hold: MergeHold | null;
  readonly read_at: string;
  readonly reverted_by: GlanceRevert | null;
  readonly stages: readonly GlanceStage[];
}

export interface Glance {
  readonly task: TaskRow;
  readonly attention: AttentionRow | null;
  readonly usage: TaskUsage;
  readonly state: GlanceState;
  /** `state`, with a wait for no person and an unknown task told apart; that of a hub before it is `state`. */
  readonly state_word: GlanceWord;
  readonly wait: GlanceWait | null;
  readonly state_since: string;
  readonly last_step: GlanceStep | null;
  readonly waiting: GlanceWaiting | null;
  readonly model_id: string | null;
  readonly subagents: { readonly active: number; readonly total: number };
  readonly pulls: readonly GlancePull[];
  readonly pulls_total: number;
}

type Check = (value: unknown) => boolean;

const isText: Check = (value) => typeof value === 'string' && value !== '';
const isTime: Check = (value) => isText(value) && !Number.isNaN(Date.parse(value as string));
const isCount: Check = (value) => Number.isSafeInteger(value) && (value as number) >= 0;
const isBool: Check = (value) => typeof value === 'boolean';
const orNull =
  (check: Check): Check =>
  (value) =>
    value === null || check(value);
const oneOf =
  (values: readonly string[]): Check =>
  (value) =>
    values.includes(value as string);

/** A record whose fields pass their checks; extra fields are ignored. */
const shaped =
  (fields: Readonly<Record<string, Check>>): Check =>
  (value) =>
    isRecord(value) && Object.entries(fields).every(([name, check]) => check(value[name]));

/** Also absent: a hub before the field does not send it. */
const orAbsent =
  (check: Check): Check =>
  (value) =>
    value === undefined || check(value);

const isWait = shaped({ cause: isText, since: isTime });
const isStep = shaped({ operation_id: isText, type: isText, state: isText, at: isTime });
const isWaiting = shaped({
  reason: isText,
  action: orNull(oneOf(WAITING_ACTIONS)),
  operation_id: orNull(isText),
  operation_type: orNull(isText),
  params_event_id: orNull(isText),
  since: isTime,
});
const isReview = shaped({
  count: isCount,
  result: orNull(oneOf(REVIEW_RESULTS)),
  head_sha: orNull(isText),
  on_head: isBool,
  done: isBool,
});
const isReleasePull = shaped({
  number: isCount,
  url: isText,
  state: oneOf(PULL_STATES),
  merged_at: orNull(isTime),
});
const isStage = shaped({
  branch: isText,
  state: oneOf(STAGE_STATES),
  via: orNull(oneOf(STAGE_VIAS)),
  at: orNull(isTime),
  reason: orNull(oneOf(STAGE_REASONS)),
  release_pull: orNull(isReleasePull),
  checked_at: orNull(isTime),
});
const isRevert = shaped({ number: isCount, url: isText, merged_at: isTime });
const isPull = shaped({
  repo: isText,
  alias: orNull(isText),
  number: isCount,
  title: (value) => typeof value === 'string',
  url: isText,
  author: isText,
  state: oneOf(PULL_STATES),
  base: isText,
  head: isText,
  head_sha: isText,
  link: oneOf(PULL_LINKS),
  created_at: isTime,
  merged_at: orNull(isTime),
  closed_at: orNull(isTime),
  review1: isReview,
  review2: isReview,
  ci: oneOf(CI_STATES),
  mergeable: oneOf(MERGEABLE_STATES),
  merge_ready: isBool,
  merge_hold: (value) => holdOf(value) !== undefined,
  read_at: isTime,
  reverted_by: orNull(isRevert),
  stages: (value) => Array.isArray(value) && value.every(isStage),
});
const isGlance = shaped({
  task: isRecord,
  attention: orNull(isRecord),
  usage: (value) => taskUsageOf(value) !== null,
  state: oneOf(GLANCE_STATES),
  state_word: orAbsent(oneOf(GLANCE_WORDS)),
  wait: orAbsent(orNull(isWait)),
  state_since: isTime,
  last_step: orNull(isStep),
  waiting: orNull(isWaiting),
  model_id: orNull(isText),
  subagents: shaped({ active: isCount, total: isCount }),
  pulls: (value) => Array.isArray(value) && value.every(isPull),
  pulls_total: isCount,
});

/** A `glance` of the contract, else null (module docstring). */
export function glanceOf(value: unknown): Glance | null {
  if (!isGlance(value)) return null;
  // the wire's `task_usage` (snake_case) as the store keeps it (`TaskUsage`), the one form the client reads
  const glance = value as Record<string, unknown>;
  // each hold as `holdOf` reads it: its numbers as the text the sentences take, null for a hub from before the field
  const pulls = (glance.pulls as readonly Record<string, unknown>[]).map((pull) => ({
    ...pull,
    merge_hold: holdOf(pull.merge_hold)!,
  }));
  const older = { state_word: glance.state, wait: null };
  return { ...older, ...glance, usage: taskUsageOf(glance.usage)!, pulls } as unknown as Glance;
}

const glancePath = (task: string) => `/v1/tasks/${encodeURIComponent(task)}/glance`;

/** The task at a glance; null for `404 not_found`; an answer off the contract is `unavailable`. */
export async function loadTaskGlance(context: RequestsContext, task: string): Promise<Glance | null> {
  let answer: unknown;
  try {
    answer = await context.client.request('GET', glancePath(task));
  } catch (error) {
    if (error instanceof HubError && error.status === 404 && error.code === 'not_found') return null;
    throw error;
  }
  const glance = isRecord(answer) ? glanceOf(answer.glance) : null;
  if (glance === null) throw new HubError('unavailable', 200);
  return glance;
}
