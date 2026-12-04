// Navigation entry of the settings screen: the last entry of the organization group.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  { id: 'settings', order: 90, group: 'org', to: '/settings', labelKey: 'shell.settings' },
];
