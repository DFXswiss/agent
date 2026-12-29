// Who took part in a pull request (ADR-650; twin of `src/agent_platform/involvement.py`): every task and session that
// touched a pull request, with its roles and times, for "Who worked on it" of a row of the "Pull requests" views and
// for a pull request looked up by its address (also one without a link).
//
// - `readInvolvement`: `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` under every epoch of the workgroup the
//   browser holds (the tag of each epoch from the pull request; a link whose body does not open, and one named by its
//   place alone, is read under its own epoch and tag only). Every row is opened with the workgroup key of the epoch,
//   bound to the row's workgroup, epoch, tag, task and origin (`device:<session>` or, for `asked`, `user:<person>`)
//   with its tag recomputed (`openPrLink`):
//   a row that does not open or does not fit the row shape is left out and counted (`unverified`). A link in an answer
//   is an entry too (`openLink`; one whose body does not open is left out and counted like a row): a person's link
//   `linked`, a device's link `created` (`adopted` when its session found the pull request open already, CI-02)
//   unless a row of its session says so. The hub answers a tag nothing names with the empty form; an older hub without
//   the route (`404`) gives nothing
//   but the link the row already holds (`older` when every read was such a `404`). Any other failure is thrown.
//   `truncated`: the hub cut a list, or the epochs together name more than `TASKS_MAX` tasks (the first ones stay).
//   The answer covers the workgroup `wg` only; the tool's `pr show` reads every workgroup the person may read.
// - The tasks come newest first (by their last entry; the bound keeps a link's task and then the earliest named ones),
//   each with its roles, first and last time,
//   the people who asked it and every session the hub names for it (main sessions and the subagents under them) with
//   the roles of that session; entries of no listed session (a person's, an older hub's) are `unplaced`. A review
//   carries the number of its reviewing session within the task (`review`: a session's verdict and its A38 comment are
//   one review), and a push after any review of the pull request is marked (`afterReview`; only the order is known).
//   The commits of a push are read in the tool (`pr show`); the task's operations show them in the browser.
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

/** The most tasks of one answer: the hub's bound of one tag (`TASKS_MAX` of `agent_hub.contexts.involvement`). */
export const TASKS_MAX = 100;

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
  /** The number of the reviewing session within its task. */
  review?: number;
  /** A push after a review of the pull request. */
  afterReview?: boolean;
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
  readonly firstAt: string;
  readonly lastAt: string;
  readonly asked: readonly string[];
  readonly sessions: readonly InvolvedSession[];
  /** The entries of no listed session: a person's link or request, or a session the hub did not name. */
  readonly unplaced: readonly Entry[];
}

export interface Involvement {
  readonly tasks: readonly InvolvedTask[];
  readonly unverified: number;
  /** The hub cut a list: the answer is incomplete. */
  readonly truncated: boolean;
  /** Every read was answered `404`: a hub without the route, which records no involvement. */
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

/** The key of a place among answers read before (`readInvolvement`'s `prefetched`, `responsible.ts` `readPull`). */
export const placeKey = (wg: string, epoch: number, tag: string): string => `${wg} ${epoch} ${tag}`;

/** The answer of a tag nothing names (the one read of `GET /v1/me/pr-involvement` leaves such a place out). */
const NOTHING: Record<string, unknown> = { link: null, involved: [], truncated: false, tasks: [] };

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
  };
}

const listOf = (value: unknown): readonly unknown[] => (Array.isArray(value) ? value : []);

/** The hub's answer for one tag; null from an older hub without the route (module comment). */
async function answerOf(
  context: TasksContext,
  wg: string,
  epoch: number,
  tag: string,
): Promise<Record<string, unknown> | null> {
  try {
    const body = await context.client.request(
      'GET',
      `/v1/workgroups/${encodeURIComponent(wg)}/pr-involvement/${epoch}/${encodeURIComponent(tag)}`,
    );
    if (!isRecord(body) || !Array.isArray(body.involved) || !Array.isArray(body.tasks)) {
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

/** `review` per reviewing session within its task and `afterReview` for a push after any review (module comment). */
function mark(entries: Entry[]): void {
  const reviewers = new Map<string, (string | null)[]>();
  let reviewed = false;
  for (const entry of entries) {
    if (entry.role === 'reviewed') {
      reviewed = true;
      const mine = reviewers.get(entry.taskId) ?? [];
      reviewers.set(entry.taskId, mine);
      if (!mine.includes(entry.sessionId)) mine.push(entry.sessionId);
      entry.review = mine.indexOf(entry.sessionId) + 1;
    }
    if (entry.role === 'pushed') entry.afterReview = reviewed;
  }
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

/** Every task and session involved in the pull request of `target` in `wg` (module comment); `prefetched`: the
 *  answers of the one read over every readable workgroup (`responsible.ts` `readPull`) by `placeKey` - a place it does
 *  not hold is one nothing names - instead of one read per tag. */
export async function readInvolvement(
  context: TasksContext,
  org: string,
  wg: string,
  target: Target,
  prefetched?: ReadonlyMap<string, Record<string, unknown>>,
): Promise<Involvement> {
  const entries: Entry[] = [];
  const links = new Map<string, PullLink>();
  const hubTasks = new Map<unknown, Record<string, unknown>>();
  let unverified = 0;
  let truncated = false;
  let answered = 0;
  // the row's own link stands only when it verified (opened, or `legacy` like a link in an answer); one that did not
  // is never shown and counted once - by the answer of its own tag when that carries the link, else after the reads
  const own = 'link' in target ? target.link : null;
  const ownKey = own === null ? null : `${own.epoch}/${own.tag}`;
  if (own !== null && (own.pull !== null || own.code === 'legacy')) links.set(ownKey!, own);
  let ownCounted = false;
  const read = await places(context, org, wg, target);
  for (const place of read) {
    const answer =
      prefetched === undefined
        ? await answerOf(context, wg, place.epoch, place.tag)
        : (prefetched.get(placeKey(wg, place.epoch, place.tag)) ?? NOTHING);
    if (answer === null) continue;
    answered += 1;
    if (isLinkRow(answer.link)) {
      if (`${place.epoch}/${place.tag}` === ownKey) ownCounted = true;
      // a link whose body does not open is left out and counted, as the tool does; one an older runner registered
      // without a body (`legacy`) stands as it is
      const link = await openLink(context.store, org, wg, place.epoch, place.tag, answer.link);
      if (link.code === null || link.code === 'legacy') links.set(`${place.epoch}/${place.tag}`, link);
      else unverified += 1;
    }
    // an answer of the one read is not checked as a whole (`readPull`): rows that are no list are none
    for (const row of listOf(answer.involved).filter(isRecord)) {
      const entry = await openEntry(place, row);
      if (entry === null) unverified += 1;
      else entries.push(entry);
    }
    for (const row of listOf(answer.tasks).filter(isRecord)) {
      hubTasks.set(row.task_id, row);
      truncated ||= row.sessions_truncated === true;
    }
    truncated ||= answer.truncated === true || answer.tasks_truncated === true;
  }
  if (ownKey !== null && !links.has(ownKey) && !ownCounted) unverified += 1;
  for (const link of links.values()) {
    const entry = linkEntry(link, entries);
    if (entry !== null) entries.push(entry);
  }
  entries.sort((a, b) => a.at.localeCompare(b.at));
  mark(entries);
  const named = [...new Set([...[...links.values()].map((link) => link.taskId), ...entries.map((e) => e.taskId)])];
  // the rows of every held epoch may name more tasks than the hub sends for one: the list keeps its bound
  const order = named.slice(0, TASKS_MAX);
  truncated ||= named.length > TASKS_MAX;
  const tasks = order.map((taskId): InvolvedTask => {
    // every task of `order` has an entry: a link gives one unless a row of its session does
    const mine = entries.filter((entry) => entry.taskId === taskId);
    const row = hubTasks.get(taskId);
    const sessions = sessionsOf(row, mine);
    const listed = new Set(sessions.map((session) => session.sessionId));
    return {
      taskId,
      state: typeof row?.state === 'string' ? row.state : null,
      roles: [...new Set(mine.map((entry) => entry.role))],
      firstAt: mine[0]!.at,
      lastAt: mine[mine.length - 1]!.at,
      asked: mine.filter((entry) => entry.role === 'asked').map((entry) => entry.userId!),
      sessions,
      unplaced: mine.filter((entry) => entry.sessionId === null || !listed.has(entry.sessionId)),
    };
  });
  // newest first (06-web.md section 12.4): the task that last took part leads; equal times keep their order
  const newest = [...tasks].sort((a, b) => b.lastAt.localeCompare(a.lastAt));
  return { tasks: newest, unverified, truncated, older: read.length > 0 && answered === 0 };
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
