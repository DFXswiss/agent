// The categories of the navigation tree (ADR-642, rule E-61): a page that belongs to a category names it in its
// navigation entry (`NavEntry.category`, `ui/nav.ts`). The main navigation shows each category of the menu once and
// leads to its first visible page; on every page of a category its pages are the sub-navigation
// (`shell/CategoryNav.tsx`). A category outside the menu ("Account") is reached through the header's settings link.
// The labels are first-load texts of the area `shell`.
import type { Ordered } from '../core/registry';

export interface NavCategory extends Ordered {
  /** Message key of the label. */
  readonly labelKey: string;
  /** Shown in the main navigation (sidebar, row, "More"); false for a category reached from the header. */
  readonly menu: boolean;
}

export const CATEGORIES: readonly NavCategory[] = [
  { id: 'work', order: 15, labelKey: 'shell.category.work', menu: true },
  { id: 'ai', order: 17, labelKey: 'shell.category.ai', menu: true },
  { id: 'org', order: 60, labelKey: 'shell.category.org', menu: true },
  { id: 'watch', order: 70, labelKey: 'shell.category.watch', menu: true },
  { id: 'account', order: 90, labelKey: 'shell.category.account', menu: false },
];
