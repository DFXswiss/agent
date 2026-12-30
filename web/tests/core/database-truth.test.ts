// U-WEB-database-truth (owner rule 2026-12-10, CONTRIBUTING.md "The frontend shows what the database holds"): "Das
// Frontend zeigt an, was in der Datenbank steht. Punkt. Nichts anderes." A guard against the forms a violation took:
//
// - a module-level `Map`, `WeakMap`, `Set` or `WeakSet` that starts empty, in a module of `src/core` that reads the hub
//   (`.request(`), can keep a hub answer across loads (the "kept answers" of "My subscriptions"). Every such map must be
//   named below with why it is no copy of a hub answer shown later (request sharing within one load, a throttle, a memo
//   of immutable verified state, a write guard). A new one fails here until a review accepts it with its reason - or,
//   better, it is removed. A cache in a module that does not call the hub itself is a matter of the review;
// - the query of the figures of "My subscriptions" carries no verdict of the browser (`skip`, `unloaded`);
// - the page never reuses a record answer by its listed version (`keptAnswers`, `recordAnswer` with a kept map).
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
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

/**
 * The module-level maps of modules that read the hub that are no copy of a hub answer shown later, each with its
 * reason (`<file>:<name>`). Judged in the review of PR 898 (2026-12-10).
 */
const ACCEPTED: Readonly<Record<string, string>> = {
  'core/tasks/send.ts:retries': 'a write retry guard per store generation; holds no answer that is shown',
  'core/tasks/org-events.ts:loads': 'shares one running read per scope within one store generation',
  'core/tasks/org-events.ts:byScope': 'a memo keyed by the immutable verified events object of a scope',
  'core/tasks/list.ts:rowsCache': 'a memo keyed by the immutable list and rows objects of the store',
  'core/tasks/list.ts:listReads': 'the newest running read per list and the rows it asked for; holds no answer',
  'core/tasks/list.ts:titleQueues': 'a queue of title reads per store; their results go into the store',
  'core/store/slices/monitoring.ts:reads': 'the sequence of the newest read per key: only the newest read applies',
  'core/monitoring/charts.ts:loading': 'shares one running read per key; it holds promises, no hub answer',
  'core/jobs/self-wraps.ts:queues': 'a work queue of self-wraps per store; holds no answer',
  'core/jobs/log-verify.ts:platformLocks': 'serialises the verification of the platform log per store',
  'core/net/old-pages.ts:heads': 'compatibility with an older hub: the page heads of one paging',
  'core/net/pages.ts:unsupported': 'compatibility with an older hub: marks a client whose hub pages no list',
  'core/org/pages.ts:unpaged': 'compatibility with an older hub: marks a client whose hub pages no org list',
  'core/lists/view.ts:plain': 'compatibility with an older hub: marks the lists whose hub knows no order and search',
  'core/whiteboards/actions.ts:unpaged': 'compatibility with an older hub: marks a client whose hub pages no board',
  'core/credentials/rotation.ts:handledSets': 'which key sets a rotation handled in this store generation',
  'core/agents/naming.ts:previousNames': 'keeps the identity of an index of decrypted names between renders',
  'core/agents/naming.ts:pulled': 'shares one running read of an agent log per store generation',
  'core/operations/load.ts:shared': 'shares one running read per operation',
  'core/account/own-name.ts:attempted': 'a write-attempt guard: writes the own name once per session',
  'core/attention/load.ts:throttles': 'throttles re-reads of the counters to one per second',
  'core/attention/load.ts:acrossReads': 'the numbers of the reads of the counters per store: no earlier read writes',
  'core/attention/load.ts:tasks': 'shares one running read of a task row',
  'core/community/engine.ts:engines': 'the community engine of a store; it reads the hub itself',
  'core/org/orgname.ts:attempted': 'a write-attempt guard: writes an organization name once per session',
  'core/support/area.ts:verifiedWith': 'a memo keyed by an immutable verified event entry',
  'core/support/area.ts:infos': 'a memo keyed by the immutable verified events object of a scope',
  'core/requests/bodies.ts:registered': 'the checks of the request kinds, registered at start; no hub data',
  'core/pulls/links.ts:newestReads': 'the number of the newest read per list of a store: only the newest read writes',
  'core/github/identities.ts:loads': 'the numbers of the newest loads per store: no earlier load writes',
};

/** A module-level `Map`, `WeakMap`, `Set` or `WeakSet` that starts empty and may be written (the form of a cache),
 *  also with a type annotation and type arguments; a constant filled from a literal or typed `Readonly…` is none. */
const MAP_RE =
  /^(?:export )?(?:const|let) (\w+)(\s*:[^=\n]+)?\s*=\s*new (?:Weak)?(?:Map|Set)\b(?:<[^()\n]*>)?\(\s*\)/gm;

/** The methods of a list that call what they are given at once and keep nothing of it. */
const AT_ONCE = /^(every|filter|find|findIndex|findLast|flatMap|forEach|map|reduce|some|sort|toSorted)$/;

/** Those of them that also use nothing of what the callback gives but whether it is true. */
const GIVES_NOTHING = /^(every|filter|find|findIndex|findLast|forEach|some)$/;

/** Whether the value of `node` goes nowhere: it is a statement of its own, or what a callback of a list gives to a method
 *  that keeps nothing of it. */
function dropped(node: ts.Node): boolean {
  const { parent } = node;
  if (ts.isExpressionStatement(parent) || ts.isVoidExpression(parent)) return true;
  if (ts.isParenthesizedExpression(parent)) return dropped(parent);
  // `ready && all.add(row)`, `first ? all.add(row) : all.add(other)`
  const chosen =
    (ts.isBinaryExpression(parent) &&
      parent.right === node &&
      [ts.SyntaxKind.AmpersandAmpersandToken, ts.SyntaxKind.BarBarToken, ts.SyntaxKind.QuestionQuestionToken].includes(
        parent.operatorToken.kind,
      )) ||
    (ts.isConditionalExpression(parent) && parent.condition !== node);
  if (chosen) return dropped(parent);
  const callback = ts.isReturnStatement(parent) ? ts.findAncestor(parent, ts.isFunctionLike) : parent;
  if (callback === undefined || !(ts.isArrowFunction(callback) || ts.isFunctionExpression(callback))) return false;
  const call = callback.parent;
  return (
    ts.isCallExpression(call) &&
    ts.isPropertyAccessExpression(call.expression) &&
    GIVES_NOTHING.test(call.expression.name.text)
  );
}

/** Whether `use`, a collection or what gives it again, only reads or fills it where it stands. */
function usedUp(use: ts.Node): boolean {
  const walked = (node: ts.Node) =>
    (ts.isForOfStatement(node.parent) && node.parent.expression === node) || ts.isSpreadElement(node.parent);
  const { parent } = use;
  if (ts.isParenthesizedExpression(parent)) return usedUp(parent);
  if (!ts.isPropertyAccessExpression(parent) || parent.expression !== use) return walked(use) || dropped(use);
  // an iterator holds its collection
  if (/^(entries|keys|values)$/.test(parent.name.text)) return walked(parent.parent);
  if (!/^(add|set)$/.test(parent.name.text)) return true;
  // `add` and `set` give the collection itself
  return ts.isCallExpression(parent.parent) && parent.parent.expression === parent && usedUp(parent.parent);
}

/** Whether `use` of a collection only reads or fills it in place, in the function `inside` or in a callback that a
 *  method of a list calls at once; every other use may keep it. */
function inPlace(use: ts.Identifier, inside: ts.Node): boolean {
  for (let up: ts.Node = use.parent; up !== inside; up = up.parent) {
    if (!ts.isFunctionLike(up)) continue;
    const call = up.parent;
    if (!ts.isCallExpression(call) || !ts.isPropertyAccessExpression(call.expression)) return false;
    if (!AT_ONCE.test(call.expression.name.text)) return false;
  }
  return usedUp(use);
}

/** Whether `node`, the type or the value of a variable of a function, is a collection that ends with the function. */
function ends(node: ts.Node): boolean {
  const variable = node.parent;
  if (!ts.isVariableDeclaration(variable) || !ts.isIdentifier(variable.name)) return false;
  const { name } = variable;
  const inside = ts.findAncestor(variable, ts.isFunctionLike);
  if (inside === undefined) return false;
  const kept = (at: ts.Node): boolean => {
    if (!ts.isIdentifier(at)) return ts.forEachChild(at, (child) => kept(child) || undefined) === true;
    if (at === name || at.text !== name.text) return false;
    const { parent } = at;
    const label = (ts.isPropertyAccessExpression(parent) || ts.isPropertyAssignment(parent)) && parent.name === at;
    return !label && !inPlace(at, inside);
  };
  return !kept(inside);
}

/**
 * The places of a module that hold an opened subscription longer than a render: a module-level constant, a field of a
 * class, and the values of any map or set that does not end with its function, each with the types of the module they
 * name and also when the type was imported under another name. The key of a `WeakMap` is not held, and neither is what a
 * function takes or gives; the properties of a component are no field of a class.
 */
function held(text: string): string[] {
  const source = ts.createSourceFile('module.tsx', text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const types = new Map<string, ts.Node>();
  const imported = new Map<string, string>();
  for (const statement of source.statements) {
    if (ts.isInterfaceDeclaration(statement) || ts.isTypeAliasDeclaration(statement))
      types.set(statement.name.text, statement);
    const bindings = ts.isImportDeclaration(statement) ? statement.importClause?.namedBindings : undefined;
    if (bindings !== undefined && ts.isNamedImports(bindings))
      for (const { name, propertyName } of bindings.elements)
        if (propertyName !== undefined) imported.set(name.text, propertyName.text);
  }
  /** The name of the type or the class that `node` names, without the module it is taken from. */
  const nameOf = (node: ts.TypeReferenceNode | ts.ImportTypeNode | ts.NewExpression): string => {
    const named = ts.isNewExpression(node)
      ? node.expression
      : ts.isImportTypeNode(node)
        ? node.qualifier
        : node.typeName;
    if (named === undefined) return '';
    return ts.isQualifiedName(named) ? named.right.text : (imported.get(named.getText()) ?? named.getText());
  };
  const names = (node: ts.Node | undefined, seen: readonly string[] = []): boolean => {
    if (node === undefined || ts.isFunctionLike(node)) return false;
    if (!ts.isTypeReferenceNode(node) && !ts.isImportTypeNode(node) && !ts.isNewExpression(node))
      return ts.forEachChild(node, (child) => names(child, seen) || undefined) === true;
    const name = nameOf(node);
    if (name === 'Subscription') return true;
    if (!seen.includes(name) && names(types.get(name), [...seen, name])) return true;
    return (node.typeArguments ?? []).slice(/^Weak(Map|Set)$/.test(name) ? 1 : 0).some((type) => names(type, seen));
  };
  const found: string[] = [];
  const visit = (node: ts.Node): void => {
    const field =
      ts.isPropertyDeclaration(node) ||
      (ts.isVariableDeclaration(node) &&
        ts.isVariableStatement(node.parent.parent) &&
        node.parent.parent.parent === source) ||
      (ts.isParameter(node) && ts.isParameterPropertyDeclaration(node, node.parent));
    const collection =
      (ts.isNewExpression(node) && /^(Weak)?(Map|Set)$/.test(node.expression.getText())) ||
      (ts.isTypeReferenceNode(node) && /^(Readonly|Weak)?(Map|Set)$/.test(node.typeName.getText()));
    if (field ? names(node.type) || names(node.initializer) : collection && names(node) && !ends(node)) {
      found.push(node.getText());
      return;
    }
    // what a function takes or gives is held by whoever calls it
    const given = ts.isParameter(node) || ts.isFunctionLike(node) ? node.type : undefined;
    ts.forEachChild(node, (child) => {
      if (child !== given) visit(child);
    });
  };
  visit(source);
  return found;
}

describe('the frontend shows what the database holds', () => {
  it('keeps no hub answer in a module-level map of a module that reads the hub, beyond the accepted ones', () => {
    const found: string[] = [];
    for (const path of files(join(ROOT, 'core'))) {
      const text = readFileSync(path, 'utf8');
      if (!text.includes('.request(')) continue;
      for (const match of text.matchAll(MAP_RE)) {
        if (match[2]?.includes('Readonly') === true) continue;
        found.push(`${relative(ROOT, path)}:${match[1]!}`);
      }
    }
    const unaccepted = found.filter((name) => ACCEPTED[name] === undefined);
    expect(unaccepted, 'a new module-level map in a module that reads the hub: see CONTRIBUTING.md').toEqual([]);
    // an accepted entry that is gone is taken out of the list, so the list stays what the code holds
    expect(Object.keys(ACCEPTED).filter((name) => !found.includes(name))).toEqual([]);
  });

  it('lets the hub decide the state, the figures and the order of milestones (ADR-1049 section 3)', () => {
    const api = readFileSync(join(ROOT, 'core/milestones/api.ts'), 'utf8');
    // the list's query names only what the person chose: open or ended, at risk or overdue, a workgroup, a task, the page
    expect([...api.matchAll(/params\.set\('(\w+)'/g)].map((match) => match[1])).toEqual([
      'state',
      'status',
      'wg',
      'task',
      'limit',
      'cursor',
    ]);
    // no module of milestones computes a state or keeps an answer: the state words come from the hub's `state`
    for (const name of ['api.ts', 'model.ts', 'sealed.ts', 'rights.ts', 'target.ts']) {
      const text = readFileSync(join(ROOT, 'core/milestones', name), 'utf8');
      expect(text, name).not.toMatch(/=\s*new (?:Weak)?(?:Map|Set)\b/);
      expect(text, name).not.toMatch(/state:\s*'(?:at_risk|overdue|reached)'/);
    }
  });

  it('sends no verdict of the browser to the figures of "My subscriptions" and reuses no record answer', () => {
    const summary = readFileSync(join(ROOT, 'core/subscriptions/summary.ts'), 'utf8');
    expect(summary).not.toMatch(/query\.set\(\s*'(skip|unloaded)'/);
    expect(summary).not.toMatch(/add\(\s*'(skip|unloaded)'/);
    const subscriptions = readFileSync(join(ROOT, 'core/subscriptions/subscriptions.ts'), 'utf8');
    expect(subscriptions).not.toMatch(/keptAnswers|listedVersions/);
  });

  it('keeps no subscription address across loads: each load reads them with the rows (ADR-1892 section 6e)', () => {
    // the address book of pull request 2260 kept the read addresses in a module-level WeakMap of `src/ui` for the whole
    // sign-in, outside the scan of `src/core` above; the addresses now come with the hub's rows of each load
    for (const name of [
      'core/credentials/address.ts',
      'core/subscriptions/addresses.ts',
      'core/subscriptions/subscriptions.ts',
      'core/subscriptions/orgs.ts',
      'core/subscriptions/orgmanage.ts',
      'core/subscriptions/transfer.ts',
      'core/crypto/subaddress.ts',
      'ui/subscriptions/texts.ts',
      'ui/subscriptions/useSubscriptions.ts',
      'ui/subscriptions/OrgSubscriptions.tsx',
      'ui/subscriptions/OrgManager.tsx',
      'ui/subscriptions/managed.tsx',
    ]) {
      const text = readFileSync(join(ROOT, name), 'utf8');
      expect(
        [...text.matchAll(MAP_RE)].map((match) => match[1]),
        name,
      ).toEqual([]);
    }
    expect(files(join(ROOT, 'ui/subscriptions')).map((path) => relative(ROOT, path))).not.toContain(
      'ui/subscriptions/addressBook.ts',
    );
  });

  it('keeps no opened subscription beside the lists: the writes of one know a read by a mark alone', () => {
    // `writes.ts` keeps the pending writes and what failed above the rows; until Review 2 of #3685 it kept the opened
    // subscription of every card with them, its address and note, also after the page was left
    const kept = files(join(ROOT, 'ui/subscriptions')).flatMap((path) =>
      [...readFileSync(path, 'utf8').matchAll(MAP_RE)].map((match) => `${relative(ROOT, path)}:${match[1]!}`),
    );
    expect(kept).toEqual(['ui/subscriptions/writes.ts:kept']);
    for (const path of files(join(ROOT, 'ui/subscriptions')))
      expect(held(readFileSync(path, 'utf8')), relative(ROOT, path)).toEqual([]);
    // what is held in use: `tests/ui/subscription-writes.test.tsx`
  });

  it.each([
    'const kept = new Map<string, { over: Subscription }>();',
    'const kept = new Map<string, readonly Subscription[]>();',
    'const kept: Map<string, Subscription | null> = new Map();',
    'function list() { return new Set<Subscription>(); }',
    'let last: Subscription | null = null;',
    'class Writes { private item: Subscription | null = null; }',
    'class Writes { constructor(private readonly item: Subscription) {} }',
    'interface Outcome { over: Subscription }\nclass Writes { private current: Outcome | null = null; }',
    'type Rows = readonly Subscription[];\nconst kept = new Map<string, Rows>();',
    'const kept = new WeakMap<object, Subscription>();',
    // under another name
    "import { type Subscription as Login } from './a';\nconst kept = new Map<string, Login>();",
    "import type * as core from './a';\nlet last: core.Subscription | null = null;",
    "let last: import('./a').Subscription | null = null;",
    // of a function, but kept after it
    'function list() { const all = new Set<Subscription>(); return all; }',
    'function list() { const all = new Set<Subscription>(); return all.values(); }',
    'function list() { const all = new Set<Subscription>(); return () => all.size; }',
    'let last: unknown;\nfunction list() { const all = new Set<Subscription>(); last = { all }; }',
    // `add` and `set` give the collection they fill
    'function list(row: Subscription) { const all = new Set<Subscription>(); return all.add(row); }',
    'let last: unknown;\nfunction list(row: Subscription) { const all = new Map<string, Subscription>(); last = all.set(row.id, row); }',
    'function list(row: Subscription) { const all = new Set<Subscription>(); const same = all.add(row); return same; }',
    'function list(row: Subscription) { const all = new Set<Subscription>(); return all.add(row).add(row); }',
    'function list(row: Subscription) { const all = new Set<Subscription>(); return all.add(row).values(); }',
    'function list(rows: Subscription[]) { const all = new Set<Subscription>(); return rows.map((row) => all.add(row)); }',
    'function list(row: Subscription) { const all = new Set<Subscription>(); return row.primary && all.add(row); }',
    'function Card() { const all = useRef(new Map<string, Subscription>()); return all; }',
  ])('finds an opened subscription that is held: %s', (text) => {
    expect(held(text)).toHaveLength(1);
  });

  it.each([
    'const reads = new WeakMap<Subscription, { labels: string }>();',
    'class Writes { show(item: Subscription): void {} }',
    'class Writes { private readonly show: (item: Subscription) => void = () => undefined; }',
    'interface Props { readonly item: Subscription }\nexport function Card({ item }: Props) { return item.id; }',
    "import { type Subscription as Login } from './a';\nconst reads = new WeakMap<Login, string>();",
    'function count(all: ReadonlyMap<string, Subscription>) { return all.size; }',
    'function count(rows: Subscription[]) { const all = new Map<string, Subscription>(); for (const row of rows) all.set(row.id, row); return all.size; }',
    'function ids(rows: Subscription[]) { const all: Set<Subscription> = new Set(); rows.forEach((row) => all.add(row)); return [...all.values()].map(({ id }) => id); }',
    'function count(row: Subscription) { const all = new Set<Subscription>(); return all.add(row).add(row).size; }',
    'function count(row: Subscription) { const all = new Set<Subscription>(); all.add(row).add(row); return all.size; }',
    'function count(row: Subscription) { const all = new Set<Subscription>(); row.primary && all.add(row); return all.size; }',
    'function ids(row: Subscription) { const all = new Set<Subscription>(); return [...all.add(row)].map(({ id }) => id); }',
  ])('finds none where nothing is held: %s', (text) => {
    expect(held(text)).toEqual([]);
  });
});
