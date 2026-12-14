// Loads "My subscriptions" (`loadSubscriptions`) when shown and every `REFRESH_MS` (the devices read the quotas every
// 15 minutes; a faster refresh shows nothing new), and at once when a `subscription.attention` notification arrives (a
// subscription needs its owner: it shows in "Needs your decision" right away), with the state of the load and a reload.
// The first load shows what the list names as soon as it is there (`listedRows`, owner rule 2026-12-12: "Ich möchte
// alles auf Agent immer innerhalb von 100 Millisekunden geladen haben."), then the opened rows of the same load (a page
// may hold the opening until its figures are there, `hold`); a later load keeps the rows shown until its own are
// opened. Their figures are the hub's (`useSummary`,
// `core/subscriptions/summary.ts`): read side by side with the list - they need its rows only for the names of the
// holder of the role `operator` (`summaryTarget`) -, every `REFRESH_MS` too, at once with a `subscription.attention`
// notification, when the range of the chart changes, and on its own reload.
import { useCallback, useEffect, useState } from 'react';
import { requestErrorCode } from '../../core/requests/client';
import { selectSubscriptionSignal } from '../../core/store/slices/notifications';
import {
  listedRows,
  listSubscriptions,
  opening,
  openSubscriptions,
  operatorOrgs,
  type SubscriptionList,
  type SubscriptionRow,
} from '../../core/subscriptions/subscriptions';
import { historyRange, loadSummary, type Summary, type VariantName } from '../../core/subscriptions/summary';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';

export const REFRESH_MS = 60_000;

export interface SubscriptionsState {
  /** Null until the list is there; the rows the list names (`opening`) until the records of the first load are
   *  opened. */
  readonly rows: readonly SubscriptionRow[] | null;
  readonly error: string | null;
  readonly reload: () => void;
}

/** `hold`: the records of a list are opened only once it is false - a page whose figures come first (`useSummary`)
 *  holds them until the figures are there, so the hub answers the figures first; the list itself is read at once. */
export function useSubscriptions(hold = false): SubscriptionsState {
  const { app } = useAppEnv();
  const [rows, setRows] = useState<readonly SubscriptionRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [round, setRound] = useState(0);
  // the newest list read (a new object with every read): its records are opened while `hold` is off
  const [list, setList] = useState<SubscriptionList | null>(null);
  const reload = useCallback(() => setRound((value) => value + 1), []);
  const signal = useStore(selectSubscriptionSignal, app.store);
  useEffect(() => {
    let live = true;
    const read = () =>
      listSubscriptions(app.tasks).then(
        (found) => {
          if (!live) return;
          // only rows not yet shown are replaced by the list's: opened rows stay until this load opened its own
          setRows((shown) => (shown === null ? listedRows(found) : shown));
          setList(found);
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
  useEffect(() => {
    if (list === null || hold) return;
    let live = true;
    openSubscriptions(app.tasks, list).then(
      (found) => {
        if (!live) return;
        setRows(found);
        setError(null);
      },
      (failure: unknown) => live && setError(requestErrorCode(failure)),
    );
    return () => {
      live = false;
    };
  }, [app, list, hold]);
  return { rows, error, reload };
}

/** Whether the figures are read with the keys of the names (`summaryTarget`): only for the holder of the role
 *  `operator` with a granted organization, whose figures wait for the opened records. */
export function useNamedSummary(): boolean {
  const { app } = useAppEnv();
  return useStore(() => operatorOrgs(app.tasks).length > 0, app.store);
}

export interface SummaryState {
  /** The newest summary, null until the first one. */
  readonly summary: Summary | null;
  /** The range of the chart its course was read for (null: read without a course). */
  readonly range: string | null;
  readonly error: string | null;
  readonly reload: () => void;
}

/** A read of one variant over the page's last summary: the new answer's variants, the other one kept. */
const merged = (known: Summary, next: Summary): Summary => ({
  at: next.at,
  general: next.general ?? known.general,
  fable: next.fable ?? known.fable,
});

/** The hub's figures of the user's subscriptions, with the course of the range `rangeId` of the chart (null: none, the
 *  home page's "Needs a decision"). Read at once, side by side with the list: only the holder of the role `operator`
 *  with a granted organization sends the keys of the names (`summaryTarget`), so only then the figures wait for the
 *  opened `rows` (null or still `opening`: nothing is read yet) and are read again with every new list. An answer that
 *  arrives after the rows, the range or the view changed is dropped. */
export function useSummary(
  rows: readonly SubscriptionRow[] | null,
  rangeId: string | null,
  only: VariantName | null = null,
): SummaryState {
  const { app } = useAppEnv();
  const [found, setFound] = useState<{ readonly summary: Summary; readonly range: string | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [round, setRound] = useState(0);
  const reload = useCallback(() => {
    setError(null);
    setRound((value) => value + 1);
  }, []);
  const named = useNamedSummary();
  // the rows the figures are read with: the operator's opened ones (their names), else none
  const basis = named ? (rows === null || rows.some(opening) ? undefined : rows) : null;
  // without names the figures follow their own clock and the notifications; with names every new list reads them
  const signal = useStore(selectSubscriptionSignal, app.store);
  const trigger = basis === null ? signal : null;
  useEffect(() => {
    if (basis === undefined) return;
    let live = true;
    const range = rangeId === null ? null : historyRange(rangeId);
    // a read of one variant (SUB-VARIANT) keeps the other one of this page's last read of the same range, so the
    // switch shows it at once and reads it again when it changes; another range starts afresh
    const keep = (summary: Summary) =>
      setFound((known) => ({
        range: rangeId,
        summary: only === null || known === null || known.range !== rangeId ? summary : merged(known.summary, summary),
      }));
    const read = () =>
      loadSummary(app.tasks, basis ?? [], range, app.tasks.now(), only).then(
        (summary) => {
          if (!live) return;
          keep(summary);
          setError(null);
          // the other variant behind the shown one, with every read: the switch has both without waiting, neither
          // older than the last read; its failure is no error of the shown figures (the switch reads it again)
          if (only === null) return;
          loadSummary(app.tasks, basis ?? [], range, app.tasks.now(), only === 'fable' ? 'general' : 'fable').then(
            (second) => live && keep(second),
            () => undefined,
          );
        },
        (failure: unknown) => live && setError(requestErrorCode(failure)),
      );
    void read();
    const timer = basis === null ? setInterval(() => void read(), REFRESH_MS) : null;
    return () => {
      live = false;
      if (timer !== null) clearInterval(timer);
    };
  }, [app, basis, rangeId, round, trigger, only]);
  return { summary: found?.summary ?? null, range: found?.range ?? null, error, reload };
}
