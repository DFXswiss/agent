// Navigation entry "Orchestrator" (ADR-111 section 1): for every signed-in user, right below Home and Tasks (in the
// bottom bar on a phone); it opens the user's hosted orchestrator and starts it in the background when there is none.
import type { StoreState } from '../../../core/store';
import type { NavEntry } from '../../nav';

export const orchestratorHidden = (state: StoreState): boolean => state.me.userId === null;

export const nav: NavEntry[] = [
  { id: 'orchestrator', order: 16, to: '/orchestrator', labelKey: 'orchestratornav.nav', hidden: orchestratorHidden },
];
