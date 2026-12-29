// The course of "net x% free" at the top of "My subscriptions", above the categories (ADR-091 section 3c, 2026-12-02):
// a line per category and provider the page lists – "DFX Workspace · Claude", "View only · Claude" – (y the share left in
// percent, 0 to 100 %; x the time), the legend and the tooltip with the exact value and time (uPlot, wide screens), a drawing over the full width of the card below 861 px, and
// the accessible data table; a step without a measurement is a gap. Course and previews are the hub's (`history`,
// `ahead` and `preview` of the summary, `core/subscriptions/summary.ts`, ADR-091 sections 3c and 3d) in the variant of
// the switch "Fable" of the page; the page reads the summary with the window of the chosen range and its lead step,
// again when the range changes and every `REFRESH_MS` (`useSummary`), and shows "loading" here until the course of the
// chosen range is there. The hub sends the course in pages of subscriptions (SUB-COURSE-PAGED): until the last one is
// read, the chart draws the course of the pages so far and says above it how many subscriptions it counts of how many.
import '../../core/i18n/lazy/monitoring';
import { useMemo, useState } from 'react';
import { formatNumber } from '../../core/i18n';
import type { ChartData } from '../../core/monitoring/series';
import { providerName } from '../../core/subscriptions/subscriptions';
import {
  centred,
  HISTORY_RANGES,
  type HistoryRange,
  lineParts,
  type Preview,
  type Variant,
  withoutLead,
  withPreview,
} from '../../core/subscriptions/summary';
import { axisGutter } from '../charts/gutter';
import { RangeSwitch } from '../charts/RangeSwitch';
import type { ChartAxis } from '../charts/types';
import { Explain } from '../responsive/Explain';
import { ChartWithPreview } from './FreePreview';
import { useTexts } from './texts';

/** The (i) of a chart of the page, beside its title: what it shows. */
export function ChartInfo({
  title,
  text,
  testId,
}: {
  readonly title: string;
  readonly text: string;
  readonly testId: string;
}) {
  const { t } = useTexts();
  return (
    <Explain
      label={t('subscriptions.charts.about', { title })}
      closeLabel={t('subscriptions.why.close')}
      title={title}
      testId={testId}
    >
      <p>{text}</p>
    </Explain>
  );
}

/** What the charts of the page draw: the course, its preview and the time axis both share. */
export interface Course {
  /** The course the chart draws, with the preview or without its lead step; null while the range is read. */
  readonly data: ChartData | null;
  /** The preview the course is continued by; null while the switch is off or the hub gives none. */
  readonly ahead: Preview | null;
  /** The time axis of both charts; undefined while the range is read. */
  readonly axis: ChartAxis | undefined;
}

/** The course of `variant` for the charts; `ready`: the summary holds the course of the chosen range; `foresee`: the
 *  switch "Preview" (ADR-091 section 3d). On, the chart continues the course by how every line recovers if nothing
 *  more is used from now on, as far after now as the range reaches before it ("now" in the middle of the axis, the
 *  hub's `ahead`); off, it is the course alone up to the end of its last step, the one that holds now. */
export function useCourse(variant: Variant, ready: boolean, foresee: boolean): Course {
  const { t } = useTexts();
  const chart = ready ? variant.history : null;
  const ahead = ready && foresee ? variant.ahead : null;
  const now = t('subscriptions.preview.now');
  // both charts begin their plots at the same x, however wide the labels of their value axes are
  const [gutter] = useState(axisGutter);
  return useMemo(() => {
    if (chart === null) return { data: null, ahead, axis: undefined };
    if (ahead !== null)
      return {
        data: withPreview(chart, ahead),
        ahead,
        axis: { span: centred(ahead), ahead: { from: ahead.from / 1000, now }, gutter },
      };
    // the last step of the course holds now: the axis ends where it ends, so the hours of that step stay on it
    const data = withoutLead(chart);
    const [lead, start, last] = [chart.x[0], data.x[0], data.x.at(-1)];
    return {
      data,
      ahead,
      // the steps are even: the lead step before the course is one long
      axis:
        lead === undefined || start === undefined || last === undefined
          ? undefined
          : { span: [start, last + start - lead], gutter },
    };
  }, [chart, ahead, now, gutter]);
}

/** The one row above the charts: the range and the switch "Preview", both for both charts; without `onRange` (the start
 *  page, whose one period stands at its top, ADR-3861) "Preview" alone. */
export function ChartControls({
  range,
  onRange,
  foresee,
  onForesee,
}: {
  readonly range: HistoryRange;
  readonly onRange?: ((id: string) => void) | undefined;
  readonly foresee: boolean;
  readonly onForesee: (on: boolean) => void;
}) {
  const { t } = useTexts();
  return (
    <div className="flex flex-wrap items-center gap-x-6 gap-y-1" data-testid="subscriptions.charts.controls">
      {/* the switch says what it switches: the label is the name of its radio group, shown (ADR-796) */}
      {onRange !== undefined && (
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="text-sm text-gray-700" aria-hidden="true" data-testid="subscriptions.history.range.label">
            {t('monitoring.range.label')}
          </span>
          <RangeSwitch ranges={HISTORY_RANGES} value={range} onChange={onRange} testId="subscriptions.history.range" />
        </span>
      )}
      <label className="flex min-h-11 items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={foresee}
          onChange={(event) => onForesee(event.target.checked)}
          className="h-4 w-4"
          data-testid="subscriptions.preview.switch"
        />
        {t('subscriptions.preview.switch')}
      </label>
    </div>
  );
}

/** The chart, with the preview's sentence behind the (i) beside its title and the milestones of the next 7 days below
 *  (`FreePreview.tsx`, the hub's `preview`) while the switch "Preview" is on. `now` is the page's clock: the
 *  milestones count the time to a mark from it, as the page writes a release. */
export function FreeChart({
  variant,
  course,
  range,
  foresee,
  fable,
  now,
  compact = false,
}: {
  /** The summary's figures in the variant of the switch "Fable". */
  readonly variant: Variant;
  readonly course: Course;
  readonly range: HistoryRange;
  readonly foresee: boolean;
  readonly fable: boolean;
  readonly now: number;
  /** The form of the start page of net free (`ChartWithPreview.compact`). */
  readonly compact?: boolean;
}) {
  const { t, locale } = useTexts();
  const { data, ahead, axis } = course;
  const title = t(fable ? 'subscriptions.history.title.fable' : 'subscriptions.history.title');
  const page = variant.historyPage;
  // a course of only some pages so far (SUB-COURSE-PAGED), or one the hub still prepares (SUB-COURSE-PREPARED), is drawn
  // as far as it is read and named incomplete, never shown as the complete one
  const incomplete = data !== null && page !== null && (page.next !== null || !page.prepared);
  return (
    <section
      className="flex min-w-0 flex-col gap-2"
      data-testid="subscriptions.history"
      data-range={range.id}
      data-complete={incomplete ? 'false' : 'true'}
    >
      {incomplete && (
        <p className="text-sm text-gray-600" role="status" data-testid="subscriptions.history.incomplete">
          {page.next === null
            ? t('subscriptions.history.unprepared')
            : t('subscriptions.history.incomplete', {
                counted: formatNumber(page.counted, locale),
                total: formatNumber(page.total, locale),
              })}
        </p>
      )}
      {data === null ? (
        // the loading text of the monitoring charts (`EntityCharts`)
        <p className="text-sm text-gray-600" data-testid="subscriptions.history.loading">
          {t('monitoring.chart.loading')}
        </p>
      ) : (
        <ChartWithPreview
          title={title}
          data={data}
          ahead={ahead}
          marks={foresee ? variant.preview : null}
          now={now}
          axis={axis}
          compact={compact}
          info={
            foresee && (
              <ChartInfo title={title} text={t('subscriptions.preview.note')} testId="subscriptions.preview.note" />
            )
          }
          labels={data.series.map((series) => {
            // the category's name as its section shows it, then the provider
            const { category, provider } = lineParts(series.metric);
            return `${t(`subscriptions.section.${category}`)} · ${providerName(provider)}`;
          })}
        />
      )}
    </section>
  );
}
