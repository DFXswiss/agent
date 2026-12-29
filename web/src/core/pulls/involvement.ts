// Who took part in a pull request (ADR-650; twin of `src/agent_platform/involvement.py`): every task and session that
// touched a pull request, with its roles and times, for "Who worked on it" of a row of the "Pull requests" views and
// for a pull request looked up by its address (also one without a link).
//
// - `readInvolvement`: one page of the tasks, `GET /v1/me/pr-involvement?at=…&limit=10` with the tag of the pull
//   request under every epoch of the workgroup the browser holds (LISTS-TOOK-PART; a link whose body does not open, and
//   one named by its place alone, is read under its own epoch and tag only), so a task under several epochs is one
//   entry and counts once. The tasks stand in the hub's order, the one that took part last first, with the hub's total
//   (null: more than it counts) and `next`, the `before` of the page after it. Every row is opened with the workgroup
//   key of the epoch, bound to the row's workgroup, epoch, tag, task and origin (`device:<session>` or, for `asked`,
//   `user:<person>`) with its tag recomputed (`openPrLink`): a row that does not open or does not fit the row shape is
//   left out and counted (`unverified`). A link is an entry of its task too, on the page that task stands on
//   (`openLink`; one whose body does not open is left out and counted like a row): a person's link `linked`, a device's
//   link `created` (`adopted` when its session found the pull request open already, CI-02) unless a row of its session
//   says so. An older hub without the route answers `404` (`older`); any other failure is thrown. `truncated`: the hub
//   left out rows or sessions of a task of the page. The answer covers the workgroup `wg` only; the tool's `pr show`
//   reads every workgroup the person may read.
// - Each task comes with its roles, the people who asked it and the sessions the hub names for it (main sessions and
//   the subagents under them) with the roles of that session; entries of no listed session (a person's) are `unplaced`.
//   A page does not hold every review, so the hub says what follows from all of them: a review carries the number of
//   its reviewing session within the task (`review`: a session's verdict and its A38 comment are one review), and a
//   push later than the first review of the pull request is marked (`afterReview`; only the order is known). The
//   commits of a push are read in the tool (`pr show`); the task's operations show them in the browser.
// - `recordAsk`: the `asked` row of "Fix conflicts" (`fix.ts`), like `pr fix-conflicts` of the tool.
import { openPrLink, prLinkBodyKey, prLinkKey, prLinkTag, sealPrLink } from '../crypto/context';
import type { Secret } from '../crypto/secret';
import { isUuid7, uuid7 } from '../encoding/ids';
import { epochKey, WG } from '../log/state';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import type { TasksContext } from '../tasks/pull';
import type { PullRef } from './address';
import { currentKey, heldEpochs, isLinkRow, openLink } from './links';
import type { PullLink } from './state';

/** The tasks of one page: what the preview shows, and what the list page reads on with. */
export const TASKS_PAGE = 10;

/** The tags one request names at most (`PLACES_MAX` of `agent_hub.contexts.who`). */
export const PLACES_MAX = 200;

export const ROLES = [
  'created',
  'adopted',
  'pushed',
  'rebased',
  'resolved_conflicts',
  'commented',
  'reviewed',
  'updated',
  'merged',
  'read',
  'asked',
] as const;
export type Role = (typeof ROLES)[number] | 'linked';

export interface Entry {
  readonly taskId: string;
  readonly sessionId: string | null;
  readonly userId: string | null;
  readonly role: Role;
  readonly at: string;
  /** The number of the reviewing session within its task, as the hub counts it. */
  readonly review?: number;
  /** A push after a review of the pull request. */
  readonly afterReview?: boolean;
}

export interface InvolvedSession {
  readonly sessionId: string;
  readonly kind: 'main' | 'subagent';
  readonly parentSessionId: string | null;
  readonly modelId: string | null;
  /** The name of that model in the hub's catalog as the answer carries it (`labelledModel` checks it). */
  readonly modelLabel?: unknown;
  readonly roles: readonly Entry[];
}

export interface InvolvedTask {
  readonly taskId: string;
  readonly state: string | null;
  readonly roles: readonly Role[];
  readonly asked: readonly string[];
  readonly sessions: readonly InvolvedSession[];
  /** The task has further sessions the hub left out. */
  readonly sessionsCut: boolean;
  /** The entries of no listed session: a person's link or request, or a session the hub did not name. */
  readonly unplaced: readonly Entry[];
}

export interface Involvement {
  /** The tasks of the page in the hub's order, the one that took part last first. */
  readonly tasks: readonly InvolvedTask[];
  /** Every task that took part, whatever the page; null: more than the hub counts. */
  readonly total: number | null;
  /** The `before` of the next page, null at the end. */
  readonly next: string | null;
  readonly unverified: number;
  /** The hub left out rows or sessions of a task of the page. */
  readonly truncated: boolean;
  /** The read was answered `404`: a hub without the route, which records no involvement. */
  readonly older: boolean;
}

/** The epoch and the tag a link stands under. */
export interface LinkPlace {
  readonly epoch: number;
  readonly tag: string;
}

/** What to read: the pull request of a link (the rows of the views), one named by its address, or the link at a place
 *  (the list page of a link whose pull request cannot be read here). */
export type Target = { readonly link: PullLink } | { readonly ref: PullRef } | { readonly place: LinkPlace };

/** The place an address names, null for anything that is none. */
export function linkPlace(epoch: string, tag: string): LinkPlace | null {
  if (!/^[1-9]\d{0,9}$/.test(epoch) || !/^[A-Za-z0-9_-]{1,128}$/.test(tag)) return null;
  return { epoch: Number(epoch), tag };
}

const isRole = (value: unknown): value is Role => (ROLES as readonly unknown[]).includes(value);

/** The origin of a row in the body's AAD, null when the row has no valid one. */
function originOf(row: Record<string, unknown>): string | null {
  if (isUuid7(row.session_id) && row.user_id === null) return `device:${row.session_id}`;
  if (isUuid7(row.user_id) && row.session_id === null && row.role === 'asked') return `user:${row.user_id}`;
  return null;
}

/** A tag of the pull request under one epoch of a workgroup, with that epoch's key. */
export interface Place {
  readonly wg: string;
  readonly epoch: number;
  readonly tag: string;
  readonly key: Secret;
}

/** The key of a place among those a request names (`readInvolvement`, `responsible.ts` `readPull`). */
export const placeKey = (wg: string, epoch: number, tag: string): string => `${wg} ${epoch} ${tag}`;

/** A place as `at` of `GET /v1/me/pr-involvement` names it. */
export const placeAt = ({ wg, epoch, tag }: Place): [string, string] => ['at', `${wg}.${epoch}.${tag}`];

/** A row of an answer opened and bound to its place, null when it does not verify (module comment). */
export async function openEntry(place: Place, row: Record<string, unknown>): Promise<Entry | null> {
  const origin = originOf(row);
  if (
    origin === null ||
    !isUuid7(row.task_id) ||
    !isRole(row.role) ||
    typeof row.at !== 'string' ||
    typeof row.sealed !== 'string'
  ) {
    return null;
  }
  const binding = { wgId: place.wg, epoch: place.epoch, tag: place.tag, taskId: row.task_id, origin };
  try {
    await openPrLink(await prLinkBodyKey(place.key), await prLinkKey(place.key), binding, row.sealed);
  } catch {
    return null;
  }
  return {
    taskId: row.task_id,
    sessionId: row.session_id as string | null,
    userId: row.user_id as string | null,
    role: row.role,
    at: row.at,
    ...(row.role === 'reviewed' && isCount(row.review) && row.review > 0 && { review: row.review }),
  };
}

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const listOf = (value: unknown): readonly unknown[] => (Array.isArray(value) ? value : []);

/** The hub's page of the tasks of the named places; null from an older hub without the route (module comment). */
async function answerOf(
  context: TasksContext,
  named: readonly Place[],
  before: string | null,
): Promise<Record<string, unknown> | null> {
  const query = new URLSearchParams([...named.map(placeAt), ['limit', String(TASKS_PAGE)]]);
  if (before !== null) query.set('before', before);
  try {
    const body = await context.client.request('GET', `/v1/me/pr-involvement?${query.toString()}`);
    if (
      !isRecord(body) ||
      !Array.isArray(body.places) ||
      !Array.isArray(body.tasks) ||
      !(body.total === null || isCount(body.total)) ||
      !(body.next_before === null || typeof body.next_before === 'string') ||
      !(body.first_review_at === null || typeof body.first_review_at === 'string')
    ) {
      throw new HubError('unavailable', 200);
    }
    return body;
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return null;
    throw error;
  }
}

/** The tags to read: every held epoch of the pull request, or the link's own tag when its body did not open or only
 *  its place is known. */
async function places(context: TasksContext, org: string, wg: string, target: Target): Promise<Place[]> {
  const keys = orgEntry(context.store.getState().orgs, org).keys;
  const ref = 'ref' in target ? target.ref : 'link' in target ? target.link.pull : null;
  if (ref === null) {
    const { epoch, tag } = 'link' in target ? target.link : (target as { readonly place: LinkPlace }).place;
    const key = keys.get(epochKey(WG, wg, epoch));
    return key === undefined ? [] : [{ wg, epoch, tag, key }];
  }
  const found: Place[] = [];
  for (const epoch of heldEpochs(context.store, org, wg)) {
    const key = keys.get(epochKey(WG, wg, epoch))!;
    found.push({ wg, epoch, key, tag: await prLinkTag(await prLinkKey(key), ref.repo, ref.number) });
  }
  return found;
}

function sessionsOf(row: Record<string, unknown> | undefined, mine: readonly Entry[]): InvolvedSession[] {
  const listed = Array.isArray(row?.sessions) ? (row.sessions as unknown[]) : [];
  return listed.filter(isRecord).flatMap((session) => {
    if (!isUuid7(session.session_id)) return [];
    const parent = isUuid7(session.parent_session_id) ? session.parent_session_id : null;
    return [
      {
        sessionId: session.session_id,
        kind: parent === null ? ('main' as const) : ('subagent' as const),
        parentSessionId: parent,
        modelId: typeof session.model_id === 'string' ? session.model_id : null,
        modelLabel: session.model_label,
        roles: mine.filter((entry) => entry.sessionId === session.session_id),
      },
    ];
  });
}

/** The entry a link stands for, null when a row of its session says so already (module comment). */
function linkEntry(link: PullLink, entries: readonly Entry[]): Entry | null {
  if (link.linkedBy !== null) {
    return { taskId: link.taskId, sessionId: null, userId: link.linkedBy, role: 'linked', at: link.createdAt };
  }
  const role = link.adopted === true ? 'adopted' : 'created';
  if (entries.some((entry) => entry.role === role && entry.sessionId === link.sessionId)) return null;
  return { taskId: link.taskId, sessionId: link.sessionId, userId: null, role, at: link.createdAt };
}

/** The page behind `before` (null: the first one) of the tasks involved in the pull request of `target` in `wg` (module
 *  comment). */
export async function readInvolvement(
  context: TasksContext,
  org: string,
  wg: string,
  target: Target,
  before: string | null = null,
): Promise<Involvement> {
  const nothing = { tasks: [], total: null, next: null, unverified: 0, truncated: false, older: false };
  // the newest epochs lead, so more of them than one request names leave out the oldest ones
  const held = await places(context, org, wg, target);
  const named = held.slice(0, PLACES_MAX);
  // without the key of its epoch a link's own entry cannot be verified either
  if (named.length === 0) return { ...nothing, unverified: 'link' in target ? 1 : 0 };
  const body = await answerOf(context, named, before);
  if (body === null) return { ...nothing, older: true };
  const order = [
    ...new Set(
      listOf(body.tasks)
        .filter(isRecord)
        .map((row) => row.task_id),
    ),
  ].filter(isUuid7);
  const asked = new Map(named.map((place) => [placeKey(wg, place.epoch, place.tag), place]));
  const firstReview = body.first_review_at as string | null;
  const entries: Entry[] = [];
  const links: PullLink[] = [];
  const hubTasks = new Map<unknown, Record<string, unknown>>();
  let unverified = 0;
  let truncated = held.length > named.length;
  for (const item of listOf(body.places).filter(isRecord)) {
    const place = asked.get(placeKey(String(item.wg_id), Number(item.epoch), String(item.tag)));
    const { answer } = item;
    if (place === undefined || !isRecord(answer)) continue;
    // the hub names the link on every page; it is an entry of its task, so it counts on the page of that task alone
    if (isLinkRow(answer.link) && order.includes(answer.link.task_id)) {
      // a link whose body does not open is left out and counted, as the tool does; one an older runner registered
      // without a body (`legacy`) stands as it is
      const link = await openLink(context.store, org, wg, place.epoch, place.tag, answer.link);
      if (link.code === null || link.code === 'legacy') links.push(link);
      else unverified += 1;
    }
    for (const row of listOf(answer.involved).filter(isRecord)) {
      const entry = await openEntry(place, row);
      if (entry === null) unverified += 1;
      else if (entry.role !== 'pushed') entries.push(entry);
      else entries.push({ ...entry, afterReview: firstReview !== null && entry.at > firstReview });
    }
    for (const row of listOf(answer.tasks).filter(isRecord)) {
      hubTasks.set(row.task_id, row);
      truncated ||= row.sessions_truncated === true;
    }
    truncated ||= answer.truncated === true;
  }
  for (const link of links) {
    const entry = linkEntry(link, entries);
    if (entry !== null) entries.push(entry);
  }
  entries.sort((a, b) => a.at.localeCompare(b.at));
  const tasks = order.flatMap((taskId): InvolvedTask[] => {
    const mine = entries.filter((entry) => entry.taskId === taskId);
    // nothing of the task could be verified: it is counted above, never shown
    if (mine.length === 0) return [];
    const row = hubTasks.get(taskId);
    const sessions = sessionsOf(row, mine);
    const listed = new Set(sessions.map((session) => session.sessionId));
    return [
      {
        taskId,
        state: typeof row?.state === 'string' ? row.state : null,
        roles: [...new Set(mine.map((entry) => entry.role))],
        asked: mine.filter((entry) => entry.role === 'asked').map((entry) => entry.userId!),
        sessions,
        sessionsCut: row?.sessions_truncated === true,
        unplaced: mine.filter((entry) => entry.sessionId === null || !listed.has(entry.sessionId)),
      },
    ];
  });
  return {
    tasks,
    total: body.total as number | null,
    next: body.next_before as string | null,
    unverified,
    truncated,
    older: false,
  };
}

/**
 * Records that the person asked `task` to work on `ref` (`POST /v1/workgroups/{wg}/pr-involvement`, role `asked`,
 * under the workgroup's current epoch with the origin `user:<me>`); whether the hub took it – a refusal (an older
 * hub, no key, no right) is never thrown, the instruction went out already.
 */
export async function recordAsk(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  ref: PullRef,
): Promise<boolean> {
  try {
    const [epoch, key] = await currentKey(context, org, wg);
    const tag = await prLinkTag(await prLinkKey(key), ref.repo, ref.number);
    const sealed = await sealPrLink(await prLinkBodyKey(key), {
      wgId: wg,
      epoch,
      tag,
      taskId: task,
      origin: `user:${context.store.getState().me.userId}`,
      repo: ref.repo,
      number: ref.number,
    });
    await context.client.request('POST', `/v1/workgroups/${encodeURIComponent(wg)}/pr-involvement`, {
      body: { id: uuid7(), epoch, tag, sealed, task_id: task, role: 'asked' },
    });
    return true;
  } catch {
    return false;
  }
}
