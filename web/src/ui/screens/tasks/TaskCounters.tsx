// The counters of the task dashboard (ADR-108 section 1): the open tasks in the start page's tiles (the situations,
// HOT-53), and per status and per urgency the number of tasks of the shown
// organizations under the hub filters of the list (`core/tasks/counts.ts`; over several shown organizations counted by
// the hub, HOME-TOTALS). A click on a counter sets that filter, a
// click on the chosen one clears it. They load again when a filter changes, when a row of the shown workgroups appears
// or changes its state, status, urgency or person (a live row frame), when an attention record changes (a task's
// situation),
// and after a reconnect (KOR-11). A failed read shows the failure, never the figures of an earlier read.
import { useEffect, useMemo, useState } from 'react';
import { formatNumber } from '../../../core/i18n';
import {
  type Counting,
  COUNTING_RETRY_MS,
  countingOfError,
  countsPending,
  countsTarget,
  loadCounts,
  NO_COUNTS,
  selectCountsSignature,
  type TaskCounts,
} from '../../../core/tasks/counts';
import { OVERVIEWS } from '../../../core/tasks/filters';
import { STATUSES, URGENCIES } from '../../../core/tasks/tickets';
import { OVERVIEW_LIMIT, type OverviewProps } from '../../calm/Overview';
import { useLiveReload } from '../../hooks/useLiveReload';
import { usePageShown } from '../../hooks/usePageShown';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import type { StoreState } from '../../../core/store/store';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/tickets';

/** The counters as read from the hub: null until the first answer, after a failed read (`failed`) and while the hub is
 *  counting them (`counting`, KEPT-COUNTS: no figure, read again after `COUNTING_RETRY_MS`). */
export interface Loaded {
  readonly counts: TaskCounts | null;
  readonly failed: boolean;
  readonly counting?: Counting;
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
 * but the ones not listed (`excluded`), of none zero; null until the first answer, also of another organization, filter
 * or workgroup than the one before (a read again of the same keeps its figures), and pending without a request while
 * one address cannot carry the list (`countsPending`).
 */
export function useTaskCounts(
  orgs: readonly string[],
  filter: string | null,
  picked: readonly PickedWorkgroup[],
  wgs: readonly string[],
  excluded: readonly string[] = [],
  /** A text whose change reads the counters again (a caller's own reason, e.g. a change of the organization's log). */
  refresh = '',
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
  // what is asked of the hub: the organization or the several of them, the filter and the workgroups
  const asked = useMemo(() => {
    const list = (joined: string) => (joined === '' ? [] : joined.split(','));
    return key === '' ? '' : countsTarget(list(key), filter, list(pickedKey), list(excludedKey));
  }, [key, filter, pickedKey, excludedKey]);
  const [found, setFound] = useState<{ readonly asked: string; readonly loaded: Loaded }>({ asked, loaded: PENDING });
  useLiveReload(app.store, () => setRound((value) => value + 1));
  // a hidden tab reads nothing; shown again, it reads at once (`core/net/visibility.ts`)
  const shown = usePageShown();
  useEffect(() => {
    if (!shown) return;
    let current = true;
    const orgs = key === '' ? [] : key.split(',');
    const left = excludedKey === '' ? [] : excludedKey.split(',');
    const chosen = pickedKey === '' ? [] : pickedKey.split(',');
    // too long a list for one address: no request (`countsPending`)
    if (countsPending(orgs, left, chosen)) return;
    const load = orgs.length === 0 ? Promise.resolve(NO_COUNTS) : loadCounts(app.tasks, orgs, filter, chosen, left);
    let retry: ReturnType<typeof setTimeout> | undefined;
    const setLoaded = (loaded: Loaded) => setFound({ asked, loaded });
    load.then(
      (counts) => {
        if (current) setLoaded({ counts, failed: false });
      },
      // a failed read shows its failure, never the figures of an earlier read as if they were current
      (error: unknown) => {
        if (!current) return;
        const counting = countingOfError(error);
        if (counting === null) {
          setLoaded({ counts: null, failed: true });
          return;
        }
        // the hub is counting them (KEPT-COUNTS): no figure and no failure, asked again shortly, as nothing else may
        // read them again meanwhile
        setLoaded({ counts: null, failed: false, counting });
        retry = setTimeout(() => setRound((value) => value + 1), COUNTING_RETRY_MS);
      },
    );
    return () => {
      current = false;
      if (retry !== undefined) clearTimeout(retry);
    };
  }, [app, key, excludedKey, pickedKey, filter, asked, signature, attention, round, refresh, shown]);
  // the answer to another question (the organization left, another filter) is never shown for this one
  return found.asked !== asked ||
    countsPending(
      orgs,
      excluded,
      picked.map((item) => item.wg),
    )
    ? PENDING
    : found.loaded;
}

/**
 * The way from a landing page to its full list `allTo` (ADR-796 C3), as the calm overview takes it: "Show all {n}"
 * with the hub's total once the counters are read and there are more tasks than the landing page shows, else the
 * plain link `label` – while the counters are not read or their read failed (never a number of the client's own, rule
 * E-58), and for a list that fits the landing page: the full list holds the search, the filters and the views, so the
 * way to it is always there.
 */
export function showAll(
  loaded: Loaded,
  allTo: string,
  label: string,
): Pick<OverviewProps, 'total' | 'allTo' | 'remainder'> {
  return loaded.counts !== null && loaded.counts.total > OVERVIEW_LIMIT
    ? { total: loaded.counts.total, allTo }
    : { remainder: { label, to: allTo } };
}

/** Says that the counters of a landing page's summary could not be read (its figures show a dash then); a page with two
 *  such summaries names each by its own `testId`. */
export function CountsFailed({
  loaded,
  testId = 'tasks.summary.error',
  className = '',
}: {
  readonly loaded: Loaded;
  readonly testId?: string;
  readonly className?: string;
}) {
  const { t } = useI18n();
  if (!loaded.failed) return null;
  return (
    <p role="alert" className={`text-sm text-red-800 ${className}`.trim()} data-testid={testId}>
      {t('tasks.dashboard.counts-failed')}
    </p>
  );
}

/**
 * Says that the hub is counting the tasks (KEPT-COUNTS: it answers `counting` and no figure) – the one note of every
 * place whose figures wait for it: the counters, the summary of a workgroup's tasks, Home's cards and the
 * organization's tiles. Their figures show no number meanwhile (a dash, or none in a card's head), never an earlier one,
 * and no failure (owner: no figure "as long as the page says so and no old figure is shown as current"). Calm (rule
 * E-70): it stays while the hub answers `counting` again on each retry, so it neither flickers nor moves the page, and
 * gives way to the figures once they come; nothing while the read failed, which `CountsFailed` says.
 */
export function CountingNote({
  loaded,
  testId,
  className = '',
}: {
  readonly loaded: Loaded;
  readonly testId: string;
  readonly className?: string;
}) {
  const { t } = useI18n();
  if (loaded.counting === undefined || loaded.failed) return null;
  return (
    <p role="status" className={`text-sm text-gray-700 ${className}`.trim()} data-testid={testId}>
      {t('tasks.dashboard.counting')}
    </p>
  );
}

const BUTTON =
  'flex min-h-11 min-w-11 items-center gap-2 rounded border px-4 text-sm aria-pressed:border-blue-700 ' +
  'aria-pressed:bg-blue-50 aria-pressed:font-semibold border-gray-300';

export interface TaskCountersProps {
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
  return (
    <section className="flex flex-col gap-2" aria-busy={counts === null && !failed} data-testid="dashboard.counts">
      <p className="text-sm text-gray-700" data-testid="dashboard.counts.total" data-count={counts?.total ?? ''}>
        {t('tasks.dashboard.total', { count: count(counts?.total) })}
      </p>
      {/* the start page's tiles of the open tasks first (the situations, HOT-53) */}
      {group('overview', OVERVIEWS, overview, counts?.byOverview, onOverview, overviewEnabled)}
      {group('status', STATUSES, status, counts?.byStatus, onStatus)}
      {group('urgency', URGENCIES, urgency, counts?.byUrgency, onUrgency)}
      <CountingNote loaded={loaded} testId="dashboard.counts.counting" />
      {failed && (
        <p role="alert" className="text-sm text-red-800" data-testid="dashboard.counts.error">
          {t('tasks.dashboard.counts-failed')}
        </p>
      )}
    </section>
  );
}
