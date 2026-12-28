// The AI value overview of an organization against the real hub (ADR-1164, 06-web.md section 9.3a): a task of the
// user runs on a platform device of the device double, which writes the task's tokens per hour of the last three days
// (`POST /devices/<id>/costs`, scripts/hub_test_metrics.py). The overview of 7 days, reached through the navigation
// entry "AI value" below "Costs", says that nothing is charged and shows the hub's figures of the chosen view - the
// subscription value by default, the API value after the switch, each with the hub's order of the lists sent along.
// The organization counts no subscription, so the hub names no factor and says why. The admin then enters a monthly
// price of a tier on the assumptions page; the page reads the hub again and shows the price as the hub answers it.
// With `COSTS_SCREENS` set the spec also writes screenshots of the overview and the assumptions into that directory.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import type { Page, Response } from '@playwright/test';
import { directorOrigin } from '../fixtures/env.ts';
import { expect, test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { navigateInApp } from '../helpers/onboard.ts';
import { openPage } from '../helpers/nav.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';

const MODEL = 'deepseek/deepseek-v4.1-flash-1017';
const SCREENS = process.env.COSTS_SCREENS;

async function seedTokens(device: string, session: string): Promise<void> {
  const hours = Array.from({ length: 72 }, (_, age) => age + 1).map((age) => ({
    age_h: age,
    source: 'tokens',
    model_id: MODEL,
    quantity: 20_000 + 500 * (age % 9),
    value_micro_usd: 90_000 + 4_000 * (age % 7),
  }));
  const response = await fetch(`${directorOrigin()}/devices/${device}/costs`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ session_id: session, hours, charges: [] }),
  });
  if (!response.ok) throw new Error(`director POST costs: ${await response.text()}`);
}

/** US dollars of micro-dollars as the page writes them (`formatUsd` of `core/billing/billing.ts`, English). */
const usd = (micro: number): string =>
  new Intl.NumberFormat('en', { style: 'currency', currency: 'USD', minimumFractionDigits: 2 }).format(micro / 1e6);

/** The JSON of the next answer of the hub to `method` whose address contains `part`. */
const answer = (page: Page, part: string, method = 'GET'): Promise<Record<string, unknown>> =>
  page
    .waitForResponse(
      (response: Response) =>
        response.url().includes(part) && response.request().method() === method && response.status() === 200,
    )
    .then((response) => response.json() as Promise<Record<string, unknown>>);

async function shoot(page: Page, name: string): Promise<void> {
  if (SCREENS === undefined) return;
  mkdirSync(SCREENS, { recursive: true });
  await page.screenshot({ path: join(SCREENS, `${name}.png`), fullPage: true });
}

test('the AI value of 7 days in both views, and a price of the admin saved and read again @ADR-1164', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(240_000);
  const user = await freshUser(page, baseURL!);
  const task = await sendPrompt(page, 'Value the tokens');
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  await seedTokens(user.device, main.session_id);

  // the entry "AI value" stands below "Costs"; the overview opens on today, then the person chooses 7 days
  await openPage(page, 'monitoring');
  await page.getByTestId('shell.subnav.ai-value').click();
  await expect(page.getByTestId('value.title')).toHaveText('AI value');
  // that nothing is charged stands behind the (i) of the heading
  await page.getByTestId('value.info').click();
  await expect(page.getByTestId('value.info.text')).toContainText('Both are comparison values: nothing is charged.');
  await page.getByTestId('value.info.close').click();
  const week = answer(page, '/costs/value?period=7d');
  await page.getByTestId('costs.period.7d').click();
  const overview = await week;
  await expect(page).toHaveURL(/\/costs\/value\?period=7d$/);
  const totals = overview.totals as Record<string, number>;
  expect(totals.tokens).toBeGreaterThan(0);
  // the subscription view by default, its order sent to the hub
  expect(new URL(page.url()).searchParams.get('view')).toBeNull();
  const subscription = overview.subscription as Record<string, number>;
  await expect(page.getByTestId('value.figures.figure.value')).toContainText(usd(subscription.value_micro_usd!));
  // no subscription is counted: no factor, and the hub's reason
  expect(overview.factor).toBeNull();
  expect(overview.factor_reason).toBe('no_subscriptions');
  await expect(page.getByTestId('value.factor')).toHaveText(
    'No factor: the organization counts no subscription in this period.',
  );
  await expect(page.getByTestId('value.tasks.list').locator('[data-calm-item]')).toHaveCount(1);
  await expect(page.getByTestId('value.tasks.list').locator('[data-calm-item]')).toHaveAttribute('data-task', task);
  await shoot(page, 'value-overview-7d-subscription');

  // the API view: the address, the hub's default order, the hub's figures
  const api = answer(page, '/costs/value?period=7d');
  await page.getByTestId('value.view.api').click();
  const apiAnswer = await api;
  await expect(page).toHaveURL(/\/costs\/value\?period=7d&view=api$/);
  const value = (apiAnswer.api as Record<string, number>).value_micro_usd!;
  expect(value).toBeGreaterThan(0);
  await expect(page.getByTestId('value.figures.figure.value')).toContainText(usd(value));
  const perMillion = (apiAnswer.api as Record<string, number>).per_million_micro_usd!;
  await expect(page.getByTestId('value.figures.figure.per-million')).toContainText(usd(perMillion));
  await shoot(page, 'value-overview-7d-api');

  // the assumptions: the admin enters the monthly price of a tier; the page reads the hub again
  await navigateInApp(page, `/o/${user.org}/costs/value/assumptions?period=7d`);
  // the prices are closed until asked for
  await page.getByTestId('value.prices.edit.toggle').click();
  await expect(page.getByTestId('value.prices.form')).toBeVisible();
  await page.getByTestId('value.prices.pro').fill('20');
  const saved = answer(page, '/costs/value/settings', 'PUT');
  const reread = answer(page, '/costs/value?period=7d');
  await page.getByTestId('value.prices.save').click();
  expect(((await saved).written as Record<string, number>).prices).toBe(1);
  const after = await reread;
  const pro = (after.tiers as Record<string, unknown>[]).find((row) => row.tier === 'pro')!;
  expect(pro.monthly_price_micro_usd).toBe(20_000_000);
  await expect(page.getByTestId('value.prices.saved')).toHaveText('Saved. The figures are read again.');
  await expect(page.getByTestId('value.tiers.table.claude').locator('[data-tier="pro"]')).toContainText('$20.00');
  await expect(page.getByTestId('value.prices.pro')).toHaveValue('20');
  await shoot(page, 'value-assumptions-7d');
});
