// "My subscriptions" with readings (KOR-68, ADR-091, rule E-30) against the real hub and the device double: the device
// logs the user's subscription in (relay, it stores the record) and reports its windows; the card on the home page
// and the page show what is left in three levels – the total, a click the subscription with its one line, a click its
// 5 hours and week with their resets –, "Fable" on and off, "least free first" and the table – on the desktop
// and on both phones (layout, touch targets and accessibility). The pictures of the card and the page are kept in the
// test output. "Who used how much" (KOR-75, ADR-103): the
// device reports a session's tokens on that subscription; the page shows the person, the tokens and the estimated share
// of the measured 5-hour window, then the week and a chosen span.
import { expect, test } from '../fixtures/test.ts';
import { answer, reportQuotas } from '../helpers/credentials.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { seedUsage } from '../helpers/monitoring.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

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
});

test('"net free" over time stands at the top: a line per provider, its exact values, ranges and "Fable"', async ({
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
  // the measurement the hub keeps as a sample of the course: 5 hours 59 % × week 18 % left = net 10.6 %; for Fable
  // 5 hours 59 % × week of Fable 50 % = 29.5 %
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 41, resets_in_s: 3 * 3600 },
    { window: 'seven_day', used_percent: 82, resets_in_s: 6 * 86400 },
    { window: 'weekly:Fable', used_percent: 50, resets_in_s: 6 * 86400 },
  ]);
  await page.goto('/subscriptions');
  await page.getByTestId('login.submit').click();
  const history = page.getByTestId('subscriptions.history');
  await expect(history).toBeVisible();
  await expect(history.getByTestId('monitoring.chart')).toContainText('Net free over time');
  // at the very top, above the list of the subscriptions, which follows unchanged
  const above = await history.evaluate(
    (chart) =>
      chart.compareDocumentPosition(document.querySelector('[data-testid="subscriptions.providers"]')!) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  );
  expect(above).toBeTruthy();
  await expect(page.getByTestId('subscriptions.provider.free')).toHaveText('net 10.6% free');
  const phone = info.project.name.startsWith('mobile');
  if (phone) {
    // a sparkline of every provider, labelled with its newest value
    await expect(history.getByTestId('monitoring.chart.sparkline')).toHaveText('Claude: 10.6%');
  } else {
    // the uPlot chart: legend and the tooltip with the exact value and time under the cursor
    const canvas = history.getByTestId('monitoring.chart.canvas');
    await expect(canvas).toBeVisible();
    const over = canvas.locator('.u-over');
    const box = (await over.boundingBox())!;
    await page.mouse.move(box.x + box.width - 1, box.y + box.height / 2);
    await expect(history.getByTestId('monitoring.chart.tooltip')).toContainText('Claude: 10.6%');
  }
  await page.screenshot({ path: info.outputPath('history.png'), fullPage: true });
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.screenshot({ path: info.outputPath('history-dark.png'), fullPage: true });
  await page.emulateMedia({ colorScheme: 'light' });
  // the exact values in the data table, newest step first; the steps before the measurement are gaps
  await history.getByTestId('monitoring.chart.table-toggle').click();
  const rows = history.getByTestId('monitoring.chart.table.row');
  await expect(rows).toHaveCount(288);
  await expect(rows.first()).toContainText('10.6%');
  await expect(rows.nth(20)).toContainText('–');
  expect(await layoutProblems(page)).toEqual([]);
  // the range switch: the week in half-hour steps
  await history.getByTestId('subscriptions.history.range.7d').click();
  await expect(history).toHaveAttribute('data-range', '7d');
  // the chart of the new range opens with its table closed
  await history.getByTestId('monitoring.chart.table-toggle').click();
  await expect(rows).toHaveCount(336);
  await expect(rows.first()).toContainText('10.6%');
  // the switch "Fable" of the page: the course of what is left for Fable
  await page.getByTestId('subscriptions.fable').check();
  await expect(history.getByTestId('monitoring.chart')).toContainText('Net free for Fable over time');
  await expect(history.getByTestId('monitoring.chart.table.row').first()).toContainText('29.5%');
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
  const providers = page.getByTestId('subscriptions.providers');
  const table = page.getByTestId('subscriptions.table');
  await expect(fable).not.toBeChecked();
  // off, level 1: no Fable information; usable, 5 hours 80 % × week 60 % = 48 %
  await expect(page.getByTestId('subscriptions.provider.free')).toHaveText('net 48% free');
  await expect(page.getByTestId('subscriptions.provider.usable')).toHaveText('usable now: 1 of 1');
  await expect(page.getByTestId('subscriptions.provider.release')).toHaveCount(0);
  // levels 2 and 3: still no Fable information; the 5 hours and the week
  await page.getByTestId('subscriptions.provider.summary').click();
  const account = page.getByTestId('subscriptions.account');
  await account.getByTestId('subscriptions.account.summary').click();
  const windows = account.getByTestId('subscriptions.account.window');
  await expect(windows).toHaveCount(2);
  await expect(windows.nth(1)).toHaveAttribute('data-window', 'seven_day');
  await expect(providers).not.toContainText('Fable');
  await expect(table).not.toContainText('Fable');
  await expect(account).toHaveAttribute('data-usable', 'yes');
  // on: only what is left for Fable – its week used up: 0 %, not usable until it resets, on all three levels
  await fable.check();
  await expect(page.getByTestId('subscriptions.provider.free')).toHaveText('net 0% free');
  await expect(page.getByTestId('subscriptions.provider.usable')).toHaveText('usable now: 0 of 1');
  await expect(page.getByTestId('subscriptions.provider.release')).toContainText('next release');
  await expect(account).toHaveAttribute('data-usable', 'no');
  await expect(account.getByTestId('subscriptions.account.free')).toHaveText('net 0% free');
  await expect(account.getByTestId('subscriptions.account.when')).toContainText('usable again');
  // level 3: the 5 hours and the week of Fable instead of the week
  await expect(windows).toHaveCount(2);
  await expect(windows.nth(0)).toHaveAttribute('data-window', 'five_hour');
  await expect(windows.nth(1)).toHaveAttribute('data-window', 'weekly:Fable');
  await expect(windows.nth(1).getByTestId('subscriptions.account.window.free')).toHaveText('0% free');
  await page.screenshot({ path: info.outputPath('page-fable.png'), fullPage: true });
  expect(await layoutProblems(page)).toEqual([]);
  // off again: the figures without Fable
  await fable.uncheck();
  await expect(page.getByTestId('subscriptions.provider.free')).toHaveText('net 48% free');
  await expect(providers).not.toContainText('Fable');
  // half of the week of Fable left: on, 5 hours 90 % × week of Fable 50 % = 45 % – the week (70 %) is no factor
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 10, resets_in_s: 3 * 3600 },
    { window: 'seven_day', used_percent: 30, resets_in_s: 6 * 86400 },
    { window: 'weekly:Fable', used_percent: 50, resets_in_s: 6 * 86400 },
  ]);
  await page.goto('/subscriptions');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('subscriptions.provider.free')).toHaveText('net 63% free');
  await fable.check();
  await expect(page.getByTestId('subscriptions.provider.free')).toHaveText('net 45% free');
  await expect(page.getByTestId('subscriptions.provider.usable')).toHaveText('usable now: 1 of 1');
});

test('the readings show in three levels, sorted and in the table', async ({ page, baseURL }, info) => {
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
      body: { step: 'done', email: 'seat-1@example.com' },
      final: true,
      store: { kind: 'claude_subscription', email: 'seat-1@example.com' },
    },
  ]);
  await expect(page.getByTestId('claude.connected')).toBeVisible();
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
  await card.getByTestId('subscriptions.provider.summary').click();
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
  await account.getByTestId('subscriptions.account.summary').click();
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
  // the switch "detailed" is gone: the clicks replace it
  await expect(page.getByTestId('subscriptions.detailed')).toHaveCount(0);
  const row = page.getByTestId('subscriptions.row');
  await expect(row).toHaveCount(1);
  await expect(row.getByTestId('subscriptions.row.status')).toHaveText('logged in');
  await expect(row.getByTestId('subscriptions.row.free')).toHaveText('10.6% · usable');
  await page.getByTestId('subscriptions.provider.summary').click();
  await page.getByTestId('subscriptions.account.summary').click();
  await expect(page.getByTestId('subscriptions.account.window')).toHaveCount(2);
  await page.getByTestId('subscriptions.sort').check();
  await page.screenshot({ path: info.outputPath('page.png'), fullPage: true });
  expect(await layoutProblems(page)).toEqual([]);
  await page.getByTestId('subscriptions.provider.summary').click();
  await expect(page.getByTestId('subscriptions.provider.details')).toHaveCount(0);
  // the 5 hours used up while the week is nearly free: not usable now, until the 5 hours reset
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 100, resets_in_s: 90 * 60 },
    { window: 'seven_day', used_percent: 13, resets_in_s: 4 * 86400 },
  ]);
  await page.goto('/subscriptions');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('subscriptions.provider.usable')).toHaveText('usable now: 0 of 1');
  await expect(page.getByTestId('subscriptions.provider.release')).toContainText('next release');
  // the total counts the subscription with what its binding window has left: the 5 hours are used up, so 0 %
  await expect(page.getByTestId('subscriptions.provider.free')).toHaveText('net 0% free');
  await page.getByTestId('subscriptions.provider.summary').click();
  const used = page.getByTestId('subscriptions.account');
  await expect(used).toHaveAttribute('data-usable', 'no');
  await expect(used.getByTestId('subscriptions.account.state')).toHaveText('not usable');
  await expect(used.getByTestId('subscriptions.account.when')).toContainText(
    /^usable again .+ \(in 1 h (29|30|31) min\)$/,
  );
  await expect(used.getByTestId('subscriptions.account.free')).toHaveText('net 0% free');
  await expect(used.getByTestId('subscriptions.account.bar')).toHaveAttribute('data-level', 'low');
  await expect(used.getByTestId('subscriptions.account.window')).toHaveCount(0);
  await expect(page.getByTestId('subscriptions.row.free')).toHaveText('0% · not usable');
  await page.screenshot({ path: info.outputPath('page-used-up.png'), fullPage: true });
  expect(await layoutProblems(page)).toEqual([]);
  // the other way round (the example of 2026-11-30): the week used up, the 5 hours free – the same: 0 %, not usable
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 0, resets_in_s: 2 * 3600 },
    { window: 'seven_day', used_percent: 100, resets_in_s: 5 * 3600 },
  ]);
  await page.goto('/subscriptions');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('subscriptions.provider.free')).toHaveText('net 0% free');
  await expect(page.getByTestId('subscriptions.provider.usable')).toHaveText('usable now: 0 of 1');
  await page.getByTestId('subscriptions.provider.summary').click();
  await expect(used).toHaveAttribute('data-usable', 'no');
  await expect(used.getByTestId('subscriptions.account.when')).toContainText(
    /^usable again .+ \(in (4 h 59|5 h 0|5 h 1) min\)$/,
  );
  await expect(used.getByTestId('subscriptions.account.free')).toHaveText('net 0% free');
  await used.getByTestId('subscriptions.account.summary').click();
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
    await expect(page.getByTestId('subscriptions.provider.free')).toHaveText(free);
    await page.getByTestId('subscriptions.provider.summary').click();
    await expect(used).toHaveAttribute('data-usable', 'yes');
    await expect(used.getByTestId('subscriptions.account.free')).toHaveText(free);
  }
});
