// U-WEB-chart-rule (CONTRIBUTING.md "Every chart spans its card", ADR-3670): every chart of a time series is drawn with
// the shared `Chart` (`ui/charts`) or `LineChart` (`ui/calm/LineChart.tsx`), which span the content width of their card
// at every viewport width and name the value range and the time range. A guard over `web/src` against the forms a
// chart drawn past them takes, each a finding with its file:
//
// - the chart library (`uplot`) or a presentation of the shared chart (`Sparkline`, `UPlotChart`, also with `.tsx` at
//   the end of the path and as a lazy import) taken outside `ui/charts`: only `Chart` chooses between them;
// - another chart library anywhere (recharts, Chart.js, d3, visx, nivo, ECharts, ApexCharts, Highcharts, Plotly and
//   the others of `LIBRARIES`);
// - the small form coming back: the switch `fullSpark` anywhere, or a drawing of the shared chart with a size in pixels;
// - an SVG or canvas drawing of a series outside the shared components: a polyline or polygon, `points={…}`, the
//   commands of a path built from values - in a template (`M${…}`, `M ${…}`, `… L${…}` after a value, lowercase letters
//   where the template holds two commands), chosen by a condition (`${open ? 'L' : 'M'}`, `(i ? 'L' : 'M') + …`) or
//   joined with `+` (`'M' + x`) -, a `<rect>` sized from values (bars), a `Path2D` or a canvas context.
//
// What it cannot see by text is for the review: a lowercase command alone in its template (`l${dx}` would also be an
// ID or a unit), bars of `<div>`s whose height comes from a value in a style, or a path built in a helper of another
// name. A place that draws such a shape and is no chart of a time series is named in `ACCEPTED` with the exact code
// that draws it and its reason, so the rest of the file is guarded all the same; an entry whose code is gone is taken
// out. The fixtures at the end prove that a new offender fails.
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

/** The places that draw a shape of the guarded kind and are no chart of a time series: the exact code of each such
 *  shape and the reason; the rest of the file is guarded like every other. */
const ACCEPTED: Readonly<Record<string, { readonly code: readonly string[]; readonly reason: string }>> = {
  'ui/screens/timeline/TimelineScreen.tsx': {
    code: ['path: `M${x1},${y1} H${bend} V${y2} H${x2}`', 'd={`M${arrow.tip.x},${arrow.tip.y} l-6,-4 v8 z`}'],
    reason:
      'the arrows between the bars of a timeline (a dependency from one task to another), no series of values over time',
  },
};

/** The commands of an SVG path that draw a line or a curve, upper case (absolute) and lower case (relative). */
const COMMAND = '[MLHVCQmlhvcq]';

/** The forms of a series drawn past the shared components (module comment). */
const DRAWINGS: readonly (readonly [RegExp, string])[] = [
  [/<polyline[\s>]/, 'an SVG polyline'],
  [/<polygon[\s>]/, 'an SVG polygon'],
  [/\bpoints=\{/, 'points of an SVG shape built from values'],
  // `M${x}`, `M ${x}`: a template that starts with an absolute command before a value
  [/`\s*[MLHVCQ] ?\$\{/, 'the commands of an SVG path built from values'],
  // `${a} L${b}`, `${x},${y} H${x2}`: an absolute command after a value
  [/\}[ ,]*[MLHVCQ] ?\$\{/, 'the commands of an SVG path built from values'],
  // `m${dx} l${dy}`: relative commands, where the template holds two of them (one alone would also be an ID or a unit)
  [
    new RegExp(`\`(?:[^\`]*?[\\s,}])?[mlhvcq] ?\\$\\{[^\`]*?[\\s,}]${COMMAND} ?\\$\\{`),
    'the commands of an SVG path built from values',
  ],
  // `${open ? 'L' : 'M'}${x}`, `(i ? 'L' : 'M') + x`: the command chosen by a condition
  [new RegExp(`\\?\\s*['"]${COMMAND}['"]\\s*:\\s*['"]${COMMAND}['"]`), 'the commands of an SVG path built from values'],
  // `'M' + x`: a command joined with a value
  [new RegExp(`['"]${COMMAND}['"]\\s*\\+`), 'the commands of an SVG path built from values'],
  // `<rect height={value * scale} …>`: bars sized from values (a number alone is a fixed shape)
  [/<rect\b[^>]*?\b(?:height|width)=\{(?!\s*-?\d+(?:\.\d+)?\s*\})/, 'bars of an SVG rect sized from values'],
  [/\bnew Path2D\b/, 'a canvas path'],
  [/\.getContext\(\s*['"]2d['"]/, 'a canvas drawing'],
];

/** Chart libraries other than the one of the shared chart: none is taken anywhere. */
const LIBRARIES =
  /(?:from\s+|import\(\s*)['"](?:recharts|chart\.js|react-chartjs-2|d3(?:-[\w-]+)?|victory(?:-[\w-]+)?|@nivo\/[\w-]+|echarts(?:-for-react)?|(?:react-)?apexcharts|highcharts(?:-react-official)?|plotly\.js[\w.-]*|react-plotly\.js|@visx\/[\w-]+|lightweight-charts|@tremor\/react|@mui\/x-charts|@antv\/[\w-]+|chartist|frappe-charts|billboard\.js|c3)(?:\/[^'"]*)?['"]/;

/** The text of a file without the accepted code of its place (`ACCEPTED`). */
const guarded = (path: string, text: string) =>
  (ACCEPTED[path]?.code ?? []).reduce((rest, code) => rest.split(code).join(''), text);

/** What is wrong with the file at `path` (relative to `web/src`, with `/`) of content `text`, one finding per form. */
function offences(path: string, text: string): string[] {
  const found: string[] = [];
  if (!path.startsWith('ui/charts/')) {
    if (/(?:from\s+|import\(\s*)['"]uplot(?:\/[^'"]*)?['"]/.test(text))
      found.push(`${path}: takes the chart library outside ui/charts`);
    const presentation = /(?:from\s+|import\(\s*)['"][^'"]*\/charts\/(?:Sparkline|UPlotChart)(?:\.[cm]?[jt]sx?)?['"]/;
    if (presentation.test(text)) found.push(`${path}: draws a presentation of the shared chart instead of \`Chart\``);
  }
  if (LIBRARIES.test(text)) found.push(`${path}: takes another chart library instead of \`Chart\``);
  if (/\bfullSpark\b/.test(text)) found.push(`${path}: brings back the small form (\`fullSpark\`)`);
  if (path === 'ui/charts/Sparkline.tsx' && /<svg\b[^>]*\s(?:width|height)=/.test(text))
    found.push(`${path}: draws the narrow chart with a size in pixels instead of across its card`);
  if (!SHARED(path)) {
    const rest = guarded(path, text);
    const forms = new Set(DRAWINGS.filter(([pattern]) => pattern.test(rest)).map(([, what]) => what));
    for (const what of forms) found.push(`${path}: ${what}`);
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
    for (const [path, { code }] of Object.entries(ACCEPTED)) {
      const text = texts.get(path);
      expect(text, `${path} is gone: take it out of ACCEPTED`).toBeDefined();
      for (const shape of code) {
        expect(text, `${path} no longer holds ${shape}: take it out of ACCEPTED`).toContain(shape);
        expect(
          DRAWINGS.some(([pattern]) => pattern.test(shape)),
          `${shape} draws no guarded shape: take it out of ACCEPTED`,
        ).toBe(true);
      }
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
      // a space after the letter, a command after a value, relative (lowercase) commands
      ['ui/screens/x/Trend.tsx', 'const d = `M ${x} ${y}`;', 'built from values'],
      ['ui/screens/x/Trend.tsx', 'const d = `${start} L${x},${y}`;', 'built from values'],
      ['ui/screens/x/Trend.tsx', 'const d = `m${dx},${dy} l${w},0`;', 'built from values'],
      ['ui/screens/x/Trend.tsx', "const d = 'm' + dx + ' ' + dy;", 'built from values'],
      // the command chosen by a condition before the value
      ['ui/screens/x/Trend.tsx', "const d = values.map((v, i) => `${i ? 'L' : 'M'}${i} ${v}`);", 'built from values'],
      ['ui/screens/x/Trend.tsx', "const d = values.map((v, i) => (i ? 'L' : 'M') + i + ' ' + v);", 'built from values'],
      // bars as rects sized from values
      ['ui/screens/x/Trend.tsx', '<rect x={i * 10} y={top - v} width={8} height={v * scale} />', 'rect sized'],
      ['ui/screens/x/Trend.tsx', "canvas.getContext('2d')!.lineTo(x, y);", 'a canvas drawing'],
      ['ui/screens/x/Trend.tsx', 'const shape = new Path2D();', 'a canvas path'],
      ['ui/screens/x/Trend.tsx', "import uPlot from 'uplot';", 'chart library outside'],
      ['ui/screens/x/Trend.tsx', "const Lazy = lazy(() => import('uplot'));", 'chart library outside'],
      // another chart library, also inside ui/charts and as a lazy import
      ['ui/screens/x/Trend.tsx', "import { LineChart, Line } from 'recharts';", 'another chart library'],
      ['ui/screens/x/Trend.tsx', "import { Line } from 'react-chartjs-2';", 'another chart library'],
      ['ui/charts/Trend.tsx', "import * as d3 from 'd3-shape';", 'another chart library'],
      ['ui/screens/x/Trend.tsx', "const Plot = lazy(() => import('@nivo/line'));", 'another chart library'],
      ['ui/screens/x/Trend.tsx', "import { Sparkline } from '../../charts/Sparkline';", 'instead of `Chart`'],
      ['ui/screens/x/Trend.tsx', "import { Sparkline } from '../../charts/Sparkline.tsx';", 'instead of `Chart`'],
      ['ui/screens/x/Trend.tsx', "const Small = lazy(() => import('../../charts/Sparkline'));", 'instead of `Chart`'],
      ['ui/screens/x/Trend.tsx', "const Plot = lazy(() => import('../../charts/UPlotChart'));", 'instead of `Chart`'],
      ['ui/screens/x/Trend.tsx', '<Chart id="trend" fullSpark {...props} />', 'small form'],
      ['ui/charts/Sparkline.tsx', '<svg viewBox="0 0 120 32" width={120} height={32}>', 'size in pixels'],
      // an accepted place takes no other place with it, and no other drawing of its own file
      ['ui/screens/timeline/Other.tsx', 'path: `M${x1},${y1} H${x2}`', 'built from values'],
      [
        'ui/screens/timeline/TimelineScreen.tsx',
        'path: `M${x1},${y1} H${bend} V${y2} H${x2}`\nconst trend = `M${0} ${first} L${1} ${second}`;',
        'built from values',
      ],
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
    expect(
      offences(
        'ui/screens/timeline/TimelineScreen.tsx',
        'path: `M${x1},${y1} H${bend} V${y2} H${x2}`\n<path d={`M${arrow.tip.x},${arrow.tip.y} l-6,-4 v8 z`} />',
      ),
    ).toEqual([]);
    // what looks alike and draws nothing: an ID, a duration, a date and time, a fixed rect, a plural
    const alike = [
      'const key = `c${node.entry.row.session_id}`;',
      'const key = `v ${item.vm_id}`;',
      'return `${minutes}m ${seconds % 60}s`;',
      'const at = `${day}T${time}`;',
      '<rect x="1" y="1" width={12} height={14} rx="2" />',
      "const word = count === 1 ? 'h' : 'hours';",
    ];
    for (const text of alike) expect(offences('ui/screens/x/Trend.tsx', text), text).toEqual([]);
  });
});
