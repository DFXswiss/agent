// Navigation entry of the company GitHub accounts (ADR-078): a page of the category "Organization" (ADR-642), after
// members, workgroups and devices.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'github',
    order: 63,
    to: '/o/:org/github',
    also: ['/o/:org/github/all'],
    labelKey: 'githubnav.nav',
    category: 'org',
  },
];
