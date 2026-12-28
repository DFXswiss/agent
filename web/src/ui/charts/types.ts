// What a chart of the monitoring screen draws (06-web.md section 9.1): the aligned data of core/monitoring/series.ts,
// a label and a color per series, and the formatter of the values with their unit.
import type { ChartData } from '../../core/monitoring/series';
import type { AxisGutter } from './gutter';

export interface ChartProps {
  readonly title: string;
  readonly data: ChartData;
  /** Label per series, in the order of `data.series`. */
  readonly labels: readonly string[];
  readonly format: (value: number) => string;
  /** Formats the bucket time (unix seconds) of the tooltip and the data table. */
  readonly formatTime: (seconds: number) => string;
  /** Formats an x-axis tick (unix seconds) of a chart spanning `spanSeconds`. */
  readonly formatTick: (seconds: number, spanSeconds: number) => string;
  /** The top of the y axis (a share in percent: 100); absent, the largest value with headroom. */
  readonly yMax?: number;
  /** A preview after now (`ChartPreview`); absent, every point is measured. */
  readonly preview?: ChartPreview | undefined;
  /** Bars instead of lines (`bars.ts`, SUB-HOURS): every point is a bar from its time for this many seconds, chosen
   *  with the keyboard as well as the mouse. Absent, lines. */
  readonly bars?: number | undefined;
  /** Formats a label of the value axis; absent, `format` (a chart of large numbers names them short on its axis). */
  readonly formatAxis?: ((value: number) => string) | undefined;
  /** The time axis of another chart this one stands below (`ChartAxis`); absent, the axis of its own points. */
  readonly axis?: ChartAxis | undefined;
  /** The hub's total of every point (stacked bars of a workspace, ADR-896 section 8): the tooltip and the data table
   *  name it after the series under `label`. The chart sums nothing itself; absent, no total. */
  readonly totals?: ChartTotals | undefined;
  /** Theme tokens of the series in their order, for a chart with more series than the chart tokens
   *  (`chart-series-1` … `-4`) that must tell every one apart (a stacked chart); lines past its end are dashed
   *  (`seriesDash`). Absent, the chart tokens in turn. */
  readonly palette?: readonly SeriesToken[] | undefined;
  /** A point between two gaps (null values) is drawn as a dot, so a value the hub answered alone stays visible (the
   *  history of the open pull requests, ADR-1516 section 8); absent, a line chart shows no points. */
  readonly isolated?: boolean | undefined;
  /** Below the breakpoint of the wide screens the drawing spans the content width of the card, with the names and
   *  values below it, so two charts one below the other begin and end at the same x there too (the two charts of the
   *  subscriptions; ADR-1189 §11); absent, the small sparkline beside its label. */
  readonly fullSpark?: boolean | undefined;
  /** The height of the plot on the wide screens in CSS pixels (a compact chart beside others, the platform overview);
   *  absent, `HEIGHT` of the uPlot chart. The sparkline of a phone keeps its own size. */
  readonly height?: number | undefined;
  /** false: the wide chart draws no legend below its plot (a chart of one line whose name repeats its title, the
   *  platform overview; the tooltip and the data table still name the line); absent, the legend. */
  readonly legend?: boolean | undefined;
  /** Figures of the hub per point the data table names after the series (and after `totals`), each with its own
   *  format, without a line in the drawing (the devices behind the platform's load); absent, none. */
  readonly columns?: readonly ChartColumn[] | undefined;
}

/** A column of the data table without a line of its own (`ChartProps.columns`): its values in the order of
 *  `ChartData.x`, null where the hub has none (written "–"). */
export interface ChartColumn {
  readonly label: string;
  readonly values: readonly (number | null)[];
  readonly format: (value: number) => string;
}

/** The total of every point as the hub sums it, in the order of `ChartData.x`; null where the hub has none (an hour
 *  not computed yet), written "–". */
export interface ChartTotals {
  readonly label: string;
  readonly values: readonly (number | null)[];
}

/** A theme token a series is drawn with (`theme/tokens.ts`), with its light value for a stylesheet that names none. */
export interface SeriesToken {
  readonly name: string;
  readonly light: string;
}

/** The time axis a chart shares with the one above it (the token use per hour with the course of "net free", on "My
 *  subscriptions" and on the start page): the same start and end, so one time stands at one place in both. */
export interface ChartAxis {
  /** Unix seconds, start and end. */
  readonly span: readonly [number, number];
  /** Where the preview of the chart above starts, on the same background and with its line "now"; absent without one. */
  readonly ahead?: { readonly from: number; readonly now: string } | undefined;
  /** The width of the value axis the charts share, so their plots begin at the same x whatever their labels. */
  readonly gutter?: AxisGutter | undefined;
}

/**
 * A preview on the same time axis (ADR-091 section 3d, "My subscriptions"): the points from `from` on are not measured
 * but foreseen. The chart draws them dashed as steps (a value holds until the next point) on a light background with
 * the caption, a line "now" at `from` and a dot where a series first reaches the top of the axis; the tooltip and
 * the data table mark them with `mark` (the legend names a line once, measured and foreseen together), so the dashes are never the only sign of a preview.
 */
export interface ChartPreview {
  /** Unix seconds of now: the first point of the preview. */
  readonly from: number;
  /** The caption of the preview's area, and its short form where the area is too narrow for it. */
  readonly caption: string;
  readonly short: string;
  /** The label of the line at `from` and of its point ("now"). */
  readonly now: string;
  /** The mark of a foreseen point ("preview"). */
  readonly mark: string;
  /** The value whose first reach in the preview gets a dot (a share in percent: 100). */
  readonly top: number;
  /** The time axis in Unix seconds, start and end (on "My subscriptions" as much before now as after it, so "now" is
   *  its middle); absent, the axis spans the first to the last point. */
  readonly span?: readonly [number, number] | undefined;
}

/** Stroke colors of the series in the light theme (canvas colors, not CSS: contrast ≥ 4.5 on white). What a chart
 *  draws with are the colours of the page's theme (`colors.ts`), whose light values these are. */
export const SERIES_COLORS = ['#1d4ed8', '#b45309', '#047857', '#7c3aed'] as const;

/** The colours of a preview in the light theme (canvas and SVG colours): its background, its caption (contrast ≥ 4.5
 *  on that background) and the line "now". */
export const PREVIEW_FILL = '#eff6ff';
export const PREVIEW_TEXT = '#1e40af';
export const NOW_STROKE = '#111827';
