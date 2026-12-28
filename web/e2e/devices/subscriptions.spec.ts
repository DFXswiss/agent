// "My subscriptions" with readings (KOR-68, ADR-091, rule E-30) against the real hub and the device double: the device
// logs the user's subscription in (relay, it stores the record) and reports its windows; the card on the home page
// and the page show what is left in three levels – the total, a click the subscription with its one line, a click its
// 5 hours and week with their resets –, "Fable" on and off and "Sorted by" – on the desktop
// and on both phones (layout, touch targets and accessibility). The page shows every subscription once (06-web.md
// section 12.3b): in its category ("DFX Workspace" by its use), with what the former table showed on its third level and
// an (i) at every figure. The pictures of the card and the page – light and with a dark colour scheme requested – are
// kept in the test output. "Who used how much" (KOR-75, ADR-103): the
// device reports a session's tokens on that subscription; the sub-page `/subscriptions/usage`, linked from the page and
// opened directly, shows the person, the tokens and the estimated share of the measured 5-hour window, then the week
// and a chosen span. The course of "net free" (SUB-HISTORY, ADR-091 §3c):
// the measurement the hub kept is the chart's newest point at the top of the page – tooltip, data table, ranges and
// "Fable" – checked as text only (E-46); with the preview as long as the range (ADR-091 §3d, "now" in the middle of the
// axis): its switch, its sentence, its milestones of the next 7 days, its marked values in the tooltip and the data table, and its value at now equal to the figure of the list. The token use per hour (WS-HOURS, ADR-896
// section 8; the test hub has every feature on, `workspace_usage` too): below the course, the whole workspace of the
// active organization split per person – the reported tokens of the user as "You" – with the hub's total of the range
// and of each hour, its exact value under the mouse, on the keyboard and in the data table (the columns Time, You and
// Total), the hours without use, and the range of the course's switch.
import type { Page } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import { addAuthenticator } from '../helpers/authenticator.ts';
import { answer, answerOpen, reportQuotas } from '../helpers/credentials.ts';
import { mainSession, newDevice, walk } from '../helpers/director.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { joinWithCode } from '../helpers/members.ts';
import { seedUsage } from '../helpers/monitoring.ts';
import { onboard } from '../helpers/onboard.ts';
import { transferToOrg } from '../helpers/orgsubs.ts';
import { appendPlatform } from '../helpers/platform.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

/** An invented address long enough to wrap on a phone (local part 55 characters, `body_subscription_address`). */
const LONG_ADDRESS = 'a-very-long-team-seat-address-for-the-organization-test@subscriptions.mail.example.com';
/** An invented address of 94 characters for the organization's own subscription (local part 63, the most is 64). */
const ORG_ADDRESS = 'a-very-long-organization-seat-address-for-the-member-title-test@subscriptions.mail.example.com';

/** The organizations the caller's record `record` has a sealed address in (`own_addresses` of
 *  `GET /v1/me/subscriptions`, ADR-1892 section 6c). */
async function ownSealed(user: PageUser, record: string): Promise<string[]> {
  const found = (await user.request('GET', '/v1/me/subscriptions')) as {
    own_addresses: { id: string; sealed: { org_id: string }[] }[];
  };
  return (found.own_addresses.find((entry) => entry.id === record)?.sealed ?? []).map((sealed) => sealed.org_id);
}

/** `check` at the width of a tablet, then the size of the project again. */
async function onTablet(page: Page, check: () => Promise<void>): Promise<void> {
  const own = page.viewportSize()!;
  await page.setViewportSize({ width: 820, height: 1180 });
  await check();
  await page.setViewportSize(own);
}

test('who used how much: the person, the tokens and the estimated share per period', async ({
  page,
  baseURL,
}, info) => {
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  const api = await PageUser.open(page, user.recoveryCode);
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
  await expect(page.getByTestId('subscriptions.all.link')).toBeVisible();
  await expect(page.getByTestId('subusage.section')).toHaveCount(0);
  await page.getByTestId('subscriptions.usage.link').click();
  await expect(page).toHaveURL(/\/subscriptions\/usage$/);
  const section = page.getByTestId('subusage.section');
  await expect(section).toBeVisible();
  // the landing page (ADR-103 section 7): the figures of the people, then one row per person – the
  // only person used all tokens of a window measured at 40 %: 40 % of one subscription, all of everything consumed
  await expect(section.getByTestId('subusage.overview.figure.people')).toContainText('1');
  await expect(section.getByTestId('subusage.overview.figure.consumed')).toContainText('40%');
  const me = section.getByTestId('subusage.list').locator(`[data-user="${api.userId}"]`);
  await expect(me.getByTestId('subusage.people.name')).toHaveText('you');
  await expect(me.getByTestId('subusage.people.share.value')).toHaveText('100%');
  await expect(me.getByTestId('subusage.people.consumed')).toHaveText('≈ 40% of one subscription');
  // the subscription is the detail, closed until asked for
  await expect(me.getByTestId('subusage.people.subs')).toHaveCount(0);
  await me.getByTestId('subusage.people.detail.toggle').click();
  const row = me.getByTestId('subusage.people.sub');
  await expect(row.getByTestId('subusage.people.sub.figures')).toHaveText('≈ 40% of its quota · 100% of its tokens');
  // what the figures mean stands behind the (i) of the heading
  await expect(page.getByTestId('subusage.figures.info.text')).toHaveCount(0);
  await page.getByTestId('subusage.figures.info').click();
  await expect(page.getByTestId('subusage.figures.info.text')).toContainText('Estimated');
  await page.getByTestId('subusage.figures.info.close').click();
  await expect(section.getByTestId('subusage.dfx.link')).toHaveAttribute('href', `/o/${user.org}/billing`);
  await page.screenshot({ path: info.outputPath('usage.png'), fullPage: true });
  expect(await layoutProblems(page)).toEqual([]);
  // the page of the subscription: its measured use, the person, the tokens and the estimated share
  await row.getByTestId('subusage.people.sub.link').click();
  await expect(page).toHaveURL(new RegExp(`/subscriptions/usage/${subscription}$`));
  const block = page.getByTestId('subusage.subscription');
  await expect(block).toHaveAttribute('data-key', subscription);
  await expect(block.getByTestId('subusage.measured.used.value')).toHaveText('40%');
  const person = page.getByTestId('subusage.person');
  await expect(person).toHaveAttribute('data-user', api.userId);
  await expect(person.getByTestId('subusage.person.name')).toHaveText('you');
  await expect(person.getByTestId('subusage.tokens')).toHaveText('17K tokens');
  // the only person used all tokens: the estimated share is the whole measured use of the window
  await expect(person.getByTestId('subusage.estimated')).toHaveText('≈ 40%');
  // the tokens by kind and the sessions only on request
  await expect(person.getByTestId('subusage.tokens.parts')).toHaveCount(0);
  await person.getByTestId('subusage.person.detail.toggle').click();
  await expect(person.getByTestId('subusage.tokens.parts')).toContainText('Cache read4K');
  await person.getByTestId('subusage.person.sessions.toggle').click();
  await expect(person.getByTestId('subusage.session')).toHaveCount(1);
  await expect(person.getByTestId('subusage.session')).toHaveAttribute('data-session', main.session_id);
  await page.screenshot({ path: info.outputPath('usage-subscription.png'), fullPage: true });
  expect(await layoutProblems(page)).toEqual([]);
  await page.getByTestId('subusage.period.week').check();
  await expect(page).toHaveURL(/period=week/);
  await expect(person.getByTestId('subusage.estimated')).toHaveText('≈ 10%');
  await page.getByTestId('subusage.period.range').check();
  await expect(person.getByTestId('subusage.estimated')).toHaveText('–');
  await expect(person.getByTestId('subusage.tokens')).toHaveText('17K tokens');
  await expect(page.getByTestId('subusage.range.unmeasured')).toContainText('measures no quota');
  expect(await layoutProblems(page)).toEqual([]);
  // the way back keeps the period; the view per subscription and the full list of the people hold their rows
  await page.getByTestId('subusage.detail.back').click();
  await expect(page).toHaveURL(/\/subscriptions\/usage\?period=range/);
  await page.getByTestId('subusage.by-subscription').click();
  await expect(page).toHaveURL(/\/subscriptions\/usage\/all\?period=range/);
  await expect(page.getByTestId('subusage.all.rows').locator(`[data-key="${subscription}"]`)).toBeVisible();
  expect(await layoutProblems(page)).toEqual([]);
  await page.goto('/subscriptions/usage/people');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('subusage.people.rows').locator(`[data-user="${api.userId}"]`)).toBeVisible();
  expect(await layoutProblems(page)).toEqual([]);
  // a deep link opens the landing page directly, and its link leads back to "My subscriptions"
  await page.goto('/subscriptions/usage');
  await page.getByTestId('login.submit').click();
  await expect(
    page.getByTestId('subusage.section').getByTestId('subusage.list').locator(`[data-user="${api.userId}"]`),
  ).toBeVisible();
  await page.getByTestId('subscriptions.usage.back').click();
  await expect(page).toHaveURL(/\/subscriptions$/);
  await expect(page.getByTestId('subscriptions.page')).toBeVisible();
});

test('the token use per hour: a bar per hour below "net free", its value under the mouse, the keyboard and the table', async ({
  page,
  baseURL,
}, info) => {
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  const api = await PageUser.open(page, user.recoveryCode);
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
      body: { step: 'done', email: 'seat-4@example.com' },
      final: true,
      store: { kind: 'claude_subscription', email: 'seat-4@example.com' },
    },
  ]);
  await expect(page.getByTestId('claude.connected')).toBeVisible();
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 40, resets_in_s: 2 * 3600 },
    { window: 'seven_day', used_percent: 10, resets_in_s: 5 * 86400 },
  ]);
  const listed = (await api.request('GET', '/v1/me/subscriptions')) as { subscriptions: { id: string }[] };
  await page.goto(`/o/${user.org}`);
  await page.getByTestId('login.submit').click();
  const task = await sendPrompt(page, 'Use the subscription');
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  // 12 000 + 800 + 4 000 + 200 tokens in the hour that holds now
  await seedUsage(user.device, main.session_id, {
    input_tokens: 12_000,
    output_tokens: 800,
    cache_read_tokens: 4_000,
    cache_write_tokens: 200,
    subscription_id: listed.subscriptions[0]!.id,
    triggered_by: api.userId,
  });
  // the charts stand open (ADR-796 section 8), below the figures and the link to the list
  await page.goto('/subscriptions');
  await page.getByTestId('login.submit').click();
  const hours = page.getByTestId('subscriptions.hours');
  await expect(hours).toBeVisible();
  await expect(page.getByTestId('subscriptions.all.link')).toBeVisible();
  expect(await layoutProblems(page)).toEqual([]);
  await expect(hours.getByTestId('monitoring.chart')).toContainText('Token use per hour');
  // below the course of "net free", whose range it follows
  const history = page.getByTestId('subscriptions.history');
  const below = await history.evaluate(
    (chart) =>
      chart.compareDocumentPosition(document.querySelector('[data-testid="subscriptions.hours"]')!) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  );
  expect(below).toBeTruthy();
  await expect(hours).toHaveAttribute('data-range', '24h');
  // the test hub has every feature on, `workspace_usage` too: the chart counts the whole workspace of the active
  // organization, split per person by default, oneself named "You", with the hub's total of each hour (WS-HOURS,
  // 06-web.md "The whole workspace", ADR-896 section 8)
  await expect(hours).toHaveAttribute('data-scope', 'workspace');
  await expect(hours.getByTestId('subscriptions.hours.total')).toHaveText('17K');
  await expect(hours.getByTestId('subscriptions.hours.person')).toHaveText(['You: 17K']);
  if (!info.project.name.startsWith('mobile')) {
    // the uPlot chart on the time axis of the course with its preview ("now" in the middle): the bar of the hour that
    // holds now under the mouse and on the keyboard, with its hour and its exact value; right of it no bar, no tooltip
    const canvas = hours.getByTestId('monitoring.chart.canvas');
    const over = canvas.locator('.u-over');
    // this chart stands below the course, possibly under the fold of the desktop viewport: the mouse reaches only
    // what is shown
    await over.scrollIntoViewIfNeeded();
    const box = (await over.boundingBox())!;
    const tooltip = hours.getByTestId('monitoring.chart.tooltip');
    await page.mouse.move(box.x + box.width - 3, box.y + box.height - 3);
    await expect(tooltip).toBeHidden();
    // a few minutes beside now, towards the middle of its hour, so the cursor stays in that hour's bar
    const minute = await page.evaluate(() => new Date().getMinutes());
    await page.mouse.move(box.x + box.width / 2 + (minute < 30 ? 2 : -2), box.y + box.height - 3);
    await expect(tooltip).toContainText('You: 17,000');
    await expect(tooltip).toContainText('Total: 17,000');
    await page.mouse.move(box.x - 20, box.y - 20);
    await canvas.focus();
    await expect(hours.getByTestId('monitoring.chart.live')).toContainText('You: 17,000');
    await page.keyboard.press('ArrowLeft');
    await expect(hours.getByTestId('monitoring.chart.live')).toContainText('You: 0');
    await page.screenshot({ path: info.outputPath('hours.png'), fullPage: true });
  } else {
    await expect(hours.getByTestId('monitoring.chart.names')).toContainText('You: 17,000');
  }
  // the data table: 25 hours (24 when now is a full hour), newest first, the hour that holds now with the tokens, the
  // hours before without use
  await hours.getByTestId('monitoring.chart.table-toggle').click();
  // one column per person (oneself "You"), then the hub's total of the hour
  await expect(hours.getByRole('columnheader')).toHaveText(['Time', 'You', 'Total']);
  const rows = hours.getByTestId('monitoring.chart.table.row');
  await expect(rows.first().locator('td')).toHaveText(['17,000', '17,000']);
  expect([24, 25]).toContain(await rows.count());
  await expect(rows.nth(1).locator('td')).toHaveText(['0', '0']);
  expect(await layoutProblems(page)).toEqual([]);
  // the range switch of the course: a week of hours
  await page.getByTestId('subscriptions.history.range.7d').click();
  await expect(hours).toHaveAttribute('data-range', '7d');
  await hours.getByTestId('monitoring.chart.table-toggle').click();
  await expect(rows.first()).toContainText('17,000');
  expect([168, 169]).toContain(await rows.count());
  await page.emulateMedia({ colorScheme: 'dark' });
  expect(await layoutProblems(page)).toEqual([]);
  await page.emulateMedia({ colorScheme: 'light' });
});

test('"net free" over time stands at the top: a line per category and provider, its values, ranges and "Fable"', async ({
  page,
  baseURL,
}, info) => {
  const user = await freshUser(page, baseURL!);
  const api = await PageUser.open(page, user.recoveryCode);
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
  // an old link with `?charts=1` still opens the landing page with its charts, which stand open anyway (ADR-796
  // section 8); the address survives the sign-in
  await page.goto('/subscriptions?charts=1');
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(/\/subscriptions\?charts=1$/);
  const history = page.getByTestId('subscriptions.history');
  await expect(history).toBeVisible();
  await expect(history.getByTestId('monitoring.chart')).toContainText('Net free over time');
  // below the figures and the link to the list
  const order = await history.evaluate((chart) => [
    chart.compareDocumentPosition(document.querySelector('[data-testid="subscriptions.overview.figures"]')!) &
      Node.DOCUMENT_POSITION_PRECEDING,
    chart.compareDocumentPosition(document.querySelector('[data-testid="subscriptions.all.link"]')!) &
      Node.DOCUMENT_POSITION_PRECEDING,
  ]);
  expect(order.every(Boolean)).toBe(true);
  // its range switch says what it switches
  await expect(page.getByTestId('subscriptions.history.range.label')).toHaveText('Time range');
  // the own subscription is in "DFX Workspace": its line is that category's total, the figure of the page
  await expect(page.getByTestId('subscriptions.overview.figure.free')).toContainText('29.5%');
  // the preview (ADR-091 §3d), on by default: the sentence behind the (i) of the chart, the milestones of the next 7 days below –
  // 5 hours free again in 3 hours (100 % × 50 % → 50 %), everything at 100 % when the week resets in 6 days
  const toggle = page.getByTestId('subscriptions.preview.switch');
  await expect(toggle).toBeChecked();
  await history.getByTestId('subscriptions.preview.note').click();
  await expect(page.getByTestId('subscriptions.preview.note.text')).toContainText(
    '– every step is the reset of a window or a release.',
  );
  await page.getByTestId('subscriptions.preview.note.close').click();
  // the milestones are folded behind their line (ADR-796 section 8)
  await expect(history.getByTestId('subscriptions.preview.line')).toHaveCount(0);
  await history.getByTestId('subscriptions.preview.milestones.toggle').click();
  const line = history.getByTestId('subscriptions.preview.line');
  await expect(line).toHaveAttribute('data-line', 'workspace:claude');
  await expect(line.locator('[data-mark="50"]')).toHaveText(/^50% freefrom .+ \(in [23] hr( \d+ min)?\)$/);
  for (const mark of ['75', '100'])
    await expect(line.locator(`[data-mark="${mark}"]`)).toHaveText(
      new RegExp(`^${mark}% freefrom .+ \\(in [56] days( \\d+ hr)?\\)$`),
    );
  const phone = info.project.name.startsWith('mobile');
  if (phone) {
    // a sparkline of every line, labelled with its value at now (the list's figure, never a foreseen one) and the
    // preview's caption, with its dashed preview; the preview is as long as the range (24 h), "now" in the middle of
    // the drawing over the full width (1200 of its coordinates) – the week resets after it, so no dot at 100 %; the
    // names stand in their own row, beside the rows of the value range and the time range (ADR-3670)
    const spark = history.getByTestId('monitoring.chart.sparkline');
    await expect(spark.getByTestId('monitoring.chart.names')).toHaveText(
      'DFX Workspace · Claude: 29.5% (now) · Preview · without further use',
    );
    await expect(spark.locator('path[data-part="preview"]')).toHaveCount(1);
    await expect(spark.locator('[data-part="now"]')).toHaveAttribute('x1', '600');
    await expect(spark.locator('[data-part="dot"]')).toHaveCount(0);
  } else {
    // the uPlot chart: legend and the tooltip with the exact value and time under the cursor; "now" in the middle of
    // the axis, at the right end the preview 24 hours later, marked as such (the 5 hours free again: 50 %)
    const canvas = history.getByTestId('monitoring.chart.canvas');
    await expect(canvas).toBeVisible();
    // the legend names every line once, without values
    await expect(canvas.locator('.u-legend')).toHaveText('DFX Workspace · Claude');
    const over = canvas.locator('.u-over');
    // the charts stand on a phone and in a short window partly below the fold: the mouse reaches only what is in the
    // window
    await over.scrollIntoViewIfNeeded();
    const box = (await over.boundingBox())!;
    const tooltip = history.getByTestId('monitoring.chart.tooltip');
    await page.mouse.move(box.x + box.width / 2 + 1, box.y + box.height / 2);
    await expect(tooltip).toContainText('· now');
    await expect(tooltip).toContainText('DFX Workspace · Claude: 29.5%');
    await page.mouse.move(box.x + box.width - 1, box.y + box.height / 2);
    await expect(tooltip).toContainText('· preview');
    await expect(tooltip).toContainText('DFX Workspace · Claude: 50%');
  }
  // the exact values in the data table, newest first: the end of the preview 24 hours after now, the 3 hours, now –
  // the figure the list shows –, then the steps measured in the 24 hours before now and the step that holds the left
  // end of the axis (one step fewer once the clock passed the end of the read range); the steps before the
  // measurement are gaps
  await history.getByTestId('monitoring.chart.table-toggle').click();
  const rows = history.getByTestId('monitoring.chart.table.row');
  await expect(rows.nth(2)).toHaveAttribute('data-kind', 'now');
  expect([288 + 3, 289 + 3]).toContain(await rows.count());
  await expect(rows.first()).toHaveAttribute('data-kind', 'preview');
  await expect(rows.first()).toContainText('· preview');
  await expect(rows.first()).toContainText('50%');
  await expect(rows.nth(1)).toContainText('50%');
  await expect(rows.nth(2)).toContainText('29.5%');
  expect(await layoutProblems(page)).toEqual([]);
  // off: the chart is the course alone (the table stays open)
  await toggle.uncheck();
  await expect(history.getByTestId('subscriptions.preview.note')).toHaveCount(0);
  await expect(history.getByTestId('subscriptions.preview.milestones')).toHaveCount(0);
  if (!phone) {
    const over = history.getByTestId('monitoring.chart.canvas').locator('.u-over');
    // the charts stand on a phone and in a short window partly below the fold: the mouse reaches only what is in the
    // window
    await over.scrollIntoViewIfNeeded();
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
    await page.getByTestId(`subscriptions.history.range.${range}`).click();
    await expect(history).toHaveAttribute('data-range', range);
    await history.getByTestId('monitoring.chart.table-toggle').click();
    await expect(rows).toHaveCount(steps);
    await expect(rows.first()).toContainText('%');
    // the summary with the course of the range was read without a refusal
    await expect(page.getByTestId('subscriptions.load-failed')).toHaveCount(0);
  }
  // the range switch: the week in half-hour steps
  await page.getByTestId('subscriptions.history.range.7d').click();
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
  // the preview follows "Fable" as the figures do: its value at now is the head figure of the page
  await toggle.check();
  const listed = /([\d.]+%) free/.exec(
    (await page.getByTestId('subscriptions.overview.figure.free').textContent())!,
  )![1]!;
  await expect(history.locator('[data-testid="monitoring.chart.table.row"][data-kind="now"]')).toContainText(listed);
  // switched off and on, the preview comes back with its milestones folded
  await history.getByTestId('subscriptions.preview.milestones.toggle').click();
  await expect(history.getByTestId('subscriptions.preview.line')).toBeVisible();
  expect(await layoutProblems(page)).toEqual([]);
});

test('"Fable": on all three levels only what is left for Fable, off no Fable information', async ({
  page,
  baseURL,
}, info) => {
  const user = await freshUser(page, baseURL!);
  const api = await PageUser.open(page, user.recoveryCode);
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
    { body: { step: 'done' }, final: true, store: { kind: 'claude_subscription', email: null } },
  ]);
  await expect(page.getByTestId('claude.connected')).toBeVisible();
  // the week of Fable used up while the 5 hours and the week have room
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 20, resets_in_s: 3 * 3600 },
    { window: 'seven_day', used_percent: 40, resets_in_s: 6 * 86400 },
    { window: 'weekly:Fable', used_percent: 100, resets_in_s: 6 * 86400 },
  ]);
  // the totals stand on the overview, the row on the list; each page reads the figures anew
  const openPage = async (path: string) => {
    await page.goto(path);
    await page.getByTestId('login.submit').click();
  };
  const free = page.getByTestId('subscriptions.section.free');
  const usable = page.getByTestId('subscriptions.section.usable');
  const fable = page.getByTestId('subscriptions.fable');
  await openPage('/subscriptions');
  await expect(fable).not.toBeChecked();
  // off, level 1: no Fable information; usable, 5 hours 80 % × week 60 % = 48 %
  await expect(free).toHaveText('net 48% free');
  await expect(usable).toHaveText('usable now: 1 of 1');
  await expect(page.getByTestId('subscriptions.section.release')).toHaveCount(0);
  await expect(page.getByTestId('subscriptions.sections')).not.toContainText('Fable');
  // on: only what is left for Fable – its week used up: 0 %, not usable until it resets
  await fable.check();
  await expect(free).toHaveText('net 0% free');
  await expect(usable).toHaveText('usable now: 0 of 1');
  await expect(page.getByTestId('subscriptions.section.release')).toContainText('next release');
  // off again: the figures without Fable
  await fable.uncheck();
  await expect(free).toHaveText('net 48% free');
  await expect(page.getByTestId('subscriptions.sections')).not.toContainText('Fable');
  await page.getByTestId('subscriptions.all.link').click();
  // the list shows the subscription once: no table, no totals
  await expect(page.getByTestId('subscriptions.table')).toHaveCount(0);
  await expect(page.getByTestId('subscriptions.sections')).toHaveCount(0);
  await expect(fable).not.toBeChecked();
  // the row and what it opens: still no Fable information; the 5 hours and the week
  const account = page.getByTestId('subscriptions.account');
  await account.getByTestId('subscriptions.account.toggle').click();
  const windows = account.getByTestId('subscriptions.account.window');
  await expect(windows).toHaveCount(2);
  await expect(windows.nth(1)).toHaveAttribute('data-window', 'seven_day');
  await expect(account).toHaveAttribute('data-usable', 'yes');
  await fable.check();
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
  // half of the week of Fable left, the week 70 % free: on, 5 hours 90 % × the fuller week (Fable, 50 %) = 45 %
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 10, resets_in_s: 3 * 3600 },
    { window: 'seven_day', used_percent: 30, resets_in_s: 6 * 86400 },
    { window: 'weekly:Fable', used_percent: 50, resets_in_s: 6 * 86400 },
  ]);
  await openPage('/subscriptions');
  await expect(free).toHaveText('net 63% free');
  await fable.check();
  await expect(free).toHaveText('net 45% free');
  await expect(usable).toHaveText('usable now: 1 of 1');
  // the general week fuller than the week of Fable (90 % against 20 % used): the week binds Fable too, not 5 hours
  // 90 % × week of Fable 80 % = 72 % beside the general 9 % – 90 % × 10 % = 9 % both ways
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 10, resets_in_s: 3 * 3600 },
    { window: 'seven_day', used_percent: 90, resets_in_s: 6 * 86400 },
    { window: 'weekly:Fable', used_percent: 20, resets_in_s: 6 * 86400 },
  ]);
  await openPage('/subscriptions');
  await expect(free).toHaveText('net 9% free');
  await fable.check();
  await expect(free).toHaveText('net 9% free');
  await page.getByTestId('subscriptions.section.why').click();
  await expect(page.getByTestId('subscriptions.why.mode')).toContainText(
    'from a reading with “Fable only”: 5 hours × the fuller of the week and the week of Fable',
  );
  await page.keyboard.press('Escape');
});

test('the readings: the overview without a list, one link to the list, one row that opens, an (i) at every figure', async ({
  page,
  baseURL,
}, info) => {
  const user = await freshUser(page, baseURL!);
  const api = await PageUser.open(page, user.recoveryCode);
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
  // the home page links the one place of the subscriptions (ADR-642): "AI subscriptions" of "Model availability"
  await page.getByTestId('home.availability.subscriptions').click();
  // the overview (ADR-796): the figures and the charts, no list of the subscriptions (section 13)
  await expect(page.getByTestId('subscriptions.overview.figure.usable')).toContainText('1 of 1');
  await expect(page.getByTestId('subscriptions.overview.figure.free')).toContainText('10.6%');
  await expect(page.getByTestId('subscriptions.history')).toBeVisible();
  await expect(page).toHaveURL(/\/subscriptions$/);
  const card = page.getByTestId('subscriptions.section');
  // level 1: the total – one subscription, net its product 5 hours 59 % × week 18 % = 10.6 %
  await expect(card.getByTestId('subscriptions.section.total')).toHaveText('1 subscription');
  await expect(card.getByTestId('subscriptions.section.usable')).toHaveText('usable now: 1 of 1');
  await expect(card.getByTestId('subscriptions.section.free')).toHaveText('net 10.6% free');
  await expect(card.getByTestId('subscriptions.section.bar')).toHaveAttribute('data-level', 'warn');
  await expect(card.getByTestId('subscriptions.section.release')).toHaveCount(0);
  // the own subscription serves the own sessions: DFX Workspace, its own total with its (i)
  await expect(card).toHaveCount(1);
  await expect(card).toHaveAttribute('data-category', 'workspace');
  await expect(card.getByRole('heading', { level: 2 })).toHaveText('DFX Workspace · Claude');
  await card.getByTestId('subscriptions.section.why').click();
  const total = page.getByTestId('subscriptions.section.why.sheet');
  await expect(total).toBeVisible();
  await expect(total.getByTestId('subscriptions.why.sum')).toHaveText('(10.6%) ÷ 1 = 10.6%');
  await page.keyboard.press('Escape');
  await expect(total).toHaveCount(0);
  await expect(card.getByTestId('subscriptions.section.why')).toBeFocused();
  await card.screenshot({ path: info.outputPath('category.png') });
  await expect(page.getByTestId('subscriptions.account')).toHaveCount(0);
  await expect(page.getByTestId('calm.filter.search')).toHaveCount(0);
  await expect(page.getByTestId('subscriptions.add')).toHaveCount(0);
  // nothing waits for the reader: no hint
  await expect(page.getByTestId('subscriptions.waiting.link')).toHaveCount(0);
  await page.screenshot({ path: info.outputPath('landing.png'), fullPage: true });
  expect(await layoutProblems(page)).toEqual([]);
  await onTablet(page, async () => {
    await page.screenshot({ path: info.outputPath('landing-tablet.png'), fullPage: true });
    expect(await layoutProblems(page)).toEqual([]);
  });
  // an address of before that named the waiting ones leads to them on the list, which has none
  await page.goto('/subscriptions?waiting=1');
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(/\/subscriptions\/all\?waiting=1$/);
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Waiting for your login or check');
  await expect(page.getByTestId('subscriptions.all.none')).toHaveText(
    'No subscription is waiting for your login or check.',
  );
  expect(await layoutProblems(page)).toEqual([]);
  await page.getByTestId('subscriptions.all.back').click();
  await expect(page).toHaveURL(/\/subscriptions$/);
  // one plain link with the number leads to the list, a page of its own
  await expect(page.getByTestId('subscriptions.all.link')).toHaveText('Show 1 subscription');
  await page.getByTestId('subscriptions.all.link').click();
  await expect(page).toHaveURL(/\/subscriptions\/all$/);
  await expect(page.getByTestId('subscriptions.add')).toBeVisible();
  // the subscription as one row of the list, with its one line; the totals stay on the overview
  await expect(page.getByTestId('subscriptions.sections')).toHaveCount(0);
  await expect(page.getByTestId('subscriptions.all.count')).toHaveText('1 entry');
  const account = page.getByTestId('subscriptions.account');
  await expect(account).toHaveCount(1);
  await expect(account).toContainText('seat-1@example.com');
  await expect(account).toHaveAttribute('data-usable', 'yes');
  await expect(account.getByTestId('subscriptions.account.state')).toHaveText('usable');
  await expect(account.getByTestId('subscriptions.account.when')).toContainText(
    /^resets .+ \(in (5 days 23 hr|6 days)\)$/,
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
    /^resets .+ \(in 3 hr 1[123] min\)$/,
  );
  await expect(windows.nth(1)).toHaveAttribute('data-window', 'seven_day');
  await expect(windows.nth(1).getByTestId('subscriptions.account.window.free')).toHaveText('18% free');
  await expect(account.getByTestId('subscriptions.account.age')).toContainText('platform device');
  await onTablet(page, async () => {
    await page.screenshot({ path: info.outputPath('page-tablet.png'), fullPage: true });
    expect(await layoutProblems(page)).toEqual([]);
  });
  // closed again: the page below starts from its rows
  await account.getByTestId('subscriptions.account.toggle').click();
  await expect(page.getByTestId('subscriptions.all')).toBeVisible();
  // the switch "detailed" is gone: the clicks replace it; the table is gone: every subscription is shown once
  await expect(page.getByTestId('subscriptions.detailed')).toHaveCount(0);
  await expect(page.getByTestId('subscriptions.table')).toHaveCount(0);
  await page.getByTestId('subscriptions.account.toggle').click();
  await expect(page.getByTestId('subscriptions.account.window')).toHaveCount(2);
  // its provider in its line, its status and its facts on the third level
  await expect(page.getByTestId('subscriptions.account.fact.status')).toHaveText('logged in');
  await expect(page.getByTestId('subscriptions.account.fact.use')).toHaveText('own sessions');
  await expect(page.getByTestId('subscriptions.account.provider')).toHaveText('· Claude');
  await expect(page.getByTestId('subscriptions.account.manage')).toHaveAttribute(
    'href',
    '/subscriptions/access#settings-credentials',
  );
  // "Sort by": alphabetical by default, then the hub's order "least free"
  const sort = page.getByRole('combobox', { name: 'Sort by' });
  await expect(sort).toHaveValue('name');
  await sort.selectOption('least-free');
  await expect(sort).toHaveValue('least-free');
  await expect(page.getByTestId('subscriptions.account')).toHaveCount(1);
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
  await page.getByTestId('subscriptions.all.link').click();
  const used = page.getByTestId('subscriptions.account');
  await expect(used).toHaveAttribute('data-usable', 'no');
  await expect(used.getByTestId('subscriptions.account.state')).toHaveText('not usable');
  await expect(used.getByTestId('subscriptions.account.when')).toContainText(
    /^usable again .+ \(in 1 hr (29|30|31) min\)$/,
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
  // the other way round: the week used up, the 5 hours free – the same: 0 %, not usable
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 0, resets_in_s: 2 * 3600 },
    { window: 'seven_day', used_percent: 100, resets_in_s: 5 * 3600 },
  ]);
  await page.goto('/subscriptions');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('subscriptions.section.free')).toHaveText('net 0% free');
  await expect(page.getByTestId('subscriptions.section.usable')).toHaveText('usable now: 0 of 1');
  await page.getByTestId('subscriptions.all.link').click();
  await expect(used).toHaveAttribute('data-usable', 'no');
  await expect(used.getByTestId('subscriptions.account.when')).toContainText(
    /^usable again .+ \(in (4 hr 59 min|5 hr|5 hr 1 min)\)$/,
  );
  await expect(used.getByTestId('subscriptions.account.free')).toHaveText('net 0% free');
  await used.getByTestId('subscriptions.account.toggle').click();
  await expect(used.locator('[data-window="seven_day"]')).toContainText('0% free');
  await expect(used.locator('[data-window="five_hour"]')).toContainText('100% free');
  expect(await layoutProblems(page)).toEqual([]);
  // the figure is the product of the windows (ADR-091 section 3): 50 % × 50 % = 25 %, 100 % × 30 % = 30 %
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
    await page.getByTestId('subscriptions.all.link').click();
    await expect(used).toHaveAttribute('data-usable', 'yes');
    await expect(used.getByTestId('subscriptions.account.free')).toHaveText(free);
  }
});

test('a member sees a subscription released for the organization, titled with its address, until withdrawn', async ({
  page,
  baseURL,
  newContext,
}) => {
  // ADR-754: a person releases their further subscription for the organization; a member of that organization sees it
  // on the list "All subscriptions", its row naming the organization, without anything to change. ADR-1892 section 6c:
  // it is titled with its e-mail address, which the browser of that person seals for the members once it opened the
  // record - before that the row says so with the ID and who stores it, never a name; a long address wraps.
  test.setTimeout(240_000); // two users with passkeys, a login finished and withdrawn
  const origin = baseURL!;
  await addAuthenticator(page);
  const device = await newDevice();
  const owner = await onboard(page, { origin, name: 'Owner Example' });
  const api = await PageUser.open(page, owner.recoveryCode);
  await page.goto('/subscriptions/manage');
  await page.getByTestId('login.submit').click();
  await page.getByTestId('submanage.add-several').click();
  await page.getByTestId('subbatch.entry.0.name').fill('Team seat');
  await page.getByTestId('subbatch.entry.1.remove').click(); // one subscription: the form starts with two rows
  await page.getByTestId(`subbatch.orgs.${owner.org}`).check();
  await page.getByTestId('subbatch.start').click();
  await expect(page.getByTestId('subbatch.progress')).toBeVisible();
  // the record and the mirror of its use are written before the login (ADR-100 section 1)
  const login = await answerOpen(device, [{ body: { step: 'progress', stage: 'browser_started' } }]);
  const record = (login.body as { subscription_id: string }).subscription_id;
  await expect
    .poll(
      async () => ((await api.request('GET', '/v1/me/subscriptions')) as { subscriptions: unknown[] }).subscriptions,
    )
    .toHaveLength(1);

  // by its address: the category "Organization" is no entry of a phone's navigation bar
  await page.goto(`/o/${owner.org}/members`);
  await page.getByTestId('login.submit').click();
  await page.getByTestId('members.invite.open').click();
  await page.getByTestId('members.invite.name').fill('Invited person');
  await page.getByTestId('members.invite.submit').click();
  const code = (await page.getByTestId('members.invite.code').textContent())!;
  const memberPage = await (await newContext()).newPage();
  await addAuthenticator(memberPage);
  const joined = await onboard(memberPage, { origin, name: 'Member Example' });
  await joinWithCode(await PageUser.open(memberPage, joined.recoveryCode), origin, code, 'Member Example');

  await memberPage.goto('/subscriptions/all');
  await memberPage.getByTestId('login.submit').click();
  const shared = memberPage.getByTestId('subscriptions.account');
  await expect(shared).toHaveAttribute('data-key', record);
  // its row says through which organization the member may use it
  await expect(shared.getByTestId('subscriptions.account.shared')).toHaveAttribute('data-org', owner.org);
  await expect(shared.getByTestId('subscriptions.account.shared')).toContainText('Shared with the organization');
  // the login is not done, its record names no address yet: the row says exactly that, with its ID and who stores it
  await expect(shared.getByTestId('subscriptions.account.title')).toContainText(
    `Address not stored yet (subscription ${record}) – the person who owns the subscription opens “All subscriptions”`,
  );
  await expect(memberPage.getByTestId('subscriptions.all')).not.toContainText('Subscription of');
  await expect(memberPage.getByTestId('subscriptions.all')).not.toContainText('Name not known yet');
  expect(await layoutProblems(memberPage)).toEqual([]);

  // the device finishes the login with the account's address; the owner's next visit of the page opens the record and
  // seals its address for the organization's members into the record's addresses (`own_addresses` names it sealed)
  await answer(device, [{ body: { step: 'done', email: LONG_ADDRESS }, final: true, store: { kind: 'claude_subscription', email: LONG_ADDRESS } }]); // prettier-ignore
  await page.goto('/subscriptions/all');
  await page.getByTestId('login.submit').click();
  await expect.poll(async () => (await ownSealed(api, record)).includes(owner.org)).toBe(true);

  await memberPage.goto('/subscriptions/all');
  await memberPage.getByTestId('login.submit').click();
  const titled = memberPage.getByTestId('subscriptions.account');
  await expect(titled.getByTestId('subscriptions.account.title')).toHaveText(LONG_ADDRESS);
  // its ID is not on the page: its row menu hands it out (ADR-796, C9)
  await expect(titled).not.toContainText(record);
  await titled.getByTestId('subscriptions.row.actions.more').click();
  await expect(memberPage.getByTestId('subscriptions.row.copy-id')).toBeVisible();
  expect(await layoutProblems(memberPage)).toEqual([]);
  await memberPage.keyboard.press('Escape');
  // its own name stays sealed: the member never reads it
  await expect(memberPage.getByTestId('subscriptions.all')).not.toContainText('Team seat');
  // the long address wraps within the row on every viewport of the run (desktop and both phones)
  expect(await layoutProblems(memberPage)).toEqual([]);
  await shared.getByTestId('subscriptions.account.toggle').click();
  await expect(shared.getByTestId('subscriptions.account.fact.listed')).toHaveText('shared with you');
  await expect(shared.getByTestId('subscriptions.account.manage')).toHaveCount(0);
  await expect(shared.getByTestId('subscriptions.account.login')).toHaveCount(0);
  expect(await layoutProblems(memberPage)).toEqual([]);

  // the owner withdraws the release (measure only): the member no longer sees it
  await page.goto('/subscriptions/manage');
  await page.getByTestId('login.submit').click();
  const card = page.getByTestId(`subcard.${record}`);
  // the harmless actions of a subscription are in its quiet menu, "Log out" and "Remove" apart (ADR-796)
  await card.getByTestId('subcard.actions.more').click();
  await expect(card.getByTestId('subcard.actions.destructive')).toContainText('Remove');
  await card.getByTestId('subcard.use').click();
  await card.getByTestId('subuse.measure').check();
  await card.getByTestId('subuse.save').click();
  await expect(card.getByTestId('subuse.saved')).toBeVisible();
  await memberPage.goto('/subscriptions/all');
  await memberPage.getByTestId('login.submit').click();
  await expect(memberPage.getByTestId('subscriptions.all')).toBeVisible();
  await expect(memberPage.getByTestId('subscriptions.account.shared')).toHaveCount(0);
  await expect(memberPage.locator(`[data-key="${record}"]`)).toHaveCount(0);
});

test('an organization-owned subscription: its ID sentence, then its admin-stored address, elsewhere none', async ({
  page,
  baseURL,
  newContext,
}) => {
  // ADR-1892 section 6c: a subscription the organization owns has a title for a member who may only use it. The member
  // first sees exactly that its address is not stored yet, with its ID and the admins' step; after an admin's visit of
  // `/subscriptions/orgs` (which opens the record with the organization's key and seals its address for the members) it
  // is titled with its address, a long one wrapping on every viewport of the run; a person of another organization sees neither the row nor the address. The
  // move to the organization goes through the Agent API the agent tool uses (`helpers/orgsubs.ts`).
  test.setTimeout(300_000); // three users with passkeys, a login finished, a move to the organization
  const origin = baseURL!;
  await addAuthenticator(page);
  const device = await newDevice();
  const admin = await onboard(page, { origin, name: 'Admin Example' });
  const api = await PageUser.open(page, admin.recoveryCode);
  // a plain member of the organization
  await page.goto(`/o/${admin.org}/members`);
  await page.getByTestId('login.submit').click();
  await page.getByTestId('members.invite.open').click();
  await page.getByTestId('members.invite.name').fill('Member Example');
  await page.getByTestId('members.invite.submit').click();
  const code = (await page.getByTestId('members.invite.code').textContent())!;
  const memberPage = await (await newContext()).newPage();
  await addAuthenticator(memberPage);
  const joined = await onboard(memberPage, { origin, name: 'Member Example' });
  await joinWithCode(await PageUser.open(memberPage, joined.recoveryCode), origin, code, 'Member Example');
  // the admin logs a subscription in for the organization's sessions, then moves it to the organization; the
  // admin's browser visits no page that publishes an address before the move (the manage page publishes none)
  await page.goto('/subscriptions/manage');
  await page.getByTestId('login.submit').click();
  await page.getByTestId('submanage.add-several').click();
  await page.getByTestId('subbatch.entry.0.name').fill('Team seat');
  await page.getByTestId('subbatch.entry.1.remove').click();
  await page.getByTestId(`subbatch.orgs.${admin.org}`).check();
  await page.getByTestId('subbatch.start').click();
  const login = await answerOpen(device, [{ body: { step: 'progress', stage: 'browser_started' } }]);
  const record = (login.body as { subscription_id: string }).subscription_id;
  await answer(device, [{ body: { step: 'done', email: ORG_ADDRESS }, final: true, store: { kind: 'claude_subscription', email: ORG_ADDRESS } }]); // prettier-ignore
  await expect
    .poll(async () => {
      const found = (await api.request('GET', `/v1/subscriptions/${record}`)) as {
        record: { header: { version: number } };
      };
      return found.record.header.version;
    })
    .toBeGreaterThan(1);
  await transferToOrg(api, admin.org, record);
  const listed = (await api.request('GET', `/v1/orgs/${admin.org}/subscriptions`)) as {
    subscriptions: { id: string }[];
  };
  expect(listed.subscriptions.map((row) => row.id)).toContain(record);

  const orgRow = async () => {
    await memberPage.goto('/subscriptions/all');
    await memberPage.getByTestId('login.submit').click();
    return memberPage.locator(`[data-testid="subscriptions.account"][data-key="${record}"]`);
  };
  // before an admin opened it: the precise sentence with its ID, never a placeholder or a person's name
  const unnamed = await orgRow();
  await expect(unnamed.getByTestId('subscriptions.account.title')).toHaveText(
    `Address not stored yet (subscription ${record}) – an admin of the organization opens ` +
      `“Organization subscriptions that need action”, which stores it for every member.`,
  );
  await expect(memberPage.getByTestId('subscriptions.all')).not.toContainText('Name not known yet');
  // its title alone: the row also names the organization, which is called after its founder ("Privat <name>")
  await expect(unnamed.getByTestId('subscriptions.account.title')).not.toContainText('Admin Example');
  await expect(unnamed.getByTestId('subscriptions.account.shared')).toHaveAttribute('data-org', admin.org);
  await expect(memberPage.getByTestId('subscriptions.all')).not.toContainText(ORG_ADDRESS);
  expect(await layoutProblems(memberPage)).toEqual([]);

  // the admin's visit of the page of the organizations' subscriptions seals the address for the members into the
  // record's addresses (the organization's list names it sealed); none waits, so the way there is the plain link
  await page.goto('/subscriptions');
  await page.getByTestId('login.submit').click();
  await page.getByTestId('subscriptions.orgs.link').click();
  await expect(page).toHaveURL(/\/subscriptions\/orgs$/);
  await expect(page.getByTestId('orgsubs.empty')).toBeVisible();
  expect(await layoutProblems(page)).toEqual([]);
  await expect
    .poll(async () => {
      const found = (await api.request('GET', `/v1/orgs/${admin.org}/subscriptions?records=sealed`)) as {
        addresses: { id: string; sealed: { org_id: string }[] }[];
      };
      return found.addresses.some((entry) => entry.id === record && entry.sealed.some((s) => s.org_id === admin.org));
    })
    .toBe(true);
  const titled = await orgRow();
  await expect(titled.getByTestId('subscriptions.account.title')).toHaveText(ORG_ADDRESS);
  // its own name stays sealed for the admins
  await expect(memberPage.getByTestId('subscriptions.all')).not.toContainText('Team seat');
  // the long address wraps within the row on every viewport of the run (desktop and both phones)
  expect(await layoutProblems(memberPage)).toEqual([]);

  // a person of another organization: no row, no address, and the record and its addresses are not theirs to read
  const strangerPage = await (await newContext()).newPage();
  await addAuthenticator(strangerPage);
  const stranger = await onboard(strangerPage, { origin, name: 'Stranger Example' });
  const strangerApi = await PageUser.open(strangerPage, stranger.recoveryCode);
  await strangerPage.goto('/subscriptions/all');
  await strangerPage.getByTestId('login.submit').click();
  await expect(strangerPage.getByTestId('subscriptions.all')).toBeVisible();
  await expect(strangerPage.locator(`[data-key="${record}"]`)).toHaveCount(0);
  await expect(strangerPage.getByTestId('subscriptions.all')).not.toContainText(ORG_ADDRESS);
  await expect(strangerApi.request('GET', `/v1/orgs/${admin.org}/subscriptions?records=sealed`)).rejects.toThrow(
    /: 40[34] /,
  );
  const strangerList = (await strangerApi.request('GET', '/v1/me/subscriptions')) as {
    shared: { id: string }[];
    own_addresses: { id: string }[];
  };
  expect(strangerList.shared.map((row) => row.id)).not.toContain(record);
  expect(strangerList.own_addresses.map((entry) => entry.id)).not.toContain(record);
  expect(await layoutProblems(strangerPage)).toEqual([]);
});

test("the operator's pool: the step that works where the operator is no member, then its address", async ({
  page,
  baseURL,
  newContext,
}) => {
  // ADR-1892 section 6c after Review 1 of the pull request: an organization's scope has no key a non-member could seal
  // to, so the operator cannot store the address of its pool's subscription in an organization it is no member of -
  // the row says so with the step that works (an admin invites the operator); once the operator is a member, its
  // browser seals the address there and the member's row is titled with it. A long address wraps on every viewport.
  test.setTimeout(240_000); // two users with passkeys, a login finished, an invitation
  const origin = baseURL!;
  await addAuthenticator(page);
  const device = await newDevice();
  const onboarded = await onboard(page, { origin, name: 'Operator Example' });
  const operator = await PageUser.open(page, onboarded.recoveryCode);
  await appendPlatform(origin, [{ type: 'role_grant', subject: operator.userId, role: 'operator' }]);
  await page.goto('/subscriptions/manage');
  await page.getByTestId('login.submit').click();
  await page.getByTestId('submanage.add-several').click();
  await page.getByTestId('subbatch.entry.0.name').fill('Pool seat');
  await page.getByTestId('subbatch.entry.1.remove').click();
  await page.getByTestId('subbatch.start').click();
  const login = await answerOpen(device, [{ body: { step: 'progress', stage: 'browser_started' } }]);
  const record = (login.body as { subscription_id: string }).subscription_id;
  await answer(device, [{ body: { step: 'done', email: LONG_ADDRESS }, final: true, store: { kind: 'claude_subscription', email: LONG_ADDRESS } }]); // prettier-ignore
  // into the operator's pool
  await page.goto('/subscriptions/manage');
  await page.getByTestId('login.submit').click();
  const card = page.getByTestId(`subcard.${record}`);
  await card.getByTestId('subcard.actions.more').click();
  await card.getByTestId('subcard.use').click();
  await card.getByTestId('subuse.shared').check(); // it is "only measure" until then, which offers no pool
  await card.getByTestId('subuse.pool').check();
  await card.getByTestId('subuse.save').click();
  await expect(card.getByTestId('subuse.saved')).toBeVisible();

  // a person of another organization, which the platform grants the operator's pool (ADR-079)
  const memberPage = await (await newContext()).newPage();
  await addAuthenticator(memberPage);
  const member = await onboard(memberPage, { origin, name: 'Member Example' });
  await appendPlatform(origin, [{ type: 'org_operator_subscriptions', org: member.org, granted: true }]);
  const poolRow = async () => {
    await memberPage.goto('/subscriptions/all');
    await memberPage.getByTestId('login.submit').click();
    return memberPage.locator(`[data-testid="subscriptions.account"][data-key="${record}"]`);
  };
  const outside = await poolRow();
  await expect(outside.getByTestId('subscriptions.account.title')).toContainText(
    `Address not stored (subscription ${record}) – it belongs to nobody in this organization, and only its owner can ` +
      `store it; for a subscription of the DFX pool, an admin of this organization asks the platform's support`,
  );
  await expect(memberPage.getByTestId('subscriptions.all')).not.toContainText(LONG_ADDRESS);
  expect(await layoutProblems(memberPage)).toEqual([]);

  // the member, the admin of its organization, invites the operator; the operator's next visit seals the address there
  await memberPage.goto(`/o/${member.org}/members`);
  await memberPage.getByTestId('login.submit').click();
  await memberPage.getByTestId('members.invite.open').click();
  await memberPage.getByTestId('members.invite.name').fill('Operator Example');
  await memberPage.getByTestId('members.invite.submit').click();
  const code = (await memberPage.getByTestId('members.invite.code').textContent())!;
  await joinWithCode(operator, origin, code, 'Operator Example');
  await page.goto('/subscriptions/all');
  await page.getByTestId('login.submit').click();
  await expect.poll(async () => (await ownSealed(operator, record)).includes(member.org)).toBe(true);
  const titled = await poolRow();
  await expect(titled.getByTestId('subscriptions.account.title')).toHaveText(LONG_ADDRESS);
  await expect(memberPage.getByTestId('subscriptions.all')).not.toContainText('Pool seat');
  expect(await layoutProblems(memberPage)).toEqual([]);
});
