// Task tab "Details" (06-web.md section 5.2b): the task itself as a ticket (`DetailsTab`), the first tab and the
// default of `/o/:org/t/:task` – the plain link of a task opens the task (the owner's decision of 2026-12-02, ADR-105
// addendum: "wenn ich sage gib mir den link zum task dann will ich den task, nicht claude code"). "Claude Code" and
// "Chat" follow it; `?tab=details` keeps working.
import type { TaskTab } from '../../registries/task-tabs';
import { DetailsTab } from './DetailsTab';

export const tab: TaskTab = { id: 'details', order: 1, labelKey: 'task.tab.details', Component: DetailsTab };
