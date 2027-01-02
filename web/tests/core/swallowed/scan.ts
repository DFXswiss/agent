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
import { parse, type Source, walk } from '../explanations/scan.ts';

const WRITE = /^(?:POST|PUT|PATCH|DELETE)$/;

/** The functions that take a write and name its failure to the person (`core/store/slices/followups.ts`). */
const NAMING: readonly string[] = ['attempt'];

type Fn = ts.FunctionDeclaration | ts.FunctionExpression | ts.ArrowFunction | ts.MethodDeclaration;

const isFn = (node: ts.Node): node is Fn =>
  ts.isFunctionDeclaration(node) ||
  ts.isFunctionExpression(node) ||
  ts.isArrowFunction(node) ||
  ts.isMethodDeclaration(node);

/** Whether a call is one of `useCallback`, also as `React.useCallback`. The names are compared as the parser read them:
 *  the text of a node is cut out of its file anew each time, too slow for a question asked for every function. */
function isCallback({ expression }: ts.CallExpression): boolean {
  const name = ts.isPropertyAccessExpression(expression) ? expression.name : expression;
  return ts.isIdentifier(name) && name.text === 'useCallback';
}

/** The name a function is called by in its file, null for one that is handed on where it stands: that one counts as a
 *  part of the function around it. */
function nameOf(node: ts.Node): string | null {
  if (!isFn(node)) return null;
  if (ts.isMethodDeclaration(node)) return ts.isClassLike(node.parent) ? `this.${node.name.getText()}` : null;
  if (ts.isFunctionDeclaration(node)) return node.name?.text ?? null;
  const up = node.parent;
  const holder = ts.isCallExpression(up) && isCallback(up) ? up.parent : up;
  return ts.isVariableDeclaration(holder) && ts.isIdentifier(holder.name) ? holder.name.text : null;
}

/** The name of the function a node stands in, and the function; null outside of every one with a name. */
function ownerOf(node: ts.Node): { readonly name: string; readonly root: ts.Node } | null {
  for (let root: ts.Node | undefined = node; root !== undefined; root = root.parent) {
    const name = nameOf(root);
    if (name !== null) return { name, root };
  }
  return null;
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

/** The kinds of nodes `File` reads. Most nodes are of another kind, and one look here is much faster than each question
 *  of `keep` and `read` for every node: a kind that one of them asks for has to stand here. */
const READ: ReadonlySet<ts.SyntaxKind> = new Set([
  ts.SyntaxKind.CallExpression,
  ts.SyntaxKind.TryStatement,
  ts.SyntaxKind.FunctionDeclaration,
  ts.SyntaxKind.FunctionExpression,
  ts.SyntaxKind.ArrowFunction,
  ts.SyntaxKind.MethodDeclaration,
  ts.SyntaxKind.ImportDeclaration,
  ts.SyntaxKind.ExportDeclaration,
  ts.SyntaxKind.VariableDeclaration,
]);

/** One file with what its names stand for: `<path>#<name>` for a function, the path for a whole file. It is walked once,
 *  here, and keeps the nodes the scan asks for: a walk of every file is most of the time the scan takes. */
class File {
  readonly path: string;
  readonly functions: (readonly [name: string, node: Fn])[] = [];
  readonly calls: ts.CallExpression[] = [];
  readonly tries: ts.TryStatement[] = [];
  private readonly names = new Map<string, string>();
  private readonly wholes = new Map<string, string>();
  readonly again = new Map<string, string>();
  readonly all: string[] = [];
  /** Whether the file has an `import()`: only then a parameter may stand for a file (`loaded`). */
  private later = false;

  private readonly paths: ReadonlySet<string>;

  constructor(source: Source, paths: ReadonlySet<string>) {
    this.paths = paths;
    this.path = source.path;
    walk(parse(source), (node) => {
      if (!READ.has(node.kind)) return;
      this.keep(node);
      this.read(node);
    });
  }

  private keep(node: ts.Node): void {
    if (ts.isCallExpression(node)) {
      this.calls.push(node);
      this.later ||= node.expression.kind === ts.SyntaxKind.ImportKeyword;
    } else if (ts.isTryStatement(node)) this.tries.push(node);
    else if (isFn(node)) {
      const name = nameOf(node);
      if (name !== null) this.functions.push([name, node]);
    }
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
    if (!this.later) return null;
    const isIt = (one: ts.ParameterDeclaration) => ts.isIdentifier(one.name) && one.name.text === name;
    for (let at = node.parent; at !== undefined; at = at.parent) {
      if (!ts.isArrowFunction(at) || !at.parameters.some(isIt)) continue;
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

/** Whether a refusal of `node` ends before it leaves `root`, or `node` is no part of what `root` runs itself. `body`
 *  finds the function of a handler given by its name. */
function ends(node: ts.Node, root: ts.Node, body: (handler: ts.Expression) => ts.Node): boolean {
  for (let at = node; at !== root; at = at.parent) {
    if (nameOf(at) !== null) return true;
    const up = at.parent;
    if (ts.isTryStatement(up) && at === up.tryBlock && up.catchClause && !throws(up.catchClause.block)) return true;
    const handler = handlerOf(at);
    if (handler !== null && !throws(body(handler))) return true;
    if (ts.isCallExpression(up) && at !== up.expression && NAMING.includes(up.expression.getText())) return true;
  }
  return false;
}

/** The places that turn a refused write into nothing: `<path> <function>: <what is written>`, sorted, one for each. */
export function swallowed(sources: readonly Source[]): string[] {
  const paths = new Set(sources.map(({ path }) => path));
  const files = new Map(sources.map((source) => [source.path, new File(source, paths)]));
  const functions = new Map<string, Fn[]>();
  for (const file of files.values()) {
    for (const [name, node] of file.functions) {
      const known = functions.get(`${file.path}#${name}`);
      if (known === undefined) functions.set(`${file.path}#${name}`, [node]);
      else known.push(node);
    }
  }
  /** The function a name stands for, through the files that only export it again. */
  const resolve = (key: string, seen: ReadonlySet<string> = new Set()): string => {
    if (functions.has(key) || seen.has(key)) return key;
    const [path, name] = key.split('#') as [string, string];
    const file = files.get(path)!;
    const next = [file.again.get(key), ...file.all.map((from) => `${from}#${name}`)].filter((one) => one !== undefined);
    return next.map((one) => resolve(one, new Set([...seen, key]))).find((one) => functions.has(one)) ?? key;
  };
  /** The function a handler names (one that drops, where several have the name), else the handler itself. */
  const bodyIn =
    (file: File) =>
    (handler: ts.Expression): ts.Node => {
      const key = file.named(handler);
      const nodes = key === null ? [] : (functions.get(resolve(key)) ?? []);
      return nodes.find(drops) ?? nodes[0] ?? handler;
    };
  /** The functions that let the refusal of a write out. */
  const writers = new Set<string>();
  /** The functions a refusal goes on to, by the function that lets it out. */
  const callers = new Map<string, string[]>();
  for (const file of files.values()) {
    for (const call of file.calls) {
      const named = isWrite(call) ? null : file.named(call.expression);
      const called = named === null ? null : resolve(named);
      if (!isWrite(call) && (called === null || !functions.has(called))) continue;
      const owner = ownerOf(call);
      if (owner === null) continue;
      if (ends(call, owner.root, bodyIn(file))) continue;
      const key = `${file.path}#${owner.name}`;
      if (called === null) writers.add(key);
      else callers.set(called, [...(callers.get(called) ?? []), key]);
    }
  }
  // the loop also reaches every function that is added while it runs
  for (const key of writers) for (const caller of callers.get(key) ?? []) writers.add(caller);
  /** The writes whose refusal leaves `root`. */
  const open = (root: ts.Node, file: File): ts.CallExpression[] => {
    const found: ts.CallExpression[] = [];
    walk(root, (node) => {
      if (!ts.isCallExpression(node)) return;
      const key = isWrite(node) ? null : file.named(node.expression);
      const writes = isWrite(node) || (key !== null && writers.has(resolve(key)));
      if (writes && !ends(node, root, bodyIn(file))) found.push(node);
    });
    return found;
  };
  const places: string[] = [];
  for (const file of files.values()) {
    const add = (root: ts.Node) => {
      const names = open(root, file).map(({ expression }) =>
        ts.isPropertyAccessExpression(expression) ? expression.name.getText() : expression.getText(),
      );
      const owner = ownerOf(root)?.name ?? '(file)';
      if (names.length > 0) places.push(`${file.path} ${owner}: ${[...new Set(names)].join(', ')}`);
    };
    for (const { tryBlock, catchClause } of file.tries) if (catchClause && isIdle(catchClause.block)) add(tryBlock);
    for (const { expression } of file.calls) {
      if (!ts.isPropertyAccessExpression(expression)) continue;
      const handler = handlerOf(expression.expression);
      if (handler !== null && drops(bodyIn(file)(handler))) add(expression.expression);
    }
  }
  return places.sort();
}
