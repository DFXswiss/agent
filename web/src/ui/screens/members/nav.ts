// Navigation entry of the member screen (06-web.md section 7.1).
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  { id: 'members', order: 60, icon: 'members', to: '/o/:org/members', labelKey: 'members.nav' },
];
