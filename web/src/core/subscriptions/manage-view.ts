// How "Manage subscriptions" presents the subscriptions of both providers (`core/credentials/subscriptions.ts`, KOR-69,
// ADR-090) as a calm page (ADR-796): which ones need their owner first (a login, then the ones the page could not
// verify), the counts the page opens with, and the use of a subscription in one word. Only presentation: status and
// use are what the loader read.
import { hasUse, type Subscription, type SubscriptionStatus } from '../credentials/subscriptions';

/** A subscription whose owner has to log it in: it holds no token, or the provider no longer reads it. */
export const needsLogin = (status: SubscriptionStatus): boolean =>
  status === 'not_logged_in' || status === 'login_needed';

/** The order "needs attention first": a login the provider asks for, one never logged in, then the records that do not
 *  verify and the ones not checked yet, then the logged-in ones. */
const RANK: Readonly<Record<SubscriptionStatus, number>> = {
  login_needed: 0,
  not_logged_in: 1,
  unverifiable: 2,
  unchecked: 3,
  logged_in: 4,
};
export const MANAGE_STATUSES = Object.keys(RANK) as SubscriptionStatus[];

/** The order of two subscriptions by attention alone: 0 within one rank, so a (stable) sort keeps the order given
 *  there – the loader's, most room first. */
export const attention = (a: Pick<Subscription, 'status'>, b: Pick<Subscription, 'status'>): number =>
  RANK[a.status] - RANK[b.status];

/** The first `room` of `rows` for a short list, in their order. One with an open form (`open`, by ID) stays among them
 *  until it is closed, whatever comes before it now, and the last ones without a form make way. Only where more forms
 *  are open than there is room is `limit`, the rows to show, above `room`. */
export function shortList<T extends { readonly item: Pick<Subscription, 'id'> }>(
  rows: readonly T[],
  open: ReadonlySet<string>,
  room: number,
): { readonly shown: readonly T[]; readonly limit: number } {
  const isOpen = (row: T): boolean => open.has(row.item.id);
  const held = rows.filter(isOpen).length;
  const limit = Math.max(room, held);
  const others = new Set(rows.filter((row) => !isOpen(row)).slice(0, limit - held));
  return { shown: rows.filter((row) => isOpen(row) || others.has(row)), limit };
}

/** What a subscription is used for: `own` the user's own sessions, `shared` the pool or organizations, `measure`
 *  neither: it is only measured. */
export type UseKind = 'own' | 'shared' | 'measure';
export const USE_KINDS: readonly UseKind[] = ['own', 'shared', 'measure'];

/** The uses of a subscription, one or both; none where the page cannot read them (a record that does not open). The own
 *  login of the second provider holds no use: it serves the own sessions. */
export function usesOf(item: Pick<Subscription, 'ownSessions' | 'use' | 'provider'>): readonly UseKind[] {
  if (item.use === null) {
    return item.provider !== null && !hasUse(item.provider) && item.ownSessions ? ['own'] : [];
  }
  const found: UseKind[] = [
    ...(item.ownSessions ? (['own'] as const) : []),
    ...(item.use.pool || item.use.orgs.length > 0 ? (['shared'] as const) : []),
  ];
  return found.length === 0 ? ['measure'] : found;
}

/** The counts the page opens with (rule E-58: numbers of rows only, no rule of the page's own): every listed
 *  subscription, and per status the ones that carry exactly that status. */
export interface ManageCounts {
  readonly all: number;
  readonly status: Readonly<Record<SubscriptionStatus, number>>;
}

export function manageCounts(items: readonly Subscription[]): ManageCounts {
  const status = Object.fromEntries(
    MANAGE_STATUSES.map((wanted) => [wanted, items.filter((item) => item.status === wanted).length]),
  ) as Record<SubscriptionStatus, number>;
  return { all: items.length, status };
}
