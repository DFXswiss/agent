// How "My subscriptions" presents the hub's figures (`summary.ts`, ADR-091) as calm pages (ADR-796): the figures the
// overview `/subscriptions` opens with and where its former addresses of the list lead (`movedToList`), and for the list
// `/subscriptions/all` its orders (`inOrder`) and what one subscription says in a word about whether it can be used.
// Only presentation: every share, count and time is the hub's, also which subscriptions ask their owner to act
// (`waiting`, the hub's `owner_requests`).
import {
  asksOwner,
  byName,
  LOGIN_PARAM,
  ownerAsks,
  sharedOrg,
  type SubscriptionRow,
  unverifiable,
} from './subscriptions';
import { type Entry, type Orders, type Section, SORT_ORDERS, sorted, type SortOrder, type Variant } from './summary';

/** Every subscription of the page, the least free first (the hub's order `least-free`; within one rank by name). */
export function leastFreeFirst(entries: ReadonlyMap<string, Entry>, variant: Variant): Entry[] {
  return sorted(entries, [...entries.keys()], 'least-free', variant.orders);
}

/** The subscriptions that ask their owner to act, the least free first (`leastFreeFirst`): the entries of the page
 *  whose key the hub names in `asking` (`Summary.asking`, its `owner_requests`) – a key of a record the page has not
 *  listed (yet) is left out, as `entries` leaves it out. The figure "Action needed" counts them and the list "Waiting for
 *  your login or check" shows them. An older hub names none (`asking` null): then the entries whose status asks
 *  (`asksOwner`). One rule with the line of every category of the full list and "Needs your decision" (`ownerAsks`). */
export function waiting(
  entries: ReadonlyMap<string, Entry>,
  variant: Variant,
  asking: readonly string[] | null,
): Entry[] {
  const asks = ownerAsks(asking);
  return leastFreeFirst(entries, variant).filter((entry) => asks(entry.row));
}

/**
 * What a subscription says about its use in one word: `unverifiable` (never usable, ADR-082 section 9.14), `needs`
 * (it asks its owner for a login or a check – by its status (the hub's `need`; a token file's from its
 * readability), also with a figure: one the provider refused has the figure 0 % until a new login or, for a further
 * record whose block is not confirmed, until a reading or an answered request shows its current version works, the
 * own subscription only once it has a reading –, or it has no figure and the platform renews its login), `view` (only
 * to look at: never "usable", it shows what is left), `no-data` or `not-measured` (no figure otherwise: with counted
 * windows, or none yet), else `usable` or `unusable` by the hub's figure.
 */
export type RowState = 'unverifiable' | 'view' | 'needs' | 'no-data' | 'not-measured' | 'usable' | 'unusable';

export function rowState({ row, account }: Entry): RowState {
  if (unverifiable(row)) return 'unverifiable';
  if (asksOwner(row.status)) return 'needs';
  if (account.figure === null) {
    if (row.need !== null) return 'needs';
    return account.factors.length > 0 ? 'no-data' : 'not-measured';
  }
  if (account.category === 'view') return 'view';
  return account.figure.usable ? 'usable' : 'unusable';
}

/** The login a row offers: `check` or `login` for one that asks its owner (a record or the second agent program's own
 *  login: a token file is replaced by the operator on the device), `login` for a further subscription that holds no
 *  token, else none. */
export function rowAction(row: SubscriptionRow): 'login' | 'check' | null {
  if (row.source !== 'record' && row.source !== 'program') return null;
  if (asksOwner(row.status)) return row.status === 'check_needed' ? 'check' : 'login';
  return row.status === 'not_logged_in' && !row.primary ? 'login' : null;
}

/** The figures the page opens with. */
export interface OverviewCounts {
  /** Every subscription the page lists. */
  readonly all: number;
  /** The total of "DFX Workspace" (the subscriptions sessions may use), null when the page has none. */
  readonly workspace: Section | null;
  /** How many subscriptions are only to look at. */
  readonly view: number;
  /** How many ask their owner to act (a login or a check for humans): the entries of `waiting`. */
  readonly asking: number;
}

/** Whether the figures carry a warning the page already shows in red: no subscription of "DFX Workspace" usable now,
 *  or one that asks its owner to act (the tone `bad` of "Usable now" and "Action needed"; no threshold of its own). It
 *  opens the collapsible sections of the subscriptions by themselves (`core/calm/collapse.ts`). */
export function countsNeedAttention(counts: OverviewCounts): boolean {
  const { workspace } = counts;
  return (workspace !== null && workspace.counted > 0 && workspace.usable === 0) || counts.asking > 0;
}

/** The figures of the overview `/subscriptions`, which reads no list: from the hub's summary alone, whose
 *  `subscriptions` and totals name every subscription and are never cut. `requests`: the hub's number of the ones that
 *  wait for the reader (`useOverviewRead`). */
export const hubCounts = (variant: Variant, requests: number): OverviewCounts => ({
  all: variant.accounts.length,
  workspace: variant.sections.find((section) => section.category === 'workspace') ?? null,
  view: variant.sections.find((section) => section.category === 'view')?.parts.length ?? 0,
  asking: requests,
});

/** Where the ones that wait for the reader stand: `own` on the list `/subscriptions/all`, `orgs`: some on the page of
 *  the organizations (`/subscriptions/orgs`). */
export interface WaitingPlaces {
  readonly own: number;
  readonly orgs: boolean;
}

/**
 * Where the subscriptions that wait for the reader stand, from the hub's figures alone: `total`, its
 * `subscription_requests` (the own ones and, for an admin, those of the organizations), and `asking`, the own ones of
 * its summary (`owner_requests`; null while it is not read or names none). For an `admin` a total beyond the own ones
 * says that an organization's wait. Before the summary is read (`settled` false) nothing is said of them; when it
 * failed, both places are named, so nothing that waits goes unseen. For everybody else every waiting one is an own one:
 * the total, or the summary's while the total is not read or names none (the two are read at different moments).
 */
export function waitingPlaces(
  total: number,
  asking: readonly string[] | null,
  admin: boolean,
  settled: boolean,
): WaitingPlaces {
  if (!admin) return { own: total > 0 ? total : (asking?.length ?? 0), orgs: false };
  if (asking !== null) return { own: asking.length, orgs: total > asking.length };
  return settled ? { own: total, orgs: total > 0 } : { own: 0, orgs: false };
}

/** The keys of the address that named something of the list while it stood on `/subscriptions`: a login to open, the
 *  waiting ones, the order and the opened list. */
const LIST_KEYS: readonly string[] = [LOGIN_PARAM, 'waiting', 'sort', 'list'];

/**
 * Where an address of `/subscriptions` of before leads that names something of the list (`LIST_KEYS`): the list on its
 * own page with every parameter it reads (`login`, `waiting`, `sort`, `fable`, …); `list` and `charts`, which only
 * opened a part of the former page, are dropped. Null for every other address: the overview itself, also with
 * `?charts=1` (the charts are always open) and `?fable=1`.
 */
export function movedToList(search: URLSearchParams): string | null {
  if (!LIST_KEYS.some((key) => search.has(key))) return null;
  const kept = new URLSearchParams(search);
  kept.delete('list');
  kept.delete('charts');
  const query = kept.toString();
  return `/subscriptions/all${query === '' ? '' : `?${query}`}`;
}

/** The orders of "Sort by" on `/subscriptions/all`: the ones of the hub and the alphabetical one (`SORT_ORDERS`), and
 *  the ones the heads of the former table gave: the most left first, the next reset or release first, by the state. */
export type ListOrder = SortOrder | 'most-free' | 'reset' | 'state';
export const LIST_ORDERS: readonly ListOrder[] = [...SORT_ORDERS, 'most-free', 'reset', 'state'];
/** The same of the waiting ones: the hub's "least free first" without a choice. */
export const WAITING_ORDERS: readonly ListOrder[] = [
  'least-free',
  'name',
  'usable-again',
  'most-free',
  'reset',
  'state',
];

/**
 * The entries in `order` (sorting only, none is left out; within one place by name, `byName`). In every order the own
 * subscriptions come first, then those of other owners by the organization they are usable through and the operator's
 * pool last (`sharedOrg`), as the agent tool lists them (ADR-703, `subscriptions-parity.test.tsx`). The figures and times
 * an order uses are the hub's, one without a figure or a time last. `label`: the state of a row in words.
 */
export function inOrder(
  entries: readonly Entry[],
  order: ListOrder,
  orders: Orders,
  label: (entry: Entry) => string,
  locale: string,
): Entry[] {
  const last = Number.POSITIVE_INFINITY;
  const rank = (ranks: ReadonlyMap<string, number>) => (entry: Entry) => ranks.get(entry.account.key) ?? last;
  const by = (value: (entry: Entry) => number) => (a: Entry, b: Entry) => {
    const [left, right] = [value(a), value(b)];
    return left === right ? byName(a.row, b.row) : left - right;
  };
  // the own ones '', a shared one its organization's ID, the pool's after every ID
  const owner = ({ row }: Entry) => (row.source === 'shared' ? (sharedOrg(row) ?? '~') : '');
  const compare: Readonly<Record<ListOrder, (a: Entry, b: Entry) => number>> = {
    name: (a, b) => byName(a.row, b.row),
    'least-free': by(rank(orders.leastFree)),
    'usable-again': by(rank(orders.usableAgain)),
    // the hub's rank the other way round; one without a figure stays last
    'most-free': by((entry) =>
      entry.account.figure === null ? last : -(orders.leastFree.get(entry.account.key) ?? 0),
    ),
    reset: by((entry) => entry.account.figure?.at ?? last),
    state: (a, b) => label(a).localeCompare(label(b), locale) || byName(a.row, b.row),
  };
  return [...entries].sort((a, b) => {
    const [left, right] = [owner(a), owner(b)];
    return left === right ? compare[order](a, b) : left < right ? -1 : 1;
  });
}

export function overviewCounts(
  entries: ReadonlyMap<string, Entry>,
  variant: Variant,
  asking: readonly string[] | null,
): OverviewCounts {
  const listed = (section: Section) => section.parts.filter((part) => entries.has(part.key)).length;
  const view = variant.sections.find((section) => section.category === 'view');
  return {
    all: entries.size,
    workspace: variant.sections.find((section) => section.category === 'workspace') ?? null,
    view: view === undefined ? 0 : listed(view),
    asking: waiting(entries, variant, asking).length,
  };
}
