// The scan of the explanation guard (`../explanations.test.ts`): which texts of the web client may explain something,
// and which of them are shown only behind the i symbol (`src/ui/calm/Info.tsx`, `src/ui/responsive/Explain.tsx`).
//
// A text may explain something when it is long or reads as a sentence (`mayExplain`), in German or in English. It is
// behind the symbol when every place of `src/` that names it stands behind the symbol (`hiddenKeys`). A place names a
// text by its key: as it is (`t('pulls.one.repos.info')`, also in a table of keys), or put together
// (`t(`pulls.sort.${id}`)`), which may name every key of that form; a key that is written out somewhere is taken as
// named by a form only where the gap is one part of the key, or `subscriptions.${state}` would name every text of its
// area. A place is behind the symbol when it stands
//
// - inside the children of `Info` or `Explain`;
// - in a prop or the children of a component that shows them only behind the symbol (`<Hint text={t('…')} />`);
// - in a component, a function or a constant that is itself used only behind the symbol.
//
// Whatever the scan cannot follow counts as visible, so it rather asks for a decision too often than misses a text. It
// misses a visible place in two cases:
//
// - the text is named only by a variable or a component attribute called `key` or `id` (`const key = 'a.one'`,
//   `<Row id="a.one" />`): both mostly name a row or an entry of a cache;
// - an export is read from a whole file (`import * as texts`, `import()`) in another way than `texts.WHY` of an
//   `import * as`, for example `const { WHY } = texts` or `texts['WHY']`.
//
// The topic of the symbol is a visible name and no explanation: only the children count.
import ts from 'typescript';

/** The components whose children are shown only once a person opened the symbol. */
const SYMBOLS: readonly string[] = ['Info', 'Explain'];

/** A text with a sentence may explain something from this many words on, any other text from `LONG` words on. */
const SENTENCE = 6;
const LONG = 10;

const ABBREVIATION = /(?<!\p{L})(?:z\. ?B|d\. ?h|e\.g|i\.e|usw|etc|Min|Std|Nr|max|min|approx|ca)\./gu;

const words = (text: string): number => text.split(/\s+/).filter((word) => /\p{L}/u.test(word)).length;

const sentence = (text: string): boolean => /[.!?][”“"»)]*(?:\s|$)/.test(text.replace(ABBREVIATION, ''));

/** Whether a text may explain something, judged by any of its languages. */
export function mayExplain(texts: readonly string[]): boolean {
  return texts.some((text) => words(text) >= LONG || (words(text) >= SENTENCE && sentence(text)));
}

export interface Source {
  /** The path below `src/`. */
  readonly path: string;
  readonly text: string;
}

/** A source as a tree, without the structure of its JSDoc comments: no scan reads them, and parsing them takes time. */
export const parse = ({ path, text }: Source): ts.SourceFile =>
  ts.createSourceFile(
    path,
    text,
    { languageVersion: ts.ScriptTarget.Latest, jsDocParsingMode: ts.JSDocParsingMode.ParseNone },
    true,
    path.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
  );

export function walk(node: ts.Node, visit: (node: ts.Node) => void): void {
  visit(node);
  ts.forEachChild(node, (child) => walk(child, visit));
}

/** Where something stands: the props it is handed to (`<component>.<prop>`, the children as `.children`) and the
 *  names it is part of (components, functions, constants), from the inside out. */
interface Place {
  readonly props: readonly string[];
  readonly names: readonly string[];
}

/** One component by its name: the places its props are shown at; null where the scan cannot tell its props. */
type Shown = ReadonlyMap<string, readonly Place[]> | null;

/** Attributes and fields that hold no text a person reads, though they may look like a key. */
const NO_TEXT = /^(?:data-.*|testId|.*TestId|className|to|href)$/;

/** The same for an attribute and a variable: a field of these names may well hold the key of a text (`t(row.key)`). */
const NO_TEXT_BUT_IN_A_FIELD = /^(?:key|id)$/;

const component = (name: string): boolean => /^[A-Z]/.test(name);

/** A constant (`WHY`), which begins like a component but is none. */
const constant = (name: string): boolean => /^[A-Z][A-Z\d_]+$/.test(name);

/** The names of one file: a component and what a file exports or imports are known everywhere by their own name,
 *  anything else only in its file. */
class Names {
  private readonly shared = new Map<string, string>();
  /** The names of whole files (`import * as texts`): what is read from one is the export of that name. */
  private readonly wholes = new Set<string>();
  private readonly path: string;

  constructor(file: ts.SourceFile) {
    this.path = file.fileName;
    walk(file, (node) => {
      if (ts.isImportSpecifier(node)) this.shared.set(node.name.text, (node.propertyName ?? node.name).text);
      if (ts.isNamespaceImport(node)) this.wholes.add(node.name.text);
      if (ts.isExportSpecifier(node)) this.shared.set((node.propertyName ?? node.name).text, node.name.text);
      if (
        (ts.isFunctionDeclaration(node) || ts.isVariableDeclaration(node)) &&
        node.name !== undefined &&
        (ts.getCombinedModifierFlags(node) & ts.ModifierFlags.Export) !== 0
      ) {
        this.shared.set(node.name.getText(), node.name.getText());
      }
    });
  }

  of(name: string): string {
    return this.shared.get(name) ?? (component(name) && !constant(name) ? name : `${this.path}#${name}`);
  }

  /** The name an identifier uses, null where it uses none. */
  usedBy(node: ts.Identifier): string | null {
    const up = node.parent;
    if (ts.isPropertyAccessExpression(up) && up.name === node && this.wholes.has(up.expression.getText())) {
      return node.text;
    }
    return isUse(node) ? this.of(node.text) : null;
  }
}

function placeOf(node: ts.Node, names: Names): Place {
  const props: string[] = [];
  const owners: string[] = [];
  for (let at = node; at.parent !== undefined; at = at.parent) {
    const up = at.parent;
    if (ts.isJsxElement(up) && at !== up.openingElement) {
      props.push(`${names.of(up.openingElement.tagName.getText())}.children`);
    }
    if (ts.isJsxAttribute(up)) {
      props.push(`${names.of(up.parent.parent.tagName.getText())}.${up.name.getText()}`);
    }
    if (ts.isFunctionDeclaration(up) && up.name !== undefined) owners.push(names.of(up.name.text));
    if (ts.isVariableDeclaration(up) && ts.isIdentifier(up.name)) owners.push(names.of(up.name.text));
  }
  return { props, names: owners };
}

/** Whether an identifier shows or hands on what its name stands for: not its declaration, its import, a field of the
 *  same name, a type, or a question whether it is there (`text !== undefined`). */
function isUse(node: ts.Identifier): boolean {
  const up = node.parent;
  if (ts.isImportSpecifier(up) || ts.isExportSpecifier(up) || ts.isImportClause(up) || ts.isTypeReferenceNode(up)) {
    return false;
  }
  if (ts.isJsxClosingElement(up) || ts.isJsxAttribute(up) || ts.isPropertySignature(up)) return false;
  if (ts.isPropertyAccessExpression(up)) return up.expression === node || component(node.text);
  // of a field, a prop and a parameter the value counts: `{ text: WHY }`, `{ text = WHY }`, `(text = WHY)`
  if (ts.isPropertyAssignment(up) || ts.isBindingElement(up) || ts.isParameter(up)) return up.initializer === node;
  if (ts.isBinaryExpression(up)) {
    const { kind } = up.operatorToken;
    return kind !== ts.SyntaxKind.EqualsEqualsEqualsToken && kind !== ts.SyntaxKind.ExclamationEqualsEqualsToken;
  }
  return !((ts.isFunctionDeclaration(up) || ts.isVariableDeclaration(up)) && up.name === node);
}

/** The props of a component and the places it shows each at. */
function shownBy(node: ts.FunctionDeclaration, names: Names): Shown {
  const props = node.parameters[0];
  if (props === undefined) return new Map();
  if (!ts.isObjectBindingPattern(props.name)) return null;
  const shown = new Map<string, Place[]>();
  for (const { name, propertyName, dotDotDotToken } of props.name.elements) {
    if (dotDotDotToken !== undefined || !ts.isIdentifier(name)) return null;
    const places: Place[] = [];
    // the whole component, not only its body: a prop may be the default of another one
    walk(node, (found) => {
      if (ts.isIdentifier(found) && found.text === name.text && isUse(found)) places.push(placeOf(found, names));
    });
    shown.set(propertyName?.getText() ?? name.text, places);
  }
  return shown;
}

const literal = (text: string): string => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** The parts of a text that is put together, null for a place that is something else; '' stands for what is unknown. */
function parts(node: ts.Node): string[] | null {
  if (ts.isTemplateExpression(node)) return [node.head.text, ...node.templateSpans.map((span) => span.literal.text)];
  if (!ts.isBinaryExpression(node) || node.operatorToken.kind !== ts.SyntaxKind.PlusToken) return null;
  return [node.left, node.right].map((side) => (ts.isStringLiteralLike(side) ? side.text : ''));
}

/** Whether a node stands in an attribute or a field that holds no text a person reads. */
function noText(node: ts.Node): boolean {
  for (let at = node.parent; at !== undefined && !ts.isStatement(at); at = at.parent) {
    if (ts.isPropertyAssignment(at)) return NO_TEXT.test(at.name.getText().replace(/'/g, ''));
    if (ts.isJsxAttribute(at) || ts.isVariableDeclaration(at)) {
      const name = at.name.getText();
      return NO_TEXT.test(name) || NO_TEXT_BUT_IN_A_FIELD.test(name);
    }
  }
  return false;
}

const isTranslation = (node: ts.Node): boolean =>
  ts.isCallExpression(node) && ts.isIdentifier(node.expression) && node.expression.text === 't';

/** The keys that are shown only behind the i symbol (module comment). */
export function hiddenKeys(sources: readonly Source[], keys: Iterable<string>): ReadonlySet<string> {
  const known = new Set(keys);
  const areas = [...new Set([...known].map((key) => key.slice(0, key.indexOf('.') + 1)))];
  const named = new Map<string, Place[]>();
  const forms: { readonly near: RegExp; readonly wide: RegExp; readonly place: Place }[] = [];
  const uses = new Map<string, Place[]>();
  const components = new Map<string, Shown[]>();
  const add = <T>(into: Map<string, T[]>, key: string, value: T) => {
    const found = into.get(key);
    if (found === undefined) into.set(key, [value]);
    else found.push(value);
  };
  for (const source of sources) {
    const file = parse(source);
    const names = new Names(file);
    walk(file, (node) => {
      // an overload has no body: the implementation says where its props are shown
      if (
        ts.isFunctionDeclaration(node) &&
        node.body !== undefined &&
        node.name !== undefined &&
        component(node.name.text)
      ) {
        add(components, node.name.text, shownBy(node, names));
      }
      const used = ts.isIdentifier(node) ? names.usedBy(node) : null;
      if (used !== null) add(uses, used, placeOf(node, names));
      if (ts.isStringLiteralLike(node) && known.has(node.text) && !noText(node)) {
        add(named, node.text, placeOf(node, names));
      }
      const put = parts(node);
      // a form whose area is unknown names a text only where it is translated on the spot, and one without a word none
      const ofArea = areas.some((area) => put?.[0]?.startsWith(area)) && !noText(node);
      if (put !== null && words(put.join('')) > 0 && (isTranslation(node.parent) || ofArea)) {
        const form = (gap: string) => new RegExp(`^${put.map(literal).join(gap)}$`);
        forms.push({ near: form('[^.]*'), wide: form('.*'), place: placeOf(node, names) });
      }
    });
  }
  const hiddenProps = new Set(SYMBOLS.map((name) => `${name}.children`));
  const hiddenNames = new Set<string>();
  const hidden = ({ props, names }: Place): boolean =>
    props.some((prop) => hiddenProps.has(prop)) || names.some((name) => hiddenNames.has(name));
  // what is used only behind the symbol hides what stands in it, and so on inwards, until nothing changes
  for (let before = -1; before !== hiddenProps.size + hiddenNames.size;) {
    before = hiddenProps.size + hiddenNames.size;
    for (const [name, places] of uses) if (places.every(hidden)) hiddenNames.add(name);
    for (const [name, found] of components) {
      for (const prop of new Set(found.flatMap((shown) => [...(shown?.keys() ?? [])]))) {
        // two components of one name are judged together; null stands for one whose props the scan cannot tell
        const places = found.flatMap<Place | null>((shown) => (shown === null ? [null] : (shown.get(prop) ?? [])));
        if (places.length > 0 && places.every((at) => at !== null && hidden(at))) hiddenProps.add(`${name}.${prop}`);
      }
    }
  }
  return new Set(
    [...known].filter((key) => {
      const written = named.get(key) ?? [];
      const form = written.length > 0 ? 'near' : 'wide';
      const places = [...written, ...forms.filter((found) => found[form].test(key)).map(({ place }) => place)];
      return places.length > 0 && places.every(hidden);
    }),
  );
}

/** The words of a call that no person reads on a page: an error for the console, a pattern. */
const UNREAD = /^(?:.*Error|console\..*|invariant|RegExp)$/;

/** Whether a literal stands in a call or an attribute no person reads the text of. */
function unread(node: ts.Node): boolean {
  for (let at = node.parent; at !== undefined && !ts.isStatement(at); at = at.parent) {
    if ((ts.isCallExpression(at) || ts.isNewExpression(at)) && UNREAD.test(at.expression.getText())) return true;
  }
  return noText(node);
}

/** The literal texts of the sources that may explain something and stand in no catalog, by the path of their file. The
 *  lint rule `i18n/no-literal-text` refuses the ones written into the markup; this finds every other one as well. A
 *  literal is no text of a catalog, so only a sentence counts: a list of classes is long and none. */
export function literalTexts(sources: readonly Source[]): ReadonlyMap<string, readonly string[]> {
  const found = new Map<string, readonly string[]>();
  for (const source of sources) {
    const texts = new Set<string>();
    walk(parse(source), (node) => {
      const text = ts.isStringLiteralLike(node) || ts.isJsxText(node) ? node.text : (parts(node)?.join('…') ?? '');
      const shown = text.trim().replace(/\s+/g, ' ');
      if (words(shown) >= SENTENCE && sentence(shown) && !unread(node)) texts.add(shown);
    });
    if (texts.size > 0) found.set(source.path, [...texts]);
  }
  return found;
}
