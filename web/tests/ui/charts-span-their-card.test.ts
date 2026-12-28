// U-WEB-chart-rule (CONTRIBUTING.md "Every chart spans its card", ADR-3670): every chart of a time series is drawn with
// the shared `Chart` (`ui/charts`) or `LineChart` (`ui/calm/LineChart.tsx`), which span the content width of their card
// at every viewport width and name the value range and the time range. A guard over `web/src` against the forms a
// chart drawn past them takes, each a finding with its file:
//
// - the chart library (`uplot`) or a presentation of the shared chart (`Sparkline`, `UPlotChart`) taken outside
//   `ui/charts`: only `Chart` chooses between them;
// - the small form coming back: the switch `fullSpark` anywhere, or a drawing of the shared chart with a size in pixels;
// - an SVG or canvas drawing of a series outside the shared components: a polyline or polygon, `points={…}`, the
//   commands of a path built from values (`M${…}`), a `Path2D` or a canvas context.
//
// A place that draws such a shape and is no chart of a time series is named in `ACCEPTED` with its reason; an entry that
// no longer draws one is taken out. The fixtures at the end prove that a new offender fails.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { describe, expect, it } from 'vitest';

const ROOT = join(import.meta.dirname, '../../src');

/** Every TypeScript file below `dir`. */
function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return files(path);
    return /\.tsx?$/.test(name) ? [path] : [];
  });
}

/** The shared components that draw charts: they alone may take the chart library and draw a series. */
const SHARED = (path: string) => path.startsWith('ui/charts/') || path === 'ui/calm/LineChart.tsx';

/** The places that draw a shape of the guarded kind and are no chart of a time series, each with its reason. */
const ACCEPTED: Readonly<Record<string, string>> = {
  'ui/screens/timeline/TimelineScreen.tsx':
    'the arrows between the bars of a timeline (a dependency from one task to another), no series of values over time',
};

/** The forms of a series drawn past the shared components (module comment). */
const DRAWINGS: readonly (readonly [RegExp, string])[] = [
  [/<polyline[\s>]/, 'an SVG polyline'],
  [/<polygon[\s>]/, 'an SVG polygon'],
  [/\bpoints=\{/, 'points of an SVG shape built from values'],
  [/`[MLHVCQ]\$\{/, 'the commands of an SVG path built from values'],
  [/['"][ML]['"]\s*\+/, 'the commands of an SVG path built from values'],
  [/\bnew Path2D\b/, 'a canvas path'],
  [/\.getContext\(\s*['"]2d['"]/, 'a canvas drawing'],
];

/** What is wrong with the file at `path` (relative to `web/src`, with `/`) of content `text`, one finding per form. */
function offences(path: string, text: string): string[] {
  const found: string[] = [];
  if (!path.startsWith('ui/charts/')) {
    if (/from\s+['"]uplot(?:\/[^'"]*)?['"]|import\(\s*['"]uplot['"]\s*\)/.test(text))
      found.push(`${path}: takes the chart library outside ui/charts`);
    const presentation = /from\s+['"][^'"]*\/charts\/(?:Sparkline|UPlotChart)['"]/;
    const lazyPlot = /import\(\s*['"][^'"]*\/charts\/UPlotChart['"]/;
    if (presentation.test(text) || lazyPlot.test(text))
      found.push(`${path}: draws a presentation of the shared chart instead of \`Chart\``);
  }
  if (/\bfullSpark\b/.test(text)) found.push(`${path}: brings back the small form (\`fullSpark\`)`);
  if (path === 'ui/charts/Sparkline.tsx' && /<svg\b[^>]*\s(?:width|height)=/.test(text))
    found.push(`${path}: draws the narrow chart with a size in pixels instead of across its card`);
  if (!SHARED(path) && ACCEPTED[path] === undefined) {
    for (const [pattern, what] of DRAWINGS) if (pattern.test(text)) found.push(`${path}: ${what}`);
  }
  return found;
}

/** The files of `web/src` with their path relative to it. */
const sources = () =>
  files(ROOT).map((path) => ({ path: relative(ROOT, path).split(sep).join('/'), text: readFileSync(path, 'utf8') }));

describe('every chart spans its card (ADR-3670)', () => {
  it('draws every chart of web/src with the shared chart or the line chart', () => {
    const found = sources().flatMap(({ path, text }) => offences(path, text));
    expect(
      found,
      'a chart drawn past `Chart` or `LineChart`: see CONTRIBUTING.md "Every chart spans its card"',
    ).toEqual([]);
  });

  it('keeps the list of accepted places to what the code holds', () => {
    const texts = new Map(sources().map(({ path, text }) => [path, text]));
    for (const path of Object.keys(ACCEPTED)) {
      const text = texts.get(path);
      expect(text, `${path} is gone: take it out of ACCEPTED`).toBeDefined();
      expect(
        DRAWINGS.some(([pattern]) => pattern.test(text!)),
        `${path} draws no such shape any more: take it out of ACCEPTED`,
      ).toBe(true);
    }
  });

  it('draws the narrow chart across its card at its readable height, with both rows of its scale', () => {
    const sparkline = readFileSync(join(ROOT, 'ui/charts/Sparkline.tsx'), 'utf8');
    expect(sparkline).toMatch(/className=\{`block w-full \$\{/);
    expect(sparkline).toContain("full: 'h-32'");
    expect(sparkline).toContain('monitoring.chart.scale.values');
    expect(sparkline).toContain('monitoring.chart.scale.times');
    expect(sparkline).not.toMatch(/\bSMALL\b|width: 120\b/);
  });

  it('fails on a new offender', () => {
    const fixtures: readonly (readonly [string, string, string])[] = [
      ['ui/screens/x/Trend.tsx', '<svg><polyline className="trend" /></svg>', 'an SVG polyline'],
      ['ui/screens/x/Trend.tsx', '<Line points={line(values)} />', 'points of an SVG shape'],
      ['ui/screens/x/Trend.tsx', 'const d = values.map((v, i) => `L${i} ${v}`);', 'built from values'],
      ['ui/screens/x/Trend.tsx', "const d = 'M' + x + ' ' + y;", 'built from values'],
      ['ui/screens/x/Trend.tsx', "canvas.getContext('2d')!.lineTo(x, y);", 'a canvas drawing'],
      ['ui/screens/x/Trend.tsx', 'const shape = new Path2D();', 'a canvas path'],
      ['ui/screens/x/Trend.tsx', "import uPlot from 'uplot';", 'chart library'],
      ['ui/screens/x/Trend.tsx', "const Lazy = lazy(() => import('uplot'));", 'chart library'],
      ['ui/screens/x/Trend.tsx', "import { Sparkline } from '../../charts/Sparkline';", 'instead of `Chart`'],
      ['ui/screens/x/Trend.tsx', "const Plot = lazy(() => import('../../charts/UPlotChart'));", 'instead of `Chart`'],
      ['ui/screens/x/Trend.tsx', '<Chart id="trend" fullSpark {...props} />', 'small form'],
      ['ui/charts/Sparkline.tsx', '<svg viewBox="0 0 120 32" width={120} height={32}>', 'size in pixels'],
      // an accepted place takes no other place with it
      ['ui/screens/timeline/Other.tsx', 'path: `M${x1},${y1} H${x2}`', 'built from values'],
    ];
    for (const [path, text, what] of fixtures) {
      const found = offences(path, text);
      expect(found, text).toHaveLength(1);
      expect(found[0], text).toContain(what);
    }
    // what the shared components do themselves, and a chart drawn with them, is no finding
    expect(
      offences('ui/screens/x/Trend.tsx', 'import { Chart } from \'../../charts/Chart\';\n<Chart id="t" />'),
    ).toEqual([]);
    expect(offences('ui/charts/UPlotChart.tsx', "import uPlot from 'uplot';")).toEqual([]);
    expect(offences('ui/calm/LineChart.tsx', '<polyline points={linePoints(values, count, max)} />')).toEqual([]);
    expect(offences('ui/screens/timeline/TimelineScreen.tsx', 'path: `M${x1},${y1} H${x2}`')).toEqual([]);
  });
});
