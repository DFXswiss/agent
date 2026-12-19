// The course of "net x% free" at the top of "My subscriptions", above the categories (ADR-091 section 3c, 2026-12-02):
// a line per category and provider the page lists – "DFX Workspace · Claude", "View only · Claude" – (y the share left in
// percent, 0 to 100 %; x the time), the legend and the tooltip with the exact value and time (uPlot, wide screens), a sparkline of every line on a phone, and
// the accessible data table; a step without a measurement is a gap. Course and previews are the hub's (`history`,
// `ahead` and `preview` of the summary, `core/subscriptions/summary.ts`, ADR-091 sections 3c and 3d) in the variant of
// the switch "Fable" of the page; the page reads the summary with the chosen range, again when the range changes and
// every `REFRESH_MS` (`useSummary`), and shows "loading" here until the course of the chosen range is there. The hub
// computes the course outside the request and stores it (SUB-COURSE, ADR-091 section 3c as amended 2026-12-19): the
// chart says when none is stored yet ("being computed") and below it the time of the stored course it shows, and that a
// newer one is computed while it is not current.
import '../../core/i18n/lazy/monitoring';
import { useMemo } from 'react';
import type { ChartData } from '../../core/monitoring/series';
import { providerName } from '../../core/subscriptions/subscriptions';
import {
  centred,
  type CourseStatus,
  HISTORY_RANGES,
  type HistoryRange,
  lineParts,
  type Preview,
  type Variant,
  withoutLead,
  withPreview,
} from '../../core/subscriptions/summary';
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
  return useMemo(() => {
    if (chart === null) return { data: null, ahead, axis: undefined };
    if (ahead !== null)
      return {
        data: withPreview(chart, ahead),
        ahead,
        axis: { span: centred(ahead), ahead: { from: ahead.from / 1000, now } },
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
          : { span: [start, last + start - lead] },
    };
  }, [chart, ahead, now]);
}

/** The one row above the charts: the range and the switch "Preview", both for both charts. */
export function ChartControls({
  range,
  onRange,
  foresee,
  onForesee,
}: {
  readonly range: HistoryRange;
  readonly onRange: (id: string) => void;
  readonly foresee: boolean;
  readonly onForesee: (on: boolean) => void;
}) {
  const { t } = useTexts();
  return (
    <div className="flex flex-wrap items-center gap-x-6 gap-y-1" data-testid="subscriptions.charts.controls">
      {/* the switch says what it switches: the label is the name of its radio group, shown (ADR-796) */}
      <span className="flex min-w-0 flex-wrap items-center gap-2">
        <span className="text-sm text-gray-700" aria-hidden="true" data-testid="subscriptions.history.range.label">
          {t('monitoring.range.label')}
        </span>
        <RangeSwitch ranges={HISTORY_RANGES} value={range} onChange={onRange} testId="subscriptions.history.range" />
      </span>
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
  status = null,
  compact = false,
}: {
  /** The summary's figures in the variant of the switch "Fable". */
  readonly variant: Variant;
  readonly course: Course;
  readonly range: HistoryRange;
  readonly foresee: boolean;
  readonly fable: boolean;
  readonly now: number;
  /** The status of the stored course of the range (the hub's `course`, SUB-COURSE): its time and whether it is
   *  current; null while the range is read or from an older hub. */
  readonly status?: CourseStatus | null;
  /** The form of the start page of net free (`ChartWithPreview.compact`). */
  readonly compact?: boolean;
}) {
  const { t, clock } = useTexts();
  const { data, ahead, axis } = course;
  const title = t(fable ? 'subscriptions.history.title.fable' : 'subscriptions.history.title');
  // the hub computes the course outside the request: none stored yet for this range, or the time of the stored one
  const pending = status !== null && status.range === range.id && status.asOf === null;
  const asOf = status !== null && status.range === range.id ? status.asOf : null;
  return (
    <section className="flex min-w-0 flex-col gap-2" data-testid="subscriptions.history" data-range={range.id}>
      {pending ? (
        <p
          className="text-sm text-gray-600"
          data-testid="subscriptions.history.pending"
          data-failed={status !== null && status.failed}
        >
          {t(status !== null && status.failed ? 'subscriptions.history.failed' : 'subscriptions.history.pending')}
        </p>
      ) : data === null ? (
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
      {!pending && data !== null && asOf !== null && status !== null && (
        <p
          className="text-xs text-gray-600"
          data-testid="subscriptions.history.asof"
          data-current={status.current}
          data-failed={status.failed}
        >
          {t(
            status.current
              ? 'subscriptions.history.asof'
              : status.failed
                ? 'subscriptions.history.asof.failed'
                : 'subscriptions.history.asof.updating',
            { at: clock(asOf) },
          )}
        </p>
      )}
    </section>
  );
}
