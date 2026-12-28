// Navigation entry of "Billing" (12-billing.md section 9): a page of the category "Organization" (ADR-642), in the
// design's order after the skills and before the task handling.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  { id: 'billing', order: 63.6, to: '/o/:org/billing', labelKey: 'billing.title', category: 'org', nested: true },
];
