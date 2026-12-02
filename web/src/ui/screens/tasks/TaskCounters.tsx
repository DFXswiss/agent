// The counters of the task dashboard (ADR-108 section 1): the open tasks in the start page's tiles (the situations,
// HOT-53), and per status and per urgency the number of tasks of the shown
// organizations under the hub filters of the list (`core/tasks/counts.ts`). A click on a counter sets that filter, a
// click on the chosen one clears it. They load again when a filter changes, when a row of the shown workgroups appears
// or changes a server-filtered field (a live row frame), after an accepted attention frame changes authoritative
// overview membership, and after a reconnect (KOR-11).
import { useEffect, useMemo, useState } from 'react';
import { formatNumber } from '../../../core/i18n';
import { loadCounts, selectCountsSignature, sumCounts, type TaskCounts } from '../../../core/tasks/counts';
import { OVERVIEWS } from '../../../core/tasks/filters';
import { STATUSES, URGENCIES } from '../../../core/tasks/tickets';
import { KpiToggle, type KpiItem } from '../../design/KpiToggle';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';

interface Loaded {
  readonly counts: TaskCounts | null;
  readonly failed: boolean;
}

/** The summed counters of `orgs` for the list key `filter` (one workgroup: `wg`); null until the first answer. */
export function useTaskCounts(
  orgs: readonly string[],
  filter: string | null,
  wg: string | null,
  wgs: readonly string[],
): Loaded {
  const { app } = useAppEnv();
  const key = orgs.join(',');
  const wgsKey = wgs.join(',');
  const select = useMemo(() => selectCountsSignature(wgsKey), [wgsKey]);
  const signature = useStore(select, app.store);
  const attentionChanges = useStore((store) => store.attention.changes, app.store);
  const [round, setRound] = useState(0);
  const [loaded, setLoaded] = useState<Loaded>({ counts: null, failed: false });
  useLiveReload(app.store, () => setRound((value) => value + 1));
  useEffect(() => {
    let current = true;
    Promise.all((key === '' ? [] : key.split(',')).map((org) => loadCounts(app.tasks, org, filter, wg))).then(
      (all) => {
        if (current) setLoaded({ counts: sumCounts(all), failed: false });
      },
      () => {
        if (current) setLoaded((before) => ({ counts: before.counts, failed: true }));
      },
    );
    return () => {
      current = false;
    };
  }, [app, key, filter, wg, signature, attentionChanges, round]);
  return loaded;
}

export interface TaskCountersProps {
  readonly loaded: Loaded;
  /** The chosen overview, status and urgency ("" = any). */
  readonly overview: string;
  readonly status: string;
  readonly urgency: string;
  readonly onOverview: (overview: string) => void;
  readonly onStatus: (status: string) => void;
  readonly onUrgency: (urgency: string) => void;
}

interface CounterGroup {
  readonly name: 'overview' | 'status' | 'urgency';
  readonly values: readonly string[];
  readonly chosen: string;
  readonly numbers: Readonly<Partial<Record<string, number>>> | undefined;
  readonly choose: (value: string) => void;
}

export function TaskCounters({
  loaded,
  overview,
  status,
  urgency,
  onOverview,
  onStatus,
  onUrgency,
}: TaskCountersProps) {
  const { t, locale } = useI18n();
  const { counts, failed } = loaded;
  const count = (value: number | undefined) => (value === undefined ? '–' : formatNumber(value, locale));
  const groups: readonly CounterGroup[] = [
    { name: 'overview', values: OVERVIEWS, chosen: overview, numbers: counts?.byOverview, choose: onOverview },
    { name: 'status', values: STATUSES, chosen: status, numbers: counts?.byStatus, choose: onStatus },
    { name: 'urgency', values: URGENCIES, chosen: urgency, numbers: counts?.byUrgency, choose: onUrgency },
  ];
  return (
    <section className="flex flex-col gap-2" aria-busy={counts === null && !failed} data-testid="dashboard.counts">
      <p className="text-sm text-gray-700" data-testid="dashboard.counts.total" data-count={counts?.total ?? ''}>
        {t('tasks.dashboard.total', { count: count(counts?.total) })}
      </p>
      {/* the start page's three groups of the open tasks first (in progress, waiting for a question, no agent) */}
      {groups.map(({ name, values, chosen, numbers, choose }) => {
        const items: KpiItem<string>[] = values.map((value) => {
          const valueCount = numbers?.[value];
          return {
            key: value,
            label: t(`tickets.${name}.${value}`),
            count: count(valueCount),
            testId: `dashboard.count.${name}.${value}`,
            dataCount: valueCount === undefined ? '' : String(valueCount),
          };
        });
        return (
          <KpiToggle
            key={name}
            items={items}
            active={chosen === '' ? null : chosen}
            onChange={(next) => choose(next ?? '')}
            label={t(`tasks.dashboard.by-${name}`)}
            testId={`dashboard.counts.${name}`}
          />
        );
      })}
      {failed && (
        <p role="alert" className="text-sm text-red-800" data-testid="dashboard.counts.error">
          {t('tasks.dashboard.counts-failed')}
        </p>
      )}
    </section>
  );
}
