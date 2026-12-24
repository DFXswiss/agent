// Navigation entries of the organization's configuration of work management (ADR-906 section 10, "Sidebar": the
// organization's configuration gets its pages in the same tree; work package WM-19a): the issue types and the
// resolutions, pages of the category "Organization" after "Task handling". Hidden by the rule of every page of work
// management of the organization (`topicsHidden`): while the hub has work management off, and for a reader whose
// verified log gives no right on the active organization's scope (invariant 16).
import type { NavEntry } from '../../nav';
import { topicsHidden } from '../topics/nav';

export const nav: NavEntry[] = [
  {
    id: 'issue-types',
    order: 63.71,
    to: '/o/:org/settings/issue-types',
    labelKey: 'shell.page.issue-types',
    category: 'org',
    nested: true,
    hidden: topicsHidden,
  },
  {
    id: 'resolutions',
    order: 63.72,
    to: '/o/:org/settings/resolutions',
    labelKey: 'shell.page.resolutions',
    category: 'org',
    nested: true,
    hidden: topicsHidden,
  },
];
