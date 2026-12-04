// "My subscriptions" with readings (KOR-68, ADR-091, rule E-30) against the real hub and the device double: the device
// logs the user's subscription in (relay, it stores the record) and reports its windows; the card on the home page
// and the page show what is left in three levels – the total, a click the subscription with its one line, a click its
// 5 hours and week with their resets –, "Fable" on and off and "least free first" – on the desktop
// and on both phones (layout, touch targets and accessibility). The page shows every subscription once (06-web.md
// section 12.3b): in its category ("DFX Workspace" by its use), with what the former table showed on its third level and
// an (i) at every figure. The pictures of the card and the page – light and with a dark colour scheme requested – are
// kept in the test output. "Who used how much" (KOR-75, ADR-103): the
// device reports a session's tokens on that subscription; the sub-page `/subscriptions/usage`, linked from the page and
// opened directly, shows the person, the tokens and the estimated share of the measured 5-hour window, then the week
// and a chosen span. The course of "net free" (SUB-HISTORY, ADR-091 §3c):
// the measurement the hub kept is the chart's newest point at the top of the page – tooltip, data table, ranges and
// "Fable" – checked as text only (E-46); with the preview of the next 7 days (ADR-091 §3d): its switch, its sentence,
// its milestones, its marked values in the tooltip, the legend and the data table, and its value at now equal to the
// figure of the list.
import type { Page } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import { answer, reportQuotas } from '../helpers/credentials.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { seedUsage } from '../helpers/monitoring.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

type FreshUser = Awaited<ReturnType<typeof freshUser>>;

async function connectSubscription(
  page: Page,
  baseURL: string,
  email: string,
): Promise<{ user: FreshUser; api: PageUser }> {
  const user = await freshUser(page, baseURL);
  const api = await PageUser.open(page, user.recoveryCode);
  await page.goto('/settings');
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
    { body: { step: 'done', email }, final: true, store: { kind: 'claude_subscription', email } },
  ]);
  await expect(page.getByTestId('claude.connected')).toBeVisible();
  return { user, api };
}

test('who used how much: the person, the tokens and the estimated share per period', async ({
  page,
  baseURL,
}, info) => {
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  const api = await PageUser.open(page, user.recoveryCode);
  await page.goto('/settings');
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
      body: { step: 'done', email: 'seat-2@example.com' },
      final: true,
      store: { kind: 'claude_subscription', email: 'seat-2@example.com' },
    },
  ]);
  await expect(page.getByTestId('claude.connected')).toBeVisible();
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 40, resets_in_s: 2 * 3600 },
    { window: 'seven_day', used_percent: 10, resets_in_s: 5 * 86400 },
  ]);
  const listed = (await api.request('GET', '/v1/me/subscriptions')) as { subscriptions: { id: string }[] };
  const subscription = listed.subscriptions[0]!.id;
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
    subscription_id: subscription,
    triggered_by: api.userId,
  });
  await page.goto('/subscriptions');
  await page.getByTestId('login.submit').click();
  // "My subscriptions" no longer shows the overview: its own sub-page, linked below the heading
  await expect(page.getByTestId('subscriptions.add')).toBeVisible();
  await expect(page.getByTestId('subusage.section')).toHaveCount(0);
  await page.getByTestId('subscriptions.usage.link').click();
  await expect(page).toHaveURL(/\/subscriptions\/usage$/);
  const section = page.getByTestId('subusage.section');
  await expect(section).toBeVisible();
  const block = section.getByTestId('subusage.subscription');
  await expect(block).toHaveAttribute('data-key', subscription);
  await expect(block.getByTestId('subusage.measured')).toContainText('40%');
  const person = block.getByTestId('subusage.person');
  await expect(person).toHaveAttribute('data-user', api.userId);
  await expect(person).toContainText('you');
  await expect(person.getByTestId('subusage.tokens')).toHaveText('17K');
  // the only person used all tokens: the estimated share is the whole measured use of the window
  await expect(person.getByTestId('subusage.estimated')).toHaveText('≈ 40%');
  await expect(section.getByTestId('subusage.estimate-note')).toContainText('estimate');
  await expect(section.getByTestId('subusage.dfx.link')).toHaveAttribute('href', '/settings#billing');
  await page.screenshot({ path: info.outputPath('usage.png'), fullPage: true });
  expect(await layoutProblems(page)).toEqual([]);
  await section.getByTestId('subusage.period.week').check();
  await expect(block.getByTestId('subusage.estimated')).toHaveText('≈ 10%');
  await section.getByTestId('subusage.period.range').check();
  await expect(section.getByTestId('subusage.estimate-note')).toContainText('measures no quota');
  await expect(block.getByTestId('subusage.estimated')).toHaveText('—');
  await expect(person.getByTestId('subusage.tokens')).toHaveText('17K');
  expect(await layoutProblems(page)).toEqual([]);
  // a deep link opens the sub-page directly, and its link leads back to "My subscriptions"
  await page.goto('/subscriptions/usage');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('subusage.section').getByTestId('subusage.subscription')).toHaveAttribute(
    'data-key',
    subscription,
  );
  await page.getByTestId('subscriptions.usage.back').click();
  await expect(page).toHaveURL(/\/subscriptions$/);
  await expect(page.getByTestId('subscriptions.page')).toBeVisible();
});

test('"net free" over time stands at the top: a line per category and provider, its values, ranges and "Fable"', async ({
  page,
  baseURL,
}, info) => {
  const user = await freshUser(page, baseURL!);
  const api = await PageUser.open(page, user.recoveryCode);
  await page.goto('/settings');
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
      body: { step: 'done', email: 'seat-3@example.com' },
      final: true,
      store: { kind: 'claude_subscription', email: 'seat-3@example.com' },
    },
  ]);
  await expect(page.getByTestId('claude.connected')).toBeVisible();
  // the measurement the hub keeps as a sample of the course: 5 hours 59 % × week 50 % left = net 29.5 %; for Fable
  // 5 hours 59 % × the fuller week, the week of Fable with 18 % left = 10.6 %
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 41, resets_in_s: 3 * 3600 },
    { window: 'seven_day', used_percent: 50, resets_in_s: 6 * 86400 },
    { window: 'weekly:Fable', used_percent: 82, resets_in_s: 6 * 86400 },
  ]);
  await page.goto('/subscriptions');
  await page.getByTestId('login.submit').click();
  const history = page.getByTestId('subscriptions.history');
  await expect(history).toBeVisible();
  await expect(history.getByTestId('monitoring.chart')).toContainText('Net free over time');
  // at the very top, above the categories, which follow unchanged
  const above = await history.evaluate(
    (chart) =>
      chart.compareDocumentPosition(document.querySelector('[data-testid="subscriptions.sections"]')!) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  );
  expect(above).toBeTruthy();
  // the own subscription is in "DFX Workspace": its line is that category's total
  await expect(page.getByTestId('subscriptions.section.free')).toHaveText('net 29.5% free');
  // the preview of the next 7 days (ADR-091 §3d), on by default: the sentence above the chart, the milestones below –
  // 5 hours free again in 3 hours (100 % × 50 % → 50 %), everything at 100 % when the week resets in 6 days
  const toggle = history.getByTestId('subscriptions.preview.switch');
  await expect(toggle).toBeChecked();
  await expect(history.getByTestId('subscriptions.preview.note')).toContainText(
    '– every step is the reset of a window or a release.',
  );
  const line = history.getByTestId('subscriptions.preview.line');
  await expect(line).toHaveAttribute('data-line', 'workspace:claude');
  await expect(line.locator('[data-mark="50"]')).toHaveText(/^50% freefrom .+ \(in [23] h \d+ min\)$/);
  for (const mark of ['75', '100'])
    await expect(line.locator(`[data-mark="${mark}"]`)).toHaveText(
      new RegExp(`^${mark}% freefrom .+ \\(in [56] d \\d+ h\\)$`),
    );
  const phone = info.project.name.startsWith('mobile');
  if (phone) {
    // a sparkline of every line, labelled with its value at now (the list's figure, never a foreseen one) and the
    // preview's caption, with its dashed preview and the dot where the line reaches 100 %
    const spark = history.getByTestId('monitoring.chart.sparkline');
    await expect(spark).toHaveText('DFX Workspace · Claude: 29.5% (now) · Preview · without further use');
    await expect(spark.locator('path[data-part="preview"]')).toHaveCount(1);
    await expect(spark.locator('circle')).toHaveCount(1);
  } else {
    // the uPlot chart: legend and the tooltip with the exact value and time under the cursor; at the right end the
    // preview, marked as such
    const canvas = history.getByTestId('monitoring.chart.canvas');
    await expect(canvas).toBeVisible();
    await expect(canvas).toContainText('DFX Workspace · Claude · preview');
    const over = canvas.locator('.u-over');
    const box = (await over.boundingBox())!;
    await page.mouse.move(box.x + box.width - 1, box.y + box.height / 2);
    const tooltip = history.getByTestId('monitoring.chart.tooltip');
    await expect(tooltip).toContainText('· preview');
    await expect(tooltip).toContainText('DFX Workspace · Claude: 100%');
  }
  // the exact values in the data table, newest first: the end of the preview, the 6 days, the 3 hours, now – the
  // figure the list shows –, then the steps measured; the steps before the measurement are gaps
  await history.getByTestId('monitoring.chart.table-toggle').click();
  const rows = history.getByTestId('monitoring.chart.table.row');
  await expect(rows).toHaveCount(288 + 4);
  await expect(rows.first()).toHaveAttribute('data-kind', 'preview');
  await expect(rows.first()).toContainText('· preview');
  await expect(rows.first()).toContainText('100%');
  await expect(rows.nth(2)).toContainText('50%');
  await expect(rows.nth(3)).toHaveAttribute('data-kind', 'now');
  await expect(rows.nth(3)).toContainText('29.5%');
  expect(await layoutProblems(page)).toEqual([]);
  // off: the chart is the course alone (the table stays open)
  await toggle.uncheck();
  await expect(history.getByTestId('subscriptions.preview.note')).toHaveCount(0);
  await expect(history.getByTestId('subscriptions.preview.milestones')).toHaveCount(0);
  if (!phone) {
    const over = history.getByTestId('monitoring.chart.canvas').locator('.u-over');
    const box = (await over.boundingBox())!;
    await page.mouse.move(box.x + box.width - 1, box.y + box.height / 2);
    await expect(history.getByTestId('monitoring.chart.tooltip')).toContainText('DFX Workspace · Claude: 29.5%');
    await expect(history.getByTestId('monitoring.chart.canvas')).not.toContainText('· preview');
  }
  await expect(rows).toHaveCount(288);
  await expect(rows.first()).toContainText('29.5%');
  await expect(rows.nth(20)).toContainText('–');
  expect(await layoutProblems(page)).toEqual([]);
  // the short ranges in the hub's 5-minute steps, read without a refusal: 1 hour in 12 steps, 5 hours in 60, the
  // newest with the measurement
  for (const [range, steps] of [
    ['1h', 12],
    ['5h', 60],
  ] as const) {
    await history.getByTestId(`subscriptions.history.range.${range}`).click();
    await expect(history).toHaveAttribute('data-range', range);
    await history.getByTestId('monitoring.chart.table-toggle').click();
    await expect(rows).toHaveCount(steps);
    await expect(rows.first()).toContainText('%');
    await expect(history.getByTestId('subscriptions.history.failed')).toHaveCount(0);
  }
  // the range switch: the week in half-hour steps
  await history.getByTestId('subscriptions.history.range.7d').click();
  await expect(history).toHaveAttribute('data-range', '7d');
  // the chart of the new range opens with its table closed
  await history.getByTestId('monitoring.chart.table-toggle').click();
  await expect(rows).toHaveCount(336);
  await expect(rows.first()).toContainText('29.5%');
  // the switch "Fable" of the page: the course of what is left for Fable
  await page.getByTestId('subscriptions.fable').check();
  await expect(history.getByTestId('monitoring.chart')).toContainText('Net free for Fable over time');
  await expect(history.getByTestId('monitoring.chart.table.row').first()).toContainText('10.6%');
  expect(await layoutProblems(page)).toEqual([]);
  // the preview follows "Fable" as the list does: its value at now is the figure the list shows
  await toggle.check();
  const listed = /net (.+%) free/.exec((await page.getByTestId('subscriptions.section.free').textContent())!)![1]!;
  await expect(history.locator('[data-testid="monitoring.chart.table.row"][data-kind="now"]')).toContainText(listed);
  await expect(history.getByTestId('subscriptions.preview.line')).toBeVisible();
  expect(await layoutProblems(page)).toEqual([]);
});

test('"Fable": on all three levels only what is left for Fable, off no Fable information', async ({
  page,
  baseURL,
}, info) => {
  const user = await freshUser(page, baseURL!);
  const api = await PageUser.open(page, user.recoveryCode);
  await page.goto('/settings');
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
    { body: { step: 'done' }, final: true, store: { kind: 'claude_subscription', email: null } },
  ]);
  await expect(page.getByTestId('claude.connected')).toBeVisible();
  // the week of Fable used up while the 5 hours and the week have room
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 20, resets_in_s: 3 * 3600 },
    { window: 'seven_day', used_percent: 40, resets_in_s: 6 * 86400 },
    { window: 'weekly:Fable', used_percent: 100, resets_in_s: 6 * 86400 },
  ]);
  await page.goto('/subscriptions');
  await page.getByTestId('login.submit').click();
  const fable = page.getByTestId('subscriptions.fable');
  const providers = page.getByTestId('subscriptions.sections');
  await expect(fable).not.toBeChecked();
  // the page shows the subscription once: no table
  await expect(page.getByTestId('subscriptions.table')).toHaveCount(0);
  // off, level 1: no Fable information; usable, 5 hours 80 % × week 60 % = 48 %
  await expect(page.getByTestId('subscriptions.section.free')).toHaveText('net 48% free');
  await expect(page.getByTestId('subscriptions.section.usable')).toHaveText('usable now: 1 of 1');
  await expect(page.getByTestId('subscriptions.section.release')).toHaveCount(0);
  // levels 2 and 3: still no Fable information; the 5 hours and the week
  await page.getByTestId('subscriptions.section.toggle').click();
  const account = page.getByTestId('subscriptions.account');
  await account.getByTestId('subscriptions.account.toggle').click();
  const windows = account.getByTestId('subscriptions.account.window');
  await expect(windows).toHaveCount(2);
  await expect(windows.nth(1)).toHaveAttribute('data-window', 'seven_day');
  await expect(providers).not.toContainText('Fable');
  await expect(account).toHaveAttribute('data-usable', 'yes');
  // on: only what is left for Fable – its week used up: 0 %, not usable until it resets, on all three levels
  await fable.check();
  await expect(page.getByTestId('subscriptions.section.free')).toHaveText('net 0% free');
  await expect(page.getByTestId('subscriptions.section.usable')).toHaveText('usable now: 0 of 1');
  await expect(page.getByTestId('subscriptions.section.release')).toContainText('next release');
  await expect(account).toHaveAttribute('data-usable', 'no');
  await expect(account.getByTestId('subscriptions.account.free')).toHaveText('net 0% free');
  await expect(account.getByTestId('subscriptions.account.when')).toContainText('usable again');
  // level 3: every window Fable use counts in – the 5 hours, the week and the week of Fable
  await expect(windows).toHaveCount(3);
  await expect(windows.nth(0)).toHaveAttribute('data-window', 'five_hour');
  await expect(windows.nth(1)).toHaveAttribute('data-window', 'seven_day');
  await expect(windows.nth(2)).toHaveAttribute('data-window', 'weekly:Fable');
  await expect(windows.nth(2).getByTestId('subscriptions.account.window.free')).toHaveText('0% free');
  await page.screenshot({ path: info.outputPath('page-fable.png'), fullPage: true });
  expect(await layoutProblems(page)).toEqual([]);
  // off again: the figures without Fable
  await fable.uncheck();
  await expect(page.getByTestId('subscriptions.section.free')).toHaveText('net 48% free');
  await expect(providers).not.toContainText('Fable');
  // half of the week of Fable left, the week 70 % free: on, 5 hours 90 % × the fuller week (Fable, 50 %) = 45 %
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 10, resets_in_s: 3 * 3600 },
    { window: 'seven_day', used_percent: 30, resets_in_s: 6 * 86400 },
    { window: 'weekly:Fable', used_percent: 50, resets_in_s: 6 * 86400 },
  ]);
  await page.goto('/subscriptions');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('subscriptions.section.free')).toHaveText('net 63% free');
  await fable.check();
  await expect(page.getByTestId('subscriptions.section.free')).toHaveText('net 45% free');
  await expect(page.getByTestId('subscriptions.section.usable')).toHaveText('usable now: 1 of 1');
  // the general week fuller than the week of Fable (90 % against 20 % used): before the fix the switch showed 5 hours
  // 90 % × week of Fable 80 % = 72 % beside the general 9 %; now the week binds Fable too – 90 % × 10 % = 9 % both ways
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 10, resets_in_s: 3 * 3600 },
    { window: 'seven_day', used_percent: 90, resets_in_s: 6 * 86400 },
    { window: 'weekly:Fable', used_percent: 20, resets_in_s: 6 * 86400 },
  ]);
  await page.goto('/subscriptions');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('subscriptions.section.free')).toHaveText('net 9% free');
  await fable.check();
  await expect(page.getByTestId('subscriptions.section.free')).toHaveText('net 9% free');
  await page.getByTestId('subscriptions.section.why').click();
  await expect(page.getByTestId('subscriptions.why.mode')).toContainText(
    'from a reading with “Fable only”: 5 hours × the fuller of the week and the week of Fable',
  );
  await expect(page.getByTestId('subscriptions.why.mode.file')).toHaveCount(0);
  await page.keyboard.press('Escape');
});

test('the readings and owner actions show once, in their category on three levels, sorted, with an (i) at every figure', async ({
  page,
  baseURL,
}, info) => {
  await page.clock.install({ time: new Date() });
  const { user, api } = await connectSubscription(page, baseURL!, 'seat-1@example.com');
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 41, resets_in_s: 3 * 3600 + 12 * 60 },
    { window: 'seven_day', used_percent: 82, resets_in_s: 6 * 86400 },
    { window: 'weekly:opus', used_percent: 21 },
  ]);
  await page.goto(`/o/${user.org}`);
  await page.getByTestId('login.submit').click();
  const card = page.getByTestId('subscriptions.card');
  // level 1: the total – one subscription, net its product 5 hours 59 % × week 18 % = 10.6 %
  await expect(card.getByTestId('subscriptions.provider.total')).toHaveText('1 subscription');
  await expect(card.getByTestId('subscriptions.provider.usable')).toHaveText('usable now: 1 of 1');
  await expect(card.getByTestId('subscriptions.provider.free')).toHaveText('net 10.6% free');
  await expect(card.getByTestId('subscriptions.provider.bar')).toHaveAttribute('data-level', 'warn');
  await expect(card.getByTestId('subscriptions.provider.release')).toHaveCount(0);
  await expect(card.getByTestId('subscriptions.account')).toHaveCount(0);
  // level 2: a click lists the subscription with its one line
  await card.getByTestId('subscriptions.provider.toggle').click();
  const account = card.getByTestId('subscriptions.account');
  await expect(account).toContainText('seat-1@example.com');
  await expect(account).toHaveAttribute('data-usable', 'yes');
  await expect(account.getByTestId('subscriptions.account.state')).toHaveText('usable');
  await expect(account.getByTestId('subscriptions.account.when')).toContainText(
    /^resets .+ \(in (5 d 23 h|6 d 0 h)\)$/,
  );
  await expect(account.getByTestId('subscriptions.account.free')).toHaveText('net 10.6% free');
  await expect(account.getByTestId('subscriptions.account.window')).toHaveCount(0);
  // level 3: a click on the subscription shows its 5 hours and its week with their resets (no week per model)
  await account.getByTestId('subscriptions.account.toggle').click();
  const windows = account.getByTestId('subscriptions.account.window');
  await expect(windows).toHaveCount(2);
  await expect(windows.nth(0)).toHaveAttribute('data-window', 'five_hour');
  await expect(windows.nth(0).getByTestId('subscriptions.account.window.free')).toHaveText('59% free');
  await expect(windows.nth(0).getByTestId('subscriptions.account.reset')).toContainText(
    /^resets .+ \(in 3 h 1[12] min\)$/,
  );
  await expect(windows.nth(1)).toHaveAttribute('data-window', 'seven_day');
  await expect(windows.nth(1).getByTestId('subscriptions.account.window.free')).toHaveText('18% free');
  await expect(account.getByTestId('subscriptions.account.age')).toContainText('platform device');
  await card.screenshot({ path: info.outputPath('card.png') });
  await card.getByTestId('subscriptions.card.all').click();
  await expect(page.getByTestId('subscriptions.page')).toBeVisible();
  // the switch "detailed" is gone: the clicks replace it; the table is gone: every subscription is shown once
  await expect(page.getByTestId('subscriptions.detailed')).toHaveCount(0);
  await expect(page.getByTestId('subscriptions.table')).toHaveCount(0);
  // the own subscription serves the own sessions: DFX Workspace, its own total with its (i)
  const workspace = page.getByTestId('subscriptions.section');
  await expect(workspace).toHaveCount(1);
  await expect(workspace).toHaveAttribute('data-category', 'workspace');
  await expect(workspace.getByTestId('subscriptions.section.toggle')).toHaveText('▶DFX Workspace · Claude');
  await expect(workspace.getByTestId('subscriptions.section.free')).toHaveText('net 10.6% free');
  await workspace.getByTestId('subscriptions.section.why').click();
  const total = page.getByTestId('subscriptions.section.why.sheet');
  await expect(total).toBeVisible();
  await expect(total.getByTestId('subscriptions.why.sum')).toHaveText('(10.6%) ÷ 1 = 10.6%');
  await page.keyboard.press('Escape');
  await expect(total).toHaveCount(0);
  await expect(workspace.getByTestId('subscriptions.section.why')).toBeFocused();
  await workspace.getByTestId('subscriptions.section.toggle').click();
  await page.getByTestId('subscriptions.account.toggle').click();
  await expect(page.getByTestId('subscriptions.account.window')).toHaveCount(2);
  // what the table showed: its status and its facts on the third level
  await expect(page.getByTestId('subscriptions.account.fact.status')).toHaveText('logged in');
  await expect(page.getByTestId('subscriptions.account.fact.use')).toHaveText('own sessions');
  await expect(page.getByTestId('subscriptions.account.manage')).toHaveAttribute('href', '/settings#credentials');
  await page.getByTestId('subscriptions.sort').check();
  await page.screenshot({ path: info.outputPath('page.png'), fullPage: true });
  expect(await layoutProblems(page)).toEqual([]);
  // the (i) of the subscription: the product of its two windows with the numbers, the week per model not counted
  await page.getByTestId('subscriptions.account.why').click();
  const product = page.getByTestId('subscriptions.account.why.sheet');
  await expect(product.getByTestId('subscriptions.why.formula')).toHaveText('59% × 18% = 10.6%');
  await expect(product.getByTestId('subscriptions.why.uncounted')).toContainText('Week opus');
  await page.screenshot({ path: info.outputPath('page-why.png'), fullPage: true });
  expect(await layoutProblems(page)).toEqual([]);
  await product.getByTestId('subscriptions.account.why.close').click();
  // the (i) of a window: 100 % less the used share
  await page.getByTestId('subscriptions.account.window.why').first().click();
  await expect(page.getByTestId('subscriptions.why.window')).toContainText('100% − 41% = 59%');
  await page.getByTestId('subscriptions.account.window.why.close').click();
  // the same page with a dark colour scheme requested (the client has one theme: it stays readable and passes)
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.screenshot({ path: info.outputPath('page-dark.png'), fullPage: true });
  expect(await layoutProblems(page)).toEqual([]);
  await page.emulateMedia({ colorScheme: 'light' });
  await workspace.getByTestId('subscriptions.section.toggle').click();
  await expect(page.getByTestId('subscriptions.section.details')).toHaveCount(0);
  // the 5 hours used up while the week is nearly free: not usable now, until the 5 hours reset
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 100, resets_in_s: 90 * 60 },
    { window: 'seven_day', used_percent: 13, resets_in_s: 4 * 86400 },
  ]);
  await page.goto('/subscriptions');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('subscriptions.section.usable')).toHaveText('usable now: 0 of 1');
  await expect(page.getByTestId('subscriptions.section.release')).toContainText('next release');
  // the total counts the subscription with what its binding window has left: the 5 hours are used up, so 0 %
  await expect(page.getByTestId('subscriptions.section.free')).toHaveText('net 0% free');
  await page.getByTestId('subscriptions.section.toggle').click();
  const used = page.getByTestId('subscriptions.account');
  await expect(used).toHaveAttribute('data-usable', 'no');
  await expect(used.getByTestId('subscriptions.account.state')).toHaveText('not usable');
  await expect(used.getByTestId('subscriptions.account.when')).toContainText(
    /^usable again .+ \(in 1 h (29|30|31) min\)$/,
  );
  await expect(used.getByTestId('subscriptions.account.free')).toHaveText('net 0% free');
  await expect(used.getByTestId('subscriptions.account.bar')).toHaveAttribute('data-level', 'low');
  await expect(used.getByTestId('subscriptions.account.window')).toHaveCount(0);
  // its (i): used up by the hub's state, usable again at its release
  await used.getByTestId('subscriptions.account.why').click();
  await expect(page.getByTestId('subscriptions.why.release')).toContainText('usable again');
  await page.getByTestId('subscriptions.account.why.close').click();
  await page.screenshot({ path: info.outputPath('page-used-up.png'), fullPage: true });
  expect(await layoutProblems(page)).toEqual([]);
  // the other way round (the example of 2026-11-30): the week used up, the 5 hours free – the same: 0 %, not usable
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 0, resets_in_s: 2 * 3600 },
    { window: 'seven_day', used_percent: 100, resets_in_s: 5 * 3600 },
  ]);
  await page.goto('/subscriptions');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('subscriptions.section.free')).toHaveText('net 0% free');
  await expect(page.getByTestId('subscriptions.section.usable')).toHaveText('usable now: 0 of 1');
  await page.getByTestId('subscriptions.section.toggle').click();
  await expect(used).toHaveAttribute('data-usable', 'no');
  await expect(used.getByTestId('subscriptions.account.when')).toContainText(
    /^usable again .+ \(in (4 h 59|5 h 0|5 h 1) min\)$/,
  );
  await expect(used.getByTestId('subscriptions.account.free')).toHaveText('net 0% free');
  await used.getByTestId('subscriptions.account.toggle').click();
  await expect(used.locator('[data-window="seven_day"]')).toContainText('0% free');
  await expect(used.locator('[data-window="five_hour"]')).toContainText('100% free');
  expect(await layoutProblems(page)).toEqual([]);
  // the figure is the product of the windows (decision of 2026-11-30): 50 % × 50 % = 25 %, 100 % × 30 % = 30 %
  for (const [five, week, free] of [
    [50, 50, 'net 25% free'],
    [0, 70, 'net 30% free'],
  ] as const) {
    await reportQuotas(user.device, api.userId, [
      { window: 'five_hour', used_percent: five, resets_in_s: 2 * 3600 },
      { window: 'seven_day', used_percent: week, resets_in_s: 5 * 86400 },
    ]);
    await page.goto('/subscriptions');
    await page.getByTestId('login.submit').click();
    await expect(page.getByTestId('subscriptions.section.free')).toHaveText(free);
    await page.getByTestId('subscriptions.section.toggle').click();
    await expect(used).toHaveAttribute('data-usable', 'yes');
    await expect(used.getByTestId('subscriptions.account.free')).toHaveText(free);
  }
  await expect(used.getByTestId('subscriptions.account.old')).toHaveCount(0);
  await used.getByTestId('subscriptions.account.toggle').click();
  const age = used.getByTestId('subscriptions.account.age');
  await expect(age).toHaveAttribute('data-old', 'no');
  // The real 30-second display tick turns a reading older than one hour red on both levels.
  await page.clock.fastForward(61 * 60_000);
  await expect(used.getByTestId('subscriptions.account.old')).toBeVisible();
  await expect(age).toHaveAttribute('data-old', 'yes');
  // Browser requests sign their current time: leave the intentional stale tick before signing in again.
  await page.clock.setSystemTime(new Date());
  await page.clock.resume();

  const expectNeed = async (status: 'check_needed' | 'login_needed', statusText: string, why: string, name: string) => {
    await page.goto(`/o/${user.org}`);
    await page.getByTestId('login.submit').click();
    await expect(card.getByTestId('subscriptions.provider.total')).toHaveText('1 subscription');
    await card.getByTestId('subscriptions.provider.toggle').click();
    const need = card.getByTestId('subscriptions.need');
    await expect(need).toHaveAttribute('data-status', status);
    await expect(need.getByTestId('subscriptions.need.status')).toHaveText(statusText);
    await expect(need.getByTestId('subscriptions.need.why')).toHaveText(why);
    if (status === 'check_needed') {
      const account = card.getByTestId('subscriptions.account');
      const toggle = account.getByTestId('subscriptions.account.toggle');
      await expect(toggle).toHaveAttribute('aria-expanded', 'false');
      await toggle.click();
      await expect(account.getByTestId('subscriptions.account.windows')).toBeVisible();
      await expect(account.locator('[data-window="five_hour"]')).toBeVisible();
      await toggle.click();
      await expect(account.getByTestId('subscriptions.account.windows')).toHaveCount(0);
    }
    const action = need.getByRole('link', { name, exact: true });
    await expect(action).toHaveAttribute('href', '/settings#credentials');
    await action.click();
    await expect(page).toHaveURL(new URL('/settings#credentials', baseURL!).toString());
    await expect(page.getByTestId('credentials.section')).toBeVisible();
  };
  await reportQuotas(user.device, api.userId, [{ window: 'five_hour', used_percent: 10, resets_in_s: 3600 }], {
    cause: 'token_expired',
    blocker: 'human_check',
  });
  await expectNeed(
    'check_needed',
    'Check needed',
    'the login has ended · the provider asks for a check for humans',
    'pass the check now',
  );
  await reportQuotas(user.device, api.userId, [{ window: 'five_hour', used_percent: 10, resets_in_s: 3600 }], {
    cause: 'token_expiring',
    blocker: 'mailbox_missing',
  });
  await expectNeed(
    'login_needed',
    'Login needed',
    'the login ends soon · no mailbox stored for an automatic login',
    'log in now',
  );
});

test('a human-check account stays open with its recent quota window on Home', async ({ page, baseURL }) => {
  const { user, api } = await connectSubscription(page, baseURL!, 'human-check@example.com');
  await reportQuotas(user.device, api.userId, [{ window: 'five_hour', used_percent: 10, resets_in_s: 3600 }], {
    cause: 'token_expired',
    blocker: 'human_check',
  });

  await page.goto(`/o/${user.org}`);
  await page.getByTestId('login.submit').click();
  const card = page.getByTestId('subscriptions.card');
  await expect(card.getByTestId('subscriptions.provider.total')).toHaveText('1 subscription');
  await card.getByTestId('subscriptions.provider.toggle').click();

  const account = card.getByTestId('subscriptions.account');
  const need = account.getByTestId('subscriptions.need');
  await expect(need).toHaveAttribute('data-status', 'check_needed');
  await expect(need.getByTestId('subscriptions.need.status')).toHaveText('Check needed');
  const action = need.getByRole('link', { name: 'pass the check now', exact: true });
  await expect(action).toBeVisible();
  await expect(action).toHaveAttribute('href', '/settings#credentials');

  const toggle = account.getByTestId('subscriptions.account.toggle');
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  await expect(account.getByTestId('subscriptions.account.windows')).toBeVisible();
  const recent = account.locator('[data-window="five_hour"]');
  await expect(recent).toBeVisible();
  await expect(recent.getByTestId('subscriptions.account.window.free')).toHaveText('90% free');
  await expect(account.getByTestId('subscriptions.account.age')).toHaveAttribute('data-old', 'no');
  await expect(action).toBeVisible();
  await expect(page).toHaveURL(new URL(`/o/${user.org}`, baseURL!).toString());
});
