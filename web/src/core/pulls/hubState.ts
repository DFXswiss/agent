// The hub's state of the pull requests of one organization (ADR-1137, ADR-1316 work package P2; `status.ts` module
// comment): the summary of the organization, then the hub's row of each pull request, or the failure code of its read.
// The summary names per repository the state of the hub's reader: a row read while the reader is `throttled` (until
// `reset_at`) or `not_configured` carries it (`PullState.reader`), and a missing row then names the reader as its cause
// (`no_row_throttled`, `no_row_not_configured`), as the tool's `pullstate.state_line` does (REVIEW.md E-88).
//
// The summary names the core repositories only. A pull request of another repository of a GitHub owner with an active
// webhook into the hub gets its state from `GET /v1/orgs/{org}/pulls/states`, which is read only for such a pull
// request: its first page names the repositories, every page the open pull requests, and the read ends with the last
// one that is looked for. The route holds open pull requests alone, so one it does not list is `not_open`. The platform
// starts no action on such a pull request (`display_only`): its state names no head repository (`head_repo` null), so
// the view offers no "Fix conflicts" (`view.canFix`). Only a repository the route does not name is `not_kept`; one of
// such an owner that the hub cannot read is named to an admin of the organization alone. The list of the repositories
// has a bound (`STATES_REPOS_MAX`): a repository a full list does not name may be one the hub left out, so its pull
// request is looked for on the pages like any other, has no reader's state, and is `unavailable` when no page lists it.
//
// A repository of that route whose reader is `failing` (its newest read failed for another reason than GitHub's
// budget) carries that to its rows like the two states of the summary: the row is that of the read before, and the
// view says so (`pulls.reader.failing`). A row it lacks stays `no_row`: it may simply not be read yet.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { requestErrorCode } from '../requests/client';
import type { TasksContext } from '../tasks/pull';
import { hubPullPath, type PullRef, pullKey } from './address';
import { fromHub, type HubReader, isHubPull, type PullState } from './checks';
import type { StatusTarget } from './status';

/** The failure codes of one pull request's read (module comment). */
export const NOT_KEPT = 'not_kept';
export const NO_ROW = 'no_row';
/** The hub lists the pull request and does not know whether it is open, in a repository whose reader is `failing`: its
 * read failed, or it is archived on GitHub. */
export const NO_ROW_FAILING = 'no_row_failing';
/** A repository outside the core repositories is read, and the hub lists no open pull request of the number in it. */
export const NOT_OPEN = 'not_open';
export const RESPONSE_INVALID = 'response_invalid';
/** The prefix of a repository's `read_error` as the failure of its pull requests (`read_not_installed`,
 * `read_forbidden`, `read_alias_unmapped`): GitHub's refusal of the hub's App, never a refusal of the hub itself. */
export const READ_ERROR = 'read_';
/** The failures of the hub's state that have words of their own (`pulls.hub.<code>`). */
export const HUB_CODES: readonly string[] = [
  NOT_KEPT,
  NOT_OPEN,
  NO_ROW,
  NO_ROW_FAILING,
  `${NO_ROW}_throttled`,
  `${NO_ROW}_not_configured`,
  RESPONSE_INVALID,
  ...['not_installed', 'forbidden', 'alias_unmapped'].map((code) => `${READ_ERROR}${code}`),
];

/** What the summary says of one kept repository: GitHub's `read_error` and the hub's reader when it is not `ok`. */
interface Kept {
  readonly readError: string | null;
  readonly reader: HubReader | null;
}

/** The reader of a repository of the summary (`HubReader`), null while it reads (`ok`) or in another form. */
function readerOf(value: unknown): HubReader | null {
  if (!isRecord(value)) return null;
  if (value.state === 'not_configured') return { state: 'not_configured' };
  // only the states route names it: the row of such a repository is that of the read before (module comment)
  if (value.state === 'failing') return { state: 'failing' };
  if (value.state !== 'throttled') return null;
  return { state: 'throttled', reset_at: typeof value.reset_at === 'string' ? value.reset_at : null };
}

/** Every core repository the hub keeps for `org` (`Kept`), by its full name in lower case. */
async function keptRepos(context: TasksContext, org: string): Promise<Map<string, Kept>> {
  const answer = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/pulls/summary`);
  const repos = isRecord(answer) ? answer.repos : undefined;
  if (!Array.isArray(repos)) throw new HubError(RESPONSE_INVALID, 200);
  const kept = new Map<string, Kept>();
  for (const item of repos) {
    if (!isRecord(item) || typeof item.repo !== 'string') continue; // an alias the hub could not map names nothing
    kept.set(item.repo.toLowerCase(), {
      readError: typeof item.read_error === 'string' ? item.read_error : null,
      reader: readerOf(item.reader),
    });
  }
  return kept;
}

/** The read of one pull request of a kept repository with the cause the reader gives (module comment). */
function withReader(read: PullState | string, reader: HubReader | null): PullState | string {
  if (reader === null) return read;
  if (typeof read !== 'string') return { ...read, reader };
  return read === NO_ROW ? noRow(reader) : read;
}

/** The code of a missing row by its reader: a failing one has no words of its own, the row may simply be missing. */
function noRow(reader: HubReader): string {
  return reader.state === 'failing' ? NO_ROW : `${NO_ROW}_${reader.state}`;
}

/** The hub's row of `ref` in the view's form, or the failure code of its read (module comment). */
async function readOne(context: TasksContext, org: string, ref: PullRef): Promise<PullState | string> {
  let row: unknown;
  try {
    row = await context.client.request('GET', hubPullPath(org, ref.repo, ref.number));
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return NO_ROW;
    return requestErrorCode(error);
  }
  return isHubPull(row) && row.number === ref.number && row.repo.toLowerCase() === ref.repo.toLowerCase()
    ? fromHub(ref, row)
    : RESPONSE_INVALID;
}

/** The most pages of the states a read asks for (10,000 pull requests): what it did not find by then is `unavailable`. */
export const STATES_PAGES_MAX = 100;
/** The most repositories the first page names (`maxItems` of `repos` in the contract of the route). A list of that
 *  length may lack repositories: the hub keeps every coordinated core repository and leaves the last other ones by
 *  name out, while their pull requests stay on the pages. A repository such a list does not name is therefore not
 *  known to be none of the hub's (`readOthers`). */
export const STATES_REPOS_MAX = 500;

/** What a row of the states says as its base and head branch while the hub has no current answer of GitHub for it. */
const UNREAD = 'unknown';

interface StatesPage {
  readonly pulls: readonly unknown[];
  readonly repos: readonly unknown[];
  /** The `after` of the next page, null on the last. */
  readonly next: string | null;
}

/** One page of the hub's states, after the pull request `after` (null: the first page). */
async function statesPage(context: TasksContext, org: string, after: string | null): Promise<StatesPage> {
  const route = `/v1/orgs/${encodeURIComponent(org)}/pulls/states`;
  const answer = await context.client.request(
    'GET',
    after === null ? route : `${route}?after=${encodeURIComponent(after)}`,
  );
  if (
    !isRecord(answer) ||
    !Array.isArray(answer.pulls) ||
    !Array.isArray(answer.repos) ||
    typeof answer.more !== 'boolean' ||
    !(answer.next === null || typeof answer.next === 'string')
  ) {
    throw new HubError(RESPONSE_INVALID, 200);
  }
  return { pulls: answer.pulls, repos: answer.repos, next: answer.more ? answer.next : null };
}

/** The code of a pull request the states do not list, by what the first page says of its repository (null: nothing). */
function unlisted(repo: Record<string, unknown> | null): string {
  if (repo === null) return NOT_KEPT;
  if (typeof repo.read_error === 'string') return `${READ_ERROR}${repo.read_error}`;
  const reader = readerOf({ state: repo.reader });
  // one whose newest read failed may lack the row (`noRow`)
  if (reader !== null) return noRow(reader);
  // so may one the hub never read; in one it read, the pull request is not open
  return repo.read_at === null ? NO_ROW : NOT_OPEN;
}

/** A row of the states in the view's form; one of a pull request the platform only shows names no head repository
 *  (module comment). The states hold no time of the last change: `updated_at` is when the hub read the row. A row
 *  without a time of a read and without branches is one whose `open` the hub does not know, by the rule of its counts:
 *  GitHub never answered for it, or the hub cannot read its repository. It has no state, and the reader says why; the
 *  tool reads the same form (`src/agent_platform/pullstate.py` `state_known`). */
function fromStates(ref: PullRef, row: Record<string, unknown>, reader: HubReader | null): PullState | string {
  const unanswered = row.read_at === null && row.base === UNREAD && row.head === UNREAD;
  if (row.display_only === true && unanswered)
    return reader?.state === 'failing' ? NO_ROW_FAILING : withReader(NO_ROW, reader);
  const known = { ...row, author: row.author ?? '', updated_at: row.read_at ?? 'never' };
  if (!isHubPull(known) || typeof row.display_only !== 'boolean') return RESPONSE_INVALID;
  const state = fromHub(ref, known);
  return withReader(row.display_only ? { ...state, head_repo: null } : state, reader);
}

/** The states of `refs`, none of a core repository, by `pullKey` (module comment). A failed read is the failure of
 *  these pull requests alone; a hub without the route keeps no repository but the core ones. */
async function readOthers(
  context: TasksContext,
  org: string,
  refs: readonly PullRef[],
): Promise<Map<string, PullState | string>> {
  const states = new Map<string, PullState | string>();
  const wanted = new Map(refs.map((ref) => [pullKey(ref), ref]));
  const settle = (code: (ref: PullRef) => string) => {
    for (const [key, ref] of wanted) states.set(key, code(ref));
    return states;
  };
  const repos = new Map<string, Record<string, unknown>>();
  const repoOf = (ref: PullRef) => repos.get(ref.repo.toLowerCase()) ?? null;
  try {
    let page = await statesPage(context, org, null);
    for (const item of page.repos) {
      if (isRecord(item) && typeof item.repo === 'string') repos.set(item.repo.toLowerCase(), item);
    }
    // a full list may lack a repository the hub reads (`STATES_REPOS_MAX`)
    const cut = page.repos.length >= STATES_REPOS_MAX;
    // what the hub says of a pull request no page lists; of a repository a full list does not name it says nothing
    const missing = (ref: PullRef) => {
      const repo = repoOf(ref);
      return repo === null && cut ? 'unavailable' : unlisted(repo);
    };
    // only a pull request of a repository the hub reads, or may read, is looked for on the pages
    for (const [key, ref] of wanted) {
      const repo = repoOf(ref);
      if (repo === null ? cut : typeof repo.read_error !== 'string') continue;
      states.set(key, unlisted(repo));
      wanted.delete(key);
    }
    for (let pages = 1; ; pages += 1) {
      for (const row of page.pulls) {
        if (!isRecord(row) || typeof row.repo !== 'string' || typeof row.number !== 'number') continue;
        const key = pullKey({ repo: row.repo, number: row.number });
        const ref = wanted.get(key);
        if (ref === undefined) continue;
        states.set(key, fromStates(ref, row, readerOf({ state: repoOf(ref)?.reader })));
        wanted.delete(key);
      }
      if (wanted.size === 0 || page.next === null) return settle(missing);
      if (pages === STATES_PAGES_MAX) return settle(() => 'unavailable');
      page = await statesPage(context, org, page.next);
    }
  } catch (error) {
    return settle(() => (error instanceof HubError && error.code === 'not_found' ? NOT_KEPT : requestErrorCode(error)));
  }
}

/** The state of `refs` in the organization of `target` from the hub alone, by `pullKey`: a state or a failure code
 * (module comment); a refusal of the summary rejects. */
export async function readStatuses(
  context: TasksContext,
  target: StatusTarget,
  refs: readonly PullRef[],
): Promise<Map<string, PullState | string>> {
  const kept = await keptRepos(context, target.org);
  const others = refs.filter((ref) => !kept.has(ref.repo.toLowerCase()));
  const states =
    others.length === 0 ? new Map<string, PullState | string>() : await readOthers(context, target.org, others);
  for (const ref of refs) {
    const found = kept.get(ref.repo.toLowerCase());
    if (found === undefined) continue;
    if (found.readError !== null) states.set(pullKey(ref), `${READ_ERROR}${found.readError}`);
    else states.set(pullKey(ref), withReader(await readOne(context, target.org, ref), found.reader));
  }
  return states;
}
