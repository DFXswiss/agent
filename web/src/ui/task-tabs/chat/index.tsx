// Task tab "Chat" (06-web.md section 5.2), the third tab of `/o/:org/t/:task`, after "Details" and "Claude Code"
// (KONZEPT E-43, ADR-105 addendum "The plain link opens the task").
import type { TaskTab } from '../../registries/task-tabs';
import { ChatTab } from './ChatTab';

export const tab: TaskTab = { id: 'chat', order: 10, labelKey: 'task.tab.chat', Component: ChatTab };
