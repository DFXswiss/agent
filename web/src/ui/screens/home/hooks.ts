// Hooks of the situation view (06-web.md section 4.0): the counters of an org, kept current – loaded when shown, after
// every batch of live `attention` frames and after every reconnect, at most once per second (`refreshSummary`); and
// the way back of its sub-pages.
import '../../../core/i18n/lazy/home';
import { useEffect } from 'react';
import { refreshSummary } from '../../../core/attention/load';
import type { AttentionSummary } from '../../../core/store/slices/attention';
import { startNetFreeOn } from '../../../core/work/features';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';

/**
 * The way back of the page of every person (`/o/:org/people`): to the situations (`/o/:org/situation`), whose switch
 * "By person" opens it, or – while the hub has the start page of net free on (ADR-1189) – to the Tasks page, which
 * links every person then (`OverviewScreen`). The sub-page of a situation leads back to Home itself, which links it
 * ("Situations", `HomeSituationScreen`, in its lazy chunk: this module is part of the first load through the badge of
 * the navigation).
 */
export function useSituationBack(org: string): { readonly to: string; readonly label: string } {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const base = `/o/${encodeURIComponent(org)}`;
  return useStore(startNetFreeOn, app.store)
    ? { to: `${base}/tasks`, label: t('shell.page.tasks') }
    : { to: `${base}/situation`, label: t('home.situations') };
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
