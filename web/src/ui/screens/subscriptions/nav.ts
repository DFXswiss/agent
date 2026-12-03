// Navigation entry "Subscriptions" ("Abos", KOR-68): the page "My subscriptions" for every signed-in user (the same
// check as Orchestrator, `signedOut`), right below Orchestrator. On a phone it is under "More", since the bottom bar
// has no free slot. It stays the current page on the sub-page "Who used how much" (`/subscriptions/usage`, `nested`).
// The label is `subscriptionsnav.nav` of the first load; the pages themselves stay lazy (`routes.tsx`).
import { signedOut } from '../../../core/store/slices/me';
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'subscriptions',
    order: 17,
    group: 'work',
    to: '/subscriptions',
    labelKey: 'subscriptionsnav.nav',
    hidden: signedOut,
    nested: true,
  },
];
