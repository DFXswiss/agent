// The hub's last verdict on a listed branch (ADR-4679, `light` of a branch in `GET /v1/orgs/{org}/pulls/summary`): green
// or red, since when, and for a red one its causes with the commit that brought each. The hub stores it; the page only
// words it. A branch whose new commit is still being checked keeps the verdict before it.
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

export interface Cause {
  readonly kind: CauseKind;
  /** Null for a reason a newer hub names. */
  readonly reason: CauseReason | null;
  readonly since: string;
  /** Rows of the lists of test runs and response times by their name, the first ones of `entriesTotal`. */
  readonly entries: readonly string[];
  readonly entriesTotal: number;
  /** The commit that brought the cause, null when it came without one. */
  readonly firstRed: string | null;
  /** The last commit without it, null while the hub does not know it. */
  readonly lastGood: string | null;
  /** The commits between the two that never got a verdict. */
  readonly unjudged: number;
  /** The pull requests merged between the two, null while the hub does not know them. */
  readonly pulls: readonly number[] | null;
  /** The commits there whose pull request the hub does not know. */
  readonly unnamed: number;
}

export interface Light {
  readonly branch: string;
  readonly red: boolean;
  readonly since: string;
  readonly causes: readonly Cause[];
  readonly checks: readonly string[];
}

const isCount = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value) && value >= 0;
const sha = (value: unknown): value is string | null => value === null || typeof value === 'string';

function cause(value: unknown): Cause | null {
  if (
    !isRecord(value) ||
    typeof value.since !== 'string' ||
    !Array.isArray(value.entries) ||
    !isCount(value.entries_total) ||
    !sha(value.first_red_sha) ||
    !sha(value.last_good_sha) ||
    !isCount(value.unjudged) ||
    !(value.pulls === null || (Array.isArray(value.pulls) && value.pulls.every(isCount))) ||
    !isCount(value.pulls_unnamed)
  ) {
    return null;
  }
  return {
    kind: CAUSES.find((kind) => kind === value.kind) ?? 'unclear',
    reason: REASONS.find((reason) => reason === value.reason) ?? null,
    since: value.since,
    entries: value.entries.flatMap((item) => (isRecord(item) && typeof item.entry === 'string' ? [item.entry] : [])),
    entriesTotal: value.entries_total,
    firstRed: value.first_red_sha,
    lastGood: value.last_good_sha,
    unjudged: value.unjudged,
    pulls: value.pulls as readonly number[] | null,
    unnamed: value.pulls_unnamed,
  };
}

/** The verdict on `branch`: null while there is none (also from a hub before ADR-4679), undefined for an answer out of
 *  its form. */
export function lightOf(branch: string, value: unknown): Light | null | undefined {
  if (value === null || value === undefined) return null;
  if (!isRecord(value) || typeof value.since !== 'string') return undefined;
  if (value.state === 'green') return { branch, red: false, since: value.since, causes: [], checks: [] };
  const red = value.red;
  if (value.state !== 'red' || !isRecord(red) || !Array.isArray(red.causes) || !Array.isArray(red.checks)) {
    return undefined;
  }
  const causes = red.causes.map(cause);
  if (!causes.every((found) => found !== null)) return undefined;
  return {
    branch,
    red: true,
    since: value.since,
    causes,
    checks: red.checks.filter((name): name is string => typeof name === 'string'),
  };
}
