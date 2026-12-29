// How "Manage subscriptions" presents the subscriptions of both providers (`core/credentials/subscriptions.ts`, KOR-69,
// ADR-090) as a calm page (ADR-796): the short list of the landing page, which ones need their owner first on the list
// page (a login, then the ones the page could not verify), and the use of a subscription in one word. Only
// presentation: status and use are what the loader read.
import type { Subscription, SubscriptionStatus } from '../credentials/subscriptions';
import { orgsOf, servesOwn } from '../credentials/use';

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
 *  are open than there is room is `limit`, the rows to show, above `room` - never above ten, since a form opens only in
 *  a row that is shown. */
export function shortList<T extends { readonly item: Pick<Subscription, 'id'> }>(
  rows: readonly T[],
  open: Pick<ReadonlySet<string>, 'has'>,
  room: number,
): { readonly shown: readonly T[]; readonly limit: number } {
  const isOpen = (row: T): boolean => open.has(row.item.id);
  const held = rows.filter(isOpen).length;
  const limit = Math.max(room, held);
  const others = new Set(rows.filter((row) => !isOpen(row)).slice(0, limit - held));
  return { shown: rows.filter((row) => isOpen(row) || others.has(row)), limit };
}

/** What a subscription is used for: `own` one of the user's own sessions alone (the marked record, or a use that names
 *  only the user), `own-shared` one of the own sessions that the pool or organizations may use as well, `shared` one
 *  only they may use, `measure` one that is only measured; null where the page cannot read it (a record that does not
 *  open). A marked record that leaves the own sessions out (`Subscription.use`) is what its use says. */
export type UseKind = 'own' | 'own-shared' | 'shared' | 'measure';
export const USE_KINDS: readonly UseKind[] = ['own', 'own-shared', 'shared', 'measure'];

export function kindOfUse(item: Pick<Subscription, 'primary' | 'use'>, user: string | null): UseKind | null {
  if (item.use === null) return item.primary ? 'own' : null;
  const own = servesOwn(item.use, user);
  if (item.use.pool || orgsOf(item.use, user).length > 0) return own ? 'own-shared' : 'shared';
  return own ? 'own' : 'measure';
}
