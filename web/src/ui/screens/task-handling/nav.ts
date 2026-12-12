// Navigation entry of "Task handling" (ADR-1012, 06-web.md section 8.6): a page of the category "Organization"
// (ADR-642), after the organization skills and before the credit; only while the hub has the feature `task_handling`
// on.
import { taskHandlingOff } from '../../../core/work/features';
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'task-handling',
    order: 63.7,
    to: '/o/:org/settings/task-handling',
    labelKey: 'taskhandling.nav',
    category: 'org',
    hidden: taskHandlingOff,
  },
];
