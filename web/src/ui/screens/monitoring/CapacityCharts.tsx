// The device capacity charts of the monitoring page (08-monitoring.md section 6.3, 06-web.md section 9.1; feature
// `device_capacity_charts`), built like the two charts of "My subscriptions" and closed until asked for (ADR-796 C6):
//
// - "Net free over time" (`CapacityChart`): the hub's free device capacity in percent 0..100 per step - the total line,
//   the hub's core-weighted average of the devices, and, for at most `DEVICE_LINES` devices, one line per device -, a
//   step without a figure as a gap, with the range switch of "My subscriptions" (1 h to 90 days), the legend and the
//   data table of the shared `Chart`; how the figure is formed and that it is measured headroom, not schedulable
//   capacity, stand behind the (i) of the chart; without any total in the window although devices were measured
//   (`total_missing.all`), one sentence from the hub's account says why: in place of "no data" when nothing is drawn,
//   below the chart when device lines are;
// - "Who used how much" (`RunnerUsage`): the runner capacity per person as the overview of "Who used how much" of the
//   subscriptions shows its people - the figures of the hub's total, the ten people who used most, each with the hub's
//   share as a bar and its core hours, and "Show all {n}" to the full list (`RunnerUsageScreen`), which keeps the range;
//   a span the hub has not computed yet is said above them (`RunnerPending`), as the hourly charts say theirs.
//
// Each panel reads its answer only while it is open, for the range in the address (`capacity_range`, `runners_range`),
// so a link leads to the same chart; the open state is in the address as well (`capacity`, `runners`). On the start page
// `CapacityChart` follows the one period of that page instead (`period`, ADR-3861).
import '../../../core/i18n/lazy/monitoring';
import { useMemo } from 'react';
import { orgSection } from '../../../core/calm/collapse';
import { logTime } from '../../../core/calm/time';
import { formatNumber, localTimeZone } from '../../../core/i18n';
import {
  CAPACITY_RANGES,
  capacityChartData,
  DEFAULT_CAPACITY_RANGE,
  DEVICE_LINES,
  loadCapacity,
  loadRunnerUsage,
  type RunnerUsage as RunnerUsageAnswer,
  type TotalMissing,
} from '../../../core/monitoring/capacity';
import { hasData, type Range } from '../../../core/monitoring/series';
import { formatPercent } from '../../../core/monitoring/units';
import type { RequestsContext } from '../../../core/requests/client';
import { Disclosure } from '../../calm/Disclosure';
import { Info } from '../../calm/Info';
import { type Figure, Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { ReadState } from '../../calm/ReadState';
import { Chart } from '../../charts/Chart';
import { RangeSwitch } from '../../charts/RangeSwitch';
import { useI18n } from '../../i18n';
import {
  CAPACITY_RANGE_KEY,
  CAPACITY_READ,
  RUNNERS_RANGE_KEY,
  RUNNERS_READ,
  runnerAttributes,
  runnerKey,
  RunnerRow,
  useCoreHours,
  useHubRead,
  useRangeParam,
  useRunnerItems,
} from './capacity-parts';
import { useUnits } from './units';

/** The top of the axis: a share in percent. */
const TOP = 100;

/** The test ID of the sentence that says why the window has no total. */
const TOTAL_MISSING_TEST_ID = 'monitoring.capacity.total-missing';

/** Why the window has no total at all, in one sentence from the hub's `total_missing`: its first device by name (or as
 *  a device without a name) with its reason, and how many devices it concerns when there are more. Null while some step
 *  has a total or every step with a device has one: then the line shows its gaps, or the chart says "no data". */
function useTotalMissingText(missing: TotalMissing | null): string | null {
  const { t, locale } = useI18n();
  if (missing === null || !missing.all) return null;
  const first = missing.devices[0]!;
  const device = first.nameHint ?? t('monitoring.capacity.missing.unnamed');
  return missing.devicesTotal > 1
    ? t(`monitoring.capacity.missing.several.${first.reason}`, {
        device,
        count: formatNumber(missing.devicesTotal, locale),
      })
    : t(`monitoring.capacity.missing.one.${first.reason}`, { device });
}

/** The range switch of a panel with its visible name, as on "My subscriptions". */
export function RangeRow({ testId, rangeKey }: { readonly testId: string; readonly rangeKey: string }) {
  const { t } = useI18n();
  const [range, setRange] = useRangeParam(rangeKey);
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-2">
      <span className="text-sm text-gray-700" aria-hidden="true">
        {t('monitoring.range.label')}
      </span>
      <RangeSwitch ranges={CAPACITY_RANGES} value={range} onChange={setRange} testId={testId} />
    </span>
  );
}

export function CapacityChart({
  org,
  period,
}: {
  readonly org: string;
  /** The period of a page that has one for everything on it (the start page, ADR-3861): the chart follows it and shows
   *  no switch; absent, the chart has its own switch and its range in the address. */
  readonly period?: Range;
}) {
  const { t, locale } = useI18n();
  const units = useUnits();
  const [own] = useRangeParam(CAPACITY_RANGE_KEY);
  const range = period ?? own;
  const read = useHubRead(loadCapacity, org, range.id);
  const chart = useMemo(
    () => (read.answer === null ? null : { capacity: read.answer, data: capacityChartData(read.answer) }),
    [read.answer],
  );
  const title = t('monitoring.capacity.title');
  const missing = useTotalMissingText(chart?.capacity.totalMissing ?? null);
  return (
    <section className="flex min-w-0 flex-col gap-2" data-testid="monitoring.capacity" data-range={range.id}>
      {period === undefined && <RangeRow testId="monitoring.capacity.range" rangeKey={CAPACITY_RANGE_KEY} />}
      <ReadState read={read} {...CAPACITY_READ} testId="monitoring.capacity" />
      {chart !== null && (
        <>
          <Chart
            id="monitoring-capacity"
            title={title}
            info={
              <Info topic={title} testId="monitoring.capacity.info">
                {t('monitoring.capacity.intro')}
                {t('monitoring.capacity.headroom')}
              </Info>
            }
            data={chart.data}
            labels={chart.data.series.map((_, index) => {
              if (index === 0) return t('monitoring.capacity.total');
              // the device lines follow the total in the hub's order of the devices
              const device = chart.capacity.devices[index - 1]!;
              return device.nameHint ?? t('monitoring.capacity.device', { number: formatNumber(index, locale) });
            })}
            format={(value) => formatPercent(value / TOP, locale)}
            // the time of a point without milliseconds, the date in front when it is not today (ADR-796)
            formatTime={(seconds) => logTime(seconds * 1000, { locale, timeZone: localTimeZone(), now: Date.now() })}
            formatTick={units.tick}
            yMax={TOP}
            axis={{ span: [chart.capacity.window.from / 1000, chart.capacity.window.to / 1000] }}
            empty={missing === null ? undefined : { text: missing, testId: TOTAL_MISSING_TEST_ID }}
          />
          {/* the device lines are drawn, the total has no value: the sentence once below the chart */}
          {missing !== null && hasData(chart.data) && (
            <p className="text-sm text-gray-700" data-testid={TOTAL_MISSING_TEST_ID}>
              {missing}
            </p>
          )}
          {chart.capacity.devices.length > DEVICE_LINES && (
            <p className="text-sm text-gray-700" data-testid="monitoring.capacity.devices-hidden">
              {t('monitoring.capacity.devices-hidden', { count: formatNumber(DEVICE_LINES, locale) })}
            </p>
          )}
          {chart.capacity.truncated && (
            <p className="text-sm text-gray-700" data-testid="monitoring.capacity.truncated">
              {t('monitoring.capacity.truncated')}
            </p>
          )}
        </>
      )}
    </section>
  );
}

/** The span of the window the hub has not computed yet, as the hourly charts say theirs (nothing while it counted the
 *  whole window). */
export function RunnerPending({ usage }: { readonly usage: RunnerUsageAnswer | null }) {
  const { t, locale } = useI18n();
  if (usage === null || usage.pending === null) return null;
  // the date in front when a bound lies on another day than the window's end
  const time = (at: number) => logTime(at, { locale, timeZone: localTimeZone(), now: usage.window.to });
  return (
    <p className="text-sm text-gray-700" data-testid="monitoring.runners.pending">
      {t('monitoring.runners.pending', { from: time(usage.pending.from), to: time(usage.pending.to) })}
    </p>
  );
}

/** What "Who used how much" counts and what a core hour is, behind the (i) of its heading (`topic`). */
export function RunnersInfo({ topic }: { readonly topic: string }) {
  const { t } = useI18n();
  return (
    <Info topic={topic} testId="monitoring.runners.info">
      {t('monitoring.runners.intro')}
    </Info>
  );
}

/** The people who used most: the rows of the overview, with the hub's figures of everybody. */
const loadTopRunners = (context: RequestsContext, org: string, range: string): Promise<RunnerUsageAnswer> =>
  loadRunnerUsage(context, org, range, null, OVERVIEW_LIMIT);

export function RunnerUsage({ org }: { readonly org: string }) {
  const { t, locale } = useI18n();
  const units = useUnits();
  const coreHours = useCoreHours();
  const [range] = useRangeParam(RUNNERS_RANGE_KEY);
  const read = useHubRead(loadTopRunners, org, range.id);
  const usage = read.answer;
  const items = useRunnerItems(org, usage?.people ?? null);
  const count = (value: number) => formatNumber(value, locale);
  const total = usage?.total ?? null;
  const top = items[0];
  const figures: Figure[] =
    total === null
      ? []
      : [
          { id: 'people', label: t('monitoring.runners.figure.people'), value: count(total.people) },
          {
            id: 'core-hours',
            label: t('monitoring.runners.figure.core-hours'),
            value: total.coreSeconds === null ? '–' : coreHours(total.coreSeconds),
          },
          {
            id: 'mean',
            label: t('monitoring.runners.figure.mean'),
            value: total.meanCores === null ? '–' : units.cores(total.meanCores),
          },
          { id: 'sessions', label: t('monitoring.runners.figure.sessions'), value: count(total.sessions) },
          { id: 'workvms', label: t('monitoring.runners.figure.workvms'), value: count(total.workvms) },
          // the first person of the hub's order is who used most
          { id: 'top', label: t('monitoring.runners.figure.top'), value: top === undefined ? '–' : top.name },
        ];
  const query = range.id === DEFAULT_CAPACITY_RANGE ? '' : `?${RUNNERS_RANGE_KEY}=${range.id}`;
  return (
    <section className="flex min-w-0 flex-col gap-4" data-testid="monitoring.runners" data-range={range.id}>
      <RangeRow testId="monitoring.runners.range" rangeKey={RUNNERS_RANGE_KEY} />
      <ReadState read={read} {...RUNNERS_READ} testId="monitoring.runners" />
      <RunnerPending usage={usage} />
      {usage !== null && items.length === 0 && (
        <p className="text-gray-700" data-testid="monitoring.runners.empty">
          {t('monitoring.runners.empty')}
        </p>
      )}
      {total !== null && items.length > 0 && (
        <Overview
          figures={figures}
          total={total.people}
          allTo={`/o/${encodeURIComponent(org)}/monitoring/runner-usage${query}`}
          testId="monitoring.runners.overview"
        >
          <OverviewList
            items={items}
            getKey={runnerKey}
            Row={RunnerRow}
            label={t('monitoring.runners.list')}
            rowAttributes={runnerAttributes}
            testId="monitoring.runners.list"
          />
        </Overview>
      )}
    </section>
  );
}

/** Both charts, each closed until asked for (module comment) – the net free chart open by itself while the hub reports
 *  a device with low capacity (`attention`, the page's warning) –, each with its lock. */
export function CapacityCharts({ org, attention = false }: { readonly org: string; readonly attention?: boolean }) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="monitoring.capacity-charts">
      <Disclosure
        summary={t('monitoring.capacity.title')}
        heading={2}
        urlKey="capacity"
        attention={attention}
        lockId={orgSection(org, 'monitoring.capacity')}
        testId="monitoring.capacity.disclosure"
      >
        <CapacityChart org={org} />
      </Disclosure>
      <Disclosure
        summary={t('monitoring.runners.title')}
        heading={2}
        urlKey="runners"
        lockId={orgSection(org, 'monitoring.runners')}
        aside={<RunnersInfo topic={t('monitoring.runners.title')} />}
        testId="monitoring.runners.disclosure"
      >
        <RunnerUsage org={org} />
      </Disclosure>
    </div>
  );
}
