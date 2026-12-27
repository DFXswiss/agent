// What the overview `/subscriptions` reads: the hub's figures alone (`useSummary`) and the hub's number of the
// subscriptions of the organizations that wait for the reader as their admin. Neither the list of the subscriptions
// (`GET /v1/me/subscriptions`) nor any record is read or opened: those belong to the list, `/subscriptions/all`
// (`useSubscriptionsRead`).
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
import type { WaitingPlaces } from '../../core/subscriptions/overview-view';
import { useNow } from '../countdown/useNow';
import { useAcross } from '../hooks/useAcross';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';
import { loginTarget } from '../shell/guard';
import { TICK_MS } from './texts';
import { useNamedSummary, useSubscriptions, useSummary } from './useSubscriptions';

/** The hub's number of the organizations' subscriptions that wait for the reader as an admin (ADR-1892):
 *  `org_subscription_requests` of `GET /v1/me/attention/summary`. Null while it is not read and from an older hub.
 *  `current`: the newest read of it did not fail. */
function useOrgRequests(): { readonly orgs: number | null; readonly current: boolean } {
  const { app } = useAppEnv();
  const across = useAcross();
  const failed = useStore((state) => state.attention.acrossFailed, app.store);
  // a subscription just started or stopped asking: the number follows at once, as the figures do. Only a new signal
  // reads: `useAcross` reads when the page is shown, and a second call then would be one more request a second later
  const signal = useStore(selectSubscriptionSignal, app.store);
  const answered = useRef(signal);
  useEffect(() => {
    if (answered.current === signal) return;
    answered.current = signal;
    refreshAcross(app.tasks);
  }, [app, signal]);
  return { orgs: across?.org_subscription_requests ?? null, current: !failed };
}

/** The figures of the overview in the variant `fable`, read with the window of the charts' range `rangeId`. */
export function useOverviewRead(rangeId: string, fable: boolean) {
  const { app } = useAppEnv();
  const location = useLocation();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  const named = useNamedSummary();
  const { rows, error, reload } = useSubscriptions(false, named);
  const now = useNow(true, TICK_MS);
  const read = useSummary(rows, rangeId, fable ? 'fable' : 'general', false, error);
  const { summary } = read;
  const variant = (fable ? summary?.fable : summary?.general) ?? null;
  // while a variant just switched to is read, the page holds the other one: it lists subscriptions all the same
  const held = variant ?? (fable ? summary?.general : summary?.fable) ?? null;
  // each number is the hub's own: none is derived from another one, and one that is not known stays unknown
  const own = summary?.requests ?? null;
  const { orgs, current } = useOrgRequests();
  // the newest read of the figures failed, or that of the list they wait for: what the page holds is of an earlier read
  // (its time stands in the card)
  const { failed } = read;
  const last = useMemo<WaitingPlaces>(() => ({ own, orgs }), [own, orgs]);
  const waiting = useMemo<WaitingPlaces>(
    () => ({ own: failed ? null : own, orgs: current ? orgs : null }),
    [failed, own, current, orgs],
  );
  // an active admin of an organization while the hub has its subscriptions on (ADR-1892)
  const admin = useStore((state) => adminOrgIds(state).length > 0, app.store);
  const failure = error ?? read.error;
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
    admin,
    /** The newest read of the figures failed: `variant` is of an earlier read or null, and no number of it may ask for
     *  an action or name the way to the list; until the next good read, also while "Reload" waits for it. */
    failed,
    /** How many wait for the reader, per place (`WaitingPlaces`); a number whose newest read failed is not known. */
    waiting,
    /** The same numbers as last read, also after a failed read: only for what must not change with one failed read. */
    last,
    listed: held !== null && held.accounts.length > 0,
    load: {
      rows: variant === null ? null : [],
      error: failure,
      reload: error !== null ? reload : read.reload,
    },
  };
}

export type OverviewState = ReturnType<typeof useOverviewRead>;
