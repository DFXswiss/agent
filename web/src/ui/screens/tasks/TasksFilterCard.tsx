// The filter card of the Tasks page in the DFX Work design (the prototype's `PROTO.filterCard`, README "Kit"): one card
// with the title search, the workgroup and the state of the task (the five words of the design, each select with "All"
// as its empty choice), "Only my tasks" and "Reset". Every field applies on change - there is no "Apply" -, and
// "Reset" is shown only while a filter is set. From `md` the row wraps inside the card: the search grows twice as fast
// (from 320 px), every select takes 180 px to 280 px (never below 160 px), the checkbox and "Reset" keep their width on
// the 40 px line of the controls. Below `md` the search is the full width and the selects stand two per row. Every
// further filter, the order and the counters stand below the card behind "More filters and counts" (`MoreFilters`).
import { type ReactNode, useId } from 'react';
import { WORK_STATES, type WorkState } from '../../../core/tasks/workStates';
import { Disclosure } from '../../calm/Disclosure';
import { useI18n } from '../../i18n';
import '../../../core/i18n/lazy/tasks';

/** The label of a field of the card. */
export const FIELD_LABEL = 'text-xs font-medium text-gray-600';
/** A text field or a select of the card: 40 px from `md`, 44 px below. */
export const FIELD_CONTROL =
  'h-11 w-full min-w-0 rounded border border-gray-300 bg-white px-4 text-sm text-gray-900 hover:border-gray-400 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700 md:h-10';
/** A select of the card in its row: two per row below `md`, 180 px to 280 px from `md`. */
export const SELECT_FIELD =
  'flex min-w-0 basis-[calc(50%-8px)] flex-col gap-2 md:min-w-[160px] md:max-w-[280px] md:flex-[1_1_180px]';

/** An option of the workgroup select. */
export interface WorkgroupOption {
  readonly value: string;
  readonly label: string;
}

export interface TasksFilterCardProps {
  readonly search: string;
  readonly onSearch: (text: string) => void;
  /** Absent while the table shows the title column, whose header is this search. */
  readonly showSearch?: boolean;
  /** The chosen workgroup ('' for all, `several.value` while a saved view chose more than one). */
  readonly workgroup: string;
  readonly workgroups: readonly WorkgroupOption[];
  readonly onWorkgroup: (wg: string) => void;
  /** Absent while the table shows the workgroup column, whose header holds this filter. */
  readonly showWorkgroup?: boolean;
  /** The disabled choice shown while a saved view chose several workgroups. */
  readonly several?: WorkgroupOption | null;
  readonly state: WorkState | null;
  readonly onState: (state: WorkState | null) => void;
  readonly mine: boolean;
  readonly onMine: (mine: boolean) => void;
  /** Whether any filter of the page is set: "Reset" is shown then. */
  readonly active: boolean;
  readonly onReset: () => void;
}

export function TasksFilterCard(props: TasksFilterCardProps) {
  const { t } = useI18n();
  const searchId = useId();
  const wgId = useId();
  const stateId = useId();
  const mineId = useId();
  const { showWorkgroup = true, showSearch = true } = props;
  return (
    <form
      role="search"
      aria-label={t('tasks.filter.card')}
      className="flex min-w-0 flex-wrap items-end gap-4 rounded-lg border border-gray-200 bg-white p-4"
      onSubmit={(event) => event.preventDefault()}
      data-testid="tasks.filter-card"
    >
      {showSearch && (
        <span className="flex w-full min-w-0 flex-col gap-2 md:w-auto md:flex-[2_1_320px]">
          <label htmlFor={searchId} className={FIELD_LABEL}>
            {t('tasks.search.label')}
          </label>
          <input
            id={searchId}
            type="search"
            className={FIELD_CONTROL}
            value={props.search}
            placeholder={t('tasks.search.placeholder')}
            autoComplete="off"
            onChange={(event) => props.onSearch(event.target.value)}
            data-testid="tasks.filter.search"
          />
        </span>
      )}
      {showWorkgroup && (
        <span className={SELECT_FIELD}>
          <label htmlFor={wgId} className={`${FIELD_LABEL} truncate`}>
            {t('tasks.filter.wg')}
          </label>
          <select
            id={wgId}
            className={`${FIELD_CONTROL} truncate pr-10`}
            value={props.workgroup}
            onChange={(event) => props.onWorkgroup(event.target.value)}
            data-testid="tasks.filter.wg"
          >
            <option value="">{t('tasks.filter.all')}</option>
            {props.several != null && (
              <option value={props.several.value} disabled>
                {props.several.label}
              </option>
            )}
            {props.workgroups.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>
        </span>
      )}
      <span className={SELECT_FIELD}>
        <label htmlFor={stateId} className={`${FIELD_LABEL} truncate`}>
          {t('tasks.column.status')}
        </label>
        <select
          id={stateId}
          className={`${FIELD_CONTROL} truncate pr-10`}
          value={props.state ?? ''}
          onChange={(event) => {
            const value = event.target.value;
            props.onState(value === '' ? null : (value as WorkState));
          }}
          data-testid="tasks.filter.work-state"
        >
          <option value="">{t('tasks.filter.all')}</option>
          {WORK_STATES.map((state) => (
            <option key={state} value={state}>
              {t(`task.work-state.${state}`)}
            </option>
          ))}
        </select>
      </span>
      <label
        htmlFor={mineId}
        className="inline-flex h-11 flex-none items-center gap-2 self-end whitespace-nowrap text-sm text-gray-900 md:h-10"
      >
        <input
          id={mineId}
          type="checkbox"
          className="h-4 w-4"
          checked={props.mine}
          onChange={(event) => props.onMine(event.target.checked)}
          data-testid="tasks.filter.mine"
        />
        {t('tasks.filter.mine')}
      </label>
      {props.active && (
        <button
          type="button"
          className="inline-flex h-11 flex-none items-center self-end rounded px-4 text-sm font-medium text-gray-700 hover:bg-gray-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:h-10"
          onClick={props.onReset}
          data-testid="tasks.filter.reset"
        >
          {t('tasks.filter.reset')}
        </button>
      )}
    </form>
  );
}

/** Every further filter, the order and the counters below the filter card: one closed card that opens them in place
 *  (the prototype's "More filters and counts"); its open state stands in the address (`?filters=1`, C6). */
export function MoreFilters({ children }: { readonly children: ReactNode }) {
  const { t } = useI18n();
  return (
    <div className="min-w-0 rounded-lg border border-gray-200 bg-white px-4" data-testid="tasks.more-filters">
      <Disclosure summary={t('tasks.filter.more')} urlKey="filters" testId="tasks.filters.more">
        <div className="flex min-w-0 flex-col gap-4 pb-4">{children}</div>
      </Disclosure>
    </div>
  );
}
