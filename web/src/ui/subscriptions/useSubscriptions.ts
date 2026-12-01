// Loads "My subscriptions" (`loadSubscriptions`) when shown and every `REFRESH_MS` (the devices read the quotas every
// 15 minutes; a faster refresh shows nothing new), and at once when a `subscription.attention` notification arrives (a
// subscription needs its owner: it shows in "Needs your decision" right away), with the state of the load and a reload.
import { useCallback, useEffect, useState } from 'react';
import { requestErrorCode } from '../../core/requests/client';
import { selectSubscriptionSignal } from '../../core/store/slices/notifications';
import { loadSubscriptions, type SubscriptionRow } from '../../core/subscriptions/subscriptions';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';

export const REFRESH_MS = 60_000;

export interface SubscriptionsState {
  /** Null until the first load. */
  readonly rows: readonly SubscriptionRow[] | null;
  readonly error: string | null;
  readonly reload: () => void;
}

export function useSubscriptions(): SubscriptionsState {
  const { app } = useAppEnv();
  const [rows, setRows] = useState<readonly SubscriptionRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [round, setRound] = useState(0);
  const reload = useCallback(() => setRound((value) => value + 1), []);
  const signal = useStore(selectSubscriptionSignal, app.store);
  useEffect(() => {
    let live = true;
    const read = () =>
      loadSubscriptions(app.tasks).then(
        (found) => {
          if (!live) return;
          setRows(found);
          setError(null);
        },
        (failure: unknown) => live && setError(requestErrorCode(failure)),
      );
    void read();
    const timer = setInterval(() => void read(), REFRESH_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [app, round, signal]);
  return { rows, error, reload };
}
