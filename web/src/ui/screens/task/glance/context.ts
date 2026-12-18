// The task at a glance for the tabs of the task page (`TaskScreen.tsx` reads it once, `useGlance.ts`), so each part of
// it stands in its one place of the DFX Work design and the page shows every piece of information once (06-web.md
// section 12.3b):
// - `GlanceNow`: the glance while the hub answers it (null outside the task page, while it is read and without one).
//   The tab "Details" takes its last step (the card "Activity") and its subagents at work (the card "Agent"); the tab
//   "Pull requests" takes its pull requests as cards above its rows (`GlancePulls`).
// - `GlanceListed`: the pull requests those cards list (`owner/name#n` in lower case, `glancePullKey`), whose state word
//   and conflict state are the cards'; a row of the tab "Pull requests" of one of them leaves both out (`PullRow`).
//   Null outside the task page and without a glance: every row shows them.
import { createContext, useContext } from 'react';
import type { Glance } from '../../../../core/tasks/glance';

export const GlanceNow = createContext<Glance | null>(null);

export const useGlanceNow = (): Glance | null => useContext(GlanceNow);

/** `owner/name#n` in lower case: GitHub's names ignore case, a link's body keeps GitHub's spelling. */
export const glancePullKey = (repo: string, number: number): string => `${repo.toLowerCase()}#${number}`;

export const GlanceListed = createContext<ReadonlySet<string> | null>(null);

/** Whether the cards of the tab "Pull requests" list the pull request `repo#number` (module comment). */
export const useGlanceLists = (repo: string | null, number: number | null): boolean => {
  const listed = useContext(GlanceListed);
  return listed !== null && repo !== null && number !== null && listed.has(glancePullKey(repo, number));
};
