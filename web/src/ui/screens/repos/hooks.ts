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
    };

export interface Pulls {
  readonly status: PullsStatus;
  /** Reads the page after the loaded ones (paging with `after`). */
  readonly loadMore: () => void;
}

/** The pull requests of one repository with `query`'s filters: the first page, read again on every live frame (the
 *  pages loaded beyond it are dropped then), and further pages on request. */
export function usePulls(org: string, query: Omit<PullQuery, 'after'>): Pulls {
  const { app } = useAppEnv();
  const changes = useChanges(org);
  const [status, setStatus] = useState<PullsStatus>({ kind: 'loading' });
  const generation = useRef(0);
  const { repo, cls, author, withoutTask, release, ignored } = query;
  // the filter the page shows now, set when it is committed (before the first page's read starts): a further page
  // read for another filter is dropped even before that read bumps `generation`
  const filter = JSON.stringify([org, repo, cls, author, withoutTask, release, ignored]);
  const shown = useRef(filter);
  useLayoutEffect(() => {
    shown.current = filter;
  }, [filter]);
  useEffect(() => {
    const mine = (generation.current += 1);
    loadPulls(app.tasks, org, { repo, cls, author, withoutTask, release, ignored }).then(
      (page) => {
        if (generation.current === mine) setStatus({ kind: 'ready', pulls: page.pulls, next: page.next, more: false });
      },
      (failure: unknown) => {
        if (generation.current === mine) setStatus({ kind: 'error', code: sendErrorCode(failure) });
      },
    );
  }, [app, org, repo, cls, author, withoutTask, release, ignored, changes]);
  const loadMore = useCallback(() => {
    if (status.kind !== 'ready' || status.next === null || status.more) return;
    const mine = generation.current;
    const loaded = status.pulls;
    setStatus({ ...status, more: true });
    // a further page lands only on the list it extends: a first page that arrived meanwhile (a new filter or a live
    // frame) replaced that list, and the further page is dropped then
    const extending = (current: PullsStatus): boolean =>
      generation.current === mine &&
      shown.current === filter &&
      current.kind === 'ready' &&
      current.more &&
      current.pulls === loaded;
    loadPulls(app.tasks, org, { repo, cls, author, withoutTask, release, ignored, after: status.next }).then(
      (page) => {
        setStatus((current) =>
          extending(current)
            ? { kind: 'ready', pulls: [...loaded, ...page.pulls], next: page.next, more: false }
            : current,
        );
      },
      (failure: unknown) => {
        setStatus((current) => (extending(current) ? { kind: 'error', code: sendErrorCode(failure) } : current));
      },
    );
  }, [app, org, repo, cls, author, withoutTask, release, ignored, status, filter]);
  return { status, loadMore };
}
