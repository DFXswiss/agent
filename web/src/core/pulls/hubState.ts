// The hub's state of the pull requests of one organization (ADR-1137, ADR-1316 work package P2; `status.ts` module
// comment): the summary of the organization, then the hub's row of each pull request, or the failure code of its read.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { requestErrorCode } from '../requests/client';
import type { TasksContext } from '../tasks/pull';
import { type PullRef, pullKey } from './address';
import { fromHub, isHubPull, type PullState } from './checks';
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
  RESPONSE_INVALID,
  ...['not_installed', 'forbidden', 'alias_unmapped'].map((code) => `${READ_ERROR}${code}`),
];

/** The `read_error` of every core repository the hub keeps for `org`, by its full name in lower case. */
async function keptRepos(context: TasksContext, org: string): Promise<Map<string, string | null>> {
  const answer = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/pulls/summary`);
  const repos = isRecord(answer) ? answer.repos : undefined;
  if (!Array.isArray(repos)) throw new HubError(RESPONSE_INVALID, 200);
  const kept = new Map<string, string | null>();
  for (const item of repos) {
    if (!isRecord(item) || typeof item.repo !== 'string') continue; // an alias the hub could not map names nothing
    kept.set(item.repo.toLowerCase(), typeof item.read_error === 'string' ? item.read_error : null);
  }
  return kept;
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
    const error = kept.get(repo);
    if (!kept.has(repo)) states.set(pullKey(ref), NOT_KEPT);
    else if (error !== null && error !== undefined) states.set(pullKey(ref), `${READ_ERROR}${error}`);
    else states.set(pullKey(ref), await readOne(context, target.org, ref));
  }
  return states;
}
