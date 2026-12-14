// The read of the repository overview for its pages (ADR-1035): one read of the hub, read again whenever the org's
// live frame `repo_overview` arrives (`store/slices/repos.ts`) - the page shows the hub's answer as it is and keeps
// none across loads (owner rule 2026-12-10).
import { useCallback, useEffect, useState } from 'react';
import { loadOverview, type OverviewQuery, type RepoOverview } from '../../../core/repos/overview';
import { sendErrorCode } from '../../../core/tasks/send';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

export type OverviewStatus =
  | { readonly kind: 'loading' }
  | { readonly kind: 'error'; readonly code: string }
  | { readonly kind: 'ready'; readonly overview: RepoOverview };

/** The overview of `org` (with `query`: one repository's pull requests), read again on every live frame and whenever
 *  `refresh` changes (after a change of the user's own ignore list, before its frame arrives). */
export function useOverview(org: string, query: OverviewQuery = {}, refresh = 0): OverviewStatus {
  const { app } = useAppEnv();
  const changes = useStore((state) => state.repos.changes[org] ?? 0, app.store);
  const [status, setStatus] = useState<OverviewStatus>({ kind: 'loading' });
  const { watch, release, ignored } = query;
  const read = useCallback(() => {
    let current = true;
    loadOverview(app.tasks, org, { watch, release, ignored }).then(
      (overview) => {
        if (current) setStatus({ kind: 'ready', overview });
      },
      (failure: unknown) => {
        if (current) setStatus({ kind: 'error', code: sendErrorCode(failure) });
      },
    );
    return () => {
      current = false;
    };
  }, [app, org, watch, release, ignored]);
  useEffect(() => read(), [read, changes, refresh]);
  return status;
}
