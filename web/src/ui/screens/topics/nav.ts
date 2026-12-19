// Navigation entry of the list of topics (ADR-906 section 10; work package WM-18): a page of the category "Tasks"
// beside the task overview, current on every page below it - its full list and the shell of an open topic with its
// views. Hidden while the hub has work management off.
import { workManagementOff } from '../../../core/work/features';
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'topics',
    // beside the task overview (order 15, `tasks` before `topics`), before the entries after it
    order: 15,
    to: '/o/:org/topics',
    labelKey: 'shell.page.topics',
    category: 'work',
    nested: true,
    hidden: workManagementOff,
  },
];
