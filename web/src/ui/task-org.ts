// The org of the task a page shows (ADR-763 §3a): the task page provides it, so the parts inside it - authors of the
// chat, attachments, the links of a browser session - work in the task's org also where the page's address names no
// org (the hosted orchestrator at `/orchestrator`) or the selected org is another one. Outside a task page it is null
// and each part keeps its own source (the route's org, the active org).
import { createContext, useContext } from 'react';

export const TaskOrg = createContext<string | null>(null);

/** The org of the shown task, else `fallback`. */
export function useTaskOrg<T extends string | null | undefined>(fallback: T): string | T {
  return useContext(TaskOrg) ?? fallback;
}
