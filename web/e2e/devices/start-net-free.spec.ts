// The start page of net free (06-web.md section 4.0, ADR-1189) against the real hub with a measured, used subscription, on
// the desktop and both phones: with the switch `start_net_free` on (set by the spec, `startNetFree` of the fixtures)
// the card "Model availability" of the start page shows the net free share of DFX Workspace that "My subscriptions"
// shows from the same hub, the usable subscriptions and, one below the other over the full width, the two charts of that
// page - the course of net free and the token use per hour -, links "My subscriptions", and the page has no
// accessibility finding.
import { expect, test } from '../fixtures/test.ts';
import { answer, reportQuotas } from '../helpers/credentials.ts';
import { expectStacked, expectStackedAtEveryWidth } from '../helpers/charts.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { choosePeriod } from '../helpers/home.ts';
import { axeViolations, layoutProblems } from '../helpers/layout-checks.ts';
import { seedUsage } from '../helpers/monitoring.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

test.use({ startNetFree: true });

test('the start page shows net free of DFX Workspace and the two charts as "My subscriptions" does', async ({
  page,
  baseURL,
}, info) => {
  // a login, a task and two pages, each measured at three widths
  test.setTimeout(120_000);
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  const api = await PageUser.open(page, user.recoveryCode);
  // a subscription of the user's own, logged in by the device double (as `devices/subscriptions.spec.ts` does)
  await page.goto('/subscriptions/access');
  await page.getByTestId('login.submit').click();
  await page.getByTestId('claude.connect').click();
  await expect(page.getByTestId('claude.devices.select')).toHaveValue(user.device);
  await page.getByTestId('claude.email').fill('claude@example.com');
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
  // the use of the subscription in the hour that holds now: without any, "Token use per hour" says "No data" and draws
  // nothing
  const listed = (await api.request('GET', '/v1/me/subscriptions')) as { subscriptions: { id: string }[] };
  await page.goto(`/o/${user.org}`);
  await page.getByTestId('login.submit').click();
  const task = await sendPrompt(page, 'Use the subscription');
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  await seedUsage(user.device, main.session_id, {
    input_tokens: 12_000,
    output_tokens: 800,
    cache_read_tokens: 4_000,
    cache_write_tokens: 200,
    subscription_id: listed.subscriptions[0]!.id,
    triggered_by: api.userId,
  });
  await page.goto(`/o/${user.org}`);
  await page.getByTestId('login.submit').click();
  const card = page.getByTestId('home.availability');
  const free = card.getByTestId('home.availability.free');
  await expect(free).toHaveText('29.5% free');
  await expect(card.getByTestId('home.availability.usable')).toHaveText(/^1 of 1 /);
  // the two charts of "My subscriptions" (ADR-1189 §11) on the one period of the page (ADR-3861) and one time axis, the
  // drawings as wide as their cards on a phone, a tablet and a desktop
  const charts = card.getByTestId('home.availability.charts');
  await expectStackedAtEveryWidth(page, charts);
  await expect(charts.getByRole('radio')).toHaveCount(0);
  await choosePeriod(page, '7d');
  await expect(page).toHaveURL(/[?&]range=7d(&|$)/);
  for (const chart of ['subscriptions.history', 'subscriptions.hours'])
    await expect(charts.getByTestId(chart)).toHaveAttribute('data-range', '7d');
  await expectStacked(charts);
  // the milestones stay on "My subscriptions"
  await expect(page.getByTestId('subscriptions.preview.milestones')).toHaveCount(0);
  expect(await layoutProblems(page)).toEqual([]);
  expect(await axeViolations(page)).toEqual([]);
  // the same share on "My subscriptions", its one place, which the card links
  await card.getByTestId('home.availability.subscriptions').click();
  await expect(page).toHaveURL(/\/subscriptions$/);
  await expect(page.getByTestId('subscriptions.overview.figure.free')).toContainText('29.5%');
  const both = page.getByTestId('subscriptions.charts');
  await expectStackedAtEveryWidth(page, both);
  // with the preview switched off as well
  await both.getByTestId('subscriptions.preview.switch').uncheck();
  await expectStackedAtEveryWidth(page, both);
  await page.screenshot({ path: info.outputPath('preview-off.png'), fullPage: true });
});
