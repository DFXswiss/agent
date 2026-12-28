// Navigation entries of the cost monitoring (ADR-1010, 06-web.md section 9.3) and of the AI value overview (ADR-1164,
// section 9.3a), pages of the category "Monitoring and audit" right below "Monitoring":
// - "Costs", also the current page on its sub-pages (named one by one: the AI value overview below its path is a page
//   of its own); hidden while the hub has the feature `cost_monitoring` off;
// - "AI value" right after it, also the current page on its sub-pages; hidden while the hub has the feature `ai_value`
//   off. An entry of its own, not a link of the costs pages: either feature can be on alone.
import { aiValueOff, costMonitoringOff } from '../../../core/work/features';
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'costs',
    order: 70.5,
    to: '/o/:org/costs',
    labelKey: 'shell.page.costs',
    category: 'watch',
    also: [
      '/o/:org/costs/people',
      '/o/:org/costs/people/:user',
      '/o/:org/costs/people/:user/tasks',
      '/o/:org/costs/tasks',
      '/o/:org/costs/models',
      '/o/:org/costs/people/:user/models',
    ],
    hidden: costMonitoringOff,
  },
  {
    id: 'ai-value',
    order: 70.6,
    to: '/o/:org/costs/value',
    labelKey: 'shell.page.ai-value',
    category: 'watch',
    nested: true,
    hidden: aiValueOff,
  },
];
