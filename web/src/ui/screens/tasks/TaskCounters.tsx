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
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { BOARD_OF_SITUATION } from './board';
import { StageRing } from './StageRing';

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
  const [totalLead, totalTail] = t('tasks.dashboard.total', { count: '\u0000' }).split('\u0000');
  const groups: readonly CounterGroup[] = [
    { name: 'overview', values: OVERVIEWS, chosen: overview, numbers: counts?.byOverview, choose: onOverview },
    { name: 'status', values: STATUSES, chosen: status, numbers: counts?.byStatus, choose: onStatus },
    { name: 'urgency', values: URGENCIES, chosen: urgency, numbers: counts?.byUrgency, choose: onUrgency },
  ];
  const rowLabel = {
    overview: 'tickets.field.overview',
    status: 'tickets.field.status',
    urgency: 'tickets.field.urgency',
  } as const;
  return (
    <section className="dw-counters" aria-busy={counts === null && !failed} data-testid="dashboard.counts">
      <p className="dw-counter-total" data-testid="dashboard.counts.total" data-count={counts?.total ?? ''}>
        {totalLead}
        <span className="dw-mono-value">{count(counts?.total)}</span>
        {totalTail}
      </p>
      {/* the start page's tiles of the open tasks first (the situations, HOT-53) */}
      {groups.map(({ name, values, chosen, numbers, choose }) => (
        <div key={name} className="dw-counter-row">
          <span className="dw-counter-label">{t(rowLabel[name])}</span>
          <div
            className="dw-counter-chips"
            role="group"
            aria-label={t(`tasks.dashboard.by-${name}`)}
            data-testid={`dashboard.counts.${name}`}
          >
            {values.map((value) => {
              const valueCount = numbers?.[value];
              const on = value === chosen;
              return (
                <button
                  key={value}
                  type="button"
                  className="dw-counter-chip"
                  aria-pressed={on}
                  onClick={() => choose(on ? '' : value)}
                  data-testid={`dashboard.count.${name}.${value}`}
                  data-count={valueCount === undefined ? '' : String(valueCount)}
                >
                  {name === 'overview' ? (
                    <span className="dw-counter-ring" aria-hidden="true">
                      <StageRing
                        stage={BOARD_OF_SITUATION[value]!}
                        situation={value as (typeof OVERVIEWS)[number]}
                        testId={`dashboard.count.${name}.${value}.ring`}
                      />
                    </span>
                  ) : null}
                  <span>{t(`tickets.${name}.${value}`)}</span>
                  <span className="dw-mono-value">{count(valueCount)}</span>
                </button>
              );
            })}
          </div>
        </div>
      ))}
      {failed && (
        <p role="alert" className="dw-counter-error" data-testid="dashboard.counts.error">
          {t('tasks.dashboard.counts-failed')}
        </p>
      )}
    </section>
  );
}
