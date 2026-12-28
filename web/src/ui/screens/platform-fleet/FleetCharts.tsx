// The charts of the platform overview (06-web.md section 7.6), rendered only inside the disclosures of
// `FleetChartsSection.tsx`, so the first read of the page never waits for a series, and the chart library itself loads
// lazily (`Chart`):
//
// - on the landing page (`PlatformCharts`) two compact charts: the platform's free capacity in percent as the total
//   line, whose newest point is the head figure of the page (`FreeCapacity.tsx`), with the devices behind it (those that
//   reported and those with a figure) in its data table, and the work it carries in CPU core hours;
// - on the page of one device (`DeviceCharts`) what is free of it and of its CPU, memory and disk in percent over time.
//
// Both use the shared chart (`ui/charts/Chart`: legend - none on the overview's compact cards -, data table, below
// the wide breakpoint the drawing across the card with its value and time range, "No data" for an answer without a
// figure) and the range switch of the monitoring page's capacity charts, one switch for all charts of a page,
// kept in the address (`fleet_range`). A step without a figure is a gap; loading and a failed read are the shared read
// state with "Reload" (`ReadState`). Every figure is the hub's (rule E-58): the page only formats it.
import '../../../core/i18n/lazy/monitoring';
import '../../../core/i18n/lazy/platform-fleet';
import { useMemo } from 'react';
import { logTime } from '../../../core/calm/time';
import { formatNumber, localTimeZone } from '../../../core/i18n';
import { formatPercent } from '../../../core/monitoring/units';
import {
  DEVICE_LINES,
  deviceChartData,
  devicesChartData,
  freeChartData,
  loadDeviceSeries,
  loadFleetSeries,
  workChartData,
} from '../../../core/platform/fleet-series';
import { ReadState } from '../../calm/ReadState';
import { Chart } from '../../charts/Chart';
import { useI18n } from '../../i18n';
import { RangeRow } from '../monitoring/CapacityCharts';
import { useCoreHours, useHubRead, useRangeParam } from '../monitoring/capacity-parts';
import { useUnits } from '../monitoring/units';

/** The address key of the range of the charts of a fleet page: one switch for all of them. */
export const FLEET_RANGE_KEY = 'fleet_range';

/** The texts of the shared read state. */
const READ = { failed: 'platform-fleet.charts.failed', loading: 'monitoring.chart.loading' } as const;

/** The top of the axis of a share in percent. */
const TOP = 100;

/** The key the shared read is held under on the landing page (it names no organization there). */
const PLATFORM = 'platform';

/** The formatting both charts share: the time of a point without milliseconds (the date in front when it is not
 *  today, ADR-796 C7) and the ticks of the time axis. */
function useTimes() {
  const { locale } = useI18n();
  const units = useUnits();
  return {
    formatTime: (seconds: number) => logTime(seconds * 1000, { locale, timeZone: localTimeZone(), now: Date.now() }),
    formatTick: units.tick,
  };
}

/** The height of the plots of the overview on the wide screens, the time axis below them included: lower than the
 *  shared chart's `HEIGHT`, so the two charts open at load add as little to the landing page as they can (06-web.md
 *  section 12.3c C2; one below the other the page is above C2 on the desktop, an accepted exception by ADR-3757 point
 *  9, `C2_ACCEPTED` of `e2e/volume/calm.ts`); below the wide breakpoint the compact card draws its
 *  lower drawing across its width (`Sparkline`). Together with it the overview's cards are compact and draw no legend:
 *  each has one line, whose name repeats the card's title. The two charts stand one below the other in the full width
 *  (ADR-3757): a wider plot reads its course at this height, and every pixel more would count twice against C2. */
export const OVERVIEW_HEIGHT = 80;

/** What the two charts of the overview share: the plot's height, the compact card and no legend (`OVERVIEW_HEIGHT`). */
const OVERVIEW = { height: OVERVIEW_HEIGHT, compact: true, legend: false } as const;

/** The range switch of the platform's charts, on the line of their heading while they are open (`PlatformChartsSection`). */
export function PlatformRange() {
  return <RangeRow testId="platform-fleet.charts.range" rangeKey={FLEET_RANGE_KEY} />;
}

/** The platform's load and the work it carries over the range of the address, one below the other, each in the full
 *  width at every width (ADR-3757: never two charts side by side). The devices
 *  behind the line (those that reported and those with a figure) are columns of that chart's data table, not
 *  a chart of their own. The range switch stands on the heading's line (`PlatformRange`). */
export function PlatformCharts() {
  const { t, locale } = useI18n();
  const times = useTimes();
  const coreHours = useCoreHours();
  const [range] = useRangeParam(FLEET_RANGE_KEY);
  const read = useHubRead(loadFleetSeries, PLATFORM, range.id);
  const charts = useMemo(() => {
    const series = read.answer;
    if (series === null) return null;
    const span: [number, number] = [series.window.from / 1000, series.window.to / 1000];
    return { span, free: freeChartData(series), devices: devicesChartData(series), work: workChartData(series) };
  }, [read.answer]);
  const count = (value: number) => formatNumber(value, locale);
  return (
    <section className="flex min-w-0 flex-col gap-2" data-testid="platform-fleet.charts" data-range={range.id}>
      <ReadState read={read} {...READ} testId="platform-fleet.charts" />
      {charts !== null && (
        <div className="flex w-full min-w-0 flex-col gap-2">
          <Chart
            id="platform-fleet-load"
            title={t('platform-fleet.charts.load')}
            data={charts.free}
            labels={[t('platform-fleet.charts.load.total')]}
            format={(value) => formatPercent(value / TOP, locale)}
            yMax={TOP}
            axis={{ span: charts.span }}
            {...OVERVIEW}
            columns={[
              {
                label: t('platform-fleet.charts.devices.reporting'),
                values: charts.devices.series[0]!.values,
                format: count,
              },
              {
                label: t('platform-fleet.charts.devices.measured'),
                values: charts.devices.series[1]!.values,
                format: count,
              },
            ]}
            {...times}
          />
          <Chart
            id="platform-fleet-work"
            title={t('platform-fleet.charts.work')}
            data={charts.work}
            labels={[t('platform-fleet.charts.work.core-hours')]}
            format={(value) => coreHours(value * 3600)}
            axis={{ span: charts.span }}
            {...OVERVIEW}
            {...times}
          />
        </div>
      )}
    </section>
  );
}

/** What is free of one device and of its CPU, memory and disk over the range of the address. */
export function DeviceCharts({ device }: { readonly device: string }) {
  const { t, locale } = useI18n();
  const times = useTimes();
  const [range] = useRangeParam(FLEET_RANGE_KEY);
  const read = useHubRead(loadDeviceSeries, device, range.id);
  const chart = useMemo(
    () =>
      read.answer === null
        ? null
        : {
            span: [read.answer.window.from / 1000, read.answer.window.to / 1000] as [number, number],
            data: deviceChartData(read.answer),
          },
    [read.answer],
  );
  return (
    <section className="flex min-w-0 flex-col gap-2" data-testid="platform-fleet.device.charts" data-range={range.id}>
      <RangeRow testId="platform-fleet.device.charts.range" rangeKey={FLEET_RANGE_KEY} />
      <ReadState read={read} {...READ} testId="platform-fleet.device.charts" />
      {chart !== null && (
        <Chart
          id="platform-fleet-device"
          title={t('platform-fleet.charts.device')}
          data={chart.data}
          // the names of the legend start with a capital ("Memory"); `resource.*` stays lower case for "Bound by memory"
          labels={DEVICE_LINES.map((line) => t(`platform-fleet.charts.line.${line}`))}
          format={(value) => formatPercent(value / TOP, locale)}
          yMax={TOP}
          axis={{ span: chart.span }}
          {...times}
        />
      )}
    </section>
  );
}
