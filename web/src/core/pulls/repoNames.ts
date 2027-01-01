// The names of a repository that GitHub renamed, for the sealed links of its pull requests (`GET /v1/me`,
// `orgs[].former_repos`, contracts/changes/RENAMED-REPOS.md). The tag of a pull request is computed from the name of its
// repository, so a link made before a rename is found under the former name alone. A former name another repository took
// later names the renamed one until then, and the other one from then on, so the two are never mixed. An older hub sends
// no former names: then a repository has the given name alone.
import { isRecord } from '../registry';
import type { Store } from '../store/store';

/** A name to look under, and the time a row under it must be of (null: no bound). */
export interface RepoSpan {
  readonly repo: string;
  readonly since: string | null;
  readonly until: string | null;
}

interface Former {
  readonly repo: string;
  readonly present: string;
  readonly takenAt: string | null;
}

/** The former names of the repositories of `org`; an entry of another form names nothing. */
function formerOf(store: Store, org: string): Former[] {
  const orgs: unknown = store.getState().me.profile?.orgs;
  const entry = (Array.isArray(orgs) ? (orgs as unknown[]) : [])
    .filter(isRecord)
    .find(({ org_id }) => org_id === org)?.former_repos;
  return (Array.isArray(entry) ? (entry as unknown[]) : []).filter(isRecord).flatMap((row) => {
    const { repo, present, taken_at: taken } = row;
    if (typeof repo !== 'string' || typeof present !== 'string') return [];
    if (taken !== null && typeof taken !== 'string') return [];
    return [{ repo: repo.toLowerCase(), present: present.toLowerCase(), takenAt: taken }];
  });
}

const presentOf = (former: readonly Former[], repo: string): string =>
  former.find((row) => row.repo === repo.toLowerCase() && row.takenAt === null)?.present ?? repo;

/** The name the repository `repo` has now; `repo` as it is given where that is its name. */
export const presentRepo = (store: Store, org: string, repo: string): string => presentOf(formerOf(store, org), repo);

/** The names to look under for the repository `repo`, its present one first. */
export function repoSpans(store: Store, org: string, repo: string): RepoSpan[] {
  const former = formerOf(store, org);
  const name = presentOf(former, repo);
  const lower = name.toLowerCase();
  const taken = former.flatMap((row) => (row.repo === lower && row.takenAt !== null ? [row.takenAt] : [])).sort();
  return [
    { repo: name, since: taken.at(-1) ?? null, until: null },
    ...former
      .filter((row) => row.present === lower)
      .map((row) => ({ repo: row.repo, since: null, until: row.takenAt })),
  ];
}

/** Whether a row of the time `at` is of the repository. The hub writes every time in one form, so the texts compare as
 *  the times do. */
export const spanHolds = ({ since, until }: RepoSpan, at: string): boolean =>
  (since === null || at >= since) && (until === null || at < until);
