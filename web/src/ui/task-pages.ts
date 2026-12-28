// The address below which the reader of a task finds its list pages: `/o/:org/t/:task` for a member, and for a person of
// DFX support, who has no page of the organization, `/support/:org/:wg/:task`. A conversation names it (`Timeline`,
// `pages`), so "Show all" of one of its rows leads to a page its reader can read, for every session of the task, also one
// the store does not know.
import { createContext, useContext } from 'react';

export const TaskPages = createContext<string | null>(null);

/** The task page of a member. */
export const taskPages = (org: string, task: string): string =>
  `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}`;

/** The task of a released workgroup as support sees it. */
export const supportPages = (org: string, wg: string, task: string): string =>
  `/support/${encodeURIComponent(org)}/${encodeURIComponent(wg)}/${encodeURIComponent(task)}`;

/** The address the conversation names, else the task page of a member (the tab "Operations"). */
export function useTaskPages(org: string, task: string): string {
  return useContext(TaskPages) ?? taskPages(org, task);
}
