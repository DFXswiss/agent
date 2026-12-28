// One chart of the monitoring screen (06-web.md section 9.1): the uPlot chart (lazy chunk) on wide screens, below the
// wide breakpoint the drawing across the content width of the card with its value and time range (`Sparkline`, section
// 12.1, ADR-3670), "No data" (or the page's own sentence, `empty`) for a series without values, and the "Data table"
// toggle with the accessible table of all buckets. With a preview (`ChartPreview`, ADR-091 section 3d) all three show
// it. A page may keep the toggle out of sight until it has the keyboard focus (`quietTable`).
import '../../core/i18n/lazy/monitoring';
import { lazy, type ReactNode, Suspense, useEffect, useId, useState } from 'react';
import { hasData } from '../../core/monitoring/series';
import { useI18n } from '../i18n';
import { ChunkBoundary } from '../lazy/ChunkBoundary';
import { DataTable } from './DataTable';
import { Sparkline } from './Sparkline';
import type { ChartProps } from './types';
import { useWide } from './useWide';

/** Loads the chunk of the uPlot chart: once, shared by `Chart` and a page that asks for it before its data is there
 *  (`useChartCode`), so the chart's code arrives beside the data instead of after it (06-web.md section 12.2a). */
export const loadChartCode = () => import('./UPlotChart');

const UPlotChart = lazy(loadChartCode);

/** Starts loading the chart's chunk when a page with a chart opens on a wide screen (below the wide breakpoint the
 *  drawing needs no chart library), beside its data reads (`loadChartCode`); a chunk that fails to load is the chart's matter
 *  (`ChunkBoundary`), never the page's. */
export function useChartCode(): void {
  const wide = useWide();
  useEffect(() => {
    if (wide) loadChartCode().catch(() => undefined);
  }, [wide]);
}

/** The control "Data table" in sight: a full touch target. */
const SHOWN = 'min-h-11 px-2';
/** The same out of sight until it has the focus (`quietTable`): visually hidden, the target only with the focus. */
const QUIET = 'sr-only focus:not-sr-only focus:min-h-11 focus:px-2';

/** What a chart says in place of the drawing when it has nothing to draw, and the test ID of that sentence. */
export interface ChartEmpty {
  readonly text: string;
  readonly testId: string;
}

export function Chart({
  info,
  quietTable = false,
  compact = false,
  empty: emptyText,
  ...props
}: ChartProps & {
  readonly id: string;
  /** The (i) of the chart beside its title. */
  readonly info?: ReactNode;
  /** The control "Data table" takes no visible space until it has the keyboard focus (a screen reader and the Tab key
   *  reach it as always) or the table is open (then it stays visible, so the mouse closes it again): the start page of
   *  net free (ADR-1189). */
  readonly quietTable?: boolean;
  /** A card with less room around and between its parts (a low chart in the full width at the top of a page, one
   *  below the other, the platform overview, ADR-3757); the control "Data table" keeps its full touch target. Below the wide breakpoint its drawing is lower, it has
   *  less room above and below, and it names the value of its line beside the value range (`Sparkline`); so the
   *  platform overview keeps the height of C2 on a phone (ADR-3670). */
  readonly compact?: boolean;
  /** The sentence in place of the drawing when no series has a value (the capacity chart names why its total is
   *  missing); absent, "No data in this time range". */
  readonly empty?: ChartEmpty | undefined;
}) {
  const { t } = useI18n();
  const wide = useWide();
  const [table, setTable] = useState(false);
  const titleId = useId();
  const empty = !hasData(props.data);
  return (
    <section
      className={`flex flex-col rounded-lg border border-gray-200 ${compact ? 'gap-1 px-3 py-2 md:py-3' : 'gap-2 p-4'}`}
      aria-labelledby={titleId}
      data-testid="monitoring.chart"
      data-chart={props.id}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="flex min-w-0 items-center gap-1">
          <h3 id={titleId} className="font-medium">
            {props.title}
          </h3>
          {info}
        </span>
        <button
          type="button"
          // out of sight it is the visually hidden box of one pixel: its target's height and padding only while it is
          // seen (with the focus), else they would make a box of 44 px that cuts its words off sideways (C12)
          className={`rounded text-sm text-blue-800 underline ${quietTable && !table ? QUIET : SHOWN}`}
          aria-pressed={table}
          onClick={() => setTable((shown) => !shown)}
          data-testid="monitoring.chart.table-toggle"
        >
          {t('monitoring.chart.table')}
        </button>
      </div>
      {empty ? (
        <p className="text-sm text-gray-600" data-testid={emptyText?.testId ?? 'monitoring.chart.empty'}>
          {emptyText?.text ?? t('monitoring.chart.empty')}
        </p>
      ) : wide ? (
        <ChunkBoundary fallback={<Sparkline {...props} compact={compact} emptyLabel={t('monitoring.value.none')} />}>
          <Suspense fallback={<p className="text-sm text-gray-600">{t('monitoring.chart.loading')}</p>}>
            <UPlotChart {...props} />
          </Suspense>
        </ChunkBoundary>
      ) : (
        <Sparkline {...props} compact={compact} emptyLabel={t('monitoring.value.none')} />
      )}
      {table && <DataTable {...props} timeLabel={t('monitoring.chart.time')} />}
    </section>
  );
}
