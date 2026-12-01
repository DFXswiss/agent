// Navigation entry "Orchestrator" (ADR-320 section 1): for every signed-in user, right below Home and Tasks (in the
// bottom bar on a phone); it opens the user's hosted orchestrator and starts it in the background when there is none.
import { signedOut } from '../../../core/store/slices/me';
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'orchestrator',
    order: 16,
    group: 'work',
    to: '/orchestrator',
    labelKey: 'orchestratornav.nav',
    hidden: orchestratorHidden,
  },
];
