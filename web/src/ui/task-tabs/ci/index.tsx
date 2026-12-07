// Task tab "CI" (ADR-691, 06-web.md section 5.6a): the checks of the platform's own CI for this task's pull requests.
import '../../../core/i18n/lazy/ci';
import type { TaskTab } from '../../registries/task-tabs';
import { CiTab } from './CiTab';

export const tab: TaskTab = { id: 'ci', order: 26, labelKey: 'ci.tab', Component: CiTab };
