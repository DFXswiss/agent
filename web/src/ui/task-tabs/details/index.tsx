// Task tab "Details" (06-web.md section 5.2b): the task itself as a ticket (`DetailsTab`), right after "Claude Code",
// which stays the default tab (ADR-105); the task list links here (`?tab=details`).
import type { TaskTab } from '../../registries/task-tabs';
import { DetailsTab } from './DetailsTab';

export const tab: TaskTab = { id: 'details', order: 7, labelKey: 'task.tab.details', Component: DetailsTab };
