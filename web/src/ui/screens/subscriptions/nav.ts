// Navigation entries of the category "AI subscriptions" ("KI-Abos", KOR-68, ADR-642) for every signed-in user (the same
// check as Orchestrator, `signedOut`), right below Orchestrator; on a phone under "More", since the bottom bar has no
// free slot. Its pages: the overview "My subscriptions" (`/subscriptions`), "Who used how much" (ADR-103), managing the
// subscriptions (KOR-69, formerly the settings section "Claude subscriptions") and the model access (formerly the
// settings sections "Model access", "Credentials" and "Model access and quotas"). The labels are first-load texts of
// the area `shell`; the pages themselves stay lazy (`routes.tsx`).
import { signedOut } from '../../../core/store/slices/me';
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'subscriptions',
    order: 17,
    to: '/subscriptions',
    labelKey: 'shell.page.subscriptions',
    category: 'ai',
    hidden: signedOut,
  },
  {
    id: 'subscriptions-usage',
    order: 18,
    to: '/subscriptions/usage',
    labelKey: 'shell.page.usage',
    category: 'ai',
    hidden: signedOut,
  },
  {
    id: 'subscriptions-manage',
    order: 19,
    to: '/subscriptions/manage',
    labelKey: 'shell.page.manage',
    category: 'ai',
    hidden: signedOut,
  },
  {
    id: 'subscriptions-access',
    order: 20,
    to: '/subscriptions/access',
    labelKey: 'shell.page.access',
    category: 'ai',
    hidden: signedOut,
  },
];
