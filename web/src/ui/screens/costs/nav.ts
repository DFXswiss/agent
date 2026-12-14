// Navigation entry of the cost monitoring (ADR-1010, 06-web.md section 9.3): a page of the category "Monitoring and
// audit" right below "Monitoring", also the current page on its sub-pages; hidden while the hub has the feature
// `cost_monitoring` off.
import { costMonitoringOff } from '../../../core/work/features';
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'costs',
    order: 70.5,
    to: '/o/:org/costs',
    labelKey: 'shell.page.costs',
    category: 'watch',
    nested: true,
    hidden: costMonitoringOff,
  },
];
