// The colours a chart draws with (06-web.md section 12.3a; ADR-906 section 10, WM-04). A chart draws on a canvas
// and in SVG attributes, where no class reaches: it reads the theme's chart tokens (`theme/tokens.ts`,
// `--theme-chart-*`) from the stylesheet when it is drawn and draws again when the look of the page changes. Where
// the stylesheet names none, the colours are those of the light theme (`LIGHT`), which are the tokens' light values.
import { useMemo } from 'react';
import { useRootLook } from '../theme/useTheme';
import { NOW_STROKE, PREVIEW_FILL, PREVIEW_TEXT, SERIES_COLORS, type SeriesToken } from './types';

export interface ChartColors {
  /** Stroke colours of the series, in their order. */
  readonly series: readonly string[];
  /** A preview: its background, its caption and the line "now". */
  readonly previewFill: string;
  readonly previewText: string;
  readonly now: string;
  /** The labels of the axes, and their grid and ticks. */
  readonly axis: string;
  readonly grid: string;
}

/** The chart colours of the light theme; `axis` and `grid` are uPlot's own defaults. */
export const LIGHT: ChartColors = {
  series: SERIES_COLORS,
  previewFill: PREVIEW_FILL,
  previewText: PREVIEW_TEXT,
  now: NOW_STROKE,
  axis: '#000',
  grid: 'rgba(0,0,0,0.07)',
};

/** The chart colours of `style` (the computed style of the document's root). */
export function chartColors(style: Pick<CSSStyleDeclaration, 'getPropertyValue'>): ChartColors {
  const read = (name: string, light: string): string => style.getPropertyValue(`--theme-chart-${name}`).trim() || light;
  return {
    series: LIGHT.series.map((light, index) => read(`series-${index + 1}`, light)),
    previewFill: read('preview-fill', LIGHT.previewFill),
    previewText: read('preview-text', LIGHT.previewText),
    now: read('now', LIGHT.now),
    axis: read('axis', LIGHT.axis),
    grid: read('grid', LIGHT.grid),
  };
}

/** The colour of a theme token in `style`: a palette token is written as an RGB triple (`185 28 28`), a raw one as
 *  it stands; its light value where the stylesheet names none. */
export function tokenColor(style: Pick<CSSStyleDeclaration, 'getPropertyValue'>, token: SeriesToken): string {
  const value = style.getPropertyValue(`--theme-${token.name}`).trim();
  if (value === '') return token.light;
  return /^\d+ \d+ \d+$/.test(value) ? `rgb(${value})` : value;
}

/** The colour of the series at `index`. */
export const seriesColor = (colors: ChartColors, index: number): string => colors.series[index % colors.series.length]!;

/** The chart colours the stylesheet answers for the page in `_look` (the look is why they are read again), the
 *  series from `palette` where a chart names its own. */
function pageColors(_look: string, palette: readonly SeriesToken[] | undefined): ChartColors {
  const style = getComputedStyle(document.documentElement);
  const colors = chartColors(style);
  return palette === undefined ? colors : { ...colors, series: palette.map((token) => tokenColor(style, token)) };
}

/** The chart colours of the page, read again when its look changes; `palette`: the series tokens of the chart. */
export function useChartColors(palette?: readonly SeriesToken[]): ChartColors {
  const look = useRootLook();
  return useMemo(() => pageColors(look, palette), [look, palette]);
}
