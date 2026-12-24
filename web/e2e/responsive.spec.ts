// The blocking error pages of 06-web.md section 12.6 on the desktop and both phone projects (WEB-13): no horizontal scrolling
// at 360 px, touch targets ≥ 44 × 44 px, no serious or critical axe-core violation, no CSP violation (fixture). The
// anonymous routes are swept by `shared/responsive.spec.ts`, the signed-in ones by `devices/responsive.spec.ts`.
import { expect, test } from './fixtures/test.ts';
import { problemsOf } from './helpers/layout-checks.ts';

test('the blocking error pages pass the checks', async ({ page }) => {
  // hub unavailable (503) at start
  await page.route('**/v1/config', (route) => route.fulfill({ status: 503, json: { error: 'unavailable' } }));
  expect(await problemsOf(page, '/login', 'error.page')).toEqual([]);
  await page.unroute('**/v1/config');
  // a browser without passkeys
  await page.addInitScript({ content: 'delete window.PublicKeyCredential;' });
  expect(await problemsOf(page, '/login', 'shell.unsupported')).toEqual([]);
});
