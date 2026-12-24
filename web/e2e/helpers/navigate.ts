import type { Page } from '@playwright/test';

/** Client-side navigation (the router follows `popstate`; a reload would lock the identity), on every layout. */
export async function navigateInApp(page: Page, path: string): Promise<void> {
  await page.evaluate((target) => {
    history.pushState({}, '', target);
    dispatchEvent(new PopStateEvent('popstate'));
  }, path);
}
