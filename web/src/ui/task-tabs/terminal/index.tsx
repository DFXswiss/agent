// Task tab "Claude Code" (06-web.md section 5.2a, KONZEPT E-43 and E-46), the default tab of `/o/:org/t/:task`: the
// text protocol of the task in the look of Claude Code with the prompt input below it. The chat stays the second tab.
// The tab ID `terminal` stays, so links to `#terminal` keep working.
import type { TaskTab } from '../../registries/task-tabs';
import { TerminalTab } from './TerminalTab';

export const tab: TaskTab = { id: 'terminal', order: 5, labelKey: 'task.tab.terminal', Component: TerminalTab };
