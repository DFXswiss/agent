// The state of a full task list in its address (ADR-796 C4 and C5): every filter with closed values or IDs under its
// own key in the query, the order as `?sort=`, the search text in the fragment (`#q=`, which a browser never sends:
// D-796-4) – the parts of the address `core/calm/query.ts` computes, as the sub-page shell reads and writes them
// (`ui/calm/useQuery.ts`). The shell writes one key per change; a task list also writes several at once (a saved view
// applied, "Reset", the ticket filters), so it has this writer of its own. Free texts that are sealed content (the
// GitHub organisation and repository, the text filters of the table's columns) never stand in the address: they stay
// in the page's state.
import { useCallback, useMemo, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { readAddress, SORT_KEY, withAddress } from '../../../core/calm/query';
import { COARSE, ORDERS, type Order, OVERVIEWS } from '../../../core/tasks/filters';
import { TASK_STATES } from '../../../core/tasks/countdown';
import { STATUSES, URGENCIES } from '../../../core/tasks/tickets';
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
