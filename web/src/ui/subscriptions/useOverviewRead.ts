// What the overview `/subscriptions` reads: the hub's figures alone (`useSummary`) and the hub's number of the
// subscriptions that wait for the reader. Neither the list of the subscriptions (`GET /v1/me/subscriptions`) nor any
// record is read or opened: those belong to the list, `/subscriptions/all` (`useSubscriptionsRead`).
//
// One exception: for the holder of the role `operator` with a granted organization the hub matches a token file to the
// record of its name by the keys of the sealed names (`summaryTarget`). Without them such a file would count twice, so
// the overview would show other totals than the list; only for that holder the list is read and opened here as well
// (`useNamedSummary`).
import { useEffect, useMemo, useRef } from 'react';
import { useLocation } from 'react-router-dom';
import { refreshAcross } from '../../core/attention/load';
import { selectSubscriptionSignal } from '../../core/store/slices/notifications';
import { adminOrgIds } from '../../core/subscriptions/orgs';
import { waitingPlaces } from '../../core/subscriptions/overview-view';
import { useNow } from '../countdown/useNow';
import { useAcross } from '../hooks/useAcross';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';
import { loginTarget } from '../shell/guard';
import { TICK_MS } from './texts';
import { useNamedSummary, useSubscriptions, useSummary } from './useSubscriptions';

/** The hub's number of the subscriptions that wait for the reader's login or check: `subscription_requests` of `GET
 *  /v1/me/attention/summary`, the number of the tile "Needs a decision" - the own ones and, for an admin, those of the
 *  organizations (ADR-1892). 0 while it is not read. */
function useRequests(): number {
  const { app } = useAppEnv();
  const across = useAcross();
  // a subscription just started or stopped asking: the number follows at once, as the figures do. Only a new signal
  // reads: `useAcross` reads when the page is shown, and a second call then would be one more request a second later
  const signal = useStore(selectSubscriptionSignal, app.store);
  const answered = useRef(signal);
  useEffect(() => {
    if (answered.current === signal) return;
    answered.current = signal;
    refreshAcross(app.tasks);
  }, [app, signal]);
  return across?.subscription_requests ?? 0;
}

/** The figures of the overview in the variant `fable`, read with the window of the charts' range `rangeId`. */
export function useOverviewRead(rangeId: string, fable: boolean) {
  const { app } = useAppEnv();
  const location = useLocation();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  const named = useNamedSummary();
  const { rows, error, reload } = useSubscriptions(false, named);
  const now = useNow(true, TICK_MS);
  const read = useSummary(rows, rangeId, fable ? 'fable' : 'general', false);
  const { summary } = read;
  const variant = (fable ? summary?.fable : summary?.general) ?? null;
  // while a variant just switched to is read, the page holds the other one: it lists subscriptions all the same
  const held = variant ?? (fable ? summary?.general : summary?.fable) ?? null;
  const asking = summary?.asking ?? null;
  const total = useRequests();
  // an active admin of an organization while the hub has its subscriptions on (ADR-1892)
  const admin = useStore((state) => adminOrgIds(state).length > 0, app.store);
  const failure = error ?? read.error;
  const waiting = waitingPlaces(total, asking, admin, summary !== null || failure !== null);
  const found = useMemo(() => new Map((variant?.accounts ?? []).map((account) => [account.key, account])), [variant]);
  return {
    /** Where a locked session signs in again (null while it is unlocked). */
    locked: unlocked ? null : loginTarget(location.pathname, location.search, location.hash),
    now,
    fable,
    read,
    /** The figures of the shown variant, null until they are there. */
    variant,
    /** The subscriptions of the shown variant by key: the hub's figures, no name. */
    found,
    /** The hub's keys of the own ones that ask their owner (the counts of the categories). */
    asking,
    admin,
    /** Where the ones that wait for the reader stand (`waitingPlaces`). */
    waiting,
    /** The hub's number of all of them, never less than the own ones. */
    requests: Math.max(total, waiting.own),
    listed: held !== null && held.accounts.length > 0,
    load: {
      rows: variant === null ? null : [],
      error: failure,
      reload: error !== null ? reload : read.reload,
    },
  };
}

export type OverviewState = ReturnType<typeof useOverviewRead>;
