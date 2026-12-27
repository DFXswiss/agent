// Loads "My subscriptions" (`loadSubscriptions`) when shown and every `REFRESH_MS` (the devices read the quotas every
// 15 minutes; a faster refresh shows nothing new), and at once when a `subscription.attention` notification arrives (a
// subscription needs its owner: it shows in "Needs your decision" right away), with the state of the load and a reload.
// The first load shows what the list names as soon as it is there (`listedRows`, owner rule 2026-12-12: "Ich möchte
// alles auf Agent immer innerhalb von 100 Millisekunden geladen haben."), then the opened rows of the same load (a page
// may hold the opening until its figures are there, `hold`); a later load keeps the rows shown until its own are
// opened. Their figures are the hub's (`useSummary`, `core/subscriptions/summary.ts`): read side by side with the list,
// every `REFRESH_MS` too, at once with a `subscription.attention` notification, when the range of the chart changes, and
// on its own reload.
import { useCallback, useEffect, useState } from 'react';
import { requestErrorCode } from '../../core/requests/client';
import { selectSubscriptionSignal } from '../../core/store/slices/notifications';
import { type AddressOutcome, type OpenedRecord, reloadAfter } from '../../core/subscriptions/addresses';
import {
  listedRows,
  listSubscriptions,
  opening,
  openSubscriptions,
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
 *  holds them until the figures are there, so the hub answers the figures first; the list itself is read at once. */
export function useSubscriptions(hold = false): SubscriptionsState {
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

export interface SummaryState {
  /** The newest summary, null until the first one. */
  readonly summary: Summary | null;
  /** The range of the chart its course was read for (null: read without a course). */
  readonly range: string | null;
  readonly error: string | null;
  /** The newest answered read failed, so `summary` is an earlier one or null: true until a read of the figures
   *  succeeds, also while "Reload" (which takes the `error` away at once) waits for its answer. */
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
 *  home page's "Needs a decision"). Read at once, side by side with the list. An answer that arrives after the range or
 *  the view changed is dropped. `addressed` false: a page that names no subscription, so no address is opened for it
 *  (`loadSummary`). */
export function useSummary(rangeId: string | null, only: VariantName | null = null, addressed = true): SummaryState {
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
  // the figures follow their own clock and the notifications
  const signal = useStore(selectSubscriptionSignal, app.store);
  useEffect(() => {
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
      return loadSummary(app.tasks, range, app.tasks.now(), only, onPage, () => live, addressed).then(
        (summary) => {
          if (!live) return;
          setFound({ summary, range: rangeId, cycle });
          setError(null);
          setFailed(false);
          if (only === null) return;
          const rest = only === 'fable' ? 'general' : 'fable';
          loadSummary(app.tasks, range, app.tasks.now(), rest, undefined, () => live, addressed).then(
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
    const timer = setInterval(() => void read(), REFRESH_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [app, rangeId, round, signal, only, addressed]);
  return { summary: found?.summary ?? null, range: found?.range ?? null, error, failed, reload };
}
