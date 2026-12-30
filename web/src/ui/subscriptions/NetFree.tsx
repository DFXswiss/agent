// What "My subscriptions" (`/subscriptions`) and the card "Model availability" of the start page (`/o/:org`, 06-web.md
// section 4.0, ADR-1189) share, so that both show the hub's figures from the same reads and nothing is computed a second
// time:
// - `useSubscriptionsRead`: the user's subscriptions and the hub's figures in one variant (`useSubscriptions`,
//   `useSummary`), the figures first (owner rule 2026-12-12, whose bound was 100 ms then), the load state with
//   "Reload", and where a locked session signs in again;
// - `NetFreeChart`: the course of net free over time (`FreeChart`, ADR-091 section 3c) and below it, at every width, the
//   token use per hour on its time axis (`TokenUseChart`, ADR-896), under the one row with the range and the preview
//   (`ChartControls`, section 3d, its state kept by the page); the start page sets its compact form (`compact`: no
//   milestones, the controls "Data table" out of sight until focused) without the range in the row, because its one
//   period stands at the top of the page (ADR-3861), "My subscriptions" keeps the full one;
// - `TokenUseSection`: the token use per hour alone, for a person whose page lists no subscription.
import { type ReactNode, useMemo, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { entries, historyRange, type Variant } from '../../core/subscriptions/summary';
import { useNow } from '../countdown/useNow';
import type { ChartAxis } from '../charts/types';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';
import { loginTarget } from '../shell/guard';
import { ChartControls, FreeChart, useCourse } from './FreeChart';
import { TICK_MS, useTexts } from './texts';
import { useSubscriptions, useSummary } from './useSubscriptions';
import { type TokenUse, TokenUseChart } from './WorkspaceHoursChart';

/** The user's subscriptions with the hub's figures in the variant `fable` (ADR-091 section 3a), read with the window of
 *  the chart's range `rangeId` (null: no course). */
export function useSubscriptionsRead(rangeId: string | null, fable: boolean) {
  const { app } = useAppEnv();
  const location = useLocation();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  // the figures first (the rule named at the top): the records are opened once they are there or failed
  const [figured, setFigured] = useState(false);
  const { rows, late, error, reload } = useSubscriptions(!figured);
  const now = useNow(true, TICK_MS);
  // only the variant shown is read (SUB-VARIANT, 06-web.md section 12.2a): half the answer of both
  const read = useSummary(rangeId, fable ? 'fable' : 'general');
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
  // (judged from the variant the newest read holds)
  const held = read.summary === null ? null : fable ? read.summary.general : read.summary.fable;
  const listed = page !== null ? page.entries.size > 0 : held !== null && rows !== null && entries(rows, held).size > 0;
  return {
    /** Where a locked session signs in again (null while it is unlocked). */
    locked: unlocked ? null : loginTarget(location.pathname, location.search, location.hash),
    rows,
    /** The list is an older hub's, whose figures may come late (`SubscriptionsState.late`). */
    late,
    listed,
    now,
    page,
    read,
    /** The newest reads of the list and of its figures did not fail: `page` is what the hub says now. */
    current: error === null && !read.failed,
    /** The newest read of the list alone did not fail: `rows` is whole, whatever became of the figures. */
    listCurrent: error === null,
    // the list and its figures: loading until both are there, a failure of either with "Reload"
    load: {
      rows: page === null ? null : rows,
      error: error ?? read.error,
      reload: error !== null ? reload : read.reload,
    },
    reload,
  };
}

/** The course of net free over time and, below it at every width, the token use per hour on the same time axis, each over
 *  the full width, both below the one row with the range and the preview (ADR-1189 §11). Each chart is a region
 *  named by its own title; the section of both is named `label` (not headed twice). `ready`: the summary holds the
 *  course of the range `rangeId`; the token use loads, fails and reloads on its own. */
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
  use,
  compact = false,
  below,
}: {
  readonly variant: Variant;
  readonly ready: boolean;
  readonly rangeId: string;
  /** Absent, the row has no range switch: the page has one of its own for everything on it (the start page). */
  readonly onRange?: ((id: string) => void) | undefined;
  /** The switch "Preview" (ADR-091 section 3d), kept by the page beside the range: it stays while a switched variant
   *  is read. */
  readonly foresee: boolean;
  readonly onForesee: (on: boolean) => void;
  readonly now: number;
  readonly fable: boolean;
  readonly label: string;
  readonly testId: string;
  /** The hours the page read beside the figures (`useTokenUse`). */
  readonly use: TokenUse;
  /** The form of the start page (owner, 2026-12-15): closer rows, no milestones "When free again" and the control "Data
   *  table" of both charts out of sight until it has the keyboard focus (`Chart.quietTable`). */
  readonly compact?: boolean;
  /** A further chart below both, on their time axis (the GitHub quota of the start page). */
  readonly below?: ((axis: ChartAxis | undefined) => ReactNode) | undefined;
}) {
  const range = historyRange(rangeId);
  const course = useCourse(variant, ready, foresee);
  return (
    <section className={`flex min-w-0 flex-col ${compact ? 'gap-2' : 'gap-4'}`} aria-label={label} data-testid={testId}>
      <ChartControls range={range} onRange={onRange} foresee={foresee} onForesee={onForesee} />
      <FreeChart
        variant={variant}
        course={course}
        range={range}
        foresee={foresee}
        fable={fable}
        now={now}
        compact={compact}
      />
      {/* the bars in the positions and colours of the course's lines (ADR-896); no line while the course is read */}
      <TokenUseChart
        range={range}
        course={variant.history?.series.map((series) => series.metric) ?? []}
        axis={course.axis}
        hours={use.hours}
        workspace={use.workspace}
        compact={compact}
      />
      {below?.(course.axis)}
    </section>
  );
}

/** The token use per hour of a page that lists no subscription, so has no course: other people's subscriptions the
 *  person used (SUB-HOURS), with the range switch of its own where the page has none (`onRange`). */
export function TokenUseSection({
  rangeId,
  onRange,
  use,
  testId,
  compact = false,
}: {
  readonly rangeId: string;
  readonly onRange?: ((id: string) => void) | undefined;
  readonly use: TokenUse;
  readonly testId: string;
  /** As `NetFreeChart` takes it. */
  readonly compact?: boolean;
}) {
  const { t } = useTexts();
  return (
    <section className="flex min-w-0 flex-col" aria-label={t('subscriptions.hours.title')} data-testid={testId}>
      <TokenUseChart
        range={historyRange(rangeId)}
        onRange={onRange}
        hours={use.hours}
        workspace={use.workspace}
        compact={compact}
      />
    </section>
  );
}
