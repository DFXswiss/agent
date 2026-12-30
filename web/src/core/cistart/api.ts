// The hub calls of the starts of heavy checks (docs/platform/pull-request-records.md, "The comments end"; the twin
// of `agent_platform/cistart.py`). Every call is one signed request to the Agent API: nothing here reads GitHub or
// starts a check; the hub stores the start and the CI controller takes it.
//
// - `startChecks`: `POST /v1/workgroups/{wg}/ci-starts {repo, number, head_sha, checks}` for the head the hub keeps,
//   never another one; the hub checks write rights, the head, the open pull request and its Review 1 again.
// - `listStarts`: `GET /v1/workgroups/{wg}/ci-starts?repo=&number=&limit=&before=`, one page of the starts of the pull
//   request, newest first; `before` the last start of the page before (`cut`: older ones follow); `total` the hub's
//   number of them all (null from a hub that names none; above `COUNTED_MAX` it says "more than" that).
// - `startErrorReason`: the reason of a refusal (`409 conflict` with `detail.reason`), else null.
import { HubError } from '../net/signedFetch';
import { countedTotal } from '../org/pages';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';

type Client = Pick<TasksContext, 'client'>;

/** The states of a start: stored (`open`, `taken`, `refused`) and, for an open one, as the hub reads it from the
 *  pull request it keeps (`not_the_head`, `not_open`) or its age (`expired`). */
export const START_STATES = ['open', 'taken', 'refused', 'not_the_head', 'not_open', 'expired'] as const;
export type StartState = (typeof START_STATES)[number];
/** What an open start waits for of the CI controller's regular poll (ADR-4463): the head, or its archive. */
export const START_WAITS = ['head_not_synced', 'archive_not_synced'] as const;
export type StartWait = (typeof START_WAITS)[number];
/** The reasons of a refused start: the hub's at once, the controller's on the stored start (`unknown_check`,
 *  `other_workgroup`, `not_from_session`, `pull_request_left`), and what an open one waits for (`START_WAITS`); each
 *  has words in de and en (`ci.start.reason.<code>`). */
export const START_REASONS = [
  'not_open',
  'not_the_head',
  'review1_missing',
  'duplicate',
  'unknown_check',
  'not_coordinated',
  'no_task',
  'other_workgroup',
  'not_from_session',
  'pull_request_left',
  ...START_WAITS,
  'expired',
  'forbidden',
  'mode_needs_instruction',
] as const;
/** A check name as the comment command reads it. */
export const CHECK_NAME = /^[a-z0-9][a-z0-9_-]{0,39}$/;
/** The most names one start carries (the hub's `CHECKS_MAX`). */
export const CHECKS_MAX = 20;
const SHA = /^([0-9a-f]{40}|[0-9a-f]{64})$/;

export interface CiStart {
  readonly id: string;
  readonly headSha: string;
  readonly checks: readonly string[];
  /** The member who asked for the start; null when the hub ordered it itself. */
  readonly actorId: string | null;
  readonly state: StartState;
  readonly reason: string | null;
  /** What an open start waits for; null for every other one, and from a hub that names none. */
  readonly waiting: StartWait | null;
  readonly createdAt: string;
  readonly endedAt: string | null;
}

const invalid = (): never => {
  throw new HubError('unavailable', 200);
};
const enc = encodeURIComponent;
const starts = (wg: string): string => `/v1/workgroups/${enc(wg)}/ci-starts`;

function startOf(value: unknown): CiStart | null {
  if (!isRecord(value)) return null;
  const { id, head_sha, checks, actor_id, state, reason, created_at, ended_at } = value;
  if (typeof id !== 'string' || typeof head_sha !== 'string' || !SHA.test(head_sha)) return null;
  if (!Array.isArray(checks) || !checks.every((name) => typeof name === 'string')) return null;
  if ((actor_id !== null && typeof actor_id !== 'string') || typeof created_at !== 'string') return null;
  if (typeof state !== 'string' || !(START_STATES as readonly string[]).includes(state)) return null;
  const why = reason === null ? null : typeof reason === 'string' ? reason : undefined;
  const ended = ended_at === null ? null : typeof ended_at === 'string' ? ended_at : undefined;
  if (why === undefined || ended === undefined) return null;
  return {
    id,
    headSha: head_sha,
    checks: checks as string[],
    actorId: actor_id,
    state: state as StartState,
    reason: why,
    waiting: (state === 'open' && START_WAITS.find((code) => code === value.waiting)) || null,
    createdAt: created_at,
    endedAt: ended,
  };
}

/** Start the checks `checks`, light or heavy (none: every heavy check), of exactly `headSha` (module comment). */
export async function startChecks(
  context: Client,
  wg: string,
  repo: string,
  number: number,
  headSha: string,
  checks: readonly string[],
): Promise<CiStart> {
  if (!SHA.test(headSha) || checks.length > CHECKS_MAX || !checks.every((name) => CHECK_NAME.test(name))) {
    throw new HubError('request_invalid', 400);
  }
  const answer = await context.client.request('POST', starts(wg), {
    body: { repo: repo.toLowerCase(), number, head_sha: headSha, checks: [...checks] },
  });
  const found = startOf(answer);
  // the hub answered another head than the one asked for: never taken as this start
  if (found === null || found.headSha !== headSha) return invalid();
  return found;
}

/** One page of the starts of a pull request in a workgroup, newest first. */
export interface StartsPage {
  readonly starts: readonly CiStart[];
  /** Older ones follow (the next page is before the last start). */
  readonly cut: boolean;
  /** The hub's number of the starts of every page (`countedTotal`). */
  readonly total: number | null;
}

/** At most `limit` starts of the pull request in the workgroup, older than `before` when given (`StartsPage`). */
export async function listStarts(
  context: Client,
  wg: string,
  repo: string,
  number: number,
  limit: number,
  before: string | null = null,
): Promise<StartsPage> {
  const query = new URLSearchParams({ repo: repo.toLowerCase(), number: String(number), limit: String(limit) });
  if (before !== null) query.set('before', before);
  const answer = await context.client.request('GET', `${starts(wg)}?${query.toString()}`);
  if (!isRecord(answer) || !Array.isArray(answer.starts) || typeof answer.cut !== 'boolean') return invalid();
  const found = answer.starts.map(startOf);
  if (found.some((item) => item === null)) return invalid();
  return { starts: found as CiStart[], cut: answer.cut, total: countedTotal(answer.total) };
}

/** The reason of a refused start: `detail.reason` of `409 conflict`, the code of `403`; else null. */
export function startErrorReason(error: unknown): string | null {
  if (!(error instanceof HubError)) return null;
  if (error.code === 'forbidden' || error.code === 'mode_needs_instruction') return error.code;
  if (error.code !== 'conflict') return null;
  const reason = isRecord(error.detail) ? error.detail.reason : undefined;
  return typeof reason === 'string' && /^[a-z][a-z0-9_]{0,39}$/.test(reason) ? reason : null;
}
