// Links between tasks (ADR-455 section 4): plaintext metadata – two task IDs and a code – kept by the hub, so both tasks
// show a link without a scan. Kinds `relates`, `blocks`, `duplicates`; "is blocked by" and "is duplicated by" are the
// other side of `blocks` and `duplicates` (the inverse choices are sent with `direction: in`, `linkRequest`).
//
// - `loadLinks`: `GET /v1/tasks/{task}/links?limit&before` → one page of the links of the task newest first
//   (`direction` `out` or `in` seen from it) with the cursor of the next page and the hub's total of the whole list; an
//   older hub without the route answers 404 – `unsupported` (the page says the hub does not support links yet) only
//   while the task itself still reads (`GET /v1/tasks/{task}`): a task deleted meanwhile stays `not_found`.
// - `addLink`: `POST /v1/tasks/{from}/links` `{link_id, to_task_id, kind, direction?}` (written on the task whose page
//   adds it); the prepared
//   request keeps its `link_id`, so a retry is the same link. `409 conflict`: the pair is linked so already, in this
//   direction or the other way round (a `relates` link counts both ways, and mutual `blocks` or `duplicates` contradict
//   each other); `413 quota_exceeded` with `detail.quota.scope` task: the 1000 links of a task.
// - `removeLink`: `DELETE /v1/tasks/{task}/links/{link}` (read on the task, `task:write` on either task of the link).
import { uuid7 } from '../encoding/ids';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { byCodePoints } from './fields';
import type { TasksContext } from './pull';
import { SendError } from './send';

export const LINK_KINDS = ['relates', 'blocks', 'duplicates'] as const;
export type LinkKind = (typeof LINK_KINDS)[number];
/** What a person chooses: the kinds and the inverse sides. */
export const LINK_CHOICES = ['relates', 'blocks', 'blocked-by', 'duplicates', 'duplicated-by'] as const;
export type LinkChoice = (typeof LINK_CHOICES)[number];
/** The links a task can have at most (the hub's bound per task; a further one is `link_quota`). */
export const LINKS_PER_TASK = 1000;

export interface TaskLink {
  readonly link_id: string;
  readonly from_task_id: string;
  readonly to_task_id: string;
  readonly kind: LinkKind;
  readonly created_by: string | null;
  readonly created_at: string;
  readonly direction: 'out' | 'in';
}

const isKind = (value: unknown): value is LinkKind => (LINK_KINDS as readonly unknown[]).includes(value);

export function isTaskLink(value: unknown): value is TaskLink {
  return (
    isRecord(value) &&
    typeof value.link_id === 'string' &&
    typeof value.from_task_id === 'string' &&
    typeof value.to_task_id === 'string' &&
    isKind(value.kind) &&
    (value.created_by === null || typeof value.created_by === 'string') &&
    typeof value.created_at === 'string' &&
    (value.direction === 'out' || value.direction === 'in')
  );
}

/** The other task of a link, seen from the task it was read for. */
export const otherTask = (link: TaskLink): string => (link.direction === 'out' ? link.to_task_id : link.from_task_id);

/** How a link reads from its task: the choice of the side it is on (`blocks` read from the blocked task: blocked-by). */
export function linkSide(link: Pick<TaskLink, 'kind' | 'direction'>): LinkChoice {
  if (link.direction === 'out' || link.kind === 'relates') return link.kind;
  return link.kind === 'blocks' ? 'blocked-by' : 'duplicated-by';
}

/** The links a page of the full list reads at a time. */
export const LINKS_READ = 100;

/** One page of the links of a task, or `unsupported` from an older hub. */
export type Links =
  | {
      readonly supported: true;
      readonly links: readonly TaskLink[];
      /** `before` of the next page; null at the end. */
      readonly next: string | null;
      /** The hub's number of links over all pages; null when it names none. */
      readonly total: number | null;
    }
  | { readonly supported: false };

const missing = (error: unknown): boolean => error instanceof HubError && error.status === 404;

/** Whether `task` reads (`GET /v1/tasks/{task}`): a 404 of its links route then means a hub without the route. */
async function taskReads(context: TasksContext, task: string): Promise<boolean> {
  try {
    await context.client.request('GET', `/v1/tasks/${encodeURIComponent(task)}`);
    return true;
  } catch {
    return false;
  }
}

/** Newest first: the later `created_at`, then the later `link_id` (a UUIDv7). */
const newestFirst = (a: TaskLink, b: TaskLink): number =>
  byCodePoints(b.created_at, a.created_at) || byCodePoints(b.link_id, a.link_id);

/**
 * At most `limit` links of `task` from `before` on, newest first (malformed ones left out; the hub answers in that
 * order, an older hub's other order is sorted here), or `{supported: false}` from a hub without the route (a 404 while
 * the task itself reads; a task that no longer reads stays the hub's `not_found`).
 */
export async function loadLinks(
  context: TasksContext,
  task: string,
  limit: number,
  before: string | null = null,
): Promise<Links> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (before !== null) params.set('before', before);
  let body: unknown;
  try {
    body = await context.client.request('GET', `/v1/tasks/${encodeURIComponent(task)}/links?${params.toString()}`);
  } catch (error) {
    if (missing(error) && (await taskReads(context, task))) return { supported: false };
    throw error;
  }
  if (!isRecord(body) || !Array.isArray(body.links)) throw new HubError('unavailable', 200);
  return {
    supported: true,
    links: body.links.filter(isTaskLink).sort(newestFirst),
    next: typeof body.next_before === 'string' ? body.next_before : null,
    total: Number.isSafeInteger(body.total) ? (body.total as number) : null,
  };
}

/** A link to send: the task it is written on (`from`) and the body. */
export interface LinkRequest {
  readonly from: string;
  readonly body: {
    readonly link_id: string;
    readonly to_task_id: string;
    readonly kind: LinkKind;
    readonly direction?: 'in';
  };
}

/**
 * The request of "`task` <choice> `other`", always written on `task` (its write right suffices): the inverse choices
 * ("is blocked by", "is duplicated by") are sent with `direction: in`, which stores the link from `other` to `task`.
 * `request_invalid` for the task itself.
 */
export function linkRequest(now: number, task: string, other: string, choice: LinkChoice): LinkRequest {
  if (task === other || !(LINK_CHOICES as readonly string[]).includes(choice)) throw new SendError('request_invalid');
  const inverse = choice === 'blocked-by' || choice === 'duplicated-by';
  const kind: LinkKind = choice === 'blocked-by' ? 'blocks' : choice === 'duplicated-by' ? 'duplicates' : choice;
  return {
    from: task,
    body: { link_id: uuid7(now), to_task_id: other, kind, ...(inverse && { direction: 'in' as const }) },
  };
}

/** Whether a refusal is the hub's bound of the links of one task (`413 quota_exceeded`, `detail.quota.scope` task). */
const linkQuota = (error: unknown): boolean =>
  error instanceof HubError &&
  error.code === 'quota_exceeded' &&
  isRecord(error.detail) &&
  isRecord(error.detail.quota) &&
  error.detail.quota.scope === 'task';

/**
 * Sends a prepared link (send it again unchanged to retry). The same pair and kind under another ID – also the reverse
 * pair of any kind (`relates` reads the same both ways, mutual `blocks`/`duplicates` contradict) – is the hub's
 * `409 conflict`; a task at its bound of links is `link_quota`.
 */
export async function addLink(context: TasksContext, request: LinkRequest): Promise<void> {
  let answer: unknown;
  try {
    answer = await context.client.request('POST', `/v1/tasks/${encodeURIComponent(request.from)}/links`, {
      body: request.body,
    });
  } catch (error) {
    if (linkQuota(error)) throw new SendError('link_quota');
    throw error;
  }
  if (!isRecord(answer) || !isRecord(answer.link) || answer.link.link_id !== request.body.link_id) {
    throw new HubError('unavailable', 200);
  }
}

/** Removes a link. */
export async function removeLink(context: TasksContext, task: string, link: string): Promise<void> {
  await context.client.request('DELETE', `/v1/tasks/${encodeURIComponent(task)}/links/${encodeURIComponent(link)}`);
}
