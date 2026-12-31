// Whether one pull request, or every pull request of one task, merges after a clean Review 1 with Review 2 following
// the merge (ADR-1153, amendment of 2026-12-30): what an admin released, as the hub answers it. Nothing is judged here.
//
// - `loadPullRelease` / `savePullRelease`: `GET` / `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release`.
// - `loadTaskRelease` / `saveTaskRelease`: `GET` / `PUT /v1/tasks/{task}/merge-release`.
// `review1` releases, `inherit` takes back (the next level decides); an admin of the organization alone may set either.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';

type Client = Pick<TasksContext, 'client'>;

/** By whom and when a release was set. */
export interface SetBy {
  readonly by: string;
  readonly at: string;
}

/** What one level says: released or not, and its newest change (null while nobody set it). */
export interface Release {
  readonly released: boolean;
  readonly set: SetBy | null;
}

export interface PullRelease extends Release {
  readonly base: string;
  /** The release of a task of the pull request that holds in the place of its own; its ID only for its readers. */
  readonly task: (SetBy & { readonly id: string | null }) | null;
  /** By whose word Review 2 follows the merge now; null while the hub waits for both reviews. */
  readonly level: 'pull' | 'task' | 'org' | null;
  /** Whether the pull request takes a release: never one into `staging` or `main`. */
  readonly releasable: boolean;
}

const LEVELS = ['pull', 'task', 'org', null] as const;

function invalid(): never {
  throw new HubError('unavailable', 200);
}

const isTime = (value: unknown): value is string => typeof value === 'string' && !Number.isNaN(Date.parse(value));

function releaseOf(value: Record<string, unknown>): Release {
  const { merge_after: after, set_by: by, set_at: at } = value;
  if (after !== 'review1' && after !== 'inherit') invalid();
  if (by === null && at === null) return { released: after === 'review1', set: null };
  if (typeof by !== 'string' || !isTime(at)) invalid();
  return { released: after === 'review1', set: { by, at } };
}

function pullOf(value: unknown): PullRelease {
  if (!isRecord(value) || typeof value.base !== 'string' || typeof value.releasable !== 'boolean') invalid();
  const level = LEVELS.find((item) => item === value.level);
  if (level === undefined) invalid();
  const { task } = value;
  let named: PullRelease['task'] = null;
  if (task !== null) {
    if (!isRecord(task) || typeof task.set_by !== 'string' || !isTime(task.set_at)) invalid();
    if (!(task.task_id === null || typeof task.task_id === 'string')) invalid();
    named = { id: task.task_id, by: task.set_by, at: task.set_at };
  }
  return { ...releaseOf(value), base: value.base, task: named, level, releasable: value.releasable };
}

function taskOf(value: unknown): Release {
  return isRecord(value) ? releaseOf(value) : invalid();
}

function pullPath(org: string, repo: string, number: number): string {
  const [owner, name] = repo.split('/') as [string, string];
  return `/v1/orgs/${[org, 'pulls', owner, name, String(number), 'merge-release'].map(encodeURIComponent).join('/')}`;
}
const taskPath = (task: string): string => `/v1/tasks/${encodeURIComponent(task)}/merge-release`;
const body = (released: boolean) => ({ body: { merge_after: released ? 'review1' : 'inherit' } });

export async function loadPullRelease(
  context: Client,
  org: string,
  repo: string,
  number: number,
): Promise<PullRelease> {
  return pullOf(await context.client.request('GET', pullPath(org, repo, number)));
}

export async function savePullRelease(
  context: Client,
  org: string,
  repo: string,
  number: number,
  released: boolean,
): Promise<PullRelease> {
  return pullOf(await context.client.request('PUT', pullPath(org, repo, number), body(released)));
}

export async function loadTaskRelease(context: Client, task: string): Promise<Release> {
  return taskOf(await context.client.request('GET', taskPath(task)));
}

export async function saveTaskRelease(context: Client, task: string, released: boolean): Promise<Release> {
  return taskOf(await context.client.request('PUT', taskPath(task), body(released)));
}
