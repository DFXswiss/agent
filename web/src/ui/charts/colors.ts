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
  /** The line style of the DFX Work design (06-web.md section 12.3a, "Charts", as `calm/LineChart`): the first line in
   *  the primary colour, the second in the tertiary text colour, the axis text in the tertiary text colour and the
   *  three gridlines as hairlines in the colour of a line. */
  readonly line: readonly [string, string];
  readonly label: string;
  readonly hairline: string;
}

/** The theme tokens of the line style, with their light values (`theme/tokens.ts`: blue-600, gray-500, gray-200). */
export const LINE_TOKENS = {
  primary: { name: 'accent-border-strong', light: '#1e6ef7' },
  tertiary: { name: 'text-subtle', light: '#5f6b7a' },
  hairline: { name: 'border', light: '#dde5f0' },
} as const satisfies Record<string, SeriesToken>;

/** The chart colours of the light theme; `axis` and `grid` are uPlot's own defaults. */
export const LIGHT: ChartColors = {
  series: SERIES_COLORS,
  previewFill: PREVIEW_FILL,
  previewText: PREVIEW_TEXT,
  now: NOW_STROKE,
  axis: '#000',
  grid: 'rgba(0,0,0,0.07)',
  line: [LINE_TOKENS.primary.light, LINE_TOKENS.tertiary.light],
  label: LINE_TOKENS.tertiary.light,
  hairline: LINE_TOKENS.hairline.light,
};

/** The chart colours of `style` (the computed style of the document's root). */
export function chartColors(style: Pick<CSSStyleDeclaration, 'getPropertyValue'>): ChartColors {
  const read = (name: string, light: string): string => style.getPropertyValue(`--theme-chart-${name}`).trim() || light;
  const tertiary = tokenColor(style, LINE_TOKENS.tertiary);
  return {
    series: LIGHT.series.map((light, index) => read(`series-${index + 1}`, light)),
    previewFill: read('preview-fill', LIGHT.previewFill),
    previewText: read('preview-text', LIGHT.previewText),
    now: read('now', LIGHT.now),
    axis: read('axis', LIGHT.axis),
    grid: read('grid', LIGHT.grid),
    line: [tokenColor(style, LINE_TOKENS.primary), tertiary],
    label: tertiary,
    hairline: tokenColor(style, LINE_TOKENS.hairline),
  };
}

/** The colour of the line at `index` of a chart of `count` lines: one or two lines take the design's line style
 *  (`ChartColors.line`); a chart of more lines, a bar chart or a chart with its own palette keeps its series colours,
 *  so every one of them stays told apart. */
export function lineColor(colors: ChartColors, index: number, count: number, styled: boolean): string {
  return styled && count <= 2 ? colors.line[index]! : seriesColor(colors, index);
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

/** The looks of a line in a chart with its own palette, in canvas and SVG pixels: once every colour is used the next
 *  lines take the colours again dashed, then dotted, then in dashes with one dot between them, with two, and so on:
 *  no two lines of a chart look alike, however many it has. */
function lookOf(round: number): number[] {
  if (round < 3) return [[], [8, 4], [2, 3]][round]!;
  return [10, 3, ...Array.from({ length: round - 2 }, () => [2, 3]).flat()];
}

/** The dashes of the line at `index` of a chart with `colors` for its own palette; undefined for a solid line. */
export function seriesDash({ series }: ChartColors, index: number): number[] | undefined {
  const look = lookOf(Math.floor(index / series.length));
  return look.length === 0 ? undefined : look;
}

/** The background of a line's mark beside its name: its colour, in the stripes of its dashes. */
export function seriesMark(color: string, dash: readonly number[] | undefined): string {
  if (dash === undefined) return color;
  const total = dash.reduce((sum, part) => sum + part, 0);
  // the mark is narrower than the dashes: as many repeats as make 20 px of the line, over its whole width
  const repeats = Math.ceil(20 / total);
  let at = 0;
  const stops = Array.from({ length: repeats }, () => dash)
    .flat()
    .map((part, index) => {
      const from = at;
      at += part;
      const share = (value: number) => `${((value / (total * repeats)) * 100).toFixed(1)}%`;
      return `${index % 2 === 0 ? color : 'transparent'} ${share(from)} ${share(at)}`;
    });
  return `linear-gradient(90deg, ${stops.join(', ')})`;
}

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
