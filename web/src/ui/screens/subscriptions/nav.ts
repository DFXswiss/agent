// Navigation entries of the category "AI subscriptions" ("KI-Abos", KOR-68, ADR-642) for every signed-in user (the same
// check as Orchestrator, `signedOut`), right below Orchestrator; on a phone under "More", since the bottom bar has no
// free slot. Its pages: the overview "My subscriptions" (`/subscriptions`), "Who used how much" (ADR-103), managing the
// subscriptions (KOR-69, formerly the settings section "Claude subscriptions") and the model access (formerly the
// settings sections "Model access", "Credentials" and "Model access and quotas"). The labels are first-load texts of
// the area `shell`; the pages themselves stay lazy (`routes.tsx`).
import { signedOut } from '../../../core/store/slices/me';
import type { NavEntry } from '../../nav';

// the tabs of the category in the prototype's words (Overview, Usage, Manage, Access); each page keeps its heading
export const nav: NavEntry[] = [
  {
    id: 'subscriptions',
    order: 17,
    to: '/subscriptions',
    // also on its full lists and on the page "Refusals and limits" of one subscription (the other pages of the category
    // lie below `/subscriptions` as well, so not `nested`)
    also: ['/subscriptions/all', '/subscriptions/orgs', '/subscriptions/paused', '/subscriptions/limits/:subscription'],
    labelKey: 'shell.tab.subscriptions',
    category: 'ai',
    hidden: signedOut,
  },
  {
    id: 'subscriptions-usage',
    order: 18,
    to: '/subscriptions/usage',
    // also on its full lists and on the page of one subscription (`/subscriptions/usage/all`, `…/:subscription`)
    nested: true,
    labelKey: 'shell.tab.usage',
    category: 'ai',
    hidden: signedOut,
  },
  {
    id: 'subscriptions-manage',
    order: 19,
    to: '/subscriptions/manage',
    // also on its full list (`/subscriptions/manage/all`)
    nested: true,
    labelKey: 'shell.tab.manage',
    category: 'ai',
    hidden: signedOut,
  },
  {
    id: 'subscriptions-access',
    order: 20,
    to: '/subscriptions/access',
    // also on the full list of the organizations' KAS logins (`/subscriptions/access/kas`)
    nested: true,
    labelKey: 'shell.tab.access',
    category: 'ai',
    hidden: signedOut,
  },
];
