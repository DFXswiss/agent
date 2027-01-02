// The reads of the repository overview for its pages (ADR-1137 section 7): one read of the hub, read again whenever
// the org's live frame `pulls` arrives (`store/slices/repos.ts`) - the page shows the hub's answer as it is and keeps
// none across loads (owner rule 2026-12-10). One read of a filter runs at a time, to its end, and is shown; the frames
// that come meanwhile are one more read after it (`useSerial`). An answer for another filter than the one shown is dropped.
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  loadPulls,
  loadSummary,
  PULL_PAGE,
  type PullPage,
  type PullQuery,
  type RepoPull,
  type RepoShow,
  type RepoSort,
  type RepoSummary,
  type SummaryView,
} from '../../../core/repos/overview';
import type { TasksContext } from '../../../core/tasks/pull';
import { sendErrorCode } from '../../../core/tasks/send';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { useSerial } from './useSerial';

export type SummaryStatus =
  | { readonly kind: 'loading' }
  | { readonly kind: 'error'; readonly code: string }
  | {
      readonly kind: 'ready';
      readonly summary: RepoSummary;
      /** The filter the repositories were asked for with: while another one is read, they and their number are its. */
      readonly show: RepoShow | undefined;
      /** The order they were asked for in: the rows stand in it, whatever order is read meanwhile. */
      readonly sort: RepoSort | undefined;
      /** Whether the read asked for some of the repositories only: none of them is not "no repository at all". */
      readonly narrowed: boolean;
    };

/** How often the org's pull requests changed (frames `pulls`): a page reads again when it moves. */
export function useChanges(org: string): number {
  const { app } = useAppEnv();
  return useStore((state) => state.repos.changes[org] ?? 0, app.store);
}

/** The summary of `org` with the repositories `view` asks for, read again on every live frame and when `view`
 *  changes; the answer shown stays until the new one is there and says which filter and order it is of (`show`, `sort`). `reload` reads
 *  it again after a read that failed. */
export function useSummary(
  org: string,
  view: SummaryView = {},
): { readonly status: SummaryStatus; readonly reload: () => void } {
  const { app } = useAppEnv();
  const changes = useChanges(org);
  // how often the reader read it again
  const [turn, setTurn] = useState(0);
  const [status, setStatus] = useState<SummaryStatus>({ kind: 'loading' });
  const { show, repo, sort, limit, evidence } = view;
  // whether something asked for a read since the last one began
  const stale = useRef(false);
  const next = useCallback(
    (current: () => boolean) => {
      if (!stale.current) return null;
      stale.current = false;
      return loadSummary(app.tasks, org, { show, repo, sort, limit, evidence }).then(
        (summary) => {
          const narrowed = show !== undefined || repo !== undefined;
          if (current()) setStatus({ kind: 'ready', summary, show, sort, narrowed });
        },
        (failure: unknown) => {
          if (current()) setStatus({ kind: 'error', code: sendErrorCode(failure) });
        },
      );
    },
    [app, org, show, repo, sort, limit, evidence],
  );
  const go = useSerial(next);
  useEffect(() => {
    stale.current = true;
    go();
  }, [go, changes, turn]);
  const reload = useCallback(() => {
    setStatus({ kind: 'loading' });
    setTurn((value) => value + 1);
  }, []);
  return { status, reload };
}

export type PullsStatus =
  | { readonly kind: 'loading' }
  | { readonly kind: 'error'; readonly code: string }
  | {
      readonly kind: 'ready';
      readonly pulls: readonly RepoPull[];
      readonly next: string | null;
      /** The hub's number of all of them where the page asked for it (`PullPage.total`). */
      readonly total: number | null;
      /** A further page is being read. */
      readonly more: boolean;
      /** The last read of a further page failed: the pull requests read before it stay. */
      readonly failed: boolean;
    };

export interface Pulls {
  readonly status: PullsStatus;
  /** Reads the page after the loaded ones (paging with `after`). */
  readonly loadMore: () => void;
  /** Reads the list again from its first page, after that read failed. */
  readonly reload: () => void;
}

const LOADING: PullsStatus = { kind: 'loading' };

/** A status and the filter it belongs to. */
interface Held {
  readonly of: string | null;
  readonly status: PullsStatus;
}

/** At most so many reads of one list run at once: each frame begins them again, and a session may ask 600 a minute. */
const AT_ONCE = 3;
/** So many rows after the one before begins each of them. They overlap by the rest of a page, so as many pull requests
 *  may come between two of them without a gap. */
const STEP = 40;

/** The pages of `query` that hold the rows `held`, read again: as many rows, the total and `next` of the last one.
 *  They are asked for together, so a long list shows a change as soon as a short one (KONZEPT E-105); one after the
 *  other, each page would add its time to every frame. The last of `AT_ONCE` reads takes all that follows in a longer
 *  list: without `limit` the hub answers up to 1,000 rows. Where more came or went than the reads overlap, one more such
 *  read follows with what is still missing, while `current` holds; it reads nothing beyond the rows the list holds. */
async function readPages(
  tasks: TasksContext,
  org: string,
  query: PullQuery & { readonly limit: number },
  held: readonly RepoPull[],
  current: () => boolean,
): Promise<PullPage> {
  if (held.length <= query.limit) return loadPulls(tasks, org, query);
  const size = Math.ceil(held.length / query.limit) * query.limit;
  const read = (after: string, limit: number | undefined) =>
    loadPulls(tasks, org, { ...query, total: undefined, limit, after });
  const starts: RepoPull[] = [];
  for (let at = STEP; at < Math.min(size, AT_ONCE * STEP) && at <= held.length; at += STEP) starts.push(held[at - 1]!);
  const [first, ...further] = await Promise.all([
    loadPulls(tasks, org, { ...query, limit: PULL_PAGE }),
    ...starts.map((start, index) =>
      read(start.id, size > AT_ONCE * STEP && index === AT_ONCE - 2 ? undefined : PULL_PAGE),
    ),
  ]);
  let { pulls, next } = first;
  // The hub orders by repository and number, both falling. The number alone says which row comes first, since every
  // read of a list names one repository (`PullQuery.repo`); a list over several would have to compare both.
  const last = () => pulls.at(-1)?.number ?? 0;
  const add = (page: PullPage) => {
    const below = page.pulls.filter((pull) => pull.number < last());
    // a page that ends above the last row so far says nothing of what follows it
    if (below.length > 0 || page.pulls.length === 0) next = page.next;
    pulls = [...pulls, ...below];
  };
  for (const [index, page] of further.entries()) {
    // more came than the reads overlap: between the two rows are missing, and the read below takes all that follows
    if (next === null || last() > starts[index]!.number) break;
    add(page);
  }
  while (next !== null && pulls.length < size && current())
    add(await read(next, size - pulls.length > PULL_PAGE ? undefined : PULL_PAGE));
  const shown = pulls.slice(0, size);
  return { pulls: shown, next: shown.length < pulls.length ? shown.at(-1)!.id : next, total: first.total };
}

/** The pull requests of one repository with `query`'s filters: the first page of `limit`, and further pages on
 *  request. A live frame reads the pages the list holds together and shows them at once, so a reader further down keeps
 *  the place. A further page asked for while the list is read follows that read, before the one of the frames that came
 *  meanwhile, so neither keeps the other from the page. The rows of one filter never stand under another one: from the
 *  change on the list is loading until the new filter is answered. */
export function usePulls(org: string, query: Omit<PullQuery, 'after'>): Pulls {
  const { app } = useAppEnv();
  const changes = useChanges(org);
  // how often the reader read the list again
  const [turn, setTurn] = useState(0);
  const [held, setHeld] = useState<Held>({ of: null, status: LOADING });
  // the status as last set (before React renders it): a further page reads from it, never from an older render
  const latest = useRef<Held>(held);
  const put = useCallback((of: string, status: PullsStatus) => {
    latest.current = { of, status };
    setHeld(latest.current);
  }, []);
  // whether something asked for the list since its last read began, and whether the reader asked for its next page
  const stale = useRef(false);
  const further = useRef(false);
  const { repo, cls, author, withoutTask, release, ignored, countedAs, limit = PULL_PAGE, total } = query;
  // the filter the page shows now, set when it is committed (before the first page's read starts): a further page
  // asked for on the list of another filter is not read
  const filter = JSON.stringify([org, repo, cls, author, withoutTask, release, ignored, countedAs]);
  const shown = useRef(filter);
  useLayoutEffect(() => {
    shown.current = filter;
  }, [filter]);
  const next = useCallback(
    (current: () => boolean) => {
      const asked = { repo, cls, author, withoutTask, release, ignored, countedAs, limit };
      const now = latest.current.status;
      const extending = further.current;
      further.current = false;
      if (extending && now.kind === 'ready' && now.next !== null) {
        return loadPulls(app.tasks, org, { ...asked, after: now.next }).then(
          (page) => {
            if (!current()) return;
            // one that moved down since the list was read is on both: it stays where it is until the next read
            const known = new Set(now.pulls.map((pull) => pull.id));
            const pulls = [...now.pulls, ...page.pulls.filter((pull) => !known.has(pull.id))];
            put(filter, { ...now, pulls, next: page.next, more: false, failed: false });
          },
          () => {
            if (current()) put(filter, { ...now, more: false, failed: true });
          },
        );
      }
      if (!stale.current) return null;
      stale.current = false;
      // a read for the filter shown is as long as its list
      const loaded = now.kind === 'ready' ? now.pulls : [];
      return readPages(app.tasks, org, { ...asked, total }, loaded, current).then(
        (page) => {
          if (!current()) return;
          further.current = further.current && page.next !== null;
          put(filter, { kind: 'ready', ...page, more: further.current, failed: false });
        },
        (failure: unknown) => {
          if (!current()) return;
          further.current = false;
          put(filter, { kind: 'error', code: sendErrorCode(failure) });
        },
      );
    },
    [app, org, repo, cls, author, withoutTask, release, ignored, countedAs, limit, total, filter, put],
  );
  const go = useSerial(next);
  useEffect(() => {
    // what another filter left goes for good: back at it before the one between is answered, it does not return
    if (latest.current.of !== filter) {
      further.current = false;
      put(filter, LOADING);
    }
    stale.current = true;
    go();
  }, [go, filter, changes, turn, put]);
  const reload = useCallback(() => {
    put(filter, LOADING);
    setTurn((value) => value + 1);
  }, [filter, put]);
  const loadMore = useCallback(() => {
    const { of, status: now } = latest.current;
    if (of !== filter || shown.current !== filter) return;
    if (now.kind !== 'ready' || now.next === null || now.more) return;
    put(filter, { ...now, more: true, failed: false });
    further.current = true;
    go();
  }, [filter, go, put]);
  return { status: held.of === filter ? held.status : LOADING, loadMore, reload };
}
