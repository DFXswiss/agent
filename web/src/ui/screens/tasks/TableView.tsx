// The table view of the task dashboard (ADR-455 section 5): one more mode of the dashboard's view switch beside the
// list, a component of its own so that any switch can host it. Rows are the dashboard's rows (its hub filters and
// paging); columns are chosen and ordered by the user (`ColumnChooser`): the built-ins and, once a topic filter is set,
// the topic's custom fields.
//
// - Sort by every column, ascending or descending (a click on the header: ascending, descending, none). Activity,
//   creation and urgency descending are the hub's orders (the parent puts them into the list key, `hubOrder`); every
//   other order sorts the loaded rows, so the table then reads the further pages by itself, one at a time, and says how
//   many tasks it has read. While grouped it does the same, because the groups count every row.
// - Filter per column: status, urgency, person and topic go to the hub (the dashboard's ticket filters); GitHub
//   organisation and repository are the dashboard's GitHub filters (one control each, the dashboard hides its own while
//   the column is shown); the title's header is the dashboard's search (the search field above is hidden while the
//   column is shown); labels and custom fields filter the opened values in the browser (`core/tasks/table.ts`, applied by the overview with the bounded scan): a
//   text, options (labels and long option lists through the `Picker`, ten at a time with a search), a range or
//   yes / no / empty.
// - Inline edit of a cell where the user may write the task: status, urgency, person (a member of the row's
//   organization), topic (`PUT …/fields`, its unique texts checked against the target topic first, `checkMove`), title and repository (a new `task.meta`), labels and custom fields (a new
//   `task.fields`, a unique text checked first); every other cell, and every cell of a reader, is read-only.
// - Column widths (drag the edge with a pointer, or "Narrower" / "Wider" in "Columns" with the keyboard or a touch) and
//   order are part of the settings (`TableConfig`) the parent keeps and a saved view stores. On a phone the table
//   scrolls sideways inside its frame, never the page.
// - Grouped (ADR-455 section 5a, `Grouping.tsx`): one `<tbody>` per group with its header (name, count; a click
//   collapses or expands it); the rows keep the table's order inside their group.
// - Kept beside the list as the third view (owner decision, 2026-12-18: it carries functions the list has not), in the
//   look of the design's tables: a card (radius 12), the quiet head with the shared sort arrow, 1 px lines between the
//   rows, the title as medium text, and the task state as ring and word in its own column right after the title (the
//   prototype's "Status", `STATE_COLUMN`: the page's own column, never chosen or kept by a saved view; its filter is
//   the filter card's "Status"); the ticket's status is the column "Ticket status".
// - The column "Handling" (ADR-1012) while the hub has the feature `task_handling` on: the hub's handling of each row,
//   filtered in its header by the overview's handling filter (`HandlingFilter.tsx`); read-only (the task page changes
//   it) and never part of a saved view (`handling.ts` `viewColumns`).
import { type ReactNode, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { relativeTime } from '../../../core/calm/time';
import { parseTime } from '../../../core/encoding/time';
import { formatNumber, localTimeZone } from '../../../core/i18n';
import type { OrgState } from '../../../core/log/state';
import {
  type FieldDef,
  type FieldValue,
  checkMove,
  checkUnique,
  cutCodePoints,
  duplicateTasks,
  notUniqueTasks,
  editTaskFields,
  inputValue,
  loadTaskFields,
  stripped,
  withLabelChanges,
  withValue,
} from '../../../core/tasks/fields';
import { groupRows, openRows, selectGroupKeys, ungrouped } from '../../../core/tasks/grouping';
import { HANDLING_COLUMN, taskHandlingOn } from '../../../core/tasks/handling';
import { STATE_COLUMN, WORK_STATES, type WorkState } from '../../../core/tasks/workStates';
import { WorkStateLabel } from './WorkStateLabel';
import type { Label } from '../../../core/tasks/labels';
import { loadTasks, PAGE_SIZE, titles } from '../../../core/tasks/list';
import {
  clientFiltered,
  loadOverview,
  loadOverviewMore,
  type OverviewQueryPart,
  readableWorkgroups,
  selectOverview,
} from '../../../core/tasks/overview';
import { QueryLocked } from './QueryBar';
import { sendErrorCode } from '../../../core/tasks/send';
import {
  BUILTIN_COLUMNS,
  type CellValue,
  cellValue,
  checkRange,
  clampWidth,
  codeRank,
  type ColumnFilter,
  fieldColumn,
  fieldOf,
  HUB_COLUMNS,
  hubOrder,
  leftToHub,
  moveColumn,
  sealedColumn,
  type SortKey,
  sortRows,
  type TableConfig,
  toggleColumn,
  valuesKnown,
  valuesLocked,
  WIDTH_DEFAULT,
  withFilter,
} from '../../../core/tasks/table';
import {
  assignablePeople,
  editMeta,
  putFields,
  STATUSES,
  type TaskStatus,
  type Urgency,
  URGENCIES,
} from '../../../core/tasks/tickets';
import { selectCountsSignature } from '../../../core/tasks/counts';
import { hubDecides, NONE } from '../../../core/tasks/filters';
import { COLUMN_TITLE_MAX, columnTitle } from '../../../core/tasks/views';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { StoreState } from '../../../core/store/store';
import { useNow } from '../../countdown/useNow';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { PickerSelect } from '../../lists/PickerSelect';
import { personName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import {
  FieldInput,
  FieldLabel,
  type RawValue,
  rawOf,
  useNotUnique,
  valueError,
  valueHints,
  valueText,
} from './fieldkit';
import { useDirectories } from './hooks';
import { useRangeMode } from './useRangeMode';
import { LabelPicker } from './LabelsDialog';
import { Picker } from '../../lists/Picker';
import { type RowProps, WindowedList, type WindowRenderContext } from '../../lists/WindowedList';
import { useSearchScan } from './scan';
import { SortArrow } from '../../calm/ResponsiveTable';
import { TimeLabel } from '../../calm/TimeLabel';
import {
  arranged,
  entryKey,
  groupEntries,
  type GroupEntry,
  type GroupProps,
  GroupHeader,
  shownGroups,
  UnresolvedOpeners,
} from './Grouping';
import { HandlingSelect } from './HandlingFilter';
import { useOpenerPulls } from './usePeopleCounts';
import { PERSON } from '../../../core/tasks/people';
import { ScanStatus } from './TaskTable';
import { type Person, selectLogs, topicLabel, useTopicsOf, usePeopleOf } from './tickets';
import { type TicketFilterValues } from './TicketFilters';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/tickets';

/** The most rows rendered at a time; the window moves while the reader scrolls (no loaded row is ever cut off). */
export const TABLE_ROWS = 200;
/** Pixels "Narrower" and "Wider" change a column by. */
export const WIDTH_STEP = 40;

const BUTTON = 'min-h-11 rounded border border-gray-300 px-4 text-sm disabled:opacity-50';
const SMALL = 'min-h-11 min-w-11 rounded border border-gray-300 px-2 text-xs disabled:opacity-50';
const INPUT = 'min-h-11 w-full min-w-0 rounded border border-gray-300 px-1 text-sm';
/** Columns a person edits in a cell (with `field:` columns). */
const EDITABLE = new Set(['title', 'status', 'urgency', 'assignee', 'topic', 'github_repo', 'labels']);
/** Columns whose header is a filter of the dashboard itself (its search, its chosen workgroups), never a browser one. */
const DASHBOARD_COLUMNS: ReadonlySet<string> = new Set(['title', 'workgroup']);
const TICKET_OF: Readonly<Record<string, keyof TicketFilterValues>> = {
  status: 'status',
  urgency: 'urgency',
  assignee: 'assignee',
  topic: 'topic',
};

export interface TableViewProps {
  readonly org: string;
  readonly orgs: readonly string[];
  readonly wgs: readonly string[];
  /** The hub list key (the dashboard's filters, "My tasks" among them, and, where it exists, the hub order of the
   * sort). */
  readonly listKey: string | null;
  /** The dashboard's search: the title column's header shows and sets it (the field above is hidden meanwhile). */
  readonly search: string;
  readonly onSearch: (search: string) => void;
  /** The dashboard's chosen workgroups (none: all), shown and set in the workgroup column's header. */
  readonly workgroupFilter: readonly string[];
  readonly onWorkgroupFilter: (wgs: readonly string[]) => void;
  /**
   * The workgroups the dashboard offers (the choices of the workgroup column's filter), each named as the dashboard's
   * select names it (the organization first when there are several, archived ones marked).
   */
  readonly workgroupOptions: readonly { readonly id: string; readonly label: string }[];
  readonly githubOrg: string;
  readonly githubRepo: string;
  /** The browser's part of a query of the query language (ADR-906 section 6, WM-11; null or absent: none). */
  readonly query?: OverviewQueryPart | null;
  /** Whether the list key sends the hub's ranges while the switch is on (`hubRangesFit`; absent: they are sent). */
  readonly rangesSent?: boolean;
  /** The dashboard's label filter (tasks with every one of these labels), shown and set in the labels column. */
  readonly labelFilter: readonly string[];
  readonly onLabelFilter: (labels: readonly string[]) => void;
  readonly config: TableConfig;
  readonly onConfig: (config: TableConfig) => void;
  /** The hub filters, shown and set in the header of their columns. */
  readonly tickets: TicketFilterValues;
  readonly onTickets: (values: TicketFilterValues) => void;
  /** The custom fields of the topic filter (empty without one). */
  readonly fields: readonly FieldDef[];
  /** The labels of the organizations, by organization. */
  readonly labels: ReadonlyMap<string, readonly Label[]>;
  /** The grouping of the dashboard (ADR-455 section 5a; absent: no groups). */
  readonly group?: GroupProps | null;
  /** What an empty table says. */
  readonly empty: ReactNode;
}

/** Why the labels and custom values of a row are not shown: not read yet, or locked for good. */
type Pending = 'loading' | 'locked';

/**
 * The rows among `rows` whose labels and custom values are unknown, each with why (`valuesLocked`); one selector, the
 * same map while unchanged.
 */
function selectUnknown(rows: readonly TaskRow[]): (state: StoreState) => ReadonlyMap<string, Pending> {
  let last: ReadonlyMap<string, Pending> | null = null;
  let lastText = '';
  return (state) => {
    const found = rows
      .filter((row) => !valuesKnown(state, row))
      .map((row): [string, Pending] => [row.task_id, valuesLocked(state, row) ? 'locked' : 'loading']);
    const text = JSON.stringify(found);
    if (last === null || text !== lastText) {
      last = new Map(found);
      lastText = text;
    }
    return last;
  };
}

const NO_KEYS: ReadonlyMap<string, readonly string[]> = new Map();
/** The groups of no grouping. */
const noGroupKeys = () => NO_KEYS;
const NO_COLLAPSED: readonly string[] = [];

/** The browser filter of a label filter (tasks with every one of the labels; none without labels). */
export const labelFilters = (labels: readonly string[]): ColumnFilter[] =>
  labels.length === 0 ? [] : [{ column: 'labels', kind: 'options', values: labels }];

/** The cells of `rows` for `columns` (one selector; the same map while no cell changed). */
function selectCells(
  rows: readonly TaskRow[],
  columns: readonly string[],
): (state: StoreState) => ReadonlyMap<string, readonly CellValue[]> {
  let last: ReadonlyMap<string, readonly CellValue[]> | null = null;
  let lastText = '';
  return (state) => {
    const next = new Map(rows.map((row) => [row.task_id, columns.map((column) => cellValue(state, row, column))]));
    const text = JSON.stringify([...next]);
    if (last === null || text !== lastText) {
      last = next;
      lastText = text;
    }
    return last;
  };
}

/** The ordered column keys that exist (a field column only while the topic defines the field). */
export function shownColumns(config: TableConfig, fields: readonly FieldDef[]): string[] {
  const known = new Set(fields.map((field) => fieldColumn(field.id)));
  return config.columns.filter((column) => fieldOf(column) === null || known.has(column));
}

/** The shown columns with the task state's column after the title (first without a title column); a table without a
 *  chosen column shows none. */
export function withStateColumn(columns: readonly string[]): string[] {
  const rest = columns.filter((column) => column !== STATE_COLUMN);
  if (rest.length === 0) return [];
  const at = rest.indexOf('title') + 1;
  return [...rest.slice(0, at), STATE_COLUMN, ...rest.slice(at)];
}

/** Header, filter and cell texts of one table. */
interface Names {
  /** The name a column shows: its display name (`TableConfig.titles`), else `base`. */
  readonly column: (column: string) => string;
  /** The built-in name of a column, or its field's name. */
  readonly base: (column: string) => string;
  readonly person: (row: TaskRow, id: string) => string;
  readonly topic: (row: TaskRow, id: string) => string;
  readonly labels: (row: TaskRow, ids: readonly string[]) => string;
  readonly workgroup: (row: TaskRow) => string;
  readonly time: (value: string) => string;
  readonly field: (column: string) => FieldDef | null;
}

/** The text of a cell. */
function cellText(t: (key: string) => string, names: Names, row: TaskRow, column: string, value: CellValue): string {
  const field = names.field(column);
  if (value === null || (Array.isArray(value) && value.length === 0)) return t('ticketing.value.none');
  if (field !== null) return valueText(t, field, value);
  switch (column) {
    case 'status':
      return t(`tickets.status.${value as string}`);
    case 'urgency':
      return t(`tickets.urgency.${value as string}`);
    case 'assignee':
      return names.person(row, value as string);
    case 'topic':
      return names.topic(row, value as string);
    case 'labels':
      return names.labels(row, value as readonly string[]);
    case 'workgroup':
      return names.workgroup(row);
    case 'created':
    case 'activity':
      return names.time(value as string);
    case HANDLING_COLUMN:
      return t(`handling.value.${value as string}`);
    default:
      return String(value);
  }
}

/** The key a column sorts by. */
function sortKey(t: (key: string) => string, names: Names, row: TaskRow, column: string, value: CellValue): SortKey {
  if (value === null || (Array.isArray(value) && value.length === 0)) return null;
  if (typeof value === 'number') return value;
  if (typeof value === 'boolean') return value ? 1 : 0;
  if (column === 'status' || column === 'urgency') return codeRank(column, value as string);
  // the task state in the design's order of the seven states
  if (column === STATE_COLUMN) return WORK_STATES.indexOf(value as WorkState);
  if (column === 'created' || column === 'activity') return value as string;
  const field = names.field(column);
  if (field?.type === 'date' || field?.type === 'text' || column === 'title') return value as string;
  return cellText(t, names, row, column, value); // compared in the one rule of case by `sortRows`
}

/** `titles` with the display name of `column` set (an empty name gives the column its own name back). */
export function retitle(
  titles: Readonly<Record<string, string>>,
  column: string,
  title: string,
): Record<string, string> {
  const others = Object.fromEntries(Object.entries(titles).filter(([key]) => key !== column));
  return title.trim() === '' ? others : { ...others, [column]: title };
}

/** One column of the `ColumnChooser` (a row of its `Picker`). */
interface ColumnChoice {
  readonly column: string;
  readonly config: TableConfig;
  readonly names: Names;
  readonly onConfig: (config: TableConfig) => void;
}

const choiceKey = (item: ColumnChoice) => item.column;
/** Both names of a column: a rename never takes the row out of a search while the person types. */
const choiceText = ({ column, names }: ColumnChoice) => `${names.column(column)} ${names.base(column)}`;
/** The name of a column the table shows, for the line of the chosen ones. */
const choiceShown = ({ column, config, names }: ColumnChoice): string | null =>
  config.columns.includes(column) ? names.column(column) : null;

function ColumnChoiceRow({ item: { column, config, names, onConfig } }: RowProps<ColumnChoice>) {
  const { t } = useI18n();
  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="table.columns.item" data-column={column}>
      <label className="flex min-h-11 min-w-40 flex-1 items-center gap-2 text-sm">
        <input
          type="checkbox"
          className="h-5 w-5"
          checked={config.columns.includes(column)}
          onChange={() => onConfig({ ...config, columns: toggleColumn(config.columns, column) })}
          data-testid="table.columns.toggle"
        />
        {names.column(column)}
      </label>
      {config.columns.includes(column) && (
        <>
          <button
            type="button"
            className={SMALL}
            aria-label={t('ticketing.table.move-left', { name: names.column(column) })}
            onClick={() => onConfig({ ...config, columns: moveColumn(config.columns, column, -1) })}
            data-testid="table.columns.left"
          >
            {t('ticketing.table.left')}
          </button>
          <button
            type="button"
            className={SMALL}
            aria-label={t('ticketing.table.move-right', { name: names.column(column) })}
            onClick={() => onConfig({ ...config, columns: moveColumn(config.columns, column, 1) })}
            data-testid="table.columns.right"
          >
            {t('ticketing.table.right')}
          </button>
          <input
            className={`${INPUT} max-w-40`}
            value={config.titles[column] ?? ''}
            placeholder={names.base(column)}
            aria-label={t('ticketing.table.rename', { name: names.base(column) })}
            // cut by code points as the contract counts them (`maxLength` would count UTF-16 units)
            onChange={(event) =>
              onConfig({
                ...config,
                titles: retitle(config.titles, column, cutCodePoints(event.target.value, COLUMN_TITLE_MAX)),
              })
            }
            data-testid="table.columns.title"
          />
          {(['narrower', 'wider'] as const).map((change) => (
            <button
              key={change}
              type="button"
              className={SMALL}
              aria-label={t(`ticketing.table.${change}-named`, { name: names.column(column) })}
              onClick={() => {
                const now = config.widths[column] ?? WIDTH_DEFAULT;
                const next = clampWidth(now + (change === 'wider' ? WIDTH_STEP : -WIDTH_STEP));
                onConfig({ ...config, widths: { ...config.widths, [column]: next } });
              }}
              data-testid={`table.columns.${change}`}
            >
              {t(`ticketing.table.${change}`)}
            </button>
          ))}
        </>
      )}
    </div>
  );
}

/** Show, hide, move, size and rename the columns: a `Picker` of at most ten at a time, a search narrows them. */
function ColumnChooser({
  available,
  config,
  names,
  onConfig,
}: {
  readonly available: readonly string[];
  readonly config: TableConfig;
  readonly names: Names;
  readonly onConfig: (config: TableConfig) => void;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <div className="flex flex-col gap-2">
      <button
        type="button"
        className={`${BUTTON} self-start`}
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        data-testid="table.columns"
      >
        {t('ticketing.table.columns')}
      </button>
      {open && (
        <div className="flex flex-col gap-1 rounded border border-gray-200 p-2" data-testid="table.columns.list">
          <Picker
            items={available.map((column): ColumnChoice => ({ column, config, names, onConfig }))}
            getKey={choiceKey}
            text={choiceText}
            Row={ColumnChoiceRow}
            testId="table.columns.picker"
            label={t('ticketing.table.columns')}
            chosen={choiceShown}
          />
        </div>
      )}
    </div>
  );
}

/** One choice of an `OptionsFilter` (a row of its `Picker`). */
interface FilterChoice {
  readonly id: string;
  readonly label: string;
  readonly checked: boolean;
  readonly testId: string;
  readonly onToggle: (checked: boolean) => void;
}

const filterChosen = (item: FilterChoice): string | null => (item.checked ? item.label : null);

function FilterChoiceRow({ item }: RowProps<FilterChoice>) {
  return (
    <label className="flex min-h-11 items-center gap-2 text-sm">
      <input
        type="checkbox"
        className="h-5 w-5"
        checked={item.checked}
        onChange={(event) => item.onToggle(event.target.checked)}
        data-testid={`${item.testId}.option`}
        data-option={item.id}
      />
      {item.label}
    </label>
  );
}

/**
 * The options of a column filter: labels, the options of a choice field, the workgroups. They grow with the
 * organization, so they are a `Picker` (ADR-086): at most ten at a time, a search narrows them.
 */
function OptionsFilter({
  label,
  options,
  values,
  onChange,
  testId,
}: {
  readonly label: string;
  readonly options: readonly { readonly id: string; readonly label: string }[];
  readonly values: readonly string[];
  readonly onChange: (values: readonly string[]) => void;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const choices = options.map((option): FilterChoice => ({
    id: option.id,
    label: option.label,
    checked: values.includes(option.id),
    testId,
    onToggle: (checked) => onChange(checked ? [...values, option.id] : values.filter((id) => id !== option.id)),
  }));
  return (
    <FilterPopup label={label} chosen={values.length} testId={testId}>
      <Picker
        items={choices}
        getKey={(item) => item.id}
        text={(item) => item.label}
        Row={FilterChoiceRow}
        testId={`${testId}.picker`}
        label={t('ticketing.table.filter-named', { name: label })}
        chosen={filterChosen}
      />
    </FilterPopup>
  );
}

/** A filter's button ("All" or "N chosen") that opens its choices below it. */
function FilterPopup({
  label,
  chosen,
  testId,
  children,
}: {
  readonly label: string;
  readonly chosen: number;
  readonly testId: string;
  readonly children: ReactNode;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const state = chosen === 0 ? t('tickets.filter.any') : t('ticketing.table.chosen', { count: chosen });
  return (
    <div className="relative">
      {/* the accessible name starts with the visible text (WCAG 2.5.3 "Label in Name"), then names the column */}
      <button
        type="button"
        className={`${SMALL} w-full`}
        aria-expanded={open}
        aria-label={t('ticketing.table.filter-state', { state, name: label })}
        onClick={() => setOpen(!open)}
        data-testid={testId}
      >
        {state}
      </button>
      {open && (
        <div className="absolute z-10 mt-1 flex max-h-64 min-w-40 flex-col overflow-y-auto rounded border border-gray-300 bg-white p-2 shadow">
          {children}
        </div>
      )}
    </div>
  );
}

/**
 * The dashboard's label filter, in the table's header and above the list: the labels' own picker (`LabelPicker`, as
 * a task's labels are chosen: every label not archived and every chosen one – also archived, so it can be cleared –,
 * at most ten at a time with a search); the button says "All" or "N chosen" (`<testId>.picker.option` its choices).
 */
export function LabelFilter({
  label,
  labels,
  values,
  onChange,
  testId,
}: {
  readonly label: string;
  readonly labels: readonly Label[];
  readonly values: readonly string[];
  readonly onChange: (values: readonly string[]) => void;
  readonly testId: string;
}) {
  return (
    <FilterPopup label={label} chosen={values.length} testId={testId}>
      <LabelPicker labels={labels} chosen={values} onChange={onChange} disabled={false} testId={`${testId}.picker`} />
    </FilterPopup>
  );
}

/** The filter of one column in the header (module comment). */
function ColumnFilterInput({
  column,
  config,
  onConfig,
  tickets,
  onTickets,
  names,
  people,
  topics,
  labels,
  labelFilter,
  onLabelFilter,
  workgroups,
  search,
  onSearch,
  workgroupValues,
  onWorkgroups,
}: {
  readonly column: string;
  readonly config: TableConfig;
  readonly onConfig: (config: TableConfig) => void;
  readonly tickets: TicketFilterValues;
  readonly onTickets: (values: TicketFilterValues) => void;
  readonly names: Names;
  readonly people: readonly Person[];
  readonly topics: readonly { readonly id: string; readonly name: string }[];
  readonly labels: readonly Label[];
  readonly labelFilter: readonly string[];
  readonly onLabelFilter: (labels: readonly string[]) => void;
  /** The listed workgroups with their names (the choices of the workgroup column). */
  readonly workgroups: readonly { readonly id: string; readonly label: string }[];
  /** The dashboard's search, shown and set in the title column's header. */
  readonly search: string;
  readonly onSearch: (search: string) => void;
  /** The dashboard's chosen workgroups, shown and set in the workgroup column's header. */
  readonly workgroupValues: readonly string[];
  readonly onWorkgroups: (wgs: readonly string[]) => void;
}) {
  const { t } = useI18n();
  const rangeMode = useRangeMode();
  const name = names.column(column);
  const testId = `table.filter.${column}`;
  const current = config.filters.find((filter) => filter.column === column);
  const set = (filter: ColumnFilter) => onConfig({ ...config, filters: withFilter(config.filters, filter) });
  // the task state is filtered by the filter card's "Status" (the hub's `work_state`), one control for one job
  if (column === STATE_COLUMN) return null;
  // GitHub organisation and repository are the dashboard's own GitHub filters, the title column is its search (one
  // control per job; the dashboard leaves its controls out while these columns are shown, and a view keeps them as
  // `github_org`, `github_repo` and `search`)
  if (column === 'title') {
    return (
      <input
        type="search"
        className={INPUT}
        aria-label={t('ticketing.table.filter-named', { name })}
        value={search}
        onChange={(event) => onSearch(event.target.value)}
        data-testid={testId}
      />
    );
  }
  if (column === 'github_org' || column === 'github_repo') {
    const key = column === 'github_org' ? 'githubOrg' : 'githubRepo';
    return (
      <input
        type="search"
        className={INPUT}
        aria-label={t('ticketing.table.filter-named', { name })}
        value={tickets[key]}
        onChange={(event) => onTickets({ ...tickets, [key]: event.target.value })}
        data-testid={testId}
      />
    );
  }
  if (HUB_COLUMNS.has(column)) {
    const key = TICKET_OF[column]!;
    const options =
      column === 'status'
        ? STATUSES.map((value) => ({ value, label: t(`tickets.status.${value}`) }))
        : column === 'urgency'
          ? URGENCIES.map((value) => ({ value, label: t(`tickets.urgency.${value}`) }))
          : column === 'assignee'
            ? [
                { value: NONE, label: t('tickets.filter.none-person') },
                ...people.map((p) => ({ value: p.id, label: p.name })),
              ]
            : [
                { value: NONE, label: t('tickets.filter.none-topic') },
                ...topics.map((p) => ({ value: p.id, label: p.name })),
              ];
    return (
      <PickerSelect
        className={INPUT}
        label={t('ticketing.table.filter-named', { name })}
        options={[{ value: '', label: t('tickets.filter.any') }, ...options]}
        value={tickets[key]}
        onChange={(next) => onTickets({ ...tickets, [key]: next })}
        testId={testId}
      />
    );
  }
  const field = names.field(column);
  if (column === HANDLING_COLUMN) {
    // the overview's filter of the handling (ADR-1012), the same one as in its "More filters"
    return (
      <HandlingSelect
        filters={config.filters}
        onFilters={(filters) => onConfig({ ...config, filters: [...filters] })}
        className={INPUT}
        label={t('ticketing.table.filter-named', { name })}
        testId={testId}
      />
    );
  }
  if (column === 'labels') {
    // the dashboard's label filter (every chosen label), shared with the list
    return <LabelFilter label={name} labels={labels} values={labelFilter} onChange={onLabelFilter} testId={testId} />;
  }
  if (field?.type === 'single' || field?.type === 'multi') {
    return (
      <OptionsFilter
        label={name}
        options={field.options!.map((option) => ({ id: option.id, label: option.label }))}
        values={current?.kind === 'options' ? current.values : []}
        onChange={(values) => set({ column, kind: 'options', values })}
        testId={testId}
      />
    );
  }
  if (column === 'workgroup') {
    // the dashboard's choice of workgroups (one control: the select above is hidden while this column is shown)
    return (
      <OptionsFilter
        label={name}
        options={workgroups}
        values={workgroupValues}
        onChange={onWorkgroups}
        testId={testId}
      />
    );
  }
  // a range: the number and integer fields by number; creation, last activity and date fields by day
  const numbered = column === 'number' || field?.type === 'integer';
  if (numbered || column === 'created' || column === 'activity' || field?.type === 'date') {
    const range = current?.kind === 'range' ? current : { min: '', max: '' };
    const type = numbered ? 'number' : 'date';
    // a bound not of its form or a reversed range is marked here and narrows nothing (`checkRange`); a day outside the
    // hub's years as well while the hub evaluates the range (`useRangeMode`)
    const problem = current?.kind === 'range' ? checkRange(current, rangeMode).problem : null;
    return (
      <div className="flex flex-col gap-1">
        <div className="flex gap-1">
          {(['min', 'max'] as const).map((side) => (
            <input
              key={side}
              type={type}
              className={INPUT}
              aria-label={t(`ticketing.table.${side}-named`, { name })}
              aria-invalid={problem === side || problem === 'order' ? true : undefined}
              value={range[side]}
              onChange={(event) => set({ column, kind: 'range', ...range, [side]: event.target.value })}
              data-testid={`${testId}.${side}`}
            />
          ))}
        </div>
        {problem !== null && (
          <p className="text-xs text-red-800" role="alert" data-testid={`${testId}.invalid`} data-problem={problem}>
            {t(problem === 'order' ? 'ticketing.filters.range-reversed' : 'ticketing.filters.range-invalid')}
          </p>
        )}
      </div>
    );
  }
  if (field?.type === 'bool') {
    return (
      <select
        className={INPUT}
        aria-label={t('ticketing.table.filter-named', { name })}
        value={current?.kind === 'bool' ? current.value : ''}
        onChange={(event) =>
          event.target.value === ''
            ? onConfig({ ...config, filters: config.filters.filter((filter) => filter.column !== column) })
            : set({ column, kind: 'bool', value: event.target.value as 'yes' | 'no' | 'empty' })
        }
        data-testid={testId}
      >
        <option value="">{t('tickets.filter.any')}</option>
        <option value="yes">{t('ticketing.bool.yes')}</option>
        <option value="no">{t('ticketing.bool.no')}</option>
        <option value="empty">{t('ticketing.value.empty')}</option>
      </select>
    );
  }
  // every other column is a text field: a part of its text, any case
  return (
    <TextFilter
      label={t('ticketing.table.filter-named', { name })}
      value={current?.kind === 'text' ? current.text : ''}
      onChange={(text) => set({ column, kind: 'text', text })}
      testId={testId}
    />
  );
}

/**
 * The text filter of a column: the input keeps what is typed (also blanks alone, which set no filter – the stored set
 * filter would drop them and swallow a leading blank), the stored filter is only the set one; a filter changed elsewhere
 * (a view applied, a reset, a clear above) is shown again.
 */
function TextFilter({
  label,
  value,
  onChange,
  testId,
}: {
  readonly label: string;
  readonly value: string;
  readonly onChange: (text: string) => void;
  readonly testId: string;
}) {
  const [raw, setRaw] = useState(value);
  // the stored text this input expects after its own last change (state derived during render: no effect)
  const [expected, setExpected] = useState(value);
  if (value !== expected) {
    setExpected(value);
    setRaw(value);
  }
  return (
    <input
      type="search"
      className={INPUT}
      aria-label={label}
      value={raw}
      onChange={(event) => {
        const text = event.target.value;
        setRaw(text);
        setExpected(stripped(text) === '' ? '' : text);
        onChange(text);
      }}
      data-testid={testId}
    />
  );
}

/** An editor of one cell; `onDone` closes it. */
function CellEditor({
  row,
  column,
  field,
  value,
  people,
  topics,
  labels,
  wgs,
  onDone,
}: {
  readonly row: TaskRow;
  readonly column: string;
  readonly field: FieldDef | null;
  readonly value: CellValue;
  readonly people: readonly Person[];
  readonly topics: readonly { readonly id: string; readonly name: string }[];
  readonly labels: readonly Label[];
  readonly wgs: readonly string[];
  readonly onDone: () => void;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  // the value as the editor opened: the baseline of the user's change, kept while the live value moves on (a label
  // someone else sets meanwhile is no removal of the user's)
  const [initial] = useState<RawValue>(() =>
    field !== null
      ? rawOf(field, value ?? undefined)
      : column === 'labels'
        ? (value as readonly string[])
        : ((value as string | null) ?? ''),
  );
  const [raw, setRaw] = useState<RawValue>(initial);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const save = async () => {
    setBusy(true);
    setCode(null);
    try {
      // custom values and labels: the task's own current set is read first (`editTaskFields`), never assumed empty
      if (field !== null) {
        const next = inputValue(field, raw, value ?? undefined);
        if (field.unique === true && typeof next === 'string') {
          await checkUnique(app.tasks, { wgs, topic: row.topic_id!, field: field.id, value: next, task: row.task_id });
        }
        await editTaskFields(app.tasks, row, (set) => withValue(set, field.id, next));
      } else if (column === 'labels') {
        // only the user's additions and removals, applied to the task's fresh set: a label set meanwhile stays
        const [before, after] = [initial, raw] as (readonly string[])[];
        await editTaskFields(app.tasks, row, (set) => withLabelChanges(set, before!, after!));
      } else if (column === 'title' || column === 'github_repo') {
        // the task's own current sealed fields are read first (`editMeta`): the others are kept, never assumed empty
        const text = raw as string;
        await editMeta(app.tasks, row, (meta) => ({
          title: column === 'title' ? text : meta.title,
          description: meta.description,
          githubOrg: meta.github_org,
          githubRepo: column === 'github_repo' ? text : meta.github_repo,
        }));
      } else {
        const text = raw as string;
        const fields =
          column === 'status'
            ? { status: text as TaskStatus }
            : column === 'urgency'
              ? { urgency: text as Urgency }
              : column === 'assignee'
                ? { assignee_id: text === '' ? null : text }
                : { topic_id: text === '' ? null : text };
        // a task moved keeps its values: each unique text is checked against the target topic first
        if ('topic_id' in fields) await checkMove(app.tasks, row, fields.topic_id);
        await putFields(app.tasks, row, fields);
      }
      onDone();
    } catch (failure) {
      setCode(sendErrorCode(failure));
    } finally {
      setBusy(false);
    }
  };
  const choices =
    column === 'status'
      ? STATUSES.map((item) => ({ id: item, label: t(`tickets.status.${item}`) }))
      : column === 'urgency'
        ? URGENCIES.map((item) => ({ id: item, label: t(`tickets.urgency.${item}`) }))
        : column === 'assignee'
          ? [{ id: '', label: t('tickets.person.none') }, ...people.map((p) => ({ id: p.id, label: p.name }))]
          : column === 'topic'
            ? [{ id: '', label: t('tickets.topic.none') }, ...topics.map((p) => ({ id: p.id, label: p.name }))]
            : null;
  let input: ReactNode;
  if (field !== null) {
    input = (
      <FieldInput
        def={field}
        value={raw}
        held={value ?? undefined}
        onChange={setRaw}
        disabled={busy}
        id={id}
        testId="table.edit.input"
      />
    );
  } else if (column === 'labels') {
    input = (
      <LabelPicker
        labels={labels}
        chosen={raw as readonly string[]}
        onChange={setRaw}
        disabled={busy}
        testId="table.edit.labels"
      />
    );
  } else if (choices !== null) {
    input = (
      <PickerSelect
        id={id}
        className={INPUT}
        options={choices.map((choice) => ({ value: choice.id, label: choice.label }))}
        value={raw as string}
        disabled={busy}
        onChange={setRaw}
        testId="table.edit.input"
      />
    );
  } else {
    input = (
      <input
        id={id}
        className={INPUT}
        value={raw as string}
        disabled={busy}
        onChange={(event) => setRaw(event.target.value)}
        data-testid="table.edit.input"
      />
    );
  }
  return (
    <form
      className="flex flex-col gap-1"
      // the field's own check says why a value does not fit (the browser's would block silently on some phones)
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
      data-testid="table.edit"
    >
      {/* the label picker names its own group */}
      {column !== 'labels' && (
        <FieldLabel multi={field?.type === 'multi'} id={id} className="sr-only">
          {t('ticketing.table.edit-cell')}
        </FieldLabel>
      )}
      {input}
      <div className="flex gap-1">
        <button type="submit" className={SMALL} disabled={busy} data-testid="table.edit.save">
          {t('ticketing.value.save')}
        </button>
        <button type="button" className={SMALL} disabled={busy} onClick={onDone} data-testid="table.edit.cancel">
          {t('ticketing.value.cancel')}
        </button>
      </div>
      {code !== null && (
        <p className="text-xs text-red-800" role="alert" data-testid="table.edit.error" data-code={code}>
          {valueError(t, (failed) => error(failed).title, code)}
        </p>
      )}
    </form>
  );
}

/** The drag handle and keyboard control of a column's width. */
function Resizer({ width, onWidth }: { readonly width: number; readonly onWidth: (width: number) => void }) {
  const start = useRef<{ readonly x: number; readonly width: number } | null>(null);
  // a pointer handle on the column's edge; the keyboard and touch way are "Narrower"/"Wider" of the column chooser.
  // A drag ends with the pointer's release, its cancel (a touch taken over by the browser) or a lost capture.
  const end = () => {
    start.current = null;
  };
  return (
    <span
      aria-hidden="true"
      className="absolute right-0 top-0 h-full w-2 cursor-col-resize touch-none bg-transparent hover:bg-blue-200"
      onPointerDown={(event) => {
        start.current = { x: event.clientX, width };
        event.currentTarget.setPointerCapture?.(event.pointerId);
      }}
      onPointerMove={(event) => {
        if (start.current !== null) onWidth(clampWidth(start.current.width + event.clientX - start.current.x));
      }}
      onPointerUp={end}
      onPointerCancel={end}
      onLostPointerCapture={end}
      data-testid="table.resize"
    />
  );
}

export function TableView(props: TableViewProps) {
  const { org, orgs, wgs, listKey, search, githubOrg, githubRepo, config, onConfig, fields } = props;
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const directories = useDirectories(orgs);
  const topicsBy = useTopicsOf(orgs);
  const people = usePeopleOf(orgs);
  const logs = useStore(
    useMemo(() => selectLogs(orgs.join(',')), [orgs]),
    app.store,
  );
  const userId = useStore((state) => state.me.userId, app.store);
  const handlingOn = useStore(taskHandlingOn, app.store);
  // while the hub has work management on, the ranges over values it holds are the hub's (WM-25a): the parent put them
  // into the list key (`withTableQuery`), so they are applied here no more - unless they stay the browser's beside a
  // query at the bounds of a hub tree (`rangesSent` false) or day ranges while the reads do not name the browser's own
  // zone (`useRangeMode`); a range of a day the hub does not take narrows nothing
  const rangeMode = useRangeMode();
  const rangesSent = props.rangesSent ?? true;
  const now = useNow(true, 30_000);
  const [editing, setEditing] = useState<{ readonly task: string; readonly column: string } | null>(null);
  // the dashboard's own filters stand in their headers (hub filters, the search of the title column, the chosen
  // workgroups): a browser filter of those columns is never applied besides them
  const filters = useMemo(
    () => [
      ...labelFilters(props.labelFilter),
      ...config.filters.filter(
        (filter) =>
          !HUB_COLUMNS.has(filter.column) &&
          !DASHBOARD_COLUMNS.has(filter.column) &&
          !leftToHub(filter, rangeMode, rangesSent),
      ),
    ],
    [props.labelFilter, config.filters, rangeMode, rangesSent],
  );
  const filtersKey = JSON.stringify(filters);
  const wgsKey = JSON.stringify(wgs);
  // the same array while the workgroups are the same: a filter change reloads no workgroup (and keeps the pages
  // read so far)
  const listWgs = useMemo(() => JSON.parse(wgsKey) as string[], [wgsKey]);
  const query = useMemo(
    () => ({
      org,
      wgs: listWgs,
      state: listKey,
      search,
      githubOrg,
      githubRepo,
      columns: JSON.parse(filtersKey) as ColumnFilter[],
      query: props.query ?? null,
    }),
    [org, listWgs, listKey, search, githubOrg, githubRepo, filtersKey, props.query],
  );
  const view = useStore(
    useMemo(() => selectOverview(query), [query]),
    app.store,
  );
  useEffect(() => {
    void loadOverview(app.tasks, query.wgs, query.state);
  }, [app, query.wgs, query.state]);
  useLiveReload(app.store, () => void loadOverview(app.tasks, query.wgs, query.state, true));
  // a list only the hub can fill ("My tasks", a list by overview: `hubDecides`) loads again when a row of its
  // workgroups appears or changes its state, status, urgency or person, as the list and the board do (`TaskTable`)
  const selectSignature = useMemo(
    () => selectCountsSignature(hubDecides(listKey) ? listWgs.join(',') : ''),
    [listKey, listWgs],
  );
  const signature = useStore(selectSignature, app.store);
  const seenSignature = useRef(signature);
  useEffect(() => {
    if (signature === seenSignature.current) return;
    seenSignature.current = signature;
    void loadOverview(app.tasks, listWgs, listKey, true);
  }, [app, listWgs, listKey, signature]);
  const columnsKey = shownColumns(config, fields).join(',');
  // the chosen columns, and the task state as ring and word right after the title (the prototype's "Status"; the
  // page's own column, never chosen, moved or kept by a view: `STATE_COLUMN`)
  const columns = useMemo(() => withStateColumn(columnsKey === '' ? [] : columnsKey.split(',')), [columnsKey]);
  // the sealed values of every merged row: titles and task.meta, task.fields (bounded pages per workgroup, then each
  // row still unknown on its own, `loadTaskFields`)
  useEffect(() => {
    if (view.merged.length === 0) return;
    void titles(app.tasks, view.merged);
    void loadTaskFields(app.tasks, view.merged);
  }, [app, view.merged]);
  const filtering = clientFiltered(query);
  const scan = useSearchScan(app.tasks, query, view, filtering);
  const defs = useMemo(
    () => new Map(fields.map((field): [string, FieldDef] => [fieldColumn(field.id), field])),
    [fields],
  );
  const displayNames = config.titles;
  const names: Names = useMemo(() => {
    // a field column of another topic (or none) names no field: "Unknown field"
    const base = (column: string) =>
      defs.get(column)?.name ??
      (fieldOf(column) !== null ? t('ticketing.field.unknown') : t(`ticketing.column.${column}`));
    return {
      column: (column) => columnTitle(displayNames[column] ?? '') ?? base(column),
      base,
      person: (row, id) => personName(t, directories.get(row.org_id)!, id),
      topic: (row, id) => topicLabel(t, topicsBy.get(row.org_id)!, id),
      labels: (row, ids) =>
        ids
          .map(
            (id) =>
              props.labels.get(row.org_id)?.find((label) => label.id === id)?.name ?? t('ticketing.label.unknown'),
          )
          .join(', '),
      workgroup: (row) => directories.get(row.org_id)!.workgroups.get(row.wg_id) ?? t('tasks.wg.unnamed'),
      time: (value) => relativeTime(parseTime(value), { locale, timeZone: localTimeZone(), now }),
      field: (column) => defs.get(column) ?? null,
    };
  }, [defs, t, directories, topicsBy, props.labels, locale, now, displayNames]);
  const cells = useStore(
    useMemo(() => selectCells(view.rows, columns), [view.rows, columns]),
    app.store,
  );
  const sort = config.sort;
  const sorted = useMemo(() => {
    // the hub's order is the rows' order already
    if (sort === null || !columns.includes(sort.column) || hubOrder(sort) !== null) return view.rows;
    const index = columns.indexOf(sort.column);
    return sortRows(
      view.rows,
      (row) => sortKey(t, names, row, sort.column, cells.get(row.task_id)![index]!),
      sort.direction,
    );
  }, [view.rows, sort, columns, cells, names, t]);
  // "not unique" (ADR-455 section 2): a unique text column marks the loaded rows that hold one value (two writers at
  // the same moment); only while "Only not unique" is on or a unique field is being edited, the topic-wide scan runs
  // and marks as the agent tool counts – the same set as the list's (`useNotUnique`: per topic of the rows, every task
  // of it in the organization's readable workgroups, independent of the shown columns)
  const notUnique = config.notUnique;
  // an editor of a row or a column that left the table (a filter, a hidden column) is closed: it starts no scan
  const live =
    editing !== null && columns.includes(editing.column) && view.rows.some((row) => row.task_id === editing.task)
      ? editing
      : null;
  // state derived during render (no effect): the closed editor stays closed when its row or column comes back
  if (editing !== null && live === null) setEditing(null);
  const editingUnique = live !== null && names.field(live.column)?.unique === true;
  const { found: inTopic, complete: scannedAll } = useNotUnique(view.rows, notUnique || editingUnique);
  const doubled = useMemo(() => notUniqueTasks(inTopic), [inTopic]);
  const duplicates = useMemo(
    () =>
      new Map(
        columns.flatMap((column, index): [string, ReadonlySet<string>][] => {
          if (names.field(column)?.unique !== true) return [];
          const loaded = duplicateTasks(view.rows.map((row) => [row.task_id, cells.get(row.task_id)![index]]));
          return [[column, new Set([...loaded, ...(inTopic.get(fieldOf(column)!) ?? [])])]];
        }),
      ),
    [columns, names, cells, view.rows, inTopic],
  );
  // every loaded row that passes "Only not unique" (the tool's set, the same as the list's) – none is ever cut; the
  // page renders a window of at most `TABLE_ROWS` of them at a time
  const filtered = useMemo(
    () => (notUnique ? sorted.filter((row) => doubled.has(row.task_id)) : sorted),
    [sorted, notUnique, doubled],
  );
  // the rows whose labels and custom values are not known yet (not read, or locked): shown as loading, not as empty
  const unknown = useStore(
    useMemo(() => selectUnknown(view.rows), [view.rows]),
    app.store,
  );
  // the grouping (ADR-455 section 5a): every loaded row in its groups (the counts of all of them), each keeping the
  // table's order
  const group = props.group ?? null;
  const groupBy = group?.by ?? null;
  const groupKeys = useStore(
    useMemo(() => (groupBy === null ? noGroupKeys : selectGroupKeys(filtered, groupBy)), [groupBy, filtered]),
    app.store,
  );
  useOpenerPulls(filtered, groupBy === PERSON);
  const keyOf = (row: TaskRow) => groupKeys.get(row.task_id)!;
  const groups = group === null ? null : arranged(groupRows(filtered, group.by, keyOf, group.name), group);
  // by person: the tasks no group takes (their opener can never be known) are named above the table
  const unresolved = group === null ? [] : ungrouped(filtered, keyOf);
  // the entries in the order shown – one per group and task (a task with two labels is two entries), collapsed groups
  // have none – and the window of them rendered
  const entries = groupEntries(
    groups ?? [{ key: '', rows: filtered }],
    group?.collapsed ?? NO_COLLAPSED,
    (row) => row.task_id,
  );
  /** The group whose header has the focus: no move of the window takes it away. */
  const [held, setHeld] = useState<string | null>(null);
  // the browser's sort, and the groups (they count every row, ADR-455 section 5a), want every page: the table reads
  // them by itself, one at a time, until the last one or a failure (06-web.md section 12.4)
  const clientSort = sort !== null && hubOrder(sort) === null;
  /** The entries in the hub's order, where the table shows them in another one. */
  const places = useMemo(() => new Map(view.rows.map((row, index) => [row.task_id, index])), [view.rows]);
  const sent =
    clientSort || group !== null
      ? [...entries].sort((a, b) => places.get(a.row.task_id)! - places.get(b.row.task_id)!)
      : null;
  const reading = view.busy || scan.loading;
  const wanted =
    (clientSort || group !== null) && view.status === 'ready' && view.code === null && !reading ? view.binding : null;
  useEffect(() => {
    if (wanted !== null) void loadTasks(app.tasks, wanted, query.state, true);
  }, [app, wanted, query.state]);
  // the workgroups the dashboard offers, named as its select names them (the choices of the workgroup column's filter)
  const workgroupChoices = props.workgroupOptions;
  // the columns offered: the built-ins, the topic's fields that are not archived, and every column the table has – a
  // column of a field archived since stays offered, so it can be hidden, moved, renamed and sized
  const available = [
    ...new Set([
      ...BUILTIN_COLUMNS,
      // the handling (ADR-1012) while the hub has the feature on: a column of the overview, never of a saved view
      ...(handlingOn ? [HANDLING_COLUMN] : []),
      ...fields.filter((f) => f.archived !== true).map((f) => fieldColumn(f.id)),
      ...config.columns,
    ]),
  ];
  // the people a row's task may name: the members and agent accounts of its own organization (only asked for a row the
  // user writes: its log is known)
  const peopleOf = (row: TaskRow): Person[] =>
    assignablePeople(logs.get(row.org_id)!).map((id) => ({
      id,
      name: personName(t, directories.get(row.org_id)!, id),
    }));
  const canWrite = (row: TaskRow) => {
    const log: OrgState | undefined = logs.get(row.org_id);
    return userId !== null && log !== undefined && log.canWriteWg(userId, row.wg_id);
  };
  // the workgroups of the uniqueness check (only asked for a row the user writes: its log and user are known)
  const readable = (row: TaskRow) => readableWorkgroups(logs.get(row.org_id)!, userId!);
  const width = (column: string) => config.widths[column] ?? WIDTH_DEFAULT;
  const cycleSort = (column: string) => {
    const next =
      sort?.column !== column
        ? { column, direction: 'asc' as const }
        : sort.direction === 'asc'
          ? { column, direction: 'desc' as const }
          : null;
    onConfig({ ...config, sort: next });
  };
  /** One row of the table: its cells, each with its editor where the user may write the task. */
  const renderRow = ({ group: of, row }: GroupEntry<TaskRow>) => {
    const values = cells.get(row.task_id)!;
    const writer = canWrite(row);
    return (
      <tr
        key={row.task_id}
        // the design's row: a 1 px line between rows, the quiet hover tint of the list's rows
        className="border-b border-gray-200 align-top last:border-b-0 hover:bg-gray-50"
        data-testid="table.row"
        data-key={`${of}|${row.task_id}`}
        data-task={row.task_id}
      >
        {columns.map((column, index) => {
          const value = values[index] ?? null;
          const field = names.field(column);
          // labels and custom values not known: "loading" while not read yet, "locked" when they cannot be opened here;
          // no value, no hint, no edit
          const why = sealedColumn(column) ? unknown.get(row.task_id) : undefined;
          const pending = why !== undefined;
          const text =
            why === 'locked'
              ? t('ticketing.history.locked')
              : why === 'loading'
                ? t('ticketing.value.loading')
                : cellText(t, names, row, column, value);
          const hints = [
            ...(field !== null && value !== null ? valueHints(field, value as FieldValue) : []),
            ...(duplicates.get(column)?.has(row.task_id) === true ? ['duplicate'] : []),
          ];
          const edit = !pending && writer && (EDITABLE.has(column) || (field !== null && field.archived !== true));
          const open = live?.task === row.task_id && live.column === column;
          return (
            <td key={column} className="break-words px-1 py-1" data-testid="table.cell" data-column={column}>
              {open ? (
                <CellEditor
                  row={row}
                  column={column}
                  field={field}
                  value={value}
                  people={peopleOf(row)}
                  topics={topicsBy.get(row.org_id)!}
                  labels={props.labels.get(row.org_id) ?? []}
                  wgs={readable(row)}
                  onDone={() => setEditing(null)}
                />
              ) : (
                <div className="flex min-h-11 flex-wrap items-center gap-1">
                  {column === STATE_COLUMN ? (
                    // the task state as ring and word, the only status marker of the design (nothing while the hub
                    // names none: the client derives no state)
                    <WorkStateLabel task={row.task_id} testId="table.value" />
                  ) : column === 'title' || column === 'number' ? (
                    // the title as the prototype's table shows it: the medium text, the link underlined on hover
                    <Link
                      className="flex min-h-11 min-w-11 items-center font-medium text-gray-900 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700"
                      to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}?tab=details`}
                      data-testid="table.value"
                    >
                      {text}
                    </Link>
                  ) : (column === 'created' || column === 'activity') && value !== null ? (
                    // a time for people (ADR-796 C7): relative, the exact local time on request
                    <TimeLabel at={parseTime(value as string)} now={now} testId="table.value" />
                  ) : (
                    <span
                      data-testid="table.value"
                      data-pending={why}
                      title={why === 'locked' ? t('ticketing.custom.locked') : undefined}
                    >
                      {text}
                    </span>
                  )}
                  {hints.map((hint) => (
                    <span
                      key={hint}
                      className="rounded bg-amber-100 px-1 text-xs text-amber-900"
                      data-testid="table.hint"
                      data-hint={hint}
                    >
                      {t(`ticketing.hint.${hint}`)}
                    </span>
                  ))}
                  {edit && (
                    <button
                      type="button"
                      className="min-h-11 min-w-11 text-xs text-gray-600 underline"
                      aria-label={t('ticketing.table.edit-named', { name: names.column(column) })}
                      onClick={() => setEditing({ task: row.task_id, column })}
                      data-testid="table.edit.open"
                    >
                      {t('ticketing.value.edit')}
                    </button>
                  )}
                </div>
              )}
            </td>
          );
        })}
      </tr>
    );
  };
  const total = columns.reduce((sum, column) => sum + width(column), 0);
  // positioned: visually hidden labels of an editor (`sr-only`, absolute) stay inside the scrolling frame
  // the design's card around the table (radius 12, a 1 px line, the surface), as the list's card table
  const renderTable = (shown: readonly GroupEntry<TaskRow>[], { positions }: WindowRenderContext) => (
    <div
      className="relative w-full overflow-x-auto rounded-lg border border-gray-200 bg-white"
      data-testid="table.frame"
    >
      <table className="table-fixed border-collapse text-sm" style={{ width: total }} data-testid="table.grid">
        <colgroup>
          {columns.map((column) => (
            <col key={column} style={{ width: width(column) }} />
          ))}
        </colgroup>
        {/* the design's table head: on the card's surface, no tinted row, a 1 px line below, the small secondary text */}
        <thead className="bg-white">
          <tr>
            {columns.map((column) => {
              const direction = sort?.column === column ? sort.direction : null;
              return (
                <th
                  key={column}
                  scope="col"
                  className="relative border-b border-gray-200 px-2 text-left text-xs font-medium text-gray-600"
                  aria-sort={direction === null ? 'none' : direction === 'asc' ? 'ascending' : 'descending'}
                  data-testid="table.header"
                  data-column={column}
                >
                  <button
                    type="button"
                    // the head of the design's tables (`ResponsiveTable`): the sorted column in the darker text, the
                    // shared arrow beside its name
                    className={`flex min-h-11 w-full items-center gap-1 truncate rounded text-left hover:text-gray-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700${
                      direction === null ? '' : ' text-gray-900'
                    }`}
                    onClick={() => cycleSort(column)}
                    data-testid="table.sort"
                  >
                    <span className="truncate">{names.column(column)}</span>
                    <SortArrow direction={direction} />
                  </button>
                  <Resizer
                    width={width(column)}
                    onWidth={(next) => onConfig({ ...config, widths: { ...config.widths, [column]: next } })}
                  />
                </th>
              );
            })}
          </tr>
          <tr>
            {columns.map((column) => (
              <td key={column} className="border-b border-gray-200 px-1 py-1 align-top">
                <ColumnFilterInput
                  column={column}
                  config={config}
                  onConfig={onConfig}
                  tickets={props.tickets}
                  onTickets={props.onTickets}
                  names={names}
                  people={people}
                  topics={[...topicsBy.values()].flat()}
                  labels={[...props.labels.values()].flat()}
                  labelFilter={props.labelFilter}
                  onLabelFilter={props.onLabelFilter}
                  workgroups={workgroupChoices}
                  search={search}
                  onSearch={props.onSearch}
                  workgroupValues={props.workgroupFilter}
                  onWorkgroups={props.onWorkgroupFilter}
                />
                {duplicates.has(column) && (
                  <label className="flex min-h-11 items-center gap-1 text-xs">
                    <input
                      type="checkbox"
                      className="h-5 w-5"
                      checked={notUnique}
                      onChange={(event) => onConfig({ ...config, notUnique: event.target.checked })}
                      data-testid="table.filter.duplicates"
                    />
                    {t('ticketing.table.duplicates')}
                  </label>
                )}
              </td>
            ))}
          </tr>
        </thead>
        {groups === null ? (
          <tbody>{shown.map(renderRow)}</tbody>
        ) : (
          shownGroups(groups, shown, {
            atStart: positions.includes(1),
            atEnd: positions.includes(entries.length),
            held,
          }).map(({ key, rows: members }) => (
            <tbody key={key} data-testid="table.group" data-group={key}>
              <tr className="border-b border-gray-200 bg-gray-50">
                <th
                  scope="colgroup"
                  colSpan={columns.length}
                  className="px-1 text-left"
                  onFocus={() => setHeld(key)}
                  onBlur={() => setHeld(null)}
                >
                  <GroupHeader
                    group={key}
                    name={group!.name(key)}
                    count={members.length}
                    collapsed={group!.collapsed.includes(key)}
                    onToggle={() => group!.onToggle(key)}
                    person={group!.people?.counts.get(key) ?? null}
                    shown={openRows(members)}
                  />
                </th>
              </tr>
              {shown.filter((entry) => entry.group === key).map(renderRow)}
            </tbody>
          ))
        )}
      </table>
    </div>
  );
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="table" aria-busy={reading}>
      <ColumnChooser available={available} config={config} names={names} onConfig={onConfig} />
      <QueryLocked count={view.locked ?? 0} />
      {(notUnique || editingUnique) && scannedAll === false && (
        <p role="status" className="text-amber-800" data-testid="table.not-unique-unknown">
          {t('tasks.not-unique-unknown')}
        </p>
      )}
      {view.code !== null && (
        <div role="alert" className="flex items-center gap-2 text-red-800" data-testid="table.error">
          <span>{error(view.code).title}</span>
          <button
            type="button"
            className="min-h-11 underline"
            onClick={() => void loadOverview(app.tasks, view.failed, query.state)}
          >
            {t('tasks.reload')}
          </button>
        </div>
      )}
      {view.status === 'loading' && (
        <p className="text-gray-600" data-testid="table.loading">
          {t('tasks.loading')}
        </p>
      )}
      <UnresolvedOpeners rows={unresolved} />
      {/* above the rows: nothing stands below a table that reads on by itself */}
      {/* also when "Only not unique" leaves no row: the empty text offers the reset, as in the list */}
      {view.status === 'ready' && view.code === null && filtered.length === 0 && !scan.loading && (
        <div data-testid="table.empty">{props.empty}</div>
      )}
      {/* the loaded count once: while a browser filter searches, the search status names it */}
      {!filtering && (
        <p className="text-sm text-gray-700" data-testid="table.count">
          {t('ticketing.table.count', { loaded: formatNumber(view.merged.length, locale) })}
        </p>
      )}
      {filtering && view.status === 'ready' && view.code === null && <ScanStatus scan={scan} />}
      <WindowedList
        listId="tasks.overview"
        items={entries}
        {...(sent !== null && { sent })}
        loaded={view.merged.length}
        // the rows of the filters: the hub names no number of them (KONZEPT E-101)
        uncounted
        getKey={entryKey}
        newest="start"
        page={PAGE_SIZE}
        maxRows={TABLE_ROWS}
        testId="table.rows"
        // the head holds the filters: it stands also when they leave no row
        frame
        // while every group is collapsed there is no row to read on for
        hasMore={view.binding !== null && (entries.length > 0 || groups === null || groups.length === 0)}
        loading={reading}
        failed={view.code !== null}
        onLoadMore={() => void loadOverviewMore(app.tasks, query)}
        renderWindow={renderTable}
      />
    </div>
  );
}
