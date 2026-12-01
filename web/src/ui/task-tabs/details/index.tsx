// Task tab "Details" (06-web.md section 5.2b): the task itself as a ticket (`DetailsTab`), after "Claude Code" (the
// default) and "Chat" (the second tab, KONZEPT E-43, ADR-105); the task list links here (`?tab=details`).
import type { TaskTab } from '../../registries/task-tabs';
import { DetailsTab } from './DetailsTab';

export const tab: TaskTab = { id: 'details', order: 15, labelKey: 'task.tab.details', Component: DetailsTab };
