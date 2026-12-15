// The start page of net free (06-web.md section 4.0, ADR-1189) against the real hub, on the desktop and both phones:
// with the switch `start_net_free` on (set by the spec, `startNetFree` of the fixtures), a new user without a
// subscription finds on the start page what "My subscriptions" says to them – the empty text – and the link there,
// one heading and nothing of the situation view, without an accessibility finding. With the switch off the
// start page is the situation view of before. The figure and the chart of a measured subscription are in
// `e2e/devices/start-net-free.spec.ts` (the device double logs it in and measures it).
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { axeViolations } from './helpers/layout-checks.ts';
import { onboard } from './helpers/onboard.ts';

test.describe('with the switch on', () => {
  test.use({ startNetFree: true });

  test('a new user sees the empty text of "My subscriptions" and the way there, nothing else', async ({
    page,
    baseURL,
  }) => {
    await addAuthenticator(page);
    const user = await onboard(page, { origin: baseURL! });
    await expect(page).toHaveURL(new RegExp(`/o/${user.org}$`));
    const start = page.getByTestId('home.netfree');
    await expect(start).toBeVisible();
    await expect(page.getByTestId('home.netfree.empty')).toContainText('No subscription yet.');
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Home');
    // nothing of the situation view: no tiles, no "New task", no composer, no list
    for (const gone of ['overview', 'home.new.toggle', 'composer.prompt', 'attention.list', 'agents.switch'])
      await expect(page.getByTestId(gone)).toHaveCount(0);
    expect(await axeViolations(page)).toEqual([]);
    await page.getByTestId('home.netfree.subscriptions').click();
    await expect(page).toHaveURL(/\/subscriptions$/);
    await expect(page.getByTestId('subscriptions.empty')).toBeVisible();
  });
});

test.describe('with the switch off', () => {
  test.use({ startNetFree: false });

  test('the start page is the situation view of before', async ({ page, baseURL }) => {
    await addAuthenticator(page);
    await onboard(page, { origin: baseURL! });
    await expect(page.getByTestId('home.screen')).toBeVisible();
    await expect(page.getByTestId('overview')).toBeVisible();
    await expect(page.getByTestId('home.netfree')).toHaveCount(0);
  });
});
