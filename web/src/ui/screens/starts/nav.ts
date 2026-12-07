// Navigation entry of "Who started whom" (ADR-715): a page of the category "Tasks" (ADR-642), after the pull requests;
// the view of one task (`?task=`) is the same page.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'starts',
    order: 25,
    to: '/o/:org/starts',
    labelKey: 'startsnav.nav',
    category: 'work',
  },
];
