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
import { useNow } from '../countdown/useNow';
import { useAcross } from '../hooks/useAcross';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';
import { loginTarget } from '../shell/guard';
import { TICK_MS } from './texts';
import { useNamedSummary, useSubscriptions, useSummary } from './useSubscriptions';

/** The hub's number of the subscriptions that wait for the reader's login or check: `subscription_requests` of `GET
 *  /v1/me/attention/summary`, the number of the tile "Needs a decision" - the own ones and, for an admin, those of the
 *  organizations (ADR-1892). While it is not read, or names none although the summary of the page does (it is read at
 *  another moment), the summary's own `owner_requests`, so no expired login goes unseen. */
function useRequests(own: number): number {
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
  const all = across?.subscription_requests ?? 0;
  return all > 0 ? all : own;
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
  const requests = useRequests(asking?.length ?? 0);
  const found = useMemo(
    () => new Map((variant?.accounts ?? []).map((account) => [account.key, { account, row: null }])),
    [variant],
  );
  return {
    /** Where a locked session signs in again (null while it is unlocked). */
    locked: unlocked ? null : loginTarget(location.pathname, location.search, location.hash),
    now,
    fable,
    read,
    /** The figures of the shown variant, null until they are there. */
    variant,
    /** The subscriptions of the shown variant by key, without a row: the overview names none. */
    found,
    /** The hub's keys of the own ones that ask their owner (the counts of the categories). */
    asking,
    requests,
    listed: held !== null && held.accounts.length > 0,
    load: {
      rows: variant === null ? null : [],
      error: error ?? read.error,
      reload: error !== null ? reload : read.reload,
    },
  };
}

export type OverviewState = ReturnType<typeof useOverviewRead>;
