// Navigation entry of the setting when the hub merges (ADR-1153, amendment of 2026-12-26): a page of the category
// "Organization" (ADR-642), right after the setting of the open pull request overview; no feature switch.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'merge-rules',
    order: 63.9,
    to: '/o/:org/settings/merge-rules',
    labelKey: 'shell.page.merge-rules',
    category: 'org',
    nested: true, // its full list, `/all`
  },
];
