// The navigation entry of the organization's automation rules (ADR-906 section 10, "Sidebar": the organization's
// configuration gets its pages in the same tree; work package WM-15a): a page of the category "Organization" after the
// issue types and the resolutions of WM-19a. Hidden by the rule of every page of work management of the organization
// (`topicsHidden`): while the hub has work management off, and for a reader whose verified log gives no right on the
// active organization's scope (invariant 16).
import type { NavEntry } from '../../nav';
import { topicsHidden } from '../topics/nav';

export const nav: NavEntry[] = [
  {
    id: 'automation',
    order: 63.73,
    to: '/o/:org/settings/automation',
    labelKey: 'shell.page.automation',
    category: 'org',
    nested: true,
    hidden: topicsHidden,
  },
];
