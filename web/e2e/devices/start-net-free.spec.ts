// The start page of net free (06-web.md section 4.0, ADR-1189) against the real hub with a measured subscription, on
// the desktop and both phones: with the switch `start_net_free` on (set by the spec, `startNetFree` of the fixtures)
// the card "Model availability" of the start page shows the net free share of DFX Workspace that "My subscriptions"
// shows from the same hub, the usable subscriptions and the trend of the last 24 hours, links "My subscriptions", and
// the page has no accessibility finding.
import { expect, test } from '../fixtures/test.ts';
import { answer, reportQuotas } from '../helpers/credentials.ts';
import { axeViolations } from '../helpers/layout-checks.ts';
import { freshUser } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

test.use({ startNetFree: true });

test('the start page shows net free of DFX Workspace and its trend as "My subscriptions" does', async ({
  page,
  baseURL,
}) => {
  const user = await freshUser(page, baseURL!);
  const api = await PageUser.open(page, user.recoveryCode);
  // a subscription of the user's own, logged in by the device double (as `devices/subscriptions.spec.ts` does)
  await page.goto('/subscriptions/access');
  await page.getByTestId('login.submit').click();
  await page.getByTestId('claude.connect').click();
  await expect(page.getByTestId('claude.devices.select')).toHaveValue(user.device);
  await page.getByTestId('claude.start').click();
  await expect(page.getByTestId('claude.waiting')).toBeVisible();
  await answer(user.device, [{ body: { step: 'authorize', url: 'https://claude.ai/oauth/authorize?code=true' } }]);
  await expect(page.getByTestId('claude.authorize.open')).toBeVisible();
  await page.getByTestId('claude.code').fill('the-code#state');
  await page.getByTestId('claude.code.send').click();
  await expect(page.getByTestId('claude.code.send')).toHaveText('Code sent');
  await answer(user.device, [
    {
      body: { step: 'done', email: 'seat-9@example.com' },
      final: true,
      store: { kind: 'claude_subscription', email: 'seat-9@example.com' },
    },
  ]);
  await expect(page.getByTestId('claude.connected')).toBeVisible();
  // 5 hours 59 % × week 50 % left = net 29.5 %
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 41, resets_in_s: 3 * 3600 },
    { window: 'seven_day', used_percent: 50, resets_in_s: 6 * 86400 },
  ]);
  await page.goto(`/o/${user.org}`);
  await page.getByTestId('login.submit').click();
  const card = page.getByTestId('home.availability');
  const free = card.getByTestId('home.availability.free');
  await expect(free).toHaveText('29.5% free');
  await expect(card.getByTestId('home.availability.usable')).toHaveText(/^1 of 1 /);
  // the trend of the last 24 hours (and the hub's preview beside it)
  await expect(card.getByTestId('home.availability.trend')).toBeVisible();
  // the full course with its ranges, preview and milestones stays on "My subscriptions"
  await expect(page.getByTestId('subscriptions.history')).toHaveCount(0);
  await expect(page.getByTestId('subscriptions.preview.milestones')).toHaveCount(0);
  expect(await axeViolations(page)).toEqual([]);
  // the same share on "My subscriptions", its one place, which the card links
  await card.getByTestId('home.availability.subscriptions').click();
  await expect(page).toHaveURL(/\/subscriptions$/);
  await expect(page.getByTestId('subscriptions.overview.figure.free')).toContainText('29.5%');
});
