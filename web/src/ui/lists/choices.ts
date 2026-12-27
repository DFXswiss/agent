// What every searched choice of the web client shares (`Picker`, `CheckPicker`, `PickerSelect` and the choosers with rows
// of their own): how a search ranks its matches, and how choices of one name are told apart. A choice shows a bounded
// number of matches, so their order decides what can be chosen at all: a name that is the text searched for comes
// before the names that only hold it ("Team 1" before "Team 10" to "Team 19"), and choices of the same name carry a
// number that is shown and searched ("Team 1 – no. 2").
import '../../core/i18n/lazy/lists';
import { useMemo } from 'react';
import { formatNumber } from '../../core/i18n';
import { useI18n } from '../i18n';

const ENDS_IN_WORD = /[\p{L}\p{M}\p{N}]$/u;
const STARTS_IN_WORD = /^[\p{L}\p{M}\p{N}]/u;

/** How well `text` matches `needle`, both folded: 0 the whole text, 1 whole words of it, 2 the start of a word,
 *  3 anywhere else, null for no match. */
function rankOf(text: string, needle: string): number | null {
  if (text === needle) return 0;
  let best: number | null = null;
  for (let at = text.indexOf(needle); at >= 0; at = text.indexOf(needle, at + 1)) {
    const starts = !ENDS_IN_WORD.test(text.slice(0, at));
    const ends = !STARTS_IN_WORD.test(text.slice(at + needle.length));
    const rank = starts ? (ends ? 1 : 2) : 3;
    if (best === null || rank < best) best = rank;
  }
  return best;
}

/** The items one of whose texts holds `query`, the best match first (`rankOf`) and in their own order within a rank;
 *  all of them in their own order for an empty one. */
export function matching<T>(
  items: readonly T[],
  texts: (item: T) => readonly string[],
  query: string,
  locale: string,
): readonly T[] {
  const needle = query.trim().toLocaleLowerCase(locale);
  if (needle === '') return items;
  const ranks: T[][] = [[], [], [], []];
  for (const item of items) {
    const found = texts(item)
      .map((text) => rankOf(text.toLocaleLowerCase(locale), needle))
      .filter((rank) => rank !== null);
    if (found.length > 0) ranks[Math.min(...found)]!.push(item);
  }
  return ranks.flat();
}

/** The number of each item that shares its text with another one, by its key: counted from 1 in the order of the keys,
 *  so it does not depend on the order the items come in. */
function numbersOf<T>(
  items: readonly T[],
  getKey: (item: T) => string,
  text: (item: T) => string,
  locale: string,
): ReadonlyMap<string, number> {
  const same = new Map<string, string[]>();
  for (const item of items) {
    const name = text(item).trim().toLocaleLowerCase(locale);
    const keys = same.get(name);
    if (keys === undefined) same.set(name, [getKey(item)]);
    else keys.push(getKey(item));
  }
  const numbers = new Map<string, number>();
  for (const keys of same.values()) {
    if (keys.length > 1) keys.sort().forEach((key, index) => numbers.set(key, index + 1));
  }
  return numbers;
}

export interface Choices<T> {
  /** "no. 2" of an item that shares its text with another one, null for every other item. */
  readonly mark: (item: T) => string | null;
  /** `name` of the item, with its number where it has one: "Team 1 – no. 2". */
  readonly named: (item: T, name: string) => string;
  /** The items that match `query` by their text, with or without their number (`matching`). */
  readonly find: (query: string) => readonly T[];
}

/** The search over `items` and the numbers of those of one text, in the language of the page (module comment). */
export function useChoices<T>(items: readonly T[], getKey: (item: T) => string, text: (item: T) => string): Choices<T> {
  const { t, locale } = useI18n();
  return useMemo(() => {
    const numbers = numbersOf(items, getKey, text, locale);
    const mark = (item: T): string | null => {
      const number = numbers.get(getKey(item));
      return number === undefined ? null : t('lists.picker.number', { number: formatNumber(number, locale) });
    };
    const named = (item: T, name: string): string => {
      const number = mark(item);
      return number === null ? name : `${name} – ${number}`;
    };
    const texts = (item: T): readonly string[] => {
      const own = text(item);
      return numbers.has(getKey(item)) ? [own, named(item, own)] : [own];
    };
    return { mark, named, find: (query) => matching(items, texts, query, locale) };
  }, [items, getKey, text, t, locale]);
}
