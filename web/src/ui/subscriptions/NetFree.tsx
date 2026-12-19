// What "My subscriptions" (`/subscriptions`) and the start page of net free (`/o/:org` while the hub has
// `start_net_free` on, 06-web.md section 4.0, ADR-1189) share, so that both show the hub's figures from the same reads
// and nothing is computed a second time:
// - `useSubscriptionsRead`: the user's subscriptions and the hub's figures in one variant (`useSubscriptions`,
//   `useSummary`), the figures first (owner rule 2026-12-12: within 100 ms), the load state with "Reload", and where a
//   locked session signs in again;
// - `useFreeFigure`: the figure "Net free (DFX Workspace)", the headline of the hub's total of that category in the
//   percentage of the locale, '–' without one;
// - `NetFreeChart`: the course of net free over time (`FreeChart`, ADR-091 section 3c) below the one row with the range
//   and the preview (`ChartControls`, section 3d, its state kept by the page); the page may add a chart on the same
//   time axis below it (the token use per hour of "My subscriptions"), and the section of both then has a name; the
//   start page sets its compact form (`compact`, `lead`: the figure in the row of the controls, no milestones, the
//   control "Data table" out of sight until focused), "My subscriptions" keeps the full one.
import { type ReactNode, useMemo, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { formatPercent } from '../../core/monitoring/units';
import type { OverviewCounts } from '../../core/subscriptions/overview-view';
import {
  type CourseStatus,
  entries,
  type HistoryRange,
  historyRange,
  type Variant,
} from '../../core/subscriptions/summary';
import type { Figure } from '../calm/Overview';
import { useNow } from '../countdown/useNow';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';
import { loginTarget } from '../shell/guard';
import { ChartControls, type Course, FreeChart, useCourse } from './FreeChart';
import { TICK_MS, useTexts } from './texts';
import { useNamedSummary, useSubscriptions, useSummary } from './useSubscriptions';

/** The user's subscriptions with the hub's figures in the variant `fable` (ADR-091 section 3a), read with the chart's
 *  range `rangeId` (null: no course; the hub gives the course it stored for the range, SUB-COURSE). */
export function useSubscriptionsRead(rangeId: string | null, fable: boolean) {
  const { app } = useAppEnv();
  const location = useLocation();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  // the figures first (owner rule 2026-12-12: within 100 ms): the records are opened once they are there or failed -
  // at once for the holder of the role `operator`, whose figures need the names of the opened records
  const named = useNamedSummary();
  const [figured, setFigured] = useState(false);
  const { rows, error, reload } = useSubscriptions(!named && !figured);
  const now = useNow(true, TICK_MS);
  // only the variant shown is read (SUB-VARIANT, 06-web.md section 12.2a): half the answer of both
  const read = useSummary(rows, rangeId, fable ? 'fable' : 'general');
  if (!figured && (read.summary !== null || read.error !== null)) setFigured(true);
  const variant = read.summary === null ? null : fable ? read.summary.fable : read.summary.general;
  // the subscriptions that ask their owner to act, as the hub names them (the same in both variants)
  const asking = read.summary?.asking ?? null;
  // the list joined with the figures of the variant, once both are there
  const page = useMemo(
    () => (rows === null || variant === null ? null : { variant, entries: entries(rows, variant), asking }),
    [rows, variant, asking],
  );
  // the page lists subscriptions: also while the variant just switched to is read (its figures follow), so the switch,
  // the search and the order stay where they are
  // (judged from the variant the newest read holds: an operator's token files are in the figures, not in the rows)
  const held = read.summary === null ? null : fable ? read.summary.general : read.summary.fable;
  const listed = page !== null ? page.entries.size > 0 : held !== null && rows !== null && entries(rows, held).size > 0;
  return {
    /** Where a locked session signs in again (null while it is unlocked). */
    locked: unlocked ? null : loginTarget(location.pathname, location.search, location.hash),
    rows,
    listed,
    now,
    page,
    read,
    // the list and its figures: loading until both are there, a failure of either with "Reload"
    load: {
      rows: page === null ? null : rows,
      error: error ?? read.error,
      reload: error !== null ? reload : read.reload,
    },
    reload,
  };
}

/** The figure "Net free (DFX Workspace)" of the hub's total of that category (`workspace` of `overviewCounts`). */
export function useFreeFigure(): (workspace: OverviewCounts['workspace']) => Figure {
  const { t, locale } = useTexts();
  return (workspace) => {
    const headline = workspace?.headline ?? null;
    return {
      id: 'free',
      label: t('subscriptions.figure.free'),
      value: headline === null ? '–' : formatPercent(headline.freePercent / 100, locale),
    };
  };
}

/** The course of net free over time below the row with the range and the preview. The chart is a region named by its
 *  own title ("Net free over time"); with a chart `below` the section of both is named `label` (not headed twice),
 *  alone it needs no second name. `ready`: the summary holds the course of the range `rangeId`. */
export function NetFreeChart({
  variant,
  ready,
  rangeId,
  onRange,
  foresee,
  onForesee,
  now,
  fable,
  label,
  testId,
  below,
  lead,
  status = null,
  compact = false,
  side = false,
}: {
  /** The chart `below` beside the course from `lg` instead of under it ("My subscriptions"). */
  readonly side?: boolean;
  readonly variant: Variant;
  readonly ready: boolean;
  /** The status of the stored course of the range (`Summary.course`, SUB-COURSE). */
  readonly status?: CourseStatus | null;
  readonly rangeId: string;
  readonly onRange: (id: string) => void;
  /** The switch "Preview" (ADR-091 section 3d), kept by the page beside the range: it stays while a switched variant
   *  is read. */
  readonly foresee: boolean;
  readonly onForesee: (on: boolean) => void;
  readonly now: number;
  readonly fable: boolean;
  readonly label?: string;
  readonly testId: string;
  /** A chart below the course on its time axis. */
  readonly below?: (course: Course, range: HistoryRange) => ReactNode;
  /** What stands in the one row before the range and the preview (`<testId>.head`, wrapping where the width ends): the
   *  figure "Net free (DFX Workspace)" of the start page of net free. */
  readonly lead?: ReactNode;
  /** The form of the start page of net free (owner, 2026-12-15): closer rows, no milestones "When free again" and the
   *  control "Data table" out of sight until it has the keyboard focus (`ChartWithPreview.compact`). */
  readonly compact?: boolean;
}) {
  const range = historyRange(rangeId);
  const course = useCourse(variant, ready, foresee);
  const controls = <ChartControls range={range} onRange={onRange} foresee={foresee} onForesee={onForesee} />;
  return (
    <section className={`flex min-w-0 flex-col ${compact ? 'gap-2' : 'gap-4'}`} aria-label={label} data-testid={testId}>
      {lead === undefined ? (
        controls
      ) : (
        <div className="flex min-w-0 flex-wrap items-center gap-x-8 gap-y-1" data-testid={`${testId}.head`}>
          {lead}
          {controls}
        </div>
      )}
      {side && below !== undefined ? (
        // the two charts side by side from `lg` (the prototype's "Model availability"), one switch of the range above
        // both; below `lg` one under the other
        <div className="grid min-w-0 gap-4 lg:grid-cols-2" data-testid={`${testId}.side`}>
          <div className="min-w-0">
            <FreeChart
              variant={variant}
              course={course}
              range={range}
              foresee={foresee}
              fable={fable}
              now={now}
              status={ready ? status : null}
              compact={compact}
            />
          </div>
          <div className="min-w-0">{below(course, range)}</div>
        </div>
      ) : (
        <>
          <FreeChart
            variant={variant}
            course={course}
            range={range}
            foresee={foresee}
            fable={fable}
            now={now}
            status={ready ? status : null}
            compact={compact}
          />
          {below?.(course, range)}
        </>
      )}
    </section>
  );
}
