// Navigation entry "Subscriptions" ("Abos", KOR-68): the page "My subscriptions" for every signed-in user, right below
// Orchestrator. On a phone it is under "More", since the bottom bar has no free slot. The label is
// `subscriptionsnav.nav` of the first load; the page itself stays lazy (`routes.tsx`).
import type { StoreState } from '../../../core/store';
import type { NavEntry } from '../../nav';

export const subscriptionsHidden = (state: StoreState): boolean => state.me.userId === null;

export const nav: NavEntry[] = [
  {
    id: 'subscriptions',
    order: 17,
    to: '/subscriptions',
    labelKey: 'subscriptionsnav.nav',
    hidden: subscriptionsHidden,
  },
];
