// The lists of linked pull requests as the hub orders, filters, counts and pages them
// (`GET /v1/workgroups/{wg}/pr-links`, contracts/changes/LISTS-LINKED-PULLS.md; ADR-1516 sections 12 and 15): the list
// pages, which read on while scrolling, and the page "Pull Requests", which takes only the figures of a first page of
// one row.
//
// - `LinkQuery`: what a list asks for. The person and the age are the page's filters; `sort`, `kept` (the filter
//   "State") and `auto` (the filter "Auto-merge") are the list's, which only the open list has (the merged ones have the
//   orders by time); `people` asks for the first persons of the hub's numbers per person, `total` for the total of the
//   whole filtered list.
// - `linkSearch`: the query of the request in one fixed order, without the cursor. It is the list's key in the store as
//   well (`queryKey`), so two lists that ask for different things never share IDs or figures.
// - `watchQuery`: a list on the screen is read again, as many pages as it holds (`loadQuery` `again`), whenever the hub
//   says that the lists and figures of its workgroup answer something else than before (the live frame `pr_links`,
//   contracts/changes/PULLS-LINKS-FRAME.md, which follows the commit that stored it) and after every new connection of
//   the live channel, which may have missed such a frame. The hub decides which entries it holds then; a list nobody
//   looks at is not read.
// - `rereadShown`: the read of all of them, `READS_AT_ONCE` at the same time and in the order they came onto the
//   screen, so the last list of a view with one list per line (Home) follows after the longest reads and not after the
//   sum of all. It begins at once; what asks while it runs gets one more read after it, however many ask, so the last
//   read begins after the last change. A list that left the screen while the ones before it were read is not read, and
//   none is after a sign-out: both are looked at again right before each read begins.
// - `rereadQueries`: the same for the lists the hub orders and filters alone, right after a link, an unlink or a change
//   of a link's person on the page itself; the other lists take that change over by themselves (`addLink`, `removeLink`).
// - `READS_AT_ONCE` bounds the reads of a workgroup, not those of one call: a frame and a change on the page that
//   overlap, or two changes, share the same reads (`taken`, `free`), and a read that finds none free begins when one
//   that runs has ended, in the order they asked.
// - A read nobody needs any more holds none of them: when its list leaves the screen (a navigation) or the person signs
//   out while it runs, it gives its place back at once and its request is cancelled by the signal its read was given
//   (`readOnce`, `ShownRead`). So the read after a change on the next page never waits behind the reads of the page
//   before, however long the hub takes to answer them. A read that rejects ends only itself.
//
// The client orders, filters and counts nothing of these lists (CONTRIBUTING "The frontend shows what the database holds").
import { type Store, subscribe } from '../store/store';

/** The orders of the open list; the first one is what the pages start with, as every list of pull requests does. */
export const LINK_SORTS = ['newest', 'oldest', 'need'] as const;
export type LinkSort = (typeof LINK_SORTS)[number];

/** The most entries one read of a list page asks for. */
export const LINK_PAGE = 50;

/** The most lists of a workgroup that are read again at the same time (`rereadShown`, `rereadQueries`): below the six
 *  connections a browser keeps to one host, so a click beside them is not queued behind them. */
export const READS_AT_ONCE = 4;

export interface LinkQuery {
  /** The links of this task alone, every one of them, by the time of the link: of the filters and orders below the hub
   *  knows `sort` alone, `newest` or `oldest` (contracts/changes/LISTS-VIEWS-TIMES.md). */
  readonly task?: string;
  /** The merged pull requests with reviews or fixes pending (`state=obligation`) in place of the open ones. */
  readonly obligations?: boolean;
  /** The ones whose state the hub does not know (`state=unknown`) in place of the open ones, for `reason` alone or,
   *  with '', for every reason (contracts/changes/PULLS-LINK-STATES.md). */
  readonly unknown?: { readonly reason: string };
  /** A user ID, null for everyone. */
  readonly person?: string | null;
  readonly age?: string | null;
  readonly sort?: LinkSort;
  /** The filter "State" ('' for none). */
  readonly kept?: string;
  /** The filter "Auto-merge" ('' for none). */
  readonly auto?: string;
  readonly limit: number;
  /** How many persons of the hub's numbers per person to answer; absent: every one. */
  readonly people?: number;
}

/** The order the address names, the first one by default. */
export const linkSort = (value: string): LinkSort => LINK_SORTS.find((sort) => sort === value) ?? LINK_SORTS[0];

/** The query of the request (module comment). */
export function linkSearch(query: LinkQuery): string {
  if (query.task !== undefined) {
    const order = query.sort === undefined ? {} : { sort: query.sort };
    return new URLSearchParams({ task: query.task, ...order, limit: String(query.limit), total: 'true' }).toString();
  }
  const state = query.unknown !== undefined ? 'unknown' : query.obligations === true ? 'obligation' : 'open';
  const params = new URLSearchParams({ state });
  const set = (name: string, value: string | null | undefined) => {
    if (value !== undefined && value !== null && value !== '') params.set(name, value);
  };
  set('person', query.person);
  set('age', query.age);
  set('reason', query.unknown?.reason);
  // only the open ones have the order by need, the filters below and the numbers per person
  if (state === 'open' || query.sort !== 'need') set('sort', query.sort);
  if (state === 'open') {
    set('kept', query.kept);
    set('auto', query.auto);
    if (query.people !== undefined) params.set('people', String(query.people));
  }
  params.set('limit', String(query.limit));
  params.set('total', 'true');
  return params.toString();
}

/** The newest ten links of `task` with the number of them all: what the task's tab "Pull requests" shows. */
export const taskPreview = (task: string): string => linkSearch({ task, limit: 10 });

/** The key of the list of `wg` that asks with `search` (`linkSearch`). */
export const queryKey = (wg: string, search: string): string => `${wg} query ${search}`;

/** How a list on the screen is read again. `signal` is aborted once nobody needs the read any more (its list left the
 *  screen, a sign-out): the read hands it to its requests, so the network layer cancels them (`SignedClient.request`).
 *  What it answers is looked at only for a `ReadEnd` (`core/pulls/links.ts` `loadLinks`, `loadQuery`). */
export type ShownRead = (signal: AbortSignal) => Promise<unknown>;

/** How a read of the list `list` (its key in the store) ended without writing, where the lists on the screen have to
 *  know it: `overtaken`, the hub answered it and the answer was left out because a newer read of the list ran;
 *  `unread`, it was ended as the last read of the list that ran, after such an answer had been left out, so the list
 *  shows what it showed before although the hub was asked since. */
export interface ReadEnd {
  readonly list: string;
  readonly end: 'overtaken' | 'unread';
}

const readEnd = (value: unknown): ReadEnd | null =>
  typeof value === 'object' && value !== null && 'list' in value && 'end' in value ? (value as ReadEnd) : null;

/** A list on the screen: how it is read again, whether the page changes it by itself (`rereadQueries`), what ends each
 *  read of it that runs now, and the key of its list while the answer of its last read was left out for a newer read
 *  of that list (`ReadEnd`), else null. */
interface Shown {
  readonly read: ShownRead;
  readonly own: boolean;
  readonly stops: Set<AbortController>;
  overtaken: string | null;
}

/** The lists of one workgroup on the screen of a store. */
interface Watched {
  readonly lists: Set<Shown>;
  /** Ends the listening to the live channel, null while no list is on the screen. */
  stop: (() => void) | null;
  /** Whether a read of them runs, and the store's generation in which something asked for one more, else null. */
  running: boolean;
  asked: number | null;
  /** How many of its lists are being read now, at most `READS_AT_ONCE` whatever began the reads, and the reads that
   *  wait for one of them to end, in the order they asked. */
  reading: number;
  readonly queue: (() => void)[];
}

const watched = new WeakMap<Store, Map<string, Watched>>();

function watchedOf(store: Store, wg: string): Watched {
  const all = watched.get(store) ?? new Map<string, Watched>();
  watched.set(store, all);
  const mine = all.get(wg) ?? { lists: new Set(), stop: null, running: false, asked: null, reading: 0, queue: [] };
  all.set(wg, mine);
  return mine;
}

/** Takes one of the reads the workgroup may have at the same time: at once while one is free, so a read begins with
 *  what asked for it, else once a read that runs has ended and no read waits longer. */
function taken(mine: Watched): Promise<void> | null {
  if (mine.reading < READS_AT_ONCE) {
    mine.reading += 1;
    return null;
  }
  return new Promise((resolve) => mine.queue.push(resolve));
}

/** Gives the read back: to the one that waits longest, else to the workgroup. */
function free(mine: Watched): void {
  const next = mine.queue.shift();
  if (next === undefined) mine.reading -= 1;
  else next();
}

/** Ends every read of `entry` that runs now: nobody needs its answer any more. */
function ended(entry: Shown): void {
  for (const stop of [...entry.stops]) stop.abort();
}

/** Reads the lists of `wg` again at every frame `pr_links` of it and every new connection (module comment), and ends
 *  the reads that run at a sign-out. */
const follow = (store: Store, wg: string, mine: Watched): (() => void) =>
  subscribe(
    store,
    ({ pulls, connection }) => [pulls.changes[wg] ?? 0, connection.round, store.generation] as const,
    ([change, round, generation], [change0, round0, generation0]) => {
      // a sign-out sets both back and asks for nothing: what is read for the person of before is ended
      if (generation !== generation0) mine.lists.forEach(ended);
      else if (change > change0 || round > round0) void rereadShown(store, wg);
    },
    (a, b) => a[0] === b[0] && a[1] === b[1] && a[2] === b[2],
  );

/** Keeps the list as the hub holds it (module comment) until the returned function is called, which also ends the reads
 *  of it that still run. `own`: the page itself puts a link it makes or removes into this list, so `rereadQueries`
 *  leaves it out. */
export function watchQuery(store: Store, wg: string, read: ShownRead, own = false): () => void {
  const mine = watchedOf(store, wg);
  const entry: Shown = { read, own, stops: new Set(), overtaken: null };
  mine.lists.add(entry);
  mine.stop ??= follow(store, wg, mine);
  return () => {
    mine.lists.delete(entry);
    ended(entry);
    if (mine.lists.size > 0) return;
    mine.stop?.();
    mine.stop = null;
  };
}

/** One read of `entry`, until it has ended or nobody needs it any more (`ended`), whichever comes first: the read that
 *  is not needed hands its place on at once and does not hold it until its request answers, which the signal cancels.
 *  It never rejects: a read keeps its failure in its list, and one that rejects all the same ends only itself.
 *  How the read ended is looked at also after its place went on (`readEnded`): a read that was ended answers later. */
async function readOnce(store: Store, mine: Watched, entry: Shown): Promise<void> {
  const stop = new AbortController();
  const { signal } = stop;
  entry.stops.add(stop);
  entry.overtaken = null;
  const left = new Promise<void>((resolve) => signal.addEventListener('abort', () => resolve(), { once: true }));
  // a read that throws before its first wait is a rejection like any other
  const read = (async () => entry.read(signal))().then(
    (end) => readEnded(store, mine, entry, readEnd(end)),
    () => undefined,
  );
  await Promise.race([read, left]);
  entry.stops.delete(stop);
}

/** A read of `entry` ended without writing (`ReadEnd`). Several places may show one list: a frame reads it for each,
 *  the answers of the earlier reads are left out for the last one, and the last place leaves before its answer. Then
 *  no read of the list runs and the hub's answers were thrown away, so the list is read once more for a place that
 *  stayed (`readStayed`). When that place leaves during this read, the read ends without writing again, and the list
 *  is read for the next place whose answer was left out: every such place ends with a read of its own or with a list
 *  that a read wrote. It cannot go on by itself: a read begins here only for a place whose answer was left out, which
 *  takes a newer read of the same list that something else began (a frame, a change on the page, a list that came
 *  onto the screen), and the read takes that mark from its place, so each answer left out is read again for at most
 *  once. */
function readEnded(store: Store, mine: Watched, entry: Shown, end: ReadEnd | null): void {
  if (end === null) return;
  if (end.end === 'overtaken') entry.overtaken = end.list;
  else void readStayed(store, mine, end.list);
}

/** Reads `list` once more for a place on the screen whose answer was left out (`readEnded`), as every read of a list
 *  on the screen: with a place among the `READS_AT_ONCE`, ended when its list leaves or at a sign-out. The place is
 *  chosen right before the read begins, so one that left while the read waited is passed over for the next one, and
 *  nothing is read when none is left or every one was read meanwhile. */
async function readStayed(store: Store, mine: Watched, list: string): Promise<void> {
  const generation = store.generation;
  const later = taken(mine);
  if (later !== null) await later;
  try {
    if (store.generation !== generation) return;
    const stayed = [...mine.lists].find((shown) => shown.overtaken === list);
    if (stayed !== undefined) await readOnce(store, mine, stayed);
  } finally {
    free(mine);
  }
}

/** Reads `entries` of `mine` again, in their order and `READS_AT_ONCE` at the same time (module comment): the bound is
 *  the workgroup's, so the reads of two calls that overlap (a frame and a change on the page, two changes) share it and
 *  never add up to more. Right before each read begins it is looked at again whether its list is still on the screen
 *  and the store is still the one of `generation`: a list that left meanwhile is not read, and after a sign-out none is.
 *  A read whose list leaves while it runs, or that runs at a sign-out, is ended (`readOnce`), so the reads that wait for
 *  a place never wait for an answer nobody needs. */
async function readEach(store: Store, mine: Watched, entries: readonly Shown[], generation: number): Promise<void> {
  const waiting = [...entries];
  const reader = async (): Promise<void> => {
    for (let entry = waiting.shift(); entry !== undefined; entry = waiting.shift()) {
      const later = taken(mine);
      // no turn is waited for while a read is free: the first reads begin with the call itself
      if (later !== null) await later;
      try {
        if (store.generation !== generation) return;
        if (mine.lists.has(entry)) await readOnce(store, mine, entry);
      } finally {
        free(mine);
      }
    }
  };
  await Promise.all(Array.from({ length: Math.min(READS_AT_ONCE, waiting.length) }, reader));
}

/** Every list of `wg` on the screen again (module comment), without one that left it meanwhile and none after a sign-out.
 *  The reads never reject: each keeps its failure in its list. */
export async function rereadShown(store: Store, wg: string): Promise<void> {
  const mine = watched.get(store)?.get(wg);
  if (mine === undefined) return;
  mine.asked = store.generation;
  if (mine.running) return;
  mine.running = true;
  try {
    // what asked before a sign-out asks for nothing after it
    while (mine.asked === store.generation) {
      const generation = mine.asked;
      mine.asked = null;
      await readEach(store, mine, [...mine.lists], generation);
    }
  } finally {
    mine.running = false;
  }
}

/** Every list of `wg` on the screen that the hub orders and filters again, as `rereadShown` reads them (module
 *  comment). */
export async function rereadQueries(store: Store, wg: string): Promise<void> {
  const mine = watched.get(store)?.get(wg);
  if (mine === undefined) return;
  const entries = [...mine.lists].filter((entry) => !entry.own);
  await readEach(store, mine, entries, store.generation);
}
