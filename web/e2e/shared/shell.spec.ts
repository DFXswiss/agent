// The app shell for a visitor (06-web.md sections 2.4 and 12.1): guarded routes lead to the sign-in page, the other pages
// show the sign-in link. The shell of the signed-in pages is in `../shell.spec.ts`.
import { expect, test, topic } from '../fixtures/environment.ts';

test(
  'anonymous visitors are sent to the sign-in page, and see the sign-in link on the other pages',
  topic('Start', 'Sign-in', 'Protected pages lead visitors to the sign-in'),
  async ({ page }) => {
    await page.goto('/app');
    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByTestId('login.submit')).toBeVisible();
    // the sign-in page signs in with its own button: no sign-in link in its header
    await expect(page.getByTestId('shell.brand')).toBeVisible();
    await expect(page.getByTestId('shell.signin')).toHaveCount(0);
    await expect(page.getByTestId('shell.settings')).toHaveCount(0);
    await page.goto('/o/0190f000-0000-7000-8000-000000000000/w/x');
    await expect(page).toHaveURL(/\/login\?next=%2Fo%2F0190f000-0000-7000-8000-000000000000%2Fw%2Fx$/);
    await expect(page.getByTestId('shell.signin')).toHaveCount(0);
    await page.goto('/nowhere');
    await expect(page.getByTestId('notfound.title')).toBeVisible();
    await expect(page.getByTestId('shell.header')).toBeVisible();
    await expect(page.getByTestId('shell.signin')).toBeVisible();
  },
);
