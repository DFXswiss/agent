// How the landing page of "My subscriptions" presents the hub's figures (`summary.ts`, ADR-091) as a calm page
// (ADR-796): every subscription once in the hub's order "least free first", what one says in a word about whether it
// can be used, and the figures the page opens with. Only presentation: every share, count and time is the hub's, also
// which subscriptions ask their owner to act (`waiting`, the hub's `owner_requests`).
import { asksOwner, ownerAsks, type SubscriptionRow, unverifiable } from './subscriptions';
import { type Entry, type Section, sorted, type Variant } from './summary';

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
 * to look at: never "usable", it shows what is left), `no-data` or `failed` (no figure otherwise: with a reading, or
 * without one - then its measurement failed; one with a reading is never `failed`, also while `account.failure` says
 * that a later measurement failed), else `usable` or `unusable` by the hub's
 * figure.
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
