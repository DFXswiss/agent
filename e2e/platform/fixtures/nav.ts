// The app's own navigation in both Playwright projects (SCN-08; 06-web.md section 12.1; the navigation tree of
// ADR-642): from `md` (768 px) the navigation row/sidebar `shell.nav.<id>`, below it the bottom bar `shell.bottom.<id>`
// (home, orchestrator, tasks, notifications) and the "More" sheet `shell.more.<id>` for every other item. The main
// navigation shows each category once (`shell.nav.<category>`, `shell.more.<category>`; the category "Tasks" is the
// bottom bar's Tasks); its pages are the sub-navigation `shell.subnav.<id>` of every page of it. The pages of the
// account are reached through the header's account entry (`shell.settings`, on every width, ADR-765). Specs
// name the page; the viewport of the project decides which control is used (the only difference between the desktop
// and the mobile project).
import { expect, type Page } from '@playwright/test';

export const MD = 768;
const BOTTOM = new Set(['home', 'orchestrator', 'tasks', 'notifications']);

/** The category of each page of the navigation tree that belongs to one (`NavEntry.category` of the web client). */
const CATEGORY: Readonly<Record<string, string>> = {
  tasks: 'work',
  pulls: 'work',
  whiteboard: 'work',
  subscriptions: 'ai',
  'subscriptions-usage': 'ai',
  'subscriptions-manage': 'ai',
  'subscriptions-access': 'ai',
  members: 'org',
  workgroups: 'org',
  devices: 'org',
  github: 'org',
  billing: 'org',
  monitoring: 'watch',
  audit: 'watch',
  settings: 'account',
  'settings-preferences': 'account',
  'settings-connections': 'account',
};

/** Opens the item of the main navigation that leads to `id` (its category, or the item itself). */
async function openItem(page: Page, id: string, category: string | undefined): Promise<void> {
  if (category === 'account') {
    await page.getByTestId('shell.settings').click();
    return;
  }
  const desktop = page.viewportSize()!.width >= MD;
  const item = category ?? id;
  // on a phone the category "Tasks" is the bottom bar's Tasks
  const bar = category === 'work' ? 'tasks' : id;
  if (desktop) await page.getByTestId(`shell.nav.${item}`).click();
  else if (BOTTOM.has(bar)) await page.getByTestId(`shell.bottom.${bar}`).click();
  else {
    await page.getByTestId('shell.bottom.more').click();
    await page.getByTestId(`shell.more.${item}`).click();
  }
}

/** Opens the page `id` (the id of its navigation entry, e.g. `home`, `whiteboard`, `audit`, `subscriptions-access`) the
 *  way a user of this viewport does: the item of the main navigation, then the page in the category's sub-navigation. */
export async function navTo(page: Page, id: string): Promise<void> {
  const category = CATEGORY[id];
  await openItem(page, id, category);
  if (category === undefined) return;
  // the first page of a category opens with it; a category with a single page the user may see has no sub-navigation
  const link = page.getByTestId(`shell.subnav.${id}`);
  try {
    await link.waitFor({ state: 'visible', timeout: 15_000 });
  } catch {
    return;
  }
  if ((await link.getAttribute('aria-current')) !== 'page') await link.click();
  await expect(link).toHaveAttribute('aria-current', 'page');
}

/**
 * Opens the full list of "My subscriptions" (`/subscriptions/all`, ADR-796) the way a user does: the page of the
 * navigation, a calm landing page with the ten least free subscriptions, then its way on – "Show all {n}" for more
 * than ten, else the link to the categories and details. The three levels of ADR-091 (the categories with their
 * totals, the subscriptions, their windows and facts) are on that list.
 */
export async function openAllSubscriptions(page: Page): Promise<void> {
  await navTo(page, 'subscriptions');
  await page
    .getByTestId('subscriptions.overview.show-all')
    .or(page.getByTestId('subscriptions.details'))
    .click({ timeout: 60_000 });
  await expect(page).toHaveURL(/\/subscriptions\/all(\?|$)/);
  await expect(page.getByTestId('subscriptions.sections')).toBeVisible({ timeout: 60_000 });
}
