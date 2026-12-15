// Hooks of the situation view (06-web.md section 4.0): the counters of an org, kept current – loaded when shown, after
// every batch of live `attention` frames and after every reconnect, at most once per second (`refreshSummary`); and
// the way back of its sub-pages.
import { useEffect } from 'react';
import { refreshSummary } from '../../../core/attention/load';
import type { AttentionSummary } from '../../../core/store/slices/attention';
import { startNetFreeOn } from '../../../core/work/features';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';

/**
 * The way back of a sub-page of the situation view (`/o/:org/situation`, `/o/:org/people`): to the start page with
 * the view it came from (`query`). While the hub has the start page of net free on (ADR-1189) the page that links the
 * sub-page: the start page itself, without the view, for a situation (`linked`: its numbers link them there), else the
 * landing page of the tasks, which links every person (`TasksLandingScreen`).
 */
export function useSituationBack(
  org: string,
  query: string,
  linked = false,
): { readonly to: string; readonly label: string } {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const base = `/o/${encodeURIComponent(org)}`;
  if (!useStore(startNetFreeOn, app.store)) return { to: `${base}${query}`, label: t('home.nav') };
  return linked ? { to: base, label: t('home.nav') } : { to: `${base}/tasks`, label: t('shell.page.tasks') };
}

export function useSummary(org: string): AttentionSummary | null {
  const { app } = useAppEnv();
  const changes = useStore((state) => state.attention.changes, app.store);
  useEffect(() => {
    refreshSummary(app.tasks, org);
  }, [app, org, changes]);
  useLiveReload(app.store, () => refreshSummary(app.tasks, org));
  return useStore((state) => state.attention.summaries[org] ?? null, app.store);
}
