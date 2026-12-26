// The filters of a calm sub-page (ADR-796): at most three controls are visible (the search counts), every further
// filter stands behind the one quiet control "More filters", which names how many of them are active and opens them in
// the responsive sheet (full screen on a phone). Every active filter is a chip that removes it, and "Reset" clears the
// search and all filters while any is set. The bar holds no state: the caller passes the values and takes the changes,
// usually from the address (`useUrlFilters`).
// A filter that is no single choice (several values, a free text, a range, a switch, a figure that filters when it is
// clicked) keeps the control of the calling page: the page passes these controls as `custom`, and the bar puts them
// behind the same "More filters", counts the active ones there, shows each as a chip in the same line and offers the
// one "Reset" for all of them. A page therefore needs no second place for hidden filters, chips or a reset.
import '../../core/i18n/lazy/calm';
import { type ReactNode, useId, useState } from 'react';
import { createPortal } from 'react-dom';
import { SEARCH_KEY } from '../../core/calm/query';
import { useI18n } from '../i18n';
import { PickerSelect } from '../lists/PickerSelect';
import { Sheet } from '../responsive/Sheet';
import { PRIMARY } from '../screens/members/ActionDialog';

/** The most controls the bar shows; the search is one of them. */
export const VISIBLE_CONTROLS = 3;

export interface FilterOption {
  readonly value: string;
  /** The choice in words, from the catalog of the calling screen. */
  readonly label: string;
}

/** One filter: a choice of one of its options, or all (the empty value). */
export interface FilterDef {
  /** The key of the filter in `values` and in the address. */
  readonly key: string;
  readonly label: string;
  /** What the empty value says where it is no "All", for example the option the hub takes without a choice. */
  readonly emptyLabel?: string;
  readonly options: readonly FilterOption[];
  /** The value `onChange` gets for "All" (default ''): for an address in which a missing key does not mean all, or that
   *  is linked with one in which it does not. */
  readonly all?: string;
}

/** An active filter of the calling page as a chip: its name, its value in words and what removes it. */
export interface FilterChip {
  /** Unique among the chips of the bar (`data-key` of the chip). */
  readonly key: string;
  readonly label: string;
  readonly value: string;
  readonly onRemove: () => void;
}

/** The filters with controls of the calling page's own (module comment). */
export interface CustomFilters {
  /** Their controls, shown in the sheet of "More filters" below the bar's own hidden filters. */
  readonly controls: ReactNode;
  /** The ones that are set, each a chip after the bar's own; "More filters" counts them as active hidden filters. */
  readonly chips: readonly FilterChip[];
  /** Whether a filter is set that another place of the page names already (the header of a table column) and that
   *  therefore has no chip here: "Reset" is offered for it as well. */
  readonly active?: boolean;
}

export interface FilterBarProps {
  /** The search field (the value of `q`); without it the bar has no search. */
  readonly search?: { readonly label: string; readonly placeholder?: string };
  /** The filters in the order of their weight: the first ones are visible, the rest stand behind "More filters". */
  readonly filters: readonly FilterDef[];
  /** The value per key ('' or absent: not set), the search under `q`. */
  readonly values: Readonly<Record<string, string>>;
  readonly onChange: (key: string, value: string) => void;
  /** Clears the search and every filter, the ones of `custom` included: the bar has one "Reset". */
  readonly onReset: () => void;
  /** Filters with controls of the caller's own behind "More filters", their chips and their part in "Reset". */
  readonly custom?: CustomFilters;
  /** The open state of "More filters" where the caller keeps it (in the address, so a link opens the filters);
   *  without it the bar keeps it itself. */
  readonly more?: { readonly open: boolean; readonly onChange: (open: boolean) => void };
  /** The (i) of the filters (`calm/Info.tsx`), after the last control: what a sentence about them would explain. */
  readonly info?: ReactNode;
  /** Prefix of the test ids: `<testId>.search`, `.select`, `.more`, `.sheet`, `.chip`, `.reset`. */
  readonly testId?: string;
}

const FIELD = 'min-h-11 min-w-0 rounded border border-gray-300 bg-white px-2';
const QUIET = 'min-h-11 min-w-11 rounded px-2 text-sm text-blue-800 underline';

/** One active filter: a button that names it and removes it. */
function Chip({ chip, testId }: { readonly chip: FilterChip; readonly testId: string }) {
  const { t } = useI18n();
  const params = { label: chip.label, value: chip.value };
  return (
    <button
      type="button"
      className="inline-flex min-h-11 min-w-0 items-center gap-2 rounded border border-gray-300 bg-white px-4 break-words text-left text-sm text-gray-800"
      aria-label={t('calm.filter.chip.remove', params)}
      onClick={() => chip.onRemove()}
      data-testid={`${testId}.chip`}
      data-key={chip.key}
    >
      {t('calm.filter.chip', params)}
      <svg viewBox="0 0 20 20" className="h-3 w-3 shrink-0 text-gray-600" aria-hidden="true" focusable="false">
        <path d="M5 5l10 10M15 5L5 15" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      </svg>
    </button>
  );
}

function FilterSelect(props: {
  readonly filter: FilterDef;
  readonly value: string;
  readonly onChange: (key: string, value: string) => void;
  readonly testId: string;
  /** In the row of the bar the choices of a long filter lie over the page; in the sheet they stand in its flow. */
  readonly overlay: boolean;
}) {
  const { filter, value, onChange, testId, overlay } = props;
  const { t } = useI18n();
  const id = useId();
  return (
    <span className="flex min-w-0 flex-col gap-1">
      <label htmlFor={id} className="text-xs text-gray-600">
        {filter.label}
      </label>
      <PickerSelect
        id={id}
        className={FIELD}
        options={[{ value: '', label: filter.emptyLabel ?? t('calm.filter.all') }, ...filter.options]}
        value={value}
        onChange={(next) => onChange(filter.key, next === '' ? (filter.all ?? '') : next)}
        testId={`${testId}.select`}
        overlay={overlay}
        attributes={{ 'data-key': filter.key }}
      />
    </span>
  );
}

export function FilterBar(props: FilterBarProps) {
  const { search, filters, values, onChange, onReset, custom, more, info, testId = 'calm.filter' } = props;
  const { t } = useI18n();
  const [own, setOwn] = useState(false);
  const open = more?.open ?? own;
  const setOpen = more?.onChange ?? setOwn;
  const value = (key: string) => values[key] ?? '';
  const room = VISIBLE_CONTROLS - (search === undefined ? 0 : 1);
  // "More filters" is a control as well: it takes a place only when a filter would not fit, or for the caller's own
  const shown = filters.length > room || custom !== undefined ? filters.slice(0, room - 1) : filters;
  const hidden = filters.slice(shown.length);
  const active = filters.filter((filter) => value(filter.key) !== '');
  const chips: readonly FilterChip[] = [
    ...active.map((filter) => {
      const chosen = value(filter.key);
      return {
        key: filter.key,
        label: filter.label,
        // a value of an old link that is no choice any more is shown as it is, so it can be removed
        value: filter.options.find((option) => option.value === chosen)?.label ?? chosen,
        onRemove: () => onChange(filter.key, filter.all ?? ''),
      };
    }),
    ...(custom?.chips ?? []),
  ];
  const hiddenActive = hidden.filter((filter) => value(filter.key) !== '').length + (custom?.chips.length ?? 0);
  return (
    <div
      role="group"
      aria-label={t('calm.filter.label')}
      className="flex min-w-0 flex-col gap-2"
      data-testid={testId}
      data-active={chips.length}
    >
      <div className="flex min-w-0 flex-wrap items-end gap-4">
        {search !== undefined && (
          <input
            type="search"
            className={`${FIELD} w-full sm:w-64`}
            aria-label={search.label}
            placeholder={search.placeholder ?? t('calm.list.search')}
            value={value(SEARCH_KEY)}
            onChange={(event) => onChange(SEARCH_KEY, event.target.value)}
            data-testid={`${testId}.search`}
          />
        )}
        {shown.map((filter) => (
          <FilterSelect
            key={filter.key}
            filter={filter}
            value={value(filter.key)}
            onChange={onChange}
            testId={testId}
            overlay
          />
        ))}
        {(hidden.length > 0 || custom !== undefined) && (
          <button
            type="button"
            className={QUIET}
            aria-haspopup="dialog"
            onClick={() => setOpen(true)}
            data-testid={`${testId}.more`}
            data-active={hiddenActive}
          >
            {hiddenActive > 0 ? t('calm.filter.more.active', { count: hiddenActive }) : t('calm.filter.more')}
          </button>
        )}
        {info !== undefined && <span className="flex h-11 shrink-0 items-center">{info}</span>}
      </div>
      {(chips.length > 0 || value(SEARCH_KEY) !== '' || custom?.active === true) && (
        <div
          role="group"
          aria-label={t('calm.filter.active')}
          className="flex min-w-0 flex-wrap items-center gap-2"
          data-testid={`${testId}.chips`}
        >
          {chips.map((chip) => (
            <Chip key={chip.key} chip={chip} testId={testId} />
          ))}
          <button type="button" className={QUIET} onClick={onReset} data-testid={`${testId}.reset`}>
            {t('calm.filter.reset')}
          </button>
        </div>
      )}
      {open &&
        createPortal(
          <Sheet title={t('calm.filter.more')} testId={`${testId}.sheet`} onClose={() => setOpen(false)}>
            {hidden.map((filter) => (
              <FilterSelect
                key={filter.key}
                filter={filter}
                value={value(filter.key)}
                onChange={onChange}
                testId={testId}
                overlay={false}
              />
            ))}
            {custom !== undefined && (
              <div className="flex min-w-0 flex-col gap-4" data-testid={`${testId}.custom`}>
                {custom.controls}
              </div>
            )}
            <button
              type="button"
              className={`${PRIMARY} self-start`}
              onClick={() => setOpen(false)}
              data-testid={`${testId}.done`}
            >
              {t('calm.filter.done')}
            </button>
          </Sheet>,
          document.body,
        )}
    </div>
  );
}
