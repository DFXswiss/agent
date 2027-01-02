// Every open pull request of the repositories of the organization's overview setting (ADR-1516 section 10, the owner's
// order of 2026-12-22; contracts/changes/PULLS-EVERY-OPEN.md): `GET /v1/orgs/{org}/pulls/open-all`, the full list of
// the one page "Pull Requests" while the feature `pulls_one_page` is on.
//
// - `loadOpenAll`: one page of the pull requests of a kind with the hub's filters and order; `total` is the
//   hub's stored figure for exactly these filters, null for a set of filters it keeps none for (ADR-1516 section 13),
//   and `uncounted` names the repositories it holds no current read of. Each row carries the hub's state, blockers,
//   responsible task and person and who acts next.
// - `readOpenAll`: the pages `pages` of one list, read one after the other from the first, each after the last row of
//   the one before - the rows the end of the list asked for. With the answer of the pages before (`held`) only the ones
//   that follow it are read; every other read of the page reads all of them anew. The total and the next page are those
//   of the last page read.
// - The query `form` asks the hub for the states, actors and totals below; a client from before #4386 sends none and
//   gets its former words. A hub from before does not know the parameter and refuses it (`400 request_invalid`): the
//   page is then asked for once more without it, and its one state `review` is read as it is - but only where that hub
//   means the same pull requests by the query (`formerlyKnown`); else the read fails and no wider list is shown.
//
// The client computes nothing of this: the state, the blockers, the person, the total and the order are the hub's.
import { holdOf, type MergeHold } from '../merges/tree';
import { NOBODY } from '../pulls/filters';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import { FORM_WG, setPerson, unknownParameter } from './openCounts';
import { OverviewError } from './overview';

/** The kinds of list: every pull request, the feature and the release pull requests (the stored fact `release`). */
export const KINDS = ['all', 'feature', 'release'] as const;
export type OpenKind = (typeof KINDS)[number];
/** The states of a row in the order `sort=state` orders them (ADR-1516 sections 10 and 13). */
export const STATES = ['draft', 'conflict', 'red', 'review_defects', 'review_missing', 'waiting', 'ready'] as const;
/** The former state of both `review_defects` and `review_missing`: the filter of a kept address, which the hub answers
 *  with both, and the state of a row of a hub from before they were split. */
export const REVIEW = 'review';
export type OpenState = (typeof STATES)[number] | typeof REVIEW;
/** What keeps a pull request from its merge, as the hub names it. */
export const BLOCKERS = [
  'draft',
  'conflict',
  'merge_state',
  'checks_red',
  'checks_running',
  'checks_none',
  'review1_missing',
  'review1_defects',
  'review2_missing',
  'review2_defects',
  'superseded',
  'release',
] as const;
export type Blocker = (typeof BLOCKERS)[number];
/** Who acts next. */
export const NEXT = ['session', 'person', 'author', 'merge', 'ci', 'hub', 'release'] as const;
export type NextActor = (typeof NEXT)[number];
/** Who acts next on a counted pull request: only a release pull request has the actor `release`, and no count of the
 *  open ones holds one, so its figure is always 0 (ADR-1516 section 18). */
export const COUNTED_NEXT = NEXT.filter((next): next is Exclude<NextActor, 'release'> => next !== 'release');
/** Which state of its next step holds (ADR-3368): `idle` says that nothing works on the pull request, `hidden` that its
 *  task lies in a workgroup the reader does not read. */
export const WORK_KINDS = ['running', 'ordered', 'waiting', 'owner', 'idle', 'hidden'] as const;
export type WorkKind = (typeof WORK_KINDS)[number];
/** Who has the next step; the first four are named with their ID. */
export const WORK_ACTORS = ['session', 'review', 'operation', 'test_run', 'hub', 'checks', 'github', 'owner'] as const;
export type WorkActor = (typeof WORK_ACTORS)[number];
/** The next steps, for `idle` what is missing (`agent_hub.coordinator.nextstep.STEPS`). */
export const WORK_STEPS = [
  'quick_checks',
  'review_1',
  'review_2',
  'fix_review',
  'fix_checks',
  'rerun',
  'conflict',
  'closing',
  'ask',
  'write_back',
  'hand_back',
  'checks_pending',
  'checks_held',
  'light_missing',
  'fork_head',
  'auto_fix',
  'conflict_list',
  'rerun_pending',
  'turn_open',
  'no_change_yet',
  'merge_unknown',
  'review_running',
  'quick_running',
  'work_running',
  'fix_running',
  'other_job',
  'person_asked',
  'person_wait',
  'ready_pending',
  'merge_pending',
  'change_unread',
  'carry_pending',
  'review2_unread',
  'silent',
  'person_merge',
  'earlier_open',
  'heavy_queue',
  'base_red',
  'rounds_pause',
  'session_asked',
  'review_waits_device',
  'review_refused',
  'parked',
  'session_busy',
  'session_paused',
  'session_updating',
  'session_offline',
  'no_device',
  'read_throttled',
  'read_failed',
  'not_tied',
  'not_core',
  'not_read_yet',
  'merge',
  'merge_queued',
  'release_merge',
  'work',
  'no_task',
  'not_led',
  'not_seen',
  'head_unread',
  'step_failed',
  'unknown',
] as const;
export type WorkStep = (typeof WORK_STEPS)[number];
/** What repeats without an end on a pull request (ADR-4718): its rounds of defects and repairs, or its job. */
export const WORK_REPEATS = ['many_rounds', 'job_again'] as const;
export type WorkRepeats = (typeof WORK_REPEATS)[number];
/** The list's own filter "Age": open for longer than 24 hours, 7 days or 30 days. While the feature `pulls_age_filter`
 *  is on the query `age` is the page's instead (`core/pulls/age.ts`: `24h`, `3d`, `7d`; ADR-1516 section 11). */
export const AGES = ['day', 'week', 'month'] as const;
/** The orders the hub sorts by; the first is its default. */
export const SORTS = ['newest', 'oldest', 'changed', 'state'] as const;
/** `person=none`: the open pull requests without a responsible task, so without a responsible person. */
export const NO_TASK = NOBODY;
/** The rows of one page of the hub (`agent_hub.pulls.every.OPEN_ALL_MAX`). */
export const OPEN_ALL_PAGE = 50;

/** What happens next on a pull request, as the hub worked it out and stored it (ADR-3368). A time the hub does not know is null. */
export interface OpenWork {
  readonly kind: WorkKind;
  /** Null only for `hidden`. */
  readonly step: WorkStep | null;
  /** The hub's own word of a step that is `unknown`, the class of the error of `step_failed`. */
  readonly unknown: string | null;
  readonly by: { readonly kind: WorkActor; readonly id: string | null } | null;
  readonly since: string | null;
  /** By when the state must have ended; for `idle` the latest time the hub acts again by itself. */
  readonly until: string | null;
  /** `until` passed, by the hub's clock. */
  readonly overdue: boolean;
  /** Only with the step `heavy_queue`: the place in the queue for the heavy runs of the task, 1 for the next one. */
  readonly place?: number;
  /** What repeats without an end, and how often; null without it, and from a hub before ADR-4718. */
  readonly repeats: { readonly reason: WorkRepeats; readonly count: number } | null;
}

export interface OpenAllPull {
  /** The hub's ID of the pull request: the `after` of the next page. */
  readonly id: string;
  /** `owner/name` as the setting names it. */
  readonly repo: string;
  readonly number: number;
  readonly title: string;
  readonly author: string;
  readonly draft: boolean;
  readonly base: string;
  readonly release: boolean;
  readonly createdAt: string;
  readonly updatedAt: string;
  /** The newest change the hub's reader saw: the pull request, a check of its head or one of its review comments. */
  readonly changedAt: string;
  readonly state: OpenState;
  readonly blockers: readonly Blocker[];
  /** The condition of the hub's merge that holds a `waiting` one whose reviews, checks and merge state are clean. */
  readonly mergeHold: MergeHold | null;
  /** The responsible task of a workgroup the reader reads, null without one. */
  readonly task: { readonly id: string; readonly number: number | null } | null;
  /** The responsible task lies in a workgroup the reader does not read. */
  readonly taskHidden: boolean;
  readonly personId: string | null;
  readonly next: NextActor;
  /** Null until the hub worked it out for the first time. */
  readonly work: OpenWork | null;
}

/** The filters and the order of one list ('' or absent: none). */
export interface OpenAllQuery {
  readonly kind: OpenKind;
  readonly repo?: string;
  readonly state?: string;
  /** One of `NEXT`. */
  readonly next?: string;
  /** A user ID, `NO_TASK`, `hidden` (`core/pulls/filters.ts`) or absent: of every workgroup the reader reads. */
  readonly person?: string | null;
  readonly age?: string;
  readonly sort?: string;
}

/** The answer of one or more pages: every row read, the hub's total of the whole list (null where it keeps none), the
 *  repositories without a current read and the `after` of the next page (null on the last). */
export interface OpenAll {
  readonly total: number | null;
  readonly uncounted: number;
  readonly pulls: readonly OpenAllPull[];
  readonly next: string | null;
}

function invalid(): never {
  throw new OverviewError('response_invalid');
}

const isCount = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value) && value >= 0;
const isText = (value: unknown): value is string => typeof value === 'string';
const oneOf = <T extends string>(list: readonly T[], value: unknown): value is T =>
  typeof value === 'string' && (list as readonly string[]).includes(value);

function task(value: unknown): OpenAllPull['task'] {
  if (value === null) return null;
  if (!isRecord(value) || !isText(value.id) || !(value.number === null || isCount(value.number))) invalid();
  return { id: value.id, number: value.number };
}

const isTextOrNull = (value: unknown): value is string | null => value === null || isText(value);

function actor(value: unknown): OpenWork['by'] {
  if (value === null) return null;
  if (!isRecord(value) || !oneOf(WORK_ACTORS, value.kind) || !isTextOrNull(value.id)) invalid();
  return { kind: value.kind, id: value.id };
}

function repeats(value: unknown): OpenWork['repeats'] {
  if (value === undefined || value === null) return null;
  if (!isRecord(value) || !oneOf(WORK_REPEATS, value.reason) || !isCount(value.count)) invalid();
  return { reason: value.reason, count: value.count };
}

function work(value: unknown): OpenWork | null {
  if (value === null) return null;
  if (
    !isRecord(value) ||
    !oneOf(WORK_KINDS, value.kind) ||
    !(value.step === null || oneOf(WORK_STEPS, value.step)) ||
    !isTextOrNull(value.unknown) ||
    !isTextOrNull(value.since) ||
    !isTextOrNull(value.until) ||
    typeof value.overdue !== 'boolean' ||
    !(value.place === undefined || isCount(value.place))
  ) {
    invalid();
  }
  // a step added after a page may have been loaded comes as `unknown` with its word (`agent_hub.pulls.every._work`)
  const later = value.step === 'unknown' && oneOf(WORK_STEPS, value.unknown) ? value.unknown : null;
  return {
    kind: value.kind,
    step: later ?? value.step,
    unknown: later === null ? value.unknown : null,
    by: actor(value.by),
    since: value.since,
    until: value.until,
    overdue: value.overdue,
    ...(value.place === undefined ? {} : { place: value.place }),
    repeats: repeats(value.repeats),
  };
}

function pull(value: unknown): OpenAllPull {
  if (
    !isRecord(value) ||
    !isText(value.id) ||
    !isText(value.repo) ||
    !isCount(value.number) ||
    !isText(value.title) ||
    !isText(value.author) ||
    typeof value.draft !== 'boolean' ||
    !isText(value.base) ||
    typeof value.release !== 'boolean' ||
    !isText(value.created_at) ||
    !isText(value.updated_at) ||
    !isText(value.changed_at) ||
    !oneOf<OpenState>([...STATES, REVIEW], value.state) ||
    !Array.isArray(value.blockers) ||
    !value.blockers.every((blocker: unknown) => oneOf(BLOCKERS, blocker)) ||
    typeof value.task_hidden !== 'boolean' ||
    !(value.person_id === null || isText(value.person_id)) ||
    !oneOf(NEXT, value.next)
  ) {
    invalid();
  }
  const mergeHold = holdOf(value.merge_hold);
  if (mergeHold === undefined) invalid();
  return {
    id: value.id,
    repo: value.repo,
    number: value.number,
    title: value.title,
    author: value.author,
    draft: value.draft,
    base: value.base,
    release: value.release,
    createdAt: value.created_at,
    updatedAt: value.updated_at,
    changedAt: value.changed_at,
    state: value.state,
    blockers: value.blockers as Blocker[],
    mergeHold,
    task: task(value.task),
    taskHidden: value.task_hidden,
    personId: value.person_id,
    next: value.next,
    work: work(value.work),
  };
}

/** The query of one page: only the filters that are set, the default order left out; `limit` the rows of the page
 *  (null: the hub's `OPEN_ALL_PAGE`). */
export function openAllQuery(query: OpenAllQuery, after: string | null, limit: number | null = null): URLSearchParams {
  const found = new URLSearchParams();
  if (query.kind !== 'feature') found.set('kind', query.kind);
  for (const name of ['repo', 'state', 'next', 'age'] as const) {
    const value = query[name];
    if (value !== undefined && value !== '') found.set(name, value);
  }
  if (query.person !== undefined && query.person !== '') setPerson(found, query.person);
  if (query.sort !== undefined && query.sort !== '' && query.sort !== SORTS[0]) found.set('sort', query.sort);
  if (limit !== null) found.set('limit', String(limit));
  if (after !== null) found.set('after', after);
  return found;
}

/** Whether a hub from before `form` can answer exactly `query`. It has one state for both states of a review, which would
 *  be a wider list under the same filter, and a person goes to no hub from before the present form. */
function formerlyKnown(query: OpenAllQuery): boolean {
  if (query.person !== undefined && query.person !== null && query.person !== '') return false;
  return query.state !== 'review_defects' && query.state !== 'review_missing';
}

/** One page of the list after the pull request `after` (null: the first page). */
export async function loadOpenAll(
  context: TasksContext,
  org: string,
  query: OpenAllQuery,
  after: string | null,
  limit: number | null = null,
): Promise<OpenAll> {
  const route = `/v1/orgs/${encodeURIComponent(org)}/pulls/open-all`;
  const search = openAllQuery(query, after, limit);
  // without a person both forms mean the same, and the one before is known to a hub that is not deployed yet as well
  if (!search.has('form')) search.set('form', FORM_WG);
  const body = await context.client.request('GET', `${route}?${search.toString()}`).catch((error: unknown) => {
    if (!unknownParameter(error)) throw error;
    if (!formerlyKnown(query)) invalid();
    const former = openAllQuery(query, after, limit).toString();
    return context.client.request('GET', former === '' ? route : `${route}?${former}`);
  });
  if (
    !isRecord(body) ||
    !(body.total === null || isCount(body.total)) ||
    !isCount(body.uncounted) ||
    !Array.isArray(body.pulls) ||
    typeof body.more !== 'boolean' ||
    !(body.next === null || isText(body.next))
  ) {
    invalid();
  }
  return {
    total: body.total,
    uncounted: body.uncounted,
    pulls: body.pulls.map(pull),
    next: body.more ? body.next : null,
  };
}

/** The pages of one list a read covers: the rows of each page read and how many pages were asked for (`pages`), so the
 *  page knows whether a further page it asked for is read yet. */
export interface OpenPages extends OpenAll {
  readonly pages: number;
}

/** The pages `pages` of one list, one after the other from the first or after `held` (module comment). */
export async function readOpenAll(
  context: TasksContext,
  org: string,
  query: OpenAllQuery,
  pages: number,
  held: OpenPages | null,
): Promise<OpenPages> {
  let answer: OpenAll = held ?? (await loadOpenAll(context, org, query, null));
  const pulls = [...answer.pulls];
  for (let page = held?.pages ?? 1; page < pages && answer.next !== null; page += 1) {
    answer = await loadOpenAll(context, org, query, answer.next);
    pulls.push(...answer.pulls);
  }
  return { ...answer, pulls, pages };
}
