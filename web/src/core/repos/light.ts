// The hub's last verdict on a listed branch (ADR-4679, `light` of a branch in `GET /v1/orgs/{org}/pulls/summary`): green
// or red, since when, and for a red one its causes with the commit that brought each. The hub stores it; the page only
// words it. A branch whose new commit is still being checked keeps the verdict before it. Of each list - the red checks,
// the rows and the pull requests of a cause - the hub answers the first ten with the number of all of them, and every
// one for a read with `evidence`; `evidenceOf` makes one list of them for the page that shows them all.
import { isRecord } from '../registry';

export const CAUSES = ['code', 'rows', 'infrastructure', 'unclear'] as const;
export type CauseKind = (typeof CAUSES)[number];
export const REASONS = [
  'failed_check',
  'list_check_failed',
  'row_expired',
  'stopped_run',
  'unfinished_run',
  'cancelled',
  'check_error',
  'passed_before',
  'rows_unjudged',
] as const;
export type CauseReason = (typeof REASONS)[number];

/** Where the repair of a cause stands (ADR-4983). */
export const REPAIRS = ['waiting', 'rerun', 'measuring', 'ordered', 'paused', 'shared', 'person'] as const;
export type RepairState = (typeof REPAIRS)[number];
/** Why nobody repairs it now, or what an ordered repair or a measuring run waits for; the other states need no reason
 *  beside their word. */
export const REPAIR_REASONS = [
  'cancelled',
  'waits_for_release',
  'rerun_held',
  'no_owner',
  'no_right',
  'not_startable',
  'not_picked_up',
  'task_closed',
  'session_ended',
  'pull_closed',
  'still_red',
  'no_pull',
  'pull_rests',
  'gave_up',
  'waits_for_start',
  'waits_for_merge',
] as const;
export type RepairReason = (typeof REPAIR_REASONS)[number];

export interface Repair {
  readonly state: RepairState;
  /** The hub's word for the reason; `REPAIR_REASONS` has a text for the known ones. */
  readonly reason: string;
  readonly since: string;
  /** The attempt it is at, 0 before the first order, of `attempts`. */
  readonly attempt: number;
  readonly attempts: number;
  readonly task: { readonly id: string; readonly number: number | null } | null;
  /** Whether a measuring run renews the rows. */
  readonly measured: boolean;
  readonly pull: number | null;
  /** The branch whose repair it shares. */
  readonly shares: string | null;
}

export interface Cause {
  /** Null until the hub decided on a repair, and from a hub before ADR-4983. */
  readonly repair: Repair | null;
  readonly kind: CauseKind;
  /** Null for a reason a newer hub names. */
  readonly reason: CauseReason | null;
  readonly since: string;
  /** Rows of the lists of test runs and response times by their name, the first ones of `entriesTotal`. */
  readonly entries: readonly string[];
  readonly entriesTotal: number;
  /** The commit that brought the cause, null when none did. */
  readonly firstRed: string | null;
  /** The last commit without it, null while the hub does not know it. */
  readonly lastGood: string | null;
  /** The commits between the two that say nothing about it. */
  readonly unjudged: number;
  /** The pull requests in question, the first ones of `pullsTotal`: none where no pull request brought the cause, null
   *  while the hub does not know them. */
  readonly pulls: readonly number[] | null;
  readonly pullsTotal: number;
  /** The commits there whose pull request the hub does not know. */
  readonly unnamed: number;
}

export interface Light {
  readonly branch: string;
  readonly red: boolean;
  readonly since: string;
  readonly causes: readonly Cause[];
  /** The red checks, the first ones of `checksTotal`. */
  readonly checks: readonly string[];
  readonly checksTotal: number;
}

/** What stands behind a red branch: the pull requests in question, the rows of the lists, the red checks. */
export const EVIDENCE = ['pulls', 'rows', 'checks'] as const;
export type EvidenceKind = (typeof EVIDENCE)[number];

export interface Evidence {
  readonly id: string;
  readonly branch: string;
  readonly what: EvidenceKind;
  /** The cause it belongs to; null for a red check, which the hub names for the branch as a whole. */
  readonly cause: CauseKind | null;
  /** The name of the check or of the row, or the number of the pull request. */
  readonly name: string;
}

/** Everything behind the red branches of a repository as one list: by the branch and the cause, the checks last. */
export function evidenceOf(lights: readonly Light[]): readonly Evidence[] {
  return lights.flatMap(({ branch, causes, checks }) => {
    const items = (what: EvidenceKind, cause: CauseKind | null, names: readonly string[]): Evidence[] =>
      names.map((name, index) => ({ id: [branch, cause ?? '', what, index].join('|'), branch, what, cause, name }));
    return [
      ...causes.flatMap((cause) => [
        ...items('pulls', cause.kind, (cause.pulls ?? []).map(String)),
        ...items('rows', cause.kind, cause.entries),
      ]),
      ...items('checks', null, checks),
    ];
  });
}

const isCount = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value) && value >= 0;
const sha = (value: unknown): value is string | null => value === null || typeof value === 'string';

/** The repair of a cause; null without one and for a state of a newer hub, undefined for an answer out of its form. */
function repairOf(value: unknown): Repair | null | undefined {
  if (value === null || value === undefined) return null;
  if (
    !isRecord(value) ||
    typeof value.reason !== 'string' ||
    typeof value.since !== 'string' ||
    !isCount(value.attempt) ||
    !isCount(value.attempts)
  ) {
    return undefined;
  }
  const state = REPAIRS.find((known) => known === value.state);
  if (state === undefined) return null;
  const { task } = value;
  return {
    state,
    reason: value.reason,
    since: value.since,
    attempt: value.attempt,
    attempts: value.attempts,
    task:
      isRecord(task) && typeof task.id === 'string'
        ? { id: task.id, number: isCount(task.number) ? task.number : null }
        : null,
    measured: typeof value.run_id === 'string',
    pull: isCount(value.pull) ? value.pull : null,
    shares: typeof value.shares === 'string' ? value.shares : null,
  };
}

function cause(value: unknown): Cause | null {
  const repair = isRecord(value) ? repairOf(value.repair) : undefined;
  if (
    repair === undefined ||
    !isRecord(value) ||
    typeof value.since !== 'string' ||
    !Array.isArray(value.entries) ||
    !isCount(value.entries_total) ||
    !sha(value.first_red_sha) ||
    !sha(value.last_good_sha) ||
    !isCount(value.unjudged) ||
    !(value.pulls === null
      ? value.pulls_total === null
      : Array.isArray(value.pulls) && value.pulls.every(isCount) && isCount(value.pulls_total)) ||
    !isCount(value.pulls_unnamed)
  ) {
    return null;
  }
  return {
    repair,
    kind: CAUSES.find((kind) => kind === value.kind) ?? 'unclear',
    reason: REASONS.find((reason) => reason === value.reason) ?? null,
    since: value.since,
    entries: value.entries.flatMap((item) => (isRecord(item) && typeof item.entry === 'string' ? [item.entry] : [])),
    entriesTotal: value.entries_total,
    firstRed: value.first_red_sha,
    lastGood: value.last_good_sha,
    unjudged: value.unjudged,
    pulls: value.pulls as readonly number[] | null,
    pullsTotal: (value.pulls_total as number | null) ?? 0,
    unnamed: value.pulls_unnamed,
  };
}

/** The verdict on `branch`: null while there is none (also from a hub before ADR-4679), undefined for an answer out of
 *  its form. */
export function lightOf(branch: string, value: unknown): Light | null | undefined {
  if (value === null || value === undefined) return null;
  if (!isRecord(value) || typeof value.since !== 'string') return undefined;
  if (value.state === 'green') {
    return { branch, red: false, since: value.since, causes: [], checks: [], checksTotal: 0 };
  }
  const red = value.red;
  if (value.state !== 'red' || !isRecord(red) || !Array.isArray(red.causes)) return undefined;
  if (!Array.isArray(red.checks) || !isCount(red.checks_total)) return undefined;
  const causes = red.causes.map(cause);
  if (!causes.every((found) => found !== null)) return undefined;
  return {
    branch,
    red: true,
    since: value.since,
    causes,
    checks: red.checks.filter((name): name is string => typeof name === 'string'),
    checksTotal: red.checks_total,
  };
}
