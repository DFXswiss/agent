// Pull-request links of a workgroup (KOR-48, ADR-084 section 1, 03-api.md section 4, 04-crypto.md section 4.11a):
//
// - `loadLinks`: `GET /v1/workgroups/{wg}/pr-links?task=&cursor=&limit=` (newest first, `LIST_LIMIT` per page, the
//   next page with the answer's `next_cursor`) into the `pulls` slice; failures are recorded in the list, never
//   thrown. The workgroup's list asks only for the open links (`state=open`, contracts/changes/PR-LIST-OPEN.md; the
//   hub answers the counted link of each pull request, PR-LINK-SAME); a task's list holds all of its links. Only the
//   newest read of a list writes it: a read that a later one of the same list overtook (a page that reads anew while an older read still opens its rows) writes neither its answer nor its
//   failure, so a list never goes back to an older state of the hub. Lists share their rows: a row that a read which
//   began later wrote, of whichever list, stays over the answer of a read that began before it (`listPage`), so a slow
//   first read of one list never puts an older row over the one a later read of another list brought. Every row carries the merge state the platform keeps (`watch`, ADR-608),
//   which the row shows at once (`core/pulls/view.ts`). Which tasks have links, and how many, the hub says on the task row (`pr_links`, `pr_open`,
//   contracts/changes/PR-LINKS.md): the situation view loads a task's own list only when its row names links (or its
//   record is `blocked/conflict_untold`) and never reads the links of the whole workgroup to filter them per task. A
//   hub must not slip another task's link into a task's list: rows of other tasks are left out - except a closed
//   task's link the hub marks `watching_task_id` with this task (ADR-608, adopted links: the task works on it, and its
//   conflict and `untold` are this task's); its body stays bound to the task that opened it.
// - Every row carries the hub's `outcome` (`merged`, `closed`) and `outcome_at` (GitHub's time; the hub's time of the
//   conflict watch's read for a merge the hub booked before the device reported it), both null while the pull request
//   is open or nothing was reported; a row without them (an older hub) is refused as the old form. A link
//   with an outcome is shown as it is and no device is asked for its state (`core/pulls/view.ts` `displayOf`).
// - `openLink`: a row as the browser shows it. The sealed body is opened with the workgroup key of the row's epoch,
//   bound to the row's workgroup, epoch, tag, task and origin (`device:<session_id>` or `user:<linked_by>`) and its
//   tag recomputed (`openPrLinkBody`, which also says whether the session adopted the pull request, CI-02): a hub can
//   move a link to no other task, workgroup, origin or pull request. A row
//   without a body (an older runner: `legacy`), without the epoch's key or whose body does not open keeps its
//   metadata and shows "details unavailable" with its task. A row may carry the link's `auto_merge` as the hub decided
//   it (ADR-695, `core/pulls/autoMerge.ts`); a malformed one refuses the row like a malformed outcome. A row may carry
//   `untold` (ADR-608, the bound): since when and why the hub could not have the link's conflict told, or nobody read
//   the link; kept as the hub sent it and shown on the situation view's line (`ui/screens/home/PullLine.tsx`); a
//   malformed one or an unknown reason refuses the row like a malformed `watch`. A row carries nothing of auto-fix
//   (ADR-1088): with `autoFix` (the lists that show rows, `ui/pulls/LinkList.tsx` `useLinks`) each loaded page, and a
//   pull request a person linked, is followed by the read of its pull requests' auto-fix by repository and number
//   (`readAutoFix` of `core/pulls/autoFix.ts`, one request per page while the hub has the feature on).
// - `findLinks`: the links of a pasted pull request under every epoch of the workgroup the browser holds (the tag of
//   each epoch, `GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}`; `404` is none) – a pull request linked already is
//   shown with its task, never moved silently (idea 40).
// - `linkPull`: when no link exists, `POST /v1/workgroups/{wg}/pr-links {epoch, tag, sealed, task_id}` under the
//   workgroup's current epoch with the origin `user:<me>` (`wg:write`); `201 {created:true, link}` or, for a tag
//   linked meanwhile, `200 {created:false, link}`.
// - `unlinkPull`: `DELETE /v1/workgroups/{wg}/pr-links/{epoch}/{tag}` of a person's link (`404` counts as done; the
//   hub keeps a device's link, `409 id_conflict`).
// - The workgroup's list (contracts/changes/PR-AGE-RESPONSIBLE.md): each row may carry `assignee_id` (the person a
//   member set for the link by hand) and `stale` (the hub's decision that it is older than 24 hours), and the first
//   page `counts`, the hub's figures over every open pull request of the workgroup - its counted link only, one per
//   pull request linked under several key epochs (contracts/changes/PR-LINK-SAME.md) -, kept with the list. A
//   malformed one refuses the row or the answer. After a link or an unlink on the page `refreshCounts` reads the figures anew. `setAssignee`: `PUT …/pr-links/{epoch}/{tag}/assignee {assignee_id}` (`task:write`), the
//   answer's person enters the link.
// - While the hub has the feature `pulls_stale_by_person` on (contracts/changes/PR-STALE-BY-PERSON.md) every row of a
//   list carries the link's responsible person by the hub's rule (`person_id`, also in the answer of `setAssignee`),
//   and the first page of the workgroup's open list `stale_people`, the open pull requests older than 24 hours per
//   person, kept with `counts` and read anew with them (`parseStalePeople`). Without them (the feature off, an older
//   hub) the list is as before.
// - Every row of a list may carry `obligation` (ADR-1153, `pr_link_obligation`): what the merge of the link left open,
//   as the hub decided it; a malformed one refuses the row. A merged link is no open link, so the workgroup's open list
//   never holds one: the links whose obligation is open are their own list (`state=obligation`, `loadQuery`), which the sub-page "Merged, reviews or fixes pending" reads (`ui/screens/pulls/PullsObligationsScreen.tsx`).
// - `loadQuery`: while the hub has the feature `pulls_one_page` on (contracts/changes/PULLS-ONE-PAGE.md) the one page
//   "Pull Requests" and its list pages read lists the hub orders, filters and counts, each under its own query
//   (`core/pulls/queries.ts`); those on the screen are read anew, as many pages as they hold, after a link, an unlink
//   or a change of a link's person (`rereadQueries`).
// - A row carries what the hub holds of its pull request (`state` with `state_reason`) and when GitHub opened it
//   (`opened_at`; `opened_known` says whether that is GitHub's time), and the figures count the links of an unknown
//   state apart (contracts/changes/PULLS-LINK-STATES.md). Where the hub stores no figure with exactly the filters of the
//   list the answer has no `total`. An open pull request whose branch is in a fork carries `fork: true`
//   (contracts/changes/PR-LINK-FORK.md): the hub starts none of its checks, which its row says.
import { openPrLinkBody, prLinkBodyKey, prLinkKey, prLinkTag, sealPrLink } from '../crypto/context';
import type { Secret } from '../crypto/secret';
import { isUuid7 } from '../encoding/ids';
import { NEWEST, OLDEST, readViewed } from '../lists/view';
import { epochKey, WG } from '../log/state';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { requestErrorCode } from '../requests/client';
import { orgEntry } from '../store/slices/orgs';
import {
  addLink,
  listFailed,
  listKey,
  listLoading,
  type ListFigures,
  listPage,
  type ListSettled,
  listStopped,
  type PullLink,
  removeLink,
  setLinkAssignee,
  setListCounts,
  type StalePerson,
} from './state';
import {
  type LinkState,
  parseObligation,
  parseUntold,
  type PullCounts,
  type PullOutcome,
  type PullUntold,
  type PullWatch,
  UNKNOWN_REASONS,
  type UnknownReason,
} from '../store/slices/pulls';
import type { Store } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { sendErrorCode } from '../tasks/send';
import type { PullRef } from './address';
import { readAutoFix } from './autoFix';
import { isAutoMergeField, parseAutoMerge } from './autoMerge';
import { queryKey, type ReadEnd, rereadQueries } from './queries';

/** Links per page of a list (the hub's default; at most 200). */
export const LIST_LIMIT = 100;

/** A refused link step with a catalog code. */
export class LinkError extends Error {
  readonly code: string;

  constructor(code: string) {
    super(code);
    this.name = 'LinkError';
    this.code = code;
  }
}

function refuse(code: string): never {
  throw new LinkError(code);
}

/** `pr_link_row` of `contracts/api/objects.json` (`epoch` and `tag` may be absent from the answer of one tag). */
interface LinkRow {
  readonly epoch?: number;
  readonly tag?: string;
  readonly sealed: string | null;
  readonly task_id: string;
  readonly session_id: string | null;
  readonly linked_by: string | null;
  readonly created_at: string;
  readonly outcome: PullOutcome | null;
  readonly outcome_at: string | null;
  /** The link's auto-merge (ADR-695); absent from a hub before it. */
  readonly auto_merge?: unknown;
  /** The merge state the platform keeps (ADR-608, `pr_watch`); null before the first report, absent from some forms. */
  readonly watch?: unknown;
  /** Why the link is past the bound of ADR-608 (`pr_untold`); null within it, absent from an older hub. */
  readonly untold?: unknown;
  /** In a task's list: the task, when it watches this link of a closed task (ADR-608, adopted links). */
  readonly watching_task_id?: string;
  /** In a workgroup's list: the person set for the link by hand, or null (PR-AGE-RESPONSIBLE). */
  readonly assignee_id?: string | null;
  /** In a workgroup's list: older than 24 hours by the hub's clock (PR-AGE-RESPONSIBLE). */
  readonly stale?: boolean;
  /** In a list: the link's responsible person by the hub's rule (PR-STALE-BY-PERSON). */
  readonly person_id?: string;
  /** In a list: what the merge of the link left open (ADR-1153, `pr_link_obligation`), or null. */
  readonly obligation?: unknown;
  /** What the hub holds of the pull request, why, and when GitHub opened it (PULLS-LINK-STATES); absent from a hub
   *  before them. */
  readonly state?: LinkState;
  readonly state_reason?: string | null;
  readonly opened_at?: string | null;
  /** `opened_at` is GitHub's time, not the one of the link. */
  readonly opened_known?: boolean;
  /** The branch of the open pull request is in a fork (PR-LINK-FORK); absent for every other link. */
  readonly fork?: true;
}

/** The reasons each state may carry (`state_reason`). */
const STATE_REASONS: Readonly<Record<string, readonly unknown[]>> = {
  open: [null],
  ended: ['merged', 'closed'],
  unknown: UNKNOWN_REASONS,
};

/** `state` and `state_reason` of a row: both absent, or a state with a reason of its own. */
const isStateField = (state: unknown, reason: unknown): boolean =>
  state === undefined
    ? reason === undefined
    : typeof state === 'string' && Object.hasOwn(STATE_REASONS, state) && STATE_REASONS[state]!.includes(reason);

const WATCH_STATES: readonly string[] = ['clean', 'conflict', 'checking', 'merged', 'closed'];

/** `watch` of a row: absent, null, or a `pr_watch` (its state, the time of the read and the hub's `current`). */
export const isWatchField = (value: unknown): boolean =>
  value === undefined ||
  value === null ||
  (isRecord(value) &&
    typeof value.state === 'string' &&
    WATCH_STATES.includes(value.state) &&
    typeof value.checked_at === 'string' &&
    typeof value.current === 'boolean');

/** The kept state of a row that carries one (`isWatchField` checked it). */
function watchOf(value: unknown): PullWatch | null {
  if (!isRecord(value)) return null;
  return {
    state: value.state as PullWatch['state'],
    checkedAt: value.checked_at as string,
    current: value.current as boolean,
  };
}

/** `untold` of a row: absent, null, or a `pr_untold` (`parseUntold` of the slice, which the `pr_watch` frame uses too). */
export const isUntoldField = (value: unknown): boolean => parseUntold(value) !== undefined;

const nullableUuid = (value: unknown): boolean => value === null || value === undefined || isUuid7(value);

/** The outcome of a row: both null, or `merged`/`closed` with its time (`pr_link_row`). */
const isOutcome = (outcome: unknown, at: unknown): boolean =>
  (outcome === null && at === null) || ((outcome === 'merged' || outcome === 'closed') && typeof at === 'string');

/** A row of the contracts: exactly one of `session_id` and `linked_by` (an older hub's row has no `linked_by`), and
 *  the outcome the hub serves (module comment). */
export function isLinkRow(value: unknown): value is LinkRow {
  return (
    isRecord(value) &&
    (value.epoch === undefined || (Number.isSafeInteger(value.epoch) && (value.epoch as number) >= 1)) &&
    (value.tag === undefined || typeof value.tag === 'string') &&
    (value.sealed === undefined || value.sealed === null || typeof value.sealed === 'string') &&
    isUuid7(value.task_id) &&
    nullableUuid(value.session_id) &&
    nullableUuid(value.linked_by) &&
    ((value.session_id ?? null) !== null) !== ((value.linked_by ?? null) !== null) &&
    typeof value.created_at === 'string' &&
    isOutcome(value.outcome, value.outcome_at) &&
    isAutoMergeField(value.auto_merge) &&
    isWatchField(value.watch) &&
    isUntoldField(value.untold) &&
    (value.watching_task_id === undefined || isUuid7(value.watching_task_id)) &&
    nullableUuid(value.assignee_id) &&
    (value.stale === undefined || typeof value.stale === 'boolean') &&
    (value.person_id === undefined || isUuid7(value.person_id)) &&
    parseObligation(value.obligation) !== undefined &&
    isStateField(value.state, value.state_reason) &&
    (value.opened_at === undefined || value.opened_at === null || typeof value.opened_at === 'string') &&
    (value.opened_known === undefined || typeof value.opened_known === 'boolean') &&
    (value.fork === undefined || value.fork === true)
  );
}

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

const COUNT_KEYS = ['open', 'conflict', 'untold', 'waiting', 'stale'] as const;

/** The count of each reason, or undefined for another form. */
function parseReasons(value: unknown): Record<UnknownReason, number> | undefined {
  if (!isRecord(value) || !UNKNOWN_REASONS.every((reason) => isCount(value[reason]))) return undefined;
  return Object.fromEntries(UNKNOWN_REASONS.map((reason) => [reason, value[reason]])) as Record<UnknownReason, number>;
}

/** `counts` of a list answer: absent (an older hub, a later page, a task's list), or every figure a count that the
 *  open ones bound; undefined for another form (the answer is refused). The figures of the links whose state is unknown
 *  and of the merged ones with something pending count no open one, so nothing bounds them; an older hub sends none. */
export function parseCounts(value: unknown): PullCounts | null | undefined {
  if (value === undefined) return null;
  if (!isRecord(value) || !COUNT_KEYS.every((key) => isCount(value[key]))) return undefined;
  const counts = Object.fromEntries(COUNT_KEYS.map((key) => [key, value[key] as number])) as Record<
    (typeof COUNT_KEYS)[number],
    number
  >;
  if (!COUNT_KEYS.every((key) => counts[key] <= counts.open)) return undefined;
  const { unknown, obligation, unknown_reasons: reasons } = value;
  if (unknown === undefined && obligation === undefined && reasons === undefined) return counts;
  const unknownReasons = parseReasons(reasons);
  if (!isCount(unknown) || !isCount(obligation) || unknownReasons === undefined) return undefined;
  return { ...counts, unknown, unknownReasons, obligation };
}

/** A total of a list answer: absent (not asked for, a later page, no stored figure with exactly the filters of the list,
 *  PULLS-LINK-STATES) or a count. */
const isTotal = (value: unknown): value is number | undefined => value === undefined || isCount(value);

/** `stale_people` of a list answer (PR-STALE-BY-PERSON): absent (the feature off, an older hub, a later page, a task's
 *  list), or a person and a count of at least one per entry, each person once; undefined for another form (the answer
 *  is refused). An entry of `open_people` may name its older ones as well (`stale`, LISTS-LINKED-PULLS). The client sums
 *  and orders nothing: the entries stay in the hub's order. */
export function parseStalePeople(value: unknown): StalePerson[] | null | undefined {
  if (value === undefined) return null;
  if (!Array.isArray(value)) return undefined;
  const people = value.map((item: unknown) =>
    isRecord(item) && isUuid7(item.person_id) && isCount(item.count) && item.count >= 1 && isTotal(item.stale)
      ? {
          person: item.person_id as string,
          count: item.count,
          ...(item.stale !== undefined && { stale: item.stale }),
        }
      : null,
  );
  if (people.some((item) => item === null)) return undefined;
  const found = people as StalePerson[];
  return new Set(found.map((item) => item.person)).size === found.length ? found : undefined;
}

/** The workgroup key of `epoch`, or null when the browser holds none. */
function keyOf(store: Store, org: string, wg: string, epoch: number): Secret | null {
  return orgEntry(store.getState().orgs, org).keys.get(epochKey(WG, wg, epoch)) ?? null;
}

/** The origin of a link in the body's AAD. */
export const originOf = (row: { readonly session_id: string | null; readonly linked_by: string | null }): string =>
  row.linked_by !== null ? `user:${row.linked_by}` : `device:${row.session_id}`;

/** A row as the browser shows it (module comment); `epoch` and `tag` are those the row was asked under. */
export async function openLink(
  store: Store,
  org: string,
  wg: string,
  epoch: number,
  tag: string,
  row: LinkRow,
): Promise<PullLink> {
  const sessionId = row.session_id ?? null;
  const linkedBy = row.linked_by ?? null;
  const autoMerge = parseAutoMerge(row.auto_merge);
  const watch = watchOf(row.watch);
  const untold = parseUntold(row.untold) as PullUntold | null; // `isLinkRow` refused another form
  const obligation = parseObligation(row.obligation) ?? null;
  const base = {
    wg,
    epoch,
    tag,
    taskId: row.task_id,
    sessionId,
    linkedBy,
    createdAt: row.created_at,
    outcome: row.outcome,
    outcomeAt: row.outcome_at,
    ...(autoMerge === null ? {} : { autoMerge }),
    ...(watch === null ? {} : { watch }),
    ...(untold === null ? {} : { untold }),
    ...(typeof row.assignee_id === 'string' && { assigneeId: row.assignee_id }),
    ...(row.stale !== undefined && { stale: row.stale }),
    ...(row.person_id !== undefined && { personId: row.person_id }),
    ...(obligation === null ? {} : { obligation }),
    ...(row.state !== undefined && { state: row.state, stateReason: row.state_reason ?? null }),
    ...(row.opened_at !== undefined && { openedAt: row.opened_at }),
    ...(row.opened_known !== undefined && { openedKnown: row.opened_known }),
    ...(row.fork === true && { fork: true as const }),
  };
  const sealed = row.sealed ?? null;
  if (sealed === null) return { ...base, pull: null, code: 'legacy' };
  const key = keyOf(store, org, wg, epoch);
  if (key === null) return { ...base, pull: null, code: 'epoch_stale' };
  try {
    const binding = {
      wgId: wg,
      epoch,
      tag,
      taskId: row.task_id,
      origin: originOf({ session_id: sessionId, linked_by: linkedBy }),
    };
    const pull = await openPrLinkBody(await prLinkBodyKey(key), await prLinkKey(key), binding, sealed);
    return {
      ...base,
      pull: { repo: pull.repo, number: pull.number },
      code: null,
      ...(pull.adopted ? { adopted: true as const } : {}),
    };
  } catch (error) {
    return { ...base, pull: null, code: requestErrorCode(error) };
  }
}

/** The query of a list page: a task's own links (all of them), or the workgroup's open links (`state=open`,
 *  PR-LIST-OPEN: the hub lists only those it keeps as open, the counted link of each pull request (PR-LINK-SAME), so
 *  the view reads one page instead of every link the workgroup ever had). */
function listQuery(task: string | null, cursor: string | null, limit: number): string {
  const params = new URLSearchParams();
  if (task !== null) params.set('task', task);
  else params.set('state', 'open');
  if (cursor !== null) params.set('cursor', cursor);
  params.set('limit', String(limit));
  return params.toString();
}

/** The opened pull requests of links (a link whose body did not open names none). */
const pullsOf = (links: readonly PullLink[]): PullRef[] =>
  links.flatMap((link) => (link.pull === null ? [] : [link.pull]));

interface Page {
  readonly items: readonly PullLink[];
  readonly nextCursor: string | null;
  readonly figures: ListFigures;
}

async function readPage(
  context: TasksContext,
  org: string,
  wg: string,
  task: string | null,
  cursor: string | null,
  limit: number,
  signal?: AbortSignal,
): Promise<Page> {
  return readLinks(context, org, wg, listQuery(task, cursor, limit), task, signal);
}

/** One page of links as the hub answers the query string `query` (of one task with `task`). With `signal` the request
 *  is cancelled once it is aborted (`SignedClient.request`), and the read rejects with the signal's reason. */
async function readLinks(
  context: TasksContext,
  org: string,
  wg: string,
  query: string,
  task: string | null,
  signal?: AbortSignal,
): Promise<Page> {
  const target = `/v1/workgroups/${encodeURIComponent(wg)}/pr-links?${query}`;
  // a read nobody may end stays a plain one, which the client shares while it is not sent yet
  const body = await (signal === undefined
    ? context.client.request('GET', target)
    : context.client.request('GET', target, { signal }));
  const counts = isRecord(body) ? parseCounts(body.counts) : undefined;
  const stalePeople = isRecord(body) ? parseStalePeople(body.stale_people) : undefined;
  // the same form as `stale_people`: a person and a count of at least one each (PULLS-ONE-PAGE)
  const openPeople = isRecord(body) ? parseStalePeople(body.open_people) : undefined;
  if (
    !isRecord(body) ||
    !Array.isArray(body.items) ||
    !body.items.every((item) => isLinkRow(item) && item.epoch !== undefined && item.tag !== undefined) ||
    !(body.next_cursor === null || typeof body.next_cursor === 'string') ||
    counts === undefined ||
    stalePeople === undefined ||
    openPeople === undefined ||
    !isTotal(body.total) ||
    !isTotal(body.open_people_total)
  ) {
    throw new HubError('unavailable', 200);
  }
  // a task's list: its own links and the closed tasks' links it is the watching task of (ADR-608, adopted links)
  const rows = (body.items as LinkRow[]).filter(
    (row) => task === null || row.task_id === task || row.watching_task_id === task,
  );
  const items = await Promise.all(rows.map((row) => openLink(context.store, org, wg, row.epoch!, row.tag!, row)));
  const figures = {
    counts,
    stalePeople,
    openPeople,
    total: body.total ?? null,
    openPeopleTotal: body.open_people_total ?? null,
  };
  return { items, nextCursor: body.next_cursor as string | null, figures };
}

/** The reads of one list: the number of its newest read (`newest`), the numbers of its reads that have not ended yet
 *  (`running`), and what the last read that wrote left in it (`settled`: its status and the code of a failure, null for
 *  a list nobody had read), which is what the list goes back to when its reads are ended (`Reading.stop`). */
interface ListReads {
  newest: number;
  readonly running: Set<number>;
  settled: ListSettled | null;
  /** Whether an answer or a failure of the hub was left out for a newer read since a read last wrote the list: when
   *  the last read is ended then, the list was asked for and shows nothing of it (`ReadEnd`). It stays so until a read
   *  writes the list, also over a read that is ended in turn. */
  dropped: boolean;
}

/** The reads of the lists of a store: the number of the read that began last (`last`), and the reads of each list
 *  (`lists`) of the store's generation `generation`. */
interface Reads {
  generation: number;
  last: number;
  readonly lists: Map<string, ListReads>;
}

/** The reads of each list of a store (module comment: only the newest read writes its list). The reads are numbered
 *  over all lists of the store in the order they began, by a counter of the store that a sign-out does not set back, so
 *  a read never takes a number an earlier one had. The lists are those of the store's generation: the first read after
 *  a sign-out drops the ones of before, whose reads write nothing any more. It holds numbers and the status of a list
 *  only, never an answer of the hub. */
const newestReads = new WeakMap<Store, Reads>();

/** A read of a list: its number among all reads of the store's lists, in the order they began (`listPage` leaves a row
 *  that a read with a higher number wrote), and whether it is still the newest read of its own list. `done`: the read
 *  has its answer or its failure, or writes nothing any more. `stop`: the read was ended before its answer while it
 *  was the newest one. While an earlier read of the list still runs, that one is the newest again and writes its
 *  answer, and `stop` answers null; when none runs any more, also because the earlier one ended without writing, it
 *  answers what the list goes back to (`settled`), so no list waits for a read that does not exist, and whether an
 *  answer of the hub was left out since the list was last written (`unread`): every read ended so says it, until one
 *  writes the list. `overtaken`: the hub answered the read or failed it, and that is left out because a newer read of
 *  the list began. `wrote`: the read writes its answer or its failure into the list now, so nothing is left out any
 *  more. */
interface Reading {
  readonly number: number;
  readonly newest: () => boolean;
  readonly done: () => void;
  readonly wrote: () => void;
  readonly overtaken: () => ReadEnd;
  readonly stop: () => { readonly settled: ListSettled | null; readonly unread: boolean } | null;
}

/** Begins a read of the list `key`: one step of the store's counter and one entry of its list, however many lists the
 *  store read before. */
export function beginRead(store: Store, key: string): Reading {
  let reads = newestReads.get(store);
  if (reads === undefined) {
    reads = { generation: store.generation, last: 0, lists: new Map() };
    newestReads.set(store, reads);
  }
  if (reads.generation !== store.generation) {
    // a sign-out: the lists of before are gone from the store, and so are the numbers of their reads
    reads.lists.clear();
    reads.generation = store.generation;
  }
  // every read takes the next number after the one that began last, whichever list that one reads
  reads.last += 1;
  const { last: number, lists } = reads;
  const shown = store.getState().pulls.lists[key];
  let mine = lists.get(key);
  if (mine === undefined) {
    mine = { newest: number, running: new Set(), settled: null, dropped: false };
    lists.set(key, mine);
  }
  const list = mine;
  // a list that says it is being read is between two answers: what the last read left in it is known from before
  if (shown === undefined || shown.status !== 'loading') {
    list.settled = shown === undefined ? null : { status: shown.status, code: shown.code };
  }
  list.newest = number;
  list.running.add(number);
  const newest = () => lists.get(key) === list && list.newest === number;
  const done = () => void list.running.delete(number);
  const wrote = () => void (list.dropped = false);
  const overtaken = (): ReadEnd => {
    list.dropped = true;
    return { list: key, end: 'overtaken' };
  };
  // only ever asked of the newest read of the list: `ended` looks at that first
  const stop = () => {
    done();
    if (list.running.size > 0) {
      list.newest = Math.max(...list.running);
      return null;
    }
    // said by every read that is ended until one writes the list: the read it leads to may be ended as well, and
    // then the next place whose answer was left out is read (`core/pulls/queries.ts` `readEnded`)
    return { settled: list.settled, unread: list.dropped };
  };
  return { number, newest, done, wrote, overtaken, stop };
}

/** Whether a read of the list `key` was ended because nobody needs it any more (`signal`, `core/pulls/queries.ts`
 *  `ShownRead`). It writes neither an answer nor a failure then. While it is still the newest read of its list, the
 *  earlier read that still runs is the newest one again; when no read of the list runs any more, the list is as the
 *  last read that wrote left it (`Reading.stop`, `listStopped`). */
function ended(
  store: Store,
  key: string,
  reading: Reading,
  current: () => boolean,
  signal: AbortSignal | undefined,
): { readonly end: ReadEnd | undefined } | null {
  if (signal?.aborted !== true) return null;
  const left = current() ? reading.stop() : null;
  if (left === null) return { end: undefined };
  listStopped(store, key, left.settled);
  // the hub was asked since the list was written, and what it answered was left out: the lists on the screen hear it
  return { end: left.unread ? { list: key, end: 'unread' } : undefined };
}

/** A read of the list `key` failed and was not ended. The newest read of the list writes the failure. The failure of a
 *  read that a newer one overtook is left out like its answer, and the newer one knows (`Reading.overtaken`): the hub
 *  was asked and the list shows nothing of it, whether it answered or failed. After a sign-out nothing is said. */
function failed(
  store: Store,
  key: string,
  reading: Reading,
  generation: number,
  error: unknown,
): ReadEnd | undefined {
  if (store.generation !== generation) return undefined;
  if (!reading.newest()) return reading.overtaken();
  reading.wrote();
  listFailed(store, key, sendErrorCode(error));
  return undefined;
}

/**
 * The first page (`more` false) or the next page of the links of `wg` (of one task with `task`); a list that is loading
 * or has no further page is left alone. With `autoFix` the page is followed by the read of its pull requests' auto-fix (module
 * comment). With `again` as many pages are read as the list holds and shown at once, so a reader further down keeps the
 * place (`core/pulls/queries.ts` `watchQuery`). With `signal` the read is ended once it is aborted: its request is
 * cancelled, and it writes neither an answer nor a failure and reads no auto-fix (`ended`), also when the hub had
 * answered already and only the rows of the answer were still being opened.
 */
export async function loadLinks(
  context: TasksContext,
  org: string,
  wg: string,
  task: string | null,
  more = false,
  options: {
    readonly autoFix?: boolean;
    readonly again?: boolean;
    readonly signal?: AbortSignal;
  } = {},
): Promise<ReadEnd | undefined> {
  const { store } = context;
  const key = listKey(wg, task);
  const known = store.getState().pulls.lists[key];
  if (more && (known === undefined || known.status === 'loading' || known.nextCursor === null)) return undefined;
  const generation = store.generation;
  const reading = beginRead(store, key);
  // an answer after a sign-out, or of a read a newer read of the list overtook, writes nothing
  const current = () => store.generation === generation && reading.newest();
  const pages = options.again === true && known !== undefined ? Math.ceil(known.ids.length / LIST_LIMIT) : 1;
  const { signal } = options;
  const read = (cursor: string | null) => readPage(context, org, wg, task, cursor, LIST_LIMIT, signal);
  listLoading(store, key);
  let page: Page;
  try {
    page = await read(more ? known!.nextCursor : null);
    for (let count = 1; count < pages && page.nextCursor !== null && current(); count += 1) {
      const further = await read(page.nextCursor);
      page = { ...page, items: [...page.items, ...further.items], nextCursor: further.nextCursor };
    }
  } catch (error) {
    const stopped = ended(store, key, reading, current, signal);
    if (stopped !== null) return stopped.end;
    return failed(store, key, reading, generation, error);
  } finally {
    // before its answer is written: a read that only reads the auto-fix of its rows is no read of the list any more
    reading.done();
  }
  // the hub answered, and the read was ended while the rows of its answer were opened: no request is left to cancel,
  // so it is looked at once more before the page is written and the auto-fix of its rows is read
  const stopped = ended(store, key, reading, current, signal);
  if (stopped !== null) return stopped.end;
  // the answer of a read a newer one overtook is left out, and the newer one knows (`Reading.overtaken`)
  if (!current()) return store.generation === generation ? reading.overtaken() : undefined;
  reading.wrote();
  listPage(store, key, page.items, page.nextCursor, !more, page.figures, reading.number);
  if (options.autoFix === true) await readAutoFix(context, org, pullsOf(page.items));
  return undefined;
}

/** The first page, the next one (`next`), as many pages again as the list holds (`again`), or the first page again
 *  without being asked for by a person (`fresh`): a failure shown before stays until the answer. */
export type QueryRead = 'first' | 'next' | 'again' | 'fresh';

/** One page of links in the order `sort` of `params`; a hub that does not know orders of this list is asked once more
 *  without one, and `viewed` says so (`core/lists/view.ts` `readViewed`). */
async function readOrdered(
  context: TasksContext,
  org: string,
  wg: string,
  params: URLSearchParams,
  cursor: string | null,
  signal?: AbortSignal,
): Promise<Page> {
  const { sort, task, ...rest } = Object.fromEntries(params);
  const kind = task === undefined ? (rest.state ?? '') : 'task';
  const view = { sort: sort === OLDEST ? OLDEST : NEWEST, text: '', filters: {} } as const;
  const { viewed, ...page } = await readViewed(context.client, `${wg} links of ${kind}`, view, cursor, (asked) => {
    const plain = new URLSearchParams(params);
    if (asked === null) plain.delete('sort');
    return readLinks(context, org, wg, plain.toString(), task ?? null, signal);
  });
  return { ...page, figures: { ...page.figures, viewed: viewed === true } };
}

/** A read of the list of `wg` the hub answers for `search` (`core/pulls/queries.ts` `linkSearch`), under `queryKey`:
 *  the rows, the total and the figures as the hub sent them. A list that is loading or has no further page is not read
 *  on, and only the newest read of a list writes it. `again` shows its pages at once, so a reader further down keeps the
 *  place. With `rows` false only the figures are kept: no row and no auto-fix is read for them. `asks`: the page offers
 *  an order only where the hub takes one (`readOrdered`). With `signal` the read is ended once it is aborted, as
 *  `loadLinks` says. */
export async function loadQuery(
  context: TasksContext,
  org: string,
  wg: string,
  search: string,
  mode: QueryRead = 'first',
  rows = true,
  asks = false,
  signal?: AbortSignal,
): Promise<ReadEnd | undefined> {
  const { store } = context;
  const key = queryKey(wg, search);
  const known = store.getState().pulls.lists[key];
  const more = mode === 'next';
  if (more && (known === undefined || known.status === 'loading' || known.nextCursor === null)) return undefined;
  const generation = store.generation;
  const reading = beginRead(store, key);
  const current = () => store.generation === generation && reading.newest();
  const read = async (cursor: string | null): Promise<Page | null> => {
    const params = new URLSearchParams(search);
    if (cursor !== null) params.set('cursor', cursor);
    const page = asks
      ? await readOrdered(context, org, wg, params, cursor, signal)
      : await readLinks(context, org, wg, params.toString(), params.get('task'), signal);
    return current() ? page : null;
  };
  const limit = Number(new URLSearchParams(search).get('limit'));
  const pages = mode === 'again' && known !== undefined ? Math.ceil(known.ids.length / limit) : 1;
  listLoading(store, key, mode === 'fresh');
  const items: PullLink[] = [];
  let figures: ListFigures;
  let next: string | null;
  // the answer of a read a newer one overtook is left out, and the newer one knows (`Reading.overtaken`)
  const overtaken = () => (store.generation === generation ? reading.overtaken() : undefined);
  try {
    const first = await read(more ? known!.nextCursor : null);
    if (first === null) return overtaken();
    items.push(...first.items);
    figures = first.figures;
    next = first.nextCursor;
    for (let page = 1; page < pages && next !== null; page += 1) {
      const further = await read(next);
      if (further === null) return overtaken();
      items.push(...further.items);
      next = further.nextCursor;
    }
  } catch (error) {
    const stopped = ended(store, key, reading, current, signal);
    if (stopped !== null) return stopped.end;
    return failed(store, key, reading, generation, error);
  } finally {
    // also of a read a newer one overtook, which ends here without writing
    reading.done();
  }
  // ended while the rows of the hub's answer were opened: neither the page is written nor an auto-fix read
  const stopped = ended(store, key, reading, current, signal);
  if (stopped !== null) return stopped.end;
  reading.wrote();
  listPage(store, key, rows ? items : [], rows ? next : null, !more, figures, reading.number);
  if (rows) await readAutoFix(context, org, pullsOf(items));
  return undefined;
}

/** The epochs of `wg` whose key the browser holds, newest first. */
export function heldEpochs(store: Store, org: string, wg: string): number[] {
  const prefix = epochKey(WG, wg, 0).slice(0, -1);
  return [...orgEntry(store.getState().orgs, org).keys.keys()]
    .filter((key) => key.startsWith(prefix))
    .map((key) => Number(key.slice(prefix.length)))
    .sort((a, b) => b - a);
}

/** The links of `ref` under every epoch the browser holds (module comment). */
export async function findLinks(context: TasksContext, org: string, wg: string, ref: PullRef): Promise<PullLink[]> {
  const found: PullLink[] = [];
  for (const epoch of heldEpochs(context.store, org, wg)) {
    const key = keyOf(context.store, org, wg, epoch)!;
    const tag = await prLinkTag(await prLinkKey(key), ref.repo, ref.number);
    let row: unknown;
    try {
      row = await context.client.request(
        'GET',
        `/v1/workgroups/${encodeURIComponent(wg)}/pr-links/${epoch}/${encodeURIComponent(tag)}`,
      );
    } catch (error) {
      if (error instanceof HubError && error.code === 'not_found') continue;
      throw error;
    }
    if (!isLinkRow(row)) throw new HubError('unavailable', 200);
    found.push(await openLink(context.store, org, wg, epoch, tag, row));
  }
  return found;
}

export type LinkOutcome =
  | { readonly status: 'created'; readonly link: PullLink }
  /** The pull request is linked already (to this or another task); nothing was changed. */
  | { readonly status: 'exists'; readonly links: readonly PullLink[] };

/** The current epoch of `wg` and its key (the log job is asked once when the key is not in memory yet). */
export async function currentKey(context: TasksContext, org: string, wg: string): Promise<[number, Secret]> {
  const lookup = (): [number, Secret] | null => {
    const epoch = orgEntry(context.store.getState().orgs, org).log!.state.epoch(WG, wg);
    const key = keyOf(context.store, org, wg, epoch);
    return key === null ? null : [epoch, key];
  };
  const known = lookup();
  if (known !== null) return known;
  await context.refreshLog(org);
  return lookup() ?? refuse('epoch_stale');
}

/** Links `ref` to `task` of `wg` unless it is linked already (module comment). */
export async function linkPull(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  ref: PullRef,
): Promise<LinkOutcome> {
  const { store } = context;
  const generation = store.generation;
  const userId = store.getState().me.userId;
  const state = orgEntry(store.getState().orgs, org).log?.state;
  if (userId === null || state === undefined || !state.canWriteWg(userId, wg)) refuse('forbidden');
  const existing = await findLinks(context, org, wg, ref);
  if (existing.length > 0) return { status: 'exists', links: existing };
  const [epoch, key] = await currentKey(context, org, wg);
  const tag = await prLinkTag(await prLinkKey(key), ref.repo, ref.number);
  const sealed = await sealPrLink(await prLinkBodyKey(key), {
    wgId: wg,
    epoch,
    tag,
    taskId: task,
    origin: `user:${userId}`,
    repo: ref.repo,
    number: ref.number,
  });
  const answer = await context.client.request('POST', `/v1/workgroups/${encodeURIComponent(wg)}/pr-links`, {
    body: { epoch, tag, sealed, task_id: task },
  });
  if (!isRecord(answer) || typeof answer.created !== 'boolean' || !isLinkRow(answer.link)) {
    throw new HubError('unavailable', 200);
  }
  const link = await openLink(store, org, wg, epoch, tag, answer.link);
  // an answer after a sign-out writes nothing into the next person's store: no row, no figures, no auto-fix
  if (answer.created && store.generation === generation) {
    addLink(store, link);
    await refreshCounts(context, org, wg);
    // the new row shows its pull request's auto-fix as the hub holds it (module comment)
    if (store.generation === generation) await readAutoFix(context, org, pullsOf([link]));
    // the hub decides which of the lists it orders and filters hold the new link
    if (store.generation === generation) await rereadQueries(store, wg);
  }
  return answer.created ? { status: 'created', link } : { status: 'exists', links: [link] };
}

/** The hub's figures of the workgroup's open list read anew after a link, an unlink or a change of a link's person on
 *  the page: its first page of one row, of which only the figures are taken - `counts` and, while the hub sends them,
 *  `stale_people` (the client computes no figure, CONTRIBUTING "The frontend shows what the database holds"). Nothing
 *  is read for a list that is not loaded or has no figures (an older hub); a failed read keeps the figures it had. */
export async function refreshCounts(context: TasksContext, org: string, wg: string): Promise<void> {
  const { store } = context;
  const key = listKey(wg, null);
  if (store.getState().pulls.lists[key]?.counts === undefined) return;
  const generation = store.generation;
  try {
    const page = await readPage(context, org, wg, null, null, 1);
    // an answer after a sign-out writes nothing into the next person's store
    if (store.generation !== generation) return;
    if (page.figures.counts !== null) setListCounts(store, key, page.figures);
  } catch {
    // the figures stay as the last read gave them
  }
}

/** Removes a person's link (module comment). */
export async function unlinkPull(context: TasksContext, link: PullLink): Promise<void> {
  if (link.linkedBy === null) refuse('id_conflict');
  const generation = context.store.generation;
  try {
    await context.client.request(
      'DELETE',
      `/v1/workgroups/${encodeURIComponent(link.wg)}/pr-links/${link.epoch}/${encodeURIComponent(link.tag)}`,
    );
  } catch (error) {
    if (!(error instanceof HubError) || error.code !== 'not_found') throw error;
  }
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation !== generation) return;
  removeLink(context.store, link);
  await rereadQueries(context.store, link.wg);
}

/** Sets the responsible person of a link (null: the one of its task again; module comment) of organization `org`: the
 *  answer's person and, from a hub with the feature `pulls_stale_by_person` on, the link's responsible person now
 *  (`person_id`) enter the link, and while the workgroup's list holds the hub's breakdown per person (`stalePeople`)
 *  its figures are read anew (`refreshCounts`), since the old pull requests of a person may have changed. */
export async function setAssignee(
  context: TasksContext,
  org: string,
  link: PullLink,
  assignee: string | null,
): Promise<void> {
  const generation = context.store.generation;
  const answer = await context.client.request(
    'PUT',
    `/v1/workgroups/${encodeURIComponent(link.wg)}/pr-links/${link.epoch}/${encodeURIComponent(link.tag)}/assignee`,
    { body: { assignee_id: assignee } },
  );
  if (
    !isRecord(answer) ||
    !(answer.assignee_id === null || isUuid7(answer.assignee_id)) ||
    !(answer.person_id === undefined || isUuid7(answer.person_id))
  ) {
    throw new HubError('unavailable', 200);
  }
  const person = typeof answer.person_id === 'string' ? answer.person_id : null;
  // an answer after a sign-out writes nothing into the next person's store: no person, no figures
  if (context.store.generation !== generation) return;
  setLinkAssignee(context.store, link, answer.assignee_id as string | null, person);
  // the counts do not change with a link's person, only its breakdown per person: read anew only for a list that holds
  // the hub's breakdown, so a hub with the feature off gets no request more than before
  if (context.store.getState().pulls.lists[listKey(link.wg, null)]?.stalePeople !== undefined) {
    await refreshCounts(context, org, link.wg);
  }
  // the hub decides which of the lists it orders and filters hold the link now
  if (context.store.generation === generation) await rereadQueries(context.store, link.wg);
}

/** The catalog code of a failed link step. */
export function linkErrorCode(error: unknown): string {
  return error instanceof LinkError ? error.code : sendErrorCode(error);
}
