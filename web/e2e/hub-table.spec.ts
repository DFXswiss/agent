// The task overview's table with the hub's ranges (ADR-906 section 6, invariant 7; work package WM-25a) against the
// suite's test hub, which runs with every feature on (`scripts/hub_test_server.py`), on the desktop and both phones: a
// range of the number and a range of days of the last activity are the condition of the query's hub part, with the reader's
// zone - the hub answers the rows -, a reversed range and a day outside the hub's years are marked and narrow nothing,
// with no request the hub refuses, and the table's sorts stay the browser's; with the switch off the table filters the
// loaded rows as before. Every page without an axe violation in
// both themes and without sideways scroll.
//
// With `DESIGN_ACCEPTANCE=<dir>` the tests also take the pictures of the design acceptance (rule 8 of
// work-management-work-packages.md) in the light and the dark theme into that directory, each after the spec saw the
// state it shows.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import type { Page, TestInfo } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { axeViolations, layoutProblems } from './helpers/layout-checks.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';
import { PageUser } from './helpers/user.ts';
import { captureTask } from './helpers/work.ts';

test.describe.configure({ timeout: 150_000 });

const SHOTS = process.env.DESIGN_ACCEPTANCE ?? '';

async function picture(page: Page, info: TestInfo, name: string, shown: string): Promise<void> {
  if (SHOTS === '' || info.project.name === 'mobile-iphone') return;
  mkdirSync(SHOTS, { recursive: true });
  // the table's header at the top of the viewport, so the picture shows the filters and the rows the hub answered, and
  // the element the picture is about scrolled into the table's view sideways
  await page
    .getByTestId('table.header')
    .first()
    .evaluate((element) => element.scrollIntoView({ block: 'start' }));
  await page.getByTestId(shown).evaluate((element) => element.scrollIntoView({ block: 'nearest', inline: 'nearest' }));
  const device = info.project.name.startsWith('mobile') ? 'phone' : 'desktop';
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    await expect(page.locator('html')).toHaveAttribute('data-theme', scheme);
    await page.screenshot({ path: join(SHOTS, `${name}-${scheme}-${device}.png`) });
  }
  await page.emulateMedia({ colorScheme: 'light' });
}

async function checks(page: Page): Promise<void> {
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    expect(await axeViolations(page)).toEqual([]);
  }
  await page.emulateMedia({ colorScheme: 'light' });
  expect(await layoutProblems(page)).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
    page.viewportSize()!.width,
  );
}

/** Ada's organization with five captured tasks `Task 1` … `Task 5` (numbers 1 to 5, the newest activity last). */
async function setUp(page: Page, baseURL: string): Promise<{ readonly org: string }> {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL });
  const user = await PageUser.open(page, ada.recoveryCode);
  const log = await user.log(ada.org);
  for (let index = 1; index <= 5; index += 1) {
    await captureTask(user, ada.org, log.state.defaultWg, { title: `Task ${index}` });
  }
  return { org: ada.org };
}

/** The titles of the table's rows in their order. */
const titles = async (page: Page) =>
  (
    await page.locator('[data-testid="table.row"] [data-testid="table.cell"][data-column="title"]').allTextContents()
  ).map((text) => /Task \d/.exec(text)?.[0] ?? text);

/** The hub part of a query of every list request from here on. */
function listQueries(page: Page): unknown[] {
  const found: unknown[] = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (request.method() !== 'GET' || !/^\/v1\/workgroups\/[^/]+\/tasks$/.test(url.pathname)) return;
    const query = url.searchParams.get('query');
    found.push({ query: query === null ? null : JSON.parse(query), order: url.searchParams.get('order') });
  });
  return found;
}

/** The list and counters requests the hub refused from here on (status and path). */
function refusedReads(page: Page): string[] {
  const found: string[] = [];
  page.on('response', (response) => {
    const url = new URL(response.url());
    if (!/\/tasks(\/counts)?$/.test(url.pathname) || response.status() < 400) return;
    found.push(`${response.status()} ${url.pathname}`);
  });
  return found;
}

async function openTable(page: Page, org: string): Promise<void> {
  await navigateInApp(page, `/o/${org}/tasks/all`);
  await page.getByTestId('tasks.mode.table').click();
  await expect(page.getByTestId('table.row')).toHaveCount(5);
}

const header = (page: Page, name: string) => page.getByTestId('table.header').filter({ hasText: name }).first();

test('the ranges of the number and of the last activity are the hub part of a query, and the hub answers the rows', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  const queries = listQueries(page);
  const refused = refusedReads(page);
  await openTable(page, seed.org);
  // the latest activity first, as before; the table's sort over the number stays the browser's (no order for the hub)
  await expect.poll(() => titles(page)).toEqual(['Task 5', 'Task 4', 'Task 3', 'Task 2', 'Task 1']);
  await header(page, '#').getByTestId('table.sort').click();
  await expect.poll(() => titles(page)).toEqual(['Task 1', 'Task 2', 'Task 3', 'Task 4', 'Task 5']);
  expect(queries.every((item) => (item as { query: unknown }).query === null)).toBe(true);
  // the range of the number: the hub's condition, and the hub's rows
  await page.getByTestId('table.filter.number.min').fill('2');
  await page.getByTestId('table.filter.number.max').fill('4');
  await expect.poll(() => titles(page)).toEqual(['Task 2', 'Task 3', 'Task 4']);
  expect(queries.at(-1)).toEqual({
    query: {
      where: {
        and: [
          { field: 'number', op: '>=', value: 2 },
          { field: 'number', op: '<=', value: 4 },
        ],
      },
    },
    order: 'activity',
  });
  await expect(page.getByTestId('table.filter.number.min')).toHaveValue('2');
  await checks(page);
  await picture(page, info, '01-number-range-by-the-hub', 'table.filter.number.max');
  // a range of days of the last activity: from today, in the reader's zone - every task was active today
  const today = await page.evaluate(() => {
    const now = new Date();
    return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
  });
  await page.getByTestId('table.filter.number.min').fill('');
  await page.getByTestId('table.filter.number.max').fill('');
  await page.getByTestId('table.filter.activity.min').fill(today);
  await expect
    .poll(() => (queries.at(-1) as { query: unknown }).query)
    .toEqual({
      where: { field: 'updated', op: '>=', value: today },
    });
  await expect.poll(() => titles(page)).toHaveLength(5);
  await page.getByTestId('table.filter.activity.max').fill('2000-01-01');
  await expect(page.getByTestId('table.filter.activity.invalid')).toBeVisible();
  await checks(page);
  await picture(page, info, '02-reversed-range-of-days-marked', 'table.filter.activity.invalid');
  // a day outside the hub's years 1900 to 2999: marked, no clause of it, the rows stay
  await page.getByTestId('table.filter.activity.max').fill('');
  await page.getByTestId('table.filter.activity.min').fill('1800-01-01');
  await expect(page.getByTestId('table.filter.activity.invalid')).toHaveAttribute('data-problem', 'min');
  await expect.poll(() => (queries.at(-1) as { query: unknown }).query).toBeNull();
  await expect.poll(() => titles(page)).toHaveLength(5);
  // no list and no counters request was refused on the way
  expect(refused).toEqual([]);
});

test('with the switch off the table sorts and filters the loaded rows as before', async ({ page, baseURL }) => {
  await page.route('**/v1/config', async (route) => {
    const response = await route.fetch();
    const body = (await response.json()) as { features?: Record<string, boolean> };
    await route.fulfill({ response, json: { ...body, features: { ...body.features, work_management: false } } });
  });
  const seed = await setUp(page, baseURL!);
  const queries = listQueries(page);
  await openTable(page, seed.org);
  await header(page, '#').getByTestId('table.sort').click();
  await expect.poll(() => titles(page)).toEqual(['Task 1', 'Task 2', 'Task 3', 'Task 4', 'Task 5']);
  await page.getByTestId('table.filter.number.min').fill('4');
  await expect.poll(() => titles(page)).toEqual(['Task 4', 'Task 5']);
  expect(queries.every((item) => (item as { query: unknown }).query === null)).toBe(true);
  expect(await axeViolations(page)).toEqual([]);
});
