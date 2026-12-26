// The static guard of the ten entries (`ten-entries.test.ts`): what in the sources of the client could show or load
// more than ten entries of a list outside a list page, or offers a control for further entries. It reads the source as
// text, so it finds what the source says; what only a running page shows is found by the volume suite (`calm.ts`).
//
// - `list`: the windowed list (`<WindowedList`), which shows as many rows as there are. It belongs to a list page only
//   (`LIST_PAGES`).
// - `limit`: a `<ResponsiveTable` or an `<OverviewList` whose `limit` is not a number of at most ten (the default of
//   both is ten).
// - `request`: a module with a preview and no list page that asks the hub for more than ten entries, itself or through
//   a module of `src/core/` it imports.
// - `markup`: a list made by hand whose reason in `list-markup.test.ts` names a bound above ten.
// - `control`: the use of a text that is that of a "more" control (`e2e/volume/more-controls.ts`), or of a component
//   that is one (`CONTROLS`).
// - `text`: a text of such a control that no source names as a whole (its key is put together, or nothing uses it).
import { dirname, join, normalize } from 'node:path';
import type { OpenPlace } from '../../../e2e/volume/more-controls.ts';

export const MOST = 10;

/** The files whose windowed list is that of a list page, each with its reason. */
export const LIST_PAGES: Readonly<Record<string, string>> = {
  'src/ui/calm/FullListPage.tsx': 'the shell of every list page',
};

/** The components that are "more" controls. */
const CONTROLS = ['WindowMoves'];

type Sources = ReadonlyMap<string, string>;

/** Every opening tag `<name …>` in `text` (generic arguments and nested braces included). */
export function tags(text: string, name: string): string[] {
  return [...text.matchAll(new RegExp(`<${name}(?=[\\s<>/])`, 'g'))].map((found) => {
    const start = found.index;
    let depth = 0;
    let angle = 0;
    for (let at = start + name.length + 1; at < text.length; at += 1) {
      const char = text[at]!;
      if (char === '{') depth += 1;
      else if (char === '}') depth -= 1;
      else if (depth === 0 && char === '<') angle += 1;
      else if (depth === 0 && char === '>') {
        if (angle === 0) return text.slice(start, at + 1);
        angle -= 1;
      }
    }
    return text.slice(start);
  });
}

/** The expression of the attribute `name` of a tag; null without it. */
export function attribute(tag: string, name: string): string | null {
  const found = new RegExp(`\\s${name}=\\{`).exec(tag);
  if (found === null) return null;
  const start = found.index + found[0].length;
  let depth = 1;
  let at = start;
  for (; depth > 0 && at < tag.length; at += 1) depth += tag[at] === '{' ? 1 : tag[at] === '}' ? -1 : 0;
  const expression = tag.slice(start, at - 1);
  return expression.replace(/\s+/g, ' ').trim();
}

/** The numbers the constants of `texts` have, by name; a name with two values keeps the larger one. */
export function constants(texts: Iterable<string>): ReadonlyMap<string, number> {
  const found = new Map<string, number>();
  for (const text of texts)
    for (const [, name, value] of text.matchAll(/\bconst ([A-Z][A-Z0-9_]*)(?:: number)? = (\d[\d_]*)(?: as const)?;/g))
      found.set(name!, Math.max(found.get(name!) ?? 0, Number(value!.replaceAll('_', ''))));
  return found;
}

/** The number an expression is, as far as the source tells: a number, a constant, or null. */
function valueOf(expression: string, known: ReadonlyMap<string, number>): number | null {
  if (/^\d+$/.test(expression)) return Number(expression);
  return known.get(expression) ?? null;
}

/** The constants a file sees: its own before one of the same name elsewhere. */
const seen = (text: string, all: ReadonlyMap<string, number>): ReadonlyMap<string, number> =>
  new Map([...all, ...constants([text])]);

/** The largest number of entries `text` asks the hub for by name (`limit=50`, `limit: PAGE`, `limit: String(PAGE)`). */
export function asksFor(text: string, all: ReadonlyMap<string, number>): number {
  const known = seen(text, all);
  let most = 0;
  for (const [, value] of text.matchAll(/(?:[?&]limit=\$?\{?|\blimit: (?:String\()?)(\d+|[A-Z][A-Z0-9_]*)\b/g))
    most = Math.max(most, valueOf(value!, known) ?? 0);
  return most;
}

/** The modules of the client `file` imports as values. */
export function imports(file: string, text: string, sources: Sources): string[] {
  return [...text.matchAll(/^import (?!type\b)[^;]*?from '(\.[^']+)';/gms)].flatMap(([, path]) => {
    const base = normalize(join(dirname(file), path!)).replaceAll('\\', '/');
    return [base, `${base}.ts`, `${base}.tsx`, `${base}/index.ts`].filter((name) => sources.has(name));
  });
}

/** The bound above ten that a reason of the table of list markup names, per file of the table. */
export function markupBounds(table: string): ReadonlyMap<string, number> {
  const found = new Map<string, number>();
  for (const [, file, entry] of table.matchAll(/^ {2}'(src\/[^']+)': \{(.*?)\},?$(?=\n {2}(?:'|\/\/)|\n\};)/gms)) {
    // the choices of a field and the pieces of one text are no lists of entries
    const reason = entry!.replace(/['"]\s*\+\s*['"]/g, '').replace(/\s+/g, ' ');
    if (/<option>|picker|pieces? of one|lines of a clipped/i.test(reason)) continue;
    const bounds = [...reason.matchAll(/at most (\d+)(?! bytes| KiB| characters| 000)/g)].map(([, bound]) =>
      Number(bound),
    );
    const most = Math.max(0, ...bounds);
    if (most > MOST) found.set(file!, most);
  }
  return found;
}

/** The English catalog that holds a text, by the area its key starts with. */
const catalogOf = (key: string): string => `src/core/i18n (${key.slice(0, key.indexOf('.'))})`;

const count = (text: string, part: string): number => text.split(part).length - 1;

/** Every place of the client that does not keep the rule, in a stable order. */
export function places(sources: Sources, table: string, more: readonly string[]): OpenPlace[] {
  const all = constants(sources.values());
  const found: OpenPlace[] = [];
  const add = (file: string, kind: OpenPlace['kind'], what: string, times: number) => {
    if (times > 0) found.push({ file, kind, what, count: times });
  };
  for (const [file, text] of sources) {
    if (file.startsWith('src/ui/')) {
      if (!(file in LIST_PAGES)) add(file, 'list', 'WindowedList', tags(text, 'WindowedList').length);
      const known = seen(text, all);
      const limits = ['ResponsiveTable', 'OverviewList']
        .flatMap((name) => tags(text, name))
        .map((tag) => attribute(tag, 'limit'))
        .filter((limit) => limit !== null)
        .filter((limit) => (valueOf(limit, known) ?? Infinity) > MOST);
      for (const limit of new Set(limits)) add(file, 'limit', limit, limits.filter((other) => other === limit).length);
      const preview = /<(?:CalmOverview|Overview|OverviewList)[\s<>]/.test(text);
      const page = /<(?:FullListPage|FullListSection|WindowedList)[\s<>]/.test(text);
      if (preview && !page) {
        if (asksFor(text, all) > MOST) add(file, 'request', file, 1);
        for (const module of new Set(imports(file, text, sources)))
          if (module.startsWith('src/core/') && asksFor(sources.get(module)!, all) > MOST)
            add(file, 'request', module, 1);
      }
    }
    for (const name of CONTROLS) add(file, 'control', name, tags(text, name).length);
    for (const key of more) add(file, 'control', key, count(text, `'${key}'`) + count(text, `"${key}"`));
  }
  const named = new Set(found.map((place) => place.what));
  for (const key of more) if (!named.has(key)) add(catalogOf(key), 'text', key, 1);
  for (const file of markupBounds(table).keys()) add(file, 'markup', 'list-markup.test.ts', 1);
  return found.sort(
    (a, b) => a.file.localeCompare(b.file) || a.kind.localeCompare(b.kind) || a.what.localeCompare(b.what),
  );
}
