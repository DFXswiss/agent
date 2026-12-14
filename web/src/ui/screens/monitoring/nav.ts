// Navigation entry of the monitoring screen (06-web.md section 9.1): the first page of the category "Monitoring and
// audit" (ADR-642), also the current page on its subpage of the unassigned entries.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'monitoring',
    order: 70,
    to: '/o/:org/monitoring',
    labelKey: 'shell.page.monitoring',
    category: 'watch',
    nested: true,
  },
];
