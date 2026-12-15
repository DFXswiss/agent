// The start page of net free (06-web.md section 4.0, ADR-1189) against the real hub, on the desktop and both phones:
// with the switch `start_net_free` on (set by the spec, `startNetFree` of the fixtures), a new user without a
// subscription finds on the start page what "My subscriptions" says to them – the empty text –, the overview of the
// tasks as numbers only, each a link to the sub-page of its situation, one heading for screen readers and nothing else
// of the situation view, without an accessibility finding. With the switch off the start page is the situation view of
// before. The figure and the chart of a measured subscription are in `e2e/devices/start-net-free.spec.ts` (the device
// double logs it in and measures it).
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { axeViolations } from './helpers/layout-checks.ts';
import { onboard } from './helpers/onboard.ts';

test.describe('with the switch on', () => {
  test.use({ startNetFree: true });

  test('a new user sees the empty text of "My subscriptions" and the overview of the tasks, nothing else', async ({
    page,
    baseURL,
  }) => {
    await addAuthenticator(page);
    const user = await onboard(page, { origin: baseURL! });
    await expect(page).toHaveURL(new RegExp(`/o/${user.org}$`));
    const start = page.getByTestId('home.netfree');
    await expect(start).toBeVisible();
    await expect(page.getByTestId('home.netfree.empty')).toContainText('No subscription yet.');
    // the page's heading for screen readers only, no link to "My subscriptions"
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Home');
    await expect(page.getByRole('heading', { level: 1 })).toHaveClass(/\bsr-only\b/);
    await expect(start.locator('a[href="/subscriptions"]')).toHaveCount(0);
    // the overview of the tasks: the hub's numbers of five situations as figures (six with the figure of net free, which
    // a user without a subscription does not see), each a link to its sub-page; "Result ready" behind "More situations"
    const tasks = page.getByTestId('home.netfree.tasks');
    await expect(tasks.getByTestId('home.netfree.tasks.total')).toHaveAttribute('data-count', /^\d+$/);
    await expect(tasks.getByTestId('home.netfree.tasks.link')).toHaveCount(5);
    await expect(tasks.locator('[data-tile="result"]')).toHaveCount(0);
    // nothing of the situation view: no tiles, no "New task", no composer, no list
    for (const gone of ['overview', 'home.new.toggle', 'composer.prompt', 'attention.list', 'agents.switch'])
      await expect(page.getByTestId(gone)).toHaveCount(0);
    expect(await axeViolations(page)).toEqual([]);
    await tasks.getByRole('link', { name: /^Waiting for an answer: / }).click();
    await expect(page).toHaveURL(new RegExp(`/o/${user.org}/situation\\?show=answer$`));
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
