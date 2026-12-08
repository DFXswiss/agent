// The filters of a calm sub-page (ADR-796): at most three controls are visible (the search counts), every further
// filter stands behind the one quiet control "More filters", which names how many of them are active and opens them in
// the responsive sheet (full screen on a phone). Every active filter is a chip that removes it, and "Reset" clears the
// search and all filters while any is set. The bar holds no state: the caller passes the values and takes the changes,
// usually from the address (`useUrlFilters`).
import '../../core/i18n/lazy/calm';
import { useId, useState } from 'react';
import { createPortal } from 'react-dom';
import { SEARCH_KEY } from '../../core/calm/query';
import { useI18n } from '../i18n';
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
  readonly options: readonly FilterOption[];
}

export interface FilterBarProps {
  /** The search field (the value of `q`); without it the bar has no search. */
  readonly search?: { readonly label: string; readonly placeholder?: string };
  /** The filters in the order of their weight: the first ones are visible, the rest stand behind "More filters". */
  readonly filters: readonly FilterDef[];
  /** The value per key ('' or absent: not set), the search under `q`. */
  readonly values: Readonly<Record<string, string>>;
  readonly onChange: (key: string, value: string) => void;
  readonly onReset: () => void;
  /** Prefix of the test ids: `<testId>.search`, `.select`, `.more`, `.sheet`, `.chip`, `.reset`. */
  readonly testId?: string;
}

const FIELD = 'min-h-11 min-w-0 rounded border border-gray-300 bg-white px-2';
const QUIET = 'min-h-11 min-w-11 rounded px-2 text-sm text-blue-800 underline';

function FilterSelect(props: {
  readonly filter: FilterDef;
  readonly value: string;
  readonly onChange: (key: string, value: string) => void;
  readonly testId: string;
}) {
  const { filter, value, onChange, testId } = props;
  const { t } = useI18n();
  const id = useId();
  return (
    <span className="flex min-w-0 flex-col gap-1">
      <label htmlFor={id} className="text-xs text-gray-600">
        {filter.label}
      </label>
      <select
        id={id}
        className={FIELD}
        value={value}
        onChange={(event) => onChange(filter.key, event.target.value)}
        data-testid={`${testId}.select`}
        data-key={filter.key}
      >
        <option value="">{t('calm.filter.all')}</option>
        {filter.options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    </span>
  );
}

export function FilterBar({ search, filters, values, onChange, onReset, testId = 'calm.filter' }: FilterBarProps) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const value = (key: string) => values[key] ?? '';
  const room = VISIBLE_CONTROLS - (search === undefined ? 0 : 1);
  // "More filters" is a control as well: it takes a place only when a filter would not fit
  const shown = filters.length > room ? filters.slice(0, room - 1) : filters;
  const hidden = filters.slice(shown.length);
  const active = filters.filter((filter) => value(filter.key) !== '');
  const hiddenActive = hidden.filter((filter) => value(filter.key) !== '').length;
  return (
    <div
      role="group"
      aria-label={t('calm.filter.label')}
      className="flex min-w-0 flex-col gap-2"
      data-testid={testId}
      data-active={active.length}
    >
      <div className="flex min-w-0 flex-wrap items-end gap-3">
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
          />
        ))}
        {hidden.length > 0 && (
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
      </div>
      {(active.length > 0 || value(SEARCH_KEY) !== '') && (
        <div
          role="group"
          aria-label={t('calm.filter.active')}
          className="flex min-w-0 flex-wrap items-center gap-2"
          data-testid={`${testId}.chips`}
        >
          {active.map((filter) => {
            const chosen = value(filter.key);
            // a value of an old link that is no choice any more is shown as it is, so it can be removed
            const params = {
              label: filter.label,
              value: filter.options.find((option) => option.value === chosen)?.label ?? chosen,
            };
            return (
              <button
                key={filter.key}
                type="button"
                className="inline-flex min-h-11 min-w-0 items-center gap-2 rounded-full border border-gray-300 bg-white px-3 break-words text-left text-sm text-gray-800"
                aria-label={t('calm.filter.chip.remove', params)}
                onClick={() => onChange(filter.key, '')}
                data-testid={`${testId}.chip`}
                data-key={filter.key}
              >
                {t('calm.filter.chip', params)}
                <svg
                  viewBox="0 0 20 20"
                  className="h-3 w-3 shrink-0 text-gray-600"
                  aria-hidden="true"
                  focusable="false"
                >
                  <path d="M5 5l10 10M15 5L5 15" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
                </svg>
              </button>
            );
          })}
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
              />
            ))}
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
