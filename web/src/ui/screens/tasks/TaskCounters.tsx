// The counters of the task dashboard (ADR-108 section 1): the open tasks in the start page's tiles (the situations,
// HOT-53), and per status and per urgency the number of tasks of the shown
// organizations under the hub filters of the list (`core/tasks/counts.ts`; over several shown organizations counted by
// the hub, HOME-TOTALS). A click on a counter sets that filter, a
// click on the chosen one clears it. They load again when a filter changes, when a row of the shown workgroups appears
// or changes its state, status, urgency or person (a live row frame), when an attention record changes (a task's situation),
// and after a reconnect (KOR-11). A failed read shows the failure, never the figures of an earlier read.
import { useEffect, useMemo, useState } from 'react';
import { formatNumber } from '../../../core/i18n';
import {
  countsPending,
  loadCounts,
  NO_COUNTS,
  selectCountsSignature,
  type TaskCounts,
} from '../../../core/tasks/counts';
import { OVERVIEWS } from '../../../core/tasks/filters';
import { STATUSES, URGENCIES } from '../../../core/tasks/tickets';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import type { StoreState } from '../../../core/store/store';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/tickets';

interface Loaded {
  readonly counts: TaskCounts | null;
  readonly failed: boolean;
}

/** A chosen workgroup of an organization. */
export interface PickedWorkgroup {
  readonly org: string;
  readonly wg: string;
}

const PENDING: Loaded = { counts: null, failed: false };

/** How often the attention records changed (a page, a live `attention` frame): the counters follow it. */
const selectAttentionChanges = (state: StoreState): number => state.attention.changes;

/**
 * The counters of the shown `orgs` for the list key `filter`, as the hub counts them (`loadCounts`): of the chosen
 * workgroups when `picked` names some, else of one org its own, of several the hub's count over every org of the user
 * but the ones not listed (`excluded`), of none zero; null until the first answer, and pending without a request while
 * one address cannot carry the list (`countsPending`).
 */
export function useTaskCounts(
  orgs: readonly string[],
  filter: string | null,
  picked: readonly PickedWorkgroup[],
  wgs: readonly string[],
  excluded: readonly string[] = [],
): Loaded {
  const { app } = useAppEnv();
  const key = orgs.join(',');
  const excludedKey = excluded.join(',');
  const pickedKey = picked.map((item) => item.wg).join(',');
  const wgsKey = wgs.join(',');
  const select = useMemo(() => selectCountsSignature(wgsKey), [wgsKey]);
  const signature = useStore(select, app.store);
  // a change of a task's situation that only its attention record carries (a question answered, a merge ready, a
  // pause) moves it between the counters too: read them again then (owner rule 2026-12-10: nothing stays stale)
  const attention = useStore(selectAttentionChanges, app.store);
  const [round, setRound] = useState(0);
  const [loaded, setLoaded] = useState<Loaded>({ counts: null, failed: false });
  useLiveReload(app.store, () => setRound((value) => value + 1));
  useEffect(() => {
    let current = true;
    const orgs = key === '' ? [] : key.split(',');
    const left = excludedKey === '' ? [] : excludedKey.split(',');
    const chosen = pickedKey === '' ? [] : pickedKey.split(',');
    // too long a list for one address: no request (`countsPending`)
    if (countsPending(orgs, left, chosen)) return;
    const load = orgs.length === 0 ? Promise.resolve(NO_COUNTS) : loadCounts(app.tasks, orgs, filter, chosen, left);
    load.then(
      (counts) => {
        if (current) setLoaded({ counts, failed: false });
      },
      // a failed read shows its failure, never the figures of an earlier read as if they were current
      () => {
        if (current) setLoaded({ counts: null, failed: true });
      },
    );
    return () => {
      current = false;
    };
  }, [app, key, excludedKey, pickedKey, filter, signature, attention, round]);
  return countsPending(
    orgs,
    excluded,
    picked.map((item) => item.wg),
  )
    ? PENDING
    : loaded;
}

const BUTTON =
  'flex min-h-11 min-w-11 items-center gap-2 rounded border px-3 text-sm aria-pressed:border-blue-700 ' +
  'aria-pressed:bg-blue-50 aria-pressed:font-semibold border-gray-300';

export interface TaskCountersProps {
  /**
   * Which counters this place shows (default `all`: the total and the three groups). While "My tasks" is on, the
   * dashboard shows the counters per status right below its switch (`status`: that group alone) and the others in the
   * closed card (`others`: the total, the situations and the urgency) - every counter once on the page.
   */
  readonly part?: 'all' | 'status' | 'others';
  readonly loaded: Loaded;
  /** The chosen situation (field `overview`), status and urgency ("" = any). */
  readonly overview: string;
  /**
   * The board shows the situation figures but places its rows in the four overview columns instead of filtering by
   * situation.
   */
  readonly overviewEnabled?: boolean;
  readonly status: string;
  readonly urgency: string;
  readonly onOverview: (overview: string) => void;
  readonly onStatus: (status: string) => void;
  readonly onUrgency: (urgency: string) => void;
}

export function TaskCounters({
  part = 'all',
  loaded,
  overview,
  overviewEnabled = true,
  status,
  urgency,
  onOverview,
  onStatus,
  onUrgency,
}: TaskCountersProps) {
  const { t, locale } = useI18n();
  const { counts, failed } = loaded;
  const count = (value: number | undefined) => (value === undefined ? '–' : formatNumber(value, locale));
  const group = (
    name: 'overview' | 'status' | 'urgency',
    values: readonly string[],
    chosen: string,
    numbers: Readonly<Record<string, number>> | undefined,
    choose: (value: string) => void,
    enabled = true,
  ) => (
    <div
      role="group"
      aria-label={t(`tasks.dashboard.by-${name}`)}
      className="flex flex-wrap gap-2"
      data-testid={`dashboard.counts.${name}`}
    >
      {values.map((value) => (
        <button
          key={value}
          type="button"
          className={BUTTON}
          aria-pressed={chosen === value}
          disabled={!enabled}
          onClick={() => choose(chosen === value ? '' : value)}
          data-testid={`dashboard.count.${name}.${value}`}
          data-count={numbers?.[value] ?? ''}
        >
          <span>{t(`tickets.${name}.${value}`)}</span>
          <span className="font-semibold tabular-nums">{count(numbers?.[value])}</span>
        </button>
      ))}
    </div>
  );
  const others = part !== 'status';
  return (
    <section
      className="flex flex-col gap-2"
      aria-busy={counts === null && !failed}
      data-testid={others ? 'dashboard.counts' : 'dashboard.counts.own'}
    >
      {others && (
        <p className="text-sm text-gray-700" data-testid="dashboard.counts.total" data-count={counts?.total ?? ''}>
          {t('tasks.dashboard.total', { count: count(counts?.total) })}
        </p>
      )}
      {/* the start page's tiles of the open tasks first (the situations, HOT-53) */}
      {others && group('overview', OVERVIEWS, overview, counts?.byOverview, onOverview, overviewEnabled)}
      {part !== 'others' && group('status', STATUSES, status, counts?.byStatus, onStatus)}
      {others && group('urgency', URGENCIES, urgency, counts?.byUrgency, onUrgency)}
      {/* the failure is said once: by the counters in view (the closed card's part stands beside the status part) */}
      {failed && part !== 'others' && (
        <p role="alert" className="text-sm text-red-800" data-testid="dashboard.counts.error">
          {t('tasks.dashboard.counts-failed')}
        </p>
      )}
    </section>
  );
}
