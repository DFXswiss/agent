// What a "more" control says: a button that brings further entries of a list ("50 more entries – show", "Load more",
// "Load all", "Older entries"). No page has one: a list on a page with other content shows at most ten entries and one
// link to its own page, and a list page brings further entries by itself while the reader scrolls. The definition is
// shared by the static guard over the texts of the client (`tests/scripts/ten-entries.test.ts`) and by the check of
// the shown pages (`calm.ts`). A link "Show all 137" is no such control, nor is a control that shows more of one text.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

const ENTRIES = '(?:entries|items|rows|messages|agents)';
const EINTRAEGE = '(?:einträge|zeilen|nachrichten|agenten)';
const MORE: Readonly<Record<'en' | 'de', RegExp>> = {
  en: new RegExp(
    [
      '^load (?:# )?(?:more|all)\\b',
      `^(?:load|show) (?:older|newer|earlier) ${ENTRIES}`,
      '^show (?:# )?more$',
      '^# (?:more|newer|older|earlier)\\b.* – show$',
      '^# more$',
      '^(?:older|newer|earlier|previous|next) (?:entries|items|rows|messages|#)$',
      '^search further$',
    ].join('|'),
    'i',
  ),
  de: new RegExp(
    [
      `^(?:mehr|alle|# weitere|weitere ${EINTRAEGE}) laden\\b`,
      '^(?:mehr|# weitere) (?:an)?zeigen$',
      `^(?:ältere|neuere|frühere) ${EINTRAEGE} (?:laden|(?:an)?zeigen)$`,
      '^# (?:weitere|neuere|ältere|frühere)\\b.* – anzeigen$',
      '^# weitere$',
      '^(?:ältere|neuere|frühere|vorherige|nächste) (?:einträge|zeilen|nachrichten|#)$',
      '^weiter suchen$',
    ].join('|'),
    'i',
  ),
};

/** A text without its values: the placeholders of a catalog and the numbers of a page both become `#`. */
export const plain = (text: string): string =>
  text
    .replace(/\{\w+\}|\d(?:[\d.,’'\u00a0\u202f]*\d)?/g, '#')
    .replace(/\s+/g, ' ')
    .trim();

/** Whether a text, of a catalog or of a page, is that of a "more" control in one of the two languages. */
export function saysMore(text: string): boolean {
  const said = plain(text);
  return MORE.en.test(said) || MORE.de.test(said);
}

/** Every text of the client by its key (`<area>.<key>`), in both languages. */
export function catalogTexts(webDir: string): ReadonlyMap<string, readonly string[]> {
  const found = new Map<string, string[]>();
  for (const part of ['catalog', 'lazy']) {
    const dir = join(webDir, 'src/core/i18n', part);
    for (const file of readdirSync(dir).sort()) {
      const area = /^(.+)\.(?:en|de)\.json$/.exec(file)?.[1];
      if (area === undefined) continue;
      const texts = JSON.parse(readFileSync(join(dir, file), 'utf8')) as Record<string, string>;
      for (const [key, text] of Object.entries(texts))
        found.set(`${area}.${key}`, [...(found.get(`${area}.${key}`) ?? []), text]);
    }
  }
  return found;
}

/** The keys whose text is that of a "more" control. */
export const moreKeys = (texts: ReadonlyMap<string, readonly string[]>): string[] =>
  [...texts].filter(([, said]) => said.some(saysMore)).map(([key]) => key);

/** One place that does not keep the rule of ten entries yet (`tests/scripts/ten-entries/open-<area>.json`). */
export interface OpenPlace {
  /** The source file, from `web/`. */
  readonly file: string;
  /** What is open there (`tests/scripts/ten-entries/scan.ts` says how each is found). */
  readonly kind: 'list' | 'limit' | 'request' | 'markup' | 'control' | 'text';
  /** The component, the expression, the module or the text key that is found. */
  readonly what: string;
  readonly count: number;
}

export const AREAS = ['a', 'b', 'c'] as const;

/** The open places of an area; each file only shrinks. */
export const openPlaces = (webDir: string, area: (typeof AREAS)[number]): OpenPlace[] =>
  JSON.parse(readFileSync(join(webDir, `tests/scripts/ten-entries/open-${area}.json`), 'utf8')) as OpenPlace[];

/** The long lists in dialogs that are open places, by their test ID with the file that is open for them. */
export const DIALOG_LISTS: Readonly<Record<string, string>> = {
  'whiteboard.history.list': 'src/ui/whiteboard/History.tsx',
};

/** The test IDs of `DIALOG_LISTS` whose list `places` still names: a dialog may show more than ten entries of these. */
export function openDialogLists(places: readonly OpenPlace[]): ReadonlySet<string> {
  const files = new Set(places.filter((place) => place.kind === 'list').map((place) => place.file));
  return new Set(Object.keys(DIALOG_LISTS).filter((id) => files.has(DIALOG_LISTS[id]!)));
}

/** The texts of the "more" controls that are still open, without their values: a page may show these and no other. */
export function openTexts(webDir: string): ReadonlySet<string> {
  const texts = catalogTexts(webDir);
  return new Set(
    AREAS.flatMap((area) => openPlaces(webDir, area))
      .filter((place) => place.kind === 'control' || place.kind === 'text')
      .flatMap((place) => texts.get(place.what) ?? [])
      .map(plain),
  );
}
