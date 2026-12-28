// A searchable picker with a bounded result list (ADR-086 section 1) for the choices of a dialog or a menu that grow
// with the organization (members, devices, workgroups, organizations): it renders at most `limit` rows. When there are
// more items, a search field filters them (case-insensitive, anywhere in the item's text, the best match first), a note
// says how many match ("Showing 10 of 312 – type to narrow the list"), and a line names every chosen item (`chosen`),
// so what is chosen stays visible while the search hides its row. There is no control for further rows: the search
// narrows them. The choices themselves live in the dialog's state, so an item that is filtered out keeps its choice.
// Items of one text carry a number that is shown beside the row, named with the chosen ones and searched ("no. 2",
// `choices.ts`). Not a `WindowedList`: a dialog control is searched, not scrolled through. A field that shows only its
// one choice until it is opened is a `PickerSelect`; check boxes of names are a `CheckPicker`. Both keep to the same
// bound.
import '../../core/i18n/lazy/lists';
import { type ComponentType, Fragment, useMemo, useState } from 'react';
import { formatNumber } from '../../core/i18n';
import { useI18n } from '../i18n';
import { useChoices } from './choices';
import type { RowProps } from './WindowedList';

/** The most rows a picker renders by default, and the most choices that need no search. */
export const PICKER_LIMIT = 10;

export interface PickerProps<T> {
  readonly items: readonly T[];
  readonly getKey: (item: T) => string;
  /** The text a search matches; items of the same text are numbered. */
  readonly text: (item: T) => string;
  /** One choice (a stable component, defined at module level). */
  readonly Row: ComponentType<RowProps<T>>;
  /** Prefix of the test ids: `<testId>.search`, `.chosen`, `.list`, `.more`, `.count`, `.none`. */
  readonly testId: string;
  /** Accessible name of the search field. */
  readonly label: string;
  readonly limit?: number;
  /** What a chosen item is called in the line of the chosen ones; null for an item that is not chosen. Rows that hold
   *  no choice of their own (the buttons and links of a menu, forms) say so with `noneChosen`. */
  readonly chosen: (item: T) => string | null;
  /** The list the items come from has more than these: the note names no number then, and `onQuery` tells its reader
   *  what is searched, so that it reads on while too few match. */
  readonly partial?: boolean;
  readonly onQuery?: (query: string) => void;
  /** Accessible name of the rows as a list, where a row is no form control (the links of a menu). */
  readonly list?: string;
}

/** `chosen` of a picker whose rows hold no choice, or whose one choice its caller names beside it. */
export const noneChosen = (): null => null;

/** How many choices match, in words: the bound when there are more than are shown, nothing found, or their number. */
export function useMatchNote(): (shown: number, total: number) => { readonly id: string; readonly text: string } {
  const { t, locale } = useI18n();
  return (shown, total) =>
    total === 0
      ? { id: 'none', text: t('lists.picker.none') }
      : total > shown
        ? {
            id: 'more',
            text: t('lists.picker.more', { shown: formatNumber(shown, locale), total: formatNumber(total, locale) }),
          }
        : { id: 'count', text: t('lists.picker.count', { count: formatNumber(total, locale) }) };
}

/** The line that names every chosen item. */
export function useChosenText(): (names: readonly string[]) => string {
  const { t, locale } = useI18n();
  return (names) => t('lists.picker.chosen', { count: formatNumber(names.length, locale), names: names.join(', ') });
}

export function Picker<T>({
  items,
  getKey,
  text,
  Row,
  testId,
  label,
  limit = PICKER_LIMIT,
  chosen,
  partial = false,
  onQuery,
  list,
}: PickerProps<T>) {
  const { t } = useI18n();
  const [query, setQuery] = useState('');
  const choices = useChoices(items, getKey, text);
  const matches = useMemo(() => choices.find(query), [choices, query]);
  const chosenText = useChosenText();
  const shown = matches.slice(0, limit);
  const complete = useMatchNote()(shown.length, matches.length);
  const note = partial ? { id: 'partial', text: t('lists.picker.partial') } : complete;
  // a list that got shorter while it is searched keeps the field, so no text filters unseen
  const searched = items.length > limit || partial || query !== '';
  const names = !searched
    ? []
    : items.flatMap((item) => {
        const name = chosen(item);
        return name === null ? [] : [choices.named(item, name)];
      });
  const noteLine = (
    <p className="text-sm text-gray-700" data-testid={`${testId}.${note.id}`}>
      {note.text}
    </p>
  );
  /** The row of an item and, where it shares its text with another one, its number beside it. The element around the row
   *  is there for every item, so a row keeps its state when a second item of its text comes or goes. */
  const row = (item: T) => {
    const mark = choices.mark(item);
    return (
      <div
        className={mark === null ? 'contents' : 'flex min-w-0 flex-wrap items-center gap-x-2'}
        {...(mark !== null && { role: 'group', 'aria-label': choices.named(item, text(item)) })}
      >
        <Row item={item} />
        {mark !== null && (
          <span className="text-sm text-gray-700" data-testid={`${testId}.number`}>
            {mark}
          </span>
        )}
      </div>
    );
  };
  return (
    <>
      {searched && (
        <input
          type="search"
          className="min-h-11 w-full min-w-0 rounded border border-gray-300 px-2"
          aria-label={label}
          placeholder={t('lists.picker.search')}
          value={query}
          onChange={(event) => {
            setQuery(event.target.value);
            onQuery?.(event.target.value);
          }}
          // Enter in the search never sends the form the choices stand in
          onKeyDown={(event) => {
            if (event.key === 'Enter') event.preventDefault();
          }}
          data-testid={`${testId}.search`}
        />
      )}
      {names.length > 0 && (
        <p className="w-full text-sm text-gray-700 [overflow-wrap:anywhere]" data-testid={`${testId}.chosen`}>
          {chosenText(names)}
        </p>
      )}
      {list === undefined ? (
        shown.map((item) => <Fragment key={getKey(item)}>{row(item)}</Fragment>)
      ) : (
        <ul aria-label={list} data-testid={`${testId}.list`}>
          {shown.map((item) => (
            <li key={getKey(item)}>{row(item)}</li>
          ))}
        </ul>
      )}
      {searched ? <div aria-live="polite">{noteLine}</div> : matches.length === 0 && noteLine}
    </>
  );
}
