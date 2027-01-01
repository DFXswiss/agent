// The scan of the guard against swallowed refusals (`../swallowed.test.ts`, ADR-4749): the places of the web client
// where a write to the hub may be refused and the refusal is turned into nothing.
//
// A write is a call with the method and the address (`request('POST' | 'PUT' | 'PATCH' | 'DELETE', '/v1/…')`), and a call
// of a function that lets the refusal of a write out. The scan follows a call to a function of the same file, a method
// of the same class (`this.save()`), an import, also of a whole file (`import * as`, `import()`), and through a file
// that only exports it again.
//
// A refusal is turned into nothing by a handler that answers the same whatever was refused: no statement at all, or
// nothing but a value written there as it is, an empty one (`null`, `false`, `[]`) as well as one that says it was done
// (`true`, `'saved'`, `{ ok: true }`): `.catch(() => null)`, `.then(done, () => true)`, `catch { return { ok: true }; }`.
// The handler may also be a function given by its name (`.catch(noop)`), found as a call of it would be. A handler that
// reads the error, sets a state or calls anything is taken for one that handles it.
//
// What the scan cannot see, so the tests of a write have to:
//
// - a call through a value: a function handed in as a parameter or a prop, a method of another object (`app.loadMe()`);
// - a handler that is a value (`.catch(props.onError)`) or comes from a package;
// - a request whose method is no literal where it is asked for;
// - a handler that does something, but not for the person (a line on the console);
// - a caller that drops the `false` a function answers for a failure of its own;
// - a handler that answers with a name for a fixed value (`catch { return DONE; }`).
import { posix } from 'node:path';
import ts from 'typescript';
import { parse, type Source, walk } from '../explanations/scan';

const WRITE = /^(?:POST|PUT|PATCH|DELETE)$/;

/** The functions that take a write and name its failure to the person (`core/store/slices/followups.ts`). */
const NAMING: readonly string[] = ['attempt'];

type Fn = ts.FunctionDeclaration | ts.FunctionExpression | ts.ArrowFunction | ts.MethodDeclaration;

const isFn = (node: ts.Node): node is Fn =>
  ts.isFunctionDeclaration(node) ||
  ts.isFunctionExpression(node) ||
  ts.isArrowFunction(node) ||
  ts.isMethodDeclaration(node);

/** The last name of what is called, null where it has none. Read from the node: `getText()` climbs to the root of the
 *  file each time. */
function calledAs({ expression }: ts.CallExpression): string | null {
  if (ts.isIdentifier(expression)) return expression.text;
  return ts.isPropertyAccessExpression(expression) ? expression.name.text : null;
}

/** The name a function is called by in its file, null for one that is handed on where it stands: that one counts as a
 *  part of the function around it. */
function nameOf(node: ts.Node): string | null {
  if (!isFn(node)) return null;
  if (ts.isMethodDeclaration(node)) return ts.isClassLike(node.parent) ? `this.${node.name.getText()}` : null;
  if (ts.isFunctionDeclaration(node)) return node.name?.text ?? null;
  const up = node.parent;
  const holder = ts.isCallExpression(up) && calledAs(up)?.endsWith('useCallback') ? up.parent : up;
  return ts.isVariableDeclaration(holder) && ts.isIdentifier(holder.name) ? holder.name.text : null;
}

/** The function a node stands in, by its name. */
function ownerOf(node: ts.Node): string {
  for (let at: ts.Node | undefined = node; at !== undefined; at = at.parent) {
    const name = nameOf(at);
    if (name !== null) return name;
  }
  return '(file)';
}

/** The text of `import('…')`, also awaited; null for anything else. */
function dynamic(node: ts.Node | undefined): string | null {
  const call = node !== undefined && ts.isAwaitExpression(node) ? node.expression : node;
  if (call === undefined || !ts.isCallExpression(call) || call.expression.kind !== ts.SyntaxKind.ImportKeyword) {
    return null;
  }
  const [from] = call.arguments;
  return from !== undefined && ts.isStringLiteralLike(from) ? from.text : null;
}

/** One file with what its names stand for: `<path>#<name>` for a function, the path for a whole file. It is parsed by
 *  `open`, and everything the scan asks of it is gathered in one walk; before, only its text is looked at. */
class File {
  readonly path: string;
  readonly functions: (readonly [key: string, node: Fn])[] = [];
  readonly calls: ts.CallExpression[] = [];
  readonly tries: ts.TryStatement[] = [];
  private readonly names = new Map<string, string>();
  private readonly wholes = new Map<string, string>();
  readonly again = new Map<string, string>();
  readonly all: string[] = [];
  isOpen = false;

  constructor(
    private readonly source: Source,
    private readonly paths: ReadonlySet<string>,
  ) {
    this.path = source.path;
  }

  open(): void {
    this.isOpen = true;
    walk(parse(this.source), (node) => {
      const name = nameOf(node);
      if (name !== null) this.functions.push([`${this.path}#${name}`, node as Fn]);
      else if (ts.isCallExpression(node)) this.calls.push(node);
      else if (ts.isTryStatement(node)) this.tries.push(node);
      else this.read(node);
    });
  }

  /** The files it may import: every relative path written in it. */
  near(): Set<string> {
    const written = [...this.source.text.matchAll(/['"`](\.[^'"`\n]*)['"`]/g)].map(([, from]) => from!);
    return new Set(written.map((from) => this.find(from)).filter((path) => path !== null));
  }

  /** Whether it may ask for a write itself. */
  mayWrite(): boolean {
    return /['"`](?:POST|PUT|PATCH|DELETE)['"`]/.test(this.source.text);
  }

  /** Whether it may use a name of a file it imports, or hand it on without naming it (`export *`). */
  mayUse(name: string): boolean {
    return this.source.text.includes(name) || /\bexport\s*\*/.test(this.source.text);
  }

  private find(from: string): string | null {
    if (!from.startsWith('.')) return null;
    const base = posix.join(posix.dirname(this.path), from);
    return [base, `${base}.ts`, `${base}.tsx`, `${base}/index.ts`].find((path) => this.paths.has(path)) ?? null;
  }

  private read(node: ts.Node): void {
    if (ts.isImportDeclaration(node) && ts.isStringLiteral(node.moduleSpecifier)) {
      const path = this.find(node.moduleSpecifier.text);
      const bindings = node.importClause?.namedBindings;
      if (path === null || bindings === undefined) return;
      if (ts.isNamespaceImport(bindings)) this.wholes.set(bindings.name.text, path);
      else for (const one of bindings.elements) this.bind(one.name.text, path, (one.propertyName ?? one.name).text);
    }
    if (ts.isExportDeclaration(node) && node.moduleSpecifier && ts.isStringLiteral(node.moduleSpecifier)) {
      const path = this.find(node.moduleSpecifier.text);
      if (path === null) return;
      if (node.exportClause === undefined) this.all.push(path);
      else if (ts.isNamedExports(node.exportClause)) {
        for (const one of node.exportClause.elements) {
          this.again.set(`${this.path}#${one.name.text}`, `${path}#${(one.propertyName ?? one.name).text}`);
        }
      }
    }
    if (ts.isVariableDeclaration(node)) {
      const from = dynamic(node.initializer);
      const path = from === null ? null : this.find(from);
      if (path === null) return;
      if (ts.isIdentifier(node.name)) this.wholes.set(node.name.text, path);
      else if (ts.isObjectBindingPattern(node.name)) {
        for (const one of node.name.elements) {
          this.bind(one.name.getText(), path, (one.propertyName ?? one.name).getText());
        }
      }
    }
  }

  private bind(local: string, path: string, name: string): void {
    this.names.set(local, `${path}#${name}`);
  }

  /** The file a name stands for in `import('…').then((name) => …)`. */
  private loaded(node: ts.Node, name: string): string | null {
    for (let at = node.parent; at !== undefined; at = at.parent) {
      if (!ts.isArrowFunction(at) || !at.parameters.some((one) => one.name.getText() === name)) continue;
      const then = at.parent;
      if (!ts.isCallExpression(then) || !ts.isPropertyAccessExpression(then.expression)) return null;
      const from = then.expression.name.text === 'then' ? dynamic(then.expression.expression) : null;
      return from === null ? null : this.find(from);
    }
    return null;
  }

  /** The function that `save`, `this.save` or `all.save` names, null where the scan cannot tell. */
  named(expression: ts.Expression): string | null {
    if (ts.isIdentifier(expression)) return this.names.get(expression.text) ?? `${this.path}#${expression.text}`;
    if (!ts.isPropertyAccessExpression(expression)) return null;
    const name = expression.name.text;
    if (expression.expression.kind === ts.SyntaxKind.ThisKeyword) return `${this.path}#this.${name}`;
    if (!ts.isIdentifier(expression.expression)) return null;
    const of = expression.expression.text;
    const path = this.wholes.get(of) ?? this.loaded(expression, of);
    return path === null ? null : `${path}#${name}`;
  }
}

/** Whether a call asks the hub for a write itself, by whatever name the client is handed on (`this.#call('POST', …)`). */
function isWrite({ arguments: [method, target] }: ts.CallExpression): boolean {
  if (method === undefined || target === undefined) return false;
  const methods = ts.isConditionalExpression(method) ? [method.whenTrue, method.whenFalse] : [method];
  return methods.some((one) => ts.isStringLiteralLike(one) && WRITE.test(one.text));
}

/** The handler of a refusal of `node`, where `node` is what `.catch(handler)` or `.then(done, handler)` stands on. */
function handlerOf(node: ts.Node): ts.Expression | null {
  const access: ts.Node | undefined = node.parent; // a whole file has none
  if (access === undefined || !ts.isPropertyAccessExpression(access) || access.expression !== node) return null;
  const call = access.parent;
  if (!ts.isCallExpression(call) || call.expression !== access) return null;
  if (access.name.text === 'catch') return call.arguments[0] ?? null;
  return access.name.text === 'then' ? (call.arguments[1] ?? null) : null;
}

function throws(node: ts.Node): boolean {
  let found = false;
  walk(node, (one) => (found ||= ts.isThrowStatement(one)));
  return found;
}

const FIXED: ReadonlySet<ts.SyntaxKind> = new Set([
  ts.SyntaxKind.NullKeyword,
  ts.SyntaxKind.FalseKeyword,
  ts.SyntaxKind.TrueKeyword,
]);

/** Whether an answer is the same whatever the hub refused, and why: no value, or one written there as it is. */
function isFixed(node: ts.Expression | undefined): boolean {
  if (node === undefined || FIXED.has(node.kind)) return true;
  if (ts.isParenthesizedExpression(node) || ts.isAsExpression(node) || ts.isSatisfiesExpression(node)) {
    return isFixed(node.expression);
  }
  if (ts.isIdentifier(node)) return node.text === 'undefined';
  if (ts.isVoidExpression(node) || ts.isPrefixUnaryExpression(node)) {
    return isFixed(ts.isVoidExpression(node) ? node.expression : node.operand);
  }
  if (ts.isArrayLiteralExpression(node)) return node.elements.every(isFixed);
  if (ts.isObjectLiteralExpression(node)) {
    return node.properties.every((one) => ts.isPropertyAssignment(one) && isFixed(one.initializer));
  }
  return ts.isNumericLiteral(node) || ts.isStringLiteralLike(node);
}

const isIdle = (node: ts.Block): boolean =>
  node.statements.every(
    (one) =>
      ts.isBreakOrContinueStatement(one) ||
      ts.isEmptyStatement(one) ||
      (ts.isReturnStatement(one) && isFixed(one.expression)),
  );

/** Whether a handler turns what it is given into nothing (module comment). */
function drops(handler: ts.Node): boolean {
  if (!isFn(handler) || handler.body === undefined) return false;
  return ts.isBlock(handler.body) ? isIdle(handler.body) : isFixed(handler.body);
}

/** What a refusal of `node` leaves: `root`, or without one the function that runs `node` itself. Null where it ends
 *  before, or where `node` is no part of what `root` runs itself. `body` finds the function of a handler given by its
 *  name. */
function leaves(node: ts.Node, body: (handler: ts.Expression) => ts.Node, root?: ts.Node): ts.Node | null {
  for (let at: ts.Node | undefined = node; at !== undefined && at !== root;) {
    if (nameOf(at) !== null) return root === undefined ? at : null;
    const up: ts.Node | undefined = at.parent; // a whole file has none
    if (up === undefined) return null;
    if (ts.isTryStatement(up) && at === up.tryBlock && up.catchClause && !throws(up.catchClause.block)) return null;
    const handler = handlerOf(at);
    if (handler !== null && !throws(body(handler))) return null;
    const naming = ts.isCallExpression(up) && at !== up.expression && ts.isIdentifier(up.expression);
    if (naming && NAMING.includes(up.expression.text)) return null;
    at = up;
  }
  return root ?? null;
}

interface Call {
  readonly file: File;
  readonly node: ts.CallExpression;
}

function push<T>(lists: Map<string, T[]>, key: string, one: T): void {
  const list = lists.get(key);
  if (list === undefined) lists.set(key, [one]);
  else list.push(one);
}

/** The places that turn a refused write into nothing: `<path> <function>: <what is written>`, sorted, one for each. */
export function swallowed(sources: readonly Source[]): string[] {
  const paths = new Set(sources.map(({ path }) => path));
  const files = new Map(sources.map((source) => [source.path, new File(source, paths)]));
  const functions = new Map<string, Fn[]>();
  const keys = new Map<ts.Node, string>();
  const callers = new Map<string, Call[]>();
  const open: Call[] = [];
  /** A file at its first use: parsing is nearly all the time of the scan, and most files never come near a write. */
  const opened = (file: File): File => {
    if (file.isOpen) return file;
    file.open();
    for (const [key, node] of file.functions) {
      keys.set(node, key);
      push(functions, key, node);
    }
    for (const node of file.calls) {
      const key = isWrite(node) ? null : file.named(node.expression);
      if (isWrite(node)) open.push({ file, node });
      else if (key !== null) push(callers, key, { file, node });
    }
    return file;
  };
  const search = (key: string, seen: ReadonlySet<string>): string => {
    const [path, name] = key.split('#') as [string, string];
    const file = opened(files.get(path)!);
    if (functions.has(key) || seen.has(key)) return key;
    const next = [file.again.get(key), ...file.all.map((from) => `${from}#${name}`)].filter((one) => one !== undefined);
    return next.map((one) => search(one, new Set([...seen, key]))).find((one) => functions.has(one)) ?? key;
  };
  const resolved = new Map<string, string>();
  /** The function a name stands for, through the files that only export it again; each name is searched for once. */
  const resolve = (key: string): string => {
    const known = resolved.get(key) ?? search(key, new Set());
    resolved.set(key, known);
    return known;
  };
  /** The function a handler names (one that drops, where several have the name), else the handler itself. */
  const bodyIn =
    (file: File) =>
    (handler: ts.Expression): ts.Node => {
      const key = file.named(handler);
      const nodes = key === null ? [] : (functions.get(resolve(key)) ?? []);
      return nodes.find(drops) ?? nodes[0] ?? handler;
    };
  const importers = new Map<string, File[]>();
  for (const file of files.values()) for (const path of file.near()) push(importers, path, file);
  /** The calls of a function, also by the names other files export it again under. */
  const callsOf = (key: string): Call[] => {
    const names = new Set([key]);
    for (const known of names) {
      const [path, name] = known.split('#') as [string, string];
      if (name.startsWith('this.')) continue; // a method is called from its own file alone
      for (const file of importers.get(path) ?? []) {
        if (!file.mayUse(name)) continue;
        const { again, all } = opened(file);
        for (const [other, from] of again) if (from === known) names.add(other);
        if (all.includes(path)) names.add(`${file.path}#${name}`);
      }
    }
    return [...names].filter((one) => resolve(one) === key).flatMap((one) => callers.get(one) ?? []);
  };
  for (const file of files.values()) if (file.mayWrite()) opened(file);
  // From the requests up: a function that lets the refusal of a write out makes each call of it a write, once.
  const writes = new Map<ts.Node, File>();
  const writers = new Set<string>();
  for (let call = open.pop(); call !== undefined; call = open.pop()) {
    writes.set(call.node, call.file);
    const from = leaves(call.node, bodyIn(call.file));
    const key = from === null ? undefined : keys.get(from);
    if (key === undefined || writers.has(key)) continue;
    writers.add(key);
    open.push(...callsOf(key));
  }
  const places: string[] = [];
  for (const file of new Set([...writes.values()])) {
    const add = (root: ts.Node, isDropped: () => boolean) => {
      const names = new Set<string>();
      walk(root, (node) => {
        if (!writes.has(node) || leaves(node, bodyIn(file), root) === null) return;
        const { expression } = node as ts.CallExpression;
        names.add(ts.isPropertyAccessExpression(expression) ? expression.name.text : expression.getText());
      });
      if (names.size === 0 || !isDropped()) return;
      places.push(`${file.path} ${ownerOf(root)}: ${[...names].join(', ')}`);
    };
    for (const { tryBlock, catchClause } of file.tries) {
      if (catchClause && isIdle(catchClause.block)) add(tryBlock, () => true);
    }
    for (const { expression } of file.calls) {
      if (!ts.isPropertyAccessExpression(expression)) continue;
      const handler = handlerOf(expression.expression);
      if (handler !== null) add(expression.expression, () => drops(bodyIn(file)(handler)));
    }
  }
  return places.sort();
}
