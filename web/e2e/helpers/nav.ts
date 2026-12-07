// Opening a page through the navigation tree (ADR-642): the main navigation shows a category once; its pages are the
// sub-navigation of each of its pages. `openPage` clicks the category and then the page, as a person does.
import type { Page } from '@playwright/test';

/** The category of each page of the main navigation that belongs to one (`NavEntry.category`). */
const CATEGORY: Readonly<Record<string, string>> = {
  tasks: 'work',
  pulls: 'work',
  whiteboard: 'work',
  members: 'org',
  workgroups: 'org',
  devices: 'org',
  github: 'org',
  billing: 'org',
  monitoring: 'watch',
  audit: 'watch',
  subscriptions: 'ai',
  'subscriptions-usage': 'ai',
  'subscriptions-manage': 'ai',
  'subscriptions-access': 'ai',
};

/** Opens the page `id` (the id of its navigation entry) through its category in the desktop navigation; an entry
 *  without a category (Home, Orchestrator, Community) is an item of the main navigation itself. */
export async function openPage(page: Page, id: string): Promise<void> {
  const category = CATEGORY[id];
  if (category === undefined) {
    await page.getByTestId(`shell.nav.${id}`).click();
    return;
  }
  await page.getByTestId(`shell.nav.${category}`).click();
  // the first page of a category opens with it; any other page is a link of the category's sub-navigation
  const link = page.getByTestId(`shell.subnav.${id}`);
  if ((await link.getAttribute('aria-current')) !== 'page') await link.click();
}
