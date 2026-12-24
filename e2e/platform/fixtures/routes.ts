// The expected GitHub request sequences of the operation chain (E2E-21, E2E-09, E2E-32 at the double; LIVE-02 at the
// real GitHub through the live bridge) and their matchers. Pure functions without Playwright, so the unit tests of
// `web/tests/scripts/e2e-platform-routes.test.ts` cover every branch without a run.

/** The repository's own read: the device gives a kept answer of it again while it is fresh (ADR-798, `quota.fresh_for`;
 * a write of content leaves it fresh), so whether a later pre-check sends it depends on the time since the last one. */
export const REPO_READ = 'GET /repos/{owner}/{repo}';

/** A place of an expected sequence where a pre-check sends `REPO_READ` once or not at all (`expectedRoutes`). */
export const MAYBE_REPO_READ = `${REPO_READ} (when not fresh)`;

/** How long the device gives the repository's kept answer again without asking (`quota.FRESH_REPO_S`, ADR-798). */
export const FRESH_REPO_MS = 300_000;

/** The reach check of a write that the account may push, with a GitHub App user token (`reach.check_write`, called by
 * `fork.route` in the pre-checks of `github.create_branch`, `github.commit` and `github.push`): the installations the
 * token reaches, then the repositories of the first one, which covers the repository. Not sent for another token. */
export const WRITE_REACH = [
  'GET /user/installations',
  'GET /user/installations/{installation_id}/repositories',
] as const;

/** The reads of a pull request text's rule at a base without `.github` (`pull_text.contributing`, the pre-check of
 * `github.create_pull_request`): the listing of `.github`, then `CONTRIBUTING.md` and `docs/CONTRIBUTING.md`. */
export const RULE_READS = [
  'GET /repos/{owner}/{repo}/contents/{path}',
  'GET /repos/{owner}/{repo}/contents/{path}',
  'GET /repos/{owner}/{repo}/contents/{path}',
] as const;

/**
 * `expected` as `routes` must equal it. With `fresh` (the chain ran within `FRESH_REPO_MS`, so the repository's answer
 * kept at the checkout is fresh at every later pre-check) each `MAYBE_REPO_READ` becomes nothing; otherwise it becomes
 * the one `REPO_READ` that `routes` holds at its place, or nothing. A second read at one place, or one at another
 * place, makes the two differ.
 */
export function expectedRoutes(routes: readonly string[], expected: readonly string[], fresh: boolean): string[] {
  const found: string[] = [];
  for (const want of expected) {
    if (want !== MAYBE_REPO_READ) found.push(want);
    else if (!fresh && routes[found.length] === REPO_READ) found.push(REPO_READ);
  }
  return found;
}

/** One request as the live bridge journals it (method, path without query, status). */
export interface Call {
  readonly method: string;
  readonly path: string;
  readonly status: number;
}

/** Calls of one method whose path matches `pattern`, each with one of the statuses, from `min` to `max` in a row. */
export interface Want {
  readonly method: string;
  readonly pattern: RegExp;
  readonly status: readonly number[];
  readonly min: number;
  readonly max: number;
}

export const want = (method: string, pattern: string, status: readonly number[], min = 1, max = 1): Want => ({
  method,
  pattern: new RegExp(pattern, 'i'),
  status,
  min,
  max,
});

/** `text` with every character of a regular expression's syntax escaped. */
export const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&');

/** Where `calls` leave `wants`, in order (empty when they match); it names positions and statuses, no path. */
export function mismatches(calls: readonly Call[], wants: readonly Want[]): string[] {
  const found: string[] = [];
  let at = 0;
  for (const [index, wanted] of wants.entries()) {
    let taken = 0;
    for (let call = calls[at]; taken < wanted.max && call !== undefined; call = calls[at]) {
      if (call.method !== wanted.method || !wanted.pattern.test(call.path)) break;
      if (!wanted.status.includes(call.status)) found.push(`call ${at + 1}: status ${call.status}`);
      at += 1;
      taken += 1;
    }
    if (taken < wanted.min) found.push(`want ${index + 1} (${wanted.method}): missing at call ${at + 1}`);
  }
  const extra = calls[at];
  if (extra !== undefined) found.push(`call ${at + 1} (${extra.method}): not expected`);
  return found;
}
