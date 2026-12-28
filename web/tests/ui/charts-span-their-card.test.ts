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
// any order), on both sides of a condition, on the right of `&&`, on either side of `||` and `??`, as the property of
// an object literal or the element of an array literal, and every text a template or a `+` may give, combining only
// alternatives whose conditions agree, where a class is asked for any other form through its parts;
// an expression with more alternatives or deeper than it reads, or a chart whose values take more steps than one
// budget, is reported as one it cannot judge. It fails on every use of `<Chart>` and `<LineChart>` in `web/src` with a
// height lower than the rule allows (`LEAST_HEIGHT`), or inside an element of the same file with a fixed width or a
// maximum width below 18 rem in its classes or its style. ADR-3670 point 13 holds the complete list of the forms it
// reads, each with a fixture below; every other form is for the review.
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

/** How deep the values of an expression are followed (a constant that names itself, a spread in a spread), how many
 *  alternatives one value may have, and how many steps the reading of the values around one chart may take; an
 *  expression past a bound is reported as one the guard cannot judge. */
const DEPTH = 8;
const ALTERNATIVES = 64;
const STEPS = 10_000;

/** Thrown where an expression is past a bound: its chart is reported, never passed. */
class Unjudged extends Error {}

/** A value an expression may have: a number, a string, or an object or array literal whose properties or elements are
 *  read where it is indexed (`properties`, `items`). */
type Value = number | string | ts.ObjectLiteralExpression | ts.ArrayLiteralExpression;

/** The conditions an alternative stands under, by their source text: `open` true, and `!open` as `open` false. */
type When = ReadonlyMap<string, boolean>;

/** One alternative of a value and the conditions it stands under. */
interface Alt<T extends Value = Value> {
  readonly value: T;
  readonly when: When;
}

const ALWAYS: When = new Map();

/** An alternative that stands under no condition. */
const sure = <T extends Value>(value: T): Alt<T> => ({ value, when: ALWAYS });

/** What the reading around one chart shares: the steps left and each constant read so far, as a value and as classes. */
interface Budget {
  steps: number;
  readonly values: Map<ts.Node, Alt[]>;
  readonly classes: Map<ts.Node, Alt[]>;
}

/** One step of the reading; past the last its chart is reported (`Unjudged`). */
function spend(budget: Budget): void {
  budget.steps -= 1;
  if (budget.steps < 0) throw new Unjudged();
}

/** The condition an expression tests, by its source text, asked to be `truth`: `!open` is `open` asked to be false. */
function condition(node: ts.Expression, truth: boolean): When {
  const plain = unwrap(node);
  if (ts.isPrefixUnaryExpression(plain) && plain.operator === ts.SyntaxKind.ExclamationToken)
    return condition(plain.operand, !truth);
  return new Map([[plain.getText(), truth]]);
}

/** The alternatives with the conditions of `when` added; one that contradicts them (`open`, `!open`) is dropped. */
const under = <T extends Value>(list: readonly Alt<T>[], when: When): Alt<T>[] =>
  list.flatMap(({ value, when: own }) => {
    const both = new Map(own);
    for (const [text, truth] of when) {
      if (both.get(text) === !truth) return [];
      both.set(text, truth);
    }
    return [{ value, when: both }];
  });

/** The alternatives where `check` holds, and nothing (`''`) where it does not (the right of `&&`, a class as a key). */
const optional = (list: readonly Alt[], check: ts.Expression): Alt[] => [
  ...under(list, condition(check, true)),
  { value: '', when: condition(check, false) },
];

/** The texts of alternatives under their conditions (an object gives an empty one), or one empty text where there is
 *  no alternative. */
const texts = (list: readonly Alt[]): Alt<string>[] => {
  const found = list.map(({ value, when }) => ({ value: typeof value === 'object' ? '' : String(value), when }));
  return found.length > 0 ? found : [sure('')];
};

/** What makes two alternatives the same: an object or array literal itself, else its value and its conditions. */
const same = ({ value, when }: Alt): unknown =>
  typeof value === 'object'
    ? value
    : `${typeof value} ${value} ${JSON.stringify([...when].sort(([a], [b]) => a.localeCompare(b)))}`;

/** Every text the parts may give: each alternative of a part with each alternative of the others whose conditions agree
 *  with it (`cn(open && 'w-0', open && 'flex-1')` gives `w-0 flex-1` or nothing), joined by `separator`; `tight` leaves
 *  it out beside an empty text, as `cn` and `clsx` do. */
function joined(parts: readonly (readonly Alt<string>[])[], separator: string, tight = false): Alt<string>[] {
  const [first = texts([]), ...rest] = parts;
  let done = [...first];
  for (const part of rest) {
    done = done.flatMap((head) =>
      under(part, head.when).map((tail) => {
        const glue = tight && (head.value === '' || tail.value === '') ? '' : separator;
        return { value: head.value + glue + tail.value, when: tail.when };
      }),
    );
    if (done.length > ALTERNATIVES) throw new Unjudged();
  }
  return done;
}

/** Every value an expression may have in its file, one per alternative with the conditions it stands under: a literal,
 *  an object literal, a constant of its scope (`constantOf`), both sides of a condition, the right side of `&&` or
 *  nothing (`''`), either side of `||` and `??`, the property of an object literal or the element of an array literal it
 *  reads (`W.sm`, `W['sm']`, `W[1]`; each for another index such as `W[size]`), and every text a template or a `+` with
 *  a text may give; none for what it cannot know (a prop, a call, arithmetic, a `let`). With `classes` (a `className`)
 *  the forms that join their parts for certain (`joins`) give each joint text (`cn('w-0', open && 'flex-1')`), and any
 *  other form gives each part on its own, all of them joined by a space, or nothing, so a class it may not give excuses
 *  nothing and a class after a space in a part stays one where the part is glued to more text.
 *  With `classes` an expression always gives at least one alternative, and the conditions of its alternatives together
 *  cover every case: what it cannot read (`undefined`, a prop) gives an empty class, and so does a property or element
 *  read unless it is for certain there (`present`) and a function that may end without a value (`returns`), so an arm
 *  or part stays under its condition (`open ? undefined : 'p-2'`) and never takes the other parts of a join with it. */
function values(node: ts.Expression, budget: Budget, classes = false, depth = 0): Alt[] {
  const found = valuesOf(node, budget, classes, depth);
  return classes && found.length === 0 ? [sure('')] : found;
}

/** `values` before an empty class stands in for what it cannot read. */
function valuesOf(node: ts.Expression, budget: Budget, classes: boolean, depth: number): Alt[] {
  spend(budget);
  const plain = unwrap(node);
  if (ts.isNumericLiteral(plain)) return [sure(Number(plain.text))];
  if (ts.isStringLiteral(plain) || ts.isNoSubstitutionTemplateLiteral(plain)) return [sure(plain.text)];
  // a class name as a key (`cn({ 'w-32': narrow })`) is there where its value holds, like the right of `&&`
  if (ts.isObjectLiteralExpression(plain) && classes)
    return joined(
      plain.properties.map((property) => {
        if (!ts.isPropertyAssignment(property) && !ts.isShorthandPropertyAssignment(property)) return texts([]);
        const key = keyOf(property.name);
        const check = ts.isPropertyAssignment(property) ? property.initializer : property.name;
        return key === null ? texts([]) : texts(optional([sure(key)], check));
      }),
      ' ',
      true,
    );
  if (ts.isObjectLiteralExpression(plain) || (ts.isArrayLiteralExpression(plain) && !classes)) return [sure(plain)];
  if (depth >= DEPTH) throw new Unjudged();
  const next = (child: ts.Expression) => values(child, budget, classes, depth + 1);
  // what is read by following a reference loses its conditions: they agree or clash only within one expression
  const away = (child: ts.Expression) => next(child).map(({ value }) => sure(value));
  // the alternatives of all lists, each text under the same conditions once
  const either = (...lists: Alt[][]): Alt[] => {
    const all = [...new Map(lists.flat().map((alt) => [same(alt), alt])).values()];
    if (all.length > ALTERNATIVES) throw new Unjudged();
    return all;
  };
  if (ts.isConditionalExpression(plain))
    return either(
      under(next(plain.whenTrue), condition(plain.condition, true)),
      under(next(plain.whenFalse), condition(plain.condition, false)),
    );
  // a property of, or an index into, an object or array of the file (`W.sm`, `W[size]`, `W[1]`): the value of a literal
  // key or index, else each; with `classes` any other one is read through its parts below
  if (ts.isPropertyAccessExpression(plain) || ts.isElementAccessExpression(plain)) {
    const index = ts.isElementAccessExpression(plain);
    const key = index ? literalText(unwrap(plain.argumentExpression)) : plain.name.text;
    const all = literals(plain.expression, budget, depth + 1);
    const held = all.filter((one) => index || ts.isObjectLiteralExpression(one));
    const found = held.map((one) =>
      ts.isObjectLiteralExpression(one) ? properties(one, key, budget, depth + 1) : items(one, key, budget, depth + 1),
    );
    const absent = classes && !present(plain.expression, key, budget, depth + 1) ? [[sure('')]] : [];
    if (held.length > 0 || !classes) return either(...found.flat().map(away), ...absent);
  }
  if (ts.isIdentifier(plain)) {
    // a constant is read once per chart, however often it is named
    const init = constantOf(plain);
    if (init === undefined) return [];
    const known = classes ? budget.classes : budget.values;
    const found = known.get(init) ?? away(init);
    known.set(init, found);
    return found;
  }
  // an arrow function or function expression where a class is asked for, as a constant (`className={look(name)}`) or
  // written in place: what its returns may give
  if (classes && (ts.isArrowFunction(plain) || ts.isFunctionExpression(plain)))
    return either(...returns(plain).map(away));
  if (ts.isTemplateExpression(plain)) {
    const spans = plain.templateSpans.flatMap((span) => [texts(next(span.expression)), [sure(span.literal.text)]]);
    return joined([[sure(plain.head.text)], ...spans], '');
  }
  if (ts.isBinaryExpression(plain)) {
    const operator = plain.operatorToken.kind;
    if (operator === ts.SyntaxKind.AmpersandAmpersandToken) return either(optional(next(plain.right), plain.left));
    if (operator === ts.SyntaxKind.BarBarToken || operator === ts.SyntaxKind.QuestionQuestionToken)
      return either(next(plain.left), next(plain.right));
    if (operator === ts.SyntaxKind.PlusToken) {
      const sides = [next(plain.left), next(plain.right)];
      return classes || sides.flat().some((alt) => typeof alt.value === 'string') ? joined(sides.map(texts), '') : [];
    }
  }
  if (!classes) return [];
  const read = (part: ts.Node) => texts(next(part as ts.Expression));
  const joint = joins(plain);
  if (joint !== undefined) return joined(joint.parts.map(read), joint.separator, joint.tight);
  // every other form (an unknown call, a method, an array, a tagged template, a spread, `await`, a comma …): each part
  // on its own, all of them joined, or nothing, since the form need not give them; of a property or element read only
  // what it is read from
  const parts: ts.Node[] = [];
  if (ts.isPropertyAccessExpression(plain) || ts.isElementAccessExpression(plain)) parts.push(plain.expression);
  else ts.forEachChild(plain, (part) => void parts.push(part));
  const each = parts.map(read);
  return either(...each, joined(each, ' ', true), [sure('')]);
}

/** How a form joins all its parts for certain into one class string (`joined`): the arguments of `cn(…)` or `clsx(…)`
 *  tightly by a space where the file does not declare that name itself, and the elements of an array literal written in
 *  place without a spread by the literal separator of its `.join(…)` (a comma without one); undefined for any other
 *  form, which is read part by part, so that no part of the expression is left out. */
function joins(node: ts.Expression): { parts: readonly ts.Node[]; separator: string; tight: boolean } | undefined {
  if (!ts.isCallExpression(node)) return undefined;
  const callee = unwrap(node.expression);
  if (ts.isIdentifier(callee) && (callee.text === 'cn' || callee.text === 'clsx'))
    return declared(node.getSourceFile(), callee.text)
      ? undefined
      : { parts: node.arguments, separator: ' ', tight: true };
  const array = ts.isPropertyAccessExpression(callee) && callee.name.text === 'join' ? unwrap(callee.expression) : null;
  if (array === null || !ts.isArrayLiteralExpression(array) || array.elements.some(ts.isSpreadElement))
    return undefined;
  const [first, ...more] = node.arguments;
  const separator = first === undefined ? ',' : more.length > 0 ? null : literalText(unwrap(first));
  return separator === null ? undefined : { parts: array.elements, separator, tight: false };
}

/** Whether `node` or a node inside it declares `name`: a variable or a parameter (also in a pattern), or a function
 *  declaration; an import does not. */
function declared(node: ts.Node, name: string): boolean {
  if ((ts.isVariableDeclaration(node) || ts.isParameter(node)) && declares(node.name, name)) return true;
  if (ts.isFunctionDeclaration(node) && node.name?.text === name) return true;
  return ts.forEachChild(node, (child) => declared(child, name) || undefined) === true;
}

/** What stands for a value a function may end without (a `return;`, or no `return` as its last statement). */
const NOTHING = ts.factory.createIdentifier('undefined');

/** The expressions a function returns: its body where that is an expression, else the value of each `return` of its
 *  own (not of a function inside it), and `undefined` for one without a value or where its last statement at the top
 *  is no `return` with a value. */
function returns(fn: ts.ArrowFunction | ts.FunctionExpression): ts.Expression[] {
  if (!ts.isBlock(fn.body)) return [fn.body];
  const found: ts.Expression[] = [];
  const visit = (node: ts.Node): void => {
    if (ts.isReturnStatement(node)) found.push(node.expression ?? NOTHING);
    else if (!ts.isFunctionLike(node)) ts.forEachChild(node, visit);
  };
  ts.forEachChild(fn.body, visit);
  const last = fn.body.statements[fn.body.statements.length - 1];
  const ends = last !== undefined && ts.isReturnStatement(last) && last.expression !== undefined;
  return ends ? found : [...found, NOTHING];
}

/** The object or array literal an expression is for certain, decided by its syntax alone: a literal, or a constant of
 *  its scope whose initializer is one, through any `as T` (also `as const`), `satisfies`, `!` and parentheses; null for
 *  anything else (a condition, `??`, `||`, `&&`, a call, a prop, a `let`, `null`). */
function certainly(node: ts.Expression, depth = 0): ts.ObjectLiteralExpression | ts.ArrayLiteralExpression | null {
  const plain = unwrap(node);
  if (ts.isObjectLiteralExpression(plain) || ts.isArrayLiteralExpression(plain)) return plain;
  const init = ts.isIdentifier(plain) && depth < DEPTH ? constantOf(plain) : undefined;
  return init === undefined ? null : certainly(init, depth + 1);
}

/** Whether the property or element `key` of what `node` stands for is there for certain: `node` is for certain one
 *  literal (`certainly`), and the property is for certain in the object, or a literal index hits an element of the
 *  array with no spread or hole up to it. */
function present(node: ts.Expression, key: string | null, budget: Budget, depth: number): boolean {
  const held = certainly(node);
  if (held === null || key === null) return false;
  if (ts.isObjectLiteralExpression(held)) return fields(held, budget, depth).get(key)?.certain === true;
  const upTo = held.elements.slice(0, Number(key) + 1);
  const hit = upTo.length === Number(key) + 1;
  return hit && !upTo.some((item) => ts.isSpreadElement(item) || ts.isOmittedExpression(item));
}

/** The object and array literals an expression may stand for (`values`), and the object literals alone. */
const literals = (node: ts.Expression, budget: Budget, depth = 0) =>
  values(node, budget, false, depth).flatMap(({ value }) => (typeof value === 'object' ? [value] : []));
const objects = (node: ts.Expression, budget: Budget, depth = 0): ts.ObjectLiteralExpression[] =>
  literals(node, budget, depth).filter(ts.isObjectLiteralExpression);

/** The elements of an array literal: the one at a literal index before the first spread, else each, with the elements
 *  of an array spread into it each on its own; each element is a step of the budget. */
function items(array: ts.ArrayLiteralExpression, index: string | null, budget: Budget, depth: number): ts.Expression[] {
  const first = array.elements.findIndex(ts.isSpreadElement);
  const placed = index !== null && (first < 0 || Number(index) < first);
  return array.elements.flatMap((item, at) => {
    spend(budget);
    if (ts.isOmittedExpression(item) || (placed && String(at) !== index)) return [];
    if (!ts.isSpreadElement(item)) return [item];
    if (depth >= DEPTH) throw new Unjudged();
    const inner = literals(item.expression, budget, depth + 1).filter(ts.isArrayLiteralExpression);
    return inner.flatMap((spread) => items(spread, null, budget, depth + 1));
  });
}

/** The text of a literal key or index (`'sm'`, `0`); null for anything else. */
const literalText = (node: ts.Node): string | null =>
  ts.isStringLiteral(node) || ts.isNumericLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node) ? node.text : null;

/** The name a property is written with: a plain, quoted or numeric key, or a computed key that is a literal. */
function keyOf(name: ts.PropertyName): string | null {
  const key = ts.isComputedPropertyName(name) ? unwrap(name.expression) : name;
  if (ts.isStringLiteral(key) || ts.isNumericLiteral(key) || ts.isNoSubstitutionTemplateLiteral(key)) return key.text;
  // a computed key that is no literal (`[key]`) names no property the guard knows
  return ts.isIdentifier(key) && !ts.isComputedPropertyName(name) ? key.text : null;
}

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
    if (depth >= DEPTH) throw new Unjudged();
    const sole = certainly(property.expression) !== null;
    for (const inner of objects(property.expression, budget, depth + 1))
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

/** The lengths in pixels the values of an expression may give (`values`, `pixels`), each with its text. */
const lengths = (node: ts.Expression, budget: Budget): { readonly text: string; readonly px: number }[] =>
  values(node, budget).flatMap(({ value }) => {
    const px = typeof value === 'object' ? null : pixels(value);
    return px === null ? [] : [{ text: String(value), px }];
  });

/** The classes that let a flex item grow into the rest of its line. */
const GROW = /^(?:flex-1|grow|flex-grow)$/;

/** A width an element sets, with what names it (a class, or a property of its style). */
interface Width {
  readonly what: string;
  readonly max: boolean;
  readonly px: number;
}

/** The widths one class string sets, each with its class: `w-0` beside `flex-1`, `grow` or `flex-grow` of the same
 *  variant in the same string lets the element fill the rest of its line and sets none. */
function classWidths(text: string): Width[] {
  const names = text.split(/\s+/).filter((name) => name !== '');
  const plain = (name: string) => name.slice(name.lastIndexOf(':') + 1).replace(/^!/, '');
  const variant = (name: string) => name.slice(0, name.lastIndexOf(':') + 1);
  const growing = new Set(names.filter((name) => GROW.test(plain(name))).map(variant));
  return names.flatMap((name) => {
    if (plain(name) === 'w-0' && growing.has(variant(name))) return [];
    const width = widthClass(name);
    return width === null ? [] : [{ what: name, ...width }];
  });
}

/** The widths an element may set in its classes and its style, each with what names it: every class string its
 *  `className` or `class` may give is judged on its own (`values` with `classes`). */
function widths(element: ts.JsxOpeningLikeElement, budget: Budget): Width[] {
  const classes = [...attribute(element, 'className', budget), ...attribute(element, 'class', budget)]
    .flatMap((value) => texts(values(value, budget, true)))
    .flatMap(({ value }) => classWidths(value));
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
      const budget: Budget = { steps: STEPS, values: new Map(), classes: new Map() };
      const judged = <T>(read: () => T[], what: string): T[] => {
        try {
          return read();
        } catch (error) {
          if (!(error instanceof Unjudged)) throw error;
          // a used-up budget is reported once per chart: the first read past it leaves -1 steps, every later one less
          if (budget.steps < -1) return [];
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
    // a balanced choice of 2^levels heights of 200 px
    const choice = (levels: number): string =>
      levels === 0 ? '200' : `(c${levels} ? ${choice(levels - 1)} : ${choice(levels - 1)})`;
    // `count` objects, each spreading the one before `times` times, the last spread `times` times into a chart of 200 px
    const spreads = (count: number, times: number) =>
      [...Array(count).keys()]
        .map((at) => `const S${at + 1} = { ${Array<string>(times).fill(`...S${at}`).join(', ')} };`)
        .concat('const S0 = { height: 200 };', `<Chart id="t" ${`{...S${count}} `.repeat(times)}/>`)
        .join('\n');
    // a function whose `W` holds its `open`, read in `before … after`, which declares an `open` of its own
    const shadow = (before: string, after: string) =>
      `function A({ open }) { const W = open ? 'w-0' : 'w-full'; ${before} rows.push(<div className={cn(W, open && 'flex-1')}><Chart id="t" /></div>); ${after} }`;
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
      // parts under two different conditions are combined each way: `w-0` without the growth
      ["<div className={cn(open && 'w-0', grow && 'flex-1')}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      // an arm the guard cannot read is an empty class under its condition and keeps the other part's class
      [
        "<div className={cn(open && 'w-32', open ? undefined : 'p-2')}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      ["<div className={cn(open && 'w-32', open ? extra : 'p-2')}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      // either side of `??` and `||`, through `satisfies` and `!`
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
      // what is read by following a reference (a function's return, a property, a spread, a constant also where a block
      // or a loop declares its own `open`) keeps no condition to agree with the reader's `open`
      [
        "const look = (open: boolean) => (open ? 'w-0' : 'w-full');\n<div className={cn(look(!open), open && 'flex-1')}><Chart id=\"t\" /></div>",
        'a fixed width (w-0)',
      ],
      [shadow('{ const open = !ready;', '}'), 'a fixed width (w-0)'],
      [shadow('for (const open of xs)', ''), 'a fixed width (w-0)'],
      ["const W = a && 'w-0';\n<div className={cn(W, a && 'flex-1')}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      [
        "function A({ open }) { const W = { sm: open ? 'w-0' : 'w-full' }; return rows.map((open) => <div className={cn(W.sm, open && 'flex-1')}><Chart id=\"t\" /></div>); }",
        'a fixed width (w-0)',
      ],
      [
        "function A({ open }) { const W = { sm: open ? 'w-0' : 'w-full' }; const S = { ...W }; return rows.map((open) => <div className={cn(S.sm, open && 'flex-1')}><Chart id=\"t\" /></div>); }",
        'a fixed width (w-0)',
      ],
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
      // a property, element or return that may be absent is an empty class too, and an array spread into an array
      // gives its elements each on its own
      [
        "const W = { ...(wide ? { lg: 'flex-1' } : {}) };\n<div className={cn('w-0', W.lg)}><Chart id=\"t\" /></div>",
        'a fixed width (w-0)',
      ],
      [
        "const A = { x: 'flex-1' };\nconst B = {};\n<div className={cn('w-0', (open ? A : B).x)}><Chart id=\"t\" /></div>",
        'a fixed width (w-0)',
      ],
      [
        "const look = (o: boolean) => {\n  if (o) return 'flex-1';\n};\n<div className={cn('w-0', look(open))}><Chart id=\"t\" /></div>",
        'a fixed width (w-0)',
      ],
      [
        "const R = ['w-0', 'flex-1'];\nconst W = [...R];\n<div className={W[0]}><Chart id=\"t\" /></div>",
        'a fixed width (w-0)',
      ],
      [
        "const look = (o: boolean) => {\n  if (o) return;\n  return 'flex-1';\n};\n<div className={cn('w-0', look(open))}><Chart id=\"t\" /></div>",
        'a fixed width (w-0)',
      ],
      ["const W = [, 'flex-1'];\n<div className={cn('w-0', W[0])}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      // a growth class excuses only where it is for certain there: what a form the guard does not know (a call, a
      // method, a read of what it cannot hold) gives is each of its parts on its own, or nothing
      [
        "const look = () => ['p-2', 'flex-1'];\n<div className={cn('w-0', look()[0])}><Chart id=\"t\" /></div>",
        'a fixed width (w-0)',
      ],
      ["const W = ['flex-1'];\n<div className={cn('w-0', W.length)}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      // a join leaves no part out: the separator of `.join`, a `cn` the file declares itself, a spread, an unreadable
      // separator and an extra argument
      ["<div className={['p-2', 'flex'].join(' w-32 ')}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      [
        "const cn = (..._: string[]) => 'w-32';\n<div className={cn('p-2')}><Chart id=\"t\" /></div>",
        'a fixed width (w-32)',
      ],
      [
        "function A({ cn }) { return <div className={cn('w-0', 'flex-1')}><Chart id=\"t\" /></div>; }",
        'a fixed width (w-0)',
      ],
      [
        "function cn(...xs: string[]) { return xs[0]; }\n<div className={cn('w-0', 'flex-1')}><Chart id=\"t\" /></div>",
        'a fixed width (w-0)',
      ],
      ["<div className={[...['p-2', 'flex']].join(' w-32 ')}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ["<div className={['w-0', 'p-2'].join(sep)}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      ["<div className={['p-2', 'flex'].join(' ', 'w-32')}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      // `cn` and a class object put no space beside an empty part; a form the guard does not know gives each part on
      // its own (`w-0` without its growth) and all of them joined (`w-32` after a space where the text is glued on)
      ["<div className={cn('w-', open && 'p-2') + '32'}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ["<div className={cn({ 'w-': grow, p: open }) + '32'}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      ["const G = () => ['w-0', 'flex-1'];\n<div className={G()[0]}><Chart id=\"t\" /></div>", 'a fixed width (w-0)'],
      ["<div className={`pre-${ext('p-2', 'w-32')}`}><Chart id=\"t\" /></div>", 'a fixed width (w-32)'],
      // an array of a thousand spreads of a thousand elements: each element is a step of the budget
      [
        [
          `const R = [${'200, '.repeat(1000)}];`,
          `const W = [${'...R, '.repeat(1000)}];`,
          '<Chart id="t" height={W[i]} />',
        ].join('\n'),
        'is given a height the guard cannot judge',
      ],
      // twenty thousand holes before one element: only the step per element ends it
      [
        `const W = [${', '.repeat(20_000)}200];\n<Chart id="t" height={W[i]} />`,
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
      // parts under the same condition, also negated, go together
      "<div className={cn(open && 'w-0', open && 'flex-1')}><Chart id=\"t\" /></div>",
      "<div className={clsx(open && 'w-0', open && 'flex-1')}><Chart id=\"t\" /></div>",
      // `.join` joins by its separator, a comma without one (`w-0,p-2` is no width class)
      "<div className={['w-0', 'flex-1'].join(' ')}><Chart id=\"t\" /></div>",
      "<div className={['w-0', 'p-2'].join()}><Chart id=\"t\" /></div>",
      "<div className={cn(!open ? 'w-full' : 'w-0', open && 'flex-1')}><Chart id=\"t\" /></div>",
      "<div className={cn({ 'h-32': tall, 'max-w-3xl': wide })}><Chart id=\"t\" {...props} /></div>",
      "const W = { sm: 'w-32', lg: 'w-full' };\n<div className={W.lg}><Chart id=\"t\" /></div>",
      "const W = { sm: 'w-32', lg: 'w-full' };\n<div className={W['lg']}><Chart id=\"t\" /></div>",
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
