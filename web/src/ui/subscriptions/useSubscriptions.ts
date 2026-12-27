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
import { type AddressOutcome, type OpenedRecord, reloadAfter } from '../../core/subscriptions/addresses';
import {
  listedRows,
  listSubscriptions,
  opening,
  openSubscriptions,
  operatorOrgs,
  type SubscriptionList,
  type SubscriptionRow,
  syncOwnAddresses,
} from '../../core/subscriptions/subscriptions';
import {
  courseIncomplete,
  historyRange,
  loadSummary,
  type Summary,
  type VariantName,
} from '../../core/subscriptions/summary';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';

export const REFRESH_MS = 60_000;

export interface SubscriptionsState {
  /** Null until the list is there; the rows the list names (`opening`) until the records of the first load are
   *  opened. */
  readonly rows: readonly SubscriptionRow[] | null;
  readonly error: string | null;
  readonly reload: () => void;
  /** What became of the members' addresses the newest load wrote (`syncOwnAddresses`), shown with `AddressOutcomes`. */
  readonly addresses: readonly AddressOutcome[];
}

/** `hold`: the records of a list are opened only once it is false - a page whose figures come first (`useSummary`)
 *  holds them until the figures are there, so the hub answers the figures first; the list itself is read at once.
 *  `wanted` false: nothing is read at all (the overview `/subscriptions`, whose figures need no row). */
export function useSubscriptions(hold = false, wanted = true): SubscriptionsState {
  const { app } = useAppEnv();
  const [rows, setRows] = useState<readonly SubscriptionRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [addresses, setAddresses] = useState<readonly AddressOutcome[]>([]);
  const [round, setRound] = useState(0);
  // the newest list read (a new object with every read): its records are opened while `hold` is off
  const [list, setList] = useState<SubscriptionList | null>(null);
  const reload = useCallback(() => setRound((value) => value + 1), []);
  const signal = useStore(selectSubscriptionSignal, app.store);
  useEffect(() => {
    if (!wanted) return;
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
  }, [app, round, signal, wanted]);
  useEffect(() => {
    if (list === null || hold) return;
    let live = true;
    // the version in the verified header and the signature of every record this load opened whose body passes its
    // contract: the record its address writes name
    const versions = new Map<string, OpenedRecord>();
    openSubscriptions(app.tasks, list, versions).then(
      (found) => {
        if (!live) return;
        // the addresses of the opened records for the members who may only use them (`syncOwnAddresses`, ADR-1892
        // section 6c): written in the background, only while this load is still the newest of the page; a write the
        // hub refused as stale (a login stored a newer version meanwhile) loads the page again, every other record that
        // was not stored is shown with why and its step (`AddressOutcomes`)
        void syncOwnAddresses(app.tasks, list, found, versions, () => live).then(
          (outcomes) => {
            if (!live) return;
            setAddresses(outcomes);
            if (reloadAfter(outcomes)) reload();
          },
          () => undefined,
        );
        setRows(found);
        setError(null);
      },
      (failure: unknown) => live && setError(requestErrorCode(failure)),
    );
    return () => {
      live = false;
    };
  }, [app, list, hold, reload]);
  return { rows, error, reload, addresses };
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
  /** The newest answered read failed, or the read of the list these figures wait for (`listError`), so `summary` is an
   *  earlier one or null: true until a read of the figures succeeds, also while "Reload" (which takes the `error` away
   *  at once) or the figures after a list that is there again wait for their answer. */
  readonly failed: boolean;
  readonly reload: () => void;
}

/** The other variant of one read cycle added to its shown one (SUB-VARIANT): both from the same cycle, never older;
 *  the subscriptions that ask their owner (`asking`, the same in both variants) are the shown read's. The holds by
 *  urgency belong to no variant either (ADR-1148): those of the shown read, else those of the other one. */
const merged = (shown: Summary, other: Summary): Summary => ({
  at: shown.at,
  asking: shown.asking,
  requests: shown.requests,
  general: shown.general ?? other.general,
  fable: shown.fable ?? other.fable,
  urgencyHolds: shown.urgencyHolds ?? other.urgencyHolds,
  coursePage: shown.coursePage,
});

/** The hub's figures of the user's subscriptions, with the course of the range `rangeId` of the chart (null: none, the
 *  home page's "Needs a decision"). Read at once, side by side with the list: only the holder of the role `operator`
 *  with a granted organization sends the keys of the names (`summaryTarget`), so only then the figures wait for the
 *  opened `rows` (null or still `opening`: nothing is read yet) and are read again with every new list. An answer that
 *  arrives after the rows, the range or the view changed is dropped. `addressed` false: a page that names no
 *  subscription, so no address is opened for it (`loadSummary`). `listError`: why the newest read of the list failed;
 *  the figures that wait for its rows have failed with it (`failed`). */
export function useSummary(
  rows: readonly SubscriptionRow[] | null,
  rangeId: string | null,
  only: VariantName | null = null,
  addressed = true,
  listError: string | null = null,
): SummaryState {
  const { app } = useAppEnv();
  // `cycle`: the read whose answers `summary` holds (the shown variant, then the other one of the same read)
  const [found, setFound] = useState<{
    readonly summary: Summary;
    readonly range: string | null;
    readonly cycle: object;
  } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [round, setRound] = useState(0);
  const reload = useCallback(() => {
    setError(null);
    setRound((value) => value + 1);
  }, []);
  const named = useNamedSummary();
  // the rows the figures are read with: the operator's opened ones (their names), else none
  const basis = named ? (rows === null || rows.some(opening) ? undefined : rows) : null;
  // no read of the figures starts after a failed list, so none would ever say that they failed; kept until a read of
  // them succeeds, also once the list is there again
  const blocked = named && listError !== null;
  useEffect(() => {
    if (blocked) setFailed(true);
  }, [blocked]);
  // without names the figures follow their own clock and the notifications; with names every new list reads them
  const signal = useStore(selectSubscriptionSignal, app.store);
  const trigger = basis === null ? signal : null;
  useEffect(() => {
    if (basis === undefined) return;
    let live = true;
    const range = rangeId === null ? null : historyRange(rangeId);
    // every read (SUB-VARIANT) is one cycle: the shown variant alone first, then the other one of the same cycle added
    // behind it, so the switch shows it at once and both are of one read; a failed or late other read leaves it out
    // (the switch then reads it), never an answer of an earlier cycle
    const read = () => {
      const cycle = {};
      // the pages of the course one after the other (SUB-COURSE-PAGED): each shown at once and named incomplete
      // (`courseIncomplete`) until the last one is there - unless a complete course of the same range is shown, which
      // stays until the new one is complete
      const onPage = (partial: Summary) => {
        if (!live) return;
        setFound((known) =>
          known !== null && known.range === rangeId && !courseIncomplete(known.summary)
            ? known
            : { summary: partial, range: rangeId, cycle },
        );
        setError(null);
        setFailed(false);
      };
      return loadSummary(app.tasks, basis ?? [], range, app.tasks.now(), only, onPage, () => live, addressed).then(
        (summary) => {
          if (!live) return;
          setFound({ summary, range: rangeId, cycle });
          setError(null);
          setFailed(false);
          if (only === null) return;
          const rest = only === 'fable' ? 'general' : 'fable';
          loadSummary(app.tasks, basis ?? [], range, app.tasks.now(), rest, undefined, () => live, addressed).then(
            (other) =>
              live &&
              setFound((known) =>
                known !== null && known.cycle === cycle ? { ...known, summary: merged(known.summary, other) } : known,
              ),
            () => undefined,
          );
        },
        (failure: unknown) => {
          if (!live) return;
          setError(requestErrorCode(failure));
          setFailed(true);
        },
      );
    };
    void read();
    const timer = basis === null ? setInterval(() => void read(), REFRESH_MS) : null;
    return () => {
      live = false;
      if (timer !== null) clearInterval(timer);
    };
  }, [app, basis, rangeId, round, trigger, only, addressed]);
  return { summary: found?.summary ?? null, range: found?.range ?? null, error, failed: failed || blocked, reload };
}
