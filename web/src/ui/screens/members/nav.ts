// Navigation entry of the member screen (06-web.md section 7.1): the first page of the category "Organization"
// (ADR-642), also the current page on its list pages.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'members',
    order: 60,
    to: '/o/:org/members',
    labelKey: 'shell.page.members',
    category: 'org',
    nested: true,
  },
];
