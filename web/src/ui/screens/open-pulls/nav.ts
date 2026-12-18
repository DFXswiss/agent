// Navigation entry of the open pull request overview (ADR-1516): a page of the category "Tasks" (ADR-642), right after
// the repositories, with the sub-page of its whole table below it; no feature switch.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'open-pulls',
    order: 22.1,
    to: '/o/:org/open-pulls',
    labelKey: 'shell.page.open-pulls',
    category: 'work',
    nested: true,
  },
];
