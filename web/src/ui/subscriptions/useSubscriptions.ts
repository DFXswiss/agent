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
  figuresLate,
  listSubscriptions,
  keptNeeds,
  openSubscriptions,
  ownNeeds,
  type SubscriptionList,
  type SubscriptionRow,
  syncOwnAddresses,
  withNeeds,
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
import { useRead } from './useRead';

export const REFRESH_MS = 60_000;

export interface SubscriptionsState {
  /** Null until the list is there; the rows the list names (`opening`) until the records of the first load are
   *  opened. */
  readonly rows: readonly SubscriptionRow[] | null;
  /** An older hub answered the newest list, whose figures may come late (`figuresLate`): the rows stand without them. */
  readonly late: boolean;
  readonly error: string | null;
  readonly reload: () => void;
  /** What became of the members' addresses the newest load wrote (`syncOwnAddresses`), shown with `AddressOutcomes`. */
  readonly addresses: readonly AddressOutcome[];
}

/** The newest list with the rows shown: its own once its records are opened, until then those of before. */
interface LoadedList {
  readonly list: SubscriptionList;
  readonly rows: readonly SubscriptionRow[];
}

/** `holds`: the records of a list are opened only once it is false - a page whose figures come first (`useSummary`)
 *  holds them until the figures are there, so the hub answers the figures first; the list itself is read at once. The
 *  list of an older hub, whose figures may take up to a minute (`figuresLate`), is never held.
 *  A late answer never replaces a newer one (`useRead`). */
export function useSubscriptions(holds = false): SubscriptionsState {
  const { app } = useAppEnv();
  // the newest list read (a new object with every read) and the rows shown
  const { read: held, at, begin } = useRead<LoadedList>(true);
  const [addresses, setAddresses] = useState<readonly AddressOutcome[]>([]);
  const [round, setRound] = useState(0);
  const reload = useCallback(() => setRound((value) => value + 1), []);
  const signal = useStore(selectSubscriptionSignal, app.store);
  useEffect(() => {
    let live = true;
    const read = () => {
      const run = begin();
      return listSubscriptions(app.tasks).then(
        (list) => {
          // only rows not yet shown are replaced by the list's: opened rows stay until this load opened its own, and so
          // does a failure
          if (live) run.offer((shown) => ({ list, rows: shown?.rows ?? listedRows(list) }));
        },
        (failure: unknown) => live && run.refuse(requestErrorCode(failure)),
      );
    };
    void read();
    const timer = setInterval(() => void read(), REFRESH_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [app, round, signal, begin]);
  // the records of the newest list are opened while `hold` is off, as a part of the read that brought it
  const list = held.value?.list ?? null;
  const { valued } = held;
  const late = list !== null && figuresLate(list);
  const hold = holds && !late;
  useEffect(() => {
    if (list === null || hold) return;
    let live = true;
    const run = at(valued);
    // the version in the verified header and the signature of every record this load opened whose body passes its
    // contract: the record its address writes name
    const versions = new Map<string, OpenedRecord>();
    // what an older hub names in its figures alone is asked for beside the records and added once both are there
    const needs = ownNeeds(app.tasks, list, () => live);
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
        run.answer((shown) => ({ list, rows: keptNeeds(found, shown?.rows ?? []) }));
        void needs.then((known) => {
          if (!live || known.size === 0) return;
          run.amend((shown) => (shown.list === list ? { list, rows: withNeeds(shown.rows, known) } : shown));
        });
      },
      (failure: unknown) => live && run.refuse(requestErrorCode(failure)),
    );
    return () => {
      live = false;
    };
  }, [app, list, valued, hold, reload, at]);
  return { rows: held.value?.rows ?? null, late, error: held.error, reload, addresses };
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

/** The summary shown, the range its course was read for and the read whose answers it holds (`cycle`: the shown variant,
 *  then the other one of the same read). */
interface Figures {
  readonly summary: Summary;
  readonly range: string | null;
  readonly cycle: number;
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
 *  the view changed, or after that of a later read (`useRead`), is dropped. */
export function useSummary(rangeId: string | null, only: VariantName | null = null): SummaryState {
  const { app } = useAppEnv();
  const { read: held, begin, quiet } = useRead<Figures>(true);
  const [round, setRound] = useState(0);
  const reload = useCallback(() => {
    quiet();
    setRound((value) => value + 1);
  }, [quiet]);
  // the figures follow their own clock and the notifications
  const signal = useStore(selectSubscriptionSignal, app.store);
  useEffect(() => {
    let live = true;
    const range = rangeId === null ? null : historyRange(rangeId);
    // every read (SUB-VARIANT) is one cycle: the shown variant alone first, then the other one of the same cycle added
    // behind it, so the switch shows it at once and both are of one read; a failed or late other read leaves it out
    // (the switch then reads it), never an answer of an earlier cycle
    const read = () => {
      const run = begin();
      const cycle = run.generation;
      // the pages of the course one after the other (SUB-COURSE-PAGED): each shown at once and named incomplete
      // (`courseIncomplete`) until the last one is there - unless a complete course of the same range is shown, which
      // stays until the new one is complete, and with it a failure known (`answered`); `loadSummary` calls it only while
      // this read is live
      const onPage = (partial: Summary) => {
        run.answer((known) =>
          known !== null && known.range === rangeId && !courseIncomplete(known.summary)
            ? known
            : { summary: partial, range: rangeId, cycle },
        );
      };
      return loadSummary(app.tasks, range, app.tasks.now(), only, onPage, () => live).then(
        (summary) => {
          if (!live) return;
          run.answer(() => ({ summary, range: rangeId, cycle }));
          if (only === null) return;
          const rest = only === 'fable' ? 'general' : 'fable';
          loadSummary(app.tasks, range, app.tasks.now(), rest, undefined, () => live).then(
            (other) =>
              live &&
              run.amend((known) =>
                known.cycle === cycle ? { ...known, summary: merged(known.summary, other) } : known,
              ),
            () => undefined,
          );
        },
        (failure: unknown) => live && run.refuse(requestErrorCode(failure)),
      );
    };
    void read();
    const timer = setInterval(() => void read(), REFRESH_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [app, rangeId, round, signal, only, begin]);
  const { value, error } = held;
  return {
    summary: value?.summary ?? null,
    range: value?.range ?? null,
    error,
    failed: held.failed,
    reload,
  };
}
