// Answers of the hub's routes of ADR-1137 section 7 in the form of `contracts/api/pulls-summary.response.json` and
// `contracts/api/pulls.response.json`, for the tests of the repository overview.

export const REPO = '0190f000-0000-7000-8000-00000000a001';
export const TASK = '0190f000-0000-7000-8000-000000000001';
export const AT = '2026-12-12T12:00:00.000Z';
export const SHA = 'a'.repeat(40);
export const COUNTS = {
  open: 2,
  draft: 1,
  conflict: 0,
  red: 0,
  merge_ready: 1,
  superseded: 0,
  release: 1,
  open_issues: 3,
};
export const ZERO = { ...COUNTS, open: 0, draft: 0, merge_ready: 0, release: 0, open_issues: 0 };

/** One repository of the summary. */
export function summaryRepo(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: REPO,
    repo: 'dfxswiss/backend',
    alias: 'api',
    github_id: 7,
    private: false,
    default_branch: 'develop',
    listed_at: AT,
    read_at: AT,
    read_error: null,
    reader: { state: 'ok', reconcile_seconds: 60, reset_at: null },
    branches: [
      { name: 'develop', head_sha: SHA, ci: 'failure', ci_counts: {}, read_at: AT },
      { name: 'staging', head_sha: SHA, ci: 'success', ci_counts: {}, read_at: AT },
    ],
    blocked: true,
    counts: COUNTS,
    ignored: 0,
    ...extra,
  };
}

/** A summary of `repos`, with what the hub adds for a read with `limit`: the number of repositories, the names of the
 *  blocked ones and the reader that does not read. */
export function summary(repos: readonly unknown[], extra: Record<string, unknown> = {}): Record<string, unknown> {
  const rows = Array.isArray(repos) ? (repos as readonly Record<string, unknown>[]) : [];
  const readers = rows.map((row) => row.reader as { readonly state?: string } | null);
  return {
    repos,
    repos_total: rows.length,
    totals: COUNTS,
    blocked: 1,
    blocked_repos: rows.filter((row) => row.blocked === true).map((row) => String(row.repo ?? row.alias)),
    reader: readers.find((found) => typeof found?.state === 'string' && found.state !== 'ok') ?? null,
    ignored: 0,
    ...extra,
  };
}

const review = { count: 0, result: null, head_sha: null, on_head: false };

/** One pull request of `GET /v1/orgs/{org}/pulls`. */
export function pullRow(number: number, extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: `0190f000-0000-7000-8000-0000000b${String(number).padStart(4, '0')}`,
    repo: 'dfxswiss/backend',
    alias: 'api',
    number,
    title: `Change ${number}`,
    author: number === 2 ? 'other' : 'someone',
    draft: false,
    labels: [],
    state: 'open',
    base: 'develop',
    head: `feature/${number}`,
    head_sha: SHA,
    merged_by: null,
    created_at: AT,
    updated_at: AT,
    merged_at: null,
    closed_at: null,
    review_decision: 'APPROVED',
    mergeable: 'clean',
    mergeable_for: null,
    mergeable_current: true,
    mergeable_pending_since: null,
    ci: 'success',
    ci_counts: {},
    review1: review,
    review2: review,
    comments: 0,
    comment: null,
    class: 'merge_ready',
    counted: true,
    merge_ready: true,
    release: false,
    read_at: AT,
    written_by: 'read',
    delivery_seq: null,
    task: null,
    ignored: false,
    ...extra,
  };
}

/** A pull request's task as the hub joins it. */
export function taskOf(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return { id: TASK, number: 4, state: 'working', living: true, source: 'operation', role: null, ...extra };
}
