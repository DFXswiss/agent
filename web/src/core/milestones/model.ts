// The objects of milestones as the hub answers them (ADR-1049 section 7, `contracts/api/objects.json`): a milestone
// with the state, the reasons and the figures the hub computed at request time (section 3), a pull request of its
// scope, a linked task and a checklist item. The client computes none of them (CONTRIBUTING.md, "The frontend shows
// what the database holds"): it checks the form of an answer and refuses a malformed one as `unavailable`, never
// repairs it. Titles, goals and item texts are sealed events beside the answer (`sealed.ts`).
import { isUuid7 } from '../encoding/ids';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';

/** The states of section 3, in the order of the rule. */
export const STATES = ['open', 'at_risk', 'overdue', 'reached', 'cancelled'] as const;
export type MilestoneState = (typeof STATES)[number];

/** The reason codes of section 3 (`contracts/enums/milestone-reasons.json`), in their order. */
export const REASONS = ['due_soon', 'pr_closed', 'pr_missing', 'empty', 'prs_open', 'items_open'] as const;
export type Reason = (typeof REASONS)[number];

/** The state of one pull request of a milestone (section 3). */
export const PR_STATES = ['open', 'merged', 'closed', 'missing'] as const;
export type PrState = (typeof PR_STATES)[number];

export interface Target {
  /** `YYYY-MM-DD`. */
  readonly day: string;
  /** `HH:MM` (or with seconds), null: the end of the day. */
  readonly time: string | null;
  readonly zone: string;
}

export interface Figures {
  readonly prs: {
    readonly total: number;
    readonly merged: number;
    readonly open: number;
    readonly closed: number;
    readonly missing: number;
  };
  readonly items: { readonly total: number; readonly done: number };
  readonly tasks: { readonly total: number };
}

/** What is missing of a milestone (the detail's `missing`, section 3): the IDs of its pull-request rows that are not
 *  merged and of its items not done, in the hub's order. */
export interface Missing {
  readonly prs: readonly string[];
  readonly items: readonly string[];
}

export interface Milestone {
  readonly id: string;
  readonly org_id: string;
  readonly wg_id: string | null;
  readonly responsible_id: string;
  readonly target: Target;
  readonly due_at: string;
  readonly state: MilestoneState;
  readonly reasons: readonly Reason[];
  readonly figures: Figures;
  readonly reached_at: string | null;
  readonly cancelled_at: string | null;
  readonly cancelled_by: string | null;
  readonly created_at: string;
  readonly created_by: string;
  readonly updated_at: string;
}

export interface MilestonePr {
  readonly id: string;
  readonly wg_id: string;
  readonly epoch: number;
  readonly tag: string;
  readonly task_id: string;
  readonly state: PrState;
  readonly added_at: string;
  readonly added_by: string;
  readonly session_id: string | null;
  /** The link row as `GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}` answers it; null when `missing`. */
  readonly link: unknown;
}

export interface MilestoneTask {
  readonly id: string;
  readonly task_id: string;
  readonly added_at: string;
  readonly added_by: string;
  readonly session_id: string | null;
}

export interface MilestoneItem {
  readonly id: string;
  readonly position: number;
  readonly done: boolean;
  readonly done_at: string | null;
  readonly done_by: string | null;
  readonly created_at: string;
  readonly created_by: string;
}

/** The hub's counts of the list's `counts`, over the readable milestones within the filters (`wg`, `task`) and the
 *  same for both states and every page: `open`, `at_risk`, `overdue` the ones neither reached nor cancelled by their
 *  state now, `live` all of those, `ended` the reached and cancelled ones, `all` both - the numbers of "Show all {n}",
 *  so the client counts nothing itself. */
export interface Counts {
  readonly open: number;
  readonly at_risk: number;
  readonly overdue: number;
  readonly live: number;
  readonly ended: number;
  readonly all: number;
}

const text = (value: unknown): value is string => typeof value === 'string' && value !== '';
const textOrNull = (value: unknown): boolean => value === null || text(value);
const idOrNull = (value: unknown): boolean => value === null || isUuid7(value);
const count = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const counts = (value: unknown, names: readonly string[]): boolean =>
  isRecord(value) && names.every((name) => count(value[name]));
const oneOf = <T extends string>(list: readonly T[], value: unknown): value is T => list.includes(value as T);
const ids = (value: unknown): boolean => Array.isArray(value) && value.every((id) => isUuid7(id));

function isTarget(value: unknown): value is Target {
  return isRecord(value) && text(value.day) && textOrNull(value.time) && text(value.zone);
}

function isFigures(value: unknown): value is Figures {
  return (
    isRecord(value) &&
    counts(value.prs, ['total', 'merged', 'open', 'closed', 'missing']) &&
    counts(value.items, ['total', 'done']) &&
    counts(value.tasks, ['total'])
  );
}

export const isMissing = (value: unknown): value is Missing => isRecord(value) && ids(value.prs) && ids(value.items);

export function isMilestone(value: unknown): value is Milestone {
  return (
    isRecord(value) &&
    isUuid7(value.id) &&
    isUuid7(value.org_id) &&
    idOrNull(value.wg_id) &&
    isUuid7(value.responsible_id) &&
    isTarget(value.target) &&
    text(value.due_at) &&
    oneOf(STATES, value.state) &&
    Array.isArray(value.reasons) &&
    value.reasons.every((reason) => oneOf(REASONS, reason)) &&
    isFigures(value.figures) &&
    textOrNull(value.reached_at) &&
    textOrNull(value.cancelled_at) &&
    idOrNull(value.cancelled_by) &&
    text(value.created_at) &&
    isUuid7(value.created_by) &&
    text(value.updated_at)
  );
}

export function isMilestonePr(value: unknown): value is MilestonePr {
  return (
    isRecord(value) &&
    isUuid7(value.id) &&
    isUuid7(value.wg_id) &&
    Number.isSafeInteger(value.epoch) &&
    (value.epoch as number) >= 1 &&
    text(value.tag) &&
    isUuid7(value.task_id) &&
    oneOf(PR_STATES, value.state) &&
    text(value.added_at) &&
    isUuid7(value.added_by) &&
    idOrNull(value.session_id) &&
    (value.link === null || isRecord(value.link))
  );
}

export function isMilestoneTask(value: unknown): value is MilestoneTask {
  return (
    isRecord(value) &&
    isUuid7(value.id) &&
    isUuid7(value.task_id) &&
    text(value.added_at) &&
    isUuid7(value.added_by) &&
    idOrNull(value.session_id)
  );
}

export function isMilestoneItem(value: unknown): value is MilestoneItem {
  return (
    isRecord(value) &&
    isUuid7(value.id) &&
    Number.isSafeInteger(value.position) &&
    (value.position as number) >= 1 &&
    typeof value.done === 'boolean' &&
    textOrNull(value.done_at) &&
    idOrNull(value.done_by) &&
    text(value.created_at) &&
    isUuid7(value.created_by)
  );
}

export const isCounts = (value: unknown): value is Counts =>
  counts(value, ['open', 'at_risk', 'overdue', 'live', 'ended', 'all']);

/** `check` holds for `value`, else the hub's answer is refused as malformed. */
export function checked<T>(value: unknown, check: (value: unknown) => value is T): T {
  if (!check(value)) throw new HubError('unavailable', 200);
  return value;
}

/** Whether a milestone is reached or cancelled (the hub's state): its scope, items and target take no change. */
export const ended = (milestone: Pick<Milestone, 'state'>): boolean =>
  milestone.state === 'reached' || milestone.state === 'cancelled';
