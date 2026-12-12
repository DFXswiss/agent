// Navigation entry of the repository overview (ADR-1035): a page of the category "Tasks" (ADR-642), after the pull
// requests; hidden while the hub has the feature off.
import { repoOverviewOff } from '../../../core/work/features';
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'repos',
    order: 22,
    to: '/o/:org/repos',
    labelKey: 'shell.page.repos',
    category: 'work',
    nested: true,
    hidden: repoOverviewOff,
  },
];
