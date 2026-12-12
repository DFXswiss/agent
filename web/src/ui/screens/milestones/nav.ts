// Navigation entry of milestones (ADR-1049 section 9): a page of the category "Tasks" (`work`, ADR-642), after "Pull
// requests"; every page below `/o/:org/milestones` is the same entry (`nested`). Hidden while the hub has the feature
// `milestones` off (ADR-906 section 11).
import { milestonesOff } from '../../../core/work/features';
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'milestones',
    order: 21,
    to: '/o/:org/milestones',
    labelKey: 'milestones.nav',
    category: 'work',
    nested: true,
    hidden: milestonesOff,
  },
];
