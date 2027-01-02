// Who took part in a pull request (ADR-650; twin of `src/agent_platform/involvement.py`): every task and session that
// touched a pull request, with its roles and times, for "Who worked on it" of a row of the "Pull requests" views and
// for a pull request looked up by its address (also one without a link).
//
// - `readInvolvement`: one page of the tasks, `GET /v1/me/pr-involvement?at=…&limit=10` with the tag of the pull
//   request under every epoch of the workgroup the browser holds (LISTS-TOOK-PART; a link whose body does not open, and
//   one named by its place alone, is read under its own epoch and tag only), so a task under several epochs is one
//   entry and counts once. More tags than an address carries (`PLACES_MAX`) go in the body of the `POST` of the same
//   path: only one answer has an order and a total. Past `PLACES_POSTED` the list page leaves the oldest epochs out,
//   which `truncated` says, and there is no total; the lookup, the deep link and who made the pull request are read
//   under every epoch, in several requests that bring ten tasks together (`readEveryPart`), and an opened row
//   (`firstInvolved`) reads on from the newest epochs until it holds ten tasks (`readFirstPart`). The tasks stand in the
//   hub's order, the one that took part last first, with the hub's total (null: more than it counts) and `next`, the
//   `before` of the page after it. Every row is opened with the workgroup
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
import { presentRepo, repoSpans, spanHolds, type RepoSpan } from './repoNames';
import type { PullLink } from './state';

/** The tasks of one page: what the preview shows, and what the list page reads on with. */
export const TASKS_PAGE = 10;

/** The tags the address and the body of one request name at most (`PLACES_MAX` and `PLACES_POSTED` of
 *  `agent_hub.contexts.who`). */
export const PLACES_MAX = 200;
export const PLACES_POSTED = 1000;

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
  /** Further tasks took part or may have: a next page, or epochs or tasks left out (`TookPart.cut`). */
  readonly more: boolean;
  readonly unverified: number;
  /** The hub left out rows or sessions of a task of the page, or tasks are missing (`TookPart.cut`). */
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
  /** The name of the repository the tag was computed from and the time its rows are of (`repoSpans`). */
  readonly span?: RepoSpan;
}

/** Whether a row of the place is of the pull request asked for, by its time. */
export const placeHolds = ({ span }: Place, at: string): boolean => span === undefined || spanHolds(span, at);

/** The key of a place among those a request names (`readTookPart`). */
export const placeKey = (wg: string, epoch: number, tag: string): string => `${wg} ${epoch} ${tag}`;

/** A place as `at` of `/v1/me/pr-involvement` names it. */
const placeAt = ({ wg, epoch, tag }: Place): string => `${wg}.${epoch}.${tag}`;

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

/** The hub's page of the tasks that took part under the places asked for. */
export interface TookPart {
  /** The answer of each place a link or a row of the page names (`placeKey`); a place nothing names has none. */
  readonly answers: ReadonlyMap<string, Record<string, unknown>>;
  /** The task rows of the page in the hub's order. */
  readonly tasks: readonly Record<string, unknown>[];
  /** Every task that took part; null: more than the hub counts, or places left out (`cut`). */
  readonly total: number | null;
  readonly next: string | null;
  readonly firstReviewAt: string | null;
  /** Asked for with `made`: the oldest rows in which a session made the pull request, each with its place, and the
   *  tasks that may answer for it, whatever the page. */
  readonly made: readonly Record<string, unknown>[];
  readonly madeTasks: readonly Record<string, unknown>[];
  /** Tasks may be missing: more places than one request takes, the last of them not asked for, or the answers of several
   *  requests that name more tasks than one page (`joined`). */
  readonly cut: boolean;
}

const NOBODY: TookPart = {
  answers: new Map(),
  tasks: [],
  total: 0,
  next: null,
  firstReviewAt: null,
  made: [],
  madeTasks: [],
  cut: false,
};

/** The page behind `before` (null: the first one) of at most `limit` tasks that took part under `held`, whose last places
 *  are left out past the bound; without a place nothing is asked. `limit` 0 goes with `made` alone; `oldest` is the
 *  hub's order the other way round (contracts/changes/LISTS-TOOK-PART-SORT.md). Null from an older hub without the
 *  route (module comment). */
export async function readTookPart(
  context: TasksContext,
  held: readonly Place[],
  before: string | null,
  made: boolean,
  limit = TASKS_PAGE,
  oldest = false,
): Promise<TookPart | null> {
  const named = held.slice(0, PLACES_POSTED);
  if (named.length === 0) return NOBODY;
  const at = named.map(placeAt);
  const path = '/v1/me/pr-involvement';
  let body: unknown;
  try {
    if (at.length > PLACES_MAX) {
      const page = { at, limit, ...(before !== null && { before }), ...(made && { made }) };
      body = await context.client.request('POST', path, { body: { ...page, ...(oldest && { sort: 'oldest' }) } });
    } else {
      const query = new URLSearchParams([...at.map((place) => ['at', place]), ['limit', String(limit)]]);
      if (before !== null) query.set('before', before);
      if (made) query.set('made', '1');
      if (oldest) query.set('sort', 'oldest');
      body = await context.client.request('GET', `${path}?${query.toString()}`);
    }
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return null;
    throw error;
  }
  // a hub before the numbers of the reviews says nothing of the first one: its page is one all the same
  const firstReviewAt = isRecord(body) ? (body.first_review_at ?? null) : null;
  if (
    !isRecord(body) ||
    !Array.isArray(body.places) ||
    !Array.isArray(body.tasks) ||
    !(body.total === null || isCount(body.total)) ||
    !(body.next_before === null || typeof body.next_before === 'string') ||
    !(firstReviewAt === null || typeof firstReviewAt === 'string')
  ) {
    throw new HubError('unavailable', 200);
  }
  const asked = new Set(named.map((place) => placeKey(place.wg, place.epoch, place.tag)));
  const answers = new Map<string, Record<string, unknown>>();
  for (const item of body.places.filter(isRecord)) {
    const key = placeKey(String(item.wg_id), Number(item.epoch), String(item.tag));
    if (asked.has(key) && isRecord(item.answer)) answers.set(key, item.answer);
  }
  const cut = held.length > named.length;
  return {
    answers,
    tasks: body.tasks.filter(isRecord),
    total: cut ? null : body.total,
    next: body.next_before,
    firstReviewAt,
    made: listOf(body.made).filter(isRecord),
    madeTasks: listOf(body.made_tasks).filter(isRecord),
    cut,
  };
}

/** An answer of one of several requests: the hub numbers the reviews among the places it was asked for, so its numbers
 *  say nothing of all of them and are left out. */
const unnumbered = (answer: Record<string, unknown>): Record<string, unknown> => ({
  ...answer,
  involved: listOf(answer.involved)
    .filter(isRecord)
    .map((row) => ({ ...row, review: undefined })),
});

/** The row of each task among `rows`: of several the first one, which is that of the newest epochs. */
export function taskRows(rows: readonly Record<string, unknown>[]): Map<unknown, Record<string, unknown>> {
  const found = new Map<unknown, Record<string, unknown>>();
  for (const row of rows) if (!found.has(row.task_id)) found.set(row.task_id, row);
  return found;
}

/** The first tasks of the answers of several requests; `unread`: places are left that none of them asked for. Each answer
 *  has an order of its own; the one with the newest epochs leads, and of a task several of them name its row counts,
 *  whether it stands there in the list or among those that made the pull request. There is a total only where every task
 *  of each stands on its page and all of them on this one. Else `cut` says that tasks are missing, and `next` only that
 *  an answer has more. */
function joined(pages: readonly TookPart[], unread: boolean): TookPart {
  const facts = taskRows(pages.flatMap(({ tasks, madeTasks }) => [...tasks, ...madeTasks]));
  const newest = (row: Record<string, unknown>) => facts.get(row.task_id)!;
  const rows = taskRows(pages.flatMap(({ tasks }) => tasks));
  const next = pages.find((page) => page.next !== null)?.next ?? null;
  // an answer asked for no task has no next page: only its total says that it leaves tasks out
  const short = pages.some(({ tasks, total }) => total === null || total > tasks.length);
  const cut = unread || next !== null || rows.size > TASKS_PAGE || short;
  const reviews = pages.flatMap(({ firstReviewAt }) => (firstReviewAt === null ? [] : [firstReviewAt]));
  return {
    answers: new Map(pages.flatMap(({ answers }) => [...answers].map(([key, answer]) => [key, unnumbered(answer)]))),
    tasks: [...rows.values()].slice(0, TASKS_PAGE).map(newest),
    total: cut ? null : rows.size,
    next,
    firstReviewAt: reviews.sort()[0] ?? null,
    made: pages.flatMap((page) => page.made),
    madeTasks: pages.flatMap((page) => page.madeTasks).map(newest),
    cut,
  };
}

/** Who made the pull request, its links and the first tasks that took part under all of `held`, however many places: past
 *  the bound of one request several are read, the newest epochs first, so no epoch is left out. Each is asked only for the
 *  tasks missing to ten, as in `readFirstPart`, and once there are ten for none: its links and who made the pull request
 *  come all the same. */
export async function readEveryPart(context: TasksContext, held: readonly Place[]): Promise<TookPart | null> {
  if (held.length <= PLACES_POSTED) return readTookPart(context, held, null, true);
  const pages: TookPart[] = [];
  let missing = TASKS_PAGE;
  for (let from = 0; from < held.length; from += PLACES_POSTED) {
    const page = await readTookPart(context, held.slice(from, from + PLACES_POSTED), null, true, missing);
    if (page === null) return null;
    pages.push(page);
    missing -= page.tasks.length;
  }
  return joined(pages, false);
}

/** The first tasks that took part, for a list of ten: past the bound of one request the places are read in several, the
 *  newest epochs first, each asked only for what is missing to ten. All answers together never bring more than ten
 *  tasks, one that stands in two of them counted twice; what is not read then is said by `cut`. */
export async function readFirstPart(context: TasksContext, held: readonly Place[]): Promise<TookPart | null> {
  if (held.length <= PLACES_POSTED) return readTookPart(context, held, null, false);
  const pages: TookPart[] = [];
  let missing = TASKS_PAGE;
  let from = 0;
  for (; from < held.length && missing > 0; from += PLACES_POSTED) {
    const page = await readTookPart(context, held.slice(from, from + PLACES_POSTED), null, false, missing);
    if (page === null) return null;
    pages.push(page);
    missing -= page.tasks.length;
  }
  return joined(pages, from < held.length);
}

/** The tags to read: every held epoch of the pull request, the newest first, also under the former names of its
 *  repository (`repoSpans`), or the link's own tag when its body did
 *  not open or only its place is known. */
export async function placesOf(context: TasksContext, org: string, wg: string, target: Target): Promise<Place[]> {
  const keys = orgEntry(context.store.getState().orgs, org).keys;
  const ref = 'ref' in target ? target.ref : 'link' in target ? target.link.pull : null;
  if (ref === null) {
    const { epoch, tag } = 'link' in target ? target.link : (target as { readonly place: LinkPlace }).place;
    const key = keys.get(epochKey(WG, wg, epoch));
    return key === undefined ? [] : [{ wg, epoch, tag, key }];
  }
  const spans = repoSpans(context.store, org, ref.repo);
  // side by side: no tag needs another one, and a wait for each of a thousand epochs takes a second
  const found = await Promise.all(
    heldEpochs(context.store, org, wg).map(async (epoch): Promise<Place[]> => {
      const key = keys.get(epochKey(WG, wg, epoch))!;
      const linkKey = await prLinkKey(key);
      return Promise.all(
        spans.map(async (span) => ({ wg, epoch, key, span, tag: await prLinkTag(linkKey, span.repo, ref.number) })),
      );
    }),
  );
  return found.flat();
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

/** The tasks of `target` in `wg` as `read` asks for them under the places of the pull request. */
async function involvedIn(
  context: TasksContext,
  org: string,
  wg: string,
  target: Target,
  read: (held: readonly Place[]) => Promise<TookPart | null>,
): Promise<Involvement> {
  const held = await placesOf(context, org, wg, target);
  // without the key of its epoch a link's own entry cannot be verified either
  if (held.length === 0) return { ...NOTHING, unverified: 'link' in target ? 1 : 0 };
  return involvementOf(context, org, held, await read(held));
}

/** The page behind `before` (null: the first one) of the tasks involved in the pull request of `target` in `wg` (module
 *  comment): the list page, with `oldest` in the hub's order the other way round. */
export const readInvolvement = (
  context: TasksContext,
  org: string,
  wg: string,
  target: Target,
  before: string | null = null,
  oldest = false,
): Promise<Involvement> =>
  involvedIn(context, org, wg, target, (held) => readTookPart(context, held, before, false, TASKS_PAGE, oldest));

/** The first ten of these tasks (`readFirstPart`): what an opened row shows. */
export const firstInvolved = (context: TasksContext, org: string, wg: string, target: Target): Promise<Involvement> =>
  involvedIn(context, org, wg, target, (held) => readFirstPart(context, held));

const NOTHING: Involvement = {
  tasks: [],
  total: null,
  next: null,
  more: false,
  unverified: 0,
  truncated: false,
  older: false,
};

/** The row of a task the answers of two places name. Those of one request name the same sessions. Those of two may not:
 *  each holds the oldest sessions and the ones its own entries name, so the sessions of both count, and all else is the
 *  row of the newer epoch. The order is the hub's, never one made here: the sessions of the newer row as it names them,
 *  then those the older one alone names, as that one does. */
function joinedTask(newer: Record<string, unknown> | undefined, older: Record<string, unknown>) {
  if (newer === undefined) return older;
  const sessions = listOf(newer.sessions).filter(isRecord);
  const known = new Set(sessions.map((session) => session.session_id));
  const further = listOf(older.sessions)
    .filter(isRecord)
    .filter((session) => !known.has(session.session_id));
  return { ...newer, sessions: [...sessions, ...further] };
}

/** The tasks of the page of one workgroup's places with what each did (module comment); null: an older hub. */
export async function involvementOf(
  context: TasksContext,
  org: string,
  held: readonly Place[],
  page: TookPart | null,
): Promise<Involvement> {
  if (page === null) return { ...NOTHING, older: true };
  const order = [...new Set(page.tasks.map((row) => row.task_id))].filter(isUuid7);
  const firstReview = page.firstReviewAt;
  const entries: Entry[] = [];
  const links: PullLink[] = [];
  const hubTasks = new Map<unknown, Record<string, unknown>>();
  let unverified = 0;
  let truncated = page.cut;
  for (const place of held) {
    const answer = page.answers.get(placeKey(place.wg, place.epoch, place.tag));
    if (answer === undefined) continue;
    // the hub names the link on every page; it is an entry of its task, so it counts on the page of that task alone
    if (isLinkRow(answer.link) && order.includes(answer.link.task_id)) {
      // a link whose body does not open is left out and counted, as the tool does; one an older runner registered
      // without a body (`legacy`) stands as it is
      const link = await openLink(context.store, org, place.wg, place.epoch, place.tag, answer.link);
      if (link.code !== null && link.code !== 'legacy') unverified += 1;
      else if (placeHolds(place, link.createdAt)) links.push(link);
    }
    for (const row of listOf(answer.involved).filter(isRecord)) {
      const entry = await openEntry(place, row);
      if (entry === null) unverified += 1;
      else if (!placeHolds(place, entry.at)) continue;
      else if (entry.role !== 'pushed') entries.push(entry);
      else entries.push({ ...entry, afterReview: firstReview !== null && entry.at > firstReview });
    }
    for (const row of listOf(answer.tasks).filter(isRecord)) {
      // the newest epoch comes first
      hubTasks.set(row.task_id, joinedTask(hubTasks.get(row.task_id), row));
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
  const more = page.next !== null || page.cut;
  return { tasks, total: page.total, next: page.next, more, unverified, truncated, older: false };
}

/**
 * Records that the person asked `task` to work on `ref` (`POST /v1/workgroups/{wg}/pr-involvement`, role `asked`,
 * under the workgroup's current epoch with the origin `user:<me>`). A refusal is thrown; `id` is the row's own, so an
 * attempt repeated after a lost answer names the same row.
 */
export async function recordAsk(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  ref: PullRef,
  id: string = uuid7(),
): Promise<void> {
  const [epoch, key] = await currentKey(context, org, wg);
  const repo = presentRepo(context.store, org, ref.repo);
  const tag = await prLinkTag(await prLinkKey(key), repo, ref.number);
  const sealed = await sealPrLink(await prLinkBodyKey(key), {
    wgId: wg,
    epoch,
    tag,
    taskId: task,
    origin: `user:${context.store.getState().me.userId}`,
    repo,
    number: ref.number,
  });
  await context.client.request('POST', `/v1/workgroups/${encodeURIComponent(wg)}/pr-involvement`, {
    body: { id, epoch, tag, sealed, task_id: task, role: 'asked' },
  });
}
