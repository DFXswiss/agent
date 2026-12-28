// The hourly charts of the used device capacity (ADR-1291, 08-monitoring.md section 6.3a; feature
// `start_device_capacity`), on the start page below "Net free over time" of the devices and on the monitoring page:
// on the monitoring page one range switch as on the capacity charts (the range in the address, `hours_range`), on the
// start page the one period of that page (`period`, ADR-3861), then two stacked bar charts of the measured core-seconds
// per UTC hour, built like "Token use per hour" of a workspace
// (`ui/subscriptions/WorkspaceHoursChart.tsx`):
//
// - "Per hour by person": one part per person (named from the organization's member list, oneself as "you"), at most
//   four parts a bar - beyond four people the first three and the hub's sum of the others ("n further people");
// - "Per hour by kind": agent sessions, Ubuntu VMs and CI runs.
//
// No figure of its own stands above them (the start page opens with its six figures, ADR-1189 section 9): the tooltip
// and the data table name each part and the hub's total of the hour; an hour the hub has not computed yet stays a gap
// with a sentence that names from when the hours are complete. One read for both charts (`useHubRead`,
// again every `POLL_MS` and on "Reload"); every figure is the hub's, the page only formats core-seconds as core hours.
import '../../../core/i18n/lazy/monitoring';
import { useCallback, useMemo } from 'react';
import { logTime } from '../../../core/calm/time';
import { formatCompact, formatNumber, localTimeZone } from '../../../core/i18n';
import {
  type HoursSplit,
  hourTotals,
  loadRunnerHours,
  runnerHoursChart,
  runnerHoursParts,
  type RunnerHours,
} from '../../../core/monitoring/runner-hours';
import type { Range } from '../../../core/monitoring/series';
import { Info } from '../../calm/Info';
import { ReadState } from '../../calm/ReadState';
import { Chart } from '../../charts/Chart';
import { useI18n } from '../../i18n';
import { personName } from '../../names/names';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { RangeRow } from './CapacityCharts';
import { useCoreHours, useHubRead, useRangeParam } from './capacity-parts';
import { useUnits } from './units';

/** The address key of the range of the hourly charts. */
export const HOURS_RANGE_KEY = 'hours_range';

/** The seconds of one hour: a bar's width and the unit of core hours. */
const HOUR = 3600;

const HOURS_READ = { failed: 'monitoring.hours.failed', loading: 'monitoring.chart.loading' } as const;

/** The names of the people of the organization: "you" for oneself, else from its member list. */
function useNames(org: string): (id: string) => string {
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  return useCallback(
    (id: string) => (id === userId ? t('monitoring.runners.you') : personName(t, directory, id)),
    [t, directory, userId],
  );
}

/** The stacked bars of one split. */
function HoursBars({
  hours,
  split,
  name,
}: {
  readonly hours: RunnerHours;
  readonly split: HoursSplit;
  readonly name: (id: string) => string;
}) {
  const { t, locale } = useI18n();
  const units = useUnits();
  const coreHours = useCoreHours();
  const data = useMemo(() => runnerHoursChart(hours, split), [hours, split]);
  const totals = hourTotals(hours);
  const title = t(`monitoring.hours.${split}.title`);
  return (
    <section className="flex min-w-0 flex-col gap-2" data-testid={`monitoring.hours.${split}`}>
      <Chart
        id={`monitoring-hours-${split}`}
        title={title}
        info={
          <Info topic={title} testId={`monitoring.hours.${split}.info`}>
            {t('monitoring.hours.intro')}
          </Info>
        }
        data={data}
        labels={runnerHoursParts(hours, split).map((part) =>
          part.count !== null
            ? t('monitoring.hours.rest', { count: formatNumber(part.count, locale) })
            : split === 'person'
              ? name(part.key)
              : t(`monitoring.hours.kind.${part.key}`),
        )}
        totals={{ label: t('monitoring.hours.total'), values: totals }}
        format={coreHours}
        // every label of the value axis names its unit (core hours, as the (i) says), so it reads without the table
        formatAxis={(value) => t('monitoring.runners.core-hours', { value: formatCompact(value / HOUR, locale) })}
        // the time of an hour's start without seconds, the date in front when it is not today (ADR-796)
        formatTime={(seconds) => logTime(seconds * 1000, { locale, timeZone: localTimeZone(), now: Date.now() })}
        formatTick={units.tick}
        bars={HOUR}
      />
    </section>
  );
}

/** Both hourly charts of `org` with their range switch, or without it in the period of the page (`period`, as
 *  `CapacityChart` takes it; module comment). */
export function RunnerHoursChart({ org, period }: { readonly org: string; readonly period?: Range }) {
  const { t, locale } = useI18n();
  const [own] = useRangeParam(HOURS_RANGE_KEY);
  const range = period ?? own;
  const read = useHubRead(loadRunnerHours, org, range.id);
  const name = useNames(org);
  const hours = read.answer;
  const first = hours?.hours[0]?.start ?? null;
  const pending = hours !== null && hours.completeFrom !== first ? hours.completeFrom : null;
  return (
    <section className="flex min-w-0 flex-col gap-4" data-testid="monitoring.hours" data-range={range.id}>
      {period === undefined && <RangeRow testId="monitoring.hours.range" rangeKey={HOURS_RANGE_KEY} />}
      <ReadState read={read} {...HOURS_READ} testId="monitoring.hours" />
      {hours !== null && (
        <>
          {(hours.completeFrom === null || pending !== null) && (
            <p className="text-sm text-gray-700" data-testid="monitoring.hours.pending">
              {hours.completeFrom === null
                ? t('monitoring.hours.pending.all')
                : t('monitoring.hours.pending', {
                    // the date in front when the bound lies on another day than the window's end (at most one step
                    // after the hub clock)
                    time: logTime(hours.completeFrom, { locale, timeZone: localTimeZone(), now: hours.until }),
                  })}
            </p>
          )}
          <HoursBars hours={hours} split="person" name={name} />
          <HoursBars hours={hours} split="kind" name={name} />
        </>
      )}
    </section>
  );
}
