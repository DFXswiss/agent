// Pulls of encrypted events for the task screens (03-api.md section 4.4, `GET /v1/scopes/{scope}/events`): the live
// channel starts a new scope at its head (`hello`), so events written before – task titles (`task.meta`), the
// profiles of the org (`org.profile`, `wg.profile`, `member.profile`), the prompts of a task – are pulled once: the
// newest page of the query (`before`, ADR-086 section 1; never every page), read by the event reader like streamed
// ones (never trusted unverified). The one exception are the org's views, labels and field definitions (ADR-455):
// what their lists show is decided by their oldest events, so they read every page to the start, not here but with
// `loadKindToStart` (`org-events.ts`).
//
// `pullOnce` shares one pull per query and store generation (a sign-out starts over); a failed pull is forgotten so
// that the next caller tries again.
//
// `TasksContext` is what the task flows (`core/tasks/*`) need of the signed-in browser: the store, the signed client,
// the log job of an org (refresh after `seq_conflict`) and the event reader (pulled events enter the store exactly like
// streamed ones, 04-crypto.md section 5.12). `AppSession.tasks` provides it; tests pass doubles.
import { NEWEST, PAGE_MAX } from '../net/pages';
import { readEvents } from './org-events';
import type { SignedClient } from '../net/signedFetch';
import type { StoredEvent } from '../net/sse';
import type { EventEntry } from '../store/slices/events';
import type { Store } from '../store/store';

export interface TasksContext {
  readonly store: Store;
  readonly client: Pick<SignedClient, 'request'>;
  /** Runs the log verification job of `org`; true when it completed. */
  readonly refreshLog: (org: string) => Promise<boolean>;
  /** Reads pulled events of a scope of `org` into the `events` slice; `each` gets every one as the reader settled it,
   *  also one the bounded slice evicts at once. */
  readonly ingest: (
    org: string,
    scopeId: string,
    items: readonly StoredEvent[],
    each?: (entry: EventEntry) => void,
  ) => Promise<void>;
  readonly now: () => number;
}

export interface PullQuery {
  readonly kinds: readonly string[];
  /** Only the events of this task. */
  readonly task?: string;
  /** Only the events with this `ref` (an operation's events, KOR-39). */
  readonly ref?: string;
  /** Pages (newest first) to read at most (default 1). */
  readonly pages?: number;
}

/**
 * Reads the newest page of the query (`PAGE_MAX` events; `pages` pages at most, newest first) and hands it to the
 * reader (not after a sign-out); returns the number of events read. Never every page (ADR-086 section 1): lists that need older events page
 * with `core/tasks/pages.ts`.
 */
export async function pullEvents(
  context: TasksContext,
  org: string,
  scopeId: string,
  query: PullQuery,
): Promise<number> {
  return (await pullPages(context, org, scopeId, query)).count;
}

/** What a pull read: the number of events and whether older ones remain that its page limit left out. */
export interface Pulled {
  readonly count: number;
  readonly cut: boolean;
}

/** `pullEvents`, also saying whether the page limit left older events out. */
export async function pullPages(
  context: TasksContext,
  org: string,
  scopeId: string,
  query: PullQuery,
): Promise<Pulled> {
  const filter = {
    kinds: query.kinds,
    ...(query.task !== undefined && { task: query.task }),
    ...(query.ref !== undefined && { ref: query.ref }),
  };
  const generation = context.store.generation;
  let before: number | null = NEWEST;
  let count = 0;
  for (let page = 0; page < (query.pages ?? 1) && before !== null; page += 1) {
    // a kind of ADR-455 an older hub does not know is `ticketing_unsupported` (`readEvents`)
    const read = await readEvents(context, scopeId, filter, before, PAGE_MAX);
    count += read.events.length;
    before = read.nextBefore;
    // an answer after a sign-out writes nothing into the next person's store (and reads no further page)
    if (context.store.generation !== generation) break;
    await context.ingest(org, scopeId, read.events);
  }
  return { count, cut: before !== null };
}

const shared = new WeakMap<object, Map<string, Promise<number>>>();

/** `pullEvents` once per query and store generation (concurrent callers share the pull). */
export function pullOnce(context: TasksContext, org: string, scopeId: string, query: PullQuery): Promise<number> {
  const store = context.store;
  const pulls = shared.get(store) ?? new Map<string, Promise<number>>();
  shared.set(store, pulls);
  const key = `${store.generation} ${org} ${scopeId} ${query.kinds.join(',')} ${query.task ?? ''} ${query.ref ?? ''} ${query.pages ?? 1}`;
  const known = pulls.get(key);
  if (known !== undefined) return known;
  const pull = pullEvents(context, org, scopeId, query).catch((error: unknown) => {
    pulls.delete(key);
    throw error;
  });
  pulls.set(key, pull);
  return pull;
}
