// The names of a repository that GitHub renamed, for the sealed links of its pull requests (`GET /v1/me`,
// `orgs[].former_repos`, contracts/changes/RENAMED-REPOS.md). The tag of a pull request is computed from the name of its
// repository, so a link made before a rename is found under the former name alone. A former name names the renamed
// repository from when the one before it no longer had it until another one took it, so the repositories that had one
// name after each other are never mixed. An older hub sends no former names: then a repository has the given name alone.
import { isRecord } from '../registry';
import type { Store } from '../store/store';

/** From `since` on and before `until` (null: no bound). */
export interface RepoPeriod {
  readonly since: string | null;
  readonly until: string | null;
}

/** A name to look under, and the times a row under it must be of one of. */
export interface RepoSpan {
  readonly repo: string;
  readonly periods: readonly RepoPeriod[];
}

interface Former {
  readonly repo: string;
  readonly present: string;
  readonly heldFrom: string | null;
  readonly takenAt: string | null;
}

const isTime = (value: unknown): value is string | null => value === null || typeof value === 'string';

/** The former names of the repositories of `org`; an entry of another form names nothing. */
function formerOf(store: Store, org: string): Former[] {
  const orgs: unknown = store.getState().me.profile?.orgs;
  const entry = (Array.isArray(orgs) ? (orgs as unknown[]) : [])
    .filter(isRecord)
    .find(({ org_id }) => org_id === org)?.former_repos;
  return (Array.isArray(entry) ? (entry as unknown[]) : []).filter(isRecord).flatMap((row) => {
    const { repo, present, held_from: heldFrom = null, taken_at: takenAt } = row;
    if (typeof repo !== 'string' || typeof present !== 'string') return [];
    if (!isTime(heldFrom) || !isTime(takenAt)) return [];
    return [{ repo: repo.toLowerCase(), present: present.toLowerCase(), heldFrom, takenAt }];
  });
}

const presentOf = (former: readonly Former[], repo: string): string =>
  former.find((row) => row.repo === repo.toLowerCase() && row.takenAt === null)?.present ?? repo;

/** The name the repository `repo` has now; `repo` as it is given where that is its name. */
export const presentRepo = (store: Store, org: string, repo: string): string => presentOf(formerOf(store, org), repo);

/** The names to look under for the repository `repo`, its present one first, each once with every time it had it. */
export function repoSpans(store: Store, org: string, repo: string): RepoSpan[] {
  const former = formerOf(store, org);
  const name = presentOf(former, repo);
  const lower = name.toLowerCase();
  const taken = former.flatMap((row) => (row.repo === lower && row.takenAt !== null ? [row.takenAt] : [])).sort();
  const periods = new Map<string, RepoPeriod[]>([[lower, [{ since: taken.at(-1) ?? null, until: null }]]]);
  for (const row of former) {
    if (row.present !== lower) continue;
    periods.set(row.repo, [...(periods.get(row.repo) ?? []), { since: row.heldFrom, until: row.takenAt }]);
  }
  return [...periods].map(([had, times]) => ({ repo: had === lower ? name : had, periods: times }));
}

/** Whether a row of the time `at` is of the repository. The hub writes every time in one form, so the texts compare as
 *  the times do. */
export const spanHolds = ({ periods }: RepoSpan, at: string): boolean =>
  periods.some(({ since, until }) => (since === null || at >= since) && (until === null || at < until));
