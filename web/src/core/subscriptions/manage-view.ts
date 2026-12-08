// How "Manage subscriptions" presents the user's Claude subscriptions (`core/credentials/subscriptions.ts`, KOR-69,
// ADR-090) as a calm page (ADR-796): which ones need their owner first (a login, then the ones the page could not
// verify), the counts the page opens with, and the use of a subscription in one word. Only presentation: status and
// use are what the loader read.
import type { Subscription, SubscriptionStatus } from '../credentials/subscriptions';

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

/** What a subscription is used for: `own` the record of the user's own sessions, `shared` one the pool or
 *  organizations may use, `measure` one that is only measured; null where the page cannot read it (a record that does
 *  not open). */
export type UseKind = 'own' | 'shared' | 'measure';
export const USE_KINDS: readonly UseKind[] = ['own', 'shared', 'measure'];

export function kindOfUse(item: Pick<Subscription, 'primary' | 'use'>): UseKind | null {
  if (item.primary) return 'own';
  if (item.use === null) return null;
  return item.use.pool || item.use.orgs.length > 0 ? 'shared' : 'measure';
}

/** The counts the page opens with. */
export interface ManageCounts {
  readonly all: number;
  /** Need a login. */
  readonly login: number;
  /** Not verifiable, or not checked yet. */
  readonly unverified: number;
  readonly shared: number;
  readonly measure: number;
}

export function manageCounts(items: readonly Subscription[]): ManageCounts {
  const count = (test: (item: Subscription) => boolean) => items.filter(test).length;
  return {
    all: items.length,
    login: count((item) => needsLogin(item.status)),
    unverified: count((item) => item.status === 'unverifiable' || item.status === 'unchecked'),
    shared: count((item) => kindOfUse(item) === 'shared'),
    measure: count((item) => kindOfUse(item) === 'measure'),
  };
}
