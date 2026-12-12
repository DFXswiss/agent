// The active filters of a task list that stand behind "More filters" (ADR-796 C5: every active filter is a removable
// chip, and "Reset" is offered while any is active). The filter bar of the calm building blocks (`ui/calm/FilterBar`)
// names the filters it holds itself – single choices; the task lists also filter by people, topics, labels, free
// texts, ranges and the columns of the table, which the bar's sheet cannot hold. Those keep their own controls behind
// the disclosure "More filters", and this line names each one that is set in the bar's look and words (the texts of
// `lazy/calm`), so a person sees every active filter in one place and removes it with one click.
import '../../../core/i18n/lazy/calm';
import { useI18n } from '../../i18n';

/** One active filter: its name, its value in words and what removes it. */
export interface Chip {
  /** Unique among the chips of a list (the filter's key, or the column of a table filter). */
  readonly key: string;
  readonly label: string;
  readonly value: string;
  readonly onClear: () => void;
}

export interface ActiveChipsProps {
  readonly chips: readonly Chip[];
  /** "Reset" at the end of the line; absent while the filter bar above offers it already (one control per job). */
  readonly onReset?: () => void;
  /** The test id of the line; a chip is `<testId>.item` (`data-key`), the reset `<testId>.reset`. */
  readonly testId?: string;
}

export function ActiveChips({ chips, onReset, testId = 'tasks.active-filters' }: ActiveChipsProps) {
  const { t } = useI18n();
  if (chips.length === 0 && onReset === undefined) return null;
  return (
    <div
      role="group"
      aria-label={t('calm.filter.active')}
      className="flex min-w-0 flex-wrap items-center gap-2"
      data-testid={testId}
      data-active={chips.length}
    >
      {chips.map((chip) => {
        const params = { label: chip.label, value: chip.value };
        return (
          <button
            key={chip.key}
            type="button"
            className="inline-flex min-h-11 min-w-0 items-center gap-2 rounded-full border border-gray-300 bg-white px-3 break-words text-left text-sm text-gray-800"
            aria-label={t('calm.filter.chip.remove', params)}
            onClick={chip.onClear}
            data-testid={`${testId}.item`}
            data-key={chip.key}
          >
            {t('calm.filter.chip', params)}
            <svg viewBox="0 0 20 20" className="h-3 w-3 shrink-0 text-gray-600" aria-hidden="true" focusable="false">
              <path d="M5 5l10 10M15 5L5 15" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
            </svg>
          </button>
        );
      })}
      {onReset !== undefined && (
        <button
          type="button"
          className="min-h-11 min-w-11 rounded px-2 text-sm text-blue-800 underline"
          onClick={onReset}
          data-testid={`${testId}.reset`}
        >
          {t('calm.filter.reset')}
        </button>
      )}
    </div>
  );
}
