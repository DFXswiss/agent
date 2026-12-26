// The hub's counters over every organization of the user (`GET /v1/me/attention/summary`, HOME-TOTALS, rule E-58), kept
// current for the page that shows them: the overview of the situations, the organization card of Home, the people of the
// open main agents, and the overview of the subscriptions (its `subscription_requests`).
import { useEffect } from 'react';
import { refreshAcross } from '../../core/attention/load';
import type { AttentionAcross } from '../../core/store/slices/attention';
import { useAppEnv } from '../shell/context';
import { useLiveReload } from './useLiveReload';
import { useStore } from './useStore';

/** The counters of the other orgs are loaded again this often. */
export const OTHER_ORGS_MS = 30_000;

/**
 * The hub's counters over every org of the user (`attention.across`), kept current: read when shown, after every batch
 * of `attention` frames of the shown org's live channel, after every reconnect and every `OTHER_ORGS_MS` for the other
 * orgs – at most once a second (`refreshAcross`).
 */
export function useAcross(): AttentionAcross | null {
  const { app } = useAppEnv();
  const changes = useStore((state) => state.attention.changes, app.store);
  useEffect(() => {
    refreshAcross(app.tasks);
  }, [app, changes]);
  useEffect(() => {
    const timer = setInterval(() => refreshAcross(app.tasks), OTHER_ORGS_MS);
    return () => clearInterval(timer);
  }, [app]);
  useLiveReload(app.store, () => refreshAcross(app.tasks));
  return useStore((state) => state.attention.across, app.store);
}
