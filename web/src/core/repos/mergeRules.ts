// When the hub merges a finished pull request (ADR-1153, amendment of 2026-12-26): the organization's setting per
// repository and base, in the clear.
//
// - `loadMergeRules`: `GET /v1/orgs/{org}/merge-rules` - the stored rules (with `limit` the first ones alone), how many
//   there are and the repositories a rule may name. A
//   repository and base without a rule merge after both reviews.
// - `saveMergeRule`: `PUT /v1/orgs/{org}/merge-rules` - one whole rule (an admin); the answer is the setting after it.
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import { OverviewError } from './overview';

const MERGE_AFTER = ['review1', 'both', 'release_gate'] as const;
export type MergeAfter = (typeof MERGE_AFTER)[number];
/** What a rule of the base may say: a release into `main` waits for its release gate or, without that, merges as before
 *  (amendment of 2026-12-27); every other base merges after one review or both. */
export const mergeAfterOf = (base: string): readonly MergeAfter[] =>
  base === 'main' ? ['both', 'release_gate'] : ['review1', 'both'];
export const PULLS = ['all', 'admins'] as const;
export type Pulls = (typeof PULLS)[number];

export interface MergeRule {
  /** `owner/name` in lower case. */
  readonly repo: string;
  readonly base: string;
  readonly mergeAfter: MergeAfter;
  /** For whose pull requests `review1` holds; `all` with every other value. */
  readonly pulls: Pulls;
  /** Whether a test run a pull request ignores must name its repair or its overrun (ADR-3374). */
  readonly repairIgnores: boolean;
  /** Whether every head of the repository, whatever its base, owes the verdict on its heavy test rows that its light
   *  checks gave themselves (ADR-3478). */
  readonly verifiedRows: boolean;
  /** Whether the hub judges the database change notice of a pull request into this base itself (ADR-3826,
   *  amendment of 2026-12-28). */
  readonly databaseNotice: boolean;
  /** Whether the light checks run on the merge result before the hub merges one of its own requests into this base
   *  (ADR-1660 section 4). */
  readonly mergeResult: boolean;
}

export interface StoredRule extends MergeRule {
  readonly setAt: string;
}

export interface MergeRules {
  readonly rules: readonly StoredRule[];
  /** The number of stored rules, also where `rules` holds the first ones alone. */
  readonly total: number;
  /** The repositories a rule may name. */
  readonly repos: readonly string[];
}

const path = (org: string): string => `/v1/orgs/${encodeURIComponent(org)}/merge-rules`;

function invalid(): never {
  throw new OverviewError('response_invalid');
}

const one = <T extends string>(values: readonly T[], value: unknown): T =>
  values.find((item) => item === value) ?? invalid();

function rule(value: unknown): StoredRule {
  if (
    !isRecord(value) ||
    typeof value.repo !== 'string' ||
    typeof value.base !== 'string' ||
    typeof value.repair_ignores !== 'boolean' ||
    typeof value.verified_rows !== 'boolean' ||
    typeof value.database_notice !== 'boolean' ||
    typeof value.merge_result !== 'boolean' ||
    typeof value.set_at !== 'string'
  )
    invalid();
  return {
    repo: value.repo,
    base: value.base,
    mergeAfter: one(MERGE_AFTER, value.merge_after),
    pulls: one(PULLS, value.pulls),
    repairIgnores: value.repair_ignores,
    verifiedRows: value.verified_rows,
    databaseNotice: value.database_notice,
    mergeResult: value.merge_result,
    setAt: value.set_at,
  };
}

function answer(value: unknown): MergeRules {
  if (!isRecord(value) || !Array.isArray(value.rules) || !Array.isArray(value.repos)) invalid();
  if (!Number.isInteger(value.total)) invalid();
  if (!value.repos.every((repo) => typeof repo === 'string')) invalid();
  return { rules: value.rules.map(rule), total: value.total as number, repos: value.repos as string[] };
}

/** The organization's rules by repository and base (module comment), or the first `limit` of them. */
export async function loadMergeRules(context: TasksContext, org: string, limit?: number): Promise<MergeRules> {
  return answer(await context.client.request('GET', `${path(org)}${limit === undefined ? '' : `?limit=${limit}`}`));
}

/** Saves one rule (an admin); the rules as the hub stored them. */
export async function saveMergeRule(context: TasksContext, org: string, value: MergeRule): Promise<MergeRules> {
  const body = {
    repo: value.repo,
    base: value.base,
    merge_after: value.mergeAfter,
    pulls: value.pulls,
    repair_ignores: value.repairIgnores,
    verified_rows: value.verifiedRows,
    database_notice: value.databaseNotice,
    merge_result: value.mergeResult,
  };
  return answer(await context.client.request('PUT', path(org), { body }));
}
