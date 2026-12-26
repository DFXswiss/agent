// U-WEB-ten-entries (the owner's rule of 2026-12-26): a list on a page that shows anything else as well has at most ten
// entries and loads no more than these; one link with the hub's total leads to the page of the list; no control brings
// further entries. This source test finds every place of `web/src` that does not keep the rule (`ten-entries/scan.ts`
// says how). The places not converted yet stand in `ten-entries/open-<area>.json`, one file per area (a: pull requests,
// repositories, GitHub, release, start page; b: tasks, boards, milestones, monitors, messages, whiteboards,
// notifications, support, prepared starts; c: administration, account, subscriptions, costs, monitoring, platform).
// Each file only shrinks: a place that is gone must leave its file, and a new place fails here. The places of kind
// `asked` (what a view asks the hub for) are found by the volume suite (`e2e/volume/calm.ts`), not by this test.
import { readdirSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  AREAS,
  catalogTexts,
  EVERY_VIEW,
  moreKeys,
  NO_CONTROL,
  openAsked,
  type OpenPlace,
  openPlaces,
  openTexts,
  plain,
  saysMore,
} from '../../e2e/volume/more-controls.ts';
import { readSource, WEB_DIR } from '../helpers';
import {
  aliases,
  asksFor,
  attribute,
  constants,
  imports,
  LIST_PAGES,
  markupBounds,
  mayLimit,
  parts,
  places,
  silentReads,
  tags,
} from './ten-entries/scan.ts';

const files = (dir: string): string[] =>
  readdirSync(join(WEB_DIR, dir), { withFileTypes: true }).flatMap((entry) => {
    const path = `${dir}/${entry.name}`;
    if (entry.isDirectory()) return files(path);
    return /\.tsx?$/.test(path) ? [path] : [];
  });

const line = ({ file, kind, what, count }: OpenPlace): string => `${file} | ${kind} | ${what} | ${count}`;

describe('the rule of ten entries', () => {
  const sources = new Map(files('src').map((path) => [path, readSource(path)]));

  it('is kept everywhere but at the open places of the three areas', () => {
    const found = places(sources, readSource('tests/scripts/list-markup.test.ts'), moreKeys(catalogTexts(WEB_DIR)));
    const open = AREAS.flatMap((area) => openPlaces(WEB_DIR, area)).filter(({ kind }) => kind !== 'asked');
    expect(found.map(line).sort()).toEqual(open.map(line).sort());
  });

  it('has each file in one area only', () => {
    const owner = new Map<string, string>();
    for (const area of AREAS)
      for (const { file } of openPlaces(WEB_DIR, area)) {
        expect(owner.get(file) ?? area, file).toBe(area);
        owner.set(file, area);
      }
  });

  it('names only views the volume suite opens where a view still asks for more than ten entries', () => {
    const views = files('e2e/volume')
      .filter((path) => path.endsWith('.spec.ts'))
      .flatMap((path) => readSource(path).match(/route:\/[^'"`\s]*/g) ?? []);
    for (const area of AREAS)
      for (const { kind, file, count } of openPlaces(WEB_DIR, area))
        if (kind === 'asked') {
          expect([EVERY_VIEW, ...views]).toContain(file);
          expect(count).toBeGreaterThan(10);
        }
  });

  it('holds for a preview that names no limit: both show ten then', () => {
    expect(readSource('src/ui/calm/Overview.tsx')).toMatch(/\{ items, [^}]*\blimit = OVERVIEW_LIMIT\b/);
    expect(readSource('src/ui/calm/ResponsiveTable.tsx')).toMatch(/\blimit = OVERVIEW_LIMIT\b/);
    expect(constants(sources.values()).get('OVERVIEW_LIMIT')).toBe(10);
  });

  it('is told by every list that reads further pages whether the last read failed', () => {
    expect(silentReads(sources)).toEqual([]);
  });

  it('names list pages that exist and show a windowed list', () => {
    for (const path of Object.keys(LIST_PAGES)) expect(tags(sources.get(path)!, 'WindowedList'), path).not.toEqual([]);
  });

  it('lets a page show the texts of the open controls and no other', () => {
    const texts = openTexts(WEB_DIR);
    for (const text of texts) expect(text).toBe(plain(text));
    expect(texts.has('Save')).toBe(false);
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
    expect(catalogTexts(WEB_DIR).get('calm.overview.show-all.unknown')).toEqual(['Alle anzeigen', 'Show all']);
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
      ['src/ui/c.tsx', '<FullListSection {...(p && { onLoadMore: f, failed: g })} />'],
    ]);
    expect(silentReads(sources)).toEqual(['src/ui/b.tsx | FullListPage', 'src/ui/b.tsx | WindowedList']);
  });

  it('knows what a view may still ask for, its own places and those of every view', () => {
    const place = (file: string, what: string, count: number): OpenPlace => ({ file, kind: 'asked', what, count });
    const open = [place('route:/a', '/v1/x', 50), place(EVERY_VIEW, '/v1/x', 20), place('route:/b', '/v1/y', 30)];
    expect([...openAsked(open, 'route:/a')]).toEqual([['/v1/x', 50]]);
    expect([...openAsked(open, 'route:/c')]).toEqual([['/v1/x', 20]]);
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
        "import { WindowedList as Rows, OverviewList as Few } from './lists';\n<FullListSection onLoadMore={f} />",
      ],
      [
        'src/ui/hand.tsx',
        '<Tasks byHand /><Tasks a={1} /><Rows {...(few ? {} : { byHand: true })} /><Rows byHand={byHand} />',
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
      ['src/ui/press.tsx', '<WindowMoves /> t(\'a.more\') t("a.more")'],
    ]);
    const table = "const A = {\n  'src/ui/made.tsx': { count: 1, reason: 'at most 30 rows' },\n};";
    expect(places(sources, table, ['a.more', 'b.more']).map(line)).toEqual([
      'src/core/i18n (b) | text | b.more | 1',
      'src/ui/alias.tsx | limit | OverviewList as Few | 1',
      'src/ui/alias.tsx | list | FullListSection | 1',
      'src/ui/alias.tsx | list | WindowedList as Rows | 1',
      'src/ui/hand.tsx | form | Rows | 2',
      'src/ui/hand.tsx | form | Tasks | 1',
      'src/ui/list.tsx | list | WindowedList | 2',
      'src/ui/made.tsx | markup | list-markup.test.ts | 1',
      'src/ui/open.tsx | limit | rows.length | 1',
      'src/ui/open.tsx | request | src/core/api.ts | 1',
      'src/ui/outer.tsx | limit | all | 2',
      'src/ui/own.tsx | request | src/ui/own.tsx | 1',
      'src/ui/press.tsx | control | a.more | 2',
      'src/ui/press.tsx | control | WindowMoves | 1',
      'src/ui/spread.tsx | limit | ...table | 1',
    ]);
  });
});
