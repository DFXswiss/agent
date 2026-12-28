// The charts of one device, VM or session (06-web.md section 9.1, 08-monitoring.md section 6): a range switch (15 min,
// 1 h, 6 h, 24 h, 7, 30, 90 days) and the charts CPU, memory, disk (workspace for a session) and network – for a VM and
// a work VM also the memory inside it and the CPU health (a work VM's busy share with the busy share of its job limit;
// CPU pressure; load) –, each with legend, tooltip and data table, one below the other in the full width (ADR-3757).
// The series are read by range when the panel opens or the range changes; the hub answers the window of the range (a
// chart's further metric is read with the window of its first, `loadChart`), and the line under the switch says what
// it read (raw samples or 5-minute rollups, one point per step) once the first chart is loaded. The slice keeps only
// the series of the shown range.
import '../../../core/i18n/lazy/monitoring';
import { useEffect, useMemo, useState } from 'react';
import type { EntityKind } from '../../../core/monitoring/overview';
import {
  chartsOf,
  type ChartSpec,
  DEFAULT_RANGE,
  type Metric,
  RANGES,
  rangeOf,
  seriesKey,
  type SeriesRequest,
} from '../../../core/monitoring/series';
import { dropSeries, loadChart, pollCharts, selectChart } from '../../../core/monitoring/charts';
import { POLL_MS } from './view';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { Chart } from '../../charts/Chart';
import { RangeSwitch } from '../../charts/RangeSwitch';
import { useUnits } from './units';
import '../../../core/i18n/lazy/cpu-health';
import '../../../core/i18n/lazy/vm-memory';

/** A series #385 already names: its label in #385's words (MemAvailable is "Available in the VM" everywhere). */
const LABELS: Readonly<Partial<Record<Metric, string>>> = { guest_mem_available_bytes: 'vm-memory.available' };

/** The charts of the CPU health and of the memory inside a VM: their texts are the lazily added area `cpu-health`. */
const CPU_HEALTH_CHARTS: ReadonlySet<string> = new Set(['busy', 'wait', 'load', 'inside']);

function ChartOf(props: {
  readonly kind: EntityKind;
  readonly spec: ChartSpec;
  readonly requests: readonly SeriesRequest[];
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const units = useUnits();
  const select = useMemo(() => selectChart(props.spec, props.requests), [props.spec, props.requests]);
  const chart = useStore(select, app.store);
  const workspace = props.kind === 'session' && props.spec.id === 'disk';
  const area = CPU_HEALTH_CHARTS.has(props.spec.id) ? 'cpu-health' : 'monitoring';
  const title = t(`${area}.chart.${props.spec.id}${workspace ? '.workspace' : ''}`);
  if (chart.status === 'error')
    return (
      <p className="text-sm text-red-800" role="alert" data-testid="monitoring.chart.error">
        {t('monitoring.chart.failed', { title, code: chart.code! })}
      </p>
    );
  if (chart.data === null) return <p className="text-sm text-gray-600">{t('monitoring.chart.loading')}</p>;
  return (
    <Chart
      id={props.spec.id}
      title={title}
      data={chart.data}
      labels={props.spec.metrics.map((metric) => t(LABELS[metric] ?? `${area}.metric.${metric}`))}
      format={units.of(props.spec.unit)}
      formatTime={(seconds) => units.time(seconds * 1000)}
      formatTick={units.tick}
    />
  );
}

/** What the hub read for the shown range (raw samples or rollups, one point per step), once a chart is loaded. */
function RangeSource(props: { readonly spec: ChartSpec; readonly requests: readonly SeriesRequest[] }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const units = useUnits();
  const select = useMemo(() => selectChart(props.spec, props.requests), [props.spec, props.requests]);
  const window = useStore(select, app.store).window;
  if (window === null) return null;
  return (
    <p className="text-xs text-gray-600" data-testid="monitoring.range.source">
      {t(window.rollup ? 'monitoring.range.rollups' : 'monitoring.range.raw', { step: units.duration(window.step) })}
    </p>
  );
}

export function EntityCharts(props: { readonly kind: EntityKind; readonly id: string }) {
  const { app } = useAppEnv();
  const [rangeId, setRangeId] = useState(DEFAULT_RANGE);
  const range = rangeOf(rangeId);
  // the requests are made when the panel opens or the range changes (the hub answers the range's window)
  const requests = useMemo(
    () =>
      chartsOf(props.kind).map((spec) => ({
        spec,
        requests: spec.metrics.map((metric) => ({ kind: props.kind, id: props.id, metric, range: range.id })),
      })),
    [props.kind, props.id, range.id],
  );
  useEffect(() => {
    const all = requests.flatMap((chart) => chart.requests);
    // per chart the first metric by range, the others with the window the hub answered for it (same buckets)
    for (const chart of requests) void loadChart(app.tasks, chart.requests);
    // a range is relative to now: an open chart reads again while the page is visible (owner rule 2026-12-10), never
    // stays at the time it opened
    const stop = pollCharts(
      app.tasks,
      requests.map((chart) => chart.requests),
      POLL_MS,
    );
    return () => {
      stop();
      dropSeries(app.store, all.map(seriesKey));
    };
  }, [app, requests]);
  return (
    <div className="flex flex-col gap-4" data-testid="monitoring.charts" data-range={range.id}>
      <RangeSwitch ranges={RANGES} value={range} onChange={setRangeId} testId="monitoring.range" />
      <RangeSource spec={requests[0]!.spec} requests={requests[0]!.requests} />
      {/* one chart below the other, each in the full width of the panel at every width (ADR-3757) */}
      <div className="flex w-full min-w-0 flex-col gap-4">
        {requests.map((chart) => (
          <ChartOf key={chart.spec.id} kind={props.kind} spec={chart.spec} requests={chart.requests} />
        ))}
      </div>
    </div>
  );
}
