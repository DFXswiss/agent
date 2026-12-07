// Loads "My subscriptions" (`loadSubscriptions`) when shown and every `REFRESH_MS` (the devices read the quotas every
// 15 minutes; a faster refresh shows nothing new), and at once when a `subscription.attention` notification arrives (a
// subscription needs its owner: it shows in "Needs your decision" right away), with the state of the load and a reload.
// Their figures are the hub's (`useSummary`, `core/subscriptions/summary.ts`): read again with every new list – so
// every `REFRESH_MS` too –, when the range of the chart changes, and on its own reload.
import { useCallback, useEffect, useState } from 'react';
import { requestErrorCode } from '../../core/requests/client';
import { selectSubscriptionSignal } from '../../core/store/slices/notifications';
import { loadSubscriptions, type SubscriptionRow } from '../../core/subscriptions/subscriptions';
import { historyRange, loadSummary, type Summary } from '../../core/subscriptions/summary';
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

export interface SummaryState {
  /** The newest summary, null until the first one. */
  readonly summary: Summary | null;
  /** The range of the chart its course was read for (null: read without a course). */
  readonly range: string | null;
  readonly error: string | null;
  readonly reload: () => void;
}

/** The hub's figures of `rows` (null: nothing is read before the list is there), with the course of the range `rangeId`
 *  of the chart (null: none, the home page's "Needs a decision"). An answer that arrives after the rows, the range or the view changed is
 *  dropped. */
export function useSummary(rows: readonly SubscriptionRow[] | null, rangeId: string | null): SummaryState {
  const { app } = useAppEnv();
  const [found, setFound] = useState<{ readonly summary: Summary; readonly range: string | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [round, setRound] = useState(0);
  const reload = useCallback(() => {
    setError(null);
    setRound((value) => value + 1);
  }, []);
  useEffect(() => {
    if (rows === null) return;
    let live = true;
    const range = rangeId === null ? null : historyRange(rangeId);
    loadSummary(app.tasks, rows, range, app.tasks.now()).then(
      (summary) => {
        if (!live) return;
        setFound({ summary, range: rangeId });
        setError(null);
      },
      (failure: unknown) => live && setError(requestErrorCode(failure)),
    );
    return () => {
      live = false;
    };
  }, [app, rows, rangeId, round]);
  return { summary: found?.summary ?? null, range: found?.range ?? null, error, reload };
}
