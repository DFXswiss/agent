// The task at a glance for the tabs of the task page (`TaskScreen.tsx` reads it once, `useGlance.ts`), so each part of
// it stands in its one place of the DFX Work design and the page shows every piece of information once (06-web.md
// section 12.3b):
// - `GlanceNow`: the glance while the hub answers it (null outside the task page, while it is read and without one).
//   The tab "Details" takes its last step (the card "Activity") and its subagents at work (the card "Agent"); the tab
//   "Pull requests" leads to the cards of its pull requests when it has some (`GlancePullsScreen.tsx`); every row of
//   its table (`PullRow`) shows its state word and conflict state itself.
import { createContext, useContext } from 'react';
import type { Glance } from '../../../../core/tasks/glance';

export const GlanceNow = createContext<Glance | null>(null);

export const useGlanceNow = (): Glance | null => useContext(GlanceNow);
