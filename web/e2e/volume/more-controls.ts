// What a "more" control says: a button that brings further entries of a list ("50 more entries – show", "Load more",
// "Load all", "Older entries"). No page has one: a list on a page with other content shows at most ten entries and one
// link to its own page, and a list page brings further entries by itself while the reader scrolls. The definition is
// shared by the static guard over the texts of the client (`tests/scripts/ten-entries.test.ts`) and by the check of
// the shown pages (`calm.ts`). A link "Show all 137" is no such control, nor is a control that shows more of one text.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

// A text says whether a control brings further entries of a list, as far as words can. It does when
// - a verb brings more of something ("Show more entries", "Weitere Agenten laden", "Show the rest"): any noun counts,
//   so a new control needs no new pattern;
// - it counts what is not shown ("+12 more", "{count} more tasks", "{count} weitere Personen");
// - it is a list's entries without a verb ("Older entries", "Next page"), or the bare word "More".
// It does not when
// - it shows all of a list ("Show all 137"): it leads to the list and brings nothing here;
// - it is more of one thing, a text, its details or its settings ("Show more details", "Read more", `NO_LIST`);
// - it is another one of something instead of further ones: "other", "next" and "previous" count only with an article,
//   a number or a list's own noun ("Show the other people", but not "Show other workgroup", "Next step");
// - it is a heading or a name without a verb ("Earlier agents", "More filters"), or a sentence: a control says one
//   thing, so a German text, whose verb stands last, is read up to a colon or a full stop.
// What words cannot tell, and this check therefore gets wrong: a control without a word (an icon, "…", "▾") or with a
// verb of its own ("Expand", "Unfold"); a noun that `NO_LIST` does not know as one thing ("Show more context") counts
// as a list, and entries that are called by one of its words ("Show more texts") do not. A wrong finding is settled by
// the wording, by `NO_LIST` or, where the use is another one, by `NO_CONTROL`; what only a page shows is left to the
// count of its rows (`calm.ts`).
const VERB = '(?:load|show|see|view|display|fetch|get)';
const FURTHER = '(?:more|older|newer|earlier|later|further|additional|remaining)';
const OTHER = '(?:other|next|previous)';
const NOUNS = '(?:entries|items|rows|results|records|messages|pages?|#)';
const NO_LIST = '(?!.*\\b(?:texts?|characters|details?|information|settings)\\b)';
const WEITERE = '(?:mehr|(?:weiter|zusätzlich|älter|neuer|früher|später|restlich|übrig)e[nrs]?)';
const ANDERE = '(?:nächst|vorherig|vorig|ander)e[nrs]?';
const LADEN = '(?:(?:nach)?laden|(?:an)?zeigen|ansehen|einblenden|abrufen)';
const NOMEN = '(?:einträge|zeilen|ergebnisse|treffer|nachrichten|seiten?|#)';
const KEINE_LISTE = '(?!.*(?:texte?|zeichen|details?|angaben|informationen|einstellungen)(?![a-zäöüß]))';
const MORE: Readonly<Record<'en' | 'de', RegExp>> = {
  en: new RegExp(
    [
      `^${NO_LIST}${VERB} (?:the )?(?:# )?${FURTHER}\\b`,
      `^${NO_LIST}${VERB} (?:(?:the|#) ${OTHER}\\b|${OTHER} ${NOUNS})`,
      `^read (?:the )?(?:# )?(?:${FURTHER}|${OTHER}) ${NOUNS}`,
      `^${VERB} the rest\\b`,
      '^load (?:# )?(?:all|everything)\\b',
      `^${NO_LIST}\\+? ?# ${FURTHER}(?: [a-z-]+){0,2}(?: – show)?$`,
      `^(?:${FURTHER}|${OTHER}) ${NOUNS}$`,
      '^more(?: ?…)?$',
      '^(?:search further|(?:continue|keep) searching)$',
    ].join('|'),
    'i',
  ),
  de: new RegExp(
    [
      `^${KEINE_LISTE}(?:die |# )?${WEITERE} (?:[^:.]* )?${LADEN}\\b`,
      `^${KEINE_LISTE}(?:(?:die|#) ${ANDERE} (?:[^:.]* )?|${ANDERE} ${NOMEN} )${LADEN}\\b`,
      `^(?:den )?rest ${LADEN}\\b`,
      '^alles? (?:nach)?laden\\b',
      `^${KEINE_LISTE}\\+? ?# ${WEITERE}(?: [a-zäöüß-]+){0,2}(?: – anzeigen)?$`,
      `^(?:${WEITERE}|${ANDERE}) ${NOMEN}$`,
      '^mehr(?: ?…)?$',
      '^weiter ?suchen$',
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

/** The texts that say the words of a "more" control and bring no entries of a list: what each is instead, by its key.
 *  Only a text whose use is that; a control for further entries never stands here. */
export const NO_CONTROL: Readonly<Record<string, string>> = {
  'merge.tree.kind.more': 'the name of a group of conditions in the tree of a merge',
  'monitoring.hours.rest': 'the last part of a chart: the people it adds up',
  'shell.more': 'opens the fixed links of the navigation that have no place in the bar of a phone',
  'shell.more.title': 'the heading of these links',
  'subscriptions.hours.rest.category': 'the last part of a chart: the accounts it adds up',
  'subscriptions.hours.rest.person': 'the last part of a chart: the people it adds up',
  'task.head.pulls.more': 'the link to the tab that shows every pull request of the task',
};

/** The keys whose text is that of a "more" control. */
export const moreKeys = (texts: ReadonlyMap<string, readonly string[]>): string[] =>
  [...texts].filter(([key, said]) => !(key in NO_CONTROL) && said.some(saysMore)).map(([key]) => key);
