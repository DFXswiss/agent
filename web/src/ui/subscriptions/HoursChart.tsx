// The token use per hour on "My subscriptions" and on the start page, below the course of "net free" and on its time axis (SUB-HOURS,
// ADR-896, `core/subscriptions/hours.ts`): per hour of the range of the course's switch one bar per line of the course –
// "DFX Workspace · Claude", "DFX Workspace · ChatGPT", in its colours and order – stacked, its height the tokens of
// everybody's use of that line's subscriptions in that hour as the hub sums them, and the user's own use of
// subscriptions the page does not list as one more line per provider; the hours of the viewer's clock, an hour without use an
// empty slot. The chart of the monitoring screens (`Chart`: uPlot with legend, tooltip and keyboard on wide screens, a
// drawing over the full width of the card below 861 px, the data table with one column per line and the exact values), the value axis in short numbers ("2B"); loading,
// failure with reload and the empty state as the course shows them. Read when shown (or with the page that shows it,
// `hours`), when the range changes and every `REFRESH_MS`. A person whose page lists no subscription sees no course, but may have used other people's: then the
// chart stands alone, on "My subscriptions" with the range switch of its own; on the start page every chart follows the
// one switch of the page (ADR-3861).
import '../../core/i18n/lazy/monitoring';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { formatCompact, localTimeZone } from '../../core/i18n';
import { requestErrorCode } from '../../core/requests/client';
import { refreshed } from '../../core/subscriptions/orders';
import { providerName } from '../../core/subscriptions/subscriptions';
import { HISTORY_RANGES, type HistoryRange } from '../../core/subscriptions/summary';
import {
  type Hours,
  HOUR_MS,
  hourLabel,
  hoursChart,
  hoursLineParts,
  hourTime,
  loadHours,
  OTHER,
} from '../../core/subscriptions/hours';
import { Chart } from '../charts/Chart';
import { RangeSwitch } from '../charts/RangeSwitch';
import type { ChartAxis } from '../charts/types';
import { useI18n } from '../i18n';
import { COMPUTED_PALETTE } from '../screens/costs/palette';
import { useUnits } from '../screens/monitoring/units';
import { useAppEnv } from '../shell/context';
import { ChartInfo } from './FreeChart';
import { useTexts } from './texts';
import { REFRESH_MS } from './useSubscriptions';

const NO_LINES: readonly string[] = [];

/** The hours of a range as read. */
interface Read {
  readonly range: string;
  readonly hours: Hours;
}

/** The hours of `range`, read at once and every `REFRESH_MS` (`refreshed`; `read` false: nothing is read - the chart shows the
 *  hours its page read, `HoursChart`'s `hours`). */
export function useHours(range: HistoryRange, read = true) {
  const { app } = useAppEnv();
  const [found, setFound] = useState<Read | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    if (!read) return;
    return refreshed(
      (live) => loadHours(app.tasks, range, app.tasks.now(), live),
      REFRESH_MS,
      (hours) => {
        setFound({ range: range.id, hours });
        setError(null);
      },
      (failure) => setError(requestErrorCode(failure)),
    );
  }, [app, range, round, read]);
  const reload = useCallback(() => {
    setError(null);
    setRound((value) => value + 1);
  }, []);
  return { read: found !== null && found.range === range.id ? found : null, error, reload };
}

export type HoursState = ReturnType<typeof useHours>;

/** The line above the bars while the hub still sums hours of the span (`Hours.prepared`): they are drawn as far as they
 *  are summed and named incomplete, never shown as the complete ones. */
export function HoursUnprepared() {
  const { t } = useTexts();
  return (
    <p className="text-sm text-gray-600" role="status" data-testid="subscriptions.hours.incomplete">
      {t('subscriptions.hours.unprepared')}
    </p>
  );
}

/** The chart. `onRange`: the chart has the range switch itself, on a page that shows no course of "net free" (it lists
 *  no subscription); absent, it follows the switch above it, the one of the course or the one of the start page. */
export function HoursChart({
  range,
  onRange,
  course,
  axis,
  hours,
  compact = false,
}: {
  /** The hours its page read already (`useHours`: "My subscriptions" reads them with the list and the figures, owner
   *  rule 2026-12-12, whose bound was 100 ms then); absent, the chart reads them itself. */
  readonly hours?: HoursState | undefined;
  readonly range: HistoryRange;
  readonly onRange?: ((id: string) => void) | undefined;
  /** The keys of the lines of the course of "net free" above it, in its order: the bars keep their positions and so
   *  their colours (`hoursChart`); absent (no course: the page lists no subscription), the hub's order, and the (i)
   *  says that these are the person's own hours. */
  readonly course?: readonly string[] | undefined;
  /** The time axis of the course above it; absent (no course), the one of the bars. */
  readonly axis?: ChartAxis | undefined;
  /** The form of the start page: the control "Data table" out of sight until focused (`Chart.quietTable`). */
  readonly compact?: boolean | undefined;
}) {
  const { t } = useTexts();
  const { locale } = useI18n();
  const units = useUnits();
  // the times of a bar's start and end in the viewer's zone, with the zone's offset where the clock changes
  const time = useMemo(() => hourTime(locale, localTimeZone()), [locale]);
  const own = useHours(range, hours === undefined);
  const { read, error, reload } = hours ?? own;
  // the keys as one text: the course's list is a new array on every read of the summary, its lines rarely change
  const lines = (course ?? NO_LINES).join('\n');
  const data = useMemo(
    () => (read === null ? null : hoursChart(read.hours, lines === '' ? [] : lines.split('\n'))),
    [read, lines],
  );
  const title = t('subscriptions.hours.title');
  return (
    <section className="flex flex-col gap-2" data-testid="subscriptions.hours" data-range={range.id}>
      {onRange !== undefined && (
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="text-sm text-gray-700" aria-hidden="true" data-testid="subscriptions.hours.range.label">
            {t('monitoring.range.label')}
          </span>
          <RangeSwitch ranges={HISTORY_RANGES} value={range} onChange={onRange} testId="subscriptions.hours.range" />
        </span>
      )}
      {error !== null && (
        // the failure and loading texts of the course of "net free" (`FreeChart`)
        <p role="alert" className="text-sm text-red-800" data-testid="subscriptions.hours.failed" data-code={error}>
          {t('monitoring.chart.failed', { title, code: error })}{' '}
          <button
            type="button"
            className="min-h-11 underline"
            onClick={reload}
            data-testid="subscriptions.hours.reload"
          >
            {t('subscriptions.reload')}
          </button>
        </p>
      )}
      {read !== null && !read.hours.prepared && <HoursUnprepared />}
      {data === null ? (
        error === null && (
          <p className="text-sm text-gray-600" data-testid="subscriptions.hours.loading">
            {t('monitoring.chart.loading')}
          </p>
        )
      ) : (
        <Chart
          id="subscriptions-hours"
          title={title}
          quietTable={compact}
          info={
            <ChartInfo
              title={title}
              text={t(course === undefined ? 'subscriptions.hours.note.own' : 'subscriptions.hours.note')}
              testId="subscriptions.hours.note"
            />
          }
          data={data}
          // one label per series, named as the course names its lines (`FreeChart`): a range without use has none, so
          // its data table lists the hours alone
          labels={data.series.map((series) => {
            const { category, provider } = hoursLineParts(series.metric);
            const name =
              category === OTHER ? t('subscriptions.hours.series.other') : t(`subscriptions.section.${category}`);
            return `${name} · ${providerName(provider)}`;
          })}
          format={units.number}
          formatTime={(seconds) => hourLabel(seconds * 1000, time)}
          formatTick={units.tick}
          bars={HOUR_MS / 1000}
          // the first four are the colours of the course; a line per category and provider can be more than four
          palette={COMPUTED_PALETTE}
          formatAxis={(value) => formatCompact(value, locale)}
          axis={axis}
        />
      )}
    </section>
  );
}
