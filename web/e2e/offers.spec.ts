// The prices of the public page `/offers` (06-web.md section 2.4b, KONZEPT E-84 point 8) on the desktop and both phone
// projects, without sign-in: what the real route `GET /v1/public/vm-offers` of the test hub answers (ADR-1085 D14; no
// price list in force there, so the prices of the list of 2026-12-14 with `charged` false), and a neutral notice while the
// route does not answer. The sizes, the Mac and the calculator are in `shared/offers.spec.ts`.
import { expect, test } from './fixtures/test.ts';

/** The route of the offers on the hub. */
const OFFERS_ROUTE = '**/v1/public/vm-offers?*';

test('the prices are those of the advertised price list, which charges nothing', async ({ page }) => {
  await page.goto('/offers');
  await expect(page.getByTestId('offers.offer').last().getByTestId('offers.offer.price')).toHaveText('$0.8640');
  await expect(page.getByTestId('offers.not-charged')).toBeVisible();
  await expect(page.getByTestId('offers.mac.price')).toContainText('$0.8640');
  await expect(page.getByTestId('offers.mac.price')).toContainText('as much as an Ubuntu VM with 12 CPU cores');
  // the minimum shows with the switch `mac_booking` on (the 24 hours of a booking, the macOS licence) and off (those of an
  // assignment under the price list of 2026-12-14)
  await expect(page.getByTestId('offers.mac.minimum')).toContainText('24 hours');
  await expect(page.getByTestId('offers.mac.minimum')).toContainText('$20.74');
});

test('without an answer of the route the prices show a neutral notice', async ({ page }) => {
  await page.route(OFFERS_ROUTE, (route) => route.fulfill({ status: 503, json: { error: 'unavailable' } }));
  await page.goto('/offers');
  await expect(page.getByTestId('offers.unavailable')).toBeVisible();
  await expect(page.getByTestId('offers.offer')).toHaveCount(0);
  await expect(page.getByTestId('offers.calc')).toHaveCount(0);
});
