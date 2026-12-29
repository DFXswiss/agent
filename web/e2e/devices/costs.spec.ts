// The cost monitoring of an organization against the real hub (ADR-1010, 06-web.md section 9.3): a task of the user
// runs on a platform device of the device double, which writes the task's computed costs per hour and its charges of
// the last three days (`POST /devices/<id>/costs`, scripts/hub_test_metrics.py). The overview of 7 days, reached through
// the navigation entry "Costs" below "Monitoring", shows the hub's real and computed totals apart, the person and the
// task; the drill-down leads person -> the person's tasks (every row rendered) -> the task's tab "Consumption".
// With `COSTS_SCREENS` set the spec also writes screenshots of the overview (desktop and phone) and of the person's
// page into that directory.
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
/** Its name in the hub's catalog (contracts/model-catalog.example.json), which the pages show. */
const MODEL_LABEL = 'DeepSeek V4.1 Flash';
const HOUR_MS = 3_600_000;
const SCREENS = process.env.COSTS_SCREENS;

async function seedCosts(device: string, session: string): Promise<void> {
  const hours = Array.from({ length: 72 }, (_, age) => age + 1).flatMap((age) => [
    { age_h: age, source: 'tokens', model_id: MODEL, quantity: 20_000 + 500 * (age % 9), value_micro_usd: 90_000 + 4_000 * (age % 7) },
    { age_h: age, source: 'held', quantity: HOUR_MS },
    { age_h: age, source: 'vcpu', quantity: 4 * HOUR_MS },
    { age_h: age, source: 'memory', quantity: 8192 * HOUR_MS },
    { age_h: age, source: 'disk', quantity: 100 * HOUR_MS },
    ...(age % 12 === 0 ? [{ age_h: age, source: 'egress', quantity: 2 ** 30 }] : []),
  ]); // prettier-ignore
  const charges = Array.from({ length: 24 }, (_, index) => index * 3 + 1).flatMap((age) => [
    { age_h: age, kind: 'tokens', amount_micro_usd: 210_000, quantity: { model: MODEL, input_tokens: 40_000, output_tokens: 8_000 } },
    { age_h: age, kind: 'runtime', amount_micro_usd: 45_000, quantity: { runtime_ms: 3 * HOUR_MS, size: 'standard' } },
  ]); // prettier-ignore
  const response = await fetch(`${directorOrigin()}/devices/${device}/costs`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ session_id: session, hours, charges }),
  });
  if (!response.ok) throw new Error(`director POST costs: ${await response.text()}`);
}

/** US dollars of micro-dollars as the page writes them (`formatUsd` of `core/billing/billing.ts`, English). */
const usd = (micro: number): string =>
  new Intl.NumberFormat('en', { style: 'currency', currency: 'USD', minimumFractionDigits: 2 }).format(micro / 1e6);

/** The JSON of the next answer of the hub whose path contains `part`. */
const answer = (page: Page, part: string): Promise<Record<string, unknown>> =>
  page
    .waitForResponse((response: Response) => response.url().includes(part) && response.status() === 200)
    .then((response) => response.json() as Promise<Record<string, unknown>>);

async function shoot(page: Page, name: string): Promise<void> {
  if (SCREENS === undefined) return;
  mkdirSync(SCREENS, { recursive: true });
  await page.screenshot({ path: join(SCREENS, `${name}.png`), fullPage: true });
}

test('the cost overview of 7 days and the drill-down person -> tasks -> consumption @ADR-1010', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(240_000);
  const user = await freshUser(page, baseURL!);
  // three tasks of the person, the first one the most expensive (its costs three times, then twice, then once)
  const started: string[] = [];
  for (const [index, prompt] of ['Watch the costs', 'Count the tokens', 'Price the VMs'].entries()) {
    if (index > 0) await navigateInApp(page, `/o/${user.org}`);
    const task = await sendPrompt(page, prompt);
    const main = await mainSession(task);
    await walk(main.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
    for (let round = index; round < 3; round += 1) await seedCosts(user.device, main.session_id);
    started.push(task);
  }
  const task = started[0]!;

  // the entry "Costs" stands below "Monitoring"; the overview opens on today, then the person chooses 7 days
  await openPage(page, 'monitoring');
  await page.getByTestId('shell.subnav.costs').click();
  await expect(page.getByTestId('costs.title')).toHaveText('Costs');
  const week = answer(page, '/costs?period=7d');
  await page.getByTestId('costs.period.7d').click();
  const overview = await week;
  await expect(page).toHaveURL(/\/costs\?period=7d$/);
  const totals = overview.totals as Record<string, number>;
  expect(totals.real_micro_usd).toBeGreaterThan(0);
  expect(totals.computed_micro_usd).toBeGreaterThan(0);
  // the hub's two figures, apart and labeled
  await expect(page.getByTestId('costs.real.label')).toHaveText('Real costs (charged)');
  await expect(page.getByTestId('costs.real.value')).toHaveText(usd(totals.real_micro_usd!));
  await expect(page.getByTestId('costs.computed.label')).toHaveText('Computed costs (equivalent at market prices)');
  await expect(page.getByTestId('costs.computed.value')).toHaveText(usd(totals.computed_micro_usd!));
  // the compact overview: the split by type closed until asked for (C6), the course open in its card
  await expect(page.getByTestId('costs.types-detail.toggle')).toHaveAttribute('aria-expanded', 'false');
  await expect(page.getByTestId('costs.course')).toBeVisible();
  const person = page.getByTestId('costs.people.list').getByTestId('costs.person.link');
  await expect(person).toHaveText(['Ada Lovelace']);
  // the hub's order: the most expensive task first
  const top = page.getByTestId('costs.tasks.list').locator('[data-calm-item]');
  await expect(top).toHaveCount(3);
  expect(await top.evaluateAll((items) => items.map((item) => (item as HTMLElement).dataset.task))).toEqual(started);
  await shoot(page, 'costs-overview-7d-desktop');
  if (SCREENS !== undefined) {
    const size = page.viewportSize()!;
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.getByTestId('costs.headline')).toBeVisible();
    await shoot(page, 'costs-overview-7d-phone');
    await page.setViewportSize(size);
  }
  // opened: by type the hub's computed types (tokens, vCPU and memory among them), and the course of the 7 days
  await page.getByTestId('costs.types-detail.toggle').click();
  const types = page.getByTestId('costs.types.computed').getByTestId('costs.type');
  await expect(types.first()).toBeVisible();
  const shown = await types.evaluateAll((rows) => rows.map((row) => (row as HTMLElement).dataset.type));
  expect(shown).toEqual(expect.arrayContaining(['tokens', 'vcpu', 'memory']));
  await expect(page.getByTestId('costs.course')).toHaveAttribute('data-bucket', 'day');
  await expect(page).toHaveURL(/\/costs\?period=7d&types=1$/);
  // one line chart of the hub's series per type, Hour or Day in the card's tools
  await expect(page.getByTestId('costs.course.chart')).toHaveCount(1);
  await expect(page.getByTestId('costs.course-card').getByTestId('costs.bucket')).toBeVisible();
  await shoot(page, 'costs-overview-7d-desktop-opened');
  // the models of the period, the open card "By model" of the DFX Work design (#1608): one model, so no "Show all";
  // its full list keeps the period
  await expect(page.getByTestId('costs.models.table').getByTestId('costs.models.table.row')).toHaveCount(1);
  await expect(page.getByTestId('costs.models.overview.show-all')).toHaveCount(0);
  await navigateInApp(page, `/o/${user.org}/costs/models?period=7d`);
  await expect(page.getByTestId('costs.model.name')).toHaveText([MODEL_LABEL]);
  await page.goBack();
  await expect(page.getByTestId('costs.people.list')).toBeVisible();

  // the drill-down: the person's page with the period kept and the first ten tasks of it
  const tasks = answer(page, '/costs/people/');
  await person.click();
  const own = await tasks;
  await expect(page).toHaveURL(/\/costs\/people\/[0-9a-f-]{36}\?period=7d$/);
  await expect(page.getByTestId('costs.person.page.title')).toHaveText('Costs of Ada Lovelace');
  const listed = (own.tasks as unknown[]).length;
  expect(listed).toBeGreaterThan(0);
  const rows = page.getByTestId('costs.task.row');
  await expect(rows).toHaveCount(listed);
  expect(listed).toBe(3);
  await page.getByTestId('costs.headline').scrollIntoViewIfNeeded();
  await shoot(page, 'costs-person-desktop');
  // three tasks are the whole list, and the way to its search stands there too; its order is the hub's
  const personPath = new URL(page.url()).pathname;
  await page.getByTestId('costs.person.tasks.overview.show-all').click();
  await expect(page).toHaveURL(new RegExp(`${personPath}/tasks\\?period=7d$`));
  await expect(page.getByTestId('costs.person.tasks.page.title')).toHaveText('Costs per task: Ada Lovelace');
  await expect(rows).toHaveCount(listed);
  const order = page.getByTestId('costs.person.tasks.page.rows').locator('[data-task]');
  expect(await order.evaluateAll((items) => items.map((item) => (item as HTMLElement).dataset.task))).toEqual(started);
  // the hub's order "task number, highest first": the hub answers the last task first; the order is chosen with the
  // sortable head of the list (the DFX Work design, #1608: the first click orders descending, a second ascending)
  const head = (column: string) => page.locator(`[data-testid="costs.list.sort"][data-column="${column}"]`);
  const sorted = answer(page, 'sort=number_desc');
  await head('number').click();
  await sorted;
  await expect
    .poll(() => order.evaluateAll((items) => items.map((item) => (item as HTMLElement).dataset.task)))
    .toEqual([...started].reverse());
  await head('computed').click();
  await expect
    .poll(() => order.evaluateAll((items) => items.map((item) => (item as HTMLElement).dataset.task)))
    .toEqual(started);
  for (const row of await rows.all()) {
    await row.scrollIntoViewIfNeeded();
    await expect(row).toBeVisible();
  }
  await shoot(page, 'costs-person-tasks-desktop');
  // in view, every row is rendered, not skipped (`content-visibility: auto` skips only rows off screen)
  await page.getByTestId('costs.person.tasks.page.rows').scrollIntoViewIfNeeded();
  await expect
    .poll(() =>
      rows.evaluateAll(
        (items) =>
          items.filter((item) => item.checkVisibility({ contentVisibilityAuto: true } as CheckVisibilityOptions))
            .length,
      ),
    )
    .toBe(listed);
  if (SCREENS !== undefined) await page.screenshot({ path: join(SCREENS, 'costs-person-desktop-tasks-in-view.png') });

  // the person's models: the hub's models_count and its full list, its order sent to the hub as models_sort
  expect(own.models_count).toBe(1);
  await navigateInApp(page, `${personPath}/models?period=7d`);
  await expect(page.getByTestId('costs.model.name')).toHaveText([MODEL_LABEL]);
  const byTokens = answer(page, 'models_sort=tokens_asc');
  await head('tokens').click();
  await head('tokens').click();
  expect((await byTokens).total).toBe(1);
  await expect(page.getByTestId('costs.model.name')).toHaveText([MODEL_LABEL]);
  await shoot(page, 'costs-person-models-desktop');
  // back to the person's page, the period kept
  await page.getByTestId('costs.person.models.page.back').click();
  await expect(page).toHaveURL(new RegExp(`${personPath}\\?period=7d$`));
  await expect(page.getByTestId('costs.person.page.title')).toHaveText('Costs of Ada Lovelace');

  // -> the task's consumption
  await page.getByTestId('costs.task.link').first().click();
  await expect(page).toHaveURL(new RegExp(`/t/${task}\\?tab=consumption$`));
  await expect(page.getByTestId('consumption.reload')).toBeVisible();
});

test('the overview keeps the period in its address and the person page its way back', async ({ page, baseURL }) => {
  const user = await freshUser(page, baseURL!);
  await expect(page).toHaveURL(/\/o\/[0-9a-f-]{36}$/);
  await navigateInApp(page, `/o/${user.org}/costs?period=30d`);
  await expect(page.getByTestId('costs.period.30d')).toHaveAttribute('aria-checked', 'true');
  // a new organization without costs: the figures at 0, nobody listed
  await expect(page.getByTestId('costs.empty')).toHaveText('No costs in this period.');
  await expect(page.getByTestId('costs.real.value')).toHaveText('$0.00');
  // an end before the start: the hub refuses it with the pointer /to, said at that field
  await navigateInApp(page, `/o/${user.org}/costs?period=range&from=2026-12-10T00:00&to=2026-12-01T00:00`);
  await expect(page.getByTestId('costs.refused.to')).toBeVisible();
  await expect(page.getByTestId('costs.to')).toHaveAttribute('aria-invalid', 'true');
  await expect(page.getByTestId('costs.failed')).toHaveCount(0);
  await navigateInApp(page, `/o/${user.org}/costs/people/${'0'.repeat(8)}-0000-7000-8000-000000000000?period=30d`);
  await expect(page.getByTestId('costs.person.page.back')).toHaveAttribute('href', `/o/${user.org}/costs?period=30d`);
});
