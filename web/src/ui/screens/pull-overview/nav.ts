// Navigation entry of the setting of the open pull request overview (ADR-1516 section 1): a page of the category
// "Organization" (ADR-642), after the task handling; no feature switch.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'pull-overview',
    order: 63.8,
    to: '/o/:org/settings/pull-overview',
    labelKey: 'shell.page.pull-overview',
    category: 'org',
  },
];
