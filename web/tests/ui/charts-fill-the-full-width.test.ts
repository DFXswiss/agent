// U-WEB-chart-full-width (CONTRIBUTING.md "Every chart fills the full width",
// docs/platform/adr/3757-every-chart-fills-the-full-width.md): at every viewport width every chart of the web client
// fills the full width of the content area it stands in - the page's content column, the content width of a card or
// section that spans it, or the content width of the dialog or drawer it stands in -; two charts never stand side by
// side, several stand one below the other, each in the full width. No exception by page, breakpoint or feature. A chart
// never stands inside a grid that has more than one column at any breakpoint, also not when it spans every column
// (`col-span-full`, `lg:col-span-2`): it stands outside such a grid. The topic timeline (`TimelineScreen.tsx`) is no
// chart under this rule and is not read (it renders no `<Chart>` or `<LineChart>`).
//
// The guard reads the parsed tree of every file of `web/src` (the TypeScript parser) and names, with its file and line,
// every use of `<Chart>` or `<LineChart>` - or of a component of the same file that renders one, also through further
// components of that file (`chartTags`) - that stands, up the tree of its JSX (also through a callback such as `map` or
// a prop that takes it), in an element of the same file that puts it beside other content:
//
// - a grid of more than one column: `grid-cols-<n>` with n > 1, `grid-cols-[…]` with more than one track (also
//   `repeat(auto-fit, …)`, and `repeat(<n>, …)` counting n times the tracks of its list), `grid-cols-subgrid`,
//   `grid-flow-col`, `auto-cols-…`, the style `gridTemplateColumns` with more than one track - whatever the element
//   between them spans (`col-span-full`, a span over every column), since a span exempts nothing;
// - columns: `columns-<n>` with n > 1, `columns-<size>`, `columns-[…]`, the style `columnCount`, `columnWidth` or
//   `columns`;
// - a row: `flex-row` or `flex-row-reverse`, or `flex` or `inline-flex` without a `flex-col` of no variant or of the
//   same variant (`inline-flex flex-col` is a column), once the row holds the chart beside a sibling (an element, text,
//   or an expression - one that renders JSX or a plain one such as `{note}` -, but a comment, white space, `null`,
//   `undefined` or a boolean), holds it repeated by a callback (`map`), or holds it in a child that renders several
//   boxes in one branch of its conditions, fragments added up at any depth (`{show && <><Chart /><Chart /></>}`,
//   `{show && <>{wide && <><Chart /><Chart /></>}</>}`; charts in exclusive branches, `{a ? <Chart /> : <Chart />}`,
//   are one box; an element of a component of the same file counts the most boxes one of its returns renders, so
//   `<Pair />` of `const Pair = () => <><Chart /><Chart /></>` is two; a literal array renders each of its elements,
//   `{[<Chart key="a" />, <Chart key="b" />]}` is two, also inside a fragment or a branch, and a spread of a literal
//   array, or of a constant of one, its elements, `{...[<Chart />, <Chart />]}` and `{[...[<Chart />, <Chart />]]}`
//   are two). A fragment adds no box: `<>…</>`, `<Fragment>` and `<React.Fragment>` are opened alike. The box the
//   chart stands in (the child of the row, or the element a condition or fragment in that child renders around the
//   chart) is no part of a wrapping row (`flex-wrap`) when it takes the whole line, as long as the row wraps at every
//   width (a `flex-nowrap` of any variant voids that) and the box keeps the whole line at every width: a full width or
//   basis of no variant (`w-full`, `w-[100%]`, `basis-full`, `basis-[100%]`); a width, basis or flex size of any
//   variant that is not the full width (`md:w-auto`, `md:basis-0`, `md:flex-1`) voids it; a basis of its width at a
//   variant (`md:basis-auto`, `md:flex-auto`, `md:flex-initial`, `md:flex-none`) voids a `basis-full` and keeps only a
//   full width of no variant (`w-full md:flex-auto` keeps the line, `basis-full md:flex-auto` does not); `grow`,
//   `shrink`, `w-[100%]` and `basis-[100%]` of any variant keep it;
// - a cell of a table: `<td>`, `<th>`, `role="cell"`, `role="gridcell"`;
// - a fractional width: `w-<a>/<b>` or `basis-<a>/<b>` below one, `w-[<n>%]`, `basis-[<n>%]` or `max-w-[<n>%]` below
//   100 %, and the style `width`, `flexBasis` or `maxWidth` in percent below 100;
// - an alignment that does not stretch it: in a flex column `items-start|center|end|baseline` of the column or
//   `self-…` of the box the chart stands in, in a grid these and `justify-items-…`/`place-items-…` or
//   `justify-self-…`/`place-self-…`, unless that box takes the full width at every width: `w-full` or `w-[100%]` of no
//   variant that no other width of a variant ends (`w-full md:w-auto` is narrowed from `md`), or `self-stretch` in a
//   column, `justify-self-stretch` in a grid, of no variant that no other alignment of a variant ends
//   (`self-stretch md:self-start`); a basis or flex size of a variant ends no full width there (it sets the height in
//   a column and nothing in a grid); in a row `items-*` and `self-*` align heights only and are allowed;
// - a width that does not stretch: a maximum width of any size (`max-w-3xl`, `max-w-[40rem]`, the style `maxWidth` of
//   a length; `max-w-full` and `max-w-none` pass), `w-fit`, `w-min`, `w-max`, an inline box that takes the width of its
//   content (`inline-block`, `inline-flex`, `inline-grid`; an inline grid of several columns is named for its columns
//   too), a float, a fixed flex basis (`basis-64`, `basis-px`, `basis-[20rem]`; `basis-full`, `basis-auto`, `basis-0`
//   and `basis-[100%]` pass);
// - an indentation between the chart and the page's content column: a horizontal margin (`ml-*`, `mr-*`, `ms-*`,
//   `me-*`, also `auto`, `mx-*` and `m-*` for their left and right part, `space-x-*` of the element whose children it
//   spaces, and the style `margin` for its left and right part, `marginLeft`, `marginRight` or `marginInline…`) on any
//   element around it; `mx-auto` and `m-auto` are no indentation but centre a width below the full (point 6.7), which
//   is the finding where it exists. Only horizontal spacing counts. Horizontal padding is not
//   read: the own padding of a container that spans the full width (a card, a section, the `Disclosure` panel's `pl-6`,
//   a dialog, a table row across every column) is allowed, padding on a plain wrapper is not, and telling them apart is
//   left to the review.
//
// Every class is read with or without a variant (`lg:grid-cols-2` fails as `grid-cols-2` does), from the strings of
// `className` or `class`, also in a template, a condition or a constant string of the same file. A name stands for
// the constant it is bound to: the declaration of that name in the nearest enclosing scope, else the module's, so a
// local `const CLS` of one function never stands for the `const CLS` of another, whatever their order; a parameter,
// a `let`, a pattern or an import of that name hides a constant further out. A component's tag likewise stands for
// the component its name is bound to, both for whether it renders a chart and for the boxes it returns, so two
// components of one name in different scopes are told apart. Each alternative of a condition
// (`open ? 'flex flex-col' : 'flex'`, also inside a template) is read on its own, of the element and of the box the
// chart stands in: the element is a row, a grid of several columns, columns, or a column or grid that narrows the box
// if any alternative makes it one (paired with any alternative of the box), and the box keeps the whole line of a
// wrapping row or the full width of a column or grid only if every alternative does. A conditional spread of
// attributes (`{...(open ? { className: 'flex' } : { className: 'flex flex-col' })}`) gives each of its alternatives
// on its own, never their classes combined; `cond && { className: … }` is also the empty object, and so is a branch
// that spreads nothing (`null`, `undefined`, `false`, `void 0`) or that the check cannot read. In source order a
// later non-empty value of the same attribute replaces an earlier one, as React does, and an empty alternative keeps
// it (`className="flex flex-col" {...(row ? { className: 'flex' } : {})}` is a row in one alternative, the same
// spread before the literal is not); `className` and `class` are read apart and joined. A style is read the same
// way, each alternative of a condition between objects (`wide ? { gridTemplateColumns: '1fr 1fr' } : {}`, also a
// spread one) and of a value (`wide ? '50%' : …`, `wide && '50%'`, `a ?? b`) on its own; every kind read from a style
// is one property, which is the finding in any alternative. Each offending element is named once per kind, however
// many charts it holds.
//
// The rows of the chat timeline render their items through the chat-item registry (another file): an item that can
// show a chart declares it (`ChatItem.charts`) and its row is never indented, also a subagent's (`Timeline.tsx`,
// covered by `testrun.test.tsx`).
//
// The maximum width of the page's own content column, which ADR-3757 point 6.6 allows, stands in the page's file, not
// in a file that renders a chart; such a file is not read (it holds no `<Chart>`), so it needs no exception here.
//
// What it cannot decide from the parsed tree of one file is left to the review, and these are its documented limits:
// - a wrapper in another file (a page that puts a chart component of another file into a grid, as the costs overview
//   did), and a chart component imported under another name (the second test names such an import);
// - a component of the same file that lays out the `children` it is given (`const Row = ({ children }) => <div
//   className="flex">{children}</div>` around charts): its layout is not applied to the children of its element;
// - a component made by a call around a name (`const Trend = memo(Inner)`) and a class component: neither is followed
//   as a component of the file (only function declarations and constants of a function, also wrapped in a call around
//   the function itself, are);
// - charts held in variables or constants and placed by name (`<div className="flex">{left}{right}</div>`): such a
//   child is one box, and the chart in it is not followed;
// - a class that comes from a prop (`className={props.className}`), from a function or a call (`cn(…)`, `clsx(…)`, a
//   helper that returns classes; its strings are read, but its alternatives are pooled, not told apart), from a
//   property of an object (`styles.wide`), from an element of an array or a map, or from another file;
// - a class string computed at run time (joined, sliced or built from variables that are no constant of the file),
//   a width computed in `calc(…)`, and a style from a variable or a spread of an object that is no constant of the
//   file;
// - more than 32 distinct alternatives of one class expression or one attribute, which are pooled into one (equal
//   and empty alternatives count once);
// - a row or an alignment set in the style (`display: 'flex'`, `flexDirection`, `alignItems`, `justifySelf`), which
//   is not read: of a style only the columns, the width, the basis, the maximum width and the margin are read;
// - a layout that comes from CSS outside the classes (a stylesheet, a `<style>` element, a CSS module, a selector of
//   a parent such as `[&>*]:…` beyond the column count it names);
// - whether a chart in a dialog or drawer fills the dialog's content width, and whether horizontal padding is the own
//   padding of a container that spans the full width.
// The check is a guard over the plain static forms its fixtures show; every other form of placing a chart is judged
// by the review against ADR-3757, and a form the fixtures do not show is no defect of the check but a case for the
// review (as in `charts-span-their-card.test.ts`: what it cannot see by text is for the review).
// The shared charts themselves (`ui/charts`, `ui/calm/LineChart.tsx`) lay out their own parts and are not read.
//
// A fixed basis is read on every element around the chart, in a row and in a column alike, although in a flex column
// it sets a height; such a basis around a chart is still left out.
//
// The fixtures at the end prove that each form yields exactly one finding per kind and that what only looks alike
// passes.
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

/** The shared components that draw charts: they lay out their own parts (a gutter beside the plot is no second chart). */
const SHARED = (path: string) => path.startsWith('ui/charts/') || path === 'ui/calm/LineChart.tsx';

/** The charts of the rule. */
const CHARTS: readonly string[] = ['Chart', 'LineChart'];

/** How deep a constant may lead to another, and how many levels of components are followed, before the scan gives up. */
const DEPTH = 8;

const parse = (path: string, text: string): ts.SourceFile =>
  ts.createSourceFile(
    path,
    text,
    ts.ScriptTarget.Latest,
    true,
    path.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
  );

/** The constants of a file, each identifier resolved to the initializer of the `const` it is bound to, or undefined;
 *  and the declaration a name is bound to (a variable, a function, a class, a parameter, an import), or undefined. */
interface Consts {
  get(name: ts.Identifier): ts.Expression | undefined;
  declaration(name: ts.Identifier): ts.Node | undefined;
}

/** Whether a node opens a scope of block-scoped names (`const`, `let`, a function's or class's name). */
const BLOCK_SCOPE = (node: ts.Node): boolean =>
  ts.isSourceFile(node) ||
  ts.isBlock(node) ||
  ts.isModuleBlock(node) ||
  ts.isCaseBlock(node) ||
  ts.isCatchClause(node) ||
  ts.isForStatement(node) ||
  ts.isForInStatement(node) ||
  ts.isForOfStatement(node) ||
  ts.isFunctionLike(node);

/** The names a binding declares: an identifier, or every name of an object or array pattern. */
function boundNames(name: ts.BindingName): ts.Identifier[] {
  if (ts.isIdentifier(name)) return [name];
  return name.elements.flatMap((element) => (ts.isOmittedExpression(element) ? [] : boundNames(element.name)));
}

/** The constants of a file by their lexical binding: an identifier resolves to the declaration of its name in the
 *  nearest enclosing scope that declares it - a `const`, `let` or `var`, a parameter, a function, a class or an import
 *  - and from there to the initializer when that declaration is a `const` of a plain name with one, else to nothing
 *  (a parameter, a `let`, a pattern, an import hide a constant of the same name further out). So a function's local
 *  `const CLS` never stands for another function's `const CLS`, whatever their order. */
function constants(file: ts.SourceFile): Consts {
  interface Binding {
    readonly init: ts.Expression | null;
    readonly declaration: ts.Node | null;
  }
  const scopes = new Map<ts.Node, Map<string, Binding>>();
  const scopeOf = (node: ts.Node, functionScoped: boolean): ts.Node => {
    let at = node.parent;
    while (!(ts.isSourceFile(at) || (functionScoped ? ts.isFunctionLike(at) : BLOCK_SCOPE(at)))) at = at.parent;
    return at;
  };
  const declare = (scope: ts.Node, name: string, init: ts.Expression | null, declaration: ts.Node) => {
    const names = scopes.get(scope) ?? new Map<string, Binding>();
    // a name declared twice in one scope (`var`, a name both declared and imported) drops its constant and its
    // declaration: it resolves to nothing (overload signatures declare nothing, see below)
    names.set(name, names.has(name) ? { init: null, declaration: null } : { init, declaration });
    scopes.set(scope, names);
  };
  const visit = (node: ts.Node) => {
    if (ts.isVariableDeclaration(node) && ts.isVariableDeclarationList(node.parent)) {
      const flags = node.parent.flags;
      const constant = (flags & ts.NodeFlags.Const) !== 0;
      const functionScoped = (flags & (ts.NodeFlags.Const | ts.NodeFlags.Let)) === 0;
      const scope = scopeOf(node.parent, functionScoped);
      if (ts.isIdentifier(node.name))
        declare(scope, node.name.text, constant && node.initializer !== undefined ? node.initializer : null, node);
      else for (const name of boundNames(node.name)) declare(scope, name.text, null, node);
    } else if (ts.isParameter(node)) {
      for (const name of boundNames(node.name)) declare(node.parent, name.text, null, node);
    } else if (ts.isFunctionDeclaration(node) && node.name !== undefined) {
      // an overload signature (a declaration without a body) is no binding of its own: the name is bound to the
      // implementation of the same scope, so an overloaded chart component is still found
      if (node.body !== undefined) declare(scopeOf(node, false), node.name.text, null, node);
    } else if (ts.isClassDeclaration(node) && node.name !== undefined) {
      declare(scopeOf(node, false), node.name.text, null, node);
    } else if ((ts.isFunctionExpression(node) || ts.isClassExpression(node)) && node.name !== undefined) {
      declare(node, node.name.text, null, node);
    } else if (ts.isImportClause(node) || ts.isNamespaceImport(node) || ts.isImportSpecifier(node)) {
      if (node.name !== undefined) declare(file, node.name.text, null, node);
    }
    ts.forEachChild(node, visit);
  };
  visit(file);
  const binding = (name: ts.Identifier): Binding | undefined => {
    for (let at: ts.Node | undefined = name.parent; at !== undefined; at = at.parent) {
      const found = scopes.get(at)?.get(name.text);
      if (found !== undefined) return found;
    }
    return undefined;
  };
  return {
    get: (name) => binding(name)?.init ?? undefined,
    declaration: (name) => binding(name)?.declaration ?? undefined,
  };
}

/** An expression without what does not change its value (`as const`, parentheses, `satisfies`, `!`). */
const unwrap = (node: ts.Expression): ts.Expression =>
  ts.isAsExpression(node) ||
  ts.isParenthesizedExpression(node) ||
  ts.isSatisfiesExpression(node) ||
  ts.isNonNullExpression(node)
    ? unwrap(node.expression)
    : node;

/** The plain values an expression may have in its file: a number or a string, also through a constant, on both sides
 *  of a condition, the right side of `cond && x` and either side of `a || b` and `a ?? b`; none for anything else
 *  (arithmetic, a call, a prop). */
function plainValues(node: ts.Expression, consts: Consts, depth = 0): (number | string)[] {
  const plain = unwrap(node);
  if (ts.isNumericLiteral(plain)) return [Number(plain.text)];
  if (ts.isStringLiteral(plain) || ts.isNoSubstitutionTemplateLiteral(plain)) return [plain.text];
  if (depth >= DEPTH) return [];
  if (ts.isConditionalExpression(plain))
    return [...plainValues(plain.whenTrue, consts, depth + 1), ...plainValues(plain.whenFalse, consts, depth + 1)];
  if (ts.isBinaryExpression(plain)) {
    const operator = plain.operatorToken.kind;
    if (operator === ts.SyntaxKind.AmpersandAmpersandToken) return plainValues(plain.right, consts, depth + 1);
    if (operator === ts.SyntaxKind.BarBarToken || operator === ts.SyntaxKind.QuestionQuestionToken)
      return [...plainValues(plain.left, consts, depth + 1), ...plainValues(plain.right, consts, depth + 1)];
  }
  if (ts.isIdentifier(plain)) {
    const init = consts.get(plain);
    return init === undefined ? [] : plainValues(init, consts, depth + 1);
  }
  return [];
}

/** The empty object: the alternative of a spread that adds nothing - `null`, `undefined`, `false`, `void 0`, the false
 *  side of `cond && {…}` - and of a spread the check cannot read (a call, a prop). */
const EMPTY_OBJECT: ts.ObjectLiteralExpression = ts.factory.createObjectLiteralExpression([]);

/** Whether the left side of `a || b` or `a ?? b` never is the value, so that the right side always is: literally `null`,
 *  `undefined` or `void 0`, and `false` before `||` only (`false ?? b` is `false`). */
function neverLeft(left: ts.Expression, operator: ts.SyntaxKind): boolean {
  const plain = unwrap(left);
  return (
    plain.kind === ts.SyntaxKind.NullKeyword ||
    (ts.isIdentifier(plain) && plain.text === 'undefined') ||
    ts.isVoidExpression(plain) ||
    (operator === ts.SyntaxKind.BarBarToken && plain.kind === ts.SyntaxKind.FalseKeyword)
  );
}

/** The object literals an expression may stand for in its file, one per alternative, never none: the literal itself,
 *  both sides of a condition (`wide ? { display: 'grid', … } : {}`), the empty object and the right side of
 *  `cond && {…}`, either side of `a || b` and `a ?? b` (only the right side when the left one never is the value,
 *  `null ?? {…}`, see `neverLeft`), also through a constant; the empty object for anything else - a value that spreads
 *  nothing (`wide ? { className: 'w-full' } : null`, `undefined`, `false`, `void 0`), what the check cannot read (a
 *  call, a prop) and a constant that leads further than `DEPTH` -, so no branch is dropped: in it the earlier value of
 *  the attribute or property stays (`override`). */
function objectsOf(node: ts.Expression, consts: Consts, depth = 0): ts.ObjectLiteralExpression[] {
  const plain = unwrap(node);
  if (ts.isObjectLiteralExpression(plain)) return [plain];
  if (depth >= DEPTH) return [EMPTY_OBJECT];
  if (ts.isConditionalExpression(plain))
    return [...objectsOf(plain.whenTrue, consts, depth + 1), ...objectsOf(plain.whenFalse, consts, depth + 1)];
  if (ts.isBinaryExpression(plain)) {
    const operator = plain.operatorToken.kind;
    if (operator === ts.SyntaxKind.AmpersandAmpersandToken)
      return [EMPTY_OBJECT, ...objectsOf(plain.right, consts, depth + 1)];
    if (operator === ts.SyntaxKind.BarBarToken || operator === ts.SyntaxKind.QuestionQuestionToken)
      return [
        ...(neverLeft(plain.left, operator) ? [] : objectsOf(plain.left, consts, depth + 1)),
        ...objectsOf(plain.right, consts, depth + 1),
      ];
  }
  if (ts.isIdentifier(plain)) {
    const init = consts.get(plain);
    return init === undefined ? [EMPTY_OBJECT] : objectsOf(init, consts, depth + 1);
  }
  return [EMPTY_OBJECT];
}

/** The most alternatives a class expression or an attribute is split into; beyond it they are pooled into one. */
const ALTERNATIVES = 32;

/** A class string by its classes alone (each once, sorted): equal strings are one alternative. */
const classKey = (text: string): string =>
  [...new Set(text.split(/\s+/).filter((name) => name !== ''))].sort().join(' ');

/** Alternatives of class strings, equal ones once (the same text, runs of white space as one: a part of a template is
 *  joined to the next without a space, so the order of its classes still counts); only more than `ALTERNATIVES`
 *  distinct ones are pooled into one, so repeated alternatives never hide a row behind the cap. */
const capped = (texts: string[]): string[] => {
  const unique = [...new Map(texts.map((text) => [text.replace(/\s+/g, ' '), text])).values()];
  return unique.length > ALTERNATIVES ? [unique.join(' ')] : unique;
};

/** Whether an attribute or property holds classes (`className`, `class`), whose order and repetition mean nothing. */
const CLASS_NAMES = (name: string): boolean => name === 'className' || name === 'class';

/** A value of an attribute by what it says: a string of classes by its classes alone (`classKey`), any other string
 *  (a style value: `'1fr 1fr'` is not `'1fr'`, `'0 16px'` is not `'16px 0'`) by its text with runs of white space as
 *  one, anything else by its place in the file. */
const valueKey = (value: ts.Expression, classes: boolean): string => {
  if (!(ts.isStringLiteral(value) || ts.isNoSubstitutionTemplateLiteral(value))) return `${value.pos}:${value.end}`;
  return `'${classes ? classKey(value.text) : value.text.trim().replace(/\s+/g, ' ')}'`;
};

/** Alternatives of the values of one attribute or property, equal ones once (the same values, by `valueKey`; classes
 *  compared as classes only for `className` and `class`); only more than `ALTERNATIVES` distinct ones are pooled into
 *  one. */
function distinct(found: ts.Expression[][], classes: boolean): ts.Expression[][] {
  const key = (values: ts.Expression[]) => values.map((value) => valueKey(value, classes)).join(',');
  const unique = [...new Map(found.map((values) => [key(values), values])).values()];
  return unique.length > ALTERNATIVES ? [[...new Set(unique.flat())]] : unique;
}

/** Every combination of one alternative of `left` with one of `right`, each alternative a list of class values; equal
 *  alternatives once, beyond `ALTERNATIVES` distinct ones pooled into one. */
function combine(left: ts.Expression[][], right: ts.Expression[][]): ts.Expression[][] {
  return distinct(
    left.flatMap((one) => right.map((other) => [...one, ...other])),
    true,
  );
}

/** The alternatives after a later value of the attribute or property `name`, in source order: each alternative so far
 *  with each option, where a non-empty option replaces the value so far (the later value wins) and an empty one (a
 *  spread without that name, `cond && {…}` whose condition is false) keeps it; equal and empty options once, equal
 *  alternatives once (`distinct`), beyond `ALTERNATIVES` distinct ones pooled into one. */
function override(found: ts.Expression[][], options: ts.Expression[][], name: string): ts.Expression[][] {
  const classes = CLASS_NAMES(name);
  const choices = distinct(options, classes);
  return distinct(
    found.flatMap((current) => choices.map((option) => (option.length === 0 ? current : option))),
    classes,
  );
}

/** The value of the property `name` of an object literal, one list per alternative (empty without one): its own
 *  properties of that name and those of the objects spread into it, in source order, a later one replacing an earlier
 *  one, and each alternative of a spread condition on its own
 *  (`{ ...(open ? { className: 'flex' } : { className: 'flex flex-col' }) }` is two alternatives). */
function propertyAlternatives(
  object: ts.ObjectLiteralExpression,
  name: string,
  consts: Consts,
  depth = 0,
): ts.Expression[][] {
  let found: ts.Expression[][] = [[]];
  for (const property of object.properties) {
    if (ts.isPropertyAssignment(property) && property.name.getText() === name)
      found = override(found, [[property.initializer]], name);
    else if (ts.isShorthandPropertyAssignment(property) && property.name.text === name)
      found = override(found, [[property.name]], name);
    else if (ts.isSpreadAssignment(property) && depth < DEPTH) {
      const options = objectsOf(property.expression, consts).flatMap((inner) =>
        propertyAlternatives(inner, name, consts, depth + 1),
      );
      if (options.length > 0) found = override(found, options, name);
    }
  }
  return found;
}

/** The values of the property `name` of an object literal, every alternative pooled: what any alternative gives it. */
const properties = (object: ts.ObjectLiteralExpression, name: string, consts: Consts): ts.Expression[] => [
  ...new Set(propertyAlternatives(object, name, consts).flat()),
];

/** The value an element gives its attribute `name`, one list per alternative (empty without one): the attribute itself
 *  and the property of an object spread, in source order, a later non-empty value replacing an earlier one as React
 *  does, and each alternative of a conditional spread on its own (`{...(open ? { className: 'flex' } : { className:
 *  'flex flex-col' })}` is two alternatives; `className="flex" {...(stack && { className: 'flex flex-col' })}` is
 *  `flex` or `flex flex-col`; a literal after a spread replaces it). */
function attributeAlternatives(element: ts.JsxOpeningLikeElement, name: string, consts: Consts): ts.Expression[][] {
  let found: ts.Expression[][] = [[]];
  for (const item of element.attributes.properties) {
    if (ts.isJsxAttribute(item) && item.name.getText() === name && item.initializer !== undefined) {
      const init = item.initializer;
      if (ts.isStringLiteral(init)) found = override(found, [[init]], name);
      else if (ts.isJsxExpression(init) && init.expression !== undefined)
        found = override(found, [[init.expression]], name);
    } else if (ts.isJsxSpreadAttribute(item)) {
      const options = objectsOf(item.expression, consts).flatMap((object) =>
        propertyAlternatives(object, name, consts),
      );
      if (options.length > 0) found = override(found, options, name);
    }
  }
  return found;
}

/** The expressions an element gives its attribute `name`, every alternative pooled: what any alternative gives it. A
 *  kind read from a style or a role is one value, which is the finding in any alternative. */
const attribute = (element: ts.JsxOpeningLikeElement, name: string, consts: Consts): ts.Expression[] => [
  ...new Set(attributeAlternatives(element, name, consts).flat()),
];

/** The strings an expression may give a `className`: its literals, the text of a template, both sides of a condition and
 *  a constant string of the file; a property of another object is not followed (`styles.wide`). */
function strings(node: ts.Node, consts: Consts, depth = 0): string[] {
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) return [node.text];
  if (ts.isTemplateExpression(node))
    return [
      node.head.text,
      ...node.templateSpans.flatMap((span) => [span.literal.text, ...strings(span.expression, consts, depth)]),
    ];
  if (ts.isIdentifier(node)) {
    const init = consts.get(node);
    return init === undefined || depth >= DEPTH ? [] : strings(init, consts, depth + 1);
  }
  if (ts.isPropertyAccessExpression(node)) return [];
  const found: string[] = [];
  ts.forEachChild(node, (child) => {
    found.push(...strings(child, consts, depth));
  });
  return found;
}

/** The class strings an expression may give a `className`, one per alternative of its conditions: both sides of a
 *  condition, `cond && 'x'` as nothing or `x`, `a || b` and `a ?? b` as either, a template as every combination of
 *  the alternatives of its parts, a constant string of the file followed; anything else (a call, an element of an
 *  array) is one alternative of all its strings (`strings`). */
function alternatives(node: ts.Node, consts: Consts, depth = 0): string[] {
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) return [node.text];
  if (ts.isExpression(node) && unwrap(node) !== node) return alternatives(unwrap(node), consts, depth);
  if (depth >= DEPTH) return [strings(node, consts, depth).join(' ')];
  if (ts.isConditionalExpression(node))
    return capped([
      ...alternatives(node.whenTrue, consts, depth + 1),
      ...alternatives(node.whenFalse, consts, depth + 1),
    ]);
  if (ts.isBinaryExpression(node)) {
    const operator = node.operatorToken.kind;
    if (operator === ts.SyntaxKind.AmpersandAmpersandToken)
      return capped(['', ...alternatives(node.right, consts, depth + 1)]);
    if (operator === ts.SyntaxKind.BarBarToken || operator === ts.SyntaxKind.QuestionQuestionToken)
      return capped([...alternatives(node.left, consts, depth + 1), ...alternatives(node.right, consts, depth + 1)]);
  }
  if (ts.isTemplateExpression(node)) {
    let texts = [node.head.text];
    for (const span of node.templateSpans) {
      const options = alternatives(span.expression, consts, depth + 1);
      texts = capped(texts.flatMap((text) => options.map((option) => `${text}${option}${span.literal.text}`)));
    }
    return texts;
  }
  if (ts.isIdentifier(node)) {
    const init = consts.get(node);
    return init === undefined ? [''] : alternatives(init, consts, depth + 1);
  }
  return [strings(node, consts, depth).join(' ')];
}

/** One class of an element: its variant (`lg:`, `md:hover:`, empty without one) and its utility without `!`. */
interface Token {
  readonly name: string;
  readonly variant: string;
  readonly base: string;
}

/** The classes of an element per alternative of its `className` and `class`: each alternative of a conditional
 *  spread of attributes (`attributeAlternatives`), and in it each alternative of every value (`alternatives`). */
function tokenSets(element: ts.JsxOpeningLikeElement, consts: Consts): Token[][] {
  const groups = combine(
    attributeAlternatives(element, 'className', consts),
    attributeAlternatives(element, 'class', consts),
  );
  const texts = capped(
    groups.flatMap((group) => {
      let found = [''];
      for (const value of group) {
        const options = alternatives(value, consts);
        found = capped(found.flatMap((text) => options.map((option) => `${text} ${option}`)));
      }
      return found;
    }),
  );
  return texts.map(classesOf);
}

/** The classes of one class string. */
function classesOf(text: string): Token[] {
  return text
    .split(/\s+/)
    .filter((name) => name !== '')
    .map((name) => {
      // the variant ends at the last colon outside brackets (`lg:grid-cols-[repeat(2,minmax(0,1fr))]`)
      let depth = 0;
      let end = 0;
      for (let at = 0; at < name.length; at += 1) {
        const char = name[at];
        if (char === '[' || char === '(') depth += 1;
        else if (char === ']' || char === ')') depth -= 1;
        else if (char === ':' && depth === 0) end = at + 1;
      }
      return { name, variant: name.slice(0, end), base: name.slice(end).replace(/^!/, '') };
    });
}

/** The number of tracks of an arbitrary grid template (`minmax(0,1fr)_20rem`): the parts at the top level, a
 *  `repeat(<n>, <tracks>)` counting n times the tracks of its list (`repeat(1,1fr_1fr)` is two) and a
 *  `repeat(auto-fit|auto-fill, …)` counting as several. */
function tracks(template: string): number {
  const parts: string[] = [];
  let depth = 0;
  let current = '';
  for (const char of template) {
    if (char === '(') depth += 1;
    if (char === ')') depth -= 1;
    if ((char === '_' || char === ' ') && depth === 0) {
      if (current !== '') parts.push(current);
      current = '';
    } else current += char;
  }
  if (current !== '') parts.push(current);
  return parts.reduce((sum, part) => {
    const repeat = /^repeat\(([^,]+),(.*)\)$/.exec(part);
    if (repeat === null) return sum + 1;
    const count = Number(repeat[1]!.replace(/_/g, '').trim());
    if (!Number.isInteger(count)) return sum + 2;
    return sum + count * Math.max(1, tracks(repeat[2]!));
  }, 0);
}

/** Why a class makes its element hold several columns, or null. */
function columnsOf(base: string): string | null {
  const counted = /^grid-cols-(\d+)$/.exec(base);
  if (counted !== null) return Number(counted[1]) > 1 ? 'a grid of several columns' : null;
  const template = /^grid-cols-\[(.+)\]$/.exec(base);
  if (template !== null) return tracks(template[1]!) > 1 ? 'a grid of several columns' : null;
  if (base === 'grid-cols-subgrid') return 'a grid of several columns (a subgrid)';
  if (/^grid-flow-col(?:-dense)?$/.test(base) || /^auto-cols-/.test(base)) return 'a grid that adds columns';
  const columns = /^columns-(.+)$/.exec(base);
  if (columns !== null) return columns[1] === '1' ? null : 'columns';
  return null;
}

/** A share in percent below 100 (`50%`), or null. */
function share(value: string): number | null {
  const found = /^(\d+(?:\.\d+)?)%$/.exec(value.trim());
  if (found === null) return null;
  const percent = Number(found[1]);
  return percent < 100 ? percent : null;
}

/** Whether a class gives its element a fractional width. */
function fractional(base: string): boolean {
  const fraction = /^(?:w|basis)-(\d+)\/(\d+)$/.exec(base);
  if (fraction !== null) return Number(fraction[1]) < Number(fraction[2]);
  const percent = /^(?:w|basis|max-w)-\[([^\]]+)\]$/.exec(base);
  return percent !== null && share(percent[1]!) !== null;
}

/** The class that makes an element a row (the chart would stand beside its siblings), or null: `flex-row`,
 *  `flex-row-reverse`, or `flex` or `inline-flex` without a `flex-col` of no variant or of its own variant
 *  (`inline-flex flex-col` is a column). */
function rowOf(classes: readonly Token[]): string | null {
  const reversed = classes.find((token) => /^flex-row(?:-reverse)?$/.test(token.base));
  if (reversed !== undefined) return reversed.name;
  const column = new Set(
    classes.filter((token) => /^flex-col(?:-reverse)?$/.test(token.base)).map((token) => token.variant),
  );
  const flex = classes.find(
    (token) => (token.base === 'flex' || token.base === 'inline-flex') && !column.has('') && !column.has(token.variant),
  );
  return flex === undefined ? null : flex.name;
}

/** Whether a tag is React's fragment (`Fragment`, `React.Fragment`), which adds no box like `<>…</>`. */
const FRAGMENT = (tag: ts.JsxTagNameExpression): boolean =>
  (ts.isIdentifier(tag) && tag.text === 'Fragment') ||
  (ts.isPropertyAccessExpression(tag) &&
    ts.isIdentifier(tag.expression) &&
    tag.expression.text === 'React' &&
    tag.name.text === 'Fragment');

/** The children of a fragment (`<>…</>`, `<Fragment>…</Fragment>`, `<React.Fragment>…</React.Fragment>`, none of
 *  `<Fragment />`), or null for any other node. */
function fragmentChildren(node: ts.Node): readonly ts.JsxChild[] | null {
  if (ts.isJsxFragment(node)) return node.children;
  if (ts.isJsxElement(node) && FRAGMENT(node.openingElement.tagName)) return node.children;
  if (ts.isJsxSelfClosingElement(node) && FRAGMENT(node.tagName)) return [];
  return null;
}

/** The children of a JSX element with its fragments opened, at any depth (a fragment adds no box). */
function flatChildren(children: readonly ts.JsxChild[]): ts.JsxChild[] {
  return children.flatMap((child) => {
    const inner = fragmentChildren(child);
    return inner === null ? [child] : flatChildren(inner);
  });
}

/** What the components of a file return, each tag resolved by its binding (`componentReturns`), with the constants
 *  of the file. */
interface Returns {
  get(tag: ts.Identifier): readonly ts.Expression[] | undefined;
  readonly consts: Consts;
}

/** The most boxes a child of an element, or an expression in it, renders in one branch of its conditions: an element
 *  one; text that is no white space one; a comment (`{/* … *\/}`), white space (`{' '}`), `null`, `undefined` and a
 *  boolean literal none; a fragment the sum of the boxes of its children, fragments in it added up at any depth
 *  (`show && <>{wide && <><Chart /><Chart /></>}</>}` is two); a condition its larger branch (`a ? <Chart /> :
 *  <Chart />` is one); a literal array the sum of the boxes of its elements (`[<Chart key="a" />, <Chart key="b" />]`
 *  is two, also inside a fragment or a branch), a spread in it or among the children (`{...list}`) the boxes of the
 *  array it spreads when that is a literal or a constant of one (`[...[<Chart />, <Chart />]]` is two), else at least
 *  one; `cond && x` the boxes of `x`; `a || b` and `a ?? b` the larger side; a call whose callback renders JSX
 *  (`ids.map(…)`) several; an element of a component of the same file, resolved by its binding (`returns`), the most
 *  boxes one of its returns renders (`const Pair = () => <><Chart /><Chart /></>` is two), followed up to `DEPTH`
 *  components deep; any other element, and any other expression - one that renders JSX or a plain one (`{note}`,
 *  `{count}`) - one. */
function boxes(node: ts.JsxChild | ts.Expression, returns: Returns, depth = 0): number {
  const next = (inner: ts.JsxChild | ts.Expression) => boxes(inner, returns, depth);
  // a spread: the array it spreads, a literal or a constant of one, else at least one box; a constant is followed one
  // level deeper each time, so an array that spreads itself ends at `DEPTH`
  const spread = (expression: ts.Expression): number => {
    const plain = unwrap(expression);
    if (ts.isIdentifier(plain)) {
      const init = returns.consts.get(plain);
      const array = init === undefined ? undefined : unwrap(init);
      return array !== undefined && ts.isArrayLiteralExpression(array) && depth < DEPTH
        ? boxes(array, returns, depth + 1)
        : 1;
    }
    return ts.isArrayLiteralExpression(plain) ? next(plain) : Math.max(1, next(plain));
  };
  if (ts.isJsxText(node)) return node.text.trim() === '' ? 0 : 1;
  if (ts.isJsxExpression(node)) {
    if (node.expression === undefined) return 0;
    return node.dotDotDotToken === undefined ? next(node.expression) : spread(node.expression);
  }
  const inner = fragmentChildren(node);
  if (inner !== null) return inner.reduce((sum, child) => sum + next(child), 0);
  if (ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node)) {
    const tag = ts.isJsxElement(node) ? node.openingElement.tagName : node.tagName;
    const values = ts.isIdentifier(tag) ? returns.get(tag) : undefined;
    if (values === undefined || values.length === 0 || depth >= DEPTH) return 1;
    return Math.max(...values.map((value) => boxes(value, returns, depth + 1)));
  }
  const value = unwrap(node);
  if (value !== node) return next(value);
  if (ts.isStringLiteral(value) || ts.isNoSubstitutionTemplateLiteral(value)) return value.text.trim() === '' ? 0 : 1;
  if (
    value.kind === ts.SyntaxKind.NullKeyword ||
    value.kind === ts.SyntaxKind.TrueKeyword ||
    value.kind === ts.SyntaxKind.FalseKeyword ||
    (ts.isIdentifier(value) && value.text === 'undefined')
  )
    return 0;
  // a literal array renders each of its elements (`[<Chart key="a" />, <Chart key="b" />]` is two), a spread the
  // elements of the array it spreads
  if (ts.isArrayLiteralExpression(value))
    return value.elements.reduce(
      (sum, element) =>
        sum +
        (ts.isSpreadElement(element)
          ? spread(element.expression)
          : ts.isOmittedExpression(element)
            ? 0
            : next(element)),
      0,
    );
  // a call whose callback renders JSX (`ids.map((id) => <Chart key={id} id={id} />)`) repeats it: several boxes, also
  // in the return of a component of the file (`const All = () => <>{ids.map(…)}</>`), as the `map` written directly
  // in a row is (`repeated`)
  if (
    ts.isCallExpression(value) &&
    value.arguments.some(
      (argument) => (ts.isArrowFunction(argument) || ts.isFunctionExpression(argument)) && rendersJsx(argument.body),
    )
  )
    return 2;
  if (ts.isConditionalExpression(value)) return Math.max(next(value.whenTrue), next(value.whenFalse));
  if (ts.isBinaryExpression(value)) {
    const operator = value.operatorToken.kind;
    if (operator === ts.SyntaxKind.AmpersandAmpersandToken) return next(value.right);
    if (operator === ts.SyntaxKind.BarBarToken || operator === ts.SyntaxKind.QuestionQuestionToken)
      return Math.max(next(value.left), next(value.right));
  }
  return 1;
}

/** Whether a node is or holds JSX (an element, a self-closing element or a fragment). */
function rendersJsx(node: ts.Node): boolean {
  if (ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node) || ts.isJsxFragment(node)) return true;
  return ts.forEachChild(node, (child) => (rendersJsx(child) ? true : undefined)) === true;
}

/** Whether a child of an element is content beside a chart: it renders a box in some branch (`boxes`). */
const content = (child: ts.JsxChild, returns: Returns): boolean => boxes(child, returns) > 0;

/** Whether `inner` lies inside `outer`. */
const within = (inner: ts.Node, outer: ts.Node) =>
  inner.getStart() >= outer.getStart() && inner.getEnd() <= outer.getEnd();

/** A function of a file that may be a component, with its name, its body and the declaration its name is bound to
 *  (the function declaration, or the variable declaration of the constant). */
interface Component {
  readonly name: string;
  readonly body: ts.Node;
  readonly declaration: ts.Node;
}

/** The functions of a file with a name: function declarations and constants of an arrow function or a function
 *  expression, also wrapped in a call (`memo(function Row() {…})`, `forwardRef((props, ref) => …)`). */
function components(file: ts.SourceFile): Component[] {
  const found: Component[] = [];
  const visit = (node: ts.Node) => {
    if (ts.isFunctionDeclaration(node) && node.name !== undefined && node.body !== undefined)
      found.push({ name: node.name.text, body: node.body, declaration: node });
    if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && node.initializer !== undefined) {
      let init = unwrap(node.initializer);
      if (ts.isCallExpression(init) && init.arguments.length > 0) init = unwrap(init.arguments[0]!);
      if (ts.isArrowFunction(init) || ts.isFunctionExpression(init))
        found.push({ name: node.name.text, body: init.body, declaration: node });
      // a named function expression binds its own name inside its body (`const Tree = memo(function Tree() {…})`):
      // a recursive `<Tree />` in it resolves to the function expression, so it is a component under that binding too
      if (ts.isFunctionExpression(init) && init.name !== undefined)
        found.push({ name: init.name.text, body: init.body, declaration: init });
    }
    ts.forEachChild(node, visit);
  };
  visit(file);
  return found;
}

/** What the components of a file return, by the declaration of each (a name with a capital letter first): the body of
 *  an arrow function without a block, or the expressions of the `return` statements of a body, not of a function
 *  inside it. A tag resolves to the component its name is bound to in its scope, so two components of one name in
 *  different scopes are told apart. */
function componentReturns(file: ts.SourceFile, consts: Consts): Returns {
  const found = new Map<ts.Node, ts.Expression[]>();
  for (const { name, body, declaration } of components(file)) {
    if (!/^[A-Z]/.test(name)) continue;
    const values: ts.Expression[] = [];
    if (!ts.isBlock(body)) {
      if (ts.isExpression(body)) values.push(body);
    } else {
      const visit = (node: ts.Node) => {
        if (ts.isFunctionLike(node) || ts.isClassLike(node)) return;
        if (ts.isReturnStatement(node) && node.expression !== undefined) values.push(node.expression);
        ts.forEachChild(node, visit);
      };
      ts.forEachChild(body, visit);
    }
    found.set(declaration, values);
  }
  return {
    get: (tag) => {
      const declaration = consts.declaration(tag);
      return declaration === undefined ? undefined : found.get(declaration);
    },
    consts,
  };
}

/** The tags of a file that render a chart, each resolved by its binding. */
interface ChartTags {
  has(tag: ts.Identifier): boolean;
}

/** The tags of a file that render a chart: `Chart`, `LineChart` and every component of the file whose body renders one
 *  of them, level by level (a component that renders a component that renders a chart, up to `DEPTH`). A tag is a
 *  chart when the component its name is bound to in its scope renders one, so a component that shares its name with a
 *  chart component of another scope is not read as one. */
function chartTags(file: ts.SourceFile, consts: Consts): ChartTags {
  const found = components(file).filter((component) => /^[A-Z]/.test(component.name));
  const charting = new Set<ts.Node>();
  const tags: ChartTags = {
    has: (tag) => {
      if (CHARTS.includes(tag.text)) return true;
      const declaration = consts.declaration(tag);
      return declaration !== undefined && charting.has(declaration);
    },
  };
  const renders = (node: ts.Node): boolean => {
    if (
      (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) &&
      ts.isIdentifier(node.tagName) &&
      tags.has(node.tagName)
    )
      return true;
    return ts.forEachChild(node, (child) => (renders(child) ? true : undefined)) === true;
  };
  for (let level = 0; level < DEPTH; level += 1) {
    const added = found.filter((component) => !charting.has(component.declaration) && renders(component.body));
    if (added.length === 0) break;
    for (const component of added) charting.add(component.declaration);
  }
  return tags;
}

/** The kinds of place that put a chart beside other content or narrow it (module comment). */
type Kind = 'columns' | 'row' | 'cell' | 'fraction' | 'narrow' | 'width' | 'inset';

/** A flex column (`flex`/`inline-flex` with `flex-col`) or a grid: the containers whose alignment can narrow a child. */
const container = (classes: readonly Token[]): 'column' | 'grid' | null => {
  if (classes.some((token) => token.base === 'grid' || token.base === 'inline-grid')) return 'grid';
  const flex = classes.some((token) => token.base === 'flex' || token.base === 'inline-flex');
  const column = classes.some((token) => token.base === 'flex-col' || token.base === 'flex-col-reverse');
  return flex && column ? 'column' : null;
};

/** The alignments that do not stretch a child (ADR-3757 point 6.7): in a flex column `items-*` and `self-*`, in a grid
 *  these and `justify-items-*`, `justify-self-*`, `place-*`. */
const NARROWS = {
  column: { container: /^items-(start|center|end|baseline)$/, child: /^self-(start|center|end|baseline)$/ },
  grid: {
    container: /^(items|justify-items|place-items)-(start|center|end|baseline)$/,
    child: /^(self|justify-self|place-self)-(start|center|end|baseline)$/,
  },
} as const;

/** A width that does not stretch (ADR-3757 points 6.6 and 6.7): a maximum width of any size (a percent below 100 is
 *  a fractional width already), `w-fit`, `w-min`, `w-max`, an inline box that takes the width of its content
 *  (`inline-block`, `inline-flex`, `inline-grid`), a float, and a fixed flex basis (`basis-64`, `basis-px`,
 *  `basis-[20rem]`). `max-w-full`, `max-w-none`, `basis-full`, `basis-auto`, `basis-0` and `basis-[100%]` narrow
 *  nothing. */
const UNSTRETCHED = (base: string): boolean =>
  (/^max-w-/.test(base) && base !== 'max-w-full' && base !== 'max-w-none' && !fractional(base)) ||
  /^(w-fit|w-min|w-max|inline-block|inline-flex|inline-grid|float-(left|right|start|end))$/.test(base) ||
  /^basis-(?!0$)(\d+(?:\.\d+)?|px)$/.test(base) ||
  (/^basis-\[(.+)\]$/.test(base) && !/^basis-\[(\d+(?:\.\d+)?)%\]$/.test(base));

/** A horizontal margin (`ml-4`, `sm:ml-8`, `mx-4`, `m-4` for its left and right part, `ms-2`, `mr-auto`,
 *  `space-x-4`): an indentation between a chart and the page's content column, forbidden on every element between
 *  them. `mx-auto` and `m-auto` centre a width below the full (ADR-3757 point 6.7, not 6.8): that width is the finding,
 *  not the margin. A negative margin indents nothing. Horizontal padding is
 *  not read: the own padding of a container that spans the full width (a card, a section, the `Disclosure` panel's
 *  `pl-6`, a dialog, a table row across every column) is allowed, and whether a padded wrapper is such a container is
 *  left to the review. */
const INDENT = /^(?:(ml|mr|ms|me)-(?!0$)|(m|mx)-(?!0$|auto$)|space-x-(?!0$|reverse$))/;

/** The classes that give a row's child the whole line of a wrapping row: the full width or the full basis. */
const FULL_LINE = /^(?:w-full|w-\[100%\]|basis-full|basis-\[100%\])$/;

/** A width, basis or flex size of a row's child that is not the full width at any variant (`w-auto`, `w-1/2`,
 *  `basis-0`, `flex-1`, `flex-[…]`): with it the child may share a line of a wrapping row. The full width or basis
 *  (`FULL_LINE`), `grow` and `shrink`, and the classes of the child's own layout (`flex-col`, `flex-wrap`) leave it on
 *  its line; a basis of its width (`AUTO_BASIS`) leaves it there only on a full width (`FULL_WIDTH`). */
const NOT_FULL_LINE = /^(?:w-(?!full$|\[100%\]$)\S+|basis-(?!full$|auto$|\[100%\]$)\S+|flex-(?:1|\[.+\]))$/;

/** The classes that set a child's basis to its width (`flex-basis: auto`): with a variant they replace a `basis-full`
 *  of no variant from that variant on, and the child keeps the whole line only on a full width of no variant. */
const AUTO_BASIS = /^(?:basis-auto|flex-auto|flex-initial|flex-none)$/;

/** The full width of a row's child, which a basis of its width (`AUTO_BASIS`) keeps. */
const FULL_WIDTH = /^(?:w-full|w-\[100%\])$/;

/** Whether the classes of one alternative of a row's child keep it on a whole line of a wrapping row at every width: a
 *  full width or basis of no variant, no width, basis or flex size that is not the full width at any variant
 *  (`md:w-auto`, `md:basis-0`, `md:flex-1`), and a basis of its width at a variant (`md:basis-auto`, `md:flex-auto`,
 *  `md:flex-initial`, `md:flex-none`) only beside a full width of no variant (`w-full md:flex-auto` keeps the line,
 *  `basis-full md:flex-auto` does not). */
const keepsLine = (set: readonly Token[]): boolean =>
  set.some((token) => token.variant === '' && FULL_LINE.test(token.base)) &&
  !set.some((token) => NOT_FULL_LINE.test(token.base)) &&
  (!set.some((token) => token.variant !== '' && AUTO_BASIS.test(token.base)) ||
    set.some((token) => token.variant === '' && FULL_WIDTH.test(token.base)));

/** A width that is not the full width (`w-auto`, `w-fit`, `w-1/2`, `w-64`, `w-[20rem]`). */
const PART_WIDTH = /^w-(?!full$|\[100%\]$)\S+$/;

/** The alignments of a box that end its own stretching from their variant on: in a column `self-start|center|end|
 *  baseline|auto` (`self-auto` hands it back to the column's `items-*`), in a grid these and `justify-self-…` and
 *  `place-self-…` of the same values. */
const UNSTRETCH = {
  column: /^self-(start|center|end|baseline|auto)$/,
  grid: /^(self|justify-self|place-self)-(start|center|end|baseline|auto)$/,
} as const;

/** Whether the classes of one alternative of a box keep it at the full width of a column or grid at every width: a full
 *  width of no variant (`w-full`, `w-[100%]`) that no width of a variant ends (`w-full md:w-auto` is narrowed from
 *  `md`, `w-full md:w-full` is not), or `self-stretch` in a column, `justify-self-stretch` in a grid, of no variant
 *  that no alignment of a variant ends (`self-stretch md:self-start`). A basis or flex size sets the height in a
 *  column and nothing in a grid, so it ends no full width there. */
function fullAcross(set: readonly Token[], kind: 'column' | 'grid'): boolean {
  const wide =
    set.some((token) => token.variant === '' && FULL_WIDTH.test(token.base)) &&
    !set.some((token) => token.variant !== '' && PART_WIDTH.test(token.base));
  const stretch = kind === 'column' ? 'self-stretch' : 'justify-self-stretch';
  const stretched =
    set.some((token) => token.variant === '' && token.base === stretch) &&
    !set.some((token) => token.variant !== '' && UNSTRETCH[kind].test(token.base));
  return wide || stretched;
}

/** The style properties of a horizontal margin (point 6.8), of several columns (points 6.1 and 6.2) and of a maximum
 *  width (point 6.6). */
const STYLE_MARGIN = [
  'margin',
  'marginLeft',
  'marginRight',
  'marginInline',
  'marginInlineStart',
  'marginInlineEnd',
] as const;
const STYLE_COLUMNS = ['gridTemplateColumns', 'columnCount', 'columnWidth', 'columns'] as const;

/** Why the element `outer` puts the chart `chart` beside other content, per kind; `child` is the child of `outer` the
 *  chart stands in, fragments opened (null when the chart is given to `outer` as a prop), `box` the element that child
 *  renders around the chart in the chart's branch - the child itself, or the element a condition, a `&&` or a
 *  fragment in it renders (`{open && <div className="basis-full"><Chart /></div>}`), or the chart itself; null with
 *  no child -, `repeated` whether a callback between them repeats it (`map`), `returns` what the components of the
 *  file return. */
function placeOffences(
  outer: ts.JsxOpeningLikeElement,
  child: ts.JsxChild | null,
  box: ts.JsxOpeningLikeElement | null,
  repeated: boolean,
  consts: Consts,
  returns: Returns,
): { readonly kind: Kind; readonly what: string }[] {
  const found: { kind: Kind; what: string }[] = [];
  // every alternative of a conditional class on its own, of the element and of the box the chart stands in: the
  // element is a row, or a column or grid that narrows the box, if any alternative makes it one; a box keeps the whole
  // line or the full width only if every alternative does. The kinds of a single class (columns, a fraction, a width
  // that does not stretch, an indentation) are the same whether read per alternative or pooled: any alternative that
  // holds the class is the finding
  const sets = tokenSets(outer, consts);
  const classes = sets.flat();
  const own = box === null ? [[]] : tokenSets(box, consts);
  const columns = classes.find((token) => columnsOf(token.base) !== null);
  if (columns !== undefined) found.push({ kind: 'columns', what: `${columnsOf(columns.base)!} (${columns.name})` });
  const rows = sets.filter((set) => rowOf(set) !== null);
  const row = rows.length === 0 ? null : rowOf(rows[0]!);
  if (row !== null) {
    const element = ts.isJsxElement(outer.parent) ? outer.parent : null;
    const siblings =
      element === null || child === null
        ? []
        : flatChildren(element.children).filter((other) => other !== child && content(other, returns));
    // the chart's own child renders several boxes in one branch of its conditions (`show && <><Chart /><Chart /></>`),
    // also through a component of the file (`<Pair />` of `const Pair = () => <><Chart /><Chart /></>`)
    const crowded = child !== null && boxes(child, returns) > 1;
    // the box the chart stands in, when it takes the whole line of a wrapping row, is no part of the row, as long as
    // the row wraps at every width in every alternative that makes it a row (a `flex-nowrap` of any variant ends the
    // wrapping from that variant on) and the box keeps the whole line at every width in every alternative (`keepsLine`)
    const wraps = rows.every(
      (set) =>
        set.some((token) => token.variant === '' && token.base === 'flex-wrap') &&
        !set.some((token) => token.base === 'flex-nowrap'),
    );
    const ownLine = wraps && box !== null && own.every(keepsLine);
    if (!ownLine && (siblings.length > 0 || repeated || crowded))
      found.push({ kind: 'row', what: `a row beside other content (${row})` });
  }
  const tag = ts.isIdentifier(outer.tagName) ? outer.tagName.text : '';
  const role = attribute(outer, 'role', consts).flatMap((value) => plainValues(value, consts));
  if (tag === 'td' || tag === 'th') found.push({ kind: 'cell', what: `a cell of a table (<${tag}>)` });
  else if (role.includes('cell') || role.includes('gridcell'))
    found.push({ kind: 'cell', what: `a cell of a table (role="${String(role[0])}")` });
  const fraction = classes.find((token) => fractional(token.base));
  if (fraction !== undefined) found.push({ kind: 'fraction', what: `a fractional width (${fraction.name})` });
  else {
    const styled = styleOf(outer, ['width', 'flexBasis', 'maxWidth'], consts).flatMap(([name, plain]) =>
      typeof plain === 'string' && share(plain) !== null ? [`${name}: ${plain}`] : [],
    );
    if (styled.length > 0) found.push({ kind: 'fraction', what: `a fractional width (${styled[0]!})` });
  }
  // a column or grid that narrows the box the chart stands in, by its own alignment or the box's, in any pair of an
  // alternative of the element and one of the box; a box of the full width at every width in its alternative is not
  // narrowed (`fullAcross`)
  const narrowed = sets.flatMap((set) => {
    const kind = container(set);
    if (kind === null) return [];
    return own.flatMap((boxSet) => {
      if (fullAcross(boxSet, kind)) return [];
      const narrow =
        boxSet.find((token) => NARROWS[kind].child.test(token.base)) ??
        set.find((token) => NARROWS[kind].container.test(token.base));
      return narrow === undefined ? [] : [{ kind, narrow }];
    });
  });
  if (narrowed.length > 0) {
    const { kind, narrow } = narrowed[0]!;
    const what = kind === 'column' ? 'a flex column' : 'a grid';
    found.push({ kind: 'narrow', what: `${what} that narrows it (${narrow.name})` });
  }
  // a width that does not stretch, in a class or the style `maxWidth` of a length (a percent is a fraction above)
  const unstretched = classes.find((token) => UNSTRETCHED(token.base));
  const maxWidth = styleOf(outer, ['maxWidth'], consts).find(
    ([, plain]) => typeof plain === 'number' || (plain !== 'none' && plain !== '100%' && share(plain) === null),
  );
  if (unstretched !== undefined)
    found.push({ kind: 'width', what: `a width that does not stretch (${unstretched.name})` });
  else if (maxWidth !== undefined)
    found.push({ kind: 'width', what: `a width that does not stretch (maxWidth: ${String(maxWidth[1])})` });
  // several columns in the style: a template of more than one track, CSS columns
  if (columns === undefined) {
    const styledColumns = styleOf(outer, STYLE_COLUMNS, consts).find(([name, plain]) =>
      name === 'gridTemplateColumns'
        ? typeof plain === 'string' && tracks(plain.trim().replace(/\s+/g, '_')) > 1
        : plain !== 1 && plain !== '1',
    );
    if (styledColumns !== undefined) {
      const [name, plain] = styledColumns;
      found.push({ kind: 'columns', what: `several columns (${name}: ${String(plain)})` });
    }
  }
  const indent = classes.find((token) => INDENT.test(token.base));
  const margin = styleOf(outer, STYLE_MARGIN, consts).find(([name, plain]) => horizontalMargin(name, plain));
  if (indent !== undefined) found.push({ kind: 'inset', what: `an indentation (${indent.name})` });
  else if (margin !== undefined)
    found.push({ kind: 'inset', what: `an indentation (${margin[0]}: ${String(margin[1])})` });
  return found;
}

/** Whether a margin in a style indents across the width: its left or right part is a length other than 0 (`margin`
 *  counts for its left and right part, `'8px 0'` for none), `auto` centres (a width below the full, not this kind),
 *  and a negative margin indents nothing. */
function horizontalMargin(name: string, plain: string | number): boolean {
  const indents = (part: string | number) =>
    part !== 0 && !/^-/.test(String(part)) && !/^(0[a-z%]*|auto)$/.test(String(part).trim());
  if (name !== 'margin' || typeof plain === 'number') return indents(plain);
  const parts = plain.trim().split(/\s+/);
  const right = parts[1] ?? parts[0]!;
  const left = parts[3] ?? right;
  return indents(left) || indents(right);
}

/** The plain values (a string or a number) of the style properties `names` of an element, with their names. */
function styleOf(
  element: ts.JsxOpeningLikeElement,
  names: readonly string[],
  consts: Consts,
): [string, string | number][] {
  // every alternative of a conditional style on its own (`objectsOf`); each kind read from a style is one property, so
  // a property any alternative gives the element is the finding
  return attribute(element, 'style', consts).flatMap((value) =>
    objectsOf(value, consts).flatMap((object) =>
      names.flatMap((name) =>
        properties(object, name, consts).flatMap((expression) =>
          plainValues(expression, consts).flatMap((plain): [string, string | number][] =>
            typeof plain === 'string' || typeof plain === 'number' ? [[name, plain]] : [],
          ),
        ),
      ),
    ),
  );
}

/** Every place of the file at `path` (relative to `web/src`) of content `text` that puts a chart beside other content
 *  (module comment): one finding per offending element and kind. */
function placeFindings(path: string, text: string): string[] {
  if (SHARED(path) || !/<(?:Line)?Chart\b/.test(text)) return [];
  const file = parse(path, text);
  const consts = constants(file);
  const tags = chartTags(file, consts);
  const returns = componentReturns(file, consts);
  const found = new Map<string, string>();
  const visit = (node: ts.Node) => {
    if (
      (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) &&
      ts.isIdentifier(node.tagName) &&
      tags.has(node.tagName)
    ) {
      const name = node.tagName.text;
      const line = file.getLineAndCharacterOfPosition(node.getStart(file)).line + 1;
      // the chart as a node among JSX children: `<Chart>…</Chart>` is a JsxElement around its opening element
      const self: ts.Node = ts.isJsxOpeningElement(node) ? node.parent : node;
      let repeated = false;
      // the nearest element below the current one that holds the chart (at first the chart itself): the box the chart
      // stands in, in its branch, when it lies in the child of the current element that holds the chart
      let inner: { node: ts.Node; opening: ts.JsxOpeningLikeElement } = { node: self, opening: node };
      for (let at: ts.Node | undefined = self.parent; at !== undefined; at = at.parent) {
        if (ts.isArrowFunction(at) || ts.isFunctionExpression(at)) {
          // a callback given to a call inside JSX (`rows.map(…)`) repeats the chart; a component's own function ends
          // the walk at its declaration, where no JSX encloses it any more
          if (ts.isCallExpression(at.parent)) repeated = true;
        }
        // a fragment (`<>…</>`, `<Fragment>`, `<React.Fragment>`) adds no box: its children are the children of the
        // element around it
        if (fragmentChildren(at) !== null) continue;
        const outer = ts.isJsxElement(at) ? at.openingElement : ts.isJsxSelfClosingElement(at) ? at : null;
        if (outer === null) continue;
        const child = ts.isJsxElement(at)
          ? (flatChildren(at.children).find((candidate) => within(self, candidate)) ?? null)
          : null;
        const box = child !== null && within(inner.node, child) ? inner.opening : null;
        for (const offence of placeOffences(outer, child, box, repeated, consts, returns)) {
          const key = `${outer.getStart(file)}:${offence.kind}`;
          if (!found.has(key)) found.set(key, `${path}:${line}: <${name}> stands in ${offence.what}`);
        }
        // above this element the chart is one child among its siblings; a callback further up repeats it again
        repeated = false;
        inner = { node: at, opening: outer };
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(file);
  return [...found.values()];
}

/** The files of `web/src` with their path relative to it. */
const sources = () =>
  files(ROOT).map((path) => ({ path: relative(ROOT, path).split(sep).join('/'), text: readFileSync(path, 'utf8') }));

describe('every chart fills the full width (ADR-3757)', () => {
  it('puts no chart of web/src beside other content, at any width', () => {
    const found = sources().flatMap(({ path, text }) => placeFindings(path, text));
    expect(
      found,
      'a chart beside other content: see CONTRIBUTING.md "Every chart fills the full width" (ADR-3757)',
    ).toEqual([]);
  });

  it('reads the charts it guards: every file that renders one is read', () => {
    // the guard reads what holds `<Chart` or `<LineChart`; a chart renamed on import would pass unread
    const renamed = sources().filter(
      ({ path, text }) => /import\s*\{[^}]*\b(?:Chart|LineChart)\s+as\s+\w+/.test(text) && !SHARED(path),
    );
    expect(renamed.map(({ path }) => path)).toEqual([]);
  });

  it('fails on each place that puts a chart beside other content, once', () => {
    const path = 'ui/screens/x/Trend.tsx';
    const offenders: readonly (readonly [string, string])[] = [
      // a grid of several columns: from a breakpoint, by number, by template and repeated
      [
        '<div className="grid gap-2 lg:grid-cols-2"><Chart id="a" {...props} /><Chart id="b" {...props} /></div>',
        'a grid of several columns (lg:grid-cols-2)',
      ],
      [
        '<div className="grid grid-cols-3"><Chart id="a" {...props} /></div>',
        'a grid of several columns (grid-cols-3)',
      ],
      [
        '<div className="grid md:grid-cols-[minmax(0,1fr)_20rem]"><Chart id="a" {...props} /><aside /></div>',
        'a grid of several columns (md:grid-cols-[minmax(0,1fr)_20rem])',
      ],
      [
        '<ul className="grid grid-cols-[repeat(auto-fit,minmax(180px,1fr))]">{ids.map((id) => <li key={id}><Chart id={id} /></li>)}</ul>',
        'a grid of several columns',
      ],
      ['<div className="grid lg:grid-flow-col"><Chart id="a" {...props} /></div>', 'a grid that adds columns'],
      // a span over every column exempts nothing: the chart stands outside such a grid
      [
        '<div className="grid gap-4 lg:grid-cols-2"><p>a</p><p>b</p><div className="col-span-full"><Chart id="a" {...props} /></div></div>',
        'a grid of several columns (lg:grid-cols-2)',
      ],
      [
        '<section className="grid md:grid-cols-2"><div className="md:col-span-2 w-full"><LineChart title="t" series={[]} xLabels={[]} /></div><p>text</p></section>',
        'a grid of several columns (md:grid-cols-2)',
      ],
      [
        '<div className="grid grid-cols-1 sm:grid-cols-2 [&>*]:col-span-full"><Chart id="a" {...props} /></div>',
        'a grid of several columns (sm:grid-cols-2)',
      ],
      // columns
      ['<div className="md:columns-2"><Chart id="a" {...props} /></div>', 'columns (md:columns-2)'],
      // a row: from a breakpoint, plain `flex`, `inline-flex`, a class of a constant in a template
      [
        '<div className="flex flex-col md:flex-row"><Chart id="a" {...props} /><p>text</p></div>',
        'a row beside other content (md:flex-row)',
      ],
      ['<div className="flex gap-2"><Chart id="a" {...props} /><p>text</p></div>', 'a row beside other content (flex)'],
      [
        'const ROW = \'flex items-start\';\n<div className={`${ROW} gap-4`}><Chart id="a" {...props} />{note && <p>{note}</p>}</div>',
        'a row beside other content (flex)',
      ],
      // `flex` with `flex-col` only from a breakpoint: a row below it
      [
        '<div className="flex lg:flex-col"><Chart id="a" {...props} /><p>text</p></div>',
        'a row beside other content (flex)',
      ],
      // two charts side by side in a row: one finding for the row
      [
        '<div className="flex gap-4"><Chart id="a" {...props} /><LineChart title="t" series={[]} xLabels={[]} /></div>',
        'a row beside other content (flex)',
      ],
      // charts repeated side by side by a callback, with no other sibling
      ['<div className="flex">{ids.map((id) => <Chart key={id} id={id} />)}</div>', 'a row beside other content'],
      // a cell of a table
      [
        '<table><tbody><tr><td><Chart id="a" {...props} /></td><td>text</td></tr></tbody></table>',
        'a cell of a table (<td>)',
      ],
      ['<div role="cell"><Chart id="a" {...props} /></div>', 'a cell of a table (role="cell")'],
      // a fractional width: a fraction, a percent class, a percent style
      ['<div className="w-full lg:w-1/2"><Chart id="a" {...props} /></div>', 'a fractional width (lg:w-1/2)'],
      ['<div className="basis-1/3"><Chart id="a" {...props} /></div>', 'a fractional width (basis-1/3)'],
      ['<div className="w-[50%]"><Chart id="a" {...props} /></div>', 'a fractional width (w-[50%])'],
      ['<div style={{ width: \'40%\' }}><Chart id="a" {...props} /></div>', 'a fractional width (width: 40%)'],
      // a component of the same file that renders a chart, and one that renders that one
      [
        'function Trend() { return <Chart id="t" {...props} />; }\n<div className="grid lg:grid-cols-2"><Trend /><Trend /></div>',
        '<Trend> stands in a grid of several columns (lg:grid-cols-2)',
      ],
      [
        'const Inner = () => <LineChart title="t" series={[]} xLabels={[]} />;\nfunction Outer() { return <section><Inner /></section>; }\n<div className="flex"><Outer /><p>text</p></div>',
        '<Outer> stands in a row beside other content (flex)',
      ],
      // a prop that takes the chart: the element that gets it encloses it
      ['<Card className="grid-cols-2" body={<Chart id="a" {...props} />} />', 'a grid of several columns'],
      // a flex column or a grid that narrows it: by its own alignment, from a breakpoint, or by the child's
      [
        '<div className="flex flex-col items-start gap-1"><button type="button">Open</button><Chart id="a" {...props} /></div>',
        'a flex column that narrows it (items-start)',
      ],
      ['<div className="flex flex-col md:items-center"><Chart id="a" {...props} /></div>', '(md:items-center)'],
      [
        '<div className="flex flex-col"><div className="self-center"><Chart id="a" {...props} /></div></div>',
        'a flex column that narrows it (self-center)',
      ],
      [
        '<div className="grid justify-items-center"><Chart id="a" {...props} /></div>',
        'a grid that narrows it (justify-items-center)',
      ],
      // a component of the same file that renders a chart, given to a column that narrows its items
      [
        'function Panel() { return <div className="flex w-full flex-col"><Chart id="a" {...props} /></div>; }\n<div className="flex flex-col items-start"><button type="button">Open</button><Panel /></div>',
        '<Panel> stands in a flex column that narrows it (items-start)',
      ],
      // an indentation between the chart and the page's content column: a subagent's chat row, a margin of both sides
      [
        '<li className="ml-4 border-l-2 border-gray-200 pl-4 sm:ml-8"><Chart id="a" {...props} /></li>',
        'an indentation (ml-4)',
      ],
      ['<div className="sm:mx-4"><LineChart title="t" series={[]} xLabels={[]} /></div>', 'an indentation (sm:mx-4)'],
      ['<div className="flex flex-col space-x-4"><Chart id="a" {...props} /></div>', 'an indentation (space-x-4)'],
      ['<div style={{ marginLeft: 16 }}><Chart id="a" {...props} /></div>', 'an indentation (marginLeft: 16)'],
      // the shorthand of all sides counts for its left and right part
      ['<div className="md:m-4"><Chart id="a" {...props} /></div>', 'an indentation (md:m-4)'],
      ['<div style={{ margin: \'0 16px\' }}><Chart id="a" {...props} /></div>', 'an indentation (margin: 0 16px)'],
      // the alignment of a grid that does not stretch (ADR-3757 point 6.7)
      ['<div className="grid items-center"><Chart id="a" {...props} /></div>', 'a grid that narrows it (items-center)'],
      // a width that does not stretch: a maximum width of any size, a width of its content, an inline block, a float
      [
        '<div className="w-full max-w-3xl"><Chart id="a" {...props} /></div>',
        'a width that does not stretch (max-w-3xl)',
      ],
      ['<div className="md:w-fit"><Chart id="a" {...props} /></div>', 'a width that does not stretch (md:w-fit)'],
      ['<span className="inline-block"><Chart id="a" {...props} /></span>', '(inline-block)'],
      ['<div className="lg:float-left"><Chart id="a" {...props} /></div>', '(lg:float-left)'],
      ['<div style={{ maxWidth: \'40rem\' }}><Chart id="a" {...props} /></div>', '(maxWidth: 40rem)'],
      // a subgrid, columns added by `auto-cols-*`, several columns in the style
      ['<div className="grid grid-cols-subgrid"><Chart id="a" {...props} /></div>', 'a subgrid'],
      ['<div className="grid auto-cols-fr"><Chart id="a" {...props} /></div>', 'a grid that adds columns'],
      [
        "<div style={{ display: 'grid', gridTemplateColumns: '1fr 20rem' }}><Chart id=\"a\" {...props} /></div>",
        'several columns (gridTemplateColumns: 1fr 20rem)',
      ],
      ['<div style={{ columnCount: 2 }}><Chart id="a" {...props} /></div>', 'several columns (columnCount: 2)'],
      // a sibling given as a plain expression in a row
      ['<div className="flex gap-2"><Chart id="a" {...props} />{note}</div>', 'a row beside other content (flex)'],
      [
        '<div className="flex items-center gap-2"><Chart id="a" {...props} />{count} rows</div>',
        'a row beside other content (flex)',
      ],
      // `inline-flex flex-col` is a column, no row: its finding is the inline box that takes the width of its content
      [
        '<div className="inline-flex flex-col gap-2"><Chart id="a" {...props} /><p>text</p></div>',
        'a width that does not stretch (inline-flex)',
      ],
      // a wrapping row that stops wrapping from a breakpoint: from `md` the two full-width wrappers share a line
      [
        '<div className="flex flex-wrap md:flex-nowrap gap-4"><div className="w-full min-w-0"><Chart id="a" {...props} /></div><div className="w-full min-w-0"><Chart id="b" {...props} /></div></div>',
        'a row beside other content (flex)',
      ],
      // each alternative of a conditional class on its own: a row in one of them, a grid of two columns in a template
      [
        '<div className={open ? \'flex flex-col\' : \'flex\'}><Chart id="a" {...props} /><Chart id="b" {...props} /></div>',
        'a row beside other content (flex)',
      ],
      [
        '<div className={`gap-4 ${wide ? \'grid grid-cols-2\' : \'grid\'}`}><Chart id="a" {...props} /><Chart id="b" {...props} /></div>',
        'a grid of several columns (grid-cols-2)',
      ],
      // two charts in one branch of a child of a row: a fragment behind a condition
      [
        '<div className="flex gap-2">{show && <><Chart id="a" {...props} /><Chart id="b" {...props} /></>}</div>',
        'a row beside other content (flex)',
      ],
      [
        '<div className="flex gap-2">{a ? <><Chart id="a" {...props} /><Chart id="b" {...props} /></> : null}</div>',
        'a row beside other content (flex)',
      ],
      // a child of a wrapping row that leaves the whole line from a breakpoint
      [
        '<div className="flex flex-wrap gap-4"><div className="w-full md:w-auto md:flex-1"><Chart id="a" {...props} /></div><p>text</p></div>',
        'a row beside other content (flex)',
      ],
      [
        '<div className="flex flex-wrap gap-4"><div className="basis-full md:basis-0"><Chart id="a" {...props} /></div><p>text</p></div>',
        'a row beside other content (flex)',
      ],
      // a basis of its width at a variant replaces a full basis of no variant: the child shares the line from there
      [
        '<div className="flex flex-wrap gap-4"><div className="basis-full md:basis-auto"><Chart id="a" {...props} /></div><p>text</p></div>',
        'a row beside other content (flex)',
      ],
      [
        '<div className="flex flex-wrap gap-4"><div className="basis-full md:flex-auto"><Chart id="a" {...props} /></div><p>text</p></div>',
        'a row beside other content (flex)',
      ],
      [
        '<div className="flex flex-wrap gap-4"><div className="basis-full md:flex-none"><Chart id="a" {...props} /></div><p>text</p></div>',
        'a row beside other content (flex)',
      ],
      // two charts in one branch of a nested fragment, and in `Fragment` and `React.Fragment`, which add no box
      [
        '<div className="flex gap-2">{show && <>{wide && <><Chart id="a" {...props} /><Chart id="b" {...props} /></>}</>}</div>',
        'a row beside other content (flex)',
      ],
      [
        '<div className="flex gap-2"><Fragment><Chart id="a" {...props} /><Chart id="b" {...props} /></Fragment></div>',
        'a row beside other content (flex)',
      ],
      [
        '<div className="flex gap-2"><React.Fragment key="k"><Chart id="a" {...props} /></React.Fragment><p>text</p></div>',
        'a row beside other content (flex)',
      ],
      // a column that narrows the box in one alternative of the box's class
      [
        '<div className="flex flex-col items-start"><div className={open ? \'w-full\' : \'min-w-0\'}><Chart id="a" {...props} /></div></div>',
        'a flex column that narrows it (items-start)',
      ],
      // a full width of the box that a width of a variant ends, and a stretch that an alignment of a variant ends
      [
        '<div className="flex flex-col items-start"><div className="w-full md:w-auto"><Chart id="a" {...props} /></div></div>',
        'a flex column that narrows it (items-start)',
      ],
      [
        '<div className="flex flex-col items-start"><div className="self-stretch md:self-start"><Chart id="a" {...props} /></div></div>',
        'a flex column that narrows it (md:self-start)',
      ],
      // a component of the same file that returns two charts, alone in a row: an arrow function and a `return`
      [
        'const Pair = () => <><Chart id="a" {...props} /><Chart id="b" {...props} /></>;\n<div className="flex"><Pair /></div>',
        '<Pair> stands in a row beside other content (flex)',
      ],
      [
        'function Pair() { if (none) return null; return <><Chart id="a" {...props} /><LineChart title="t" series={[]} xLabels={[]} /></>; }\n<div className="flex gap-2"><Pair /></div>',
        '<Pair> stands in a row beside other content (flex)',
      ],
      // a component of the same file that repeats a chart by a callback, alone in a row
      [
        'const All = () => <>{ids.map((id) => <Chart key={id} id={id} />)}</>;\n<div className="flex"><All /></div>',
        '<All> stands in a row beside other content (flex)',
      ],
      // two components of one name in different scopes: only the one that returns two charts is named, in either order
      [
        'function A() { const Item = () => <Chart id="a" {...props} />; return <div className="flex"><Item /></div>; }\nfunction B() { const Item = () => <><Chart id="a" {...props} /><Chart id="b" {...props} /></>; return <div className="flex"><Item /></div>; }',
        '<Item> stands in a row beside other content (flex)',
      ],
      [
        'function B() { const Item = () => <><Chart id="a" {...props} /><Chart id="b" {...props} /></>; return <div className="flex"><Item /></div>; }\nfunction A() { const Item = () => <Chart id="a" {...props} />; return <div className="flex"><Item /></div>; }',
        '<Item> stands in a row beside other content (flex)',
      ],
      // a conditional spread of attributes whose one alternative is a row around two charts
      [
        '<div {...(open ? { className: \'flex\' } : { className: \'flex flex-col\' })}><Chart id="a" {...props} /><Chart id="b" {...props} /></div>',
        'a row beside other content (flex)',
      ],
      // `cond && {…}` spread is also the empty object: a box without its full width, a row without its column
      [
        '<div className="flex flex-wrap gap-4"><div {...(wide && { className: \'w-full\' })}><Chart id="a" {...props} /></div><p>text</p></div>',
        'a row beside other content (flex)',
      ],
      [
        '<div className="flex" {...(stack && { className: \'flex flex-col\' })}><Chart id="a" {...props} /><Chart id="b" {...props} /></div>',
        'a row beside other content (flex)',
      ],
      // a branch of a conditional spread that spreads nothing keeps the earlier value: a class, a style, `void 0`
      [
        '<div className="w-1/2" {...(wide ? { className: \'w-full\' } : null)}><Chart id="a" {...props} /></div>',
        'a fractional width (w-1/2)',
      ],
      [
        "<div style={{ width: '50%', ...(wide ? { width: '100%' } : undefined) }}><Chart id=\"a\" {...props} /></div>",
        'a fractional width (width: 50%)',
      ],
      [
        '<div className="w-1/2" {...(wide ? { className: \'w-full\' } : void 0)}><Chart id="a" {...props} /></div>',
        'a fractional width (w-1/2)',
      ],
      // a constant that leads further than `DEPTH` is not read: its branch keeps the earlier value, the other is full
      [
        'const c0 = { className: \'w-full\' };\nconst c1 = c0;\nconst c2 = c1;\nconst c3 = c2;\nconst c4 = c3;\nconst c5 = c4;\nconst c6 = c5;\nconst c7 = c6;\nconst c8 = c7;\nconst c9 = c8;\n<div className="w-1/2" {...(wide ? c9 : { className: \'w-full\' })}><Chart id="a" {...props} /></div>',
        'a fractional width (w-1/2)',
      ],
      // an unknown left side of `||` and `??` keeps the earlier value, and so does `false ?? …`, which is `false`
      [
        '<div className="w-1/2" {...(opts || { className: \'w-full\' })}><Chart id="a" {...props} /></div>',
        'a fractional width (w-1/2)',
      ],
      [
        '<div className="w-1/2" {...(opts ?? { className: \'w-full\' })}><Chart id="a" {...props} /></div>',
        'a fractional width (w-1/2)',
      ],
      [
        '<div className="w-1/2" {...(false ?? { className: \'w-full\' })}><Chart id="a" {...props} /></div>',
        'a fractional width (w-1/2)',
      ],
      // a later spread replaces the earlier literal in one alternative
      [
        '<div className="flex flex-col" {...(row ? { className: \'flex\' } : {})}><Chart id="a" {...props} /><Chart id="b" {...props} /></div>',
        'a row beside other content (flex)',
      ],
      // a recursive chart component under its named function expression, wrapped in `memo` and plain
      [
        'const Tree = memo(function Tree() { return <section><Chart id="a" {...props} /><div className="flex"><Tree /><p>text</p></div></section>; });',
        '<Tree> stands in a row beside other content (flex)',
      ],
      [
        'const Tree = function Tree() { return <section><Chart id="a" {...props} /><div className="flex"><Tree /><p>text</p></div></section>; };',
        '<Tree> stands in a row beside other content (flex)',
      ],
      // an overloaded chart component: its overload signatures bind nothing, the implementation is the component
      [
        'function Trend(props: A): JSX.Element;\nfunction Trend(props: B): JSX.Element;\nfunction Trend(props: A | B) { return <Chart id="a" {...props} />; }\n<div className="flex"><Trend /><p>text</p></div>',
        '<Trend> stands in a row beside other content (flex)',
      ],
      // repeated alternatives are one: three spreads of the same class, and a template of 64 combinations of two
      // distinct class strings, still show the row instead of being pooled behind the cap
      [
        '<div className="flex flex-col" {...(a ? { className: \'flex\' } : {})} {...(b ? { className: \'flex\' } : {})} {...(c ? { className: \'flex\' } : {})}><Chart id="a" {...props} /><Chart id="b" {...props} /></div>',
        'a row beside other content (flex)',
      ],
      [
        "<div className={`${row ? 'flex' : 'flex flex-col'} ${a ? 'gap-2' : 'gap-2'} ${b ? 'gap-2' : 'gap-2'} ${c ? 'gap-2' : 'gap-2'} ${d ? 'gap-2' : 'gap-2'} ${e ? 'gap-2' : 'gap-2'}`}><Chart id=\"a\" {...props} /><Chart id=\"b\" {...props} /></div>",
        'a row beside other content (flex)',
      ],
      // style values that differ only in the order or number of their parts stay apart: a template of two tracks or
      // one, a margin across the width or along the height
      [
        "<div style={{ display: 'grid', ...(wide ? { gridTemplateColumns: '1fr 1fr' } : { gridTemplateColumns: '1fr' }) }}><Chart id=\"a\" {...props} /></div>",
        'several columns (gridTemplateColumns: 1fr 1fr)',
      ],
      [
        "<div style={{ ...(a ? { margin: '0 16px' } : { margin: '16px 0' }) }}><Chart id=\"a\" {...props} /></div>",
        'an indentation (margin: 0 16px)',
      ],
      // an array that spreads itself ends, and the chart beside it is still counted
      [
        'const ALL = [...ALL];\n<div className="flex">{[...ALL, <Chart key="a" id="a" {...props} />]}</div>',
        'a row beside other content (flex)',
      ],
      // a spread of a literal array of two charts, among the children and in an array
      [
        '<div className="flex gap-2">{...[<Chart key="a" id="a" {...props} />, <Chart key="b" id="b" {...props} />]}</div>',
        'a row beside other content (flex)',
      ],
      [
        '<div className="flex gap-2">{[...[<Chart key="a" id="a" {...props} />, <Chart key="b" id="b" {...props} />]]}</div>',
        'a row beside other content (flex)',
      ],
      // a style value behind `&&`
      ['<div style={{ width: wide && \'50%\' }}><Chart id="a" {...props} /></div>', 'a fractional width (width: 50%)'],
      // a literal array of two keyed charts in a row
      [
        '<div className="flex gap-2">{[<Chart key="a" id="a" {...props} />, <Chart key="b" id="b" {...props} />]}</div>',
        'a row beside other content (flex)',
      ],
      // a local constant of the same name in another function hides nothing, in either order of the functions
      [
        'function Plain() { const CLS = \'flex flex-col\'; return <div className={CLS}><p>text</p></div>; }\nfunction Pair() { const CLS = \'grid grid-cols-2\'; return <div className={CLS}><Chart id="a" {...props} /><Chart id="b" {...props} /></div>; }',
        'a grid of several columns (grid-cols-2)',
      ],
      [
        'function Pair() { const CLS = \'grid grid-cols-2\'; return <div className={CLS}><Chart id="a" {...props} /><Chart id="b" {...props} /></div>; }\nfunction Plain() { const CLS = \'flex flex-col\'; return <div className={CLS}><p>text</p></div>; }',
        'a grid of several columns (grid-cols-2)',
      ],
      // a condition between style objects: each alternative on its own
      [
        "<div style={wide ? { display: 'grid', gridTemplateColumns: '1fr 1fr' } : {}}><Chart id=\"a\" {...props} /></div>",
        'several columns (gridTemplateColumns: 1fr 1fr)',
      ],
      // a repetition of a list of several tracks, in a class and in a style
      [
        '<div className="grid grid-cols-[repeat(1,1fr_1fr)]"><Chart id="a" {...props} /></div>',
        'a grid of several columns',
      ],
      [
        "<div style={{ display: 'grid', gridTemplateColumns: 'repeat(1, 1fr 1fr)' }}><Chart id=\"a\" {...props} /></div>",
        'several columns (gridTemplateColumns: repeat(1, 1fr 1fr))',
      ],
      // a fixed flex basis
      ['<div className="basis-64"><Chart id="a" {...props} /></div>', 'a width that does not stretch (basis-64)'],
      [
        '<div className="lg:basis-[20rem]"><Chart id="a" {...props} /></div>',
        'a width that does not stretch (lg:basis-[20rem])',
      ],
    ];
    for (const [text, what] of offenders) {
      const found = placeFindings(path, text);
      expect(found, text).toHaveLength(1);
      expect(found[0], text).toContain(what);
    }
    // an inline row and an inline grid of several columns are named for both kinds: the row or the columns, and the
    // inline box that takes the width of its content (one finding per kind)
    const inlineRow = placeFindings(
      path,
      '<span className="inline-flex"><LineChart title="t" series={[]} xLabels={[]} /><span>note</span></span>',
    );
    expect(inlineRow).toHaveLength(2);
    expect(inlineRow[0]).toContain('a row beside other content (inline-flex)');
    expect(inlineRow[1]).toContain('a width that does not stretch (inline-flex)');
    const inlineGrid = placeFindings(
      path,
      '<div className="inline-grid grid-cols-2"><Chart id="a" {...props} /></div>',
    );
    expect(inlineGrid).toHaveLength(2);
    expect(inlineGrid[0]).toContain('a grid of several columns (grid-cols-2)');
    expect(inlineGrid[1]).toContain('a width that does not stretch (inline-grid)');
    // what looks alike and is allowed: one column (also by template), a column of flex, `lg:flex-col` without `flex`,
    // `flex` that is a column at its own breakpoint, the chart's own header row of text and controls beside it, a
    // wrapping row whose chart takes the whole line, a chart alone in a row, a full width, a table, a grid or a
    // fraction beside the chart, and the shared charts' own layout
    const alike = [
      '<div className="grid grid-cols-1 gap-4"><Chart id="a" {...props} /><Chart id="b" {...props} /></div>',
      '<div className="grid grid-cols-[minmax(0,1fr)]"><Chart id="a" {...props} /><p>text</p></div>',
      '<div className="grid grid-cols-[repeat(1,minmax(0,1fr))]"><Chart id="a" {...props} /></div>',
      "<div style={{ display: 'grid', gridTemplateColumns: 'repeat(1, minmax(0, 1fr))' }}><Chart id=\"a\" {...props} /></div>",
      // a conditional class whose every alternative is a column; charts in exclusive branches of a row's child
      '<div className={open ? \'flex flex-col\' : \'flex flex-col gap-2\'}><Chart id="a" {...props} /><Chart id="b" {...props} /></div>',
      '<div className="flex gap-2">{a ? <Chart id="a" {...props} /> : <Chart id="b" {...props} />}</div>',
      // a full-width child of a wrapping row that grows, or keeps the basis of its width, at a variant
      '<div className="flex flex-wrap gap-4"><div className="w-full grow md:flex-auto lg:flex-initial md:w-[100%] lg:basis-[100%]"><Chart id="a" {...props} /></div><p>text</p></div>',
      // a full width that a basis of its width at a variant keeps; a box a condition renders that takes the whole line
      // of a wrapping row; a class that is a row (a single chart) or a column without alignment in each alternative
      '<div className="flex flex-wrap gap-4"><div className="w-full md:flex-auto"><Chart id="a" {...props} /></div><p>text</p></div>',
      '<div className="flex flex-wrap gap-4">{open && <div className="basis-full"><Chart id="a" {...props} /></div>}<p>text</p></div>',
      "<div className={open ? 'flex items-center' : 'flex flex-col'}><Chart id=\"a\" {...props} /></div>",
      // a box of the full width in a column that aligns its items: `w-[100%]`, and a full width a variant repeats; a
      // component of the same file that returns one chart, alone in a row
      '<div className="flex flex-col items-start"><div className="w-[100%]"><Chart id="a" {...props} /></div></div>',
      '<div className="flex flex-col items-start"><div className="w-full md:w-full"><Chart id="a" {...props} /></div></div>',
      'const One = () => <Chart id="a" {...props} />;\n<div className="flex"><One /></div>',
      'function One() { if (none) return null; return <><Chart id="a" {...props} /></>; }\n<div className="flex"><One /></div>',
      // a literal array of one chart in a row; a condition between a column's style and none; a module constant of
      // several columns hidden by a function's own constant of one column
      '<div className="flex gap-2">{[<Chart key="a" id="a" {...props} />]}</div>',
      '<div style={wide ? { display: \'flex\', flexDirection: \'column\' } : {}}><Chart id="a" {...props} /><Chart id="b" {...props} /></div>',
      "const CLS = 'grid grid-cols-2';\nfunction One() { const CLS = 'grid grid-cols-1'; return <div className={CLS}><Chart id=\"a\" {...props} /></div>; }",
      // a component that shares its name with a chart component of another scope and renders none, beside text in a
      // row, in either order; a conditional spread of attributes whose every alternative is a column; a spread of a
      // literal array of one chart, among the children and in an array; a full width behind `&&`
      'function A() { const Row = () => <Chart id="a" {...props} />; return <section><Row /></section>; }\nfunction B() { const Row = () => <span>x</span>; return <div className="flex"><Row /><p>text</p></div>; }',
      'function B() { const Row = () => <span>x</span>; return <div className="flex"><Row /><p>text</p></div>; }\nfunction A() { const Row = () => <Chart id="a" {...props} />; return <section><Row /></section>; }',
      '<div {...(open ? { className: \'flex flex-col\' } : { className: \'flex flex-col gap-2\' })}><Chart id="a" {...props} /><Chart id="b" {...props} /></div>',
      '<div className="flex gap-2">{...[<Chart key="a" id="a" {...props} />]}</div>',
      '<div className="flex gap-2">{[...[<Chart key="a" id="a" {...props} />]]}</div>',
      '<div style={{ width: wide && \'100%\' }}><Chart id="a" {...props} /></div>',
      // a conditional spread whose every branch replaces the earlier fraction with the full width, as class and style
      '<div className="w-1/2" {...(wide ? { className: \'w-full\' } : { className: \'w-[100%]\' })}><Chart id="a" {...props} /></div>',
      "<div style={{ width: '50%', ...(wide ? { width: '100%' } : { width: '100%' }) }}><Chart id=\"a\" {...props} /></div>",
      // a constant within `DEPTH` is read; a full width before an unknown left side stays full; a left side that never
      // is the value (`null`, `undefined`, `void 0`, `false` before `||`) leaves only the full width of the right side
      'const c0 = { className: \'w-full\' };\nconst c1 = c0;\n<div className="w-1/2" {...(wide ? c1 : { className: \'w-full\' })}><Chart id="a" {...props} /></div>',
      '<div className="w-full" {...(opts ?? { className: \'w-full\' })}><Chart id="a" {...props} /></div>',
      '<div className="w-1/2" {...(null ?? { className: \'w-full\' })}><Chart id="a" {...props} /></div>',
      '<div className="w-1/2" {...(undefined ?? { className: \'w-full\' })}><Chart id="a" {...props} /></div>',
      '<div className="w-1/2" {...((void 0) || { className: \'w-full\' })}><Chart id="a" {...props} /></div>',
      '<div className="w-1/2" {...(false || { className: \'w-full\' })}><Chart id="a" {...props} /></div>',
      // a literal after a spread replaces it: a column in every alternative
      '<div {...(row ? { className: \'flex\' } : {})} className="flex flex-col"><Chart id="a" {...props} /><Chart id="b" {...props} /></div>',
      // a child of a wrapping row that keeps the whole line at every width
      '<div className="flex flex-wrap gap-4"><div className="w-full md:w-full"><Chart id="a" {...props} /></div><p>text</p></div>',
      '<div className="flex flex-wrap gap-4"><div className="basis-full lg:basis-full"><Chart id="a" {...props} /></div><p>text</p></div>',
      // a row that wraps at every width, each chart's wrapper taking a whole line
      '<div className="flex flex-wrap gap-4"><div className="w-full min-w-0"><Chart id="a" {...props} /></div><div className="w-full min-w-0"><Chart id="b" {...props} /></div></div>',
      '<div className="flex flex-col gap-4"><Chart id="a" {...props} /><Chart id="b" {...props} /></div>',
      '<section className="flex min-w-0 flex-col">{ids.map((id) => <Chart key={id} id={id} />)}</section>',
      '<div className="lg:flex-col"><Chart id="a" {...props} /><p>text</p></div>',
      '<div className="hidden lg:flex lg:flex-col"><Chart id="a" {...props} /><p>text</p></div>',
      '<div className="flex flex-col"><div className="flex flex-wrap items-center gap-2"><span>Title</span><button type="button">24 h</button></div><Chart id="a" {...props} /></div>',
      '<div className="flex flex-wrap gap-2"><button type="button">Charts</button><div className="basis-full"><Chart id="a" {...props} /></div></div>',
      '<div className="flex"><Chart id="a" {...props} /></div>',
      '<div className="flex">{open && <Chart id="a" {...props} />}</div>',
      '<div className="w-full min-w-0"><LineChart title="t" series={[]} xLabels={[]} /></div>',
      '<div className="flex flex-col"><table><tbody><tr><td>1</td></tr></tbody></table><Chart id="a" {...props} /></div>',
      '<div className="flex flex-col"><div className="grid grid-cols-2"><span /><span /></div><div className="w-1/2" /><Chart id="a" {...props} /></div>',
      '<div style={{ width: \'100%\' }}><Chart id="a" {...props} /></div>',
      '<div className="w-[100%]"><Chart id="a" {...props} /></div>',
      'function Row() { return <div className="grid grid-cols-2"><span /><span /></div>; }\n<div className="grid lg:grid-cols-2"><Row /><Row /></div>\n<Chart id="a" {...props} />',
      '<div className="grid grid-cols-2"><Chartist /><ChartOf /></div>',
      // a column that aligns its items but the chart's child takes the full width; the alignment of a row; a grid's
      // block axis; the own padding of a container (a card's, a panel's `pl-6`, a table row's `md:px-4`: not read); a
      // negative margin; a vertical margin; an indentation beside the chart
      '<div className="flex flex-col items-start"><button type="button">Open</button><div className="w-full"><Chart id="a" {...props} /></div></div>',
      '<div className="flex flex-col items-start"><button type="button">Open</button><div className="self-stretch"><Chart id="a" {...props} /></div></div>',
      '<div className="flex items-center"><Chart id="a" {...props} /></div>',
      '<div className="grid grid-cols-1 items-start"><div className="w-full"><Chart id="a" {...props} /></div></div>',
      '<div className="w-full max-w-full max-w-none"><Chart id="a" {...props} /></div>',
      "<div style={{ maxWidth: '100%', gridTemplateColumns: 'minmax(0,1fr)', marginLeft: 0 }}><Chart id=\"a\" {...props} /></div>",
      '<div className="flex flex-col"><span className="inline-block w-5" /><Chart id="a" {...props} /></div>',
      '<section className="rounded-lg border border-gray-200 px-4 py-2"><Chart id="a" {...props} /></section>',
      '<div className="-ml-4 pl-0"><Chart id="a" {...props} /></div>',
      '<div className="min-w-0 pb-2 pl-6"><Chart id="a" {...props} /></div>',
      '<div className="mt-4 mb-2 md:px-4"><Chart id="a" {...props} /></div>',
      // a card's own `p-4` (padding is not read), `mx-auto` without a width below the full, a vertical style margin
      '<section className="flex flex-col rounded-lg border p-4"><Chart id="a" {...props} /></section>',
      '<div className="mx-auto m-0 w-full"><Chart id="a" {...props} /></div>',
      '<div style={{ margin: \'8px 0\' }}><Chart id="a" {...props} /></div>',
      '<div className="flex flex-col"><span className="ml-auto self-end">x</span><Chart id="a" {...props} /></div>',
      // a row whose other children are a comment, white space or nothing; an inline flex column, an inline grid of
      // several columns and a fixed basis beside the chart; a basis that fills
      '<div className="flex">{/* the chart alone */}{open && <Chart id="a" {...props} />}{\' \'}{null}</div>',
      '<div className="flex flex-col"><span className="inline-flex flex-col">x</span><Chart id="a" {...props} /></div>',
      '<div className="flex flex-col"><div className="inline-grid grid-cols-2 basis-64"><span /><span /></div><Chart id="a" {...props} /></div>',
      '<div className="flex flex-wrap"><div className="basis-full"><Chart id="a" {...props} /></div></div>',
      '<div className="basis-auto basis-0 basis-[100%]"><Chart id="a" {...props} /></div>',
    ];
    for (const text of alike) expect(placeFindings(path, text), text).toEqual([]);
    // the shared charts lay out their own parts: the gutter of the line chart is no second column
    expect(
      placeFindings(
        'ui/calm/LineChart.tsx',
        '<div className="grid grid-cols-[auto_minmax(0,1fr)]"><LineChart title="t" series={[]} xLabels={[]} /></div>',
      ),
    ).toEqual([]);
  });
});
