// Navigation entry "Orchestrator" (ADR-320 section 1, ADR-432 section 7): for every signed-in user, right below Home and
// Tasks (in the bottom bar on a phone); it lists the user's hosted orchestrators, where the person creates, opens and
// closes them.
import { signedOut } from '../../../core/store/slices/me';
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  { id: 'orchestrator', order: 16, to: '/orchestrator', labelKey: 'orchestratornav.nav', hidden: signedOut },
];
