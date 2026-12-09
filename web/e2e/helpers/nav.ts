// Opening a page through the navigation tree (ADR-642): the main navigation shows a category once; its pages are the
// sub-navigation of each of its pages. `openPage` clicks the category and then the page, as a person does – on a phone
// through the bottom bar (`ui/responsive/BottomNav.tsx`): its Tasks is the category "Tasks", every other category and
// item is in its sheet "More".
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

/** The items of the phone's bottom bar itself (`BottomNav.tsx`): the category "Tasks" is its item `tasks`. */
const BAR: Readonly<Record<string, string>> = {
  home: 'home',
  orchestrator: 'orchestrator',
  notifications: 'notifications',
  work: 'tasks',
};

/** Opens an item or a category of the main navigation: in the desktop navigation, or on a phone in its bottom bar. */
async function openEntry(page: Page, id: string): Promise<void> {
  // the shell shows one of the two navigations: wait for it before telling them apart
  const bottom = page.getByTestId('shell.bottom');
  await bottom.or(page.getByTestId('shell.nav.home')).filter({ visible: true }).first().waitFor();
  if (!(await bottom.isVisible())) {
    await page.getByTestId(`shell.nav.${id}`).click();
    return;
  }
  const item = BAR[id];
  if (item !== undefined) {
    await page.getByTestId(`shell.bottom.${item}`).click();
    return;
  }
  await page.getByTestId('shell.bottom.more').click();
  await page.getByTestId(`shell.more.${id}`).click();
}

/** Opens the page `id` (the id of its navigation entry) through its category; an entry without a category (Home,
 *  Orchestrator, Community) is an item of the main navigation itself. */
export async function openPage(page: Page, id: string): Promise<void> {
  const category = CATEGORY[id];
  if (category === undefined) {
    await openEntry(page, id);
    return;
  }
  await openEntry(page, category);
  // the first page of a category opens with it; any other page is a link of the category's sub-navigation
  const link = page.getByTestId(`shell.subnav.${id}`);
  if ((await link.getAttribute('aria-current')) !== 'page') await link.click();
}
