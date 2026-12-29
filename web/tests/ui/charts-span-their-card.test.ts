// U-WEB-chart-rule (CONTRIBUTING.md "Every chart spans its card", ADR-3670): every chart of a time series is drawn with
// the shared `Chart` (`ui/charts`) or `LineChart` (`ui/calm/LineChart.tsx`), which span the content width of their card
// at every viewport width and name their scale (the shared chart's narrow drawing its value range above and its time
// range below, `LineChart` its values at its left and its labels below). A guard over `web/src` against the forms a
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
//
// What a caller imposes on a chart is read from the parsed tree of each file (`callerOffences`, ADR-3670 point 13).
// Every value is read as the list of all values it may have (`values`): a number, a text or an object literal, also
// through a constant of its own scope (`constantOf`: the nearest block, function or file that declares the name, in
// any order), on both sides of a condition, as the property of an object literal or the element of an array literal,
// every text a template or a `+` may give, and of a call, `&&`, `||`, `??` or any other form each of its parts and all
// of them together: a call never excuses. An expression with more alternatives or deeper than it reads, or a chart
// whose values take more steps than one budget, is reported as one it cannot judge. It fails on every use of `<Chart>`
// and `<LineChart>` in `web/src` with a height lower than the rule allows (`LEAST_HEIGHT`), or inside an element of
// the same file with a fixed width or a maximum width below 18 rem in its classes or its style. ADR-3670 point 13
// holds the complete list of the forms it reads, each with a fixture below; every other form is for the review.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import ts from 'typescript';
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

/** The least height a caller may give a chart, in CSS pixels: the wide plot of `Chart` (`ChartProps.height`, at least the
 *  compact overview's `OVERVIEW_HEIGHT`; below 861 px its drawing has its own height) and `LineChart` at every width
 *  (its own height below `md`). */
const LEAST_HEIGHT: Readonly<Record<string, number>> = { Chart: 80, LineChart: 180 };

/** The least maximum width of a place around a chart: the least width of a cell that holds an open chart, 18 rem. */
const LEAST_WIDTH = 288;
const REM = 16;

/** The maximum widths of Tailwind by name, in rem (`max-w-xs` …). */
const NAMED_WIDTH: Readonly<Record<string, number>> = {
  xs: 20,
  sm: 24,
  md: 28,
  lg: 32,
  xl: 36,
  '2xl': 42,
  '3xl': 48,
  '4xl': 56,
  '5xl': 64,
  '6xl': 72,
  '7xl': 80,
};

/** A length in pixels: a number, or a string in px, rem or em; null for anything else (percent, `calc(…)`). */
function pixels(value: number | string): number | null {
  if (typeof value === 'number') return value;
  const length = /^\s*(\d+(?:\.\d+)?)(px|rem|em)\s*$/.exec(value);
  if (length === null) return null;
  return Number(length[1]) * (length[2] === 'px' ? 1 : REM);
}

/** What a class of Tailwind says of the width (its variant such as `md:` and a leading `!` dropped): a fixed width or a
 *  maximum width with its pixels; null for any other class. */
function widthClass(name: string): { readonly max: boolean; readonly px: number } | null {
  const plain = name.slice(name.lastIndexOf(':') + 1).replace(/^!/, '');
  const scale = /^(max-w|w|size)-(\d+(?:\.\d+)?)$/.exec(plain);
  if (scale !== null) return { max: scale[1] === 'max-w', px: Number(scale[2]) * 4 };
  const px = /^(max-w|w|size)-px$/.exec(plain);
  if (px !== null) return { max: px[1] === 'max-w', px: 1 };
  const arbitrary = /^(max-w|w|size)-\[([^\]]+)\]$/.exec(plain);
  if (arbitrary !== null) {
    const length = pixels(arbitrary[2]!);
    return length === null ? null : { max: arbitrary[1] === 'max-w', px: length };
  }
  const named = /^max-w-(\w+)$/.exec(plain);
  if (named !== null && NAMED_WIDTH[named[1]!] !== undefined) return { max: true, px: NAMED_WIDTH[named[1]!]! * REM };
  return null;
}

/** Whether a width keeps a chart from spanning its card: a fixed one always (it never follows the screen), a maximum one
 *  below `LEAST_WIDTH`. */
const narrow = (width: { readonly max: boolean; readonly px: number }) => !width.max || width.px < LEAST_WIDTH;

const parse = (path: string, text: string): ts.SourceFile =>
  ts.createSourceFile(
    path,
    text,
    ts.ScriptTarget.Latest,
    true,
    path.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
  );

/** Whether a binding (a name, or a pattern that takes names apart) declares `text`. */
function declares(name: ts.BindingName, text: string): boolean {
  if (ts.isIdentifier(name)) return name.text === text;
  const elements: readonly ts.ArrayBindingElement[] = name.elements;
  return elements.some((element) => !ts.isOmittedExpression(element) && declares(element.name, text));
}

/** The initializer of the constant an identifier names in its lexical scope: the nearest block, function or file around
 *  it that declares the name, whatever the order of the declarations; undefined where that declaration is no `const`
 *  of a plain name (a `let`, a parameter, a loop or catch variable) or nothing declares it. */
function constantOf(id: ts.Identifier): ts.Expression | undefined {
  for (let at: ts.Node | undefined = id.parent; at !== undefined; at = at.parent) {
    if (ts.isFunctionLike(at) && at.parameters.some((item) => declares(item.name, id.text))) return undefined;
    if (ts.isCatchClause(at) && at.variableDeclaration !== undefined && declares(at.variableDeclaration.name, id.text))
      return undefined;
    if (
      (ts.isForStatement(at) || ts.isForOfStatement(at) || ts.isForInStatement(at)) &&
      at.initializer !== undefined &&
      ts.isVariableDeclarationList(at.initializer) &&
      at.initializer.declarations.some((declaration) => declares(declaration.name, id.text))
    )
      return undefined;
    const statements =
      ts.isSourceFile(at) || ts.isBlock(at) || ts.isModuleBlock(at) || ts.isCaseClause(at) || ts.isDefaultClause(at)
        ? at.statements
        : [];
    for (const statement of statements) {
      if (!ts.isVariableStatement(statement)) continue;
      const list = statement.declarationList;
      const declaration = list.declarations.find((item) => declares(item.name, id.text));
      if (declaration === undefined) continue;
      const constant = (list.flags & ts.NodeFlags.Const) !== 0 && ts.isIdentifier(declaration.name);
      return constant ? declaration.initializer : undefined;
    }
  }
  return undefined;
}

/** An expression without what does not change its value (`as const`, parentheses, `satisfies`, `!`). */
const unwrap = (node: ts.Expression): ts.Expression =>
  ts.isAsExpression(node) ||
  ts.isParenthesizedExpression(node) ||
  ts.isSatisfiesExpression(node) ||
  ts.isNonNullExpression(node)
    ? unwrap(node.expression)
    : node;

/** The bounds of the reading, each reported where it cuts (`Unjudged`), never passed: how many reads deep a value is
 *  followed (through a constant, a condition, a part, a property, an array made a text …; also a constant behind a
 *  spread or `.join`), how many values one expression may have, and how many steps the reading around one chart may
 *  take (`spend`). Object and array literals spread into each other are bounded by the steps alone. */
const DEPTH = 8;
const ALTERNATIVES = 64;
const STEPS = 10_000;

/** Thrown where an expression is past a bound: its chart is reported, never passed. */
class Unjudged extends Error {}

/** A value an expression may have: a number, a string, or an object or array literal whose properties or elements are
 *  read where it is indexed (`properties`, `items`). */
type Value = number | string | ts.ObjectLiteralExpression | ts.ArrayLiteralExpression;

/** What the reading around one chart shares: the steps left. */
interface Budget {
  steps: number;
}

/** One step of the reading, and one more for each hundred characters of a text (or elements of a list) about to be
 *  built, so that no text grows past the budget; past the last its chart is reported (`Unjudged`). */
function spend(budget: Budget, characters = 0): void {
  budget.steps -= 1 + Math.floor(characters / 100);
  if (budget.steps < 0) throw new Unjudged();
}

/** What stands in a class text for a part that is false, `null`, `undefined` or not readable: a class it touches is
 *  read as if it were not there where it sets a width, and never as a growth (`classWidths`). */
const MARK = '\u0001';

/** Every text the parts may give together: each text of a part with each of the others, joined by `separator`. Every
 *  part is read through `values`, which never gives nothing, and `texts`, which gives at least one text of every
 *  value, so a part never takes the whole text with it; no parts give no text. */
function joined(parts: readonly (readonly string[])[], separator: string, budget: Budget): string[] {
  const [first = [], ...rest] = parts;
  let done = [...first];
  for (const part of rest)
    done = done.flatMap((head) =>
      part.map((tail) => {
        spend(budget, head.length + separator.length + tail.length);
        return head + separator + tail;
      }),
    );
  return done;
}

/** Every value an expression may have in its file: a literal, an object or array literal, a constant of its scope
 *  (`constantOf`), both sides of a condition, the property of an object literal or the element of an array literal it
 *  reads (`W.sm`, `W['sm']`, `W[1]`; each for another key such as `W[size]`), every text a template or a `+` may give
 *  (`texts`), and of any other form (a call, a method, `&&`, `||`, `??`) each part on its own, all parts joined by a
 *  space (the elements of `.join` of an array literal also by its separator, a comma without one) and the empty text.
 *  It never gives nothing: where it reads no value (a prop, a `let`, `undefined`) it gives the empty text, and with
 *  `classes` (a `className`) a mark, so whatever is read as a part of a text always has an alternative (`joined`). With
 *  `classes` any property or element read and the empty result of any other form are a mark too, and every class of a
 *  part of such a form, also of the result of `.join`, touches a mark (so an array literal glued into a class text
 *  gives its elements, and nothing where it is empty). Past `ALTERNATIVES` values it is reported. */
function values(node: ts.Expression, budget: Budget, classes = false, depth = 0): Value[] {
  const found = valuesOf(node, budget, classes, depth);
  if (found.length > ALTERNATIVES) throw new Unjudged();
  return found.length === 0 ? [classes ? MARK : ''] : found;
}

/** `values` before the empty text or a mark stands in for what it cannot read. */
function valuesOf(node: ts.Expression, budget: Budget, classes: boolean, depth: number): Value[] {
  spend(budget);
  const kept = loose(node, budget, classes);
  if (kept !== null) return kept;
  const plain = unwrap(node);
  if (ts.isNumericLiteral(plain)) return [Number(plain.text)];
  if (ts.isStringLiteral(plain) || ts.isNoSubstitutionTemplateLiteral(plain)) return [plain.text];
  if (!classes && (ts.isObjectLiteralExpression(plain) || ts.isArrayLiteralExpression(plain))) return [plain];
  if (depth >= DEPTH) throw new Unjudged();
  const next = (child: ts.Expression) => values(child, budget, classes, depth + 1);
  const read = (part: ts.Node) => next(part as ts.Expression).flatMap((value) => texts(value, budget, depth + 1));
  // the values of all lists, each once
  const either = (...lists: Value[][]): Value[] => [...new Set(lists.flat())];
  if (ts.isConditionalExpression(plain)) return either(next(plain.whenTrue), next(plain.whenFalse));
  // a property of, or an index into, an object or array of the file (`W.sm`, `W[size]`, `W[1]`): the value of a literal
  // key or index, else each. These alone only where every value the receiver may give is such an object or array
  // (`(open ? A : B).lg`); where one is anything else (a text, the empty text of what the guard cannot read, the result
  // of a call, an array read by a name that names no element), the read is also read like every other form below
  // (`cn('w-32', { flex: open }).trim()`, `(open ? 'w-32' : {}).trim()`)
  let held: Value[] = [];
  if (ts.isPropertyAccessExpression(plain) || ts.isElementAccessExpression(plain)) {
    const index = ts.isElementAccessExpression(plain);
    const key = index ? literalText(plain.argumentExpression) : plain.name.text;
    const receiver = values(plain.expression, budget, false, depth + 1);
    // an array is indexed only by a number or what the guard cannot read (`W.length`, `W['join']` name no element)
    const literal = receiver.filter(
      (one): one is ts.ObjectLiteralExpression | ts.ArrayLiteralExpression =>
        typeof one === 'object' && (ts.isObjectLiteralExpression(one) || key === null || /^\d+$/.test(key)),
    );
    const own = literal.flatMap((one) =>
      ts.isObjectLiteralExpression(one) ? properties(one, key, budget, depth + 1) : items(one, key, budget, depth + 1),
    );
    if (literal.length > 0) held = either(...own.map(next), classes ? [MARK] : []);
    if (literal.length === receiver.length) return held;
  }
  if (ts.isIdentifier(plain)) {
    const init = constantOf(plain);
    return init === undefined ? [] : next(init);
  }
  if (ts.isTemplateExpression(plain)) {
    const spans = plain.templateSpans.flatMap((span) => [read(span.expression), [span.literal.text]]);
    return joined([[plain.head.text], ...spans], '', budget);
  }
  if (ts.isBinaryExpression(plain) && plain.operatorToken.kind === ts.SyntaxKind.PlusToken)
    return joined([plain.left, plain.right].map(read), '', budget);
  // every other form (a call, a method, a function, an array, an object with its keys, a spread, `await`), always: each
  // part on its own, all parts joined, and what it gives when it gives nothing (a mark, else the empty text); of a
  // property or element read only what it is read from
  const parts: ts.Node[] = [];
  if (ts.isPropertyAccessExpression(plain) || ts.isElementAccessExpression(plain)) parts.push(plain.expression);
  else ts.forEachChild(plain, (part) => void parts.push(part));
  // in a class every class of a part, and of the result of `.join`, as if a mark touched it: the form may glue to it or
  // change it, so no growth in it excuses anything; its characters are charged before it is copied
  const marked = (value: Value): Value => {
    if (!classes) return value;
    const text = String(value);
    spend(budget, text.length);
    return text.replace(/\S+/g, `$&${MARK}`);
  };
  const found = parts.map((part) => next(part as ts.Expression).map(marked));
  const each = found.map((list) => list.flatMap((value) => texts(value, budget, depth + 1)));
  // `….join(separator)`, also `['join']` and through `!` or parentheses, of an array that is for certain one: also its
  // elements joined by the separator, a comma without one, the empty text where it is no literal (where it is a space,
  // the elements on their own are read above)
  const callee = ts.isCallExpression(plain) ? unwrap(plain.expression) : undefined;
  const join =
    callee !== undefined &&
    ((ts.isPropertyAccessExpression(callee) && callee.name.text === 'join') ||
      (ts.isElementAccessExpression(callee) && literalText(callee.argumentExpression) === 'join'));
  const array = join ? certainly((callee as ts.AccessExpression).expression) : null;
  const [first] = ts.isCallExpression(plain) ? plain.arguments : [];
  const separator = first === undefined ? ',' : (literalText(first) ?? '');
  const glued =
    array !== null && ts.isArrayLiteralExpression(array)
      ? rows(array, budget, depth + 1).flatMap((row) => joined(row.map(read), separator, budget).map(marked))
      : [];
  return either(held, ...found, joined(each, ' ', budget), glued, [classes ? MARK : '']);
}

/** The object or array literal an expression is for certain, decided by its syntax alone: a literal, or a constant of
 *  its scope whose initializer is one, through any `as T` (also `as const`), `satisfies`, `!` and parentheses; null for
 *  anything else (a condition, `??`, `||`, `&&`, a call, a prop, a `let`, `null`). It is asked only after `values` has
 *  read the same expression within its depth, so constants that name each other are reported there first. */
function certainly(node: ts.Expression): ts.ObjectLiteralExpression | ts.ArrayLiteralExpression | null {
  const plain = unwrap(node);
  if (ts.isObjectLiteralExpression(plain) || ts.isArrayLiteralExpression(plain)) return plain;
  const init = ts.isIdentifier(plain) ? constantOf(plain) : undefined;
  return init === undefined ? null : certainly(init);
}

/** What a value gives where JavaScript makes a text of it, never nothing: a number or a text itself, an array literal
 *  the elements of each of its lists (`rows`) joined by commas (each read like a value), and an array or object literal
 *  also the empty text. */
function texts(value: Value, budget: Budget, depth: number): string[] {
  if (typeof value !== 'object') return [String(value)];
  if (depth >= DEPTH) throw new Unjudged();
  if (ts.isObjectLiteralExpression(value)) return [''];
  const each = (item: ts.Expression) =>
    values(item, budget, false, depth + 1).flatMap((one) => texts(one, budget, depth + 1));
  return [...rows(value, budget, depth + 1).flatMap((row) => joined(row.map(each), ',', budget)), ''];
}

/** A text or number a spread may give that is no array, as one element: what a call returns is read like every other
 *  form (`[...Array.of(40)]`, `[...'w-32 p-2'.split(' ')]`). In a class each of its classes touches a mark, like a part
 *  of a call, since what gave it may glue to it or change it (`[...'w-0 flex-1'.split(' ')][0]`; `loose`). */
const LOOSE = new WeakSet<ts.Expression>();
function element(value: string | number): ts.Expression {
  const node =
    typeof value === 'number' ? ts.factory.createNumericLiteral(value) : ts.factory.createStringLiteral(value);
  LOOSE.add(node);
  return node;
}

/** The place of an array behind a spread that is not for certain an array literal, which may not be there: `undefined`,
 *  read like every name the guard cannot read, a mark in a class and else the empty text
 *  (`['120', [...'x'][1], 'px'].join('')`). */
const ABSENT = ts.factory.createIdentifier('undefined');

/** The values of an element `element` made; null for every other node. */
function loose(node: ts.Expression, budget: Budget, classes: boolean): Value[] | null {
  if (!LOOSE.has(node)) return null;
  const { text } = node as ts.LiteralExpression;
  if (!classes) return [ts.isNumericLiteral(node) ? Number(text) : text];
  spend(budget, text.length);
  return [text.replace(/\S+/g, `$&${MARK}`)];
}

/** The lists of elements an array literal may have where all of them are taken (made a text, `.join`): the elements in
 *  their order, and for an array spread into it each array it may be in a list of its own (`[...(c ? A : B)]`), and the
 *  list without the spread where it may be anything else (a text, an object, what the guard cannot read: `[...(c ? A :
 *  '')]`), and with each text or number it may give as one element (`element`); each element and each hundred elements
 *  of a list copied are a step of the budget, and more lists than `ALTERNATIVES` are reported. */
function rows(array: ts.ArrayLiteralExpression, budget: Budget, depth: number): ts.Expression[][] {
  let all: ts.Expression[][] = [[]];
  for (const item of array.elements) {
    spend(budget);
    // an element is added to each list in place, so that a long array is not copied element by element
    if (!ts.isSpreadElement(item)) {
      for (const row of all) row.push(item);
      continue;
    }
    const spread = values(item.expression, budget, false, depth + 1);
    const arrays = spread.filter(
      (one): one is ts.ArrayLiteralExpression => typeof one === 'object' && ts.isArrayLiteralExpression(one),
    );
    const inner = arrays.flatMap((one) => rows(one, budget, depth + 1));
    if (arrays.length < spread.length) inner.push([]);
    for (const one of spread) if (typeof one !== 'object') inner.push([element(one)]);
    all = all.flatMap((row) =>
      inner.map((choice) => {
        spend(budget, row.length + choice.length);
        return [...row, ...choice];
      }),
    );
    if (all.length > ALTERNATIVES) throw new Unjudged();
  }
  return all;
}

/** The object and array literals an expression may stand for (`values`), and the object literals alone. */
const literals = (node: ts.Expression, budget: Budget, depth = 0) =>
  values(node, budget, false, depth).flatMap((value) => (typeof value === 'object' ? [value] : []));
const objects = (node: ts.Expression, budget: Budget, depth = 0): ts.ObjectLiteralExpression[] =>
  literals(node, budget, depth).filter(ts.isObjectLiteralExpression);

/** The elements of an array literal: the one at a literal index before the first spread, else each, with the elements
 *  of an array spread into it each on its own and each text or number a spread may give as one (`element`), and behind
 *  a spread that is not for certain an array literal also the place that may not be there (`ABSENT`); each element is a
 *  step of the budget. */
function items(array: ts.ArrayLiteralExpression, index: string | null, budget: Budget, depth: number): ts.Expression[] {
  const first = array.elements.findIndex(ts.isSpreadElement);
  const placed = index !== null && (first < 0 || Number(index) < first);
  return array.elements.flatMap((item, at) => {
    spend(budget);
    if (placed && String(at) !== index) return [];
    if (!ts.isSpreadElement(item)) return [item];
    const inner = values(item.expression, budget, false, depth + 1).flatMap((one) =>
      typeof one !== 'object'
        ? [element(one)]
        : ts.isArrayLiteralExpression(one)
          ? items(one, null, budget, depth + 1)
          : [],
    );
    const sure = certainly(item.expression);
    return sure !== null && ts.isArrayLiteralExpression(sure) ? inner : [...inner, ABSENT];
  });
}

/** The text of a literal key, index or separator (`'sm'`, `0`, `('-')`), through what does not change its value; null
 *  for anything else. */
function literalText(node: ts.Node): string | null {
  const plain = unwrap(node as ts.Expression);
  return ts.isStringLiteral(plain) || ts.isNumericLiteral(plain) || ts.isNoSubstitutionTemplateLiteral(plain)
    ? plain.text
    : null;
}

/** The name a property is written with: a plain, quoted or numeric key, or a computed key that is a literal (a
 *  computed key that is no literal, `[key]`, names no property the guard knows). */
const keyOf = (name: ts.PropertyName): string | null =>
  ts.isIdentifier(name) ? name.text : literalText(ts.isComputedPropertyName(name) ? name.expression : name);

/** A property of an object literal: the expressions it may have, and whether it is there for certain. */
interface Field {
  readonly found: readonly ts.Expression[];
  readonly certain: boolean;
}

/** The properties of an object literal by name, in the order of the source and with every object spread into it: one
 *  there for certain replaces the earlier ones of its name (`{ ...BASE, lg: 'w-full' }`); a property of a spread is
 *  there for certain only where the spread is for certain one object (`certainly`), so any other spread, and a
 *  computed key that is no literal (under a name of its own), only add. Each property it looks at is a step of the
 *  budget, so that spreads repeated in spreads end. */
function fields(object: ts.ObjectLiteralExpression, budget: Budget, depth = 0): Map<string, Field> {
  const all = new Map<string, Field>();
  const put = (name: string, field: Field) => {
    const before = all.get(name);
    const added = { found: [...(before?.found ?? []), ...field.found], certain: before?.certain ?? false };
    all.set(name, field.certain ? field : added);
  };
  object.properties.forEach((property, at) => {
    spend(budget);
    if (ts.isPropertyAssignment(property) || ts.isShorthandPropertyAssignment(property)) {
      const name = keyOf(property.name);
      const value = ts.isPropertyAssignment(property) ? property.initializer : property.name;
      put(name ?? `\0${at}`, { found: [value], certain: name !== null });
      return;
    }
    if (!ts.isSpreadAssignment(property)) return;
    const spread = objects(property.expression, budget, depth + 1);
    const sole = certainly(property.expression) !== null;
    for (const inner of spread)
      for (const [name, field] of fields(inner, budget, depth + 1))
        put(name, { found: field.found, certain: sole && field.certain });
  });
  return all;
}

/** The values of the property `name` of an object literal (null: of every property), as `fields` leaves them. */
const properties = (object: ts.ObjectLiteralExpression, name: string | null, budget: Budget, depth = 0) =>
  [...fields(object, budget, depth)].flatMap(([key, { found }]) => (name === null || key === name ? found : []));

/** The expressions an element gives its attribute `name`: the attribute itself and the property of every object that
 *  may be spread into it. */
function attribute(element: ts.JsxOpeningLikeElement, name: string, budget: Budget): ts.Expression[] {
  return element.attributes.properties.flatMap((item) => {
    if (ts.isJsxAttribute(item) && item.name.getText() === name && item.initializer !== undefined) {
      const init = item.initializer;
      if (ts.isStringLiteral(init)) return [init];
      return ts.isJsxExpression(init) && init.expression !== undefined ? [init.expression] : [];
    }
    if (ts.isJsxSpreadAttribute(item))
      return objects(item.expression, budget).flatMap((object) => properties(object, name, budget));
    return [];
  });
}

/** The lengths in pixels the values of an expression may give (`values`, `pixels`), each with its text without the
 *  spaces around it: React writes a number with `px` and makes a text of anything else, so an object or array literal
 *  gives what `texts` reads of it (`width: ['120px']` is 120 px); more different texts than `ALTERNATIVES` are reported. */
function lengths(node: ts.Expression, budget: Budget): { readonly text: string; readonly px: number }[] {
  const all = values(node, budget).flatMap((value) => (typeof value === 'object' ? texts(value, budget, 1) : [value]));
  const each = new Set(all);
  if (each.size > ALTERNATIVES) throw new Unjudged();
  return [...each].flatMap((value) => {
    const px = pixels(value);
    return px === null ? [] : [{ text: String(value).trim(), px }];
  });
}

/** The classes that let a flex item grow into the rest of its line. */
const GROW = /^(?:flex-1|grow|flex-grow)$/;

/** A width an element sets, with what names it (a class, or a property of its style). */
interface Width {
  readonly what: string;
  readonly max: boolean;
  readonly px: number;
}

/** The widths one class string sets, each with its class: `w-0` beside `flex-1`, `grow` or `flex-grow` of the same
 *  variant in the same string lets the element fill the rest of its line and sets none. A class touching a mark is
 *  never a growth, and sets the width of every class it may be: each mark in it either nothing or a space (each such
 *  class a step of the budget). The characters of the text, and of each class it may be, are charged before they are
 *  copied. */
function classWidths(text: string, budget: Budget): Width[] {
  spend(budget, text.length);
  const names = text.split(/\s+/);
  const plain = (name: string) => name.slice(name.lastIndexOf(':') + 1).replace(/^!/, '');
  const variant = (name: string) => name.slice(0, name.lastIndexOf(':') + 1);
  const growing = new Set(names.filter((name) => GROW.test(plain(name))).map(variant));
  return names.flatMap((marked) => {
    const pieces = marked.split(MARK);
    const cut = new Set<string>();
    for (let from = 0; from < pieces.length; from += 1) {
      let name = '';
      for (const piece of pieces.slice(from)) {
        spend(budget, name.length + piece.length);
        name += piece;
        cut.add(name);
      }
    }
    return [...cut].flatMap((name) => {
      if (plain(name) === 'w-0' && growing.has(variant(name))) return [];
      const width = widthClass(name);
      return width === null ? [] : [{ what: name, ...width }];
    });
  });
}

/** The widths an element may set in its classes and its style, each with what names it: every class string its
 *  `className` or `class` may give is judged on its own (`values` with `classes`). */
function widths(element: ts.JsxOpeningLikeElement, budget: Budget): Width[] {
  const classes = [...attribute(element, 'className', budget), ...attribute(element, 'class', budget)]
    .flatMap((value) => values(value, budget, true).map(String))
    .flatMap((text) => classWidths(text, budget));
  const styles = attribute(element, 'style', budget)
    .flatMap((value) => objects(value, budget))
    .flatMap((object) =>
      (['width', 'maxWidth'] as const).flatMap((name) =>
        properties(object, name, budget)
          .flatMap((value) => lengths(value, budget))
          .map(({ text, px }) => ({ what: `${name}: ${text}`, max: name === 'maxWidth', px })),
      ),
    );
  return [...classes, ...styles];
}

/** The elements of the same file a JSX element stands in, from the inside out: its parent elements, also through a
 *  callback or a prop that takes it. */
function enclosing(node: ts.Node): ts.JsxOpeningLikeElement[] {
  const found: ts.JsxOpeningLikeElement[] = [];
  // the element itself: `<Chart>…</Chart>` is a JsxElement around its opening element
  const self = ts.isJsxOpeningElement(node) ? node.parent : node;
  for (let at: ts.Node | undefined = self.parent; at !== undefined; at = at.parent) {
    if (ts.isJsxElement(at)) found.push(at.openingElement);
    else if (ts.isJsxSelfClosingElement(at)) found.push(at);
  }
  return found;
}

/** What a caller imposes on a chart in the file at `path` (relative to `web/src`) of content `text`: a height lower than
 *  the rule allows, and a place of the same file with a fixed width or a maximum width below 18 rem (module comment). */
function callerOffences(path: string, text: string): string[] {
  if (!/<(?:Line)?Chart\b/.test(text)) return [];
  const file = parse(path, text);
  const found = new Set<string>();
  const visit = (node: ts.Node) => {
    if (
      (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) &&
      ts.isIdentifier(node.tagName) &&
      LEAST_HEIGHT[node.tagName.text] !== undefined
    ) {
      const name = node.tagName.text;
      const line = file.getLineAndCharacterOfPosition(node.getStart(file)).line + 1;
      // the values around one chart share one budget; what is past a bound is reported, never passed (`Unjudged`)
      const budget: Budget = { steps: STEPS };
      const judged = <T>(read: () => T[], what: string): T[] => {
        try {
          return read();
        } catch (error) {
          if (!(error instanceof Unjudged)) throw error;
          found.add(`${path}:${line}: <${name}> ${what} the guard cannot judge: write it plainer`);
          return [];
        }
      };
      const heights = judged(
        () => attribute(node, 'height', budget).flatMap((value) => lengths(value, budget)),
        'is given a height',
      );
      for (const { px } of heights)
        if (px < LEAST_HEIGHT[name]!)
          found.add(`${path}:${line}: <${name}> is given a height of ${px} px, lower than ${LEAST_HEIGHT[name]} px`);
      for (const outer of enclosing(node))
        for (const width of judged(() => widths(outer, budget), 'stands in an element with a width').filter(narrow))
          found.add(
            `${path}:${line}: <${name}> stands in an element of ${width.max ? 'a maximum' : 'a fixed'} width (${width.what})`,
          );
    }
    ts.forEachChild(node, visit);
  };
  visit(file);
  return [...found];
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

  it('gives no chart of web/src a height or a place of its file below the rule', () => {
    const found = sources().flatMap(({ path, text }) => callerOffences(path, text));
    expect(found, 'a chart made lower or narrower by its caller: see ADR-3670 point 13').toEqual([]);
  });

  it('fails on what a caller imposes, and not on what only looks alike', () => {
    const path = 'ui/screens/x/Trend.tsx';
    // a balanced choice of 2^levels heights from 200 px, each another
    const choice = (levels: number, at = 0): string =>
      levels === 0
        ? String(200 + at)
        : `(c${levels} ? ${choice(levels - 1, 2 * at)} : ${choice(levels - 1, 2 * at + 1)})`;
    // `count` objects, each spreading the one before `times` times, the last spread `times` times into a chart of 200 px
    const spreads = (count: number, times: number) =>
      [...Array(count).keys()]
        .map((at) => `const S${at + 1} = { ${Array<string>(times).fill(`...S${at}`).join(', ')} };`)
        .concat('const S0 = { height: 200 };', `<Chart id="t" ${`{...S${count}} `.repeat(times)}/>`)
        .join('\n');
    // `count` constants, each naming the one before, the first 40 px
    const constants = (count: number) =>
      [...Array(count).keys()]
        .map((at) => (at === 0 ? 'const A1 = 40;' : `const A${at + 1} = A${at};`))
        .concat(`<Chart id="t" height={A${count}} />`)
        .join('\n');
    // `count` heights read at any index, 40 px and then each another above 80 px; `count` elements of 40 px read through
    // a constant at any index (each element and each value read a step)
    const heights = (count: number) =>
      `const W = [${[...Array(count).keys()].map((at) => (at === 0 ? 40 : 80 + at)).join(', ')}];\n<Chart id="t" height={W[i]} />`;
    const elements = (count: number) =>
      `const W = [${'40, '.repeat(count)}];\nconst H = W[i];\n<Chart id="t" height={H} />`;
    // arrays nested `depth` deep in a template, and `count` choices of two in one template
    const nestedArrays = (depth: number) =>
      `<div style={{ width: \`\${${'['.repeat(depth)}120${']'.repeat(depth)}}px\` }}><Chart id="t" /></div>`;
    // an array made the text of a style width; `count` spreads of two empty arrays each before `120px` in a style width
    const inText = (array: string) => `<div style={{ width: \`\${${array}}px\` }}><Chart id="t" /></div>`;
    // `count` constants, each naming the one before, the first an element read at any index of an array with `spread`
    const indexed = (count: number, spread: string) =>
      [...Array(count).keys()]
        .map((at) => (at === 0 ? 'const K1 = W[i];' : `const K${at + 1} = K${at};`))
        .concat('const S = [40];', `const W = [${spread}];`, `<Chart id="t" height={K${count}} />`)
        .join('\n');
    const spreadChoices = (count: number) =>
      `<div style={{ width: [${'...(c ? [] : []), '.repeat(count)}'120px'] }}><Chart id="t" /></div>`;
    // an array as a style value whose one element is a property of `count` widths read at any key: `count` + 1 texts
    const keyed = (count: number) =>
      `const W = { ${[...Array(count).keys()].map((at) => `k${at}: '${at === 0 ? '120px' : `${at}%`}'`).join(', ')} };\n<div style={{ width: [W[k]] }}><Chart id="t" /></div>`;
    const choices = (count: number) =>
      `<div className={\`w-32 ${[...Array(count).keys()].map((at) => `\${c${at} ? 'p-1' : 'p-2'}`).join(' ')}\`}><Chart id="t" /></div>`;
    const offenders: readonly (readonly [string, string])[] = [
      // a fixed wrapper, in a class (also with a variant, in a template, a condition or a constant) and in a style
      ['<div className="w-[120px]"><Chart id="t" {...props} /></div>', 'a fixed width (w-[120px])'],
      ['<div className="flex md:w-48"><Chart id="t" {...props} /></div>', 'a fixed width (md:w-48)'],
      ['<div className="size-32"><Chart id="t" {...props} /></div>', 'a fixed width (size-32)'],
      ['<div style={{ width: 120 }}><Chart id="t" {...props} /></div>', 'a fixed width (width: 120)'],
      [
        "const NARROW = 'w-32';\n<ul className={`flex ${open ? NARROW : ''}`}>{rows.map((row) => <li><Chart id={row} /></li>)}</ul>",
        'a fixed width (w-32)',
      ],
      // a maximum width below 18 rem
      [
        '<div className="max-w-40"><LineChart title="t" series={[]} xLabels={[]} /></div>',
        'a maximum width (max-w-40)',
      ],
      ['<div className="max-w-[12rem]"><LineChart title="t" series={[]} xLabels={[]} /></div>', 'max-w-[12rem]'],
      [
        '<div style={{ maxWidth: \'200px\' }}><LineChart title="t" series={[]} xLabels={[]} /></div>',
        'maxWidth: 200px',
      ],
      // a prop that takes the chart: the element that gets it encloses it
      ['<Card className="w-60" body={<Chart id="t" {...props} />} />', 'a fixed width (w-60)'],
      // a height lower than the rule: a number, a constant, an object spread into the chart
      ['<LineChart title="t" series={[]} xLabels={[]} height={32} />', 'height of 32 px, lower than 180 px'],
      ['const LOW = 120;\n<LineChart title="t" series={[]} xLabels={[]} height={LOW} />', 'height of 120 px'],
      ['<Chart id="t" height={LOW} />;\nconst LOW = 40;', 'height of 40 px'],
      ['<Chart id="t" height={40} {...props} />', 'height of 40 px, lower than 80 px'],
      ['const SMALL = { height: 48, compact: true } as const;\n<Chart id="t" {...SMALL} />', 'height of 48 px'],
      // either side of a condition: the low or narrow one is found
      ['<LineChart title="t" series={[]} xLabels={[]} height={compact ? 40 : 200} />', 'height of 40 px'],
      ['<div style={{ width: wide ? \'100%\' : 120 }}><Chart id="t" {...props} /></div>', 'a fixed width (width: 120)'],
      // `w-px` in the attribute `class`, a fixed width in rem
      ['<div class="w-px"><Chart id="t" {...props} /></div>', 'a fixed width (w-px)'],
      [
        '<div className="w-[10rem]"><LineChart title="t" series={[]} xLabels={[]} /></div>',
        'a fixed width (w-[10rem])',
      ],
      // `w-0` alone, or beside a growth of another variant, keeps the chart at no width
      ['<div className="w-0"><Chart id="t" {...props} /></div>', 'a fixed width (w-0)'],
      ['<div className="w-0 md:flex-1"><Chart id="t" {...props} /></div>', 'a fixed width (w-0)'],
      // each class string a condition may give is judged on its own: `w-0` where the growth is not chosen
      ["<div className={grow ? 'flex-1' : 'w-0'}><Chart id=\"t\" {...props} /></div>", 'a fixed width (w-0)'],
      ["<div className={`w-0 ${grow ? 'flex-1' : ''}`}><Chart id=\"t\" {...props} /></div>", 'a fixed width (w-0)'],
      ["<div className={cn('w-0', grow && 'flex-1')}><Chart id=\"t\" {...props} /></div>", 'a fixed width (w-0)'],
      ["<div className={'w-0 ' + (grow ? 'flex-1' : '')}><Chart id=\"t\" {...props} /></div>", 'a fixed width (w-0)'],
      // a call never excuses: each part on its own, also one the guard cannot read, also a function of the file that
      // shares the name of `cn`, and a growth in another part (a false alarm: write such classes as one text, outside)
      ["<div className={cn(open && 'w-0', grow && 'flex-1')}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      ["<div className={cn('w-0', 'flex-1')}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      // every class of a part of a call is judged as if a mark touched it: no growth in it, before or after `w-0`,
      // excuses anything, as the call may glue to it or change it
      ["<div className={cn('w-0 flex-1', open && 'p-2')}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      ["<div className={cn('flex-1 w-0', open && 'p-2')}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      ["<div className={'flex-1 w-0'.replace('flex-1', 'p-2')}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      ["<div className={'w-0 flex-1'.concat('0')}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      ["<div className={'w-0 flex-1'.replace('flex-1', 'p-2')}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      [
        "const f = (a: string) => a + '0';\n<div className={f('w-0 flex-1')}><Chart id=\"t\" /></div>",
        'a fixed width (w-0)',
      ],
      [
        "const A = function cn(...xs: string[]): any {\n  if (xs.length) return xs[0];\n  return <div className={cn('w-0', 'flex-1')}><Chart id=\"t\" /></div>;\n};",
        'a fixed width (w-0)',
      ],
      [
        "<div className={cn(open && 'w-32', open ? undefined : 'p-2')}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      ["<div className={cn(open && 'w-32', open ? extra : 'p-2')}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      // `&&`, `??` and `||` like every other form: each side on its own; through `satisfies` and `!`
      ['<Chart id="t" height={compact && 40} {...props} />', 'height of 40 px'],
      ['<Chart id="t" height={custom ?? 40} {...props} />', 'height of 40 px'],
      ['<Chart id="t" height={custom || 40} {...props} />', 'height of 40 px'],
      ['const LOW = 40 satisfies number;\n<Chart id="t" height={LOW!} />', 'height of 40 px'],
      // a leading `!`, a width in em, a class and a style given by an object spread into the element
      ['<div className="!w-32"><Chart id="t" {...props} /></div>', 'a fixed width (!w-32)'],
      ['<div className="w-[8em]"><Chart id="t" {...props} /></div>', 'a fixed width (w-[8em])'],
      ['<div {...{ className: \'w-32\' }}><Chart id="t" /></div>', 'a fixed width (w-32)'],
      ['<div {...{ style: { width: 120 } }}><Chart id="t" /></div>', 'a fixed width (width: 120)'],
      // a class name as the key of an object, and what a function of the file returns where a class is asked for
      ["<div className={cn('flex', { 'w-32': narrow })}><Chart id=\"t\" {...props} /></div>", 'a fixed width (w-32)'],
      [
        "const look = (open: boolean) => (open ? 'w-32' : 'w-full');\n<div className={look(open)}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      [
        "const look = function (open: boolean) {\n  return open ? 'w-32' : 'w-full';\n};\n<div className={look(open)}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      ["<div className={cn('flex', (() => 'w-32')())}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      // an index into, or a property of, a constant object or array of the file: each of its values, for a literal key
      // or index that one
      [
        "<div className={cn('flex', W[i])}><Chart id=\"t\" /></div>;\nconst W = ['w-32', 'w-full'] as const;",
        'a fixed width (w-32)',
      ],
      [
        "const W = { sm: 'w-32', lg: 'w-full' };\n<div className={cn('flex', W[size])}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      [
        "const W = { sm: 'w-32', lg: 'w-full' };\n<div className={W['sm']}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      // a property spread in after another of its name replaces it; one spread under a condition only adds
      [
        "const BASE = { lg: 'w-32' };\nconst W = { lg: 'w-full', ...BASE };\n<div className={W.lg}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      [
        "const BASE = { lg: 'w-32' };\nconst W = { lg: 'w-full', ...BASE };\n<div className={W['lg']}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      [
        "const W = { lg: 'w-32', ...(wide ? { lg: 'w-full' } : {}) };\n<div className={W.lg}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      // a spread that is not by its syntax one object for certain only adds, also where part of it can be read
      ['<Chart id="t" {...{ height: 40, ...(custom ?? { height: 200 }) }} />', 'height of 40 px'],
      ['const BIG = tall ? { height: 200 } : null;\n<Chart id="t" {...{ height: 40, ...BIG }} />', 'height of 40 px'],
      [
        "const W = { lg: 'w-32', ...(props.extra ?? { lg: 'w-full' }) };\n<div className={W.lg}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      [
        "const EXTRA = wide ? { lg: 'w-full' } : undefined;\nconst W = { lg: 'w-32', ...EXTRA };\n<div className={W.lg}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      [
        '<div style={{ width: 120, ...(props.s || { width: \'100%\' }) }}><Chart id="t" /></div>',
        'a fixed width (width: 120)',
      ],
      // an array spread into an array gives its elements each on its own
      [
        "const R = ['w-0', 'flex-1'];\nconst W = [...R];\n<div className={W[0]}><Chart id=\"t\" /></div>",
        'a fixed width (w-0)',
      ],
      // what a call, a method, an object or a read the guard cannot hold (`W['at']`) gives: each part on its own (`w-0`
      // without its growth, `w-` glued to `32`), all parts joined (`w-32` after a space where the text is glued on) and
      // nothing (a mark, the empty text in a style); the elements of `.join` also by its literal separator, also of a
      // constant array, through parentheses or `!` and as `['join']`
      ["const G = () => ['w-0', 'flex-1'];\n<div className={G()[0]}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      ["const W = ['w-32', 'w-full'];\n<div className={W['at'](0)}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ["<div className={'w-' + ' '.trim() + '32'}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ["<div className={'w-0 ' + 'flex-1'.toUpperCase()}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      ['<div style={{ width: `120${[].join()}px` }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      ['<div style={{ width: `120${[null].join()}px` }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      ['<div style={{ width: pick(\'120px\') }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      ['<div style={{ width: (() => 120)() }}><Chart id="t" /></div>', 'a fixed width (width: 120)'],
      ['<div style={{ width: (120).toFixed() }}><Chart id="t" /></div>', 'a fixed width (width: 120)'],
      // an array made a text gives its elements joined by commas and also nothing, an object also nothing (where
      // JavaScript writes `[object Object]`, a false alarm)
      ['<div style={{ width: \'120px\' + [[]] }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      ['<div style={{ width: `${[]}120px` }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      ["<div style={{ width: '120' + [] + 'px' }}><Chart id=\"t\" /></div>", 'a fixed width (width: 120px)'],
      ['<div style={{ width: `${[120]}px` }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      ['<div style={{ width: `${{}}120px` }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      ['<div className={\'w-\' + [32]}><Chart id="t" /></div>', 'a fixed width (w-32)'],
      ["const A = ['w', 32];\n<div className={A.join('-')}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ["<div className={(['w', 32].join)('-')}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ["<div className={['w', 32].join!('-')}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ["<div className={['w', 32]['join']('-')}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      // a key, an index, a separator and the receiver of `.join` through parentheses or `as`
      ["<div className={['w', 32][('join')]('-')}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ["<div className={['w', 32].join(('-'))}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ["<div className={(['w', 32] as any).join('-')}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ['<Chart id="t" {...{ [(\'height\')]: 40 }} />', 'height of 40 px'],
      ["<div className={cn('w-', open && 'p-2') + '32'}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ["<div className={cn({ 'w-': grow, p: open }) + '32'}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ["<div className={`pre-${ext('p-2', 'w-32')}`}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ["<div className={['w', 32].join('-')}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ['<div className={[\'w-\', 32].join(sep)}><Chart id="t" /></div>', 'a fixed width (w-32)'],
      ["<div className={['w-0 flex-', 1, open && ' p-2'].join('')}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      // the result of `.join` is marked like that of every other call: a growth in it excuses nothing
      ["<div className={['w-', '0 flex-1'].join('')}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      // a part of a text the guard cannot read is the empty text outside a class: it never takes the text with it
      ['let x = \'\';\n<div style={{ width: `120${x}px` }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      [
        "let x = '';\n<div style={{ width: '120' + x + 'px' }}><Chart id=\"t\" /></div>",
        'a fixed width (width: 120px)',
      ],
      [
        'const G = { get s() { return \'\'; } };\n<div style={{ width: `120${G.s}px` }}><Chart id="t" /></div>',
        'a fixed width (width: 120px)',
      ],
      [
        "<div style={{ width: [120, undefined, 'px'].join('') }}><Chart id=\"t\" /></div>",
        'a fixed width (width: 120px)',
      ],
      ["<div style={{ width: ['120', 'px'].join('') }}><Chart id=\"t\" /></div>", 'a fixed width (width: 120px)'],
      ['<div style={{ width: [\'120px\'].find(Boolean) }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      // a read of a receiver that may be anything else than an object or array literal is also read like every other
      // form: the objects a call passes through never hide what else it gives
      ["<div className={cn('w-32', { 'p-2': open }).trim()}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      [
        "<div className={clsx('w-0', { 'p-2': open }).replace('x', 'y')}><Chart id=\"t\" /></div>",
        'a fixed width (w-0)',
      ],
      [
        '<div className={cn(\'w-32\', props.extra, { flex: open }).trim()}><Chart id="t" /></div>',
        'a fixed width (w-32)',
      ],
      ['<div className={String([\'w-0\', {}][i]).trim()}><Chart id="t" /></div>', 'a fixed width (w-0)'],
      ['<div className={(c ? \'w-32\' : {}).trim()}><Chart id="t" /></div>', 'a fixed width (w-32)'],
      [
        '<div style={{ width: pick(\'120px\', { a: 1 }).trim() }}><Chart id="t" /></div>',
        'a fixed width (width: 120px)',
      ],
      ['<Chart id="t" height={(c ? { h: 40 } : props.x).h} />', 'height of 40 px'],
      // a spread that may be an array or anything else gives the list without it too
      [
        "<div style={{ width: `${[120, ...(c ? ['x'] : '')]}px` }}><Chart id=\"t\" /></div>",
        'a fixed width (width: 120px)',
      ],
      ["<div style={{ width: ['120', ...(c ? ['x'] : y), 'px'].join('') }}><Chart id=\"t\" /></div>", 'width: 120px'],
      ['<div style={{ width: `${[120, ...(c ? [] : {})]}px` }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      // what a call returns, spread into an array, gives its values as elements
      ['<Chart id="t" height={[...Array.of(40)][0]} />', 'height of 40 px'],
      ['<div style={{ width: `${[...Array.of(120)]}px` }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      ["<div style={{ width: [...Array.of('120px')].join('') }}><Chart id=\"t\" /></div>", 'width: 120px'],
      ["<div className={[...'w-32 p-2'.split(' ')][0]}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      // in a class each class of such an element touches a mark, and a place behind such a spread may not be there
      ["<div className={[...'w-0 flex-1'.split(' ')][0]}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      ["<div className={[...'flex-1 w-0'.split(' ')][1]}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      ["<div className={[...cn('w-0 flex-1', open && 'p-2')][0]}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      ["<div style={{ width: ['120', [...'x'][1], 'px'].join('') }}><Chart id=\"t\" /></div>", 'width: 120px'],
      [
        "const a = { __proto__: [] } as any;\n<div style={{ width: ['120', ['x', ...a][1], 'px'].join('') }}><Chart id=\"t\" /></div>",
        'width: 120px',
      ],
      // an array as a style value is a text to React, and each array a spread may be gives a list of its own
      ['<div style={{ width: [\'120px\'] as any }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      [
        '<div style={{ width: `${[...(c ? [120] : [120])]}px` }}><Chart id="t" /></div>',
        'a fixed width (width: 120px)',
      ],
      ['<div style={{ width: `${[...[], 120]}px` }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      ['<div style={{ width: `${[120, ...props.x]}px` }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      [
        "const W = [...['p-2', 'w-32'], 'w-full'];\n<div className={W[1]}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      ["const W = ['p-2', ...[], 'w-32'];\n<div className={W[1]}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ['const S = [40, 200];\nconst W = [...S];\n<Chart id="t" height={W[i]} />', 'height of 40 px'],
      // a separator the guard cannot read is the empty text, and so is the empty result of a call outside a class
      ["<div style={{ width: ['120', 'px'].join(sep) }}><Chart id=\"t\" /></div>", 'a fixed width (width: 120px)'],
      ['<div style={{ width: `120${\' \'.trim()}px` }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      // a part glued into a template or a `+` that is false, not readable or no text is a mark: the class it touches
      // sets its width and is no growth
      ['<div className={`w-0 flex-1${open && \' p-2\'}`}><Chart id="t" /></div>', 'a fixed width (w-0)'],
      ['<div className={`w-0 flex-1${x}`}><Chart id="t" /></div>', 'a fixed width (w-0)'],
      ['<div className={`w-0 flex-1${{}}`}><Chart id="t" /></div>', 'a fixed width (w-0)'],
      ['<div className={`w-32${size}`}><Chart id="t" /></div>', 'a fixed width (w-32)'],
      ['<div className={`w-32${size}w-full`}><Chart id="t" /></div>', 'a fixed width (w-32)'],
      [
        'const W = { ...(wide ? { lg: \' p-2\' } : {}) };\n<div className={`w-0 flex-1${W.lg}`}><Chart id="t" /></div>',
        'a fixed width (w-0)',
      ],
      // a thousand elements joined by a separator of 600,000 characters: the length of a text is charged before it is
      // built
      [
        `<div className={[${'0, '.repeat(1000)}].join('${'x'.repeat(600_000)}')}><Chart id="t" /></div>`,
        'stands in an element with a width the guard cannot judge',
      ],
      // one class of 600,000 characters in a call: each class a class with marks may be is charged by its length
      [`<div className={cn('${'x'.repeat(600_000)}')}><Chart id="t" /></div>`, 'with a width the guard cannot judge'],
      // a class of three hundred marks may be 45,000 classes: each is a step of the budget
      [`<div className={\`${'${x}'.repeat(300)}\`}><Chart id="t" /></div>`, 'with a width the guard cannot judge'],
      // an array of a thousand spreads of a thousand elements: each element is a step of the budget
      [
        [
          `const R = [${'200, '.repeat(1000)}];`,
          `const W = [${'...R, '.repeat(1000)}];`,
          '<Chart id="t" height={W[i]} />',
        ].join('\n'),
        'is given a height the guard cannot judge',
      ],
      // twenty thousand holes before the element read: only the step per element ends it
      [
        `const W = [${', '.repeat(20_000)}200];\n<Chart id="t" height={W[20000]} />`,
        'is given a height the guard cannot judge',
      ],
      // constants that read each other end at the depth the guard reads
      ['const A = B.x;\nconst B = A.y;\n<Chart id="t" height={A} />', 'is given a height the guard cannot judge'],
      ['const SIZES = { compact: 40, wide: 200 };\n<Chart id="t" height={SIZES[size]} />', 'height of 40 px'],
      // more alternatives than the guard judges one by one, and deeper than it reads: reported, never passed
      [
        "<div className={cn(a && 'w-0', b && 'p-1', c && 'p-2', d && 'p-3', e && 'p-4', f && 'p-5', g && 'flex-1')}><Chart id=\"t\" /></div>",
        'stands in an element with a width the guard cannot judge',
      ],
      [
        '<Chart id="t" height={a ? 200 : b ? 200 : c ? 200 : d ? 200 : e ? 200 : f ? 200 : g ? 200 : h ? 200 : i ? 200 : 40} />',
        'is given a height the guard cannot judge',
      ],
      // a balanced choice of 128 heights, spreads nested nine deep, and eight spreads into one chart that each stay
      // within the budget of the chart and together do not
      [`<Chart id="t" height={${choice(7)}} />`, 'is given a height the guard cannot judge'],
      [spreads(9, 1), 'is given a height the guard cannot judge'],
      [spreads(3, 8), 'is given a height the guard cannot judge'],
      // constants that name each other behind a spread
      ['const S = T;\nconst T = S;\n<Chart id="t" {...{ ...S }} />', 'is given a height the guard cannot judge'],
      // each bound just inside, judged, and just past, reported: eight constants deep and nine, 64 values and 65 (six
      // choices of two in one template and seven), 4,998 elements read and 4,999, an array nested seven deep made a text
      // and eight
      [constants(8), 'height of 40 px'],
      [constants(9), 'is given a height the guard cannot judge'],
      [heights(64), 'height of 40 px'],
      [heights(65), 'is given a height the guard cannot judge'],
      [choices(6), 'a fixed width (w-32)'],
      [choices(7), 'stands in an element with a width the guard cannot judge'],
      [elements(4998), 'height of 40 px'],
      [elements(4999), 'is given a height the guard cannot judge'],
      [nestedArrays(7), 'a fixed width (width: 120px)'],
      [nestedArrays(8), 'stands in an element with a width the guard cannot judge'],
      // the depth of an element, of a spread and of a spread in a spread of an array made a text, each inside and past
      [`const X = 120;\n${inText(`${'['.repeat(6)}X${']'.repeat(6)}`)}`, 'a fixed width (width: 120px)'],
      [`const X = 120;\n${inText(`${'['.repeat(7)}X${']'.repeat(7)}`)}`, 'with a width the guard cannot judge'],
      [`const S = [120];\n${inText(`${'['.repeat(5)}...S${']'.repeat(5)}`)}`, 'a fixed width (width: 120px)'],
      [`const S = [120];\n${inText(`${'['.repeat(6)}...S${']'.repeat(6)}`)}`, 'with a width the guard cannot judge'],
      [`const S = [120];\n${inText(`${'['.repeat(4)}...[...S]${']'.repeat(4)}`)}`, 'a fixed width (width: 120px)'],
      [
        `const S = [120];\n${inText(`${'['.repeat(5)}...[...S]${']'.repeat(5)}`)}`,
        'with a width the guard cannot judge',
      ],
      // an array read at an index behind constants, with a spread and a spread in a spread at the depth, an array in a
      // part of a call made a text, and objects spread into each other eight deep, each inside and past
      [indexed(5, '...S'), 'height of 40 px'],
      [indexed(6, '...S'), 'is given a height the guard cannot judge'],
      [indexed(4, '...[...S]'), 'height of 40 px'],
      [indexed(5, '...[...S]'), 'is given a height the guard cannot judge'],
      [inText(`pick(${'['.repeat(6)}120${']'.repeat(6)})`), 'a fixed width (width: 120px)'],
      [inText(`pick(${'['.repeat(7)}120${']'.repeat(7)})`), 'with a width the guard cannot judge'],
      [spreads(8, 1), 'is given a height the guard cannot judge'],
      // 64 lists of the spreads of an array and 128, and an array as a style value nested seven deep and eight
      [spreadChoices(6), 'a fixed width (width: 120px)'],
      [spreadChoices(7), 'with a width the guard cannot judge'],
      [`<div style={{ width: ${'['.repeat(7)}'120px'${']'.repeat(7)} }}><Chart id="t" /></div>`, 'width: 120px'],
      [`<div style={{ width: ${'['.repeat(8)}'120px'${']'.repeat(8)} }}><Chart id="t" /></div>`, 'cannot judge'],
      // an array as a style value of 64 different texts and 65, and of seven choices of two (128 texts)
      [keyed(63), 'a fixed width (width: 120px)'],
      [keyed(64), 'with a width the guard cannot judge'],
      [
        `<div style={{ width: [${[...Array(7).keys()].map((at) => `c${at} ? '120px' : 'x'`).join(', ')}] }}><Chart id="t" /></div>`,
        'with a width the guard cannot judge',
      ],
      // the characters of a text are charged before it is copied: a class of a call marked, a class text split, and
      // each element of an array made a text, also a spread of an empty array
      [`<div className={cn('${'x'.repeat(135_000)}')}><Chart id="t" /></div>`, 'with a width the guard cannot judge'],
      [`<div className={[...cn('${'x'.repeat(130_000)}')][0]}><Chart id="t" /></div>`, 'cannot judge'],
      [`<div className="${'x'.repeat(600_000)}"><Chart id="t" /></div>`, 'with a width the guard cannot judge'],
      [`const E = [];\n${inText(`[${'...E, '.repeat(3000)}]`)}`, 'with a width the guard cannot judge'],
      // a list of a thousand holes copied for each of 400 spreads: each hundred elements copied are a step
      [
        `const E = [];\n${inText(`[${', '.repeat(1000)}${'...E, '.repeat(400)}]`)}`,
        'with a width the guard cannot judge',
      ],
      // object literals spread ten deep into each other are bounded by the steps alone, and read
      [`<Chart id="t" {...${'{ ...'.repeat(10)}{ height: 40 }${' }'.repeat(10)}} />`, 'height of 40 px'],
      // a condition between two objects spread into the chart or given as its style, and quoted keys
      [
        'const LOW = { height: 40 };\nconst HIGH = { height: 200 };\n<Chart id="t" {...(compact ? LOW : HIGH)} />',
        'height of 40 px',
      ],
      ['<Chart id="t" {...{ ...(compact ? { height: 48 } : { height: 200 }) }} />', 'height of 48 px'],
      [
        "<div style={wide ? { width: '100%' } : { width: '120px' }}><Chart id=\"t\" {...props} /></div>",
        'a fixed width (width: 120px)',
      ],
      ['<Chart id="t" {...{ \'height\': 40 }} />', 'height of 40 px'],
      ['const height = 40;\n<Chart id="t" {...{ height }} />', 'height of 40 px'],
      ['<Chart id="t" height={`40px`} />', 'height of 40 px'],
      ['<div className="w-32 flex-1"><Chart id="t" /></div>', 'a fixed width (w-32)'],
      ['<div style={{ width: `120${f()}px` }}><Chart id="t" /></div>', 'a fixed width (width: 120px)'],
      // a computed key keeps its value beside an empty key and beside a computed key of an object spread in, and a
      // property of a spread replaces only where it is there for certain in the object spread
      [
        "const W = { [k]: 'w-32', '': 'w-full' };\n<div className={W[size]}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      [
        "const W = { [k]: 'w-32', ...{ [j]: 'w-full' } };\n<div className={W[size]}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      [
        "const I = { ...(wide ? { lg: 'w-full' } : {}) };\nconst W = { lg: 'w-32', ...I };\n<div className={W.lg}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      [
        "<div style={{ 'maxWidth': '200px' }}><LineChart title=\"t\" series={[]} xLabels={[]} /></div>",
        'maxWidth: 200px',
      ],
      // a constant is read in its own scope: two functions with a constant of the same name, in both orders
      [
        'function A() { const H = 40; return <Chart id="a" height={H} />; }\nfunction B() { const H = 200; return <Chart id="b" height={H} />; }',
        'height of 40 px',
      ],
      [
        'function B() { const H = 200; return <Chart id="b" height={H} />; }\nfunction A() { const H = 40; return <Chart id="a" height={H} />; }',
        'height of 40 px',
      ],
    ];
    for (const [text, what] of offenders) {
      const found = callerOffences(path, text);
      expect(found, text).toHaveLength(1);
      expect(found[0], text).toContain(what);
    }
    // what looks alike and is allowed: a least width, a full or a wide maximum width, 18 rem exactly, a height class, a
    // width on a sibling, the heights of the rule (also on both sides of a condition), the compact overview through its
    // constants, `w-0` that grows into the rest of its line (also where a condition chooses it whole), the constant of
    // its own scope over one of the same name elsewhere, other elements and tags; a `let` and a parameter are left to
    // the review
    const alike = [
      '<LineChart title="t" series={[]} xLabels={[]} height={compact ? 180 : 220} />',
      "<div className={grow ? 'w-0 flex-1' : 'w-full'}><Chart id=\"t\" {...props} /></div>",
      // an empty text leaves no mark; `.join` keeps its separator, a comma without one, also beside an empty element
      '<div className={`w-0 flex-1${\'\'}`}><Chart id="t" /></div>',
      "<div className={`w-0 flex-1${open ? ' p-2' : ''}`}><Chart id=\"t\" /></div>",
      "<div className={['w-', '32'].join()}><Chart id=\"t\" /></div>",
      "<div className={['w', '', '32'].join('-')}><Chart id=\"t\" /></div>",
      "<div className={cn({ 'h-32': tall, 'max-w-3xl': wide })}><Chart id=\"t\" {...props} /></div>",
      "const W = { sm: 'w-32', lg: 'w-full' };\n<div className={W.lg}><Chart id=\"t\" /></div>",
      "const W = { sm: 'w-32', lg: 'w-full' };\n<div className={W['lg']}><Chart id=\"t\" /></div>",
      "const W = { sm: 'w-32', lg: 'w-full' };\n<div className={W[('lg')]}><Chart id=\"t\" /></div>",
      "const W = { sm: 'w-32', lg: 'w-full' };\n<div className={W[`lg`]}><Chart id=\"t\" /></div>",
      "const W = { sm: 'w-32', lg: 'w-full' };\n<div className={W['lg' satisfies string]}><Chart id=\"t\" /></div>",
      // a literal spread in for certain replaces, also where its own property was only added to a certain one
      "const W = { lg: 'w-32', ...{ lg: 'w-full' } };\n<div className={W.lg}><Chart id=\"t\" /></div>",
      "const I = { lg: 'w-full', ...(wide ? { lg: 'max-w-full' } : {}) };\nconst W = { lg: 'w-32', ...I };\n<div className={W.lg}><Chart id=\"t\" /></div>",
      // parentheses make no call; `concat` is no `.join`; an array made a text keeps its commas
      '<div className={(\'w-0 flex-1\')}><Chart id="t" /></div>',
      "<div className={['w', 32].concat('-')}><Chart id=\"t\" /></div>",
      "<div className={['w', 32]['concat']('-')}><Chart id=\"t\" /></div>",
      '<div style={{ width: `${[1, 20]}px` }}><Chart id="t" /></div>',
      "<div style={{ width: ['120px', ''].join() }}><Chart id=\"t\" /></div>",
      // a read of a receiver that is one of two constant objects reads their property alone
      "const A = { x: 'w-full', y: 'w-32' };\nconst B = { x: 'max-w-3xl', y: 'w-32' };\n" +
        '<div className={(c ? A : B).x}><Chart id="t" /></div>',
      // a place behind a spread of an array literal is there
      "<div style={{ width: ['120', [...['x']][0], 'px'].join('') }}><Chart id=\"t\" /></div>",
      // a wide maximum width in a style, and objects spread into each other seven deep
      '<div style={{ maxWidth: 320 }}><LineChart title="t" series={[]} xLabels={[]} /></div>',
      spreads(7, 1),
      // a name declared by a parameter, a catch, a loop or a pattern (also with a hole) is no constant: left to the review
      'try {\n  f();\n} catch (H) {\n  g(<Chart id="t" height={H} />);\n}\nconst H = 40;',
      'for (const H of [1]) g(<Chart id="t" height={H} />);\nconst H = 40;',
      'function A() {\n  const [, H] = [1, 2];\n  return <Chart id="t" height={H} />;\n}\nconst H = 40;',
      'const [W] = [\'w-32\'];\n<div className={W}><Chart id="t" /></div>',
      // a method of an object is no height, an object spread into an array gives no element, an object no `.join`
      '<Chart id="t" {...{ height() { return 40; } }} />',
      'const S = { height: 40 };\n<Chart id="t" height={[...S][0]} />',
      "const O = { w: 'w-32' };\n<div className={O.join(' ')}><Chart id=\"t\" /></div>",
      "const W = ['w-32', 'w-full'];\n<div className={W[1]}><Chart id=\"t\" /></div>",
      // an element before the first spread keeps its place
      "const W = ['w-full', ...['w-32']];\n<div className={W[0]}><Chart id=\"t\" /></div>",
      // a later property of the same name replaces the one spread in before it, also for a height
      "const BASE = { lg: 'w-32' };\nconst W = { ...BASE, lg: 'w-full' };\n<div className={W.lg}><Chart id=\"t\" /></div>",
      "const BASE = { lg: 'w-32' };\nconst W = { ...BASE, lg: 'w-full' };\n<div className={W['lg']}><Chart id=\"t\" /></div>",
      'const LOW = { height: 40 };\n<Chart id="t" {...{ ...LOW, height: 200 }} />',
      // the index of an element read is no class
      '<div className={props.map[\'w-32\']}><Chart id="t" /></div>',
      'const K = \'w-32\';\n<div className={props.sizes[K]}><Chart id="t" /></div>',
      // a computed key is not read as the name of its variable (left to the review)
      '<div style={{ [width]: 120 }}><Chart id="t" {...props} /></div>',
      'function A() { const H = 200; return <Chart id="a" height={H} />; }\nconst H = 40;',
      'const H = 40;\nfunction A(H: number) { return <Chart id="a" height={H} />; }',
      'let H = 40;\n<Chart id="t" height={H} />',
      'const LOW = { height: 40 };\nconst HIGH = { height: 200 };\n<Chart id="t" {...(compact ? HIGH : { \'height\': 120 })} />',
      '<div className="flex"><div className="w-0 flex-1"><Chart id="t" {...props} /></div></div>',
      '<div className="w-0 grow"><Chart id="t" {...props} /></div>',
      '<div className="md:w-0 md:flex-grow"><Chart id="t" {...props} /></div>',
      '<div className="w-full min-w-0 md:min-w-[18rem]"><Chart id="t" {...props} /></div>',
      '<div className="mx-auto max-w-3xl"><Chart id="t" {...props} /></div>',
      '<div className="max-w-[18rem] max-w-xs"><LineChart title="t" series={[]} xLabels={[]} /></div>',
      '<div className="h-32 w-full"><Chart id="t" {...props} /></div>',
      '<div style={{ width: \'100%\' }}><Chart id="t" {...props} /></div>',
      '<div><span className="w-28 shrink-0" /><Chart id="t" {...props} /></div>',
      '<Chart id="t" height={80} {...props} />',
      '<LineChart title="t" series={[]} xLabels={[]} height={180} />',
      '<LineChart title="t" series={[]} xLabels={[]} />',
      'const OVERVIEW_HEIGHT = 80;\nconst OVERVIEW = { height: OVERVIEW_HEIGHT, compact: true } as const;\n<Chart id="t" {...OVERVIEW} />',
      '<div className="w-32"><Chartist height={20} /><svg width={16} height={16} /></div>',
      '<div className="w-32"><Info /></div>\n<Chart id="t" {...props} />',
    ];
    for (const text of alike) expect(callerOffences(path, text), text).toEqual([]);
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
