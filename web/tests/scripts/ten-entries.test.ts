// U-WEB-ten-entries (the owner's rule of 2026-12-26): a list on a page that shows anything else as well has at most ten
// entries and loads no more than these; one link with the hub's total leads to the page of the list; no control brings
// further entries. This source test finds every place of `web/src` that does not keep the rule (`ten-entries/scan.ts`
// says how), and there is none. Two short tables beside the scan name what is no such place: reads whose entries no
// list shows (`UNSHOWN`), and what a person has to see to the end before an act (`IN_PLACE`). What a page shows and
// asks the hub for is checked by the volume suite (`e2e/volume/calm.ts`).
import { readdirSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { catalogTexts, moreKeys, NO_CONTROL, plain, saysMore } from '../../e2e/volume/more-controls.ts';
import { readSource, WEB_DIR } from '../helpers';
import index from '../../../contracts/api/INDEX.json';
import {
  aliases,
  asksFor,
  attribute,
  bareReads,
  constants,
  definitions,
  IN_PLACE,
  imports,
  inPlace,
  LIST_PAGES,
  markupBounds,
  mayLimit,
  orderless,
  parts,
  type Place,
  places,
  silentReads,
  tags,
  UNSHOWN,
} from './ten-entries/scan.ts';

const files = (dir: string): string[] =>
  readdirSync(join(WEB_DIR, dir), { withFileTypes: true }).flatMap((entry) => {
    const path = `${dir}/${entry.name}`;
    if (entry.isDirectory()) return files(path);
    return /\.tsx?$/.test(path) ? [path] : [];
  });

/** The routes whose request names a `limit`, their parameters written as `#`. */
const pagedRoutes = (): ReadonlySet<string> =>
  new Set(
    index.endpoints
      .filter(({ method, request }) => {
        if (method !== 'GET' || request === null) return false;
        const schema = JSON.parse(readSource(`../contracts/${request}`)) as { readonly properties?: object };
        return 'limit' in (schema.properties ?? {});
      })
      .map(({ path }) => path.replace(/\{[^}]*\}/g, '#')),
  );

const line = ({ file, kind, what, count }: Place): string => `${file} | ${kind} | ${what} | ${count}`;

describe('the rule of ten entries', () => {
  const sources = new Map(files('src').map((path) => [path, readSource(path)]));

  it('is kept everywhere', () => {
    const table = readSource('tests/scripts/list-markup.test.ts');
    const found = places(sources, table, moreKeys(catalogTexts(WEB_DIR)), pagedRoutes());
    expect(found.map(line)).toEqual([]);
  });

  it('names in its two tables only what the client still has', () => {
    const table = readSource('tests/scripts/list-markup.test.ts');
    const found = places(sources, table, [], pagedRoutes(), new Set());
    const reads = found.filter(({ kind }) => kind === 'unlimited').map(({ what }) => what);
    expect(new Set(reads)).toEqual(new Set(Object.keys(UNSHOWN)));
    expect(inPlace(sources).sort()).toEqual(Object.keys(IN_PLACE).sort());
  });

  it('holds for a preview that names no limit: both show ten then', () => {
    expect(readSource('src/ui/calm/Overview.tsx')).toMatch(/\{ items, [^}]*\blimit = OVERVIEW_LIMIT\b/);
    expect(readSource('src/ui/calm/ResponsiveTable.tsx')).toMatch(/\blimit = OVERVIEW_LIMIT\b/);
    expect(constants(sources.values()).get('OVERVIEW_LIMIT')).toBe(10);
  });

  it('is told by every list that reads further pages whether the last read failed', () => {
    expect(silentReads(sources)).toEqual([]);
  });

  it('has an order on every list page a reader can search or filter', () => {
    expect(orderless(sources)).toEqual([]);
  });

  it('names list pages that exist and show a windowed list', () => {
    for (const path of Object.keys(LIST_PAGES)) expect(tags(sources.get(path)!, 'WindowedList'), path).not.toEqual([]);
  });
});

describe('what a "more" control says', () => {
  it.each([
    'Load more',
    'Load all',
    'Load {count} more',
    'Load older entries',
    'Show 50 more',
    '1,250 more entries – show',
    '{count} newer entries – show',
    '{count} more',
    'Older entries',
    'Search further',
    'Mehr laden',
    'Alle laden',
    '50 weitere laden',
    'Weitere Einträge laden',
    'Mehr anzeigen',
    "1'250 weitere Einträge – anzeigen",
    'Ältere Nachrichten anzeigen',
    '{count} weitere',
    'Nächste Einträge',
    'Weiter suchen',
    'Show more entries',
    'Next page',
    'See more',
    'Show later agents',
    'View the remaining 12 people',
    'Weitere anzeigen',
    'Mehr Einträge anzeigen',
    'Nächste Seite',
    'Die übrigen Personen einblenden',
    'Show the rest',
    'Den Rest anzeigen',
    '+12 more',
    '+12 weitere',
    '{count} more tasks',
    '{count} further pull requests',
    '{count} weitere Personen',
    'More',
    'Mehr',
    'Mehr …',
    'Show the other 12 people',
    'Die anderen Personen anzeigen',
    'Show next page',
    'Read older messages',
  ])('%s', (text) => expect(saysMore(text)).toBe(true));

  it.each([
    'Show all 137',
    'Alle 137 anzeigen',
    'More filters',
    'Mehr Filter',
    'Weitere Filter',
    'Show text',
    'Show more text',
    'Show more (120 more characters)',
    'Mehr Text anzeigen',
    'Earlier agents',
    'Frühere Agenten',
    'Weitere Tasks: 5. Ihre Workgroups zeigen sie.',
    'Next',
    '',
    'Loading …',
    'Show more details',
    'Mehr Details anzeigen',
    'Weitere Informationen anzeigen',
    'Read more',
    '{count} more characters',
    'Andere Workgroup anzeigen',
    'Show other workgroup',
    'Show next step',
    'Nächsten Schritt anzeigen',
    'More than 12 tasks wait',
  ])('is not said by "%s"', (text) => expect(saysMore(text)).toBe(false));

  it('leaves out by name only texts that say its words, each with what it is instead', () => {
    const texts = catalogTexts(WEB_DIR);
    for (const [key, reason] of Object.entries(NO_CONTROL)) {
      expect((texts.get(key) ?? []).some(saysMore), key).toBe(true);
      expect(reason.length, key).toBeGreaterThan(10);
    }
    expect(moreKeys(new Map([['shell.more', ['More']]]))).toEqual([]);
  });

  it('is compared without its values', () => {
    expect(plain('  {from}–{to} of\n 1’250.5 ')).toBe('#–# of #');
  });

  it('is found by its key in either language', () => {
    const texts = new Map([
      ['a.more', ['Load more', 'Weiteres']],
      ['a.save', ['Save', 'Speichern']],
      ['b.more', ['Further', 'Mehr laden']],
    ]);
    expect(moreKeys(texts)).toEqual(['a.more', 'b.more']);
    expect(catalogTexts(WEB_DIR).get('calm.overview.show-all.more')).toEqual(['Alle anzeigen', 'Show all']);
  });
});

describe('the scan', () => {
  it('reads whole tags, with generic arguments, nested tags and braces', () => {
    const text = 'a <List<Row> a={x > 1} b={<b>y</b>} /> <Lists /> <List>\n<List b="';
    expect(tags(text, 'List')).toEqual(['<List<Row> a={x > 1} b={<b>y</b>} />', '<List>', '<List b="']);
    expect(tags('<Lists />', 'List')).toEqual([]);
  });

  it('leaves out the tags of comment lines', () => {
    expect(tags('// a <List a={1} />\n  // <List />\n<List b />', 'List')).toEqual(['<List b />']);
  });

  it('knows what a tag names itself and what it spreads', () => {
    const tag = '<T<Row<A>> {...rest} a={{ limit: 1 }} b="limit" c {...(x && { d: 1 })} />';
    expect(parts(tag)).toEqual({ names: ['a', 'b', 'c'], spreads: ['rest', '(x && { d: 1 })'] });
    expect(parts('<T {...rest')).toEqual({ names: [], spreads: ['rest'] });
  });

  it('knows which spread may hold a limit', () => {
    for (const spread of ['rest', 'props.table', 'of(x)', '{ limit: all }', '{ ...rest }', '(open ? rest : {})'])
      expect(mayLimit(spread), spread).toBe(true);
    for (const spread of ['{ a: 1 }', '(x !== undefined && { a: { b: 1 } })', '(open ? { a: 1 } : {})'])
      expect(mayLimit(spread), spread).toBe(false);
  });

  it('finds the other names of a component', () => {
    const named = "import { A, List as Rows } from './l';\nconst Own = List;\nconst M = memo(List);";
    expect(aliases(named, 'List')).toEqual(['List as Rows', 'const Own = List', 'const M = memo(List']);
    const used = "import { List } from './l';\nconst size = List.length;\nconst x = Lists;";
    expect(aliases(used, 'List')).toEqual([]);
  });

  it('finds a list that reads further pages without saying whether the last read failed', () => {
    const sources = new Map([
      ['src/ui/a.tsx', '<WindowedList onLoadMore={f} failed={x} /><FullListPage items={i} />'],
      ['src/ui/b.tsx', '<FullListPage onLoadMore={f} /><WindowedList {...(p && { onLoadMore: f })} />'],
      ['src/ui/c.tsx', '<FullListPage {...(p && { onLoadMore: f, failed: g })} />'],
    ]);
    expect(silentReads(sources)).toEqual(['src/ui/b.tsx | FullListPage', 'src/ui/b.tsx | WindowedList']);
  });

  it('finds a list page that can be searched or filtered and has no order', () => {
    const sources = new Map([
      ['src/ui/a.tsx', '<FullListPage text={t} sorts={s} /><FullListPage {...asked.controls} byHub={b} />'],
      ['src/ui/b.tsx', '<FullListPage text={t} /><FullListPage items={i} /><FullListPage<Row> filters={f} text={t} />'],
      ['src/ui/c.tsx', '<FullListPage {...(on && { sorts })} sortStays />'],
      ['src/ui/d.tsx', 'const sort = useHubSort(ORDERS);\n<FullListPage text={t} tableHead={h} />'],
    ]);
    expect(orderless(sources)).toEqual(['src/ui/b.tsx', 'src/ui/b.tsx']);
  });

  it('reads the expression of an attribute', () => {
    const tag = '<T limit={open ? { a: 1 }.a :\n  rows.length} label="limit" />';
    expect(attribute(tag, 'limit')).toBe('open ? { a: 1 }.a : rows.length');
    expect(attribute(tag, 'label')).toBeNull();
    expect(attribute('<T limit={5', 'limit')).not.toBeNull();
  });

  it('knows constants, the larger one of two of a name', () => {
    const found = constants([
      'export const PAGE = 1_000;\nconst STEP: number = 5;',
      'const STEP = 20 as const;',
      'let X = 3;',
    ]);
    expect([...found]).toEqual([
      ['PAGE', 1000],
      ['STEP', 20],
    ]);
  });

  it('knows how many entries a module asks for, by its own constants first', () => {
    const all = new Map([['PAGE', 200]]);
    expect(asksFor('`/v1/x?limit=50&a=1`', all)).toBe(50);
    expect(asksFor('`/v1/x?a=1&limit=${PAGE}`', all)).toBe(200);
    expect(asksFor('const PAGE = 10;\nask({ limit: String(PAGE) }); ask({ limit: 5 });', all)).toBe(10);
    expect(asksFor('ask({ limit: UNKNOWN })', all)).toBe(0);
    expect(asksFor('no request', all)).toBe(0);
  });

  it('finds the reads of a paged route that name no limit, also through another read', () => {
    const paged = new Set(['/v1/x', '/v1/x/#/y']);
    const sources = new Map([
      [
        'src/core/x.ts',
        [
          "const PATH = '/v1/x';",
          'const under = (id: string) => `/v1/x/${enc(id)}`;',
          "const bare = () => client.request('GET', PATH);",
          "const filtered = () => client.request('GET', `/v1/x/${enc(id)}/y${query}`);",
          "const some = () => client.request('GET', `${PATH}?limit=10`);",
          'export function all() {\n  return bare();\n}',
          "const one = () => client.request('GET', `${PATH}/settings`);",
          "const single = () => client.request('GET', under(id));",
          "const put = () => client.request('PUT', PATH);",
          "// const old = () => client.request('GET', PATH);",
        ].join('\n'),
      ],
    ]);
    const found = bareReads(sources, paged);
    expect([...found].map(([file, names]) => [file, [...names]])).toEqual([
      ['src/core/x.ts', ['bare', 'filtered', 'all']],
    ]);
    expect([...definitions('export const A = 1;\n// const B = 2;\nfunction c() {}').keys()]).toEqual(['A', 'c']);
  });

  it('finds a page that uses such a read, itself or through a hook, and a list paged where it stands', () => {
    const sources = new Map([
      ['src/core/x.ts', "export const load = () => client.request('GET', '/v1/x');"],
      ['src/ui/useX.ts', "import { load } from '../core/x';"],
      ['src/ui/hook.tsx', "import { useX } from './useX';\n<Overview />"],
      ['src/ui/own.tsx', "import { load } from '../core/x';\n<Overview />"],
      ['src/ui/list.tsx', "import { load } from '../core/x';\n<Overview /><FullListPage />"],
      ['src/ui/lists/PlacePages.tsx', 'export function usePlacePages(items) {}'],
      ['src/ui/dialog.tsx', '// usePlacePages(x)\nconst pages = usePlacePages(items);'],
    ]);
    const paged = new Set(['/v1/x']);
    expect(places(sources, '', [], paged).map(line)).toEqual([
      'src/ui/dialog.tsx | in-place | usePlacePages | 1',
      'src/ui/hook.tsx | unlimited | src/core/x.ts | load | 1',
      'src/ui/own.tsx | unlimited | src/core/x.ts | load | 1',
    ]);
    const known = new Set(['src/core/x.ts | load', 'src/ui/dialog.tsx']);
    expect(places(sources, '', [], paged, known)).toEqual([]);
  });

  it('follows the imports of values', () => {
    const sources = new Map([
      ['src/core/a.ts', ''],
      ['src/core/b/index.ts', ''],
      ['src/ui/c.tsx', ''],
      ['src/core/d.ts', ''],
    ]);
    const text =
      "import { a } from '../core/a';\nimport {\n  b,\n} from '../core/b';\nimport C from './c';\n" +
      "import type { D } from '../core/d';\nimport x from 'react';\nimport { e } from './missing';\n";
    expect(imports('src/ui/x.tsx', text, sources)).toEqual(['src/core/a.ts', 'src/core/b/index.ts', 'src/ui/c.tsx']);
  });

  it('reads the bounds above ten of the list markup table', () => {
    const table = [
      'const ALLOWED = {',
      "  'src/ui/a.tsx': { count: 1, reason: 'at most 200 rows' },",
      "  'src/ui/b.tsx': {",
      '    count: 2,',
      "    reason: 'one, at ' +",
      "      'most 50 entries',",
      '  },',
      "  'src/ui/c.tsx': { count: 1, reason: 'at most 10 rows' },",
      "  'src/ui/d.tsx': { count: 1, reason: 'the pieces of one text, at most 99' },",
      "  'src/ui/e.tsx': { count: 1, reason: 'at most 1024 bytes' },",
      "  'src/ui/f.tsx': { count: 1, reason: 'the runs of a day (up to 50)' },",
      "  'src/ui/g.tsx': { count: 1, reason: 'up to 10 rows, up to 64 KiB each' },",
      '};',
    ].join('\n');
    expect([...markupBounds(table)]).toEqual([
      ['src/ui/a.tsx', 200],
      ['src/ui/b.tsx', 50],
      ['src/ui/f.tsx', 50],
    ]);
  });

  it('finds every kind of place, and none where the rule is kept', () => {
    const sources = new Map([
      ['src/core/api.ts', 'const PAGE = 50;\nget(`/v1/x?limit=${PAGE}`);'],
      ['src/ui/calm/FullListPage.tsx', '<WindowedList a={1} />'],
      [
        'src/ui/alias.tsx',
        "import { WindowedList as Rows, OverviewList as Few } from './lists';\n<FullListPage items={i} />",
      ],
      ['src/ui/kept.tsx', '<Overview total={1} /><ResponsiveTable limit={10} /><ResponsiveTable rows={r} />'],
      ['src/ui/list.tsx', '<WindowedList<Row> a={1} /><WindowedList />'],
      [
        'src/ui/open.tsx',
        "import { get } from '../core/api';\n<OverviewList /><ResponsiveTable limit={rows.length} />",
      ],
      [
        'src/ui/outer.tsx',
        '<OverviewList limit={5} /><OverviewList<Row> limit={all} /><ResponsiveTable limit={all} />',
      ],
      ['src/ui/own.tsx', '<Overview />{ask({ limit: 20 })}'],
      ['src/ui/page.tsx', "import { get } from '../core/api';\n<Overview /><FullListPage />"],
      ['src/ui/spread.tsx', '<ResponsiveTable {...table} /><OverviewList {...(own && { label })} />'],
      ['src/ui/press.tsx', 't(\'a.more\') t("a.more")'],
    ]);
    const table = "const A = {\n  'src/ui/made.tsx': { count: 1, reason: 'at most 30 rows' },\n};";
    expect(places(sources, table, ['a.more', 'b.more']).map(line)).toEqual([
      'src/core/i18n (b) | text | b.more | 1',
      'src/ui/alias.tsx | limit | OverviewList as Few | 1',
      'src/ui/alias.tsx | list | WindowedList as Rows | 1',
      'src/ui/list.tsx | list | WindowedList | 2',
      'src/ui/made.tsx | markup | list-markup.test.ts | 1',
      'src/ui/open.tsx | limit | rows.length | 1',
      'src/ui/open.tsx | request | src/core/api.ts | 1',
      'src/ui/outer.tsx | limit | all | 2',
      'src/ui/own.tsx | request | src/ui/own.tsx | 1',
      'src/ui/press.tsx | control | a.more | 2',
      'src/ui/spread.tsx | limit | ...table | 1',
    ]);
  });
});
