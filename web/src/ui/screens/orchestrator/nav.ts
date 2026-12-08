// Navigation entry "Orchestrator" (ADR-320 section 1, ADR-763): for every signed-in user, right below Home and Tasks (in
// the bottom bar on a phone); it opens the user's one hosted orchestrator, created on first use.
import { signedOut } from '../../../core/store/slices/me';
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  { id: 'orchestrator', order: 16, to: '/orchestrator', labelKey: 'orchestratornav.nav', hidden: signedOut },
];
