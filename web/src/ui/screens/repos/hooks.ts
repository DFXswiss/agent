// The reads of the repository overview for its pages (ADR-1137 section 7): one read of the hub, read again whenever
// the org's live frame `pulls` arrives (`store/slices/repos.ts`) - the page shows the hub's answer as it is and keeps
// none across loads (owner rule 2026-12-10). An answer of a read a newer one replaced is dropped.
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  loadPulls,
  loadSummary,
  type PullQuery,
  type RepoPull,
  type RepoSummary,
  type SummaryView,
} from '../../../core/repos/overview';
import { sendErrorCode } from '../../../core/tasks/send';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

/** The pull requests a page of one repository's list reads, and the most one read asks for (the hub's bound). */
export const PULL_PAGE = 50;
const PULLS_MOST = 1000;

export type SummaryStatus =
  | { readonly kind: 'loading' }
  | { readonly kind: 'error'; readonly code: string }
  | {
      readonly kind: 'ready';
      readonly summary: RepoSummary;
      /** Whether the read asked for some of the repositories only: none of them is not "no repository at all". */
      readonly narrowed: boolean;
    };

/** How often the org's pull requests changed (frames `pulls`): a page reads again when it moves. */
export function useChanges(org: string): number {
  const { app } = useAppEnv();
  return useStore((state) => state.repos.changes[org] ?? 0, app.store);
}

/** The summary of `org` with the repositories `view` asks for, read again on every live frame and when `view`
 *  changes; the answer shown stays until the new one is there. */
export function useSummary(org: string, view: SummaryView = {}): SummaryStatus {
  const { app } = useAppEnv();
  const changes = useChanges(org);
  const [status, setStatus] = useState<SummaryStatus>({ kind: 'loading' });
  const { q, show, sort, descending, limit } = view;
  const read = useCallback(() => {
    let current = true;
    loadSummary(app.tasks, org, { q, show, sort, descending, limit }).then(
      (summary) => {
        const narrowed = show !== undefined || (q ?? '') !== '';
        if (current) setStatus({ kind: 'ready', summary, narrowed });
      },
      (failure: unknown) => {
        if (current) setStatus({ kind: 'error', code: sendErrorCode(failure) });
      },
    );
    return () => {
      current = false;
    };
  }, [app, org, q, show, sort, descending, limit]);
  useEffect(() => read(), [read, changes]);
  return status;
}

export type PullsStatus =
  | { readonly kind: 'loading' }
  | { readonly kind: 'error'; readonly code: string }
  | {
      readonly kind: 'ready';
      readonly pulls: readonly RepoPull[];
      readonly next: string | null;
      /** The authors to filter by, as the first page names them. */
      readonly authors?: readonly string[] | undefined;
      /** A further page is being read. */
      readonly more: boolean;
      /** The last read of a further page failed: the pull requests read before it stay. */
      readonly failed: boolean;
    };

export interface Pulls {
  readonly status: PullsStatus;
  /** Reads the page after the loaded ones (paging with `after`). */
  readonly loadMore: () => void;
}

/** The pull requests of one repository with `query`'s filters: the first page, and further pages on request. A live
 *  frame reads as many as the list holds in one read, so a reader further down keeps the place. */
export function usePulls(org: string, query: Omit<PullQuery, 'after' | 'limit'>): Pulls {
  const { app } = useAppEnv();
  const changes = useChanges(org);
  const [status, setStatus] = useState<PullsStatus>({ kind: 'loading' });
  // the status as last set (before React renders it): a further page reads from it, never from an older render
  const latest = useRef<PullsStatus>(status);
  const put = useCallback((next: PullsStatus) => {
    latest.current = next;
    setStatus(next);
  }, []);
  const generation = useRef(0);
  const { repo, cls, author, withoutTask, release, ignored } = query;
  // the filter the page shows now, set when it is committed (before the first page's read starts): a further page
  // read for another filter is dropped even before that read bumps `generation`
  const filter = JSON.stringify([org, repo, cls, author, withoutTask, release, ignored]);
  const shown = useRef(filter);
  useLayoutEffect(() => {
    shown.current = filter;
  }, [filter]);
  // the read whose first page the list shown comes from: while a newer read is on its way the list is of the old
  // filter or an older frame, and its cursor `next` belongs to that read, so no further page is read for it
  const listed = useRef(0);
  // the filter of the list shown: only a read for the same one is as long as that list
  const held = useRef('');
  useEffect(() => {
    const mine = (generation.current += 1);
    const now = latest.current;
    const loaded = held.current === filter && now.kind === 'ready' ? now.pulls.length : 0;
    const limit = Math.min(PULLS_MOST, Math.max(1, Math.ceil(loaded / PULL_PAGE)) * PULL_PAGE);
    loadPulls(app.tasks, org, { repo, cls, author, withoutTask, release, ignored, limit }).then(
      (page) => {
        if (generation.current !== mine) return;
        listed.current = mine;
        held.current = filter;
        const { pulls, next, authors } = page;
        put({ kind: 'ready', pulls, next, authors, more: false, failed: false });
      },
      (failure: unknown) => {
        if (generation.current === mine) put({ kind: 'error', code: sendErrorCode(failure) });
      },
    );
  }, [app, org, repo, cls, author, withoutTask, release, ignored, filter, changes, put]);
  const loadMore = useCallback(() => {
    const now = latest.current;
    if (now.kind !== 'ready' || now.next === null || now.more) return;
    if (listed.current !== generation.current || shown.current !== filter) return;
    const mine = generation.current;
    const asked: PullsStatus = { ...now, more: true, failed: false };
    put(asked);
    // a further page lands only on the list it extends: a newer read (a new filter or a live frame) replaces that
    // list, and the further page is dropped then, in whichever order the answers arrive
    const extending = () => latest.current === asked && generation.current === mine && shown.current === filter;
    const further = { repo, cls, author, withoutTask, release, ignored, after: now.next, limit: PULL_PAGE };
    loadPulls(app.tasks, org, further).then(
      (page) => {
        if (!extending()) return;
        put({ ...now, pulls: [...now.pulls, ...page.pulls], next: page.next, more: false, failed: false });
      },
      () => {
        if (extending()) put({ ...now, more: false, failed: true });
      },
    );
  }, [app, org, repo, cls, author, withoutTask, release, ignored, filter, put]);
  return { status, loadMore };
}
