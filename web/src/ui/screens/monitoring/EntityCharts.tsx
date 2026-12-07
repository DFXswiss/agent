// The charts of one device, VM or session (06-web.md section 9.1, 08-monitoring.md section 6): a range switch (15 min,
// 1 h, 6 h, 24 h, 7, 30, 90 days) and the charts CPU, memory, disk (workspace for a session) and network, each with
// legend, tooltip and data table. The series are read by range when the panel opens or the range changes; the hub
// answers the window of the range (a chart's further metric is read with the window of its first, `loadChart`), and
// the line under the switch says what it read (raw samples or 5-minute rollups,
// one point per step) once the first chart is loaded. The slice keeps only the series of the shown range.
import { useEffect, useMemo, useState } from 'react';
import type { EntityKind } from '../../../core/monitoring/overview';
import {
  CHARTS,
  type ChartSpec,
  DEFAULT_RANGE,
  RANGES,
  rangeOf,
  seriesKey,
  type SeriesRequest,
} from '../../../core/monitoring/series';
import { dropSeries, loadChart, selectChart } from '../../../core/store/slices/monitoring';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { Chart } from '../../charts/Chart';
import { RangeSwitch } from '../../charts/RangeSwitch';
import { useUnits } from './units';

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
  const title = t(`monitoring.chart.${props.spec.id}${workspace ? '.workspace' : ''}`);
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
      labels={props.spec.metrics.map((metric) => t(`monitoring.metric.${metric}`))}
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
      CHARTS.map((spec) => ({
        spec,
        requests: spec.metrics.map((metric) => ({ kind: props.kind, id: props.id, metric, range: range.id })),
      })),
    [props.kind, props.id, range.id],
  );
  useEffect(() => {
    const all = requests.flatMap((chart) => chart.requests);
    // per chart the first metric by range, the others with the window the hub answered for it (same buckets)
    for (const chart of requests) void loadChart(app.tasks, chart.requests);
    return () => dropSeries(app.store, all.map(seriesKey));
  }, [app, requests]);
  return (
    <div className="flex flex-col gap-3" data-testid="monitoring.charts" data-range={range.id}>
      <RangeSwitch ranges={RANGES} value={range} onChange={setRangeId} testId="monitoring.range" />
      <RangeSource spec={requests[0]!.spec} requests={requests[0]!.requests} />
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        {requests.map((chart) => (
          <ChartOf key={chart.spec.id} kind={props.kind} spec={chart.spec} requests={chart.requests} />
        ))}
      </div>
    </div>
  );
}
