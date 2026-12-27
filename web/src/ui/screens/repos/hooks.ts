// The reads of the repository overview for its pages (ADR-1137 section 7): one read of the hub, read again whenever
// the org's live frame `pulls` arrives (`store/slices/repos.ts`) - the page shows the hub's answer as it is and keeps
// none across loads (owner rule 2026-12-10). An answer of a read a newer one replaced is dropped.
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { loadPulls, loadSummary, type PullQuery, type RepoPull, type RepoSummary } from '../../../core/repos/overview';
import { sendErrorCode } from '../../../core/tasks/send';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

export type SummaryStatus =
  | { readonly kind: 'loading' }
  | { readonly kind: 'error'; readonly code: string }
  | { readonly kind: 'ready'; readonly summary: RepoSummary };

/** How often the org's pull requests changed (frames `pulls`): a page reads again when it moves. */
export function useChanges(org: string): number {
  const { app } = useAppEnv();
  return useStore((state) => state.repos.changes[org] ?? 0, app.store);
}

/** The summary of `org`, read again on every live frame. */
export function useSummary(org: string): SummaryStatus {
  const { app } = useAppEnv();
  const changes = useChanges(org);
  const [status, setStatus] = useState<SummaryStatus>({ kind: 'loading' });
  const read = useCallback(() => {
    let current = true;
    loadSummary(app.tasks, org).then(
      (summary) => {
        if (current) setStatus({ kind: 'ready', summary });
      },
      (failure: unknown) => {
        if (current) setStatus({ kind: 'error', code: sendErrorCode(failure) });
      },
    );
    return () => {
      current = false;
    };
  }, [app, org]);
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

const LOADING: PullsStatus = { kind: 'loading' };

/** A status and the filter it belongs to. */
interface Held {
  readonly of: string | null;
  readonly status: PullsStatus;
}

/** The pull requests of one repository with `query`'s filters: the first page, read again on every live frame (the
 *  pages loaded beyond it are dropped then), and further pages on request. The rows of one filter never stand under
 *  another one: from the change on the list is loading until the new filter is answered. */
export function usePulls(org: string, query: Omit<PullQuery, 'after'>): Pulls {
  const { app } = useAppEnv();
  const changes = useChanges(org);
  const [held, setHeld] = useState<Held>({ of: null, status: LOADING });
  // the status as last set (before React renders it): a further page reads from it, never from an older render
  const latest = useRef<Held>(held);
  const put = useCallback((of: string, status: PullsStatus) => {
    latest.current = { of, status };
    setHeld(latest.current);
  }, []);
  const generation = useRef(0);
  const { repo, cls, author, withoutTask, release, ignored, countedAs } = query;
  // the filter the page shows now, set when it is committed (before the first page's read starts): a further page
  // read for another filter is dropped even before that read bumps `generation`
  const filter = JSON.stringify([org, repo, cls, author, withoutTask, release, ignored, countedAs]);
  const shown = useRef(filter);
  useLayoutEffect(() => {
    shown.current = filter;
  }, [filter]);
  // the read whose first page the list shown comes from: while a newer read is on its way the list is of an older
  // frame, and its cursor `next` belongs to that read, so no further page is read for it
  const listed = useRef(0);
  useEffect(() => {
    const mine = (generation.current += 1);
    // what another filter left goes for good: back at it before the one between is answered, it does not return
    if (latest.current.of !== filter) put(filter, LOADING);
    loadPulls(app.tasks, org, { repo, cls, author, withoutTask, release, ignored, countedAs }).then(
      (page) => {
        if (generation.current !== mine) return;
        listed.current = mine;
        put(filter, { kind: 'ready', pulls: page.pulls, next: page.next, more: false, failed: false });
      },
      (failure: unknown) => {
        if (generation.current === mine) put(filter, { kind: 'error', code: sendErrorCode(failure) });
      },
    );
  }, [app, org, repo, cls, author, withoutTask, release, ignored, countedAs, filter, changes, put]);
  const loadMore = useCallback(() => {
    const now = latest.current.status;
    if (now.kind !== 'ready' || now.next === null || now.more) return;
    if (listed.current !== generation.current || shown.current !== filter) return;
    const mine = generation.current;
    const asked: PullsStatus = { ...now, more: true, failed: false };
    put(filter, asked);
    // a further page lands only on the list it extends: a newer read (a new filter or a live frame) replaces that
    // list, and the further page is dropped then, in whichever order the answers arrive
    const extending = () => latest.current.status === asked && generation.current === mine && shown.current === filter;
    loadPulls(app.tasks, org, { repo, cls, author, withoutTask, release, ignored, countedAs, after: now.next }).then(
      (page) => {
        if (!extending()) return;
        const pulls = [...now.pulls, ...page.pulls];
        put(filter, { kind: 'ready', pulls, next: page.next, more: false, failed: false });
      },
      () => {
        if (extending()) put(filter, { ...now, more: false, failed: true });
      },
    );
  }, [app, org, repo, cls, author, withoutTask, release, ignored, countedAs, filter, put]);
  return { status: held.of === filter ? held.status : LOADING, loadMore };
}
