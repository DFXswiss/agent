// The runs of the platform's own CI of a task as the hub lists them (`GET /v1/tasks/{task}/ci-runs`, 03-api.md section
// 4.6, contracts/changes/LISTS-CI-RUNS.md): newest first by their ID, a page behind `before`, with the number of them
// all. The body of an event is sealed, so the hub names no pull request, no commit and no check: the browser opens the
// events of the runs it lists and builds the runs from them (`checks.ts` `ciRuns`).
//
// - `readCiRuns`: one page of runs, each with every one of its events: the hub sends the newest `RUN_EVENTS`, the older
//   ones of a run follow from the events route, because a run is known only with the states of all its checks. The list
//   page of the runs asks with its view, so the hub may put the oldest run first (`core/lists/view.ts`). Then the run
//   that followed the same head again (`replaced_by`) may stand on a page not read yet: the page names the cursor it
//   ends at (`ListPage.meta`), and
// - `readLaterRuns` reads the newest event of each run behind that cursor, at most `NEWER_PAGES` pages of `NEWER_RUNS`.
//   It names the runs of each page before their events reach the store, so a run behind the pages is never taken for one
//   that began meanwhile, also when a later page fails.
// - `readCiRun`: one run by its ID with every one of its events, and the newest event of the runs that began after it:
//   one of them may have followed the same head again (`replaced_by`). It reads their pages until it meets the run, at
//   most `NEWER_PAGES`.
//
// The events go through the event reader into the store like streamed ones. The store is bounded and evicts its oldest
// events first, also right when they come in, so a read takes each event from the reader as it is settled and a list
// keeps the ones of its rows itself. An event the reader could not settle leaves a check unknown: the read fails rather
// than say that a run passed. A run with more events than `RUN_PAGES` pages hold is not read to its end (`whole`), and
// the page names no state of it.
import { isUuid7 } from '../encoding/ids';
import { type HubView, isViewCursor, OLDEST, readViewed } from '../lists/view';
import { ascending, isSeq, isStored, NEWEST, PAGE_MAX } from '../net/pages';
import { HubError } from '../net/signedFetch';
import type { StoredEvent } from '../net/sse';
import { countedTotal, type ListPage, PREVIEW } from '../org/pages';
import { isRecord } from '../registry';
import { show } from '../store/focus';
import type { EventEntry } from '../store/slices/events';
import { NO_PAGE, setPage } from '../store/slices/pages';
import type { Store } from '../store/store';
import { readEvents } from '../tasks/org-events';
import type { TasksContext } from '../tasks/pull';
import { CI_CHECK_KIND } from './checks';

/** The hub counts the runs of a task exactly up to here; one more says "more than" that. */
export const RUNS_COUNTED = 1000;
/** The runs of one page and the newest events of each run that come with it, the most the hub sends. */
export const RUNS_PAGE = PREVIEW;
export const RUN_EVENTS = 20;
/** The pages of older events read of one run at most. */
export const RUN_PAGES = 4;
/** The pages of `NEWER_RUNS` runs read at most to find a later run of the same head. */
export const NEWER_PAGES = 4;
export const NEWER_RUNS = 20;

/** A run of the hub's list with its events as the reader entered them. */
export interface ListedRun {
  readonly run: string;
  readonly entries: readonly EventEntry[];
  /** Every event of the run was read; false: it has more than are read at most. */
  readonly whole: boolean;
}

/** A run that began after those of the pages read, with its newest event. */
export type LaterRun = Pick<ListedRun, 'run' | 'entries'>;

/** The events of one run, with whether they are all of them (`ListedRun.whole`). */
export type ReadRun = Pick<ListedRun, 'entries' | 'whole'>;

export const listedRun = (row: ListedRun): string => row.run;

interface HubRun {
  readonly run: string;
  readonly events: readonly StoredEvent[];
  readonly events_next_before: number | null;
}

const isHubRun = (value: unknown): value is HubRun =>
  isRecord(value) &&
  isUuid7(value.run) &&
  Array.isArray(value.events) &&
  value.events.every(isStored) &&
  (value.events_next_before === null || isSeq(value.events_next_before));

interface HubRuns {
  readonly runs: readonly HubRun[];
  readonly next: string | null;
  readonly total: number | null;
}

async function askRuns(
  context: TasksContext,
  task: string,
  before: string | null,
  limit: number,
  events: number,
  view: HubView | null = null,
): Promise<HubRuns> {
  const query = new URLSearchParams({ limit: String(limit), events: String(events) });
  if (view !== null) query.set('sort', view.sort);
  if (before !== null) query.set('before', before);
  const path = `/v1/tasks/${encodeURIComponent(task)}/ci-runs`;
  const answer = await context.client.request('GET', `${path}?${query.toString()}`);
  if (!isRecord(answer) || !Array.isArray(answer.runs) || !answer.runs.every(isHubRun))
    throw new HubError('unavailable', 200);
  const next = answer.next_before;
  if (!isNext(next)) throw new HubError('unavailable', 200);
  return { runs: answer.runs, next, total: countedTotal(answer.total) };
}

/** The cursor of the next page: a run's ID newest first, a text of the hub's own the other way round, null at the end. */
const isNext = (value: unknown): value is string | null => value === null || isUuid7(value) || isViewCursor(value);

/** Enters `events` into the store and takes them as the reader settled them (module comment). */
async function take(
  context: TasksContext,
  org: string,
  wg: string,
  events: readonly StoredEvent[],
  generation: number,
): Promise<EventEntry[]> {
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation !== generation) throw new HubError('unauthorized', 401);
  if (events.length === 0) return [];
  const settled = new Map<number, EventEntry>();
  await context.ingest(org, wg, ascending(events), (entry) => settled.set(entry.scopeSeq, entry));
  const entries = context.store.getState().events[wg]?.entries;
  return events.map((event) => {
    // the store's entry first: a read that began later may have replaced the one settled here
    const entry = entries?.get(event.scope_seq) ?? settled.get(event.scope_seq);
    if (entry === undefined) throw new HubError('unavailable', 200);
    return entry;
  });
}

/** The events of `run` below `from`, newest pages first, and whether they reach its first one. */
async function readOlder(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  run: string,
  from: number | null,
  generation: number,
): Promise<ReadRun> {
  const found: EventEntry[] = [];
  let before = from;
  for (let page = 0; page < RUN_PAGES && before !== null; page += 1) {
    const read = await readEvents(context, wg, { kinds: [CI_CHECK_KIND], task, ref: run }, before, PAGE_MAX);
    found.push(...(await take(context, org, wg, read.events, generation)));
    before = read.nextBefore;
  }
  return { entries: found, whole: before === null };
}

/** One page of the runs of `task`, newest first or in the order of `view`. Its `meta` is the cursor behind which later
 *  runs stand: only with the oldest first, as the hub took the order, and only before the end of the list. */
export async function readCiRuns(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  before: string | null,
  view?: HubView,
): Promise<ListPage<ListedRun, string>> {
  const { generation } = context.store;
  const page = await readViewed(context.client, `/v1/tasks/${task}/ci-runs`, view, before, (asked) =>
    askRuns(context, task, before, RUNS_PAGE, RUN_EVENTS, asked),
  );
  const { next: nextBefore, total, viewed } = page;
  const rows = await Promise.all(
    page.runs.map(async ({ run, events, events_next_before: older }): Promise<ListedRun> => {
      const newest = await take(context, org, wg, events, generation);
      const rest = await readOlder(context, org, wg, task, run, older, generation);
      return { run, entries: [...newest, ...rest.entries], whole: rest.whole };
    }),
  );
  return {
    rows,
    nextBefore,
    truncated: false,
    total,
    ...(view?.sort === OLDEST && viewed === true && nextBefore !== null && { meta: nextBefore }),
    ...(viewed !== undefined && { viewed }),
  };
}

/** The runs of `task` behind the cursor `from` of a page with the oldest first (`view`), the newest event of each.
 *  `named` takes the runs of a page before their events enter the store, and again after the events of each of them; once
 *  it returns false nobody waits for this read any more, and it ends without storing or asking for more. */
export async function readLaterRuns(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  from: string,
  view: HubView,
  named: (runs: readonly Pick<LaterRun, 'run'>[]) => boolean = () => true,
): Promise<readonly LaterRun[]> {
  const { generation } = context.store;
  const found: LaterRun[] = [];
  let before: string | null = from;
  for (let page = 0; page < NEWER_PAGES && before !== null; page += 1) {
    const read: HubRuns = await askRuns(context, task, before, NEWER_RUNS, 1, view);
    if (!named(read.runs)) break;
    for (const { run, events } of read.runs) {
      found.push({ run, entries: await take(context, org, wg, events, generation) });
      if (!named(read.runs)) return found;
    }
    before = read.next;
  }
  return found;
}

/** The events of the runs of `task` that began after `run`, the newest one of each (module comment). */
async function readNewer(context: TasksContext, org: string, wg: string, task: string, run: string) {
  const { generation } = context.store;
  const found: EventEntry[] = [];
  let before: string | null = null;
  for (let page = 0; page < NEWER_PAGES; page += 1) {
    const read: HubRuns = await askRuns(context, task, before, NEWER_RUNS, 1);
    const newer = read.runs.filter((row) => row.run > run);
    const events = newer.flatMap((row) => row.events);
    found.push(...(await take(context, org, wg, events, generation)));
    before = read.next;
    if (before === null || newer.length < read.runs.length) break;
  }
  return found;
}

/** The events of the run `run` of `task`, with whether they are all of its own, and of the runs that may have replaced
 *  it (module comment). */
export async function readCiRun(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  run: string,
): Promise<ReadRun> {
  const [own, newer] = await Promise.all([
    readOlder(context, org, wg, task, run, NEWEST, context.store.generation),
    readNewer(context, org, wg, task, run),
  ]);
  return { entries: [...own.entries, ...newer], whole: own.whole };
}

/** Has the store keep the checks of `task` while a view shows them, until the returned function is called: other events
 *  of the workgroup evict them only beyond twice its bound (`store/slices/events.ts`). */
export function keepCiEvents(store: Store, wg: string, task: string): () => void {
  const key = `ci-runs ${wg} ${task}`;
  setPage(store, key, { ...NO_PAGE, status: 'ready', list: { scope: wg, query: { kinds: [CI_CHECK_KIND], task } } });
  return show(store, { scope: wg, key });
}
