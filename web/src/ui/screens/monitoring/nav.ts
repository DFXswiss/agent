// Navigation entry of the monitoring screen (06-web.md section 9.1).
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  { id: 'monitoring', order: 70, icon: 'activity', to: '/o/:org/monitoring', labelKey: 'monitoring.nav' },
];
