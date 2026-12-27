// U-WEB-explanations (REVIEW.md "Calm pages"): a text that explains how a page, a figure, a filter or a control works
// stands behind the i symbol (`src/ui/calm/Info.tsx`), never visibly on a page. The guard knows every text of the
// catalogs in German and in English and every place of `src/` that shows one (`explanations/scan.ts`). A text that may
// explain something and is visible anywhere needs an entry in the data file of its area
// (`explanations/<area>.json`) that names why it is visible (`KINDS` in `explanations/judge.ts`); `open` stands for an
// explanation that still has to go. Each file states the exact number of these, so a change of it stands in the diff.
// The guard does not know the number before: that it never rises is for the review to refuse.
//
// To empty a file: move the text into `<Info>` or delete it, then remove its entry and lower `open`. An entry whose
// text is gone, is short or is only behind the symbol fails, so a file never names more than the client shows.
//
// The error catalog (`errors.<locale>.json`) is not listed: each of its entries is an error and what to do about it.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { describe, expect, it } from 'vitest';
import { LOCALES } from '../../src/core/i18n';
import { WEB_DIR } from '../helpers';
import { type Area, KINDS, problems } from './explanations/judge';
import { hiddenKeys, literalTexts, mayExplain, type Source } from './explanations/scan';

const SRC = join(WEB_DIR, 'src');
const DATA = join(WEB_DIR, 'tests/core/explanations');

const readJson = <T>(path: string): T => JSON.parse(readFileSync(path, 'utf8')) as T;

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = join(dir, name);
    return statSync(full).isDirectory() ? files(full) : [full];
  });
}

const sources: readonly Source[] = files(SRC)
  .filter((path) => /\.tsx?$/.test(path))
  .map((path) => ({ path: relative(SRC, path), text: readFileSync(path, 'utf8') }));

/** Every text of the area catalogs by its key, in each language. */
const texts = new Map<string, string[]>();
const catalogs = new Set<string>();
for (const path of ['catalog', 'lazy'].flatMap((dir) => files(join(SRC, 'core/i18n', dir)))) {
  const [, catalog, locale] = /([^/]+)\.([a-z]+)\.json$/.exec(path) ?? [];
  if (catalog === undefined || !LOCALES.some((known) => known === locale)) continue;
  catalogs.add(catalog);
  for (const [key, text] of Object.entries(readJson<Record<string, string>>(path))) {
    texts.set(`${catalog}.${key}`, [...(texts.get(`${catalog}.${key}`) ?? []), text]);
  }
}

const areas = Object.fromEntries(
  readdirSync(DATA)
    .filter((name) => name.endsWith('.json'))
    .map((name) => [name.slice(0, -'.json'.length), readJson<Area>(join(DATA, name))]),
);

const hidden = hiddenKeys(sources, texts.keys());
const visible = new Set([...texts].filter(([key, each]) => mayExplain(each) && !hidden.has(key)).map(([key]) => key));

describe('the web client', () => {
  it('shows no explanation that is not named in the file of its area', () => {
    expect(problems(areas, [...catalogs], visible)).toEqual([]);
  });

  it('shows no sentence that is in no catalog', () => {
    expect([...literalTexts(sources.filter(({ path }) => path.startsWith('ui/')))]).toEqual([]);
  });

  it('is read at all: the texts, their two languages and the symbol are found', () => {
    expect(texts.size).toBeGreaterThan(1000);
    expect([...texts.values()].every((each) => each.length === LOCALES.length)).toBe(true);
    expect(hidden.has('repos.open.intro')).toBe(true);
  });
});

describe('mayExplain', () => {
  it.each([
    ['a sentence of six words', ['Shows the age of every request.'], true],
    ['ten words without a sentence', ['one two three four five six seven eight nine ten'], true],
    ['a long text in one language only', ['Kurz', 'This one is long enough to explain.'], true],
    ['a short sentence', ['No entry matches.'], false],
    ['nine words without a sentence', ['one two three four five six seven eight nine'], false],
    ['an abbreviation, which ends no sentence', ['Ein Name, z. B. für die Gruppe'], false],
    ['figures and signs, which are no words', ['{a} · 1 2 3 4 5 6 7 8 9 10.'], false],
  ])('judges %s', (_, each, expected) => {
    expect(mayExplain(each)).toBe(expected);
  });
});

describe('hiddenKeys', () => {
  const KEYS = ['a.one', 'a.two', 'a.kind.x', 'a.kind.y', 'b.one'];
  /** The hidden keys of a client of these files. */
  const hiddenOf = (...each: string[]) =>
    [
      ...hiddenKeys(
        each.map((text, index) => ({ path: `ui/${index}.tsx`, text })),
        KEYS,
      ),
    ].sort();

  it.each([
    ['inside Info', `const A = () => <Info topic="x">{t('a.one')}</Info>;`],
    ['inside Explain', `const A = () => <Explain label="x"><p>{t('a.one')}</p></Explain>;`],
    ['under another name of the import', `import { Info as I } from './Info'; const A = () => <I>{t('a.one')}</I>;`],
    ['in a slot', `const A = () => <Card title="x" info={<Info topic="x">{t('a.one')}</Info>} />;`],
    [
      'in a prop shown only there',
      `function Hint({ text }) { return <Info topic="x">{text}</Info>; } const A = () => <Hint text={t('a.one')} />;`,
    ],
    [
      'in the children of a component that shows them only there',
      `function Hint({ children }) { return <Info topic="x">{children}</Info>; } const A = () => <Hint>{t('a.one')}</Hint>;`,
    ],
    [
      'through two components',
      `function In({ text: said }) { return <Info topic="x">{said}</Info>; }
       function Out({ text }) { return text !== undefined && <In text={text} />; }
       const A = () => <Out text={t('a.one')} />;`,
    ],
    [
      'in a prop of a component with an overload',
      `function Hint(props: One): Node; function Hint({ text }) { return <Info topic="x">{text}</Info>; }
       const A = () => <Hint text={t('a.one')} />;`,
    ],
    ['in a component used only there', `function Why() { return t('a.one'); } const A = () => <Info><Why /></Info>;`],
    ['in a constant used only there', `const WHY = 'a.one'; const A = () => <Info>{t(WHY)}</Info>;`],
    [
      'in the default value of a prop of a component used only there',
      `const WHY = 'a.one'; function Hint({ text = WHY }) { return t(text); } const A = () => <Info><Hint /></Info>;`,
    ],
  ])('finds a text behind the symbol %s', (_, text) => {
    expect(hiddenOf(text)).toEqual(['a.one']);
  });

  it.each([
    ['on the page', `const A = () => <p>{t('a.one')}</p>;`],
    ['as the topic, which is a name and no explanation', `const A = () => <Info topic={t('a.one')}>x</Info>;`],
    ['behind the symbol and on the page', `const A = () => <><Info>{t('a.one')}</Info><p>{t('a.one')}</p></>;`],
    [
      'in a prop shown in both places',
      `function Hint({ text }) { return <><Info>{text}</Info>{text}</>; } const A = () => <Hint text={t('a.one')} />;`,
    ],
    [
      'in a component whose props are handed on whole',
      `function Hint(props) { return <Info {...props} />; } const A = () => <Hint text={t('a.one')} />;`,
    ],
    [
      'in a component that hands on the rest of its props',
      `function Hint({ x, ...rest }) { return <Info>{x}</Info>; } const A = () => <Hint x={t('a.one')} />;`,
    ],
    [
      'in a component used in both places',
      `function Why() { return t('a.one'); } const A = () => <><Info><Why /></Info><Why /></>;`,
    ],
    ['in a constant used in both places', `const WHY = 'a.one'; const A = () => <><Info>{t(WHY)}</Info>{t(WHY)}</>;`],
    [
      'in a constant that is also the default value of a prop',
      `const WHY = 'a.one'; function Hint({ text = WHY }) { return <p>{t(text)}</p>; }
       const A = () => <><Info>{t(WHY)}</Info><Hint /></>;`,
    ],
    [
      'in a constant that is also the default value of a parameter',
      `const WHY = 'a.one'; const said = (key = WHY) => t(key); const A = () => <><Info>{t(WHY)}</Info>{said()}</>;`,
    ],
    [
      'in a prop that is also the default value of another prop',
      `function Hint({ text, said = text }) { return <><Info>{text}</Info><p>{said}</p></>; }
       const A = () => <Hint text={t('a.one')} />;`,
    ],
    [
      'in a field "key" of a row',
      `const ROWS = [{ key: 'a.one' }]; const A = () => <><Info>{t('a.one')}</Info>{ROWS.map((row) => t(row.key))}</>;`,
    ],
    [
      'in a field "id" of a row',
      `const ROWS = [{ id: 'a.one' }]; const A = () => <><Info>{t('a.one')}</Info>{ROWS.map((row) => t(row.id))}</>;`,
    ],
    ['nowhere in the client', `const A = () => null;`],
  ])('takes a text for visible that stands %s', (_, text) => {
    expect(hiddenOf(text)).toEqual([]);
  });

  it('judges a text by every file, and two components of one name together', () => {
    const inside = `const A = () => <Info>{t('a.one')}</Info>;`;
    expect(hiddenOf(inside, `const B = () => <Info>{t('a.one')}</Info>;`)).toEqual(['a.one']);
    expect(hiddenOf(inside, `const B = () => <p>{t('a.one')}</p>;`)).toEqual([]);
    const shown = (as: string) => `function Hint({ text }) { return <${as}>{text}</${as}>; }`;
    const used = `const A = () => <Hint text={t('a.one')} />;`;
    expect(hiddenOf(shown('Info'), shown('Info'), used)).toEqual(['a.one']);
    expect(hiddenOf(shown('Info'), shown('p'), used)).toEqual([]);
  });

  it('keeps the constants of two files apart', () => {
    const inside = `const WHY = 'a.one'; const A = () => <Info>{t(WHY)}</Info>;`;
    expect(hiddenOf(inside, `const WHY = 'a.two'; const B = () => <p>{t(WHY)}</p>;`)).toEqual(['a.one']);
  });

  it('follows a constant and a function into the files that import them', () => {
    const WHY = `export const WHY = 'a.one';`;
    const why = `export function why() { return t('a.one'); }`;
    const inside = (name: string) => `import { ${name} as said } from './0'; const A = () => <Info>{t(said)}</Info>;`;
    const outside = (name: string) => `import { ${name} } from './0'; const B = () => <p>{t(${name})}</p>;`;
    expect(hiddenOf(WHY, inside('WHY'))).toEqual(['a.one']);
    expect(hiddenOf(WHY, inside('WHY'), outside('WHY'))).toEqual([]);
    expect(hiddenOf(why, inside('why'))).toEqual(['a.one']);
    expect(hiddenOf(why, inside('why'), outside('why'))).toEqual([]);
    const later = `const KEY = 'a.one'; export { KEY as WHY };`;
    expect(hiddenOf(later, inside('WHY'))).toEqual(['a.one']);
    expect(hiddenOf(later, inside('WHY'), outside('WHY'))).toEqual([]);
  });

  it('follows a constant and a function into the files that import the whole file', () => {
    const WHY = `export const WHY = 'a.one';`;
    const why = `export function why() { return t('a.one'); }`;
    const inside = (name: string) => `import * as said from './0'; const A = () => <Info>{t(said.${name})}</Info>;`;
    const outside = (name: string) => `import * as all from './0'; const B = () => <p>{t(all.${name})}</p>;`;
    for (const [file, name] of [
      [WHY, 'WHY'],
      [why, 'why'],
    ] as const) {
      expect(hiddenOf(file, inside(name))).toEqual(['a.one']);
      expect(hiddenOf(file, inside(name), outside(name))).toEqual([]);
    }
  });

  it('follows a key that is put together', () => {
    expect(hiddenOf('const A = () => <Info>{t(`a.kind.${x}`)}</Info>;')).toEqual(['a.kind.x', 'a.kind.y']);
    expect(hiddenOf(`const A = () => <Info>{t('a.kind.' + x)}</Info>;`)).toEqual(['a.kind.x', 'a.kind.y']);
    expect(hiddenOf('const A = () => <><Info>{t(`a.kind.${x}`)}</Info>{t(`a.${y}`)}</>;')).toEqual([]);
  });

  it('takes a key that is written out for named by a form only with one part in the gap', () => {
    const written = `const A = () => <Info>{t('a.kind.x')}</Info>;`;
    expect(hiddenOf(written, 'const B = () => <p>{t(`a.${y}`)}</p>;')).toEqual(['a.kind.x']);
    expect(hiddenOf(written, 'const B = () => <p>{t(`a.kind.${y}`)}</p>;')).toEqual([]);
  });

  it('leaves out what is no text: a test id, the attributes key and id, a form without a word', () => {
    const inside = `const A = () => <Info testId="a.one">{t('a.one')}</Info>;`;
    expect(hiddenOf(inside, `const B = () => <p key="a.one" id="a.one" data-testid="a.one" />;`)).toEqual(['a.one']);
    expect(hiddenOf(inside, `const testId = 'a.one'; const C = { testId: 'a.one' };`)).toEqual(['a.one']);
    expect(hiddenOf(inside, 'const D = () => <p>{t(`${x}.${y}`)}</p>;')).toEqual(['a.one']);
  });
});

describe('literalTexts', () => {
  const of = (text: string) => literalTexts([{ path: 'ui/a.tsx', text }]).get('ui/a.tsx') ?? [];
  const SAID = 'This page shows the age of every request.';

  it.each([
    ['written into the markup', `const A = () => <p>${SAID}</p>;`],
    ['in an attribute', `const A = () => <p title="${SAID}" />;`],
    ['in a constant', `const WHY = '${SAID}';`],
  ])('finds a sentence %s', (_, text) => {
    expect(of(text)).toEqual([SAID]);
  });

  it('finds a sentence that is put together', () => {
    expect(of('const why = `This page shows the ${x} of every request.`;')).toEqual([
      'This page shows the … of every request.',
    ]);
  });

  it.each([
    ['an error for the console', `throw new Error('${SAID}');`],
    ['a line of the console', `console.warn('${SAID}');`],
    ['a list of classes', `const A = () => <p className="a b c d e f g h i j k" />;`],
    ['a short text', `const A = () => <p>No entry.</p>;`],
    ['a comment', `// ${SAID}`],
  ])('leaves out %s', (_, text) => {
    expect(of(text)).toEqual([]);
  });
});

describe('problems', () => {
  const area = (over: Partial<Area> = {}): Area => ({ catalogs: ['a'], open: 0, texts: {}, ...over });
  const of = (each: Record<string, Area>, visibleKeys: string[] = [], known: string[] = ['a']) =>
    problems(each, known, new Set(visibleKeys));

  it('accepts files that name every visible text once, with each kind of the set', () => {
    const named = Object.fromEntries(KINDS.map((kind) => [`a.${kind}`, kind]));
    expect(of({ x: area({ open: 1, texts: named }) }, Object.keys(named))).toEqual([]);
  });

  it('names a visible text without an entry', () => {
    expect(of({ x: area(), y: area({ catalogs: ['b'] }) }, ['a.new'], ['a', 'b'])).toEqual([
      'x.json: a.new is visible: an explanation stands behind the i symbol (C15 of docs/platform/spec/06-web.md ' +
        'section 12.3c), move it into <Info>; for any other text name its kind (KINDS in ' +
        'web/tests/core/explanations/judge.ts)',
    ]);
  });

  it('names an entry whose text is gone, short or behind the symbol', () => {
    expect(of({ x: area({ texts: { 'a.old': 'state' } }) })).toEqual([
      'x.json: a.old is gone, short or behind the symbol, remove its entry',
    ]);
  });

  it('names an entry in the file of another area', () => {
    expect(of({ x: area({ texts: { 'b.one': 'state' } }), y: area({ catalogs: ['b'] }) }, [], ['a', 'b'])).toEqual([
      'x.json: b.one is of a catalog of another file',
    ]);
  });

  it('names an unknown kind', () => {
    expect(of({ x: area({ texts: { 'a.one': 'nice' } }) }, ['a.one'])).toEqual([
      'x.json: a.one has the unknown kind "nice"',
    ]);
  });

  it('keeps the number of open texts exact, so a change of it stands in the file', () => {
    const open = (count: number) => area({ open: count, texts: { 'a.one': 'open', 'a.two': 'open' } });
    expect(of({ x: open(2) }, ['a.one', 'a.two'])).toEqual([]);
    expect(of({ x: open(1) }, ['a.one', 'a.two'])).toEqual([
      'x.json: 2 texts are open, not 1: move one, never raise "open"',
    ]);
    expect(of({ x: open(3) }, ['a.one', 'a.two'])).toEqual(['x.json: only 2 texts are open, lower "open" from 3 to 2']);
  });

  it('names a catalog of no file, of two files and one that is gone', () => {
    expect(of({ x: area() }, [], ['a', 'b'])).toEqual(['catalog b: no file names it, add it to the file of its area']);
    expect(of({ x: area(), y: area() })).toEqual(['catalog a: named by x.json and y.json, keep one']);
    expect(of({ x: area({ catalogs: ['a', 'c'] }) })).toEqual(['x.json: there is no catalog c, remove it']);
  });
});
