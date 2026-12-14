// The filter of the task overview by how a task is handled (ADR-1012, 06-web.md section 8.6): one select with the
// three values, shown only while the hub has the feature `task_handling` on. It is a column filter of the overview's
// table settings (`handling.ts` `handlingFilter`), applied to the hub's rows in the browser like the table's other
// column filters (the list and the table alike, with the bounded scan of `scan.ts`); the table shows it in the header
// of its column "Handling" instead, and a saved view does not keep it (no column of the contract's `view_column`).
import { chosenHandling, handlingFilter, HANDLINGS } from '../../../core/tasks/handling';
import { type ColumnFilter, withFilter } from '../../../core/tasks/table';
import { useI18n } from '../../i18n';
import '../../../core/i18n/lazy/handling';
import '../../../core/i18n/lazy/tickets';

/** The select of the handling: "Any" and the three values (`testId`, `aria-label` when the label is not shown). */
export function HandlingSelect({
  filters,
  onFilters,
  className,
  label,
  testId,
}: {
  readonly filters: readonly ColumnFilter[];
  readonly onFilters: (filters: readonly ColumnFilter[]) => void;
  readonly className: string;
  readonly label?: string;
  readonly testId: string;
}) {
  const { t } = useI18n();
  return (
    <select
      className={className}
      aria-label={label}
      value={chosenHandling(filters)}
      onChange={(event) => onFilters(withFilter(filters, handlingFilter(event.target.value)))}
      data-testid={testId}
    >
      <option value="">{t('tickets.filter.any')}</option>
      {HANDLINGS.map((value) => (
        <option key={value} value={value}>
          {t(`handling.value.${value}`)}
        </option>
      ))}
    </select>
  );
}

/** The filter with its label, for the overview's "More filters". */
export function HandlingFilter({
  filters,
  onFilters,
}: {
  readonly filters: readonly ColumnFilter[];
  readonly onFilters: (filters: readonly ColumnFilter[]) => void;
}) {
  const { t } = useI18n();
  const label = t('handling.filter.label');
  return (
    <div className="flex w-full min-w-0 items-center gap-2 sm:w-auto">
      <span className="text-sm" aria-hidden="true">
        {label}
      </span>
      <HandlingSelect
        filters={filters}
        onFilters={onFilters}
        className="min-h-11 min-w-0 max-w-full flex-1 rounded border border-gray-300 px-2 sm:flex-none"
        label={label}
        testId="tasks.filter.handling"
      />
    </div>
  );
}
