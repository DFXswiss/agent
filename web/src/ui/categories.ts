// The categories of the navigation tree (ADR-642, rule E-61): a page that belongs to a category names it in its
// navigation entry (`NavEntry.category`, `ui/nav.ts`). The main navigation shows each category of the menu once and
// leads to its first visible page; on every page of a category its pages are the sub-navigation
// (`shell/CategoryNav.tsx`). A category outside the menu ("Account") is reached through the account entry of the header
// (`shell/Header.tsx`). The category "Platform" (ADR-765) holds the pages of the platform roles; like every
// category it is in the menu only while one of its pages is visible. The labels are first-load texts of the area
// `shell`.
import type { Ordered } from '../core/registry';

export interface NavCategory extends Ordered {
  /** Message key of the label. */
  readonly labelKey: string;
  /** Shown in the main navigation (sidebar, icon rail, "More"); false for a category reached from the header. */
  readonly menu: boolean;
  /** Paths of pages that belong to the category without being one of its tabs: the category is current there and its
   *  tab bar stands above them, with no tab marked (the task and session pages of "Tasks", as the prototype). */
  readonly also?: readonly string[];
}

export const CATEGORIES: readonly NavCategory[] = [
  {
    id: 'work',
    order: 15,
    labelKey: 'shell.category.work',
    menu: true,
    also: ['/o/:org/t/:task/*', '/o/:org/s/:session/*'],
  },
  { id: 'ai', order: 17, labelKey: 'shell.category.ai', menu: true },
  { id: 'org', order: 60, labelKey: 'shell.category.org', menu: true },
  { id: 'watch', order: 70, labelKey: 'shell.category.watch', menu: true },
  { id: 'platform', order: 85, labelKey: 'shell.category.platform', menu: true },
  { id: 'account', order: 90, labelKey: 'shell.category.account', menu: false },
];
