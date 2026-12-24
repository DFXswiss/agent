// The way to the security page (06-web.md section 10.5), on the desktop and both phone projects: the section security of the
// landing page links to it, no page has a footer link to it, and it speaks German. What it says about the delivered build
// is in `../security.spec.ts`.
import { expect, test, topic } from '../fixtures/environment.ts';

test(
  'is linked from the landing page, not from a footer, and speaks German',
  topic('Security', 'Security page', 'Security page opens from the start page in German'),
  async ({ newContext }) => {
    const context = await newContext({ locale: 'de-CH' });
    const page = await context.newPage();
    await page.goto('/login');
    await expect(page.getByTestId('login.submit')).toBeEnabled();
    await expect(page.locator('footer')).toHaveCount(0);
    await page.goto('/');
    await expect(page.getByTestId('landing.footer').locator('a[href="/security"]')).toHaveCount(0);
    await page.getByTestId('landing.security.link').click();
    await expect(page).toHaveURL('/security');
    await expect(page.locator('footer')).toHaveCount(0);
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Sicherheit');
    await expect(page.getByTestId('security.javascript')).toContainText('Build-Hash');
  },
);
