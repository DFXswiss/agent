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
 * (it asks its owner for a login or a check – by its status (the hub's `need`), also with a figure: one the provider
 * refused has the figure 0 % until a new login or, for a further record whose block is not confirmed, until a reading or
 * an answered request shows its current version works, the own subscription only once it has a reading –, or it has no
 * figure and the platform renews its login; also one of another owner, whose owner has to log it in, and every one with
 * a refused reading, `entries` of `summary.ts`), `view` (only to look at: never "usable", it shows what is left),
 * `no-data` or `failed` (no figure otherwise: with a reading, or without one - then its measurement failed; one with a
 * reading is never `failed`, also while `account.failure` says that a later measurement failed), else `usable` or
 * `unusable` by the hub's figure.
 */
export type RowState = 'unverifiable' | 'view' | 'needs' | 'no-data' | 'failed' | 'usable' | 'unusable';

export function rowState({ row, account }: Entry): RowState {
  if (unverifiable(row)) return 'unverifiable';
  if (asksOwner(row.status)) return 'needs';
  if (account.figure === null) {
    if (row.need !== null) return 'needs';
    return account.factors.length > 0 || account.measuredAt !== null ? 'no-data' : 'failed';
  }
  if (account.category === 'view') return 'view';
  return account.figure.usable ? 'usable' : 'unusable';
}

/** Whether a row says that and why its measurement failed (`account.failure`): one without a reading, also one that
 * asks for a login or counts 0 % beside it, and one whose newest measurement failed after its reading, beside that
 * reading and its age; never one that does not verify, of which the page shows nothing else. It is a line of the row
 * only: its state (`rowState`) and every count go by the reading. */
export const measurementFailed = (entry: Entry): boolean =>
  !unverifiable(entry.row) && (entry.account.failure !== null || rowState(entry) === 'failed');

/** The login a row offers: `check` or `login` for one that asks its owner (an own record), `login` for a further
 *  subscription that holds no token, else none. */
export function rowAction(row: SubscriptionRow): 'login' | 'check' | null {
  if (row.source !== 'record') return null;
  if (asksOwner(row.status)) return row.status === 'check_needed' ? 'check' : 'login';
  return row.status === 'not_logged_in' && !row.primary ? 'login' : null;
}

/** The hub's totals of "DFX Workspace" (the subscriptions sessions may use), null when the user has none. */
export const workspaceOf = (variant: Variant): Section | null =>
  variant.sections.find((section) => section.category === 'workspace') ?? null;

/** How many subscriptions wait for the reader, each number the hub's own and none derived from another one: `own` the
 *  reader's (the `count` of `owner_requests` of the summary, `Summary.requests`; their place is `/subscriptions/all`),
 *  `orgs` those of the organizations the reader is an admin of (`org_subscription_requests` of `GET
 *  /v1/me/attention/summary`; their place is `/subscriptions/orgs`). Null: not known - not read (yet), the read failed or
 *  an older hub names none. Then no page names a number or a warning, and the way there is a plain link. */
export interface WaitingPlaces {
  readonly own: number | null;
  readonly orgs: number | null;
}

/** Whether the figures carry a warning the page already shows in red: no subscription of "DFX Workspace" usable now,
 *  or one that waits for the reader (the tone `bad` of "Usable now" and "Action needed"; no threshold of its own). It
 *  opens the collapsible sections of the subscriptions by themselves (`core/calm/collapse.ts`). */
export function countsNeedAttention(
  workspace: Pick<Section, 'counted' | 'usable'> | null,
  { own, orgs }: WaitingPlaces,
): boolean {
  const none = workspace !== null && workspace.counted > 0 && workspace.usable === 0;
  return none || (own ?? 0) > 0 || (orgs ?? 0) > 0;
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
 *  the ones the heads of the former table gave: the most left first, the next reset or release first, by the state, and
 *  the names, the resets and the states the other way round (`-desc`, a second click there). */
export type ListOrder = SortOrder | 'most-free' | 'reset' | 'state' | 'name-desc' | 'reset-desc' | 'state-desc';
const TABLE_ORDERS: readonly ListOrder[] = ['most-free', 'reset', 'state', 'name-desc', 'reset-desc', 'state-desc'];
export const LIST_ORDERS: readonly ListOrder[] = [...SORT_ORDERS, ...TABLE_ORDERS];
/** The same of the waiting ones: the hub's "least free first" without a choice. */
export const WAITING_ORDERS: readonly ListOrder[] = ['least-free', 'name', 'usable-again', ...TABLE_ORDERS];

/** A row of the list: with the hub's figures, or without them (`unfigured`). */
export type Listing = Entry | { readonly row: SubscriptionRow; readonly account: null };

/** The own subscriptions first, then those of other owners by the organization they are usable through, the operator's
 *  pool last (`sharedOrg`): the own ones '', a shared one its organization's ID, the pool's after every ID. */
function byOwner(a: SubscriptionRow, b: SubscriptionRow): number {
  const owner = (row: SubscriptionRow) => (row.source === 'shared' ? (sharedOrg(row) ?? '~') : '');
  const [left, right] = [owner(a), owner(b)];
  return left === right ? 0 : left < right ? -1 : 1;
}

/** The order "alphabetical" of the list (`inOrder`), the one that needs no figures. */
export const alphabetical = (a: SubscriptionRow, b: SubscriptionRow): number => byOwner(a, b) || byName(a, b);

/**
 * The rows in `order` (sorting only, none is left out; within one place by name, `byName`). In every order the own
 * subscriptions come first, then those of other owners (`byOwner`), as the agent tool lists them (ADR-703,
 * `subscriptions-parity.test.tsx`). The figures and times an order uses are the hub's, one without a figure or a time
 * last. `label`: the state of a row in words.
 */
export function inOrder<T extends Listing>(
  entries: readonly T[],
  order: ListOrder,
  orders: Orders,
  label: (entry: T) => string,
  locale: string,
): T[] {
  const last = Number.POSITIVE_INFINITY;
  const rank = (ranks: ReadonlyMap<string, number>) => (entry: T) => ranks.get(entry.row.key) ?? last;
  const by = (value: (entry: T) => number) => (a: T, b: T) => {
    const [left, right] = [value(a), value(b)];
    return left === right ? byName(a.row, b.row) : left - right;
  };
  const figure = (entry: T) => entry.account?.figure ?? null;
  const compare: Readonly<Record<ListOrder, (a: T, b: T) => number>> = {
    name: (a, b) => byName(a.row, b.row),
    'least-free': by(rank(orders.leastFree)),
    'usable-again': by(rank(orders.usableAgain)),
    // the hub's rank the other way round; one without a figure stays last
    'most-free': by((entry) => (figure(entry) === null ? last : -(orders.leastFree.get(entry.row.key) ?? 0))),
    reset: by((entry) => figure(entry)?.at ?? last),
    state: (a, b) => label(a).localeCompare(label(b), locale) || byName(a.row, b.row),
    // the user's own subscription stays first and one without a time last, as in the order they turn round
    'name-desc': (a, b) => Number(b.row.primary) - Number(a.row.primary) || byName(b.row, a.row),
    'reset-desc': by((entry) => -(figure(entry)?.at ?? -last)),
    'state-desc': (a, b) => label(b).localeCompare(label(a), locale) || byName(a.row, b.row),
  };
  return [...entries].sort((a, b) => byOwner(a.row, b.row) || compare[order](a, b));
}

/** The rows of an older hub's list (`late`) its figures do not hold - all of them before the first figures (`figured`
 *  null), later the ones that are new since -: such figures may take up to a minute or fail, so these rows stand without
 *  them. Null while the list is not read, and from every other hub: there the figures come first and the rows with them. */
export const unfigured = (
  rows: readonly SubscriptionRow[] | null,
  late: boolean,
  figured: ReadonlyMap<string, Entry> | null,
): readonly SubscriptionRow[] | null =>
  late && rows !== null ? rows.filter((row) => figured?.has(row.key) !== true) : null;
