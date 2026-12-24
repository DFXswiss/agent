// The hub's open tasks per responsible person for the grouping by person of the task dashboard (06-web.md section
// 5.1a, `core/tasks/people.ts`): read over the same organizations and workgroups as the counters (`useTaskCounts`), and
// read again whenever they are - a row that appears or changes, an attention record that changes, a reconnect - so the
// figures never stay stale (owner rule 2026-12-10). Nothing is read while the dashboard is not grouped by person.
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  type Counting,
  COUNTING_RETRY_MS,
  countingOfError,
  countsPending,
  selectCountsSignature,
} from '../../../core/tasks/counts';
import { awaitedOpeners, loadPeopleCounts, type PeopleCounts, pullOpeners } from '../../../core/tasks/people';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { StoreState } from '../../../core/store/store';
import { useLiveReload } from '../../hooks/useLiveReload';
import { usePageShown } from '../../hooks/usePageShown';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

export interface LoadedPeople {
  /** The hub's figures, null until read, while pending, while not asked for, after a failure and while the hub is
   *  counting them (`counting`). */
  readonly people: PeopleCounts | null;
  readonly failed: boolean;
  /** The hub is counting them (KEPT-COUNTS): no figure, read again after `COUNTING_RETRY_MS`. */
  readonly counting?: Counting;
}

const NONE: LoadedPeople = { people: null, failed: false };

const selectAttentionChanges = (state: StoreState): number => state.attention.changes;

/**
 * By person (`enabled`): reads the `task.meta` of the rows whose opener waits for a title event the hub names after
 * every title page was read (`awaitedOpeners`, `pullOpeners`) - when such a row appears and again after a reconnect of
 * the live channel, so an opener that can be known is never left "Loading …". The pull follows only the set of awaited
 * tasks and the reconnect round: a new array of the same rows (a re-render, the clock, an attention record) pulls
 * nothing again, and a row that stays awaited is not pulled over and over.
 */
export function useOpenerPulls(rows: readonly TaskRow[], enabled: boolean): void {
  const { app } = useAppEnv();
  const select = useMemo(
    () => (state: StoreState) =>
      enabled
        ? awaitedOpeners(state, rows)
            .map((row) => row.task_id)
            .join(',')
        : '',
    [rows, enabled],
  );
  const awaited = useStore(select, app.store);
  const [round, setRound] = useState(0);
  useLiveReload(app.store, () => setRound((value) => value + 1));
  // the newest rows, read when the pull runs (they are no dependency of it)
  const latest = useRef(rows);
  useEffect(() => {
    latest.current = rows;
  });
  useEffect(() => {
    if (awaited !== '') void pullOpeners(app.tasks, latest.current);
  }, [app, awaited, round]);
}

/**
 * The open tasks per responsible person of `orgs` for the list key `filter` (`picked`: the chosen workgroups, `wgs`:
 * the listed ones, `excluded`: the organizations left out - as `useTaskCounts` takes them); `enabled` false reads
 * nothing.
 */
export function usePeopleCounts(
  enabled: boolean,
  orgs: readonly string[],
  filter: string | null,
  picked: readonly string[],
  wgs: readonly string[],
  excluded: readonly string[],
): LoadedPeople {
  const { app } = useAppEnv();
  const key = orgs.join(',');
  const excludedKey = excluded.join(',');
  const pickedKey = picked.join(',');
  const wgsKey = wgs.join(',');
  const select = useMemo(() => selectCountsSignature(enabled ? wgsKey : ''), [enabled, wgsKey]);
  const signature = useStore(select, app.store);
  const attention = useStore(selectAttentionChanges, app.store);
  const [round, setRound] = useState(0);
  const [loaded, setLoaded] = useState<LoadedPeople>(NONE);
  useLiveReload(app.store, () => setRound((value) => value + 1));
  // a hidden tab reads nothing - no retry while the hub counts either; shown again, it reads once at once
  // (`core/net/visibility.ts`, as `useTaskCounts`)
  const shown = usePageShown();
  const pending = !enabled || key === '' || countsPending(orgs, excluded, picked);
  useEffect(() => {
    if (pending || !shown) return;
    let current = true;
    const chosen = pickedKey === '' ? [] : pickedKey.split(',');
    const left = excludedKey === '' ? [] : excludedKey.split(',');
    let retry: ReturnType<typeof setTimeout> | undefined;
    loadPeopleCounts(app.tasks, key.split(','), filter, chosen, left).then(
      (people) => {
        if (current) setLoaded({ people, failed: false });
      },
      // a failed read shows its failure, never the figures of an earlier read as if they were current
      (error: unknown) => {
        if (!current) return;
        const counting = countingOfError(error);
        if (counting === null) {
          setLoaded({ people: null, failed: true });
          return;
        }
        // the hub is counting them (KEPT-COUNTS): no figure, asked again shortly (as `useTaskCounts`)
        setLoaded({ people: null, failed: false, counting });
        retry = setTimeout(() => setRound((value) => value + 1), COUNTING_RETRY_MS);
      },
    );
    return () => {
      current = false;
      if (retry !== undefined) clearTimeout(retry);
    };
  }, [app, pending, shown, key, excludedKey, pickedKey, filter, signature, attention, round]);
  return pending ? NONE : loaded;
}
