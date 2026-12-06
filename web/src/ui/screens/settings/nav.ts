// Navigation entry of the settings screen. The gear in the top band links here; More still lists the entry.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  { id: 'settings', order: 90, icon: 'gear', to: '/settings', labelKey: 'shell.settings' },
];
