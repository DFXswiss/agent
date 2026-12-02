// Task tab "History" (ADR-455 section 1, 06-web.md section 5.2b): who changed which field of the task when, old → new.
import type { TaskTab } from '../../registries/task-tabs';
import { HistoryTab } from './HistoryTab';

export const tab: TaskTab = { id: 'history', order: 17, labelKey: 'ticketing.history.tab', Component: HistoryTab };
