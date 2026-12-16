// The hub's state of the pull requests of one organization (ADR-1137, ADR-1316 work package P2; `status.ts` module
// comment): the summary of the organization, then the hub's row of each pull request, or the failure code of its read.
// The summary names per repository the state of the hub's reader: a row read while the reader is `throttled` (until
// `reset_at`) or `not_configured` carries it (`PullState.reader`), and a missing row then names the reader as its cause
// (`no_row_throttled`, `no_row_not_configured`), as the tool's `pullstate.state_line` does (REVIEW.md E-88).
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { requestErrorCode } from '../requests/client';
import type { TasksContext } from '../tasks/pull';
import { type PullRef, pullKey } from './address';
import { fromHub, type HubReader, isHubPull, type PullState } from './checks';
import type { StatusTarget } from './status';

/** The failure codes of one pull request's read (module comment). */
export const NOT_KEPT = 'not_kept';
export const NO_ROW = 'no_row';
export const RESPONSE_INVALID = 'response_invalid';
/** The prefix of a repository's `read_error` as the failure of its pull requests (`read_not_installed`,
 * `read_forbidden`, `read_alias_unmapped`): GitHub's refusal of the hub's App, never a refusal of the hub itself. */
export const READ_ERROR = 'read_';
/** The failures of the hub's state that have words of their own (`pulls.hub.<code>`). */
export const HUB_CODES: readonly string[] = [
  NOT_KEPT,
  NO_ROW,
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
  return read === NO_ROW ? `${NO_ROW}_${reader.state}` : read;
}

/** The hub's row of `ref` in the view's form, or the failure code of its read (module comment). */
async function readOne(context: TasksContext, org: string, ref: PullRef): Promise<PullState | string> {
  const [owner, name] = ref.repo.split('/') as [string, string];
  const path = `/v1/orgs/${encodeURIComponent(org)}/pulls/${encodeURIComponent(owner)}/${encodeURIComponent(name)}/${ref.number}`;
  let row: unknown;
  try {
    row = await context.client.request('GET', path);
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return NO_ROW;
    return requestErrorCode(error);
  }
  return isHubPull(row) && row.number === ref.number && row.repo.toLowerCase() === ref.repo.toLowerCase()
    ? fromHub(ref, row)
    : RESPONSE_INVALID;
}

/** The state of `refs` in the organization of `target` from the hub alone, by `pullKey`: a state or a failure code
 * (module comment); a refusal of the summary rejects. */
export async function readStatuses(
  context: TasksContext,
  target: StatusTarget,
  refs: readonly PullRef[],
): Promise<Map<string, PullState | string>> {
  const kept = await keptRepos(context, target.org);
  const states = new Map<string, PullState | string>();
  for (const ref of refs) {
    const repo = ref.repo.toLowerCase();
    const found = kept.get(repo);
    if (found === undefined) states.set(pullKey(ref), NOT_KEPT);
    else if (found.readError !== null) states.set(pullKey(ref), `${READ_ERROR}${found.readError}`);
    else states.set(pullKey(ref), withReader(await readOne(context, target.org, ref), found.reader));
  }
  return states;
}
