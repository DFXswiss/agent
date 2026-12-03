// The charts of one device, VM or session (06-web.md section 9.1, 08-monitoring.md section 6): a range switch (15 min,
// 1 h, 6 h, 24 h from raw samples; 7, 30, 90 days from rollups) and the charts CPU, memory, disk (workspace for a
// session) and network – for a VM and a work VM also the memory inside it and the CPU health (a work VM's busy share
// with the busy share of its job limit; CPU pressure; load) –, each with legend, tooltip and data table. The series are
// read when the panel opens or the range changes; the slice keeps only the series of the shown window.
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
  seriesWindow,
} from '../../../core/monitoring/series';
import { dropSeries, loadSeries, selectChart } from '../../../core/store/slices/monitoring';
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

export function EntityCharts(props: { readonly kind: EntityKind; readonly id: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const units = useUnits();
  const [rangeId, setRangeId] = useState(DEFAULT_RANGE);
  const range = rangeOf(rangeId);
  // the window is fixed when the panel opens or the range changes (a new window means new requests)
  const window = useMemo(() => seriesWindow(range, app.tasks.now()), [range, app]);
  const requests = useMemo(
    () =>
      chartsOf(props.kind).map((spec) => ({
        spec,
        requests: spec.metrics.map((metric) => ({ kind: props.kind, id: props.id, metric, window })),
      })),
    [props.kind, props.id, window],
  );
  useEffect(() => {
    const all = requests.flatMap((chart) => chart.requests);
    for (const request of all) void loadSeries(app.tasks, request);
    return () => dropSeries(app.store, all.map(seriesKey));
  }, [app, requests]);
  return (
    <div className="flex flex-col gap-3" data-testid="monitoring.charts" data-range={range.id}>
      <RangeSwitch ranges={RANGES} value={range} onChange={setRangeId} testId="monitoring.range" />
      <p className="text-xs text-gray-600" data-testid="monitoring.range.source">
        {t(range.rollup ? 'monitoring.range.rollups' : 'monitoring.range.raw', { step: units.duration(range.step) })}
      </p>
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        {requests.map((chart) => (
          <ChartOf key={chart.spec.id} kind={props.kind} spec={chart.spec} requests={chart.requests} />
        ))}
      </div>
    </div>
  );
}
