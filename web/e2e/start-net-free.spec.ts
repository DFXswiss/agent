// The start page of net free (06-web.md section 4.0, ADR-1189) against the real hub, on the desktop and both phones:
// with the switch `start_net_free` on (set by the spec, `startNetFree` of the fixtures), a new user finds Home in the
// form of the DFX Work prototype without the composer - the organization card with its five task states (the page's
// one summary), the numbers "Waiting for you" and "My open tasks", "Model availability" with the empty text of "My
// subscriptions" and the token use per hour alone, and the quiet link "Situations" to the sub-page of the situations -
// and nothing of the situation view and no single task, without an accessibility finding. With the switch off the start page is Home with its composer. The figure and the charts of a
// measured subscription are in `e2e/devices/start-net-free.spec.ts` (the device double logs it in and measures it).
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { axeViolations } from './helpers/layout-checks.ts';
import { onboard } from './helpers/onboard.ts';

test.describe('with the switch on', () => {
  test.use({ startNetFree: true });

  test('a new user sees the five task states, the empty model availability and the link to the situations', async ({
    page,
    baseURL,
  }) => {
    await addAuthenticator(page);
    const user = await onboard(page, { origin: baseURL! });
    await expect(page).toHaveURL(new RegExp(`/o/${user.org}$`));
    const start = page.getByTestId('home.netfree');
    await expect(start).toBeVisible();
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Home');
    // the page's one summary: the five task states of the organization card
    await expect(page.getByTestId('home.org-card.tiles').getByRole('link')).toHaveCount(5);
    // before them the first tile, the deploy requests that wait for the user, also while none does (ADR-3861)
    await expect(page.getByTestId('home.deploys')).toHaveAttribute('data-count', '0');
    await expect(page.getByTestId('home.availability.empty')).toContainText('No subscription yet.');
    // no course of net free without a subscription; the token use per hour in the one period of the page
    await expect(page.getByTestId('subscriptions.history')).toHaveCount(0);
    await expect(page.getByTestId('home.availability.charts').getByTestId('subscriptions.hours')).toBeVisible();
    await expect(page.getByTestId('subscriptions.hours.range')).toHaveCount(0);
    await expect(page.getByTestId('home.period.24h')).toHaveAttribute('aria-checked', 'true');
    await expect(page.getByTestId('home.steps')).toHaveAttribute('data-count', '0');
    await expect(page.getByTestId('home.card.waiting')).toBeVisible();
    await expect(page.getByTestId('home.card.mine')).toBeVisible();
    // nothing of the situation view: no situation tiles, no composer, no list of a situation
    for (const gone of ['overview', 'composer.prompt', 'attention.list', 'agents.switch'])
      await expect(page.getByTestId(gone)).toHaveCount(0);
    expect(await axeViolations(page)).toEqual([]);
    await page.getByTestId('home.situations').click();
    await expect(page).toHaveURL(new RegExp(`/o/${user.org}/situation$`));
    await expect(page.getByTestId('overview')).toBeVisible();
  });
});

test.describe('with the switch off', () => {
  test.use({ startNetFree: false });

  test('the start page is Home with its composer and the link to the situations', async ({ page, baseURL }) => {
    await addAuthenticator(page);
    await onboard(page, { origin: baseURL! });
    await expect(page.getByTestId('home.screen')).toBeVisible();
    await expect(page.getByTestId('home.new.toggle')).toBeVisible();
    await expect(page.getByTestId('home.situations')).toBeVisible();
    await expect(page.getByTestId('overview')).toHaveCount(0);
    await expect(page.getByTestId('home.netfree')).toHaveCount(0);
  });
});
