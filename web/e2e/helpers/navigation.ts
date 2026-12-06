import type { Page } from '@playwright/test';

/** Waits for the lazy responsive shell to choose a navigation, then reports whether it chose the phone bar. */
export async function phoneShell(page: Page): Promise<boolean> {
  const bottom = page.getByTestId('shell.bottom');
  await bottom.or(page.getByTestId('shell.sidebar')).waitFor({ state: 'visible' });
  return bottom.isVisible();
}
