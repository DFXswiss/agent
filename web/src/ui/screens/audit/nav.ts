// Navigation entry of the audit screen (06-web.md section 9.2): a page of the category "Monitoring and audit"
// (ADR-642).
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  { id: 'audit', order: 71, to: '/o/:org/audit', labelKey: 'audit.nav', category: 'watch' },
];
