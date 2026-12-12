// The state of a full task list in its address (ADR-796 C4 and C5): every filter with closed values or IDs under its
// own key in the query, the order as `?sort=`, the search text in the fragment (`#q=`, which a browser never sends:
// D-796-4) – the parts of the address `core/calm/query.ts` computes, as the sub-page shell reads and writes them
// (`ui/calm/useQuery.ts`). The shell writes one key per change; a task list also writes several at once (a saved view
// applied, "Reset", the ticket filters), so it has this writer of its own. The table's column filters with closed
// values stand in the query as well, one parameter per column (`f.<column>`, `columnParam`). Free texts that are
// sealed content (the GitHub organisation and repository, the text filters of the table's columns) never stand in the
// address: they stay in the page's state.
import { useCallback, useMemo, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { readAddress, SORT_KEY, withAddress } from '../../../core/calm/query';
import { isUuid7 } from '../../../core/encoding/ids';
import { COARSE, ORDERS, type Order, OVERVIEWS } from '../../../core/tasks/filters';
import { TASK_STATES } from '../../../core/tasks/countdown';
import { checkRange, type ColumnFilter, fieldOf } from '../../../core/tasks/table';
import { STATUSES, URGENCIES } from '../../../core/tasks/tickets';
import { RANGE_COLUMNS } from '../../../core/tasks/views';
import type { TicketFilterValues } from './TicketFilters';

/** Changes of the address: null or '' removes a key, every key not named stays. */
export type AddressChanges = Readonly<Record<string, string | null>>;

/** The value that says "set" for a filter that is a switch ("My tasks", "Only open tasks", the capture form). */
export const YES = '1';
/** "Only open tasks" switched off where the address opens the list with it (`?group=person`). */
export const NO = '0';

/** The keys of the hub filters of a task list in the address, as the hub's query names them. */
export const STATE = 'state';
export const STATUS = 'status';
export const URGENCY = 'urgency';
export const OVERVIEW = 'overview';
export const ASSIGNEE = 'assignee';
export const TOPIC = 'topic';
/** The ticket filters the address holds (the GitHub organisation and repository are sealed free texts). */
export const TICKET_KEYS = [OVERVIEW, STATUS, URGENCY, ASSIGNEE, TOPIC] as const;

/** `value` when it is one of the closed `values`, else '' (an address may carry anything). */
export const oneOf = (values: readonly string[], value: string): string => (values.includes(value) ? value : '');

/** The IDs of a key that holds several (organizations, workgroups of a saved view), separated by commas. */
export const idsOf = (value: string): readonly string[] => value.split(',').filter((id) => id !== '');

const OVERVIEW_VALUES: readonly string[] = [...OVERVIEWS, ...COARSE];

/** The task state the address names, or null. */
export const stateOf = (values: Readonly<Record<string, string>>): string | null =>
  oneOf(TASK_STATES, values[STATE]!) || null;

/** The order the address names (`?sort=`), the latest activity by default. */
export const orderOf = (values: Readonly<Record<string, string>>): Order =>
  (oneOf(ORDERS, values[SORT_KEY]!) || ORDERS[0]) as Order;

/** The ticket filters of the address with the sealed free texts `github` of the page's state. */
export function ticketsOf(
  values: Readonly<Record<string, string>>,
  github: Pick<TicketFilterValues, 'githubOrg' | 'githubRepo'>,
): TicketFilterValues {
  return {
    overview: oneOf(OVERVIEW_VALUES, values[OVERVIEW]!),
    status: oneOf(STATUSES, values[STATUS]!),
    urgency: oneOf(URGENCIES, values[URGENCY]!),
    assignee: values[ASSIGNEE]!,
    topic: values[TOPIC]!,
    githubOrg: github.githubOrg,
    githubRepo: github.githubRepo,
  };
}

/** The ticket filters as changes of the address. */
export const ticketChanges = (tickets: TicketFilterValues): AddressChanges => ({
  [OVERVIEW]: tickets.overview,
  [STATUS]: tickets.status,
  [URGENCY]: tickets.urgency,
  [ASSIGNEE]: tickets.assignee,
  [TOPIC]: tickets.topic,
});

/** Whether the ticket filters `tickets` differ from what the address holds (a change of a sealed free text alone
 *  leaves the address as it is). */
export const ticketsDiffer = (values: Readonly<Record<string, string>>, tickets: TicketFilterValues): boolean =>
  TICKET_KEYS.some((key) => tickets[key] !== values[key]);

/** The keys of the chosen labels (IDs, separated by commas) and of "Only not unique". */
export const LABELS = 'labels';
export const NOT_UNIQUE = 'not_unique';
/** The prefix of the key of a column filter of the table: `f.<column>`, one parameter per column. */
export const COLUMN_PREFIX = 'f.';
const RANGE_MARK = '..';
const BOOLS: readonly string[] = ['yes', 'no', 'empty'];

/**
 * The value of a column filter of the table in the address, or null for one that stays in the page's state. A filter
 * with closed values goes into the address: chosen options (their IDs, separated by commas), a range whose bounds
 * are valid (`<min>..<max>`: whole numbers or days `YYYY-MM-DD`, an open side empty) and yes / no / empty. A text
 * filter is sealed content, and a range with a bound that is not valid yet is text a person is still typing: neither
 * ever stands in the address.
 */
export function columnParam(filter: ColumnFilter): string | null {
  switch (filter.kind) {
    case 'options':
      return filter.values.length > 0 && filter.values.every(isUuid7) ? filter.values.join(',') : null;
    case 'range': {
      const { bounds } = checkRange(filter);
      return bounds === null ? null : `${bounds[0]}${RANGE_MARK}${bounds[1]}`;
    }
    case 'bool':
      return filter.value;
    default:
      return null;
  }
}

/** The column filter the address names for `column` with `value` (`columnParam`'s inverse); null for anything else –
 *  an address may carry anything, and only closed values of a column that can hold them become a filter. */
export function columnFilterOf(column: string, value: string): ColumnFilter | null {
  const field = isUuid7(fieldOf(column));
  if (!field && !RANGE_COLUMNS.has(column)) return null;
  if (field && BOOLS.includes(value)) return { column, kind: 'bool', value: value as 'yes' | 'no' | 'empty' };
  const mark = value.indexOf(RANGE_MARK);
  if (mark >= 0) {
    const range = {
      column,
      kind: 'range',
      min: value.slice(0, mark),
      max: value.slice(mark + RANGE_MARK.length),
    } as const;
    return checkRange(range).bounds === null ? null : range;
  }
  const values = value.split(',');
  return field && values.every(isUuid7) ? { column, kind: 'options', values } : null;
}

/** The column filters among the values of an address (the keys `f.<column>`), in the order of the address. */
export const columnFiltersOf = (values: Readonly<Record<string, string>>): ColumnFilter[] =>
  Object.entries(values).flatMap(([key, value]) =>
    key.startsWith(COLUMN_PREFIX) ? (columnFilterOf(key.slice(COLUMN_PREFIX.length), value) ?? []) : [],
  );

/**
 * The filters of the table as changes of the address `values`: "Only not unique", every column filter with closed
 * values under its key, and every other column key of the address removed (its filter was cleared, or became text).
 */
export function tableChanges(
  values: Readonly<Record<string, string>>,
  filters: readonly ColumnFilter[],
  notUnique: boolean,
): AddressChanges {
  const cleared = Object.keys(values).filter((key) => key.startsWith(COLUMN_PREFIX));
  const set = filters.flatMap((filter): [string, string][] => {
    const value = columnParam(filter);
    return value === null ? [] : [[`${COLUMN_PREFIX}${filter.column}`, value]];
  });
  return {
    [NOT_UNIQUE]: notUnique ? YES : null,
    ...Object.fromEntries(cleared.map((key) => [key, null])),
    ...Object.fromEntries(set),
  };
}

/** Whether `changes` would change the address that holds `values`. */
export const changesAddress = (values: Readonly<Record<string, string>>, changes: AddressChanges): boolean =>
  Object.entries(changes).some(([key, value]) => (value ?? '') !== (values[key] ?? ''));

/** The column filters the query of the address carries: every key `f.<column>` with its value. */
export function useColumnParams(): Readonly<Record<string, string>> {
  const { search } = useLocation();
  return useMemo(
    () => Object.fromEntries([...new URLSearchParams(search)].filter(([key]) => key.startsWith(COLUMN_PREFIX))),
    [search],
  );
}

/** The sealed free texts of the ticket filters, kept in the page's state. */
export type GithubFilters = Pick<TicketFilterValues, 'githubOrg' | 'githubRepo'>;
export const NO_GITHUB: GithubFilters = { githubOrg: '', githubRepo: '' };

/**
 * The ticket filters of a task list whose address holds `values`: the hub's filters from the address, the GitHub
 * organisation and repository from the page's state. `setTickets` takes a change of either (one change of the address
 * at most); `setGithub` sets the free texts alone, for a caller that changes the address itself in the same step.
 */
export function useAddressTickets(
  values: Readonly<Record<string, string>>,
  write: (changes: AddressChanges) => void,
): {
  readonly tickets: TicketFilterValues;
  readonly setTickets: (next: TicketFilterValues) => void;
  readonly setGithub: (next: GithubFilters) => void;
} {
  const [github, setGithub] = useState(NO_GITHUB);
  const tickets = useMemo(() => ticketsOf(values, github), [values, github]);
  const setTickets = (next: TicketFilterValues) => {
    setGithub({ githubOrg: next.githubOrg, githubRepo: next.githubRepo });
    if (ticketsDiffer(values, next)) write(ticketChanges(next));
  };
  return { tickets, setTickets, setGithub };
}

/**
 * How a change reaches the address: `replace` (the default) replaces the history entry and is applied at once, as the
 * shell's changes are (`useQuery.ts`: the address is the state of controlled inputs); `push` adds an entry instead,
 * for a step "back" should undo (a saved view); `effect` replaces the entry from an effect, where React allows no
 * synchronous update.
 */
export type WriteMode = 'replace' | 'push' | 'effect';

/** The value of each of `keys` in the address ('' when it is not set; `keys` a stable array) and the writer of
 *  changes to it. */
export function useListAddress(
  keys: readonly string[],
): readonly [Readonly<Record<string, string>>, (changes: AddressChanges, mode?: WriteMode) => void] {
  const { search, hash } = useLocation();
  const navigate = useNavigate();
  const values = useMemo(() => readAddress({ search, hash }, keys), [search, hash, keys]);
  const write = useCallback(
    (changes: AddressChanges, mode: WriteMode = 'replace') =>
      void navigate(withAddress({ search, hash }, changes), { replace: mode !== 'push', flushSync: mode !== 'effect' }),
    [search, hash, navigate],
  );
  return [values, write];
}
