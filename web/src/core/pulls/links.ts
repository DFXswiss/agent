// Pull-request links of a workgroup (KOR-48, ADR-084 section 1, 03-api.md section 4, 04-crypto.md section 4.11a):
//
// - `loadLinks`: `GET /v1/workgroups/{wg}/pr-links?task=&cursor=&limit=` (newest first, `LIST_LIMIT` per page, the
//   next page with the answer's `next_cursor`) into the `pulls` slice; failures are recorded in the list, never
//   thrown. The workgroup's list asks only for the open links (`state=open`, contracts/changes/PR-LIST-OPEN.md; the
//   hub answers the counted link of each pull request, PR-LINK-SAME); a task's list holds all of its links. Only the
//   newest read of a list writes it: a read that a later one of the same list overtook (a page that reads anew while an older read still opens its rows) writes neither its answer nor its
//   failure, so a list never goes back to an older state of the hub. Every row carries the merge state the platform keeps (`watch`, ADR-608),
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
//   never holds one: the links whose obligation is open are their own list (`state=obligation`, `obligationsKey`),
//   which the sub-page "Merged, reviews or fixes pending" reads (`ui/screens/pulls/PullsObligationsScreen.tsx`).
// - While the hub has the feature `pulls_one_page` on (contracts/changes/PULLS-ONE-PAGE.md) the one page "Pull
//   Requests" reads the open list and the list of open obligations of one responsible person with the query `person`:
//   each is a list of its own (`personListKey`), with the hub's figures of that person, read anew with the others
//   (`refreshCounts`) and, after a change of a link's person, read anew as a whole (`setAssignee`).
import { openPrLinkBody, prLinkBodyKey, prLinkKey, prLinkTag, sealPrLink } from '../crypto/context';
import type { Secret } from '../crypto/secret';
import { isUuid7 } from '../encoding/ids';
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
  obligationsKey,
  figuresAgeOf,
  figuresKey,
  filteredListKey,
  filtersOf,
  isPersonListOf,
  type PullLink,
  removeLink,
  setLinkAssignee,
  setListCounts,
  type StalePerson,
} from './state';
import {
  parseObligation,
  parseUntold,
  type PullCounts,
  type PullOutcome,
  type PullUntold,
  type PullWatch,
} from '../store/slices/pulls';
import type { Store } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { sendErrorCode } from '../tasks/send';
import type { PullRef } from './address';
import { readAutoFix } from './autoFix';
import { isAutoMergeField, parseAutoMerge } from './autoMerge';
import { queryKey, rereadQueries } from './queries';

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
}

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
    parseObligation(value.obligation) !== undefined
  );
}

const COUNT_KEYS = ['open', 'conflict', 'untold', 'waiting', 'stale'] as const;

/** `counts` of a list answer: absent (an older hub, a later page, a task's list), or every figure a count that the
 *  open ones bound; undefined for another form (the answer is refused). */
export function parseCounts(value: unknown): PullCounts | null | undefined {
  if (value === undefined) return null;
  if (!isRecord(value) || !COUNT_KEYS.every((key) => Number.isSafeInteger(value[key]) && (value[key] as number) >= 0)) {
    return undefined;
  }
  const counts = Object.fromEntries(COUNT_KEYS.map((key) => [key, value[key] as number])) as Record<
    (typeof COUNT_KEYS)[number],
    number
  >;
  return COUNT_KEYS.every((key) => counts[key] <= counts.open) ? counts : undefined;
}

/** A total of a list answer: absent (not asked for, a later page) or a count. */
const isTotal = (value: unknown): value is number | undefined =>
  value === undefined || (Number.isSafeInteger(value) && (value as number) >= 0);

/** `stale_people` of a list answer (PR-STALE-BY-PERSON): absent (the feature off, an older hub, a later page, a task's
 *  list), or a person and a count of at least one per entry, each person once; undefined for another form (the answer
 *  is refused). An entry of `open_people` may name its older ones as well (`stale`, PULLS-LINKED-TEN). The client sums
 *  and orders nothing: the entries stay in the hub's order. */
export function parseStalePeople(value: unknown): StalePerson[] | null | undefined {
  if (value === undefined) return null;
  if (!Array.isArray(value)) return undefined;
  const people = value.map((item: unknown) =>
    isRecord(item) &&
    isUuid7(item.person_id) &&
    Number.isSafeInteger(item.count) &&
    (item.count as number) >= 1 &&
    isTotal(item.stale)
      ? {
          person: item.person_id as string,
          count: item.count as number,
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
 *  the view reads one page instead of every link the workgroup ever had), or with `obligations` the workgroup's links whose merge obligation is open
 *  (`state=obligation`, ADR-1153: merged, review or fix pending). */
function listQuery(
  task: string | null,
  cursor: string | null,
  limit: number,
  obligations = false,
  person: string | null = null,
  age: string | null = null,
): string {
  const params = new URLSearchParams();
  if (task !== null) params.set('task', task);
  else params.set('state', obligations ? 'obligation' : 'open');
  // only the one page asks for one person's list (the feature `pulls_one_page`, PULLS-ONE-PAGE) and for the pull
  // requests older than an age (the feature `pulls_age_filter`, PULLS-AGE-FILTER)
  if (person !== null) params.set('person', person);
  if (age !== null) params.set('age', age);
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
  obligations = false,
  person: string | null = null,
  age: string | null = null,
): Promise<Page> {
  return readLinks(context, org, wg, listQuery(task, cursor, limit, obligations, person, age), task);
}

/** One page of links as the hub answers the query string `query` (of one task with `task`). */
async function readLinks(
  context: TasksContext,
  org: string,
  wg: string,
  query: string,
  task: string | null = null,
): Promise<Page> {
  const body = await context.client.request('GET', `/v1/workgroups/${encodeURIComponent(wg)}/pr-links?${query}`);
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

/** The number of the newest read of each list of a store (module comment: only the newest read writes its list). */
const newestReads = new WeakMap<Store, Map<string, number>>();

/** Begins a read of the list `key`; the returned function tells whether it is still the newest read of that list. */
function beginRead(store: Store, key: string): () => boolean {
  let reads = newestReads.get(store);
  if (reads === undefined) {
    reads = new Map();
    newestReads.set(store, reads);
  }
  const mine = (reads.get(key) ?? 0) + 1;
  reads.set(key, mine);
  return () => reads.get(key) === mine;
}

/**
 * The first page (`more` false) or the next page of the links of `wg` (of one task with `task`; with `obligations`
 * the workgroup's links whose merge obligation is open, under `obligationsKey`; with `person` the workgroup's open or
 * obligations list of that responsible person as the hub filters it, under `personListKey`); a list that is loading
 * or has no further page is left alone. With `autoFix` the page is followed by the read of its pull requests'
 * auto-fix (module comment).
 */
export async function loadLinks(
  context: TasksContext,
  org: string,
  wg: string,
  task: string | null,
  more = false,
  options: {
    readonly autoFix?: boolean;
    readonly obligations?: boolean;
    readonly person?: string | null;
    readonly age?: string | null;
  } = {},
): Promise<void> {
  const { store } = context;
  const obligations = options.obligations === true;
  const person = task === null ? (options.person ?? null) : null;
  const age = task === null ? (options.age ?? null) : null;
  const key = filteredListKey(wg, person, age, obligations) ?? (obligations ? obligationsKey(wg) : listKey(wg, task));
  const known = store.getState().pulls.lists[key];
  if (more && (known === undefined || known.status === 'loading' || known.nextCursor === null)) return;
  const generation = store.generation;
  const newest = beginRead(store, key);
  // an answer after a sign-out, or of a read a newer read of the list overtook, writes nothing
  const current = () => store.generation === generation && newest();
  listLoading(store, key);
  let page: Page;
  try {
    const cursor = more ? known!.nextCursor : null;
    page = await readPage(context, org, wg, obligations ? null : task, cursor, LIST_LIMIT, obligations, person, age);
  } catch (error) {
    if (current()) listFailed(store, key, sendErrorCode(error));
    return;
  }
  if (!current()) return;
  listPage(store, key, page.items, page.nextCursor, !more, page.figures);
  if (options.autoFix === true) await readAutoFix(context, org, pullsOf(page.items));
}

/** The first page (`more` false) or the next page of the list of `wg` the hub answers for `search`
 *  (`core/pulls/queries.ts` `linkSearch`), under `queryKey`: the rows, the total and the figures as the hub sent them. A
 *  list that is loading or has no further page is left alone, and only the newest read of a list writes it. With `rows`
 *  false only the figures are kept: no row and no auto-fix is read for them. */
export async function loadQuery(
  context: TasksContext,
  org: string,
  wg: string,
  search: string,
  more = false,
  rows = true,
): Promise<void> {
  const { store } = context;
  const key = queryKey(wg, search);
  const known = store.getState().pulls.lists[key];
  if (more && (known === undefined || known.status === 'loading' || known.nextCursor === null)) return;
  const generation = store.generation;
  const newest = beginRead(store, key);
  const current = () => store.generation === generation && newest();
  listLoading(store, key);
  let page: Page;
  try {
    const params = new URLSearchParams(search);
    if (more) params.set('cursor', known!.nextCursor!);
    page = await readLinks(context, org, wg, params.toString());
  } catch (error) {
    if (current()) listFailed(store, key, sendErrorCode(error));
    return;
  }
  if (!current()) return;
  listPage(store, key, rows ? page.items : [], rows ? page.nextCursor : null, !more, page.figures);
  if (rows) await readAutoFix(context, org, pullsOf(page.items));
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
  // the workgroup's open list and every loaded open list of one person (`personListKey`, only the one page reads them)
  const lists = context.store.getState().pulls.lists;
  const keys = Object.keys(lists).filter(
    (key) =>
      (key === listKey(wg, null) || figuresAgeOf(key, wg) !== undefined || isPersonListOf(key, wg)) &&
      lists[key]?.counts !== undefined,
  );
  await Promise.all(keys.map((key) => refreshListCounts(context, org, wg, key)));
}

/** The hub's figures of the workgroup's whole open list, for every person (`counts`, `stale_people`, `open_people`),
 *  under `figuresKey`: one row of the first page, whose row is not kept; the one page reads them for its numbers per
 *  person, while no person is chosen (PULLS-ONE-PAGE). With `age` (the feature `pulls_age_filter`, PULLS-AGE-FILTER)
 *  the figures of the pull requests older than it, under their own key. A failed read keeps the figures it had. */
export async function loadFigures(
  context: TasksContext,
  org: string,
  wg: string,
  age: string | null = null,
): Promise<void> {
  const generation = context.store.generation;
  const key = figuresKey(wg, age);
  const newest = beginRead(context.store, key);
  try {
    const page = await readPage(context, org, wg, null, null, 1, false, null, age);
    if (context.store.generation !== generation || !newest()) return;
    listPage(context.store, key, [], null, true, page.figures);
  } catch (error) {
    if (context.store.generation === generation && newest()) listFailed(context.store, key, sendErrorCode(error));
  }
}

/** `refreshCounts` of one list: the person and the age of a filtered list (`filtersOf`) or of a list of figures
 *  (`figuresAgeOf`) go with its read. */
async function refreshListCounts(context: TasksContext, org: string, wg: string, key: string): Promise<void> {
  const generation = context.store.generation;
  const filters = filtersOf(key, wg) ?? { person: null, age: figuresAgeOf(key, wg) ?? null };
  try {
    const page = await readPage(context, org, wg, null, null, 1, false, filters.person, filters.age);
    // an answer after a sign-out writes nothing into the next person's store
    if (context.store.generation !== generation) return;
    if (page.figures.counts !== null) setListCounts(context.store, key, page.figures);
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
  const lists = context.store.getState().pulls.lists;
  const persons = Object.keys(lists).filter((key) => isPersonListOf(key, link.wg));
  const figures = lists[figuresKey(link.wg)]?.stalePeople !== undefined;
  if (lists[listKey(link.wg, null)]?.stalePeople !== undefined || figures || persons.length > 0) {
    await refreshCounts(context, org, link.wg);
  }
  // a list of one person (only the one page reads them), the open list and the list of open obligations alike, holds
  // other links once a link's person changed: read anew (`loadLinks` writes nothing after a sign-out)
  for (const key of persons) {
    await loadLinks(context, org, link.wg, null, false, { autoFix: true, ...filtersOf(key, link.wg) });
  }
  const owed = Object.keys(lists).filter((key) => isPersonListOf(key, link.wg, true));
  for (const key of owed) {
    await loadLinks(context, org, link.wg, null, false, {
      autoFix: true,
      obligations: true,
      ...filtersOf(key, link.wg, true),
    });
  }
  if (context.store.generation === generation) await rereadQueries(context.store, link.wg);
}

/** The catalog code of a failed link step. */
export function linkErrorCode(error: unknown): string {
  return error instanceof LinkError ? error.code : sendErrorCode(error);
}
