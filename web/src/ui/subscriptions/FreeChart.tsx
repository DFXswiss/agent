// The course of "net x% free" at the top of "My subscriptions", above the categories (ADR-091 section 3c, 2026-12-02):
// a line per category and provider the page lists – "DFX Workspace · Claude", "View only · Claude" – (y the share left in
// percent, 0 to 100 %; x the time), the range switch of the monitoring charts (1 h, 5 h, 24 h, 7, 30, 90 days), the
// legend and the tooltip with the exact value and time (uPlot, wide screens), a sparkline of every line on a phone, and
// the accessible data table; a step without a measurement is a gap. Course and previews are the hub's (`history`,
// `ahead` and `preview` of the summary, `core/subscriptions/summary.ts`, ADR-091 sections 3c and 3d) in the variant of
// the switch "Fable" of the page; the page reads the summary with the window of the chosen range and its lead step,
// again when the range changes and every `REFRESH_MS` (`useSummary`), and shows "loading" here until the course of the
// chosen range is there.
import { useMemo, useState } from 'react';
import { providerName } from '../../core/subscriptions/subscriptions';
import {
  HISTORY_RANGES,
  type HistoryRange,
  lineParts,
  type Variant,
  withoutLead,
  withPreview,
} from '../../core/subscriptions/summary';
import { RangeSwitch } from '../charts/RangeSwitch';
import { ChartWithPreview } from './FreePreview';
import { useTexts } from './texts';

/** The chart with, next to the range switch, the switch "Preview" (on by default, ADR-091 section 3d): on, the chart
 *  continues the course by how every line recovers if nothing more is used from now on, as far after now as the range
 *  reaches before it ("now" in the middle of the axis, the hub's `ahead`), with one sentence of explanation above it
 *  and the milestones of the next 7 days below (`FreePreview.tsx`, the hub's `preview`); off, the chart is the course
 *  alone, "now" at its right end. `now` is the page's clock: the milestones count the time to a mark from it, as the
 *  page writes a release. */
export function FreeChart({
  variant,
  range,
  onRange,
  ready,
  fable,
  now,
}: {
  /** The summary's figures in the variant of the switch "Fable". */
  readonly variant: Variant;
  /** The range of the switch (`DEFAULT_HISTORY_RANGE` at first): the page keeps it and reads the summary with it; the
   *  bars of the token use per hour follow it (`HoursChart`). */
  readonly range: HistoryRange;
  readonly onRange: (id: string) => void;
  /** The summary holds the course of `range` (false while the course of a newly chosen range is read). */
  readonly ready: boolean;
  readonly fable: boolean;
  readonly now: number;
}) {
  const { t } = useTexts();
  // the preview (ADR-091 section 3d): on by default, off the chart is the course alone
  const [foresee, setForesee] = useState(true);
  const chart = ready ? variant.history : null;
  const ahead = ready ? variant.ahead : null;
  // the data the chart draws: the course continued by the preview, or the course alone without its lead step
  const data = useMemo(
    () => (chart === null ? null : foresee && ahead !== null ? withPreview(chart, ahead) : withoutLead(chart)),
    [chart, ahead, foresee],
  );
  const title = t(fable ? 'subscriptions.history.title.fable' : 'subscriptions.history.title');
  return (
    <section className="flex flex-col gap-2" data-testid="subscriptions.history" data-range={range.id}>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-1">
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
            onChange={(event) => setForesee(event.target.checked)}
            className="h-4 w-4"
            data-testid="subscriptions.preview.switch"
          />
          {t('subscriptions.preview.switch')}
        </label>
      </div>
      {foresee && (
        <p className="text-sm text-gray-700" data-testid="subscriptions.preview.note">
          {t('subscriptions.preview.note')}
        </p>
      )}
      {chart === null || data === null ? (
        // the loading text of the monitoring charts (`EntityCharts`)
        <p className="text-sm text-gray-600" data-testid="subscriptions.history.loading">
          {t('monitoring.chart.loading')}
        </p>
      ) : (
        <ChartWithPreview
          title={title}
          data={data}
          ahead={foresee ? ahead : null}
          marks={foresee ? variant.preview : null}
          now={now}
          labels={chart.series.map((series) => {
            // the category's name as its section shows it, then the provider
            const { category, provider } = lineParts(series.metric);
            return `${t(`subscriptions.section.${category}`)} · ${providerName(provider)}`;
          })}
        />
      )}
    </section>
  );
}
