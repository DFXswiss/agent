// U-WEB-ten-entries (the owner's rule of 2026-12-26): a list on a page that shows anything else as well has at most ten
// entries and loads no more than these; one link with the hub's total leads to the page of the list; no control brings
// further entries. This source test finds every place of `web/src` that does not keep the rule (`ten-entries/scan.ts`
// says how). The places not converted yet stand in `ten-entries/open-<area>.json`, one file per area (a: pull requests,
// repositories, GitHub, release, start page; b: tasks, boards, milestones, monitors, messages, whiteboards,
// notifications, support, prepared starts; c: administration, account, subscriptions, costs, monitoring, platform).
// Each file only shrinks: a place that is gone must leave its file, and a new place fails here.
import { readdirSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  AREAS,
  catalogTexts,
  moreKeys,
  type OpenPlace,
  openPlaces,
  openTexts,
  plain,
  saysMore,
} from '../../e2e/volume/more-controls.ts';
import { readSource, WEB_DIR } from '../helpers';
import { asksFor, attribute, constants, imports, LIST_PAGES, markupBounds, places, tags } from './ten-entries/scan.ts';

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
    const open = AREAS.flatMap((area) => openPlaces(WEB_DIR, area));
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
  ])('%s', (text) => expect(saysMore(text)).toBe(true));

  it.each(['Show all 137', 'Alle 137 anzeigen', 'More filters', 'Mehr Filter', 'Show text', 'Next', '', 'Loading …'])(
    'is not said by "%s"',
    (text) => expect(saysMore(text)).toBe(false),
  );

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
      "  'src/ui/e.tsx': { count: 1, reason: 'at most 64 KiB' },",
      '};',
    ].join('\n');
    expect([...markupBounds(table)]).toEqual([
      ['src/ui/a.tsx', 200],
      ['src/ui/b.tsx', 50],
    ]);
  });

  it('finds every kind of place, and none where the rule is kept', () => {
    const sources = new Map([
      ['src/core/api.ts', 'const PAGE = 50;\nget(`/v1/x?limit=${PAGE}`);'],
      ['src/ui/calm/FullListPage.tsx', '<WindowedList a={1} />'],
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
      ['src/ui/press.tsx', '<WindowMoves /> t(\'a.more\') t("a.more")'],
    ]);
    const table = "const A = {\n  'src/ui/hand.tsx': { count: 1, reason: 'at most 30 rows' },\n};";
    expect(places(sources, table, ['a.more', 'b.more']).map(line)).toEqual([
      'src/core/i18n (b) | text | b.more | 1',
      'src/ui/hand.tsx | markup | list-markup.test.ts | 1',
      'src/ui/list.tsx | list | WindowedList | 2',
      'src/ui/open.tsx | limit | rows.length | 1',
      'src/ui/open.tsx | request | src/core/api.ts | 1',
      'src/ui/outer.tsx | limit | all | 2',
      'src/ui/own.tsx | request | src/ui/own.tsx | 1',
      'src/ui/press.tsx | control | a.more | 2',
      'src/ui/press.tsx | control | WindowMoves | 1',
    ]);
  });
});
