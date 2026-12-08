// Navigation entry of "Who started whom" (ADR-715): a page of the category "Tasks" (ADR-642), after the pull requests.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'starts',
    order: 25,
    to: '/o/:org/starts',
    labelKey: 'shell.page.starts',
    category: 'work',
  },
];
