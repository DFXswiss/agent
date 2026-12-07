// The course of "net x% free" at the top of "My subscriptions", above the categories (ADR-091 section 3c, 2026-12-02;
// `core/subscriptions/history.ts`): a line per category and provider the page lists – "DFX Workspace · Claude", "View
// only · Claude" – (y the share left in percent, 0 to 100 %; x the time), the range switch of the monitoring charts
// (1 h, 5 h, 24 h, 7, 30, 90 days), the legend and the tooltip with the exact value and time (uPlot, wide screens), a
// sparkline of every line on a phone, and the accessible data table; a step without a measurement is a gap. It follows
// the switch "Fable" of the page. Read when shown, when the range changes and every `REFRESH_MS`; the figures are
// computed again with every new list of the page.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { requestErrorCode } from '../../core/requests/client';
import {
  type History,
  HISTORY_RANGES,
  historyChart,
  historyRange,
  lineParts,
  loadHistory,
} from '../../core/subscriptions/history';
import { leadRange, preview, PREVIEW_MS, withoutLead, withPreview } from '../../core/subscriptions/preview';
import { forFable, providerName, type SubscriptionRow } from '../../core/subscriptions/subscriptions';
import { RangeSwitch } from '../charts/RangeSwitch';
import { useAppEnv } from '../shell/context';
import { ChartWithPreview } from './FreePreview';
import { useTexts } from './texts';
import { REFRESH_MS } from './useSubscriptions';

/** The course of a range with the time it was read (the end of its newest step's figures). */
interface Read {
  readonly range: string;
  readonly history: History;
  readonly at: number;
}

function useHistory(rangeId: string) {
  const { app } = useAppEnv();
  const [found, setFound] = useState<Read | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    let live = true;
    const read = () => {
      const at = app.tasks.now();
      // one step more at the start (`leadRange`): the step that holds the left end of the centred axis
      return loadHistory(app.tasks, leadRange(historyRange(rangeId)), at).then(
        (history) => {
          if (!live) return;
          setFound({ range: rangeId, history, at });
          setError(null);
        },
        (failure: unknown) => live && setError(requestErrorCode(failure)),
      );
    };
    void read();
    const timer = setInterval(() => void read(), REFRESH_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [app, rangeId, round]);
  const reload = useCallback(() => {
    setError(null);
    setRound((value) => value + 1);
  }, []);
  return { read: found !== null && found.range === rangeId ? found : null, error, reload };
}

/** The chart with, next to the range switch, the switch "Preview as long as the range" (on by default, ADR-091 section
 *  3d): on, the chart continues the course by how every line recovers if nothing more is used from now on, as far
 *  after now as the range reaches before it ("now" in the middle of the axis), with one sentence of explanation above
 *  it and the milestones of the next 7 days below (`FreePreview.tsx`, `core/subscriptions/preview.ts`); off, the chart
 *  is the course alone, "now" at its right end. `now` is the page's clock: the preview starts at it, as the list
 *  counts, and the milestones count the time to a mark from it, as the page writes a release. */
export function FreeChart({
  rows,
  fable,
  now,
  rangeId,
  onRange,
}: {
  readonly rows: readonly SubscriptionRow[];
  readonly fable: boolean;
  readonly now: number;
  /** The range of the switch (`DEFAULT_HISTORY_RANGE` at first): the page keeps it, the bars of the token use per
   *  hour follow it (`HoursChart`). */
  readonly rangeId: string;
  readonly onRange: (id: string) => void;
}) {
  const { t } = useTexts();
  const range = historyRange(rangeId);
  const { read, error, reload } = useHistory(range.id);
  // the preview (ADR-091 section 3d): on by default, off the chart is the course alone
  const [foresee, setForesee] = useState(true);
  // the course: computed again with a new read, a new list of the page or the switch "Fable"
  const chart = useMemo(
    () => (read === null ? null : historyChart(read.history, rows, fable, read.at)),
    [read, rows, fable],
  );
  // its preview from the page's clock, over the rows as the page shows them (`forFable`): its value at now is the
  // figure the list shows at the same time, also when a window reset or a release lies between the read and now. The
  // chart's preview is as long as the range, so "now" is the middle of the axis; the milestones keep the 7 days.
  const found = useMemo(() => {
    if (chart === null) return null;
    const lines = chart.series.map((series) => series.metric);
    const shown = forFable(rows, fable);
    return {
      chart,
      ahead: preview(shown, lines, now, range.seconds * 1000),
      marks: preview(shown, lines, now, PREVIEW_MS),
    };
  }, [chart, rows, fable, now, range.seconds]);
  // the course alone without its lead step (exactly the steps of the range, "now" at the right end): computed with the
  // course only, so a tick of the page's clock gives the chart no new data while the preview is off, as before
  const alone = useMemo(() => (chart === null ? null : withoutLead(chart)), [chart]);
  // the data the chart draws: the course continued by the preview, or the course alone
  const shown = useMemo(
    () =>
      found === null || alone === null
        ? null
        : { ...found, data: foresee ? withPreview(found.chart, found.ahead) : alone },
    [found, alone, foresee],
  );
  const title = t(fable ? 'subscriptions.history.title.fable' : 'subscriptions.history.title');
  return (
    <section className="flex flex-col gap-2" data-testid="subscriptions.history" data-range={range.id}>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-1">
        <RangeSwitch ranges={HISTORY_RANGES} value={range} onChange={onRange} testId="subscriptions.history.range" />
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
      {error !== null && (
        // the failure and loading texts of the monitoring charts (`EntityCharts`)
        <p role="alert" className="text-sm text-red-800" data-testid="subscriptions.history.failed" data-code={error}>
          {t('monitoring.chart.failed', { title, code: error })}{' '}
          <button
            type="button"
            className="min-h-11 underline"
            onClick={reload}
            data-testid="subscriptions.history.reload"
          >
            {t('subscriptions.reload')}
          </button>
        </p>
      )}
      {shown === null ? (
        error === null && (
          <p className="text-sm text-gray-600" data-testid="subscriptions.history.loading">
            {t('monitoring.chart.loading')}
          </p>
        )
      ) : (
        <ChartWithPreview
          title={title}
          data={shown.data}
          ahead={foresee ? shown.ahead : null}
          marks={foresee ? shown.marks : null}
          now={now}
          labels={shown.chart.series.map((series) => {
            // the category's name as its section shows it, then the provider
            const { category, provider } = lineParts(series.metric);
            return `${t(`subscriptions.section.${category}`)} · ${providerName(provider)}`;
          })}
        />
      )}
    </section>
  );
}
