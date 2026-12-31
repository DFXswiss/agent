// The state of a pull request as the hub keeps it (ADR-1137; ADR-1316 work package P2: hub work happens on the hub and
// nowhere else, ADR-820; twin of `src/agent_platform/pullstate.py`). The hub reads GitHub itself for the core
// repositories of its organization and keeps every pull request of them; no device reads one any more (the device
// request `github.pull_status` is gone).
//
// - `isHubPull`: a row of `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` as far as the view reads it
//   (`agent_hub.pulls.read._pull`; the route answers more): `state` `open`/`merged`/`closed`, `mergeable`
//   `clean`/`conflict`/null and whether it is current for the head and base (`mergeable_current`), and the `checks`
//   of its head.
// - `fromHub`: that row in the view's form `PullState`: `mergeable` null ("being checked", never "no conflict") while
//   the hub holds no merge state of GitHub or one that is not current for the head and base; `head_repo` the pull
//   request's own repository, since the hub keeps no head repository (a fork's conflict is offered as fixable, its
//   session finds out when it pushes, ADR-084 section 4); `url` GitHub's address of the pull request; `opened_by` its
//   author; `migrations` the check `agent/migrations` of its head (ADR-386, `migrationStatus`).
import { isRecord } from '../registry';
import { isInt, matches } from '../requests/bodies';

/** Pull requests the view reads in one batch at most (one hub read each). */
export const PULLS_MAX = 50;
/** `owner/name` as GitHub spells it (03-api.md section 9). */
export const PULL_REPO_RE = /^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}$/;
/** A full object ID: 40 hex digits (SHA-1 repository) or 64 (SHA-256; `contracts/ops/objects.json` `sha`). */
const SHA_RE = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/;
/** A GitHub login (`contracts/ops/objects.json` `github_login`). */
const LOGIN_RE = /^[A-Za-z0-9-]{1,39}(\[bot\])?$/;
/** The largest number of a pull request the contracts allow. */
const NUMBER_MAX = 2 ** 31 - 1;
/** The name of the migration check of a head (ADR-386 section 2, `agent_runner.ci.migrations`). */
export const MIGRATIONS_CONTEXT = 'agent/migrations';

/** What the check `agent/migrations` of the head says (`migrationStatus`). */
export type MigrationStatus = 'passed' | 'failed' | 'pending';

/** The state of the hub's reader of a repository when it is not `ok` (`GET /v1/orgs/{org}/pulls/summary`; ADR-1137
 * section 6): `throttled` while GitHub's budget is used up, until `reset_at` (null when the hub names no time), or
 * `not_configured` without the hub's GitHub App. `failing` is of the states route alone
 * (`GET /v1/orgs/{org}/pulls/states`, ADR-4518): the newest read of a repository outside the core repositories failed
 * for another reason than GitHub's budget. The row is then the hub's last read (REVIEW.md E-88: a state names the
 * cause of a read that did not happen; twin of `pullstate._reader_words`). */
export type HubReader =
  | { readonly state: 'throttled'; readonly reset_at: string | null }
  | { readonly state: 'not_configured' }
  | { readonly state: 'failing' };

/** The state of one pull request as the view shows it. */
export interface PullState {
  readonly repo: string;
  readonly number: number;
  /** Always true: the hub's row of the pull request (a pull request without one is a failure of its read). */
  readonly found: true;
  readonly title: string;
  readonly state: 'open' | 'closed';
  readonly draft: boolean;
  readonly merged: boolean;
  /** GitHub computes it asynchronously: null while unknown. */
  readonly mergeable: boolean | null;
  readonly mergeable_state: string;
  readonly head_ref: string;
  readonly head_sha: string;
  /** The repository of the head branch (another one for a fork), null when GitHub names none (deleted fork). */
  readonly head_repo: string | null;
  readonly base_ref: string;
  readonly url: string;
  readonly updated_at: string;
  /** The GitHub login that opened the pull request (ADR-113); null when unknown. */
  readonly opened_by?: string | null;
  /** The check `agent/migrations` of the head; absent when the head has none (a base without series). */
  readonly migrations?: MigrationStatus;
  /** The hub's reader of the repository when it is not `ok` (`HubReader`); absent while it reads. */
  readonly reader?: HubReader;
}

/** A row of the hub's core pull requests as far as the view reads it (module comment). */
export interface HubPull {
  readonly repo: string;
  readonly number: number;
  readonly title: string;
  readonly author: string;
  readonly state: 'open' | 'merged' | 'closed';
  readonly draft: boolean;
  readonly base: string;
  readonly head: string;
  readonly head_sha: string;
  readonly mergeable: 'clean' | 'conflict' | null;
  readonly mergeable_current: boolean;
  readonly updated_at: string;
  /** The check runs, suites and commit statuses of the head (`agent_hub.pulls.read.pull`). */
  readonly checks?: readonly unknown[];
}

const text = (value: unknown): value is string => typeof value === 'string' && value.length >= 1;

/** A row of the hub as far as the view reads it (module comment). */
export const isHubPull = (value: unknown): value is HubPull =>
  isRecord(value) &&
  text(value.repo) &&
  isInt(value.number, 1, NUMBER_MAX) &&
  typeof value.title === 'string' &&
  typeof value.author === 'string' &&
  (value.state === 'open' || value.state === 'merged' || value.state === 'closed') &&
  typeof value.draft === 'boolean' &&
  text(value.base) &&
  text(value.head) &&
  matches(value.head_sha, SHA_RE) &&
  (value.mergeable === null || value.mergeable === 'clean' || value.mergeable === 'conflict') &&
  typeof value.mergeable_current === 'boolean' &&
  text(value.updated_at) &&
  (value.checks === undefined || Array.isArray(value.checks));

/** Whether an entry of `checks` is the migration check: its commit status, or its check run, which belongs to no
 * workflow of GitHub Actions (the CI controller reports a check in either form, ADR-871 section 10). */
const isMigrationCheck = (item: unknown): item is Record<string, unknown> =>
  isRecord(item) &&
  item.name === MIGRATIONS_CONTEXT &&
  (item.kind === 'status' || (item.kind === 'check_run' && item.workflow === ''));

/** How much later than an unfinished check run a green status must be to count alone (`agent_hub.automerge.hubfacts`,
 * `APART_S`). */
const APART_MS = 60_000;

const timeOf = (value: unknown): number => (typeof value === 'string' ? Date.parse(value) : Number.NaN);

/** Whether an unfinished check run was left behind: a green status of the name is clearly newer. A time that is missing
 * compares as false, so the run counts. */
const outlived = (item: Record<string, unknown>, all: readonly Record<string, unknown>[]): boolean =>
  item.kind === 'check_run' &&
  (item.conclusion ?? null) === null &&
  all.some(
    (other) =>
      other.kind === 'status' &&
      other.conclusion === 'success' &&
      timeOf(other.started_at) - timeOf(item.started_at) > APART_MS,
  );

/** What the check `agent/migrations` among the `checks` of a head says, as a commit status, a check run or both:
 * `failed` when one of them ended without `success`, else `pending` while one has no result, else `passed`; undefined
 * without one. An unfinished check run a newer green status outlived does not count (`outlived`). */
export function migrationStatus(checks: readonly unknown[] | undefined): MigrationStatus | undefined {
  const named = (checks ?? []).filter(isMigrationCheck);
  const found = named.filter((item) => !outlived(item, named)).map((item) => item.conclusion ?? null);
  if (found.length === 0) return undefined;
  if (found.some((conclusion) => conclusion !== null && conclusion !== 'success')) return 'failed';
  return found.includes(null) ? 'pending' : 'passed';
}

/** The hub's row of the pull request `ref` in the view's form (module comment). */
export function fromHub(ref: { readonly repo: string; readonly number: number }, row: HubPull): PullState {
  const known = row.state === 'open' && row.mergeable !== null && row.mergeable_current;
  const migrations = migrationStatus(row.checks);
  return {
    repo: ref.repo,
    number: ref.number,
    found: true,
    title: row.title,
    state: row.state === 'open' ? 'open' : 'closed',
    draft: row.draft,
    merged: row.state === 'merged',
    mergeable: known ? row.mergeable === 'clean' : null,
    mergeable_state: known ? (row.mergeable === 'clean' ? 'clean' : 'dirty') : 'unknown',
    head_ref: row.head,
    head_sha: row.head_sha,
    head_repo: ref.repo,
    base_ref: row.base,
    url: `https://github.com/${ref.repo}/pull/${ref.number}`,
    updated_at: row.updated_at,
    opened_by: matches(row.author, LOGIN_RE) ? row.author : null,
    ...(migrations !== undefined && { migrations }),
  };
}
