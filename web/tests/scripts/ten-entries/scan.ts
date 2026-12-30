// The static guard of the ten entries (`ten-entries.test.ts`): what in the sources of the client could show or load
// more than ten entries of a list outside a list page, or offers a control for further entries. It reads the source as
// text, so it finds what the source says; what only a running page shows is found by the volume suite (`calm.ts`).
//
// - `list`: the windowed list (`<WindowedList`), which shows as many rows as there are. It belongs to a list page only
//   (`LIST_PAGES`).
// - `limit`: a `<ResponsiveTable` or an `<OverviewList` whose `limit` is not a number of at most ten, or that takes its
//   attributes from a value the source does not spell out there (`{...props}`), which may hold a `limit`. Without a
//   `limit` both show ten (their default, held by `ten-entries.test.ts`), so that is no place. In a file of
//   `LIST_PAGES` the table shows the rows of the list's window, which bounds them itself.
// - Any of the three components under another name (`import { WindowedList as Rows }`, `const Rows = WindowedList`) is a
//   place of the same kind: under its new name nothing else here would find it.
// - `request`: a module with a preview and no list page that asks the hub for more than ten entries, itself or through
//   a module of `src/core/` it imports. A number that comes from elsewhere is found where the page asks for it: the
//   volume suite reads the `limit` of every request of every route (`calm.ts`).
// - `unlimited`: a page with a preview and no list page that uses a read of `src/core/`, itself or through a hook
//   module (`.ts` of `src/ui/`) it imports, that asks a route with a `limit` for its list and names none. Without one
//   the hub answers its own number of entries, most often the whole list. Reads that no list shows stand in `UNSHOWN`.
// - `in-place`: a list paged where it stands (`usePlacePages`) instead of on a page of its own. The lists a person has
//   to see to the end before an act stand in `IN_PLACE`.
// - `markup`: a list made by hand whose reason in `list-markup.test.ts` names a bound above ten.
// - `control`: the use of a text that is that of a "more" control (`e2e/volume/more-controls.ts`).
// - `text`: a text of such a control that no source names as a whole (its key is put together, or nothing uses it).
import { dirname, join, normalize } from 'node:path';

export const MOST = 10;

/** One place that does not keep the rule of ten entries. */
export interface Place {
  /** The source file, from `web/`. */
  readonly file: string;
  /** What is found there (see the head of this file). */
  readonly kind: 'list' | 'limit' | 'request' | 'unlimited' | 'in-place' | 'markup' | 'control' | 'text';
  /** The component, the expression, the module or the text key that is found. */
  readonly what: string;
  /** How often it is found. */
  readonly count: number;
}

/** The files whose windowed list is that of a list page, each with its reason. */
export const LIST_PAGES: Readonly<Record<string, string>> = {
  'src/ui/calm/FullListPage.tsx': 'the shell of every list page',
  'src/ui/screens/community/Messages.tsx': 'the conversation of the community, nothing below it',
  'src/ui/screens/notifications/NotificationsScreen.tsx': 'the notifications of the user, a page of their own',
  'src/ui/screens/starts/StartsScreen.tsx': 'the one tree of the starts of an organization, a page of its own',
  'src/ui/screens/tasks/TableView.tsx': 'the table of the Tasks page, a mode of its one list, nothing below it',
  'src/ui/screens/tasks/TaskCardTable.tsx':
    '`TaskCardList`, the task list as a card table on its list pages; `TaskCardTable` shows ten',
  'src/ui/screens/tasks/TaskTable.tsx': 'the task list on its list pages; every other page has its form `short`',
  'src/ui/screens/support/SupportScreen.tsx': 'the released workgroups and the tasks of one, each a page of its own',
  'src/ui/task-tabs/chat/Timeline.tsx': 'the conversation of a task or a session, older items come by scrolling',
  'src/ui/whiteboard/BoardEntries.tsx': 'the notes of a whiteboard on its own page, nothing below them',
  'src/ui/screens/home/AttentionGroup.tsx':
    'the one list of a page of a situation (`/o/:org/situation`, `?situation=` of the Tasks page), the rest are links',
  'src/ui/screens/subscriptions/SubscriptionsAllScreen.tsx':
    'the list page "All subscriptions", which gives the shell its own body (nothing stands below the rows)',
  'src/ui/subscriptions/UnfiguredList.tsx':
    'the rows of the list page "All subscriptions" while an older hub has not answered their figures',
};

/** The reads without a limit whose entries no list shows, by module and read, each with what they are for. This is no
 *  list of places to repair: a read whose entries a page lists never belongs here. */
export const UNSHOWN: Readonly<Record<string, string>> = {
  'src/core/work/types.ts | loadTypes': 'the names of the task types and the choices of a field',
};

/** The lists paged where they stand, each with the reason why no page of their own can show them. */
export const IN_PLACE: Readonly<Record<string, string>> = {
  'src/ui/personacts/ActDialog.tsx': 'what the person passes over: the button waits until every page was opened',
  'src/ui/settings/sections/confirmations/rows.tsx':
    'what the person passes over: the button waits until every page was opened',
  'src/ui/release/ReleaseSign.tsx': 'what the person passes over: the button waits until every page was opened',
  'src/ui/subscriptions/NotComparedNote.tsx':
    'only the open flow of this browser knows these records: to leave the page would end it',
};

/** The lists that show as many rows as there are, and the previews that show at most their `limit`. */
const LONG = ['WindowedList'];
const SHORT = ['ResponsiveTable', 'OverviewList'];

type Sources = ReadonlyMap<string, string>;

/** Every opening tag `<name …>` in `source` (generic arguments and nested braces included, whole comment lines left
 *  out). */
export function tags(source: string, name: string): string[] {
  const text = source.replace(/^\s*\/\/.*$/gm, '');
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

/** The attributes a tag names itself, and the expressions it spreads (`{...expression}`), at its own level only. */
export function parts(tag: string): { readonly names: readonly string[]; readonly spreads: readonly string[] } {
  const names: string[] = [];
  const spreads: string[] = [];
  // the attributes begin after the name and its generic argument
  let at = /^<[\w.]+/.exec(tag)![0].length;
  if (tag[at] === '<') {
    let depth = 0;
    do {
      depth += tag[at] === '<' ? 1 : tag[at] === '>' ? -1 : 0;
      at += 1;
    } while (depth > 0 && at < tag.length);
  }
  while (at < tag.length) {
    if (tag[at] === '{') {
      const start = at + 1;
      let depth = 0;
      do {
        depth += tag[at] === '{' ? 1 : tag[at] === '}' ? -1 : 0;
        at += 1;
      } while (depth > 0 && at < tag.length);
      const inside = tag
        .slice(start, depth > 0 ? at : at - 1)
        .replace(/\s+/g, ' ')
        .trim();
      if (inside.startsWith('...')) spreads.push(inside.slice(3).trim());
    } else if (tag[at] === '"') {
      at = tag.indexOf('"', at + 1) + 1 || tag.length;
    } else {
      const name = /^[A-Za-z][\w-]*/.exec(tag.slice(at))?.[0];
      if (name !== undefined) names.push(name);
      at += name?.length ?? 1;
    }
  }
  return { names, spreads };
}

/** Whether a spread may hold a `limit`: it names one, or it is not an object the source spells out there (`{…}`, also
 *  after a condition). */
export function mayLimit(spread: string): boolean {
  if (/\blimit\b/.test(spread) || spread.includes('...')) return true;
  let plain = spread;
  // the innermost braces first, so that an object that holds others becomes one mark
  for (let before = ''; before !== plain;) [before, plain] = [plain, plain.replace(/\{[^{}]*\}/g, '@')];
  return !/^\(?(?:.*(?:&&|\?) ?)?@(?: ?: ?@)?\)?$/.test(plain);
}

/** The other names a file gives the component `name`, as the source says it. */
export function aliases(text: string, name: string): string[] {
  const imported = [...text.matchAll(new RegExp(`\\b(${name} as \\w+)\\b(?=[^;]*?\\} from )`, 'g'))];
  const assigned = [...text.matchAll(new RegExp(`\\b(const \\w+ = (?:\\w+\\()?${name})\\b(?!\\.)`, 'g'))];
  return [...imported, ...assigned].map(([, said]) => said!);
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

/** The source without its whole comment lines. */
const code = (text: string): string => text.replace(/^\s*(?:\/\/|\*|\/\*).*$/gm, '');

/** The top-level functions and constants of a module, by name. */
export function definitions(text: string): ReadonlyMap<string, string> {
  const plainCode = code(text);
  const starts = [...plainCode.matchAll(/^(?:export )?(?:default )?(?:async )?(?:function|const|class|let)\s+(\w+)/gm)];
  return new Map(starts.map((at, n) => [at[1]!, plainCode.slice(at.index, starts[n + 1]?.index)]));
}

/** The paths of `text` that are a route of `paged` (its parameters written as `#`); what follows such a path in the
 *  text is no part of another one. */
function pathsOf(text: string, paged: ReadonlySet<string>): string[] {
  const value = String.raw`\$\{(?:[^{}]|\{[^{}]*\})*\}`;
  return [...text.matchAll(new RegExp(`['"\`](/v1/(?:${value}|[^'"\`?$])*)`, 'g'))]
    .map(([, path]) => path!.replace(new RegExp(`([^/])${value}$`), '$1').replace(new RegExp(value, 'g'), '#'))
    .filter((path) => paged.has(path));
}

/** What says that a read carries a limit: its name, or the helper that writes the parameters of a page. */
const LIMITED = /limit|\b(?:pageQuery|pullParams|listTarget)\(/i;
const READS = /\brequest(?:<[^(]*>)?\(\s*'GET'/;

/** The names a module imports as values from the modules of the client, with the module of each. */
function importedNames(file: string, text: string, sources: Sources): (readonly [string, string])[] {
  return [...text.matchAll(/^import (?!type\b)[^;]*?from '(\.[^']+)';/gms)].flatMap(([statement]) => {
    const [from] = imports(file, statement, sources);
    const names = /\{([^}]*)\}/.exec(statement)?.[1]?.split(',') ?? [];
    const values = names.map((name) => name.trim()).filter((name) => name !== '' && !name.startsWith('type '));
    return from === undefined ? [] : values.map((name) => [from, name.split(' as ')[0]!] as const);
  });
}

/** The reads of `src/core/` that ask one of the routes `paged` for its list and name no limit, themselves or through
 *  another such read of their module, by module. */
export function bareReads(sources: Sources, paged: ReadonlySet<string>): ReadonlyMap<string, ReadonlySet<string>> {
  const found = new Map<string, Set<string>>();
  const modules = [...sources].filter(([file]) => file.startsWith('src/core/'));
  const parts = new Map(modules.map(([file, text]) => [file, definitions(text)]));
  const add = (file: string, name: string) => found.set(file, (found.get(file) ?? new Set()).add(name));
  for (const [file, defined] of parts) {
    // the constants and the small functions that only name an address, by their name
    const addresses = [...defined].filter(([, body]) => !body.includes('request(') && pathsOf(body, paged).length > 0);
    for (const [name, body] of defined) {
      if (!READS.test(body) || LIMITED.test(body)) continue;
      const named = addresses.some(([address]) => new RegExp(`\\b${address}\\b(?!(?:\\([^()]*\\))?\\}?/)`).test(body));
      if (named || pathsOf(body, paged).length > 0) add(file, name);
    }
  }
  for (const [file, names] of found) {
    // a read added on the way is looked for as well
    for (const other of names)
      for (const [name, body] of parts.get(file)!)
        if (!LIMITED.test(body) && new RegExp(`\\b${other}\\(`).test(body)) names.add(name);
  }
  return found;
}

/** The bare reads a page with a preview uses, itself or through a hook module it imports, as `module | read`. */
function unlimited(file: string, sources: Sources, bare: ReadonlyMap<string, ReadonlySet<string>>): string[] {
  const hooks = imports(file, sources.get(file)!, sources).filter(
    (at) => at.startsWith('src/ui/') && at.endsWith('.ts'),
  );
  const used = [file, ...hooks].flatMap((at) => importedNames(at, sources.get(at)!, sources));
  return [...new Set(used.filter(([from, name]) => bare.get(from)?.has(name)).map((read) => read.join(' | ')))];
}

/** The files that page a list where it stands. */
export const inPlace = (sources: Sources): string[] =>
  [...sources].filter(([, text]) => /(?<!function )\busePlacePages\(/.test(code(text))).map(([file]) => file);

/** The bound above ten that a reason of the table of list markup names, per file of the table. */
export function markupBounds(table: string): ReadonlyMap<string, number> {
  const found = new Map<string, number>();
  for (const [, file, entry] of table.matchAll(/^ {2}'(src\/[^']+)': \{(.*?)\},?$(?=\n {2}(?:'|\/\/)|\n\};)/gms)) {
    // the choices of a field and the pieces of one text are no lists of entries
    const reason = entry!.replace(/['"]\s*\+\s*['"]/g, '').replace(/\s+/g, ' ');
    if (/<option>|picker|pieces? of one|lines of a clipped/i.test(reason)) continue;
    const bounds = reason.matchAll(/(?:at most|up to) (\d+)(?!\d| bytes| KiB| characters| 000)/g);
    const most = Math.max(0, ...[...bounds].map(([, bound]) => Number(bound)));
    if (most > MOST) found.set(file!, most);
  }
  return found;
}

/** The English catalog that holds a text, by the area its key starts with. */
const catalogOf = (key: string): string => `src/core/i18n (${key.slice(0, key.indexOf('.'))})`;

const count = (text: string, part: string): number => text.split(part).length - 1;

/** Every place of the client that does not keep the rule, in a stable order. `paged` are the routes whose request names
 *  a `limit`; `known` holds what the tables above name. */
export function places(
  sources: Sources,
  table: string,
  more: readonly string[],
  paged: ReadonlySet<string> = new Set(),
  known: ReadonlySet<string> = new Set([...Object.keys(UNSHOWN), ...Object.keys(IN_PLACE)]),
): Place[] {
  const all = constants(sources.values());
  const bare = bareReads(sources, paged);
  const found: Place[] = [];
  const add = (file: string, kind: Place['kind'], what: string, times: number) => {
    if (times > 0) found.push({ file, kind, what, count: times });
  };
  for (const [file, text] of sources) {
    if (file.startsWith('src/ui/')) {
      if (!(file in LIST_PAGES))
        for (const name of LONG) {
          add(file, 'list', name, tags(text, name).length);
          for (const alias of aliases(text, name)) add(file, 'list', alias, 1);
        }
      const numbers = seen(text, all);
      const short = file in LIST_PAGES ? [] : SHORT.flatMap((name) => tags(text, name));
      const limits = short
        .map((tag) => attribute(tag, 'limit'))
        .filter((limit) => limit !== null)
        .filter((limit) => (valueOf(limit, numbers) ?? Infinity) > MOST);
      const spreads = short.flatMap((tag) => parts(tag).spreads).filter(mayLimit);
      limits.push(...spreads.map((spread) => `...${spread}`));
      if (!(file in LIST_PAGES)) for (const name of SHORT) limits.push(...aliases(text, name));
      for (const limit of new Set(limits)) add(file, 'limit', limit, limits.filter((other) => other === limit).length);
      const preview = /<(?:CalmOverview|Overview|OverviewList)[\s<>]/.test(text);
      const page = /<(?:FullListPage|WindowedList)[\s<>]/.test(text);
      if (preview && !page) {
        if (asksFor(text, all) > MOST) add(file, 'request', file, 1);
        for (const module of new Set(imports(file, text, sources)))
          if (module.startsWith('src/core/') && asksFor(sources.get(module)!, all) > MOST)
            add(file, 'request', module, 1);
        for (const read of unlimited(file, sources, bare)) if (!known.has(read)) add(file, 'unlimited', read, 1);
      }
    }
    for (const key of more) add(file, 'control', key, count(text, `'${key}'`) + count(text, `"${key}"`));
  }
  for (const file of inPlace(sources)) if (!known.has(file)) add(file, 'in-place', 'usePlacePages', 1);
  const named = new Set(found.map((place) => place.what));
  for (const key of more) if (!named.has(key)) add(catalogOf(key), 'text', key, 1);
  for (const file of markupBounds(table).keys()) add(file, 'markup', 'list-markup.test.ts', 1);
  return found.sort(
    (a, b) => a.file.localeCompare(b.file) || a.kind.localeCompare(b.kind) || a.what.localeCompare(b.what),
  );
}

/** The list pages that have a search or a filter and no order (06-web.md section 12.3c C4), by file. An order is the
 *  control of the shell (`sorts`, also spread as `controls` of `useHubView`) or the heads of the columns (`useHubSort`).
 *  A page without a list to narrow - it says that there is none, or it is signed as a whole - has neither. */
export function orderless(sources: Sources): string[] {
  return [...sources].flatMap(([file, text]) =>
    tags(text, 'FullListPage')
      .map((tag) => [...parts(tag).names, ...parts(tag).spreads].join(' '))
      .filter((said) => /\b(?:text|search|filters|custom|byHub|sortStays)\b/.test(said))
      .filter((said) => !/\b(?:sorts|controls)\b/.test(said) && !/\buseHubSort\(/.test(text))
      .map(() => file),
  );
}

/** The tags of a list that reads further pages (`onLoadMore`) and does not say whether the last read failed (`failed`):
 *  the list never guesses it, so such a list would ask again and again and never say why nothing comes. */
export function silentReads(sources: Sources): string[] {
  return [...sources].flatMap(([file, text]) =>
    ['FullListPage', ...LONG].flatMap((name) =>
      tags(text, name)
        .map((tag) => [...parts(tag).names, ...parts(tag).spreads].join(' '))
        .filter((said) => /\bonLoadMore\b/.test(said) && !/\bfailed\b/.test(said))
        .map(() => `${file} | ${name}`),
    ),
  );
}
