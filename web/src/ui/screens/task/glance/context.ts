// What the head of the task page shows while it is the task at a glance (`TaskGlance.tsx`), so the tabs below leave
// it out and the page shows every piece of information once (06-web.md section 12.3b):
// - `GlanceShown`: the head shows the task at a glance; the tab "Details" then leaves out the fields the head already
//   shows – number, title, workgroup, the agent's state, who started the task and when. False outside the task page.
// - `GlanceListed`: the pull requests the head lists (`owner/name#n` in lower case, `glancePullKey`), whose state word
//   and conflict state are the head's; a row of the tab "Pull requests" of one of them leaves both out (`PullRow`).
//   Null outside the task page and while the head is no glance: every row shows them.
import { createContext, useContext } from 'react';

export const GlanceShown = createContext(false);

export const useGlanceShown = (): boolean => useContext(GlanceShown);

/** `owner/name#n` in lower case: GitHub's names ignore case, a link's body keeps GitHub's spelling. */
export const glancePullKey = (repo: string, number: number): string => `${repo.toLowerCase()}#${number}`;

export const GlanceListed = createContext<ReadonlySet<string> | null>(null);

/** Whether the head of the task page lists the pull request `repo#number` (module comment). */
export const useGlanceLists = (repo: string | null, number: number | null): boolean => {
  const listed = useContext(GlanceListed);
  return listed !== null && repo !== null && number !== null && listed.has(glancePullKey(repo, number));
};
