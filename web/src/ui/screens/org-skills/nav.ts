// Navigation entry of "Organization skills" (ADR-433 section 6): a page of the category "Organization" (ADR-642),
// after the company GitHub accounts and before the billing. Its tab carries the design's word "Skills"
// (`shell.page.skills`); the page keeps its full title.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  { id: 'org-skills', order: 63.5, to: '/o/:org/skills', labelKey: 'shell.page.skills', category: 'org' },
];
