// Navigation entry of "Credit and usage" (12-billing.md section 9): the last page of the category "Organization"
// (ADR-642), after the company GitHub accounts.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  { id: 'billing', order: 64, to: '/o/:org/billing', labelKey: 'billing.title', category: 'org' },
];
