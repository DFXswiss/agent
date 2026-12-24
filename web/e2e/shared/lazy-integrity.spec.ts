// KOR-04 (04-crypto.md section 9, 06-web.md section 10.2): the lazily loaded chunk of the security page loads through a link
// with the integrity `index.html` names for it. The refusal of a changed chunk is in `../lazy-integrity.spec.ts`.
import { expect, test, topic } from '../fixtures/environment.ts';

test(
  'the unchanged chunk loads through the checked link',
  topic('Security', 'Delivery', 'Program parts loaded later are checked'),
  async ({ page }) => {
    await page.goto('/security');
    await expect(page.getByTestId('security.build-hash')).toBeVisible();
    const table = await page.locator('meta[name="asset-integrity"]').getAttribute('content');
    const link = page.locator('link[rel="modulepreload"][href*="/assets/screens-"]');
    const href = new URL((await link.getAttribute('href'))!).pathname;
    expect(table!.split(' ')).toContain(href);
    expect(table!.split(' ')[table!.split(' ').indexOf(href) + 1]).toBe(await link.getAttribute('integrity'));
  },
);
