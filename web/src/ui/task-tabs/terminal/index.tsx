// Task tab "Claude Code" (06-web.md section 5.2a, KONZEPT E-43 and E-46): the text protocol of the task in the look of
// Claude Code with the prompt input below it, the tab after "Details" (the default since the owner's decision of
// 2026-12-02, ADR-105 addendum); a person chooses it, and starting an agent opens it (`?tab=terminal`). The chat
// follows it. The tab ID `terminal` stays, so links with `?tab=terminal` keep working.
import type { TaskTab } from '../../registries/task-tabs';
import { TerminalTab } from './TerminalTab';

export const tab: TaskTab = { id: 'terminal', order: 5, labelKey: 'task.tab.terminal', Component: TerminalTab };
