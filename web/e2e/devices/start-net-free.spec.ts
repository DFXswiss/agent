// The start page of net free (06-web.md section 4.0, ADR-1189) against the real hub with a measured subscription, on
// the desktop and both phones: with the switch `start_net_free` on (set by the spec, `startNetFree` of the fixtures)
// the start page shows the figure "Net free (DFX Workspace)" with exactly the text "My subscriptions" shows from the
// same hub, beside the range (by keyboard as well) and the preview in one row, and the course "Net free over time"
// with its data table, whose control a keyboard reaches (out of sight until it has the focus), without the milestones
// "When free again" and without an accessibility finding; "My subscriptions" shows the same figure.
import { expect, test } from '../fixtures/test.ts';
import { answer, reportQuotas } from '../helpers/credentials.ts';
import { axeViolations } from '../helpers/layout-checks.ts';
import { freshUser } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

test.use({ startNetFree: true });

test('the start page shows net free of DFX Workspace and its course as "My subscriptions" does', async ({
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
  const free = page.getByTestId('home.netfree.overview.figure.free');
  await expect(free).toContainText('Net free (DFX Workspace)');
  await expect(free).toContainText('29.5%');
  const chart = page.getByTestId('home.netfree.chart');
  // the figure in the one row of the range and the preview
  await expect(chart.getByTestId('home.netfree.chart.head')).toContainText('Net free (DFX Workspace)');
  await expect(chart.getByTestId('monitoring.chart')).toContainText('Net free over time');
  await expect(chart.getByTestId('subscriptions.preview.switch')).toBeChecked();
  // the milestones "When free again" stay on "My subscriptions"
  await expect(page.getByTestId('subscriptions.preview.milestones')).toHaveCount(0);
  // the range by keyboard: the radio of 24 hours, then the next one
  const history = chart.getByTestId('subscriptions.history');
  await expect(history).toHaveAttribute('data-range', '24h');
  await chart.getByTestId('subscriptions.history.range.24h').focus();
  await page.keyboard.press('ArrowRight');
  await expect(history).toHaveAttribute('data-range', '7d');
  await expect(chart.getByTestId('subscriptions.history.range.7d')).toBeFocused();
  // the data table with the exact values, opened by the keyboard: its control is out of sight until it has the focus
  await expect(chart.getByTestId('monitoring.chart')).toBeVisible();
  const toggle = chart.getByTestId('monitoring.chart.table-toggle');
  await expect(toggle).toHaveClass(/\bsr-only\b/);
  await toggle.focus();
  await page.keyboard.press('Enter');
  await expect(chart.getByTestId('monitoring.chart.table.row').first()).toBeVisible();
  expect(await axeViolations(page)).toEqual([]);
  // the same text on "My subscriptions", its one place
  const shown = await free.textContent();
  await page.goto('/subscriptions');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('subscriptions.overview.figure.free')).toHaveText(shown!);
});
