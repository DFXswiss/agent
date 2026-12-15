// Whether the head of the task page shows the task at a glance (`TaskGlance.tsx`): the tab "Details" then leaves out
// the fields the head already shows – number, title, workgroup, the agent's state, who started the task and when – so
// the page shows every piece of information once (06-web.md section 12.3b). False outside the task page.
import { createContext, useContext } from 'react';

export const GlanceShown = createContext(false);

export const useGlanceShown = (): boolean => useContext(GlanceShown);
